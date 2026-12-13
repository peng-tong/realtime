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
    pass


class PlaybackBuffer:
    def __init__(self, max_bytes: int = OUTPUT_SAMPLE_RATE * 2 * 30) -> None:
        self._buffer = bytearray()
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    def append(self, data: bytes) -> None:
        with self._lock:
            self._buffer.extend(data)
            overflow = len(self._buffer) - self._max_bytes
            if overflow > 0:
                del self._buffer[:overflow]

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()

    def read(self, size: int) -> bytes:
        with self._lock:
            take = min(size, len(self._buffer))
            data = bytes(self._buffer[:take])
            if take:
                del self._buffer[:take]
        if len(data) < size:
            data += b"\x00" * (size - len(data))
        return data


class DuplexAudio:
    """16k PCM capture and 24k PCM playback using PortAudio raw streams."""

    def __init__(self, on_chunk: Callable[[bytes], None]) -> None:
        self._on_chunk = on_chunk
        self._input: sd.RawInputStream | None = None
        self._output: sd.RawOutputStream | None = None
        self._playback = PlaybackBuffer()
        self._closed = False

    @property
    def capturing(self) -> bool:
        return self._input is not None

    def start_playback(self) -> None:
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
        stream = self._input
        self._input = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def append_playback(self, data: bytes) -> None:
        self._playback.append(data)

    def clear_playback(self) -> None:
        self._playback.clear()

    def _input_callback(
        self,
        indata: object,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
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
        del time_info, status
        view = memoryview(outdata).cast("B")
        view[:] = self._playback.read(len(view))

    def stop(self) -> None:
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

