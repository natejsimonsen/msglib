from datetime import datetime

import pytest

from msglib import agent

TODAY = datetime(2026, 11, 28, 12, 0)

pytestmark = pytest.mark.ollama


def ask(library, question):
    cfg, conn = library
    text, cites, used = agent.answer(conn, cfg, question, today=TODAY)
    print(f"\nQ: {question}\nTOOLS: {used}\nA: {text}\nCITES: {[c['id'] for c in cites]}")
    return text, cites, used


def body(library, start):
    return library[1].execute("SELECT id FROM messages WHERE body LIKE ?", (start + "%",)).fetchone()[0]


def test_visa_appointment(library):
    text, cites, used = ask(library, "What did Olena say about her visa appointment?")
    ids = {c["id"] for c in cites}
    assert body(library, "Співбесіда на візу") in ids
    assert "15" in text and "October" in text
    assert used and len(used) <= agent.MAX_TOOL_CALLS


def test_summary_of_october(library):
    text, cites, _ = ask(library, "Summarize my chats with Olena from October.")
    assert cites and all(c["time"].startswith("2026-10") for c in cites)
    assert "visa" in text.lower()
    assert "2026-10-01" in text or "October 1" in text or "October 2026" in text   # states the range used


def test_first_talk_about_kyiv(library):
    text, cites, _ = ask(library, "When did we first talk about visiting Kyiv?")
    assert body(library, "Привіт! Ти вже був у Києві") in {c["id"] for c in cites} or \
        body(library, "Давай разом поїдемо") in {c["id"] for c in cites}
    assert "March" in text or "2026-03-14" in text


def test_address_last_spring(library):
    text, cites, _ = ask(library, "What's the address someone texted me last spring?")
    assert "Хрещатик" in text or "Khreshchatyk" in text
    assert body(library, "Моя нова адреса") in {c["id"] for c in cites}


def test_monthly_counts(library):
    text, _, used = ask(library, "How often have we been messaging each month this year? I mean me and Olena.")
    assert any(u.startswith("stats") for u in used)
    assert "October" in text or "2026-10" in text


def test_not_found(library):
    text, cites, _ = ask(library, "What did Olena say about her new puppy?")
    low = text.lower()
    assert any(p in low for p in ("no messages", "nothing", "couldn't find", "could not find", "didn't find",
                                  "did not find", "not find", "no mention", "found no"))
    assert "puppy" not in [c["text"] for c in cites]


def test_ukrainian_question_gets_ukrainian_answer(library):
    text, _, _ = ask(library, "Коли Олена отримала візу?")
    assert sum(1 for ch in text if "Ѐ" <= ch <= "ӿ") > len(text) / 4
