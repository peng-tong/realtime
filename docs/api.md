# WebSocket API

后端地址：`ws://127.0.0.1:8000/ws/conversation`

这套协议与 DashScope 事件解耦。React、Vue、Electron 或移动端只需要实现同样的 WebSocket 消息，不需要改 FastAPI 服务。

## 连接流程

1. 建立 WebSocket。
2. 发送第一条文本消息 `start`。
3. 等待 `ready`。
4. `capabilities.audio=true` 时发送 16kHz PCM 二进制帧；纯文字模式跳过此步。
5. 接收 JSON 事件；语音模式还会接收 24kHz PCM 二进制帧。

`start`：

```json
{
  "type": "start",
  "mode": "hospital",
  "voice": "longanqian",
  "turn_detection": "server_vad",
  "silence_duration_ms": 600,
  "vad_threshold": 0.5,
  "instructions": null
}
```

字段都可以省略。`mode` 支持 `hospital` 和 `general`，省略时为 `general`。桌面端会优先使用服务端返回的 `default_mode`。`instructions` 用于覆盖服务端默认提示词，最多 8000 字符。

医院模式要求服务端已经配置 `HOSPITAL_OPS_DSN`、`HOSPITAL_KB_DSN` 并完成 seed。
模型凭据取决于 `CONVERSATION_ENGINE`：`realtime` 使用 `DASHSCOPE_API_KEY`，
`general` 使用 `GENERAL_LLM_API_KEY`，未配置时后者复用 `DASHSCOPE_API_KEY`。

`ready`：

```json
{
  "type": "ready",
  "session_id": "s_abc123",
  "provider": "dashscope",
  "engine": "realtime",
  "model": "qwen-audio-3.0-realtime-plus",
  "voice": "longanqian",
  "assistant_name": "小千",
  "mode": "hospital",
  "conversation_id": "s_abc123",
  "hospital_name": "和安医院（虚构）",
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
  "capabilities": {
    "audio": true,
    "text_input": true,
    "streaming": true,
    "engine": "realtime"
  },
  "tools": [
    "search_departments",
    "search_knowledge",
    "list_doctors",
    "list_slots",
    "prepare_booking",
    "confirm_booking",
    "escalate_to_human"
  ]
}
```

- `capabilities.audio=false` 表示服务端只启用文字，此时 `audio` 为 `null`。
- `engine=general` 时固定 `capabilities.audio=false`、`voice=null`，模型调用使用
  `/chat/completions` SSE，但仍复用同一套 `transcript`、`tool` 和 `response_done` 事件。
- `mode=general` 时 `conversation_id` 和 `hospital_name` 为 `null`。
- `tools` 是本次会话实际可调用的工具白名单。

## 客户端消息

| 类型 | 方向 | 说明 |
| --- | --- | --- |
| `binary` | C -> S | 16kHz、16bit、单声道 PCM。仅语音模式可用，建议 100ms 一包。 |
| `start` | C -> S | 必须第一条。配置音色、VAD、提示词。 |
| `commit` | C -> S | 语音模式下手动提交音频并触发推理。 |
| `cancel` | C -> S | 取消当前回复，服务端会清空前端播放缓冲。 |
| `text` | C -> S | `{"type":"text","text":"..."}`，发送文字消息。 |
| `ping` | C -> S | 应用层心跳，返回 `pong`。 |

## 服务端消息

| 类型 | 说明 |
| --- | --- |
| `ready` | 会话已建立。 |
| `state` | `listening` / `thinking` / `speaking` / `idle`。 |
| `transcript` | 转写或字幕增量。 |
| `speech_started` | 语音模式下用户开始说话，前端应立即清空播放缓冲。 |
| `playback_clear` | 前端应清空播放缓冲。 |
| `response_done` | 一轮模型回复结束。 |
| `tool` | 工具调用状态。 |
| `safety_alert` | 医院模式命中紧急红旗规则。 |
| `error` | 非致命或致命错误。 |
| `binary` | 语音模式下的 24kHz、16bit、单声道 PCM 音频。 |

纯文字模式下发送二进制音频或 `commit` 会返回非致命错误：

```json
{
  "type": "error",
  "code": "audio_disabled",
  "message": "当前为纯文字模式，未启用语音输入",
  "fatal": false
}
```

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

`tool`：

```json
{
  "type": "tool",
  "name": "search_departments",
  "status": "running",
  "arguments": "{\"symptoms\":\"孩子发烧\",\"age_years\":4}"
}
```

完成后 `status=done`，并带最多 1000 字符的 `result` 摘要。前端可以根据工具名展示“正在查询科室”“正在创建模拟预约”等状态，但不应直接解析全部业务字段。

`safety_alert`：

```json
{
  "type": "safety_alert",
  "level": "emergency",
  "code": "child_emergency",
  "text": "孩子出现抽搐、呼吸困难、叫不醒或精神明显变差，请立即前往儿科急诊或拨打 120。"
}
```

该事件由确定性规则产生，不依赖模型判断。前端应清空播放缓冲、显著展示提示，并停止普通挂号推荐。

`error`：

```json
{
  "type": "error",
  "code": "missing_api_key",
  "message": "服务端缺少 DASHSCOPE_API_KEY",
  "fatal": true
}
```

## 医院模式

### 工具

服务和医生查询：

- `search_departments`：按症状、年龄、性别推荐候选科室。
- `search_knowledge`：检索虚构医院知识库。
- `list_doctors`、`list_slots`：查询有号源的医生和时段。
- `get_doctor_profile`：查询医生专长和地点。
- `get_preparation`、`get_visit_guide`：查询就诊准备和院内指南。

模拟预约：

- `prepare_booking`：事务内锁定并预占号源，返回可口述的摘要和 10 分钟有效期；内部预占令牌留在服务端。
- `confirm_booking`：仅在用户明确确认后完成最近一次预占，生成 `DEMO-*` 预约号。
- `release_booking_hold`：用户放弃或重新选号时，释放当前待确认预占。
- `list_active_appointments`：查询当前会话中尚未开始的有效预约，用于判断查询、改约和新增预约。
- `prepare_reschedule`、`confirm_reschedule`：两阶段改约；确认前保留原预约，确认时原子替换并释放原号源。
- `release_reschedule_hold`：放弃改约，只释放待确认的新号源，原预约保持不变。
- `get_appointment`：按 `DEMO-*` 预约号查询模拟预约。
- `prepare_cancellation`、`confirm_cancellation`：两阶段取消；先复述预约，用户明确确认后才释放号源。

安全与兜底：

- `escalate_to_human`：写入模拟人工转接工单，不连接真实坐席。
- `record_red_flag`：记录紧急风险和工单；聊天文本中的红旗规则还会由后端独立检测。
- `get_current_time`：查询当前时间，帮助模型计算“今天、明天”等日期。

### 预约约束

1. `prepare_booking` 只预占，不完成预约。
2. 模型必须把科室、医生、日期、时间、号源类型和费用读回给用户。
3. 用户明确确认后才允许调用 `confirm_booking`。
4. 预占 10 分钟未确认会自动失效；确认时会先释放过期号源。
5. 当前会话已有有效预约时，普通预约工具默认拒绝创建第二个号，避免把“换时间”误做成新增预约。
6. 用户明确要求“再约一个”时才允许新增；改时间必须走改约流程。
7. 改约确认失败或新号过期时，原预约保持不变。
8. 预约号使用 `DEMO-` 前缀，不连接真实医院系统。

## REST 接口

以下接口主要用于未来 Web 前端和调试：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 服务配置和医院服务状态。 |
| `GET` | `/api/config` | 模型、音色、模式、医院数据库就绪状态和工具名。 |
| `GET` | `/api/protocol` | WebSocket 消息说明。 |
| `GET` | `/api/hospital/config` | 虚构医院名称、免责声明和工具列表。 |
| `GET` | `/api/hospital/departments` | 科室列表。 |
| `GET` | `/api/hospital/doctors?department_code=pediatrics` | 某科室未来两周有号源的医生。 |
| `GET` | `/api/hospital/appointments/{appointment_no}` | 查询一条 `DEMO-*` 模拟预约。 |
| `GET` | `/api/sessions/{session_id}/messages` | 当前进程内会话文字历史。 |

医院接口在数据库未配置时返回 `503`。这些查询接口只用于前端展示和本地调试；预约创建仍应走受控 LangChain 工具，不应增加一个允许前端任意创建预约的公开接口。

## 前端迁移要点

- 先读取 `/api/config` 或 `ready.capabilities.audio`，只在语音模式初始化麦克风和扬声器。
- 浏览器用 `AudioWorklet` 或 `ScriptProcessor` 采集麦克风，重采样到 16kHz 后发送二进制 `ArrayBuffer`。
- 语音模式下，接收二进制后，用 `AudioContext({sampleRate: 24000})` 或重采样播放 24kHz PCM。
- 收到 `speech_started` / `playback_clear` 时立即停止当前播放源。
- API Key 永远不要放到前端；前端只连接本项目后端。
- 跨域部署时在 `.env` 的 `CORS_ORIGINS` 中加入前端域名。
- 医院模式需要显著展示“虚构数据、仅作演示”的免责声明。
- 收到 `safety_alert` 时应覆盖低优先级提示，并提供拨打 `120` 的醒目入口。

