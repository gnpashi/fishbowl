import pytest

from lab.store import connect, migrate


@pytest.fixture(autouse=True)
def _no_host_extra_models(tmp_path, monkeypatch):
    """Models added from the UI live on the data disk; tests get their own (empty) file."""
    monkeypatch.setenv("FISHBOWL_EXTRA_MODELS", str(tmp_path / "models.json"))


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
