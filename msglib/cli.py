"""msglib sync | ask | search | stats | groups | import | doctor | web"""

import argparse
import json
import logging
import subprocess
import sys
import time
import urllib.request

from . import config, db


def cmd_sync(cfg, a):
    from .jobs import Busy, sync
    try:
        report = sync(cfg, stop_after=a.max_minutes * 60 if a.max_minutes else None)
    except Busy as e:
        print(e)
        return 0
    print(json.dumps(report, ensure_ascii=False, indent=2))


def cmd_import(cfg, a):
    from .ingest import Importer
    conn = db.connect(cfg.db_path)
    imp = Importer(conn, cfg["import"]["default_region"], cfg["import"]["group_chats"], cfg["import"]["my_numbers"])
    for path in a.files:
        c = imp.import_file(path)
        print(f"{path}: new {c.new}, skipped {c.skipped}, failed {c.failed}, group msgs not opted in {c.groups_skipped}")


def cmd_ask(cfg, a):
    from .agent import ask
    conn = db.connect(cfg.db_path)
    cites = []
    for kind, value in ask(conn, cfg, " ".join(a.question)):
        if kind == "tool":
            print(f"\033[2m→ {value}\033[0m", file=sys.stderr)
        elif kind == "text":
            print(value, end="", flush=True)
        else:
            cites = value
    print()
    if cites:
        print("\nCited:")
        for m in cites:
            print(f"  #{m['id']} {m['time']} {m['sender']}: {m['text'][:90]}")
            if m["english"]:
                print(f"      EN: {m['english'][:90]}")


def cmd_search(cfg, a):
    from .search import Filters, search
    conn = db.connect(cfg.db_path)
    f = Filters(contact=a.contact, date_from=a.date_from, date_to=a.date_to, direction=a.direction)
    for m in search(conn, cfg, " ".join(a.query), f, a.limit, semantic_search=not a.keyword):
        print(f"#{m['id']} {m['time']} [{m['conversation']}] {m['sender']}: {m['text']}")
        if m["english"]:
            print(f"    EN: {m['english']}")


def cmd_stats(cfg, a):
    conn = db.connect(cfg.db_path)
    counts = {
        "messages": "SELECT count(*) FROM messages",
        "chats": "SELECT count(*) FROM conversations",
        "to translate": "SELECT count(*) FROM messages WHERE body_en IS NULL AND lang IN ('uk', 'ru')",
        "to embed": "SELECT count(*) FROM messages m LEFT JOIN message_vec v ON v.message_id = m.id "
                    "WHERE v.message_id IS NULL AND m.body != ''",
        "files": "SELECT count(*) FROM imported_files",
    }
    for label, sql in counts.items():
        print(f"{label:13} {conn.execute(sql).fetchone()[0]}")
    for r in conn.execute("SELECT strftime('%Y-%m', sent_at / 1000, 'unixepoch', 'localtime') AS m, count(*) AS n "
                          "FROM messages GROUP BY m ORDER BY m DESC LIMIT 12"):
        print(f"  {r['m']}  {r['n']}")


def cmd_groups(cfg, a):
    conn = db.connect(cfg.db_path)
    rows = conn.execute("SELECT title, messages FROM skipped_groups ORDER BY messages DESC").fetchall()
    if not rows:
        print("No group chats were skipped.")
    for r in rows:
        print(f"{r['messages']:6}  {r['title']}")
    if rows:
        print('\nTo include one, add its title to [import] group_chats in config.toml, then re-import\n'
              '(msglib import FILE, or put the file back in inbox/). Text of skipped groups is never stored.')


def check(ok, label, detail=""):
    print(f"{'✓' if ok else '✗'} {label}{(': ' + detail) if detail else ''}")
    return ok


def cmd_doctor(cfg, a):
    from . import llm
    ok = True
    try:
        tags = json.load(urllib.request.urlopen(cfg["ollama"]["url"] + "/api/tags", timeout=5))
        have = {m["name"] for m in tags["models"]} | {m["name"].removesuffix(":latest") for m in tags["models"]}
        ok &= check(True, "Ollama running", cfg["ollama"]["url"])
    except OSError as e:
        return check(False, "Ollama running", str(e))
    for role in ("agent", "translate", "embed"):
        ok &= check(cfg["models"][role] in have, f"{role} model pulled", cfg["models"][role])
    try:
        t0 = time.time()
        r = llm.chat(cfg, [{"role": "user", "content": "Reply with OK."}], model=cfg["models"]["agent"],
                     temperature=0, priority=llm.AGENT)
        via = "via translator queue" if cfg["gpu"]["url"] else "direct"
        ok &= check(bool(r.message.content.strip()), "chat model answers", f"{time.time() - t0:.1f}s, {via}")
    except Exception as e:
        ok &= check(False, "chat model answers", str(e))
    try:
        v = llm.embed(cfg, ["тест"])[0]
        ok &= check(len(v) == db.EMBED_DIM, "embedding model answers", f"{len(v)} dims")
    except Exception as e:
        ok &= check(False, "embedding model answers", str(e))
    try:
        conn = db.connect(cfg.db_path)
        n = conn.execute("SELECT count(*) FROM messages").fetchone()[0]
        ok &= check(True, "database opens", f"{cfg.db_path} ({n} messages)")
    except Exception as e:
        ok &= check(False, "database opens", str(e))
    icloud = any(p in str(cfg.root.resolve()) for p in ("Mobile Documents", "/Library/CloudStorage"))
    ok &= check(not icloud, "library not in a synced cloud folder", str(cfg.root))
    if cfg["backup"]["host"]:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", cfg["backup"]["host"], "true"],
                           capture_output=True, text=True)
        ok &= check(r.returncode == 0, "backup host reachable", cfg["backup"]["host"] + (f" ({r.stderr.strip()})" if r.returncode else ""))
    out = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True).stdout
    ours = {"11434", str(cfg["web"]["port"]), "8787"}
    public = [l for l in out.splitlines()[1:] if l.split()[8].rsplit(":", 1)[0] in ("*", "0.0.0.0", "[::]")]
    mine = [l for l in public if l.split()[8].rsplit(":", 1)[1] in ours]
    ok &= check(not mine, "msglib, Ollama and translator not on a public interface",
                "; ".join(" ".join(l.split()[i] for i in (0, 8)) for l in mine))
    others = sorted({f"{l.split()[0]} {l.split()[8]}" for l in public if l not in mine})
    if others:
        print(f"  note: other apps listen on all interfaces: {', '.join(others)}")
    return 0 if ok else 1


def cmd_web(cfg, a):
    from .web.app import serve
    serve(cfg)


def main(argv=None):
    p = argparse.ArgumentParser(prog="msglib", description="Local, private message library")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="pull backups, import, translate, embed, snapshot")
    s.add_argument("--max-minutes", type=float, default=25, help="leave the rest of a backlog for next time (0 = no limit)")
    s = sub.add_parser("import", help="import backup files directly")
    s.add_argument("files", nargs="+")
    s = sub.add_parser("ask", help="ask a question")
    s.add_argument("question", nargs="+")
    s = sub.add_parser("search", help="search messages")
    s.add_argument("query", nargs="+")
    s.add_argument("--contact"), s.add_argument("--from", dest="date_from"), s.add_argument("--to", dest="date_to")
    s.add_argument("--direction", choices=["in", "out"]), s.add_argument("--limit", type=int, default=20)
    s.add_argument("--keyword", action="store_true", help="keywords only (no embeddings)")
    sub.add_parser("stats", help="library counts")
    sub.add_parser("groups", help="group chats that were skipped (not opted in)")
    sub.add_parser("doctor", help="check models, database, backup host and network exposure")
    sub.add_parser("web", help="run the web interface")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = config.load()
    return globals()[f"cmd_{a.cmd}"](cfg, a) or 0


if __name__ == "__main__":
    sys.exit(main())
