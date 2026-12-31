# 实时语音助手技术文档

## 1. 文档定位

本文说明 `realtime-voice-assistant` 的系统边界、模块职责、关键调用链、状态机、
配置项和扩展方式，面向需要维护后端、桌面端、WebSocket 协议或接入新模型的开发人员。

协议字段和示例见 [WebSocket API](api.md)，安装与日常启动步骤见
[README](../README.md)。

当前版本为 `0.2.0`，提供统一会话协议下的双模型引擎：Realtime WebSocket 和
文本专用通用大模型 HTTP，并包含虚构医院客服演示模式。

## 2. 系统概览

系统包含两个进程：

1. FastAPI 后端持有 API Key，并按 `CONVERSATION_ENGINE` 连接 Qwen Realtime
   或调用通用大模型 `/chat/completions`。
2. Tkinter 桌面端只连接本地后端，负责麦克风采集、扬声器播放和界面展示。

医院模式另外依赖 PostgreSQL + pgvector：`hospital_ops` 保存排班、预约、审计
和转接工单，`hospital_kb` 保存医院知识与向量切片。

浏览器或其他前端可以直接替换 Tkinter 桌面端，只要实现同一套 WebSocket 协议，
不需要接触 DashScope API Key，也不依赖 DashScope 原始事件格式。

核心能力：

- 16 kHz PCM 上行语音和 24 kHz PCM 下行语音。
- 通过 `REALTIME_ENABLE_AUDIO` 在“语音 + 文字”和“纯文字”两种模式间切换。
- 服务端 VAD、手动断句和 `smart_turn_v2` 配置入口。
- 语音转写、助手字幕和会话历史。
- 用户开口或点击打断时取消当前回复，并抑制在途旧音频。
- 文字输入与语音输入共用同一个模型会话。
- 模型函数调用、本地工具执行和结果回传。
- Realtime 和通用大模型由统一引擎协议驱动，使用相同的顶层 WebSocket 事件。
- 通用大模型默认且当前固定纯文字，直接使用 `httpx`，不经过 LangChain。
- LangChain 继续负责工具定义/执行、Prompt 和消息上下文。
- 公开配置、健康检查、协议描述和会话消息 REST 接口。
- `hospital` 与 `general` 两种会话模式，医院模式包含科室检索、模拟预约、
  红旗症状提示和人工转接工单。

## 3. 技术栈

| 层级 | 技术 | 用途 |
| --- | --- | --- |
| Python | Python 3.12+ | 后端与桌面端运行时 |
| 包管理 | `uv` + `pyproject.toml` + `uv.lock` | 依赖同步和命令入口 |
| Web 框架 | FastAPI | REST、WebSocket 和 OpenAPI |
| ASGI 服务 | Uvicorn | 后端进程与事件循环 |
| 配置 | Pydantic Settings | 环境变量、`.env` 和类型校验 |
| 上游连接 | `websockets` | Qwen Realtime 双向 WebSocket |
| LLM 基础组件 | LangChain Core | Prompt、Tool 和消息类型 |
| 桌面 UI | Tkinter/ttk | 本机实时对话界面 |
| 音频 I/O | `sounddevice`/PortAudio | PCM 采集与播放 |
| 测试 | pytest、pytest-asyncio、FastAPI TestClient | 配置、桥接、映射和工具测试 |
| 静态检查 | Ruff | 代码风格、导入和常见错误 |

## 4. 总体架构

```text
Tkinter Desktop
  ├─ DesktopApp: UI 状态与字幕
  ├─ BackendClient: 后台 asyncio WebSocket
  └─ DuplexAudio: 16k 输入 / 24k 输出
            │
            │ ws://127.0.0.1:8000/ws/conversation
            │ JSON 控制事件 + PCM 二进制帧
            ▼
FastAPI Backend
  ├─ create_app(): REST、CORS、依赖装配
  ├─ SessionBridge: 会话生命周期、工具执行与统一事件
  │    ├─ ClientSender: 单队列串行写出
  │    ├─ SessionMemory: 转写历史
  │    ├─ mapping: 上游事件 -> 项目事件
  │    └─ tools: 工具 schema、执行和结果回传
  ├─ HospitalService
  │    ├─ hospital_ops: 排班、预约、审计、转接
  │    └─ hospital_kb: pgvector 知识检索
  └─ ConversationEngine
       ├─ engines/realtime
       │    └─ DashScopeRealtimeProvider
       │         └─ Qwen Realtime WebSocket
       └─ engines/general_llm
            ├─ client.py: httpx + SSE（无 LangChain）
            └─ engine.py: LangChain Prompt/消息上下文
```

关键边界：

- `engines/realtime/` 和 `engines/general_llm/` 是两套独立模型实现。
- `engines/base.py` 定义统一 `ConversationEngine` 协议、配置和事件。
- `server/bridge.py` 只依赖统一引擎协议，不直接依赖 `websockets` 或 `httpx`。
- 客户端只发送原始 PCM，不使用 Base64。
- API Key 只存在服务端配置中，公开配置接口不会返回密钥。
- 医院业务只能通过白名单工具访问，模型不能直接执行 SQL；预约必须经过预占、
  摘要确认和确认令牌。

## 5. 目录与模块职责

| 路径 | 职责 |
| --- | --- |
| `src/realtime_assistant/config.py` | 类型化配置、地域 URL、音色校验、公开配置 |
| `src/realtime_assistant/protocol.py` | 音频常量、`StartOptions`、统一消息数据结构 |
| `src/realtime_assistant/prompts.py` | 系统提示词构建 |
| `src/realtime_assistant/memory.py` | 单进程会话历史和会话注册表 |
| `src/realtime_assistant/tools.py` | LangChain 工具、schema 和执行封装 |
| `src/realtime_assistant/hospital/service.py` | 医院数据库服务与工具包装配 |
| `src/realtime_assistant/hospital/tools.py` | 医院 LangChain 工具 |
| `src/realtime_assistant/hospital/repository.py` | 排班、预约、审计和转接持久化 |
| `src/realtime_assistant/hospital/red_flags.py` | 高危症状规则与安全提示 |
| `src/realtime_assistant/hospital/prompts.py` | 医院客服系统提示词 |
| `src/realtime_assistant/hospital/presentation.py` | 工具结果的口语化展示 |
| `src/realtime_assistant/hospital/embeddings.py` | DashScope 与本地 hash embedding |
| `src/realtime_assistant/engines/base.py` | 统一会话引擎协议、配置、事件和异常 |
| `src/realtime_assistant/engines/factory.py` | 按环境变量装配 Realtime 或通用大模型 |
| `src/realtime_assistant/engines/realtime/provider.py` | Qwen Realtime WebSocket 实现 |
| `src/realtime_assistant/engines/general_llm/client.py` | 直接 HTTP/SSE 通用大模型客户端 |
| `src/realtime_assistant/engines/general_llm/engine.py` | 通用大模型会话、LangChain 消息和工具上下文 |
| `src/realtime_assistant/providers/` | 旧 Provider 导入路径兼容层 |
| `src/realtime_assistant/server/app.py` | FastAPI 工厂、REST、WebSocket 入口和 CLI |
| `src/realtime_assistant/server/bridge.py` | 会话协商、双循环、打断、历史、工具 |
| `src/realtime_assistant/server/mapping.py` | DashScope 事件到项目事件的映射 |
| `src/realtime_assistant/desktop/app.py` | Tkinter 界面和 UI 状态机 |
| `src/realtime_assistant/desktop/client.py` | 后台线程中的后端 WebSocket 客户端 |
| `src/realtime_assistant/desktop/audio.py` | PortAudio 双工流和播放缓冲 |
| `tests/` | 配置、协议映射、桥接、REST 和工具测试 |
| `docs/api.md` | 前端集成所需的 WebSocket 协议 |

## 6. 运行时并发模型

### 6.1 后端线程与任务

后端运行在 Uvicorn 的 asyncio 事件循环中。每个 `/ws/conversation` 连接对应一个
`SessionBridge`，会话建立后包含以下并发协程：

- 当前 WebSocket 处理协程执行 `SessionBridge.run()`。
- `client-sender` 任务从 `ClientSender` 队列顺序写出 JSON 或二进制消息。
- `client-loop` 和 `provider-loop` 分别处理客户端命令和上游模型事件。

这两个循环使用 `asyncio.wait(..., FIRST_COMPLETED)` 联动。任意一侧结束，桥接层会
取消另一个任务并执行统一清理。

工具执行通过 `asyncio.to_thread()` 放入线程池。这样同步工具即使阻塞，也不会暂停
WebSocket 收发。但是工具本身仍应设置自己的超时和资源上限。

### 6.2 客户端线程

桌面端有三类执行上下文：

- Tkinter 主线程：创建控件、维护界面状态、渲染字幕。
- `BackendClient` 后台线程：拥有独立 asyncio 事件循环，收发 WebSocket。
- PortAudio 回调线程：采集和播放 PCM。

网络线程只把收到的 `dict` 或 `bytes` 放入 `DesktopApp.events`。Tkinter 主线程每
50 ms 排空该队列，因此不存在后台线程直接修改 Tk 控件的问题。

## 7. 配置体系

`Settings` 从进程环境变量和当前工作目录的 `.env` 读取配置。显式构造参数和进程
环境变量优先于 `.env`，空字符串会被当作未配置。

### 7.1 上游连接

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DASHSCOPE_API_KEY` | 空 | 服务端调用 DashScope 的密钥 |
| `DASHSCOPE_WORKSPACE_ID` | 空 | 业务空间 ID，存在时使用工作空间域名 |
| `DASHSCOPE_REGION` | `beijing` | `beijing` 或 `singapore` |
| `REALTIME_BASE_URL` | 空 | 完整 WebSocket 地址覆盖，优先级最高 |
| `REALTIME_MODEL` | `qwen-audio-3.0-realtime-plus` | 实时模型名 |
| `REALTIME_VOICE` | `longanqian` | 默认音色 |

上游地址解析顺序：

1. `REALTIME_BASE_URL` 非空时直接使用。
2. 存在 `DASHSCOPE_WORKSPACE_ID` 时生成工作空间地域域名。
3. 否则使用北京或新加坡的公共 DashScope Realtime 域名。

### 7.2 会话引擎选择

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CONVERSATION_ENGINE` | `realtime` | `realtime` 或 `general` |
| `GENERAL_LLM_API_KEY` | 空 | 通用模型密钥；空时复用 `DASHSCOPE_API_KEY` |
| `GENERAL_LLM_BASE_URL` | DashScope 兼容地址 | OpenAI 兼容 API 根地址 |
| `GENERAL_LLM_MODEL` | `qwen-plus` | 通用模型名称 |
| `GENERAL_LLM_TEMPERATURE` | `0.3` | 采样温度 |
| `GENERAL_LLM_MAX_TOKENS` | `1024` | 单轮最大输出 token |
| `GENERAL_LLM_MAX_HISTORY_TURNS` | `20` | 通用模型历史轮数上限 |
| `GENERAL_LLM_TIMEOUT_SECONDS` | `90` | HTTP 请求超时 |
| `GENERAL_LLM_STREAMING` | `true` | 是否解析 `/chat/completions` SSE |
| `GENERAL_LLM_ENABLE_TOOLS` | `true` | 是否向通用模型提供 LangChain 工具 |

`general` 引擎固定 `audio=false`，不会请求或发送 PCM。即使
`REALTIME_ENABLE_AUDIO=true`，桌面端也会自动切换为纯文字。

### 7.3 会话行为

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `REALTIME_TURN_DETECTION` | `server_vad` | `server_vad`、`manual` 或 `smart_turn_v2` |
| `REALTIME_VAD_THRESHOLD` | `0.5` | VAD 阈值，允许 `-1.0` 到 `1.0` |
| `REALTIME_SILENCE_MS` | `600` | 服务端 VAD 静音断句时长 |
| `REALTIME_MAX_HISTORY_TURNS` | `20` | 传给上游会话的历史轮数上限 |
| `REALTIME_ENABLE_SEARCH` | `false` | 是否启用 Qwen 搜索能力 |
| `REALTIME_ENABLE_AUDIO` | `true` | `true` 同时开启语音和文字，`false` 只开启文字 |
| `REALTIME_ENABLE_TOOLS` | `true` | 是否向模型和公开配置开放项目工具 |
| `ASSISTANT_NAME` | `小千` | 提示词中的助手名称 |

`StartOptions` 通过 `mode` 选择 `hospital` 或 `general`，还可以按连接覆盖音色、
提示词、断句方式、静音时长和 VAD 阈值。

### 7.4 医院客服

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HOSPITAL_OPS_DSN` | 空 | 排班、预约、审计和转接数据库 |
| `HOSPITAL_KB_DSN` | 空 | pgvector 医院知识库 |
| `HOSPITAL_NAME` | `和安医院（虚构）` | 演示医院名称 |
| `HOSPITAL_EMBEDDING_BASE_URL` | DashScope 兼容地址 | embedding API 地址 |
| `HOSPITAL_EMBEDDING_MODEL` | `text-embedding-v3` | embedding 模型 |
| `HOSPITAL_EMBEDDING_DIM` | `1024` | 向量维度 |
| `HOSPITAL_EMBEDDING_PROVIDER` | `auto` | `dashscope`、`hash` 或自动选择 |
| `HOSPITAL_FIELD_KEY` | 空 | 患者手机号 AES-GCM 加密密钥，32 字节 Base64 |

### 7.5 HTTP 与桌面端

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SERVER_HOST` | `127.0.0.1` | Uvicorn 监听地址 |
| `SERVER_PORT` | `8000` | Uvicorn 监听端口 |
| `CORS_ORIGINS` | 本地 Vite 地址 | 逗号分隔的浏览器来源白名单 |
| `REALTIME_BACKEND_URL` | `http://127.0.0.1:8000` | 仅桌面端进程读取 |

`REALTIME_BACKEND_URL` 不放在服务端 `.env` 中，因为它是桌面客户端连接目标，不是
服务端配置。

## 8. 会话建立流程

```text
Client                         SessionBridge                  Provider
  │ WS connect                       │                           │
  ├─────────────────────────────────>│ accept                    │
  ├─ {"type":"start", ...} ──────────>│ validate StartOptions     │
  │                                  ├─ build ProviderConfig ───>│
  │                                  ├─ connect/handshake ──────>│
  │                                  │<─ session.updated ────────┤
  │<─ {"type":"ready", ...} ─────────┤                           │
  │<─ {"type":"state","listening"} ──┤                           │
  ├─ binary PCM frames ─────────────>├─ append audio ───────────>│
  │<─ binary PCM / JSON events ──────┤<─ audio/transcript/state ─┤
```

详细步骤：

1. WebSocket 建立后，客户端必须在 10 秒内发送 `start`。
2. `StartOptions` 校验并清洗客户端参数，并选择 `hospital` 或 `general`。
3. 医院模式先创建数据库会话并装配医院工具；通用模式使用默认工具。
4. 服务端合并默认配置，构建 `ProviderSessionConfig`。
5. 引擎工厂按 `CONVERSATION_ENGINE` 创建 Realtime 或通用大模型引擎。
6. 服务端创建 `SessionMemory`，返回 `ready`、模式、会话 ID 和音频能力。
7. 服务端启动客户端循环、Provider 循环和发送任务。
8. 语音模式下客户端发送 PCM；纯文字模式直接发送 `text`。

首包不是合法 JSON、字段校验失败或缺少 API Key 时，服务端发送 `fatal=true` 的
`error` 事件，然后关闭会话。

`ready.audio` 和 `/api/config.audio` 在纯文字模式下为 `null`，
`capabilities.audio=false`。此时服务端会拒绝二进制音频和 `commit` 命令。

## 9. 音频链路

本节只在 `CONVERSATION_ENGINE=realtime` 且 `REALTIME_ENABLE_AUDIO=true` 时生效。
纯文字 Realtime 和通用大模型模式都不会打开 PortAudio 设备。

### 9.1 上行

```text
PortAudio 16 kHz int16
  -> DesktopApp._send_audio
  -> BackendClient thread-safe queue
  -> WebSocket binary
  -> SessionBridge._client_loop
  -> Provider.send_audio
  -> Base64 input_audio_buffer.append
  -> Qwen Realtime
```

- 单包大小上限为 128 KB，用于拒绝异常数据；推荐包长仍为 100 ms。
- `BackendClient` 音频队列最多 32 包，队满时丢弃最旧包，避免网络阻塞扩大延迟。
- 静音只停止麦克风采集，不关闭模型会话。
- 桌面端没有回声消除，使用扬声器时服务端 VAD 可能把助手声音识别为用户输入。

### 9.2 下行

```text
Qwen response.audio.delta
  -> ProviderEvent
  -> mapping Base64 decode
  -> ClientSender binary
  -> BackendClient on_event
  -> DesktopApp events queue
  -> PlaybackBuffer
  -> PortAudio 24 kHz output
```

- `PlaybackBuffer` 默认最多保留 30 秒音频，溢出时删除最旧数据。
- 用户在 UI 点击打断时，客户端发送 `cancel` 并立即清空本地播放缓冲。
- 服务端收到用户开口事件或 `cancel` 命令后会进入音频抑制状态。

## 10. 状态机与打断

对前端公开的稳定状态是：

| 状态 | 含义 |
| --- | --- |
| `listening` | 会话已就绪，正在等待或接收用户语音 |
| `thinking` | 已收到用户输入，正在等待模型或工具结果 |
| `speaking` | 正在向客户端发送助手音频 |
| `idle` | 非活动状态，当前主要用于客户端本地状态 |

桥接层内部有三个关键标志：

| 字段 | 含义 |
| --- | --- |
| `_assistant_speaking` | 本轮回复是否已开始向客户端输出音频 |
| `_response_active` | 上游是否正在生成一轮回复 |
| `_audio_suppressed` | 是否丢弃旧回复仍在传输的音频 |

打断时序：

1. 用户开口触发 `input_audio_buffer.speech_started`，或客户端发送 `cancel`。
2. 桥接层清空“正在说话/回复中”标志，并设置 `_audio_suppressed=true`。
3. 客户端收到 `speech_started` 或 `playback_clear` 后清空播放缓冲。
4. 下一轮 `response.created` 到达时，服务端解除抑制。
5. 取消前已在上游生成的旧 `response.audio.delta` 会在桥接层被丢弃。

纯文字模式不会收到语音 VAD 或音频回复事件，但仍可发送 `cancel` 取消正在生成的
文字回复。

`_send_state()` 只比较状态名。连续状态若 `detail` 改变但状态名不变，不会重复发送。

## 11. 字幕与历史

### 11.1 字幕更新模式

- 用户 ASR `delta` 是当前识别快照，映射为 `mode=replace`。
- 用户最终转写映射为 `mode=replace, final=true`。
- 助手音频或文本 `delta` 映射为 `mode=append`。
- 助手最终字幕映射为 `mode=replace, final=true`。

桌面端优先按 `item_id` 标识一条消息。没有 `item_id` 时，用当前角色对应的临时 key
归并连续片段，最终事件到达后清空该角色的临时 key。

### 11.2 历史存储

`SessionStore` 是进程内字典，`SessionMemory` 保存用户和助手的最终文本消息。
连续重复内容会被抑制，防止最终转写事件重复写入。

当前实现有以下边界：

- 不保存音频。
- 不跨进程、跨 worker 或跨重启共享。
- 连接关闭时不会自动删除 `SessionStore` 中的会话。
- 本地历史列表没有单独裁剪；`REALTIME_MAX_HISTORY_TURNS` 传给上游模型会话。

生产部署应把 `SessionStore` 替换为带 TTL 的 Redis 或数据库实现。

## 12. 文字输入和工具调用

### 12.1 文字输入

客户端发送：

```json
{"type":"text","text":"现在几点？"}
```

桥接层会：

1. 去除首尾空白，拒绝空文本和超过 4000 字符的文本。
2. 如果当前有回复，先取消上游、清空播放并等待 50 ms。
3. 写入用户历史并发送最终用户字幕。
4. 通过 Provider 写入模型会话并请求回复。

### 12.2 工具调用

```text
Qwen function_call_arguments.done
  -> SessionBridge._handle_tool_call
  -> 客户端收到 tool/status=running
  -> asyncio.to_thread(execute_tool)
  -> Provider.send_tool_output(call_id, result)
  -> Qwen 继续生成回复
  -> 客户端收到 tool/status=done
```

工具异常会转换成 JSON 结果返回模型，而不是中断会话。完整结果发送给模型，
客户端 `tool` 事件中的结果截断到 1000 字符。

新增工具时：

1. 在 `tools.py` 使用 `@tool` 定义函数。
2. 把工具加入 `DEFAULT_TOOLS`。
3. 在工具内部增加鉴权、超时、重试和输入校验。
4. 更新系统提示词中的调用边界。

当前 `get_weather` 是固定返回的演示工具，没有连接真实天气服务。

医院模式会构建独立工具白名单，包括科室/知识检索、医生与号源查询、两阶段预约、
模拟取消、人工转接和红旗风险记录。Bridge 在返回客户端前会脱敏内部预占令牌、
确认令牌、排班 ID 等字段。

## 13. Engine 扩展

新增模型实现时实现 `ConversationEngine`，并在 `engines/factory.py` 增加配置选择。
Realtime 类引擎放在 `engines/realtime/`，通用文本模型放在
`engines/general_llm/` 或同级独立目录。通用模型的上游 HTTP 客户端应保持独立，
LangChain 只用于 Prompt、消息和工具类型。

| 方法 | 责任 |
| --- | --- |
| `connect()` | 建立上游连接并完成会话初始化 |
| `receive()` | 异步产出 `ProviderEvent` |
| `send_audio()` | 发送一帧上行 PCM |
| `commit()` | 手动提交音频缓冲 |
| `cancel()` | 取消当前回复 |
| `create_response()` | 请求显式生成一轮回复 |
| `send_text()` | 写入文字输入并请求回复 |
| `send_tool_output()` | 回传工具结果并继续回复 |
| `close()` | 幂等释放上游资源 |

统一协议的方法包括：

1. 在独立引擎目录中实现上游协议。
2. 产出统一的 `EngineEvent`，复用 `server/mapping.py` 的前端事件。
3. 保持 `ProviderError.code` 稳定。
4. 在 `ConversationEngineConfig` 中声明能力，不支持的音频能力必须明确拒绝。

## 14. REST 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/` | 服务发现信息 |
| `GET` | `/api/health` | 进程和配置状态 |
| `GET` | `/api/config` | 可公开的前端配置 |
| `GET` | `/api/protocol` | 当前 WebSocket 消息描述 |
| `GET` | `/api/hospital/config` | 医院名称、免责声明和医院工具列表 |
| `GET` | `/api/hospital/departments` | 科室列表 |
| `GET` | `/api/hospital/doctors` | 有号源的医生列表 |
| `GET` | `/api/hospital/appointments/{appointment_no}` | 查询 `DEMO-*` 模拟预约 |
| `GET` | `/api/sessions/{session_id}/messages` | 读取内存会话文本历史 |
| `GET` | `/docs` | FastAPI OpenAPI 页面 |
| `WS` | `/ws/conversation` | 实时语音和文字会话 |

`/api/health` 在缺少 API Key 时返回 `status=degraded` 和 HTTP 200。这是为了让启动器
区分“后端未运行”和“后端已运行但配置不完整”。

## 15. 测试策略

测试默认不访问真实 DashScope 服务：

- `test_config.py` 验证地域 URL、默认值和密钥隐藏。
- `test_mapping.py` 验证字幕模式、音频解码、完成状态和错误分级。
- `test_bridge.py` 使用 `FakeProvider` 验证首包协商、文字往返和历史写入。
- `test_general_llm.py` 验证纯文字配置、原始流式客户端、工具循环和 LangChain 上下文。
- `test_server.py` 验证缺少密钥和公开配置接口。
- `test_tools.py` 验证工具 schema、执行和错误 JSON。
- `test_hospital.py` 验证医院工具、预约时序、红旗规则和安全流程。

常规验证命令：

```powershell
uv run pytest
uv run ruff check .
```

真实语音联调需要有效 API Key、可用音频设备和已开通的 Qwen Realtime 模型权限。

## 16. 部署与安全

当前实现适合本机或受控内网环境：

- 默认只监听 `127.0.0.1`。
- 没有用户登录、令牌或会话级鉴权。
- CORS 只限制浏览器来源，不等同于身份认证。
- API Key 只保存在服务端 `.env` 或进程环境中。
- 服务默认单进程运行，内存会话与单 worker 模型一致。

公网部署前至少需要：

1. 增加用户登录或网关级鉴权。
2. 使用 HTTPS/WSS 和受信任反向代理。
3. 对连接数、音频码率、文字长度和工具调用频率限流。
4. 使用 Redis/数据库保存会话，并设置 TTL。
5. 增加结构化日志、指标、链路追踪和告警。
6. 在工具层实现最小权限、超时和审计。
7. 医院数据库通过 SSH 隧道或受限网络访问，不能向公网直接开放。

## 17. 常见问题

### 服务端显示未配置 API Key

检查 `.env` 中 `DASHSCOPE_API_KEY` 是否非空，并重启后端。修改环境变量后旧进程
不会自动重新加载配置。

### 桌面端能打开但无法连接

检查后端是否已启动、端口是否为 8000，以及 `REALTIME_BACKEND_URL` 是否指向正确
地址。修改 `SERVER_PORT` 后，`startup.bat` 的健康检查地址和桌面端目标也需要同步。

### 上游连接失败

依次检查工作空间 ID、地域、`REALTIME_BASE_URL`、API Key 权限和网络访问。

### 助手会把自己的声音识别为用户输入

当前没有回声消除。优先使用耳机；若要在扬声器环境使用，需要增加 AEC，并重新调整
VAD 阈值和静音时长。

### 打断后仍听到旧回复

前端应在收到 `speech_started` 或 `playback_clear` 时立即清空播放缓冲。服务端会丢弃
抑制期间的旧音频，但网络延迟之前已经下发的数据需要由客户端清理。

## 18. 后续演进建议

建议按以下顺序扩展：

1. 抽离 `SessionStore` 接口并提供 Redis TTL 实现。
2. 增加 WebSocket 鉴权和每租户并发限制。
3. 为音频链路增加分片延迟、队列丢弃数、首包延迟和回复取消率指标。
4. 把 `SessionBridge` 的命令处理拆为显式命令处理器。
5. 增加真实 Provider 的受限集成测试和事件回放测试。
6. 用 Web 前端替换 Tkinter 时复用现有 WebSocket 协议。
