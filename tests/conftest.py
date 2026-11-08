import pytest

from lab.store import connect, migrate


@pytest.fixture
def db_file(tmp_path, monkeypatch):
    """A fresh, migrated database file; FISHBOWL_DB points at it."""
    path = tmp_path / "fishbowl.db"
    monkeypatch.setenv("FISHBOWL_DB", str(path))
    conn = connect(path)
    migrate(conn)
    conn.close()
    return path


@pytest.fixture
def db(db_file):
    conn = connect(db_file)
    yield conn
    conn.close()
