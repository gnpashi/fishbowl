import pytest
from fastapi.testclient import TestClient

from lab import __version__
from lab.admin.app import app as admin_app
from lab.gateway.app import app as gateway_app


@pytest.mark.parametrize(("app", "service"), [(admin_app, "admin"), (gateway_app, "gateway")])
def test_health(app, service):
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": service, "version": __version__}
