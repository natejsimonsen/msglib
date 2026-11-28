"""Writes tests/fixtures/sample-backup.xml: synthetic people and messages only (555 numbers).

Also `--big N_MB out.xml` writes a large file (with fake base64 media) for the memory test.
"""

import base64
import os
import sys
from datetime import datetime, timezone
from xml.sax.saxutils import quoteattr

ME = "+12025550100"
OLENA = ("+12025550111", "Olena Test")
MARK = ("+12025550122", "Mark Example")
TARAS = ("+12025550133", "Taras Sample")


def ms(s):  # "2026-10-03 14:22" (UTC)
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp() * 1000)


def sms(who, when, kind, body):
    num, name = who
    return (f'  <sms protocol="0" address={quoteattr(num)} date="{ms(when)}" type="{kind}" '
            f'body={quoteattr(body)} contact_name={quoteattr(name)} read="1" status="-1" />')


def mms(members, when, box, text=None, sender=None, picture=False, title=None):
    addrs = []
    if box == 2:
        addrs.append(f'<addr address="{ME}" type="137" charset="106" />')
        addrs += [f'<addr address="{n}" type="151" charset="106" />' for n, _ in members]
    else:
        addrs.append(f'<addr address="{sender[0]}" type="137" charset="106" />')
        addrs += [f'<addr address="{n}" type="151" charset="106" />' for n, _ in members if n != sender[0]]
        addrs.append(f'<addr address="{ME}" type="151" charset="106" />')
    parts = ['<part seq="-1" ct="application/smil" text="&lt;smil/&gt;" />']
    if picture:
        parts.append('<part seq="0" ct="image/jpeg" name="IMG.jpg" data="/9j/4AAQSkZJRg==" />')
    if text:
        parts.append(f'<part seq="0" ct="text/plain" text={quoteattr(text)} />')
    # SB&R lists the owner among the participants in some versions; include it to test that.
    address = "~".join([n for n, _ in members] + [ME])
    names = title or ", ".join(nm for _, nm in members)
    return (f'  <mms date="{ms(when)}" msg_box="{box}" address={quoteattr(address)} '
            f'contact_name={quoteattr(names)} read="1">\n    <parts>{"".join(parts)}</parts>\n'
            f'    <addrs>{"".join(addrs)}</addrs>\n  </mms>')


ROWS = [
    # Olena: mostly Ukrainian, 1:1
    sms(OLENA, "2026-03-14 18:05", 1, "Привіт! Ти вже був у Києві?"),
    sms(OLENA, "2026-03-14 18:07", 2, "Ні, ще ні. Хочу поїхати влітку"),
    sms(OLENA, "2026-03-14 18:09", 1, "Давай разом поїдемо до Києва в липні!"),
    sms(OLENA, "2026-04-20 09:30", 1, "Моя нова адреса: вулиця Хрещатик 22, квартира 5"),
    sms(OLENA, "2026-04-20 09:41", 2, "Дякую, записав"),
    sms(OLENA, "2026-05-02 12:00", 1, "ok"),
    sms(OLENA, "2026-06-11 20:15", 1, "Я сьогодні купила квитки на потяг"),
    sms(OLENA, "2026-09-29 08:10", 1, "У мене завтра запис до лікаря о 10 ранку"),
    sms(OLENA, "2026-09-29 08:12", 2, "Удачі! Напиши, як пройде"),
    sms(OLENA, "2026-10-03 14:22", 1, "Співбесіда на візу призначена на 15 жовтня в посольстві"),
    sms(OLENA, "2026-10-03 14:25", 2, "Чудово! Які документи потрібні?"),
    sms(OLENA, "2026-10-03 14:31", 1, "Паспорт, фото і довідка з роботи. Дуже хвилююся"),
    sms(OLENA, "2026-10-15 17:40", 1, "Візу схвалили!!! 🎉"),
    sms(OLENA, "2026-10-15 17:41", 2, "Вітаю!! Це чудова новина"),
    sms(OLENA, "2026-10-22 21:03", 1, "суперово"),
    mms([OLENA], "2026-10-22 21:05", 1, text="Подивись на це фото", sender=OLENA, picture=True),
    mms([OLENA], "2026-10-22 21:06", 2, text="Гарно!"),
    # Mark: English
    sms(MARK, "2026-02-10 10:00", 1, "Are we still on for the dentist carpool Tuesday?"),
    sms(MARK, "2026-02-10 10:05", 2, "Yes, I'll pick you up at 8"),
    sms(MARK, "2026-10-08 19:30", 1, "Did you finish the garage shelves?"),
    # Opted-in group
    mms([OLENA, MARK], "2026-08-01 15:00", 1, text="Hike on Saturday at 7am, meet at the trailhead",
        sender=MARK),
    mms([MARK, OLENA], "2026-08-01 15:02", 2, text="I'm in"),   # same group, other order
    # Group that is NOT opted in: must never be imported
    mms([MARK, TARAS], "2026-08-05 11:00", 1, text="Budget review moved to Friday", sender=TARAS),
    # A draft (type 3) is ignored
    sms(OLENA, "2026-10-23 08:00", 3, "unsent draft"),
]


def write_fixture(path):
    with open(path, "w", encoding="utf-8") as f:
        f.write("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>\n")
        f.write(f'<smses count="{len(ROWS)}">\n' + "\n".join(ROWS) + "\n</smses>\n")


def write_big(path, megabytes):
    blob = base64.b64encode(os.urandom(300_000)).decode()   # ~400 KB of fake media per picture
    with open(path, "w", encoding="utf-8") as f:
        f.write("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>\n<smses>\n")
        i = 0
        while f.tell() < megabytes * 1_000_000:
            i += 1
            when = 1_700_000_000_000 + i * 60_000
            if i % 50 == 0:
                f.write(f'  <mms date="{when}" msg_box="1" address="{OLENA[0]}" contact_name="Olena Test">'
                        f'<parts><part ct="image/jpeg" data="{blob}" /><part ct="text/plain" text="фото {i}" />'
                        f'</parts><addrs><addr address="{OLENA[0]}" type="137" /></addrs></mms>\n')
            else:
                f.write(f'  <sms address="{MARK[0]}" date="{when}" type="{1 + i % 2}" '
                        f'body="message number {i} привіт" contact_name="Mark Example" />\n')
        f.write("</smses>\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--big"]:
        write_big(sys.argv[3], int(sys.argv[2]))
    else:
        write_fixture(os.path.join(os.path.dirname(__file__), "..", "tests", "fixtures", "sample-backup.xml"))
