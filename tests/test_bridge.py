import asyncio

from fastapi.testclient import TestClient

from realtime_assistant.config import Settings
from realtime_assistant.memory import SessionStore
from realtime_assistant.protocol import ProviderEvent
from realtime_assistant.server.app import create_app


class FakeProvider:
    def __init__(self) -> None:
        self.events: asyncio.Queue[ProviderEvent] = asyncio.Queue()
        self.texts: list[str] = []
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
        return None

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

    async def send_tool_output(self, call_id: str, output: str) -> None:
        del call_id, output

    async def close(self) -> None:
        self.closed = True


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

