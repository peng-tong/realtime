# WebSocket API

后端地址：`ws://127.0.0.1:8000/ws/conversation`

这套协议与 DashScope 事件解耦。React、Vue、Electron 或移动端只需要实现同样的 WebSocket 消息，不需要改 FastAPI 服务。

## 连接流程

1. 建立 WebSocket。
2. 发送第一条文本消息 `start`。
3. 等待 `ready`。
4. 开始发送 16kHz PCM 二进制帧。
5. 接收 24kHz PCM 二进制帧和 JSON 事件。

`start`：

```json
{
  "type": "start",
  "voice": "longanqian",
  "turn_detection": "server_vad",
  "silence_duration_ms": 600,
  "vad_threshold": 0.5,
  "instructions": null
}
```

字段都可以省略。`instructions` 用于覆盖服务端默认提示词，最多 8000 字符。

`ready`：

```json
{
  "type": "ready",
  "session_id": "s_abc123",
  "provider": "dashscope",
  "model": "qwen-audio-3.0-realtime-plus",
  "voice": "longanqian",
  "assistant_name": "小千",
  "audio": {
    "input": {
      "encoding": "pcm_s16le",
      "sample_rate": 16000,
      "channels": 1,
      "chunk_ms": 100
    },
    "output": {
      "encoding": "pcm_s16le",
      "sample_rate": 24000,
      "channels": 1
    }
  },
  "tools": ["get_current_time"]
}
```

## 客户端消息

| 类型 | 方向 | 说明 |
| --- | --- | --- |
| `binary` | C -> S | 16kHz、16bit、单声道 PCM。建议 100ms 一包。 |
| `start` | C -> S | 必须第一条。配置音色、VAD、提示词。 |
| `commit` | C -> S | 手动模式下提交音频并触发推理。 |
| `cancel` | C -> S | 取消当前回复，服务端会清空前端播放缓冲。 |
| `text` | C -> S | `{"type":"text","text":"..."}`，发送文字消息。 |
| `ping` | C -> S | 应用层心跳，返回 `pong`。 |

## 服务端消息

| 类型 | 说明 |
| --- | --- |
| `ready` | 会话已建立。 |
| `state` | `listening` / `thinking` / `speaking` / `idle`。 |
| `transcript` | 转写或字幕增量。 |
| `speech_started` | 用户开始说话，前端应立即清空播放缓冲。 |
| `playback_clear` | 前端应清空播放缓冲。 |
| `response_done` | 一轮模型回复结束。 |
| `tool` | 工具调用状态。 |
| `error` | 非致命或致命错误。 |
| `binary` | 24kHz、16bit、单声道 PCM 音频。 |

`transcript`：

```json
{
  "type": "transcript",
  "role": "assistant",
  "text": "你好",
  "final": false,
  "mode": "append",
  "item_id": "item_xxx"
}
```

- `mode=append`：把 `text` 追加到当前字幕。
- `mode=replace`：用 `text` 替换当前字幕。用户 ASR 增量使用这个模式。
- `final=true`：该条消息最终版本。

`state`：

```json
{"type":"state","state":"speaking","detail":"assistant_audio"}
```

`error`：

```json
{
  "type": "error",
  "code": "missing_api_key",
  "message": "服务端缺少 DASHSCOPE_API_KEY",
  "fatal": true
}
```

## 前端迁移要点

- 浏览器用 `AudioWorklet` 或 `ScriptProcessor` 采集麦克风，重采样到 16kHz 后发送二进制 `ArrayBuffer`。
- 接收二进制后，用 `AudioContext({sampleRate: 24000})` 或重采样播放 24kHz PCM。
- 收到 `speech_started` / `playback_clear` 时立即停止当前播放源。
- API Key 永远不要放到前端；前端只连接本项目后端。
- 跨域部署时在 `.env` 的 `CORS_ORIGINS` 中加入前端域名。

