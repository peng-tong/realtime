"""基于 PortAudio 的桌面端双向 PCM 音频。

输入和输出使用不同采样率：麦克风采集 16 kHz，模型回复播放 24 kHz。
PortAudio 回调运行在实时音频线程，回调内只做复制/读取，不能执行网络或 UI 操作。
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import sounddevice as sd

from realtime_assistant.protocol import (
    INPUT_CHUNK_BYTES,
    INPUT_SAMPLE_RATE,
    OUTPUT_SAMPLE_RATE,
)


class AudioError(RuntimeError):
    """音频设备打开或启动失败时向 UI 抛出的可展示异常。"""

    pass


class PlaybackBuffer:
    """线程安全的 PCM 播放缓冲。

    默认最多保留 30 秒音频。网络突发时丢弃最旧数据，优先维持低延迟，避免
    播放进度越来越落后于实时对话。
    """

    def __init__(self, max_bytes: int = OUTPUT_SAMPLE_RATE * 2 * 30) -> None:
        self._buffer = bytearray()
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    def append(self, data: bytes) -> None:
        """追加下行音频，并裁掉超出上限的最旧部分。"""
        with self._lock:
            self._buffer.extend(data)
            overflow = len(self._buffer) - self._max_bytes
            if overflow > 0:
                del self._buffer[:overflow]

    def clear(self) -> None:
        """清空播放队列，用于打断和 ``playback_clear``。"""
        with self._lock:
            self._buffer.clear()

    def read(self, size: int) -> bytes:
        """读取一帧音频；不足时补静音，保证输出设备始终获得固定长度。"""
        with self._lock:
            take = min(size, len(self._buffer))
            data = bytes(self._buffer[:take])
            if take:
                del self._buffer[:take]
        if len(data) < size:
            data += b"\x00" * (size - len(data))
        return data


class DuplexAudio:
    """16 kHz PCM 采集与 24 kHz PCM 播放的 PortAudio 封装。"""

    def __init__(self, on_chunk: Callable[[bytes], None]) -> None:
        self._on_chunk = on_chunk
        self._input: sd.RawInputStream | None = None
        self._output: sd.RawOutputStream | None = None
        self._playback = PlaybackBuffer()
        self._closed = False

    @property
    def capturing(self) -> bool:
        """输入流存在即表示麦克风正在采集。"""
        return self._input is not None

    def start_playback(self) -> None:
        """打开并启动扬声器输出流。"""
        if self._output is not None:
            return
        try:
            self._output = sd.RawOutputStream(
                samplerate=OUTPUT_SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=OUTPUT_SAMPLE_RATE // 100,
                callback=self._output_callback,
            )
            self._output.start()
        except Exception as exc:
            self._output = None
            raise AudioError(f"无法打开扬声器：{exc}") from exc

    def start_capture(self) -> None:
        """打开并启动麦克风输入流；关闭后的实例不会重新打开。"""
        if self._input is not None or self._closed:
            return
        try:
            self._input = sd.RawInputStream(
                samplerate=INPUT_SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=INPUT_CHUNK_BYTES // 2,
                callback=self._input_callback,
            )
            self._input.start()
        except Exception as exc:
            self._input = None
            raise AudioError(f"无法打开麦克风：{exc}") from exc

    def stop_capture(self) -> None:
        """停止麦克风但保留扬声器和 WebSocket 会话，实现静音。"""
        stream = self._input
        self._input = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def append_playback(self, data: bytes) -> None:
        """追加网络收到的下行 PCM。"""
        self._playback.append(data)

    def clear_playback(self) -> None:
        """立即丢弃尚未播放的下行音频。"""
        self._playback.clear()

    def _input_callback(
        self,
        indata: object,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        """PortAudio 输入回调：把麦克风缓冲复制为 Python bytes 并上报。"""
        del time_info
        if status:
            return
        try:
            self._on_chunk(bytes(memoryview(indata).cast("B")))
        except Exception:
            pass

    def _output_callback(
        self,
        outdata: object,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        """PortAudio 输出回调：用播放缓冲填充驱动请求的全部字节。"""
        del time_info, status
        view = memoryview(outdata).cast("B")
        view[:] = self._playback.read(len(view))

    def stop(self) -> None:
        """关闭输入/输出流并清空播放缓冲，重复调用安全。"""
        self._closed = True
        self.stop_capture()
        stream = self._output
        self._output = None
        self._playback.clear()
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

