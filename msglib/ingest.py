"""Streams SMS Backup & Restore XML into the database. Re-importing a file changes nothing."""

import hashlib
import logging
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

import phonenumbers
from lxml import etree

log = logging.getLogger(__name__)

FROM, TO = "137", "151"   # <addr type="…"> in MMS


@dataclass
class Counts:
    new: int = 0
    skipped: int = 0          # already in the library
    failed: int = 0
    groups_skipped: int = 0   # group chats not opted in
    group_titles: set = field(default_factory=set)


def normalize(address: str, region: str = "US") -> str:
    """E.164 when it parses as a phone number; otherwise (short codes, emails) the raw text."""
    address = (address or "").strip()
    try:
        n = phonenumbers.parse(address, region)
        if phonenumbers.is_possible_number(n):
            return phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        pass
    return address.lower()


def fingerprint(thread_key: str, sent_at: int, direction: str, body: str) -> str:
    return hashlib.sha256(f"{thread_key}\x1f{sent_at}\x1f{direction}\x1f{body}".encode()).hexdigest()


def _name_set(s: str) -> set[str]:
    return {p.strip().casefold() for p in (s or "").split(",") if p.strip()}


def group_allowed(title: str, allow: list[str]) -> bool:
    """SB&R has no group names: a group's title is its members' names, "Ann, Bob". An entry
    matches as a substring of that title, or as the same names in any order."""
    t = (title or "").casefold()
    return any(a.strip() and (a.strip().casefold() in t or _name_set(a) == _name_set(title)) for a in allow)


def _names(contact_name: str, count: int) -> list[str | None]:
    """SB&R joins group names with ", " in address order; only trust it when the counts match."""
    if not contact_name or contact_name == "(Unknown)":
        return [None] * count
    parts = [p.strip() for p in contact_name.split(",")]
    return parts if len(parts) == count else [contact_name if count == 1 else None] * count


class Importer:
    def __init__(self, conn: sqlite3.Connection, region="US", group_chats=(), my_numbers=()):
        self.conn = conn
        self.region = region
        self.group_chats = list(group_chats)
        self.me = {normalize(n, region) for n in my_numbers}
        self.contacts: dict[str, int] = {}
        self.convs: dict[str, int] = {}

    def contact(self, number: str, name: str | None) -> int:
        if number in self.contacts:
            return self.contacts[number]
        row = self.conn.execute("SELECT id, display_name FROM contacts WHERE phone_e164=?", (number,)).fetchone()
        if row:
            cid = row["id"]
            if name and not row["display_name"]:
                self.conn.execute("UPDATE contacts SET display_name=? WHERE id=?", (name, cid))
        else:
            cid = self.conn.execute("INSERT INTO contacts(display_name, phone_e164) VALUES (?, ?)",
                                    (name, number)).lastrowid
        self.contacts[number] = cid
        return cid

    def known_name(self, number: str) -> str | None:
        row = self.conn.execute("SELECT display_name FROM contacts WHERE phone_e164=?", (number,)).fetchone()
        return row["display_name"] if row else None

    def conversation(self, members: list[tuple[str, str | None]], title: str | None) -> tuple[str, int]:
        key = "~".join(sorted({n for n, _ in members}))
        if key in self.convs:
            return key, self.convs[key]
        row = self.conn.execute("SELECT id FROM conversations WHERE thread_key=?", (key,)).fetchone()
        if row:
            conv = row["id"]
        else:
            conv = self.conn.execute("INSERT INTO conversations(thread_key, title, is_group) VALUES (?, ?, ?)",
                                     (key, title, int(len(members) > 1))).lastrowid
            for number, name in members:
                self.conn.execute("INSERT OR IGNORE INTO conversation_members VALUES (?, ?)",
                                  (conv, self.contact(number, name)))
        self.convs[key] = conv
        return key, conv

    def learn_me(self, path: Path):
        """The owner's number is the "from" on sent MMS. SB&R can list it among the
        participants, which would make a 1:1 chat look like a group."""
        for _, el in etree.iterparse(str(path), events=("end",), tag="mms", huge_tree=True, recover=True):
            if el.get("msg_box") == "2":
                for x in el.iterfind("addrs/addr"):
                    if x.get("type") == FROM and any(c.isdigit() for c in x.get("address", "")):
                        self.me.add(normalize(x.get("address"), self.region))
            el.clear()
            while el.getprevious() is not None:
                del el.getparent()[0]

    def import_file(self, path: Path) -> Counts:
        counts = Counts()
        source = Path(path).name
        self.learn_me(path)
        # iterparse + clear keeps memory flat on multi-hundred-MB files (media is base64 inline).
        for _, el in etree.iterparse(str(path), events=("end",), tag=("sms", "mms"), huge_tree=True, recover=True):
            try:
                self._one(el, source, counts)
            except Exception:
                counts.failed += 1
                log.exception("failed to import a <%s> from %s", el.tag, source)
            el.clear()
            while el.getprevious() is not None:
                del el.getparent()[0]
        self.conn.execute("INSERT OR REPLACE INTO imported_files VALUES (?, ?, ?, ?, ?)",
                          (source, int(time.time() * 1000), counts.new, counts.skipped, counts.failed))
        self.conn.commit()
        return counts

    def _one(self, el, source: str, counts: Counts):
        a = el.attrib
        sent_at = int(a.get("date", "0"))
        if el.tag == "sms":
            direction = {"1": "in", "2": "out"}.get(a.get("type"))
            if direction is None:          # drafts, outbox, failed
                return
            number = normalize(a.get("address", ""), self.region)
            members = [(number, _names(a.get("contact_name", ""), 1)[0])]
            body, attachment, sender = a.get("body", ""), False, number if direction == "in" else None
            title = members[0][1] or number
        else:
            direction = {"1": "in", "2": "out"}.get(a.get("msg_box"))
            if direction is None:
                return
            raw = [x for x in a.get("address", "").split("~") if x.strip()]
            numbers = [normalize(x, self.region) for x in raw]
            others = [n for n in dict.fromkeys(numbers) if n not in self.me]
            # Names line up with the address list either with or without the owner in it.
            names = _names(a.get("contact_name", ""), len(numbers))
            named = dict(zip(numbers, names))
            if not any(names):
                named = dict(zip(others, _names(a.get("contact_name", ""), len(others))))
            members = [(n, named.get(n) or self.known_name(n)) for n in others]
            numbers = others
            texts, attachment = [], False
            for part in el.iterfind("parts/part"):
                ct = part.get("ct", "")
                if ct == "text/plain":
                    texts.append(part.get("text", ""))
                elif ct not in ("application/smil",):
                    attachment = True
            body = "\n".join(t for t in texts if t)
            sender = None
            if direction == "in":
                frm = next((x.get("address") for x in el.iterfind("addrs/addr") if x.get("type") == FROM), None)
                sender = normalize(frm, self.region) if frm else (numbers[0] if len(numbers) == 1 else None)
            labels = [nm or n for n, nm in members]
            title = ", ".join(sorted(labels, key=str.casefold))
        if not members:
            counts.failed += 1
            return

        if len(members) > 1 and not group_allowed(title, self.group_chats):
            key = "~".join(sorted({n for n, _ in members}))
            self.conn.execute(
                "INSERT INTO skipped_groups VALUES (?, ?, 1) "
                "ON CONFLICT(thread_key) DO UPDATE SET messages = messages + 1, title = excluded.title",
                (key, title))
            counts.groups_skipped += 1
            counts.group_titles.add(title)
            return

        key, conv = self.conversation(members, title)
        fp = fingerprint(key, sent_at, direction, body)
        sender_id = None
        if sender:
            sender_id = self.contact(sender, dict(members).get(sender))
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO messages(fingerprint, conversation_id, sender_contact_id, direction, sent_at,"
            " body, has_attachment, source_file) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (fp, conv, sender_id, direction, sent_at, body, int(attachment), source))
        if cur.rowcount:
            counts.new += 1
        else:
            counts.skipped += 1


def import_inbox(conn, cfg) -> list[tuple[str, Counts]]:
    """Imports every sms-*.xml in inbox/, then moves it to processed/ (or deletes it when the
    backup host keeps the original)."""
    cfg.inbox.mkdir(parents=True, exist_ok=True)
    cfg.processed.mkdir(parents=True, exist_ok=True)
    imp = Importer(conn, cfg["import"]["default_region"], cfg["import"]["group_chats"],
                   cfg["import"].get("my_numbers", []))
    results = []
    for path in sorted(cfg.inbox.glob("sms-*.xml")):
        counts = imp.import_file(path)
        log.info("%s: new %d, skipped %d, failed %d, group msgs not opted in %d",
                 path.name, counts.new, counts.skipped, counts.failed, counts.groups_skipped)
        if cfg["backup"]["host"]:
            path.unlink()
        else:
            shutil.move(path, cfg.processed / path.name)
        results.append((path.name, counts))
    return results
