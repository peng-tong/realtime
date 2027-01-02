"""桌面端与本地 FastAPI 后端之间的线程化 WebSocket 客户端。

asyncio 事件循环运行在独立线程中；Tkinter 主线程通过线程安全方法投递消息。
所有接收事件通过 ``on_event`` 回调交给 UI 的事件队列，避免跨线程操作控件。
"""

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
    """线程化 WebSocket 客户端，UI 线程不会阻塞在 asyncio 事件循环上。"""

    def __init__(self, on_event: EventSink) -> None:
        self._on_event = on_event
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._ws: websockets.ClientConnection | None = None
        self._audio_queue: asyncio.Queue[bytes | None] | None = None
        self._closing = threading.Event()

    def start(self, url: str, start_payload: dict[str, Any]) -> None:
        """启动后台线程和事件循环；重复启动会被忽略。"""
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
        """后台线程入口，创建并运行该客户端专用的 asyncio 循环。"""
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
        """连接后端、发送首包，并持续把下行消息投递给 UI 事件队列。"""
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

        # 32 个 100 ms 分片约 3.2 秒；队列满时丢弃最旧数据以保持实时性。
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
        """顺序发送上行音频；``None`` 是发送任务退出哨兵。"""
        if self._ws is None or self._audio_queue is None:
            return
        while True:
            data = await self._audio_queue.get()
            if data is None:
                return
            await self._ws.send(data)

    def send_audio(self, data: bytes) -> None:
        """从任意线程安全地投递一帧 PCM。"""
        loop = self._loop
        if loop is None or self._closing.is_set():
            return
        try:
            loop.call_soon_threadsafe(self._enqueue_audio, data)
        except RuntimeError:
            pass

    def _enqueue_audio(self, data: bytes) -> None:
        """在 asyncio 线程中入队；队列满时先淘汰一帧旧音频。"""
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
        """从任意线程投递 JSON 控制命令。"""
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
        """请求关闭连接，并等待后台线程短暂退出。"""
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

