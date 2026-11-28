"""The question-answering agent: a tool-calling loop over the local model, answering only from
messages it retrieved, with every claim linked to its message."""

import calendar
import re
from datetime import date, datetime, timedelta

from . import llm
from .search import Filters, coverage_notes, fmt_time, rows_to_results, search, where

MAX_TOOL_CALLS = 6
CONTEXT_CHARS = 16000      # rough budget for tool results in the 8192-token window
CITE = re.compile(r"\(/?message/(\d+)\)")

SYSTEM = """You answer questions about the owner's own text-message history (mostly English and \
Ukrainian), using ONLY messages you retrieve with the tools. You know nothing about the owner's \
life beyond what the tools return, so ALWAYS call a tool before answering. You do have access to \
the owner's messages through these tools. Today is {today}.

Rules:
1. Cite every claim with the message it came from, as a markdown link right after the claim: \
[Sender, YYYY-MM-DD HH:MM](/message/ID), with the leading slash and the id the tool gave.
2. When the wording matters, quote a short bit of the original Ukrainian with the English next to it.
3. If the tools find nothing relevant, say plainly that you found nothing and suggest a better \
search (other words, names or dates). Never guess or fill gaps from general knowledge.
4. Resolve relative dates ("last week", "in the summer", "last spring") against today's date, pass \
them to the tools as date_from/date_to, and state the date range you used. Seasons: spring = \
Mar 1 to May 31, summer = Jun 1 to Aug 31, autumn = Sep 1 to Nov 30, winter = Dec 1 to end of Feb. \
"Last <season>" is the most recent one that has already ended; "this year" = Jan 1 to today.
5. If a tool reports that part of a chat may be missing, tell the user the library may be incomplete there.
6. Answer in English, unless the question is written in Ukrainian; then answer in Ukrainian.

{dates}

Search tips: search_messages matches meaning across both languages, so search in English. Use \
get_context to read around a hit, get_conversation for summaries of a period, list_contacts to \
find who someone is, and stats for "how often" questions. "Me" is the owner. Be concise."""

TOOLS = [
    {"type": "function", "function": {
        "name": "search_messages",
        "description": "Search all messages by meaning and keywords (works across English and Ukrainian). "
                       "Returns ranked messages with ids.",
        "parameters": {"type": "object", "required": ["query"], "properties": {
            "query": {"type": "string", "description": "What to look for, in English"},
            "contact": {"type": "string", "description": "Person's name, number or chat title (partial is fine)"},
            "date_from": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
            "date_to": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
            "direction": {"type": "string", "enum": ["in", "out"], "description": "in = received, out = sent by me"},
            "limit": {"type": "integer", "description": "Default 20, max 50"}}}}},
    {"type": "function", "function": {
        "name": "get_context",
        "description": "The messages around one message in its chat, in order.",
        "parameters": {"type": "object", "required": ["message_id"], "properties": {
            "message_id": {"type": "integer"},
            "before": {"type": "integer", "description": "Default 10"},
            "after": {"type": "integer", "description": "Default 10"}}}}},
    {"type": "function", "function": {
        "name": "get_conversation",
        "description": "One chat over a date range, in order. Use for summaries.",
        "parameters": {"type": "object", "required": ["contact", "date_from", "date_to"], "properties": {
            "contact": {"type": "string"},
            "date_from": {"type": "string", "description": "YYYY-MM-DD"},
            "date_to": {"type": "string", "description": "YYYY-MM-DD"},
            "limit": {"type": "integer", "description": "Max 200"}}}}},
    {"type": "function", "function": {
        "name": "list_contacts",
        "description": "Contacts with message counts and first and last message dates.",
        "parameters": {"type": "object", "properties": {
            "name_query": {"type": "string", "description": "Part of a name or number; empty for all"}}}}},
    {"type": "function", "function": {
        "name": "stats",
        "description": "Message counts over time (sent and received).",
        "parameters": {"type": "object", "required": ["group_by"], "properties": {
            "contact": {"type": "string"},
            "group_by": {"type": "string", "enum": ["day", "week", "month"]},
            "date_from": {"type": "string"}, "date_to": {"type": "string"}}}}},
]


def date_reference(today: date) -> str:
    """Ready-made ranges: small models get years wrong ("October" → two years ago)."""
    def rng(a, b):
        return f"{a:%Y-%m-%d} to {b:%Y-%m-%d}"

    def month(y, m):
        return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])

    lines = ["Date ranges to use (a month or season without a year means its most recent one):",
             f"- this year: {rng(date(today.year, 1, 1), today)}",
             f"- yesterday: {today - timedelta(days=1):%Y-%m-%d}",
             f"- last week: {rng(today - timedelta(days=today.weekday() + 7), today - timedelta(days=today.weekday() + 1))}",
             f"- this month: {rng(date(today.year, today.month, 1), today)}"]
    lm = (today.replace(day=1) - timedelta(days=1))
    lines.append(f"- last month: {rng(*month(lm.year, lm.month))}")
    for m in range(1, 13):
        y = today.year if m <= today.month else today.year - 1
        lines.append(f"- {calendar.month_name[m]}: {rng(*month(y, m))}")
    seasons = {"spring": (3, 5), "summer": (6, 8), "autumn/fall": (9, 11)}
    for name, (a, b) in seasons.items():
        y = today.year if today >= month(today.year, b)[1] else today.year - 1
        lines.append(f"- last {name}: {rng(month(y, a)[0], month(y, b)[1])}")
    wy = today.year - 1 if today.month < 3 else today.year     # the winter that ended this Feb
    lines.append(f"- last winter: {rng(date(wy - 1, 12, 1), month(wy, 2)[1])}")
    return "\n".join(lines)


def line(r: dict) -> str:
    text = r["text"] or ("[attachment]" if r["attachment"] else "")
    if r["attachment"] and r["text"]:
        text += " [+attachment]"
    s = f'[id {r["id"]}] {r["time"]} | chat "{r["conversation"]}" | {r["sender"]}: {text}'
    if r["english"]:
        s += f' | English: {r["english"]}'
    return s


class Tools:
    def __init__(self, conn, cfg):
        self.conn, self.cfg = conn, cfg
        self.seen: dict[int, dict] = {}   # every message shown to the model, for citation cards

    def _show(self, results, header="") -> str:
        for r in results:
            self.seen[r["id"]] = r
        notes = coverage_notes(self.conn, [r["conversation_id"] for r in results])
        body = "\n".join(line(r) for r in results) or "No messages found."
        return "\n".join(filter(None, [header, body, *[f"NOTE: {n}" for n in notes]]))

    def search_messages(self, query, contact=None, date_from=None, date_to=None, direction=None, limit=20):
        f = Filters(contact=contact, date_from=date_from, date_to=date_to, direction=direction)
        return self._show(search(self.conn, self.cfg, query, f, limit=int(limit or 20)))

    def get_context(self, message_id, before=10, after=10):
        m = self.conn.execute("SELECT conversation_id, sent_at FROM messages WHERE id=?", (int(message_id),)).fetchone()
        if not m:
            return f"No message with id {message_id}."
        q = "SELECT id FROM messages WHERE conversation_id=? AND (sent_at, id) {} (?, ?) ORDER BY sent_at {}, id {} LIMIT ?"
        args = (m["conversation_id"], m["sent_at"], int(message_id))
        older = [r[0] for r in self.conn.execute(q.format("<", "DESC", "DESC"), (*args, min(int(before), 50)))][::-1]
        newer = [r[0] for r in self.conn.execute(q.format(">", "ASC", "ASC"), (*args, min(int(after), 50)))]
        return self._show(rows_to_results(self.conn, older + [int(message_id)] + newer))

    def get_conversation(self, contact, date_from, date_to, limit=200):
        w, args = where(Filters(contact=contact, date_from=date_from, date_to=date_to))
        rows = self.conn.execute(f"SELECT m.id FROM messages m WHERE {w} ORDER BY m.sent_at, m.id", args).fetchall()
        ids = [r[0] for r in rows]
        limit = max(1, min(int(limit or 200), 200))
        header = f"{len(ids)} messages from {date_from} to {date_to}."
        if len(ids) > limit:
            header += f" Showing the first {limit}; ask for a narrower range for the rest."
        results = rows_to_results(self.conn, ids[:limit])
        out = self._show(results, header)
        if len(out) > CONTEXT_CHARS // 2:   # keep room for the answer
            cut = out[:CONTEXT_CHARS // 2].rsplit("\n", 1)[0]
            shown = cut.count("\n[id ")
            out = cut + f"\n… (cut for length after {shown} messages; ask for a narrower date range for the rest)"
        return out

    def list_contacts(self, name_query=""):
        like = f"%{name_query or ''}%"
        rows = self.conn.execute(
            "SELECT conv.title, count(m.id) AS n, min(m.sent_at) AS first, max(m.sent_at) AS last, conv.is_group "
            "FROM conversations conv JOIN messages m ON m.conversation_id = conv.id "
            "WHERE conv.title LIKE ? OR conv.id IN (SELECT cm.conversation_id FROM conversation_members cm "
            "JOIN contacts c ON c.id = cm.contact_id WHERE c.display_name LIKE ? OR c.phone_e164 LIKE ?) "
            "GROUP BY conv.id ORDER BY n DESC LIMIT 50", (like, like, like)).fetchall()
        if not rows:
            return "No matching contacts."
        return "\n".join(f'{"group " if r["is_group"] else ""}"{r["title"]}": {r["n"]} messages, '
                         f'{fmt_time(r["first"])[:10]} to {fmt_time(r["last"])[:10]}' for r in rows)

    def stats(self, group_by="month", contact=None, date_from=None, date_to=None):
        fmt = {"day": "%Y-%m-%d", "week": "%Y-W%W", "month": "%Y-%m"}.get(group_by, "%Y-%m")
        w, args = where(Filters(contact=contact, date_from=date_from, date_to=date_to))
        rows = self.conn.execute(
            f"SELECT strftime('{fmt}', m.sent_at / 1000, 'unixepoch', 'localtime') AS period, "
            f"sum(m.direction='in') AS received, sum(m.direction='out') AS sent FROM messages m WHERE {w} "
            f"GROUP BY period ORDER BY period", args).fetchall()
        if not rows:
            return "No messages in that range."
        return "period, received, sent\n" + "\n".join(f'{r["period"]}, {r["received"]}, {r["sent"]}' for r in rows)

    def call(self, name, args: dict) -> str:
        fn = getattr(self, name, None) if name in {t["function"]["name"] for t in TOOLS} else None
        if fn is None:
            return f"Unknown tool {name}."
        try:
            return fn(**{k: v for k, v in (args or {}).items() if v not in (None, "")})
        except TypeError as e:
            return f"Bad arguments for {name}: {e}"


def fit(messages):
    """Shrinks the oldest tool results when the conversation outgrows the context window."""
    def size():
        return sum(len(m.get("content") or "") for m in messages)
    for m in messages:
        if size() <= CONTEXT_CHARS:
            break
        if m["role"] == "tool" and len(m["content"]) > 600:
            m["content"] = m["content"][:600] + "\n… (older result shortened)"


def describe(name, args) -> str:
    return f"{name}({', '.join(f'{k}={v!r}' for k, v in (args or {}).items())})"


def ask(conn, cfg, question: str, today: datetime | None = None):
    """Yields ("tool", description), ("text", chunk) and finally ("cites", [message dicts])."""
    today = today or datetime.now()
    tools = Tools(conn, cfg)
    messages = [{"role": "system", "content": SYSTEM.format(today=today.strftime("%A, %Y-%m-%d"),
                                                             dates=date_reference(today.date()))},
                {"role": "user", "content": question}]
    calls = nudges = 0
    answer = ""
    while True:
        final = calls >= MAX_TOOL_CALLS
        if final:
            messages.append({"role": "user", "content": "No more tool calls. Answer now from what you found."})
        fit(messages)
        held = calls == 0   # until a tool has run, hold text back in case it answers without looking
        content, tool_calls = "", []
        for chunk in llm.chat(cfg, messages, model=cfg["models"]["agent"], temperature=cfg["models"]["agent_temperature"],
                              priority=llm.AGENT, tools=None if final else TOOLS, stream=True):
            if chunk.message.content:
                content += chunk.message.content
                if not held:
                    yield "text", chunk.message.content
            if chunk.message.tool_calls:
                tool_calls += chunk.message.tool_calls
        if not tool_calls and calls == 0 and nudges < 2:
            # Answered without looking. Drop it (nothing was shown yet) and make it search.
            nudges += 1
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": "You have not used any tool yet. Call the tools to look "
                             "in the messages first, then answer with citations."})
            continue
        if held and content:
            yield "text", content
        answer += content
        if not tool_calls:
            break
        messages.append({"role": "assistant", "content": content,
                         "tool_calls": [{"function": {"name": t.function.name, "arguments": t.function.arguments}}
                                        for t in tool_calls]})
        for t in tool_calls:
            if calls < MAX_TOOL_CALLS:
                calls += 1
                yield "tool", describe(t.function.name, t.function.arguments)
                result = tools.call(t.function.name, t.function.arguments)
            else:
                result = "Skipped: tool call limit reached."
            messages.append({"role": "tool", "tool_name": t.function.name, "content": result})
    cited = [int(i) for i in CITE.findall(answer)]
    # A citation written without its link still names the message by sender and time.
    cited += [i for i, r in tools.seen.items() if f'{r["sender"]}, {r["time"]}' in answer]
    cited = list(dict.fromkeys(cited))
    yield "cites", [tools.seen[i] for i in cited if i in tools.seen] or rows_to_results(conn, cited)


def answer(conn, cfg, question: str, today=None) -> tuple[str, list[dict], list[str]]:
    """Non-streaming helper: (answer text, cited messages, tool calls made)."""
    text, cites, used = "", [], []
    for kind, value in ask(conn, cfg, question, today):
        if kind == "text":
            text += value
        elif kind == "tool":
            used.append(value)
        else:
            cites = value
    return text, cites, used
