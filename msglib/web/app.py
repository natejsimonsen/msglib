"""Local web page: ask questions, read cited messages, scroll any chat by date."""

import json
import socket
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from .. import agent, config, db
from ..search import day_ms, rows_to_results

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
PAGE = 150


def create_app(cfg=None) -> FastAPI:
    cfg = cfg or config.load()
    app = FastAPI(title="msglib", docs_url=None, redoc_url=None, openapi_url=None)

    def conn():
        return db.connect(cfg.db_path)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        c = conn()
        chats = c.execute(
            "SELECT conv.id, conv.title, count(m.id) AS n, max(m.sent_at) AS last FROM conversations conv "
            "JOIN messages m ON m.conversation_id = conv.id GROUP BY conv.id ORDER BY last DESC LIMIT 30").fetchall()
        c.close()
        return templates.TemplateResponse(request, "index.html", {"chats": chats})

    @app.get("/ask")
    def ask(q: str = Query(..., min_length=1, max_length=2000)):
        def events():
            c = conn()
            try:
                for kind, value in agent.ask(c, cfg, q):
                    yield json.dumps({"t": kind, "v": value}, ensure_ascii=False) + "\n"
            except Exception as e:
                yield json.dumps({"t": "error", "v": str(e)}) + "\n"
            finally:
                c.close()
        return StreamingResponse(events(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/message/{mid}")
    def message(mid: int):
        c = conn()
        row = c.execute("SELECT conversation_id FROM messages WHERE id=?", (mid,)).fetchone()
        c.close()
        if not row:
            raise HTTPException(404, "No such message")
        return RedirectResponse(f"/conversation/{row[0]}?around={mid}#m{mid}", status_code=303)

    @app.get("/conversation/{cid}", response_class=HTMLResponse)
    def conversation(request: Request, cid: int, around: int | None = None, date: str | None = None,
                     before: int | None = None, after: int | None = None):
        c = conn()
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not conv:
            raise HTTPException(404, "No such chat")
        q = "SELECT id FROM messages WHERE conversation_id=? AND sent_at {} ? ORDER BY sent_at {}, id {} LIMIT ?"
        if around:
            t = c.execute("SELECT sent_at FROM messages WHERE id=?", (around,)).fetchone()
            pivot = t[0] if t else int(time.time() * 1000)
        elif date:
            pivot = day_ms(date)
        else:
            pivot = None
        if before:
            ids = [r[0] for r in c.execute(q.format("<", "DESC", "DESC"), (cid, before, PAGE))][::-1]
        elif after:
            ids = [r[0] for r in c.execute(q.format(">", "ASC", "ASC"), (cid, after, PAGE))]
        elif pivot is not None:
            ids = [r[0] for r in c.execute(q.format("<", "DESC", "DESC"), (cid, pivot, PAGE // 2))][::-1]
            ids += [r[0] for r in c.execute(q.format(">=", "ASC", "ASC"), (cid, pivot, PAGE // 2))]
        else:   # newest page
            ids = [r[0] for r in c.execute(q.format("<=", "DESC", "DESC"), (cid, 1 << 62, PAGE))][::-1]
        msgs = rows_to_results(c, ids)
        c.close()
        return templates.TemplateResponse(request, "conversation.html", {
            "conv": conv, "msgs": msgs, "highlight": around,
            "first": msgs[0]["sent_at"] if msgs else None, "last": msgs[-1]["sent_at"] if msgs else None,
            "day": (date or (msgs[0]["time"][:10] if msgs else datetime.now().strftime("%Y-%m-%d")))})

    return app


def serve(cfg=None):
    """Listens on each configured address (loopback + Tailscale), never on all interfaces."""
    import uvicorn
    cfg = cfg or config.load()
    hosts = [h for h in cfg["web"]["hosts"] if h not in ("0.0.0.0", "::", "")]
    port = int(cfg["web"]["port"])
    sockets = []
    for host in hosts:
        for attempt in range(60):   # the Tailscale address can appear a little after boot
            try:
                s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((host, port))
                sockets.append(s)
                break
            except OSError:
                s.close()
                time.sleep(5)
        else:
            raise SystemExit(f"could not listen on {host}:{port}")
    server = uvicorn.Server(uvicorn.Config(create_app(cfg), log_level="warning", access_log=False))
    server.run(sockets=sockets)
