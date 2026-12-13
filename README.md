# Realtime Voice Assistant

基于 Python、`uv`、FastAPI 和 LangChain 的实时语音对话助手。语音链路使用阿里云百炼 `qwen-audio-3.0-realtime-plus` 的 Realtime WebSocket；桌面端只连接本项目后端，后续可以直接替换成 Web 前端。

## 架构

```text
Tkinter Desktop / Future Web Frontend
            │
            │  统一 WebSocket 协议
            │  上行 16kHz PCM / 下行 24kHz PCM + JSON 事件
            ▼
        FastAPI Backend
            │
            ├── LangChain：提示词、工具定义、会话记忆
            └── DashScope Realtime WebSocket
                    qwen-audio-3.0-realtime-plus
```

关键边界：

- 浏览器只接触 `/ws/conversation`，不接触 DashScope API Key，也不依赖 DashScope 事件格式。
- `qwen-audio-3.0-realtime-plus` 的音频是原生 WebSocket 双工流。LangChain 目前没有对应的实时语音 `ChatModel`，所以音频传输直接走 provider adapter。
- LangChain 负责系统提示词、工具 schema/执行、会话历史；后续接入 RAG 或业务工具时，不需要改音频链路。
- 后端只监听 `127.0.0.1`，API Key 只存在服务端 `.env`。

## 快速开始

Windows 下可以直接双击 `startup.bat`，脚本会同步依赖、检查/启动后端，然后打开桌面端。

手动启动：

```powershell
uv sync
Copy-Item .env.example .env
```

编辑 `.env`：

```dotenv
DASHSCOPE_API_KEY=sk-...
DASHSCOPE_WORKSPACE_ID=你的业务空间ID
DASHSCOPE_REGION=beijing
```

启动后端：

```powershell
uv run realtime-server
```

另开一个终端启动桌面端：

```powershell
uv run realtime-desktop
```

桌面端默认连接 `http://127.0.0.1:8000`。如果后端在别的端口，在启动桌面端前设置
`$env:REALTIME_BACKEND_URL="http://127.0.0.1:8001"`；这个变量不放在服务端 `.env` 里。

后端地址：

- API 文档：http://127.0.0.1:8000/docs
- 配置：http://127.0.0.1:8000/api/config
- 健康检查：http://127.0.0.1:8000/api/health

如果模型或业务空间在海外，设置：

```dotenv
DASHSCOPE_REGION=singapore
```

也可以直接覆盖完整地址：

```dotenv
REALTIME_BASE_URL=wss://你的WorkspaceId.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime
```

## 桌面端

- `开始通话`：建立后端 WebSocket，打开 16kHz 麦克风和 24kHz 扬声器。
- `静音`：暂停上行麦克风，不断开模型会话。
- `打断`：取消当前模型回复，并清空本地播放队列。
- 输入框：发送文字消息，走同一个实时模型会话。
- 建议使用耳机，桌面端没有做回声消除；扬声器外放时服务端 VAD 可能把助手自己的声音识别成用户输入。

## WebSocket 协议

完整说明见 [docs/api.md](docs/api.md)。最小流程：

```json
{"type":"start","voice":"longanqian"}
```

服务端返回：

```json
{"type":"ready","session_id":"s_xxx","audio":{"input":{"sample_rate":16000},"output":{"sample_rate":24000}}}
```

之后：

- 客户端发送二进制帧：16kHz、16bit、单声道 PCM，建议每 100ms 一包（3200 字节）。
- 服务端发送二进制帧：24kHz、16bit、单声道 PCM。
- 文本控制消息：`commit`、`cancel`、`text`、`ping`。
- 服务端 JSON 事件：`state`、`transcript`、`speech_started`、`playback_clear`、`response_done`、`tool`、`error`。

## 目录

```text
src/realtime_assistant/
  config.py              # 环境配置、音色、公开配置
  prompts.py             # LangChain PromptTemplate
  tools.py               # LangChain 工具 + Qwen tools schema
  memory.py              # LangChain HumanMessage/AIMessage 会话历史
  protocol.py            # 本项目 WebSocket 协议与音频参数
  providers/
    dashscope.py         # Qwen Realtime WebSocket adapter
  server/
    app.py               # FastAPI REST + WebSocket
    bridge.py            # 客户端与上游之间的桥接、打断、工具回写
    mapping.py           # DashScope 事件 -> 前端无关事件
  desktop/
    app.py               # Tkinter 界面
    audio.py             # PortAudio 双向 PCM
    client.py            # 后端 WebSocket 客户端
```

## 测试

```powershell
uv run pytest
uv run ruff check
```

## 当前限制

- 单进程内存会话历史；重启后会话列表丢失。
- 没有用户鉴权。当前适合本机或内网开发，公网部署前应增加登录、临时 API Key 或反向代理鉴权。
- 没有回声消除和降噪，建议佩戴耳机。
- 只实现基础版：单会话、单模型、单个示例工具 `get_current_time`。
- 真正的语音联调需要有效的 DashScope API Key 和已开通的模型权限。

