from __future__ import annotations

import base64
import binascii
from typing import Any

from realtime_assistant.protocol import OutboundMessage, ProviderEvent


def _json(payload: dict[str, Any]) -> OutboundMessage:
    return OutboundMessage(kind="json", payload=payload)


def _state(name: str, detail: str | None = None) -> OutboundMessage:
    payload: dict[str, Any] = {"type": "state", "state": name}
    if detail:
        payload["detail"] = detail
    return _json(payload)


def _transcript(
    *,
    role: str,
    text: str,
    final: bool,
    mode: str,
    item_id: str | None = None,
) -> OutboundMessage:
    payload: dict[str, Any] = {
        "type": "transcript",
        "role": role,
        "text": text,
        "final": final,
        "mode": mode,
    }
    if item_id:
        payload["item_id"] = item_id
    return _json(payload)


def map_provider_event(event: ProviderEvent) -> list[OutboundMessage]:
    event_type = event.type
    data = event.data
    result: list[OutboundMessage] = []

    if event_type == "input_audio_buffer.speech_started":
        result.append(_json({"type": "speech_started"}))
        result.append(_state("listening", "user_speaking"))
        return result

    if event_type == "input_audio_buffer.speech_stopped":
        result.append(_state("thinking", "user_finished"))
        return result

    if event_type == "conversation.item.input_audio_transcription.delta":
        text = str(data.get("text") or "") + str(data.get("stash") or "")
        if text:
            result.append(
                _transcript(
                    role="user",
                    text=text,
                    final=False,
                    mode="replace",
                    item_id=_string_or_none(data.get("item_id")),
                )
            )
        return result

    if event_type == "conversation.item.input_audio_transcription.completed":
        text = str(data.get("transcript") or "")
        if text:
            result.append(
                _transcript(
                    role="user",
                    text=text,
                    final=True,
                    mode="replace",
                    item_id=_string_or_none(data.get("item_id")),
                )
            )
        return result

    if event_type == "conversation.item.input_audio_transcription.failed":
        result.append(
            _json(
                {
                    "type": "error",
                    "code": "transcription_failed",
                    "message": "语音转写失败，请再说一遍",
                    "fatal": False,
                }
            )
        )
        return result

    if event_type == "response.created":
        result.append(_state("thinking", "response_created"))
        return result

    if event_type == "response.audio.delta":
        encoded = data.get("delta")
        if isinstance(encoded, str) and encoded:
            try:
                audio = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                result.append(
                    _json(
                        {
                            "type": "error",
                            "code": "bad_audio_delta",
                            "message": "收到无法解码的音频片段",
                            "fatal": False,
                        }
                    )
                )
            else:
                result.append(OutboundMessage(kind="audio", payload=audio))
                result.append(_state("speaking", "assistant_audio"))
        return result

    if event_type == "response.audio_transcript.delta":
        delta = str(data.get("delta") or "")
        if delta:
            result.append(
                _transcript(
                    role="assistant",
                    text=delta,
                    final=False,
                    mode="append",
                    item_id=_string_or_none(data.get("item_id")),
                )
            )
        return result

    if event_type == "response.audio_transcript.done":
        text = str(data.get("transcript") or "")
        if text:
            result.append(
                _transcript(
                    role="assistant",
                    text=text,
                    final=True,
                    mode="replace",
                    item_id=_string_or_none(data.get("item_id")),
                )
            )
        return result

    if event_type == "response.text.delta":
        delta = str(data.get("delta") or "")
        if delta:
            result.append(
                _transcript(
                    role="assistant",
                    text=delta,
                    final=False,
                    mode="append",
                    item_id=_string_or_none(data.get("item_id")),
                )
            )
        return result

    if event_type == "response.text.done":
        text = str(data.get("text") or "")
        if text:
            result.append(
                _transcript(
                    role="assistant",
                    text=text,
                    final=True,
                    mode="replace",
                    item_id=_string_or_none(data.get("item_id")),
                )
            )
        return result

    if event_type == "response.done":
        response = data.get("response")
        status = "completed"
        if isinstance(response, dict):
            status = str(response.get("status") or "completed")
        result.append(_json({"type": "response_done", "status": status}))
        result.append(_state("listening", "response_done"))
        return result

    if event_type == "error":
        error = data.get("error")
        error = error if isinstance(error, dict) else {}
        error_type = str(error.get("type") or "provider_error")
        result.append(
            _json(
                {
                    "type": "error",
                    "code": str(error.get("code") or error_type),
                    "message": str(error.get("message") or "Qwen Realtime 返回错误"),
                    "fatal": error_type == "server_error",
                }
            )
        )
        return result

    return result


def _string_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None

