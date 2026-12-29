"""将 DashScope 事件转换为稳定的前端协议。

这里是厂商协议与项目 WebSocket 协议之间的防腐层。上游字段调整只需修改此
文件；前端继续消费 ``state``、``transcript``、``response_done`` 等稳定事件。
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from realtime_assistant.protocol import OutboundMessage, ProviderEvent


def _json(payload: dict[str, Any]) -> OutboundMessage:
    """构造 JSON 出站消息。"""
    return OutboundMessage(kind="json", payload=payload)


def _state(name: str, detail: str | None = None) -> OutboundMessage:
    """构造统一状态事件；``detail`` 只用于诊断，不参与状态判定。"""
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
    """构造字幕事件，区分增量追加和整段替换两种更新方式。"""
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
    """把单个上游事件映射为零到多条客户端消息。

    同一上游事件可能同时产生音频和状态，因此返回值始终是列表。
    """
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
        # Qwen 的 delta 是当前识别快照，前端应整体替换而不是追加。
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
        # 上游音频为 Base64；客户端协议直接传输解码后的 PCM 字节。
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
        # 助手字幕是真正的增量，前端按 append 方式累加。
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
        # 无论正常完成还是取消，都先通知前端本轮结束，再回到监听状态。
        response = data.get("response")
        status = "completed"
        if isinstance(response, dict):
            status = str(response.get("status") or "completed")
        result.append(_json({"type": "response_done", "status": status}))
        result.append(_state("listening", "response_done"))
        return result

    if event_type == "error":
        # 只有上游 server_error 被视为致命错误，其余错误允许会话继续。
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
    """只保留非空字符串，避免把非字符串字段透传给前端。"""
    return value if isinstance(value, str) and value else None

