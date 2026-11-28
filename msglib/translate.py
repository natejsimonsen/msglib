"""Language detection and Ukrainian/Russian → English translation.

Usable as a library: detect() and translate_text() don't touch the database; run() is the
resumable batch job over it.
"""

import logging
import re
import time
from functools import lru_cache

from . import llm

log = logging.getLogger(__name__)

CYRILLIC = re.compile(r"[Ѐ-ӿ]")
UKRAINIAN_ONLY = re.compile(r"[іїєґІЇЄҐ]")
RUSSIAN_ONLY = re.compile(r"[ыэъёЫЭЪЁ]")

SYSTEM = (
    "You translate text messages from Ukrainian (or Russian) into natural, casual English, "
    "as the sender would say it. Keep names, numbers, addresses, emoji and line breaks. "
    "Never add emoji, notes, quotes or explanations. Output ONLY the English translation."
)


@lru_cache(maxsize=1)
def _detector():
    from lingua import Language, LanguageDetectorBuilder
    return LanguageDetectorBuilder.from_languages(Language.ENGLISH, Language.UKRAINIAN, Language.RUSSIAN).build()


def detect(text: str) -> str:
    """'en', 'uk', 'ru', or 'und' (no text). Letters unique to one alphabet settle it outright."""
    if not text or not text.strip():
        return "und"
    if not CYRILLIC.search(text):
        return "en"
    if UKRAINIAN_ONLY.search(text):
        return "uk"
    if RUSSIAN_ONLY.search(text):
        return "ru"
    from lingua import Language
    lang = _detector().detect_language_of(text)
    return "ru" if lang == Language.RUSSIAN else "uk"


def translate_text(cfg, text: str, context: list[tuple[str, str]] = (), priority: int = llm.BULK) -> str:
    """[context]: earlier (speaker, text) pairs from the same chat, oldest first."""
    prompt = ""
    if context:
        prompt = "Earlier messages, for context only:\n" + "\n".join(f"{who}: {t}" for who, t in context) + "\n\n"
    prompt += f"Translate this message into English:\n{text}"
    resp = llm.chat(cfg, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                    model=cfg["models"]["translate"], temperature=cfg["models"]["translate_temperature"],
                    priority=priority)
    return resp.message.content.strip()


def speaker(row) -> str:
    return "Me" if row["direction"] == "out" else (row["sender"] or "Them")


def detect_all(conn) -> int:
    rows = conn.execute("SELECT id, body FROM messages WHERE lang IS NULL").fetchall()
    conn.executemany("UPDATE messages SET lang=? WHERE id=?", [(detect(r["body"]), r["id"]) for r in rows])
    conn.commit()
    return len(rows)


def run(conn, cfg, limit: int | None = None, should_stop=lambda: False) -> int:
    """Fills body_en for non-English messages. Each row commits on its own, so stopping
    halfway loses nothing and a restart picks up where it left off."""
    detect_all(conn)
    todo = conn.execute(
        "SELECT id, conversation_id, sent_at FROM messages WHERE body_en IS NULL AND lang IN ('uk', 'ru') "
        "ORDER BY conversation_id, sent_at" + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
    done = 0
    for row in todo:
        if should_stop():
            break
        msgs = conn.execute(
            "SELECT m.id, m.body, m.direction, c.display_name AS sender FROM messages m "
            "LEFT JOIN contacts c ON c.id = m.sender_contact_id "
            "WHERE m.conversation_id=? AND m.sent_at<=? AND m.body != '' AND m.id != ? "
            "ORDER BY m.sent_at DESC, m.id DESC LIMIT 5",
            (row["conversation_id"], row["sent_at"], row["id"])).fetchall()
        context = [(speaker(m), m["body"]) for m in reversed(msgs)]
        body = conn.execute("SELECT body FROM messages WHERE id=?", (row["id"],)).fetchone()["body"]
        t0 = time.time()
        english = translate_text(cfg, body, context)
        conn.execute("UPDATE messages SET body_en=? WHERE id=?", (english, row["id"]))
        conn.commit()
        done += 1
        log.debug("translated %d in %.1fs", row["id"], time.time() - t0)
    return done
