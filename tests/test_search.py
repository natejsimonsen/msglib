import pytest

from msglib.search import Filters, fts_query, fuse, search


def kw(conn, cfg, q, **f):
    return search(conn, cfg, q, Filters(**f), semantic_search=False)


def test_ukrainian_word_finds_ukrainian(conn, cfg):
    hits = kw(conn, cfg, "лікаря")
    assert [h["text"] for h in hits] == ["У мене завтра запис до лікаря о 10 ранку"]
    # Another form of the same word still matches (prefix on the stem).
    texts = [h["text"] for h in kw(conn, cfg, "візи")]
    assert len(texts) == 2 and any(t.startswith("Співбесіда на візу") for t in texts)


def test_contact_filter(conn, cfg):
    assert {h["conversation"] for h in kw(conn, cfg, "you")} == {"Mark Example"}
    # A contact filter covers their 1:1 chat and the groups they are in.
    assert [h["conversation"] for h in kw(conn, cfg, "hike", contact="Olena")] == ["Mark Example, Olena Test"]
    assert not kw(conn, cfg, "garage", contact="Olena")
    assert not kw(conn, cfg, "Києва", contact="Mark")
    assert kw(conn, cfg, "Києва", contact="+12025550111")


def test_date_and_direction_filters(conn, cfg):
    hits = kw(conn, cfg, "Києві Києва", date_from="2026-03-01", date_to="2026-03-31")
    assert len(hits) == 2 and all(h["time"].startswith("2026-03") for h in hits)
    assert not kw(conn, cfg, "Києва", date_from="2026-04-01")
    assert all(h["direction"] == "in" for h in kw(conn, cfg, "Києві Києва", direction="in"))
    assert not kw(conn, cfg, "garage", date_to="2026-01-31")


def test_result_fields(conn, cfg):
    h = kw(conn, cfg, "адреса")[0]
    assert h["sender"] == "Olena Test" and h["link"] == f"/message/{h['id']}"
    assert set(h) >= {"id", "conversation", "sender", "time", "text", "english"}


def test_fts_query_and_fusion():
    assert fts_query("запис до лікаря") == '"зап"* OR "до" OR "ліка"*'
    assert fuse([1, 2, 3], [3, 4]) [0] == 3


@pytest.mark.ollama
def test_meaning_search_crosses_languages(library):
    cfg, conn = library
    top = [h["text"] for h in search(conn, cfg, "doctor appointment", limit=5)]
    assert "У мене завтра запис до лікаря о 10 ранку" in top


@pytest.mark.ollama
def test_meaning_search_with_filters(library):
    cfg, conn = library
    hits = search(conn, cfg, "travel plans", Filters(contact="Mark"), limit=5)
    assert hits and all(h["conversation"].startswith("Mark") for h in hits)
