# Realtime Voice Assistant

基于 Python、`uv`、FastAPI 和 LangChain 的实时语音对话助手。语音链路使用阿里云百炼 `qwen-audio-3.0-realtime-plus` 的 Realtime WebSocket；桌面端只连接本项目后端，后续可以直接替换成 Web 前端。

项目包含两种会话模式：

- `hospital`：虚构医院客服演示，接入 pgvector 知识库、医生排班、模拟预约、红旗症状规则和人工转接工单。
- `general`：基础通用助手，用于排查语音链路和通用工具。

> 医院模式使用的是虚构医院、医生、排班和政策数据，不提供真实医疗服务，也不会连接真实 HIS 或医院坐席。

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
            ├── Hospital Service
            │     ├── hospital_ops：排班、预约、审计、转接
            │     └── hospital_kb：pgvector 知识检索
            └── DashScope Realtime WebSocket
                    qwen-audio-3.0-realtime-plus
```

关键边界：

- 浏览器只接触 `/ws/conversation`，不接触 DashScope API Key，也不依赖 DashScope 事件格式。
- `qwen-audio-3.0-realtime-plus` 的音频是原生 WebSocket 双工流。LangChain 目前没有对应的实时语音 `ChatModel`，所以音频传输直接走 provider adapter。
- LangChain 负责系统提示词、工具 schema/执行、会话历史；后续接入 RAG 或业务工具时，不需要改音频链路。
- 后端只监听 `127.0.0.1`，API Key 只存在服务端 `.env`。
- 医院业务只通过白名单工具访问，模型不能执行 SQL；预约必须经过预占、摘要确认和确认令牌。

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

## 医院客服演示

### 已实现能力

- 询问症状、年龄和持续时间，推荐虚构医院的科室。
- 检索医院政策、挂号、取消、医保、停车、报告和就诊准备知识。
- 查询医生、排班和剩余号源。
- 先预占号源并读回摘要，用户明确确认后才生成 `DEMO-*` 模拟预约号。
- 查询和取消模拟预约；取消后释放号源。
- 支持两阶段改约：原预约先保留，新号源确认后在一个事务里完成替换；新号失败不会影响原预约。
- 独立的红旗症状规则，命中后直接提示拨打 120 或前往急诊，并创建高优先级转接工单。
- 低置信度、投诉或用户要求人工时，创建模拟人工转接工单。
- 每次医院工具调用和预约状态变化写入 `hospital_ops`。
- 静态资料、知识检索和短时排班结果使用进程内缓存；预约写入后会立即失效相关排班缓存。

医院模式默认加载 20 个 LangChain 工具：

```text
search_departments    search_knowledge        list_doctors
list_slots            get_doctor_profile      get_preparation
get_visit_guide       prepare_booking         confirm_booking
release_booking_hold  list_active_appointments prepare_reschedule
confirm_reschedule    release_reschedule_hold get_appointment
prepare_cancellation  confirm_cancellation    escalate_to_human
record_red_flag       get_current_time
```

排班和知识库查询使用短时缓存：排班 5 秒、知识检索 120 秒、科室和医生资料 300 秒。
创建、取消或改约预约后会主动清空排班缓存；当前方案不依赖修改 SSH 隧道。

### 数据库和隧道

医院数据使用独立 PostgreSQL + pgvector 容器，不修改现有 FlowNex 数据库：

- 容器：`hospital-pgvector`
- 数据库：`hospital_ops`、`hospital_kb`
- 远程宿主机地址：`127.0.0.1:5433`
- 本地 SSH 隧道：`127.0.0.1:15432`

本地 `.env` 中的两个连接串通过隧道访问：

```dotenv
HOSPITAL_OPS_DSN=postgresql://hospital_ops:密码@127.0.0.1:15432/hospital_ops
HOSPITAL_KB_DSN=postgresql://hospital_kb:密码@127.0.0.1:15432/hospital_kb
```

密码不要提交到 Git。仓库中的 `.env` 已在 `.gitignore` 内。

管理隧道：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/hospital_tunnel.ps1 -Action start
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/hospital_tunnel.ps1 -Action status
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/hospital_tunnel.ps1 -Action stop
```

服务器部署文件和说明见 [deploy/hospital/README.md](deploy/hospital/README.md)。

### 初始化演示数据

隧道启动后，在项目根目录执行：

```powershell
uv run hospital-seed
```

当前模拟数据规模：

- 1 家虚构医院
- 10 个科室
- 20 位医生
- 1120 条排班记录
- 30 篇知识文档及 30 个向量切片

没有可用的 embedding Key 时，可以使用本地确定性向量完成离线演示：

```powershell
uv run hospital-seed --hash-embeddings
```

`hash` embedding 只用于保证离线可运行，语义检索质量不等同于 DashScope `text-embedding-v3`。切换到 DashScope embedding 后必须重新执行 seed，否则查询向量和库内向量不在同一空间。

### 启动

直接双击 `startup-hospital.bat`。该脚本会依次：

1. 打开远程 pgvector SSH 隧道。
2. 执行 `uv sync`。
3. 检查或启动后端。
4. 打开桌面端，并默认选择“医院客服（演示）”。
5. 桌面端退出后关闭本次隧道。

也可以手动启动：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/hospital_tunnel.ps1 -Action start
uv run realtime-server
uv run realtime-desktop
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
- 医院模式只做虚构数据和个人学习演示，不接真实 HIS、短信、支付或人工坐席。
- 人工转接当前只写入 `hospital_ops.handoffs`，没有坐席端。
- 预约确认目前通过对话完成，桌面端尚未提供独立的预约确认卡片。
- 本地 hash embedding 只能离线演示；真实语义检索需要有效 DashScope embedding 权限。
- 真正的语音联调需要有效的 DashScope API Key 和已开通的模型权限。

