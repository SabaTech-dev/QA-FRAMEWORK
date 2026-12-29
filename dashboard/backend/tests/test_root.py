from fastapi.testclient import TestClient

import main as dashboard_main


def test_root_omits_version():
    response = TestClient(dashboard_main.app).get("/")
    assert response.status_code == 200
    assert response.json() == {"message": "QA-Framework Dashboard API"}
