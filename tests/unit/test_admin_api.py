def test_the_ui_is_always_revalidated_so_a_deploy_is_seen(db_file):
    from fastapi.testclient import TestClient

    from lab.admin.app import app

    with TestClient(app) as client:
        for path in ("/ui/", "/ui/app.js", "/ui/views/new/index.js"):
            r = client.get(path)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path


def test_health_says_which_commit_is_deployed(db_file, monkeypatch):
    from fastapi.testclient import TestClient

    from lab.admin.app import app

    monkeypatch.setenv("FISHBOWL_COMMIT", "abc1234")
    with TestClient(app) as client:
        assert client.get("/health").json()["commit"] == "abc1234"
