import time

import pytest

from msglib import translate
from msglib.translate import detect

SAMPLES = [
    "Привіт, як справи?", "Я вже вдома", "Купи, будь ласка, хліба і молока", "Завтра буде дощ",
    "Ти бачив мій телефон?", "Дякую за допомогу!", "Зустрінемось о шостій біля метро",
    "Мені треба записатися до лікаря", "Я дуже втомилася сьогодні", "Коли ти приїдеш?",
    "Не забудь про день народження мами", "Потяг запізнюється на годину", "Скинь мені адресу",
    "Як пройшла співбесіда?", "Я сумую за тобою", "Ціни в магазині знову виросли",
    "Давай подивимось фільм ввечері", "У мене болить голова", "Візу ще не дали", "Добраніч! 💤",
]


def test_detect():
    assert detect("Привіт, як справи?") == "uk"
    assert detect("Привет, как дела?") == "ru"
    assert detect("ok see you") == "en"
    assert detect("суперово") == "uk"
    assert detect("") == "und"


@pytest.mark.ollama
def test_speed(cfg):
    translate.translate_text(cfg, "Привіт")   # first call may reload the model
    t0 = time.time()
    out = [translate.translate_text(cfg, s) for s in SAMPLES]
    avg = (time.time() - t0) / len(SAMPLES)
    print(f"\naverage {avg:.2f}s per message")
    assert all(o and not translate.CYRILLIC.search(o) for o in out), out
    assert avg < 3


@pytest.mark.ollama
def test_resumable(conn, cfg):
    todo = "SELECT count(*) FROM messages WHERE body_en IS NULL AND lang IN ('uk', 'ru')"
    translate.detect_all(conn)
    total = conn.execute(todo).fetchone()[0]
    assert total == 16
    calls = []
    real = translate.translate_text
    translate.translate_text = lambda *a, **k: calls.append(a[1]) or real(*a, **k)
    try:
        assert translate.run(conn, cfg, should_stop=lambda: len(calls) >= 6) == 6   # "stopped" halfway
        assert conn.execute(todo).fetchone()[0] == total - 6
        calls.clear()
        assert translate.run(conn, cfg) == total - 6                                # restart: only the rest
        assert len(calls) == total - 6
    finally:
        translate.translate_text = real
    assert conn.execute(todo).fetchone()[0] == 0
    visa = conn.execute("SELECT body_en FROM messages WHERE body LIKE 'Співбесіда на візу%'").fetchone()[0]
    assert "visa" in visa.lower()
