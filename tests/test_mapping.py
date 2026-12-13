import base64

from realtime_assistant.protocol import ProviderEvent
from realtime_assistant.server.mapping import map_provider_event


def test_user_transcript_delta_is_snapshot() -> None:
    event = ProviderEvent(
        type="conversation.item.input_audio_transcription.delta",
        data={"item_id": "item_1", "text": "你好", "stash": "世界"},
    )
    mapped = map_provider_event(event)
    assert len(mapped) == 1
    payload = mapped[0].payload
    assert payload["role"] == "user"
    assert payload["text"] == "你好世界"
    assert payload["mode"] == "replace"
    assert payload["final"] is False


def test_assistant_transcript_delta_is_append() -> None:
    event = ProviderEvent(
        type="response.audio_transcript.delta",
        data={"item_id": "item_2", "delta": "你好"},
    )
    payload = map_provider_event(event)[0].payload
    assert payload["role"] == "assistant"
    assert payload["mode"] == "append"
    assert payload["text"] == "你好"


def test_audio_delta_becomes_bytes() -> None:
    audio = b"\x01\x02\x03\x04"
    event = ProviderEvent(
        type="response.audio.delta",
        data={"delta": base64.b64encode(audio).decode("ascii")},
    )
    mapped = map_provider_event(event)
    assert mapped[0].kind == "audio"
    assert mapped[0].payload == audio
    assert mapped[1].payload["state"] == "speaking"


def test_response_done_reports_status() -> None:
    event = ProviderEvent(
        type="response.done",
        data={"response": {"status": "cancelled"}},
    )
    mapped = map_provider_event(event)
    assert mapped[0].payload == {"type": "response_done", "status": "cancelled"}
    assert mapped[1].payload["state"] == "listening"


def test_error_fatality() -> None:
    event = ProviderEvent(
        type="error",
        data={
            "error": {
                "type": "server_error",
                "code": "internal_error",
                "message": "boom",
            }
        },
    )
    payload = map_provider_event(event)[0].payload
    assert payload["fatal"] is True
    assert payload["code"] == "internal_error"

