"""Meaning-search vectors. A short message ("ok", "суперово") means nothing alone, so each
vector covers a message plus its neighbours within 10 minutes in the same chat."""

import logging

from sqlite_vec import serialize_float32

from . import llm

log = logging.getLogger(__name__)

WINDOW_MS = 10 * 60 * 1000
MAX_WORDS = 400
BATCH = 32


def line(m) -> str:
    who = "Me" if m["direction"] == "out" else (m["sender"] or "Them")
    text = m["body"]
    if m["body_en"]:
        text += f" (English: {m['body_en']})"
    return f"{who}: {text}"


def window(neighbours: list, centre: int) -> str:
    """Grows outward from the centre message, nearest first, until ~MAX_WORDS."""
    picked = {centre}
    words = len(line(neighbours[centre]).split())
    lo, hi = centre - 1, centre + 1
    while lo >= 0 or hi < len(neighbours):
        for i in (lo, hi):
            if 0 <= i < len(neighbours) and i not in picked:
                n = len(line(neighbours[i]).split())
                if words + n > MAX_WORDS:
                    return "\n".join(line(neighbours[j]) for j in sorted(picked))
                picked.add(i)
                words += n
        lo, hi = lo - 1, hi + 1
    return "\n".join(line(neighbours[j]) for j in sorted(picked))


def pending(conn, limit=None):
    # Wait for a message's own translation, so its English is in the vector.
    return conn.execute(
        "SELECT m.id, m.conversation_id, m.sent_at FROM messages m "
        "LEFT JOIN message_vec v ON v.message_id = m.id "
        "WHERE v.message_id IS NULL AND m.body != '' AND (m.body_en IS NOT NULL OR m.lang NOT IN ('uk', 'ru')) "
        "ORDER BY m.id" + (f" LIMIT {int(limit)}" if limit else "")).fetchall()


def run(conn, cfg, limit=None, should_stop=lambda: False) -> int:
    rows = pending(conn, limit)
    done = 0
    for start in range(0, len(rows), BATCH):
        if should_stop():
            break
        batch = rows[start:start + BATCH]
        texts = []
        for r in batch:
            near = conn.execute(
                "SELECT m.id, m.body, m.body_en, m.direction, c.display_name AS sender FROM messages m "
                "LEFT JOIN contacts c ON c.id = m.sender_contact_id "
                "WHERE m.conversation_id=? AND m.sent_at BETWEEN ? AND ? AND m.body != '' ORDER BY m.sent_at, m.id",
                (r["conversation_id"], r["sent_at"] - WINDOW_MS, r["sent_at"] + WINDOW_MS)).fetchall()
            centre = next(i for i, n in enumerate(near) if n["id"] == r["id"])
            texts.append(window(near, centre))
        vectors = llm.embed(cfg, texts)
        conn.executemany("INSERT INTO message_vec(message_id, embedding) VALUES (?, ?)",
                         [(r["id"], serialize_float32(v)) for r, v in zip(batch, vectors)])
        conn.commit()
        done += len(batch)
    return done
