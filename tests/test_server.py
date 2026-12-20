from fastapi.testclient import TestClient

from realtime_assistant.config import Settings
from realtime_assistant.memory import SessionStore
from realtime_assistant.server.app import create_app


def test_missing_api_key_returns_fatal_error() -> None:
    settings = Settings(_env_file=None, **{"DASHSCOPE_API_KEY": ""})
    app = create_app(settings=settings, sessions=SessionStore(), tools=[])
    client = TestClient(app)

    with client.websocket_connect("/ws/conversation") as websocket:
        websocket.send_json({"type": "start", "voice": "longanqian"})
        event = websocket.receive_json()

    assert event["type"] == "error"
    assert event["code"] == "missing_api_key"
    assert event["fatal"] is True


def test_config_endpoint() -> None:
    settings = Settings(_env_file=None, **{"DASHSCOPE_API_KEY": "test"})
    app = create_app(settings=settings, sessions=SessionStore(), tools=[])
    client = TestClient(app)
    response = client.get("/api/config")
    assert response.status_code == 200
    assert response.json()["model"] == "qwen-audio-3.0-realtime-plus"


def test_hospital_config_is_ready_when_dsns_exist() -> None:
    settings = Settings(
        _env_file=None,
        **{
            "DASHSCOPE_API_KEY": "",
            "HOSPITAL_OPS_DSN": "postgresql://user:pass@127.0.0.1:15432/hospital_ops",
            "HOSPITAL_KB_DSN": "postgresql://user:pass@127.0.0.1:15432/hospital_kb",
        },
    )
    app = create_app(settings=settings, sessions=SessionStore(), tools=[])
    client = TestClient(app)
    payload = client.get("/api/config").json()
    assert payload["hospital"]["ready"] is True
    assert payload["default_mode"] == "hospital"
    assert "prepare_booking" in payload["hospital"]["tools"]

