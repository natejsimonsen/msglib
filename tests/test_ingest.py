from msglib import db
from msglib.ingest import Importer, import_inbox, normalize

from .conftest import FIXTURE


def count(conn, sql="SELECT count(*) FROM messages", *args):
    return conn.execute(sql, args).fetchone()[0]


def test_counts(conn):
    # 24 rows: 1 draft dropped, 1 non-opted-in group dropped.
    assert count(conn) == 22
    assert count(conn, "SELECT count(*) FROM messages WHERE direction='out'") == 8
    assert count(conn, "SELECT count(*) FROM messages WHERE has_attachment=1") == 1
    assert count(conn, "SELECT count(*) FROM messages WHERE body LIKE '%draft%'") == 0


def test_conversations(conn):
    convs = {r["title"]: r for r in conn.execute("SELECT * FROM conversations")}
    assert set(convs) == {"Olena Test", "Mark Example", "Mark Example, Olena Test"}
    assert convs["Mark Example, Olena Test"]["is_group"] == 1
    # MMS with the owner's number in the address joins the SMS thread, not a fake group.
    olena = convs["Olena Test"]["id"]
    assert count(conn, "SELECT count(*) FROM messages WHERE conversation_id=?", olena) == 17
    assert convs["Olena Test"]["thread_key"] == "+12025550111"


def test_group_not_opted_in_is_recorded_without_text(conn):
    rows = conn.execute("SELECT * FROM skipped_groups").fetchall()
    assert [(r["title"], r["messages"]) for r in rows] == [("Mark Example, Taras Sample", 1)]
    assert count(conn, "SELECT count(*) FROM messages WHERE body LIKE '%Budget%'") == 0


def test_senders(conn):
    row = conn.execute("SELECT c.display_name FROM messages m JOIN contacts c ON c.id = m.sender_contact_id "
                       "WHERE m.body LIKE 'Hike on%'").fetchone()
    assert row[0] == "Mark Example"
    assert count(conn, "SELECT count(*) FROM messages WHERE direction='out' AND sender_contact_id IS NOT NULL") == 0


def test_idempotent(conn):
    before = count(conn)
    c = Importer(conn, "US", ["Olena Test, Mark Example"]).import_file(FIXTURE)
    assert (c.new, c.skipped) == (0, 22)
    assert count(conn) == before


def test_import_inbox_moves_files(cfg):
    conn = db.connect(cfg.db_path)
    [(name, counts)] = import_inbox(conn, cfg)
    assert counts.new == 22 and not list(cfg.inbox.iterdir())
    assert (cfg.processed / name).exists()
    assert count(conn, "SELECT count(*) FROM imported_files") == 1


def test_group_matching():
    from msglib.ingest import group_allowed
    assert group_allowed("Mark Example, Olena Test", ["olena test, mark example"])   # any order
    assert group_allowed("Mark Example, Olena Test", ["Olena"])                      # substring
    assert not group_allowed("Mark Example, Taras Sample", ["Olena"])
    assert not group_allowed("Mark Example, Olena Test", [])


def test_normalize():
    assert normalize("(202) 555-0111") == "+12025550111"
    assert normalize("+380 44 123 4567") == "+380441234567"
    assert normalize("Google") == "google"
