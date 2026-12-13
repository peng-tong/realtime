from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed

logger = logging.getLogger(__name__)

EventSink = Callable[[dict[str, Any] | bytes], None]


class BackendClient:
    """Threaded WebSocket client. The UI thread never blocks on asyncio."""

    def __init__(self, on_event: EventSink) -> None:
        self._on_event = on_event
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._ws: websockets.ClientConnection | None = None
        self._audio_queue: asyncio.Queue[bytes | None] | None = None
        self._closing = threading.Event()

    def start(self, url: str, start_payload: dict[str, Any]) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._thread_main,
            args=(url, start_payload),
            name="realtime-backend-client",
            daemon=True,
        )
        self._thread.start()
        self._loop_ready.wait(timeout=2)

    def _thread_main(self, url: str, start_payload: dict[str, Any]) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        self._loop_ready.set()
        try:
            loop.run_until_complete(self._main(url, start_payload))
        except Exception as exc:
            logger.exception("Backend client failed")
            self._on_event({"type": "transport_error", "message": str(exc)})
            self._on_event({"type": "transport_closed", "reason": str(exc)})
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            finally:
                loop.close()
                self._loop = None

    async def _main(self, url: str, start_payload: dict[str, Any]) -> None:
        try:
            self._ws = await websockets.connect(
                url,
                open_timeout=10,
                close_timeout=5,
                max_size=None,
                compression=None,
                ping_interval=20,
                ping_timeout=20,
            )
        except Exception as exc:
            self._on_event({"type": "transport_error", "message": str(exc)})
            self._on_event({"type": "transport_closed", "reason": str(exc)})
            return

        if self._closing.is_set():
            await self._ws.close()
            return

        self._audio_queue = asyncio.Queue(maxsize=32)
        await self._ws.send(json.dumps(start_payload, ensure_ascii=False))
        sender_task = asyncio.create_task(self._audio_sender(), name="audio-sender")
        try:
            async for message in self._ws:
                if isinstance(message, bytes):
                    self._on_event(message)
                    continue
                try:
                    event = json.loads(message)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    self._on_event(event)
        except ConnectionClosed as exc:
            if not self._closing.is_set():
                self._on_event({"type": "transport_closed", "reason": str(exc)})
        finally:
            sender_task.cancel()
            await asyncio.gather(sender_task, return_exceptions=True)
            if not self._closing.is_set():
                self._on_event({"type": "transport_closed", "reason": "connection ended"})

    async def _audio_sender(self) -> None:
        if self._ws is None or self._audio_queue is None:
            return
        while True:
            data = await self._audio_queue.get()
            if data is None:
                return
            await self._ws.send(data)

    def send_audio(self, data: bytes) -> None:
        loop = self._loop
        if loop is None or self._closing.is_set():
            return
        try:
            loop.call_soon_threadsafe(self._enqueue_audio, data)
        except RuntimeError:
            pass

    def _enqueue_audio(self, data: bytes) -> None:
        queue = self._audio_queue
        if queue is None:
            return
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(data)
        except asyncio.QueueFull:
            pass

    def send_json(self, payload: dict[str, Any]) -> None:
        loop = self._loop
        ws = self._ws
        if loop is None or ws is None or self._closing.is_set():
            return
        try:
            asyncio.run_coroutine_threadsafe(
                ws.send(json.dumps(payload, ensure_ascii=False)), loop
            )
        except RuntimeError:
            pass

    def stop(self) -> None:
        self._closing.set()
        loop = self._loop
        ws = self._ws
        if loop is None:
            return
        if ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.close(), loop)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)

