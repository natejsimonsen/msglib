"""`msglib sync`: pull new backups from the backup host, import, translate, embed, snapshot.

Only one sync runs at a time (a file lock). The large model is shared with the live
translator through its queue, where bulk work always waits behind live use.
"""

import fcntl
import logging
import shlex
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime

from . import db, embed, ingest, translate

log = logging.getLogger(__name__)

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]


class Busy(Exception):
    pass


@contextmanager
def sync_lock(cfg):
    cfg.root.mkdir(parents=True, exist_ok=True)
    with open(cfg.root / "sync.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("another sync is running")
        yield


def remote(cfg, command: str, check=True) -> str:
    out = subprocess.run([*SSH, cfg["backup"]["host"], command], capture_output=True, text=True, timeout=120)
    if check and out.returncode:
        raise RuntimeError(f"ssh {cfg['backup']['host']}: {out.stderr.strip()}")
    return out.stdout


def pull(conn, cfg) -> list[str]:
    """Copies backup files the library hasn't imported yet into inbox/. The originals stay on
    the backup host, which is the archive."""
    b = cfg["backup"]
    if not b["host"]:
        return []
    inbox = shlex.quote(b["inbox"])
    names = [n for n in remote(cfg, f"mkdir -p {inbox} && cd {inbox} && ls -1 sms-*.xml 2>/dev/null || true").split()
             if n.endswith(".xml")]
    done = {r[0] for r in conn.execute("SELECT name FROM imported_files")}
    new = [n for n in names if n not in done]
    cfg.inbox.mkdir(parents=True, exist_ok=True)
    for name in new:
        subprocess.run(["rsync", "-t", "--partial", "-e", " ".join(SSH),
                        f"{b['host']}:{b['inbox']}/{name}", str(cfg.inbox / name)], check=True, timeout=3600)
    return new


def snapshot(conn, cfg, force=False) -> str | None:
    """Once a day: a consistent copy of library.db, pushed to the backup host; old ones pruned."""
    b = cfg["backup"]
    if not b["host"]:
        return None
    name = f"library-{datetime.now():%Y%m%d}.db"
    snaps = shlex.quote(b["snapshots"])
    have = remote(cfg, f"mkdir -p {snaps} && ls -1 {snaps}").split()
    if name in have and not force:
        return None
    local = cfg.root / f".{name}"
    dest = sqlite3.connect(local)
    with dest:
        conn.backup(dest)
    dest.close()
    try:
        subprocess.run(["rsync", "-t", "-e", " ".join(SSH), str(local), f"{b['host']}:{b['snapshots']}/{name}"],
                       check=True, timeout=3600)
    finally:
        local.unlink(missing_ok=True)
    keep = int(b["keep_snapshots"])
    remote(cfg, f"cd {snaps} && ls -1 library-*.db | sort -r | tail -n +{keep + 1} | xargs -r rm --")
    return name


def sync(cfg, translate_limit=None, stop_after: float | None = None) -> dict:
    """[stop_after]: seconds; leaves the rest of a big backlog for the next run."""
    started = time.time()
    should_stop = (lambda: time.time() - started > stop_after) if stop_after else (lambda: False)
    with sync_lock(cfg):
        conn = db.connect(cfg.db_path)
        report = {}
        try:
            report["pulled"] = pull(conn, cfg)
        except Exception as e:   # backup host down: still process what's local
            log.warning("pull failed: %s", e)
            report["pull_error"] = str(e)
        imported = ingest.import_inbox(conn, cfg)
        report["imported"] = {name: vars(c) | {"group_titles": sorted(c.group_titles)} for name, c in imported}
        report["translated"] = translate.run(conn, cfg, translate_limit, should_stop)
        report["embedded"] = embed.run(conn, cfg, should_stop=should_stop)
        report["left"] = {
            "translate": conn.execute("SELECT count(*) FROM messages WHERE body_en IS NULL AND lang IN ('uk','ru')").fetchone()[0],
            "embed": len(embed.pending(conn)),
        }
        try:
            report["snapshot"] = snapshot(conn, cfg)
        except Exception as e:
            log.warning("snapshot failed: %s", e)
            report["snapshot_error"] = str(e)
        conn.close()
    report["seconds"] = round(time.time() - started, 1)
    log.info("sync: %s", report)
    return report
