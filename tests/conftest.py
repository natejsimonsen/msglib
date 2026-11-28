import shutil
import urllib.request
from pathlib import Path

import pytest

from msglib import config, db
from msglib.ingest import Importer

FIXTURE = Path(__file__).parent / "fixtures" / "sample-backup.xml"


def ollama_up() -> bool:
    try:
        urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2)
        return True
    except OSError:
        return False


def pytest_collection_modifyitems(items):
    if not ollama_up():
        skip = pytest.mark.skip(reason="Ollama not running")
        for item in items:
            if "ollama" in item.keywords:
                item.add_marker(skip)


@pytest.fixture
def cfg(tmp_path):
    # Real config (models, GPU proxy token) but a throwaway library folder.
    c = config.load(overrides={"paths": {"root": str(tmp_path)}, "backup": {"host": ""},
                               "import": {"group_chats": ["Olena Test, Mark Example"], "default_region": "US"}})
    c.inbox.mkdir(parents=True)
    shutil.copy(FIXTURE, c.inbox / "sms-20261028.xml")
    return c


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.db_path)
    Importer(c, "US", ["Olena Test, Mark Example"]).import_file(FIXTURE)
    yield c
    c.close()


@pytest.fixture(scope="session")
def library(tmp_path_factory):
    """Fixture imported, translated and embedded once (slow: uses the local models)."""
    from msglib import embed, translate
    root = tmp_path_factory.mktemp("lib")
    c = config.load(overrides={"paths": {"root": str(root)}, "backup": {"host": ""}})
    conn = db.connect(c.db_path)
    Importer(conn, "US", ["Olena Test, Mark Example"]).import_file(FIXTURE)
    translate.run(conn, c)
    embed.run(conn, c)
    yield c, conn
    conn.close()
