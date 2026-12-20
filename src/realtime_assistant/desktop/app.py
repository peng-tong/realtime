from __future__ import annotations

import logging
import os
import queue
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx

from realtime_assistant.desktop.audio import AudioError, DuplexAudio
from realtime_assistant.desktop.client import BackendClient

logger = logging.getLogger(__name__)

BG = "#F4F6F7"
PANEL = "#FFFFFF"
TEXT = "#1F2937"
MUTED = "#6B7280"
ACCENT = "#0F766E"
ACCENT_HOVER = "#115E59"
USER = "#1D4ED8"
ASSISTANT = "#0F766E"
SYSTEM = "#8A5A16"
ERROR = "#B91C1C"


class DesktopApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("医院智能客服（演示）")
        self.root.geometry("980x680")
        self.root.minsize(760, 560)
        self.root.configure(bg=BG)

        self.backend_url = (
            os.getenv("REALTIME_BACKEND_URL") or "http://127.0.0.1:8000"
        ).rstrip("/")
        self.config: dict[str, Any] = {}
        self.events: queue.Queue[dict[str, Any] | bytes] = queue.Queue()
        self.client: BackendClient | None = None
        self.audio: DuplexAudio | None = None
        self.connected = False
        self.muted = False
        self.messages: list[dict[str, Any]] = []
        self.message_index: dict[str, dict[str, Any]] = {}
        self.current_key: dict[str, str | None] = {"user": None, "assistant": None}
        self.current_mode = ""
        self.mode_var = tk.StringVar()

        self._configure_style()
        self._build_ui()
        self._load_config()
        self.root.after(50, self._drain_events)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 18, "bold"))
        style.configure("Subtitle.TLabel", foreground=MUTED, font=("Microsoft YaHei UI", 9))
        style.configure(
            "Demo.TLabel",
            foreground=SYSTEM,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        style.configure("Role.TLabel", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(14, 7))
        style.configure("Primary.TButton", foreground="#FFFFFF", background=ACCENT)
        style.map(
            "Primary.TButton",
            background=[("active", ACCENT_HOVER), ("disabled", "#9CA3AF")],
            foreground=[("disabled", "#F3F4F6")],
        )
        style.configure("TCombobox", padding=6)

    def _build_ui(self) -> None:
        header = ttk.Frame(self.root, padding=(24, 18, 24, 12))
        header.pack(fill="x")
        header.columnconfigure(0, weight=1)

        title_box = ttk.Frame(header)
        title_box.grid(row=0, column=0, sticky="w")
        self.title_label = ttk.Label(
            title_box, text="实时语音助手", style="Title.TLabel"
        )
        self.title_label.pack(anchor="w")
        self.model_label = ttk.Label(
            title_box,
            text="正在读取服务端配置",
            style="Subtitle.TLabel",
        )
        self.model_label.pack(anchor="w", pady=(3, 0))
        self.demo_label = ttk.Label(
            title_box,
            text="演示数据：医院、医生、排班和预约均为虚构，不提供真实医疗服务",
            style="Demo.TLabel",
        )
        self.demo_label.pack(anchor="w", pady=(5, 0))

        status_box = ttk.Frame(header)
        status_box.grid(row=0, column=1, sticky="e")
        self.status_dot = tk.Canvas(
            status_box, width=12, height=12, bg=BG, highlightthickness=0
        )
        self.status_dot.pack(side="left", padx=(0, 7))
        self.status_dot_id = self.status_dot.create_oval(2, 2, 10, 10, fill="#9CA3AF", outline="")
        self.status_label = ttk.Label(
            status_box, text="未连接", font=("Microsoft YaHei UI", 10, "bold")
        )
        self.status_label.pack(side="left")

        body = ttk.Frame(self.root, padding=(24, 0, 24, 12))
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

        transcript_shell = tk.Frame(
            body,
            bg=PANEL,
            highlightthickness=1,
            highlightbackground="#E5E7EB",
        )
        transcript_shell.grid(row=0, column=0, sticky="nsew")
        transcript_shell.rowconfigure(0, weight=1)
        transcript_shell.columnconfigure(0, weight=1)

        self.transcript = tk.Text(
            transcript_shell,
            wrap="word",
            bg=PANEL,
            fg=TEXT,
            relief="flat",
            padx=22,
            pady=18,
            spacing1=4,
            spacing3=10,
            font=("Microsoft YaHei UI", 11),
            state="disabled",
            cursor="arrow",
        )
        self.transcript.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(transcript_shell, command=self.transcript.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.transcript.configure(yscrollcommand=scrollbar.set)
        self.transcript.tag_configure(
            "user_role", foreground=USER, font=("Microsoft YaHei UI", 10, "bold")
        )
        self.transcript.tag_configure(
            "assistant_role", foreground=ASSISTANT, font=("Microsoft YaHei UI", 10, "bold")
        )
        self.transcript.tag_configure(
            "system_role", foreground=SYSTEM, font=("Microsoft YaHei UI", 9, "bold")
        )
        self.transcript.tag_configure(
            "content", foreground=TEXT, font=("Microsoft YaHei UI", 11)
        )
        self.transcript.tag_configure(
            "system_content", foreground=MUTED, font=("Microsoft YaHei UI", 9)
        )
        self._render_transcript()

        controls = ttk.Frame(self.root, padding=(24, 0, 24, 14))
        controls.columnconfigure(7, weight=1)

        self.connect_button = tk.Button(
            controls,
            text="开始通话",
            command=self._toggle_call,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground=ACCENT_HOVER,
            activeforeground="#FFFFFF",
            disabledforeground="#E5E7EB",
            relief="flat",
            bd=0,
            padx=16,
            pady=8,
            cursor="hand2",
            font=("Microsoft YaHei UI", 10),
        )
        self.connect_button.grid(row=0, column=0, padx=(0, 8))
        self.mute_button = ttk.Button(
            controls, text="静音", command=self._toggle_mute, state="disabled"
        )
        self.mute_button.grid(row=0, column=1, padx=8)
        self.cancel_button = ttk.Button(
            controls, text="打断", command=self._interrupt, state="disabled"
        )
        self.cancel_button.grid(row=0, column=2, padx=8)
        self.handoff_button = ttk.Button(
            controls, text="转人工", command=self._request_human, state="disabled"
        )
        self.handoff_button.grid(row=0, column=3, padx=8)

        ttk.Label(controls, text="音色").grid(row=0, column=4, padx=(14, 6))
        self.voice_var = tk.StringVar()
        self.voice_combo = ttk.Combobox(
            controls,
            textvariable=self.voice_var,
            state="readonly",
            width=15,
            font=("Microsoft YaHei UI", 9),
        )
        self.voice_combo.grid(row=0, column=5, padx=(0, 18))

        ttk.Label(controls, text="模式").grid(row=0, column=6, padx=(0, 6))
        self.mode_combo = ttk.Combobox(
            controls,
            textvariable=self.mode_var,
            state="readonly",
            width=15,
            values=["医院客服（演示）", "通用助手"],
            font=("Microsoft YaHei UI", 9),
        )
        self.mode_combo.grid(row=0, column=7, padx=(0, 8))

        input_row = ttk.Frame(self.root, padding=(24, 0, 24, 20))
        input_row.columnconfigure(0, weight=1)
        self.text_entry = ttk.Entry(input_row, font=("Microsoft YaHei UI", 10))
        self.text_entry.grid(row=0, column=0, sticky="ew", ipady=6)
        self.text_entry.bind("<Return>", lambda _event: self._send_text())
        self.text_entry.configure(state="disabled")
        self.send_button = tk.Button(
            input_row,
            text="发送",
            command=self._send_text,
            state="disabled",
            bg="#9CA3AF",
            fg="#FFFFFF",
            activebackground=ACCENT_HOVER,
            activeforeground="#FFFFFF",
            disabledforeground="#E5E7EB",
            relief="flat",
            bd=0,
            padx=20,
            pady=8,
            cursor="hand2",
            font=("Microsoft YaHei UI", 10),
        )
        self.send_button.grid(row=0, column=1, padx=(10, 0))

        input_row.pack(side="bottom", fill="x")
        controls.pack(side="bottom", fill="x")
        body.pack(fill="both", expand=True)

    def _load_config(self) -> None:
        try:
            response = httpx.get(f"{self.backend_url}/api/config", timeout=4.0)
            response.raise_for_status()
            self.config = response.json()
        except Exception as exc:
            self._set_status("服务端未连接", "error")
            self.model_label.configure(text=f"请先启动 realtime-server：{exc}")
            self._set_connect_button(enabled=False)
            return

        voices = self.config.get("voices") or []
        labels = [item["label"] for item in voices]
        self.voice_combo.configure(values=labels)
        default_voice = self.config.get("voice")
        selected = next((item for item in voices if item["id"] == default_voice), None)
        if selected:
            self.voice_var.set(selected["label"])
        elif labels:
            self.voice_var.set(labels[0])

        modes = self.config.get("modes") or []
        mode_labels = [item["label"] for item in modes]
        if mode_labels:
            self.mode_combo.configure(values=mode_labels)
            default_mode = self.config.get("default_mode", "hospital")
            selected_mode = next((item for item in modes if item["id"] == default_mode), None)
            self.mode_var.set(selected_mode["label"] if selected_mode else mode_labels[0])
        else:
            self.mode_var.set("医院客服（演示）")

        model = self.config.get("model", "")
        assistant_name = self.config.get("assistant_name", "助手")
        hospital = self.config.get("hospital") or {}
        if hospital.get("ready"):
            self.title_label.configure(text="医院智能客服")
            self.model_label.configure(
                text=f"{hospital.get('name', '医院')} · 医院客服演示 · {model}"
            )
        else:
            self.title_label.configure(text="实时语音助手")
            self.model_label.configure(text=f"{assistant_name} · {model}")
        if not self.config.get("ready"):
            self._set_status("未配置 API Key", "warning")
            self._set_connect_button(enabled=False)
        else:
            self._set_status("就绪", "idle")

    def _selected_voice_id(self) -> str | None:
        label = self.voice_var.get()
        for item in self.config.get("voices", []):
            if item["label"] == label:
                return str(item["id"])
        return self.config.get("voice")

    def _selected_mode_id(self) -> str:
        label = self.mode_var.get()
        for item in self.config.get("modes", []):
            if item["label"] == label:
                return str(item["id"])
        return "hospital" if "医院" in label else "general"

    def _toggle_call(self) -> None:
        if self.connected:
            self._stop_call()
        else:
            self._start_call()

    def _start_call(self) -> None:
        if not self.config.get("ready"):
            messagebox.showerror("无法连接", self.config.get("message", "服务端未就绪"))
            return

        self.audio = DuplexAudio(on_chunk=self._send_audio)
        try:
            self.audio.start_playback()
        except AudioError as exc:
            messagebox.showerror("音频设备", str(exc))
            self.audio = None
            return

        self.client = BackendClient(on_event=self.events.put)
        self.client.start(
            self._websocket_url(),
            {
                "type": "start",
                "mode": self._selected_mode_id(),
                "voice": self._selected_voice_id(),
            },
        )
        self.connected = True
        self._set_connect_button(enabled=True, text="结束通话")
        self._set_send_button(enabled=False)
        self.voice_combo.configure(state="disabled")
        self.mode_combo.configure(state="disabled")
        self._set_status("连接中", "warning")

    def _stop_call(self) -> None:
        if self.audio is not None:
            self.audio.stop()
            self.audio = None
        if self.client is not None:
            self.client.stop()
            self.client = None
        self.connected = False
        self.muted = False
        self._set_connect_button(
            enabled=bool(self.config.get("ready")),
            text="开始通话",
        )
        self.voice_combo.configure(state="readonly")
        self.mode_combo.configure(state="readonly")
        self.mute_button.configure(state="disabled", text="静音")
        self.cancel_button.configure(state="disabled")
        self.handoff_button.configure(state="disabled")
        self.text_entry.configure(state="disabled")
        self._set_send_button(enabled=False)
        self._set_status("未连接", "idle")

    def _websocket_url(self) -> str:
        split = urlsplit(self.backend_url)
        scheme = "wss" if split.scheme == "https" else "ws"
        return urlunsplit((scheme, split.netloc, f"{split.path}/ws/conversation", "", ""))

    def _send_audio(self, data: bytes) -> None:
        if self.client is not None:
            self.client.send_audio(data)

    def _toggle_mute(self) -> None:
        if self.audio is None:
            return
        try:
            if self.audio.capturing:
                self.audio.stop_capture()
                self.muted = True
                self.mute_button.configure(text="取消静音")
                self._set_status("已静音", "idle")
            else:
                self.audio.start_capture()
                self.muted = False
                self.mute_button.configure(text="静音")
                self._set_status("正在听", "listening")
        except AudioError as exc:
            messagebox.showerror("麦克风", str(exc))

    def _interrupt(self) -> None:
        if self.client is not None:
            self.client.send_json({"type": "cancel"})
        if self.audio is not None:
            self.audio.clear_playback()

    def _request_human(self) -> None:
        if self.client is None or self.current_mode != "hospital":
            return
        self.client.send_json(
            {
                "type": "text",
                "text": "我想转人工客服，请帮我创建转人工工单。",
            }
        )
        self._set_status("正在转人工", "thinking")

    def _send_text(self) -> None:
        text = self.text_entry.get().strip()
        if not text or self.client is None:
            return
        self.text_entry.delete(0, "end")
        self.client.send_json({"type": "text", "text": text})
        self._set_status("正在思考", "thinking")

    def _drain_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if isinstance(event, bytes):
                    if self.audio is not None:
                        self.audio.append_playback(event)
                else:
                    self._handle_event(event)
        except queue.Empty:
            pass
        self.root.after(50, self._drain_events)

    def _handle_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")

        if event_type == "ready":
            self._set_connect_button(enabled=True, text="结束通话")
            self.mute_button.configure(state="normal")
            self.cancel_button.configure(state="disabled")
            self.current_mode = str(event.get("mode") or "")
            self.handoff_button.configure(
                state="normal" if self.current_mode == "hospital" else "disabled"
            )
            self.text_entry.configure(state="normal")
            self._set_send_button(enabled=True)
            self._set_status("正在听", "listening")
            if event.get("mode") == "hospital":
                self.root.title("医院智能客服（演示）")
            else:
                self.root.title("实时语音助手")
            if self.audio is not None:
                try:
                    self.audio.start_capture()
                except AudioError as exc:
                    self._set_status("麦克风不可用", "error")
                    messagebox.showerror("麦克风", str(exc))
            return

        if event_type == "state":
            state = str(event.get("state") or "")
            self._set_status(
                {
                    "listening": "正在听",
                    "thinking": "正在思考",
                    "speaking": "正在说话",
                    "idle": "待机",
                }.get(state, state),
                state,
            )
            self.cancel_button.configure(
                state="normal" if state in {"thinking", "speaking"} else "disabled"
            )
            return

        if event_type == "transcript":
            self._apply_transcript(event)
            return

        if event_type == "safety_alert":
            text = str(event.get("text") or "请立即拨打 120 或前往急诊。")
            self._add_system_message(f"紧急提示：{text}")
            self._set_status("紧急提示", "error")
            return

        if event_type in {"speech_started", "playback_clear"}:
            if self.audio is not None:
                self.audio.clear_playback()
            return

        if event_type == "tool":
            name = event.get("name", "tool")
            status = event.get("status")
            if status == "done":
                self._add_system_message(f"工具 {name} 已返回结果")
            else:
                self._set_status(f"正在执行 {name}", "thinking")
            return

        if event_type == "error":
            message = str(event.get("message") or "未知错误")
            self._set_status("发生错误", "error")
            self.model_label.configure(text=message)
            if event.get("fatal"):
                messagebox.showerror("会话错误", message)
                self._stop_call()
                self._set_status("发生错误", "error")
            return

        if event_type in {"transport_error", "transport_closed"}:
            if not self.connected:
                return
            message = str(event.get("message") or event.get("reason") or "连接已断开")
            self.model_label.configure(text=message)
            self._stop_call()
            self._set_status("连接已断开", "error")
            return

    def _apply_transcript(self, event: dict[str, Any]) -> None:
        role = str(event.get("role") or "assistant")
        text = str(event.get("text") or "")
        item_id = event.get("item_id")
        key = str(item_id) if item_id else self.current_key.get(role)
        if not key:
            key = f"{role}:{uuid4().hex[:8]}"
            self.current_key[role] = key

        entry = self.message_index.get(key)
        if entry is None:
            entry = {"key": key, "role": role, "text": "", "final": False}
            self.message_index[key] = entry
            self.messages.append(entry)

        if event.get("mode") == "append":
            entry["text"] += text
        else:
            entry["text"] = text
        entry["final"] = bool(event.get("final"))
        if entry["final"]:
            self.current_key[role] = None
        self._render_transcript()

    def _add_system_message(self, text: str) -> None:
        self.messages.append(
            {"key": f"system:{uuid4().hex[:8]}", "role": "system", "text": text, "final": True}
        )
        self._render_transcript()

    def _render_transcript(self) -> None:
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        if not self.messages:
            self.transcript.insert(
                "end",
                "暂无对话\n",
                ("system_content",),
            )
        for entry in self.messages:
            role = entry["role"]
            if role == "user":
                label, role_tag, content_tag = "你", "user_role", "content"
            elif role == "assistant":
                label, role_tag, content_tag = "助手", "assistant_role", "content"
            else:
                label, role_tag, content_tag = "系统", "system_role", "system_content"
            self.transcript.insert("end", f"{label}\n", (role_tag,))
            content = entry["text"] or "…"
            self.transcript.insert("end", f"{content}\n\n", (content_tag,))
        self.transcript.configure(state="disabled")
        self.transcript.see("end")

    def _set_status(self, text: str, kind: str) -> None:
        colors = {
            "listening": ACCENT,
            "speaking": "#7C3AED",
            "thinking": "#B45309",
            "warning": "#B45309",
            "error": ERROR,
            "idle": "#9CA3AF",
        }
        color = colors.get(kind, "#9CA3AF")
        self.status_dot.itemconfigure(self.status_dot_id, fill=color)
        self.status_label.configure(text=text)

    def _set_connect_button(self, *, enabled: bool, text: str | None = None) -> None:
        options: dict[str, Any] = {
            "state": "normal" if enabled else "disabled",
            "bg": ACCENT if enabled else "#9CA3AF",
        }
        if text is not None:
            options["text"] = text
        self.connect_button.configure(**options)

    def _set_send_button(self, *, enabled: bool) -> None:
        self.send_button.configure(
            state="normal" if enabled else "disabled",
            bg=ACCENT if enabled else "#9CA3AF",
        )

    def _on_close(self) -> None:
        self._stop_call()
        self.root.destroy()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    root = tk.Tk()
    app = DesktopApp(root)
    root._app = app  # Keep the callbacks and Tk widget tree alive.
    root.mainloop()


if __name__ == "__main__":
    main()

