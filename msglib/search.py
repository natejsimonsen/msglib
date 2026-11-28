"""Hybrid search: FTS5 keywords (BM25) + bge-m3 vectors, merged by reciprocal rank fusion."""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime

from sqlite_vec import serialize_float32

from . import llm

RRF_K = 60
WORD = re.compile(r"\w+", re.UNICODE)


@dataclass
class Filters:
    contact: str | None = None        # name, number or chat title (partial match)
    conversation_id: int | None = None
    date_from: str | None = None      # YYYY-MM-DD, inclusive, local time
    date_to: str | None = None        # YYYY-MM-DD, inclusive
    direction: str | None = None      # 'in' | 'out'


def day_ms(day: str, end=False) -> int:
    d = datetime.strptime(day[:10], "%Y-%m-%d")
    if end:
        d = d.replace(hour=23, minute=59, second=59, microsecond=999000)
    return int(d.timestamp() * 1000)


def where(f: Filters, alias="m") -> tuple[str, list]:
    """SQL applied before ranking, so filtered-out messages never take a result slot."""
    sql, args = [], []
    if f.conversation_id:
        sql.append(f"{alias}.conversation_id = ?")
        args.append(f.conversation_id)
    if f.contact:
        sql.append(f"{alias}.conversation_id IN (SELECT id FROM conversations WHERE title LIKE ? "
                   "UNION SELECT cm.conversation_id FROM conversation_members cm JOIN contacts c ON c.id = cm.contact_id "
                   "WHERE c.display_name LIKE ? OR c.phone_e164 LIKE ?)")
        like = f"%{f.contact}%"
        args += [like, like, like]
    if f.date_from:
        sql.append(f"{alias}.sent_at >= ?")
        args.append(day_ms(f.date_from))
    if f.date_to:
        sql.append(f"{alias}.sent_at <= ?")
        args.append(day_ms(f.date_to, end=True))
    if f.direction in ("in", "out"):
        sql.append(f"{alias}.direction = ?")
        args.append(f.direction)
    return (" AND ".join(sql) or "1"), args


def fts_query(text: str) -> str:
    """Any word may match. Ukrainian inflects heavily (лікар, лікаря, лікарем), so longer
    words match by prefix with the ending trimmed."""
    terms = []
    for w in WORD.findall(text.lower()):
        if len(w) >= 4:
            terms.append(f'"{w[:max(3, len(w) - 2)]}"*')
        elif len(w) >= 2:
            terms.append(f'"{w}"')
    return " OR ".join(dict.fromkeys(terms))


def keyword(conn, query: str, f: Filters, limit: int) -> list[int]:
    q = fts_query(query)
    if not q:
        return []
    w, args = where(f)
    rows = conn.execute(
        f"SELECT m.id FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
        f"WHERE messages_fts MATCH ? AND {w} ORDER BY bm25(messages_fts) LIMIT ?", [q, *args, limit]).fetchall()
    return [r[0] for r in rows]


def semantic(conn, query_vec: list[float], f: Filters, limit: int) -> list[int]:
    vec = serialize_float32(query_vec)
    w, args = where(f)
    if w == "1":   # no filters: the vec0 index's own KNN
        rows = conn.execute("SELECT message_id FROM message_vec WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                            (vec, limit)).fetchall()
    else:          # filters first, then exact distance over what's left
        rows = conn.execute(
            f"SELECT v.message_id FROM message_vec v JOIN messages m ON m.id = v.message_id WHERE {w} "
            f"ORDER BY vec_distance_cosine(v.embedding, ?) LIMIT ?", [*args, vec, limit]).fetchall()
    return [r[0] for r in rows]


def fuse(*rankings: list[int], k=RRF_K) -> list[int]:
    score: dict[int, float] = {}
    for ranking in rankings:
        for rank, mid in enumerate(ranking):
            score[mid] = score.get(mid, 0) + 1 / (k + rank + 1)
    return sorted(score, key=score.get, reverse=True)


def fmt_time(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")


def rows_to_results(conn, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = {r["id"]: r for r in conn.execute(
        f"SELECT m.id, m.conversation_id, m.direction, m.sent_at, m.body, m.body_en, m.lang, m.has_attachment, "
        f"conv.title, c.display_name AS sender, c.phone_e164 AS sender_phone FROM messages m "
        f"JOIN conversations conv ON conv.id = m.conversation_id "
        f"LEFT JOIN contacts c ON c.id = m.sender_contact_id WHERE m.id IN ({marks})", ids)}
    out = []
    for mid in ids:
        r = rows.get(mid)
        if r is None:
            continue
        out.append({
            "id": r["id"], "conversation_id": r["conversation_id"], "conversation": r["title"],
            "sender": "Me" if r["direction"] == "out" else (r["sender"] or r["sender_phone"] or r["title"]),
            "direction": r["direction"], "time": fmt_time(r["sent_at"]), "sent_at": r["sent_at"],
            "text": r["body"], "english": r["body_en"] if r["lang"] in ("uk", "ru") else None,
            "attachment": bool(r["has_attachment"]), "link": f"/message/{r['id']}",
        })
    return out


def search(conn, cfg, query: str, f: Filters | None = None, limit: int = 20, semantic_search=True) -> list[dict]:
    f = f or Filters()
    limit = max(1, min(limit, 50))
    depth = max(limit * 3, 50)
    if semantic_search:
        with ThreadPoolExecutor(1) as pool:   # embed the query while the keyword search runs
            qvec = pool.submit(llm.embed, cfg, [query])
            kw = keyword(conn, query, f, depth)
            ids = fuse(kw, semantic(conn, qvec.result()[0], f, depth))
    else:
        ids = keyword(conn, query, f, depth)
    return rows_to_results(conn, ids[:limit])


def coverage_notes(conn, conversation_ids) -> list[str]:
    """Months where someone wrote a lot but you seemingly never replied: a sign that a
    Google Messages bug left your sent RCS messages out of the backup."""
    notes = []
    for cid in dict.fromkeys(conversation_ids):
        rows = conn.execute(
            "SELECT strftime('%Y-%m', sent_at / 1000, 'unixepoch', 'localtime') AS month, "
            "sum(direction='in') AS inc, sum(direction='out') AS outg FROM messages WHERE conversation_id=? "
            "GROUP BY month HAVING inc >= 5 AND outg = 0", (cid,)).fetchall()
        if rows:
            title = conn.execute("SELECT title FROM conversations WHERE id=?", (cid,)).fetchone()[0]
            months = ", ".join(r["month"] for r in rows)
            notes.append(f"Chat with {title}: no sent messages in {months} although they wrote; "
                         "your side may be missing from the backup.")
    return notes
