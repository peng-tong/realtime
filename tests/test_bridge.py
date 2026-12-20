import asyncio

from fastapi.testclient import TestClient

from realtime_assistant.config import Settings
from realtime_assistant.memory import SessionStore
from realtime_assistant.protocol import ProviderEvent
from realtime_assistant.server.app import create_app
from realtime_assistant.tools import get_current_time


class FakeProvider:
    def __init__(self) -> None:
        self.events: asyncio.Queue[ProviderEvent] = asyncio.Queue()
        self.texts: list[str] = []
        self.user_messages: list[str] = []
        self.system_messages: list[str] = []
        self.protocol_calls: list[str] = []
        self.closed = False

    async def connect(self) -> None:
        return None

    async def receive(self):
        while True:
            yield await self.events.get()

    async def send_audio(self, pcm: bytes) -> None:
        del pcm

    async def commit(self) -> None:
        return None

    async def cancel(self) -> None:
        return None

    async def create_response(self) -> None:
        self.protocol_calls.append("create_response")

    async def send_text(self, text: str) -> None:
        self.texts.append(text)
        await self.events.put(
            ProviderEvent(
                type="conversation.item.input_audio_transcription.completed",
                data={"item_id": "user_1", "transcript": text},
            )
        )
        await self.events.put(
            ProviderEvent(
                type="response.audio_transcript.delta",
                data={"item_id": "assistant_1", "delta": "收到"},
            )
        )
        await self.events.put(
            ProviderEvent(
                type="response.audio_transcript.done",
                data={"item_id": "assistant_1", "transcript": "收到"},
            )
        )
        await self.events.put(
            ProviderEvent(type="response.done", data={"response": {"status": "completed"}})
        )

    async def send_user_message(self, text: str) -> None:
        self.texts.append(text)
        self.user_messages.append(text)

    async def send_system_message(self, text: str) -> None:
        self.system_messages.append(text)

    async def send_tool_output(self, call_id: str, output: str) -> None:
        del call_id, output
        self.protocol_calls.append("tool_output")

    async def close(self) -> None:
        self.closed = True


class FakeHospitalRepository:
    def __init__(self) -> None:
        self.red_flags: list[dict[str, str]] = []

    def record_red_flag(self, **payload: str) -> None:
        self.red_flags.append(payload)


class FakeHospitalToolkit:
    def tools(self):
        return (get_current_time,)


class FakeHospitalService:
    def __init__(self) -> None:
        self.repository = FakeHospitalRepository()
        self.created: list[str] = []
        self.closed: list[str] = []

    def create_conversation(self, conversation_id: str) -> None:
        self.created.append(conversation_id)

    def build_toolkit(self, conversation_id: str) -> FakeHospitalToolkit:
        del conversation_id
        return FakeHospitalToolkit()

    def close_conversation(self, conversation_id: str) -> None:
        self.closed.append(conversation_id)


def test_text_message_round_trip_and_history() -> None:
    provider = FakeProvider()
    sessions = SessionStore()
    settings = Settings(_env_file=None, **{"DASHSCOPE_API_KEY": "test"})
    app = create_app(
        settings=settings,
        sessions=sessions,
        tools=[],
        provider_factory=lambda _config: provider,
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/conversation") as websocket:
        websocket.send_json({"type": "start", "voice": "longanqian"})
        ready = websocket.receive_json()
        assert ready["type"] == "ready"
        assert provider.texts == []

        websocket.send_json({"type": "text", "text": "你好"})
        seen: list[dict[str, object]] = []
        for _ in range(12):
            event = websocket.receive_json()
            seen.append(event)
            if (
                event.get("type") == "transcript"
                and event.get("role") == "assistant"
                and event.get("final")
            ):
                break

    assert provider.texts == ["你好"]
    assert any(
        item.get("type") == "transcript"
        and item.get("role") == "assistant"
        and item.get("text") == "收到"
        for item in seen
    )
    history = sessions.get(ready["session_id"]).snapshot()
    assert history == [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "收到"},
    ]


def test_hospital_red_flag_emits_alert_and_records_handoff() -> None:
    provider = FakeProvider()
    hospital = FakeHospitalService()
    settings = Settings(_env_file=None, **{"DASHSCOPE_API_KEY": "test"})
    app = create_app(
        settings=settings,
        sessions=SessionStore(),
        tools=[],
        hospital_service=hospital,  # type: ignore[arg-type]
        provider_factory=lambda _config: provider,
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/conversation") as websocket:
        websocket.send_json({"type": "start", "mode": "hospital"})
        ready = websocket.receive_json()
        assert ready["type"] == "ready"
        assert ready["mode"] == "hospital"
        assert ready["conversation_id"] == ready["session_id"]
        assert ready["hospital_name"] == "和安医院（虚构）"
        assert ready["tools"] == ["get_current_time"]

        websocket.send_json({"type": "text", "text": "孩子抽搐了"})
        seen: list[dict[str, object]] = []
        for _ in range(12):
            event = websocket.receive_json()
            seen.append(event)
            if event.get("type") == "safety_alert":
                break

    alert = next(item for item in seen if item.get("type") == "safety_alert")
    assert alert["code"] == "child_emergency"
    assert provider.user_messages == ["孩子抽搐了"]
    assert provider.system_messages
    assert "120" in provider.system_messages[0]
    assert hospital.repository.red_flags == [
        {
            "conversation_id": ready["session_id"],
            "text": "孩子抽搐了",
            "rule_code": "child_emergency",
        }
    ]
    assert hospital.created == [ready["session_id"]]


def test_tool_result_waits_for_response_done_before_continuing() -> None:
    provider = FakeProvider()
    settings = Settings(_env_file=None, **{"DASHSCOPE_API_KEY": "test"})
    app = create_app(
        settings=settings,
        sessions=SessionStore(),
        tools=[get_current_time],
        provider_factory=lambda _config: provider,
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/conversation") as websocket:
        websocket.send_json({"type": "start"})
        assert websocket.receive_json()["type"] == "ready"

        provider.events.put_nowait(
            ProviderEvent(
                type="response.function_call_arguments.done",
                data={
                    "call_id": "call_1",
                    "name": "get_current_time",
                    "arguments": '{"timezone":"Asia/Shanghai"}',
                },
            )
        )
        provider.events.put_nowait(
            ProviderEvent(
                type="response.done",
                data={"response": {"status": "completed"}},
            )
        )

        for _ in range(8):
            event = websocket.receive_json()
            if event.get("type") == "tool" and event.get("status") == "done":
                break

    assert provider.protocol_calls == ["tool_output", "create_response"]

