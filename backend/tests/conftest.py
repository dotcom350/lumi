import os
import sys
import tempfile
from pathlib import Path

import pytest

_tmp = tempfile.mkdtemp(prefix="lumi-test-")
os.environ["LUMI_DATA_DIR"] = _tmp
os.environ["LUMI_ADMIN_PASSWORD"] = "test-password-123"
os.environ["LUMI_OLLAMA_URL"] = "http://ollama.test"
os.environ["LUMI_VOICE_ENGINE_URL"] = "http://voice.test"
os.environ["LUMI_DISCOVER_WARM"] = "0"
os.environ["LUMI_LOCAL_MUSIC_DIR"] = str(Path(_tmp) / "no-music")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def admin(client):
    r = client.post("/api/auth/login", json={"password": "test-password-123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture()
def device(client, admin):
    r = client.post("/api/admin/devices", json={"name": "Kitchen Display", "room": "Kitchen"}, headers=admin)
    assert r.status_code == 200, r.text
    body = r.json()
    return {"id": body["device"]["id"], "token": body["agent_token"]}
