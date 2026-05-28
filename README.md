# Meeting Noter

实时智能笔记助手。前端负责录音、实时转写展示和交互式笔记编辑；后端负责腾讯 ASR 接入、ASR final chunk 修正、增量 Markdown 笔记生成，以及面向笔记的 LLM 交互。

## 功能

- 浏览器录音并通过 WebSocket 实时推送音频到后端。
- 腾讯云实时语音识别，支持普通实时识别，预留说话人分离开关。
- 每条 ASR final chunk 先经过 utterance 修正，再返回前端作为 final text。
- 基于修正后的转写持续生成结构化 Markdown 笔记。
- 支持在前端通过聊天或 `@段落` 指令调整整篇笔记或单个段落。
- 记录 LLM 行为日志，便于调试模型、耗时、fallback 和输出质量。

## 技术栈

- Frontend: Vite, React, TypeScript, React Markdown, lucide-react
- Backend: Python asyncio HTTP/WebSocket server
- ASR: 腾讯云 ASR Python SDK，位于 `asr_services/`
- LLM: `langchain-google-genai` / Gemini
- Note agent: LangGraph

## 目录

```text
.
├── backend/
│   ├── server.py              # HTTP + WebSocket 入口，端口 8765
│   ├── asr_session.py         # 会话、ASR SDK、音频写入、note flush
│   ├── utterance_corrector.py # ASR final chunk 修正
│   ├── note_agent.py          # 增量结构化笔记 agent
│   ├── note_interaction.py    # 聊天和段落级笔记编辑
│   ├── llm_logging.py         # LLM JSONL 日志
│   └── llm_runtime.py         # LLM 调用限流和错误识别
├── asr_services/              # 腾讯 ASR SDK
├── src/                       # React 前端
├── logs/llm.jsonl             # LLM 行为日志
├── package.json
└── requirements.txt
```

## 环境准备

建议使用项目当前开发环境：

```bash
conda activate base
npm install
pip install -r requirements.txt
```

`requirements.txt` 包含：

```text
websocket-client
langgraph
langchain-google-genai
langchain-openai
```

## 配置

在项目根目录创建 `.env`：

```bash
TENCENT_ASR_APPID=你的腾讯云 ASR APPID
TENCENT_ASR_SECRET_ID=你的腾讯云 SecretId
TENCENT_ASR_SECRET_KEY=你的腾讯云 SecretKey

GEMINI_API_KEY=你的 Gemini API Key

# 当前推荐：全部使用 lite，降低 429 和高延迟风险
UTTERANCE_CORRECTION_MODEL=gemini-3.1-flash-lite
NOTE_AGENT_MODEL=gemini-3.1-flash-lite
INTERACTIVE_NOTE_MODEL=gemini-3.1-flash-lite

# 腾讯普通实时识别，默认 16k_zh
TENCENT_ASR_STANDARD_ENGINE_MODEL_TYPE=16k_zh

# 默认关闭说话人分离，避免资源包不匹配
ENABLE_SPEAKER_DIARIZATION=0

# 可选超时
UTTERANCE_CORRECTION_TIMEOUT_SECONDS=10
UTTERANCE_CORRECTION_DEADLINE_SECONDS=7
NOTE_AGENT_TIMEOUT_SECONDS=18
NOTE_AGENT_DEADLINE_SECONDS=22
INTERACTIVE_NOTE_TIMEOUT_SECONDS=20
```

说话人分离如需开启：

```bash
ENABLE_SPEAKER_DIARIZATION=1
TENCENT_ASR_ENGINE_MODEL_TYPE=16k_zh_en_speaker
ASR_SENTENCE_STRATEGY=1
```

注意：腾讯云 ASR 的普通实时识别、会议/说话人分离、录音识别极速版等可能属于不同接口或资源包。当前后端默认走普通实时识别 WebSocket：`asr/v2`，不是 `asr/flash/v1`。

## 启动

```bash
conda activate base
npm run dev
```

默认地址：

```text
Frontend: http://127.0.0.1:5173/
Backend:  http://127.0.0.1:8765/
```

健康检查：

```bash
curl -s http://127.0.0.1:8765/api/health
```

## 使用流程

1. 打开 `http://127.0.0.1:5173/`。
2. 点击开始录音。
3. 后端创建 session 并连接腾讯 ASR。
4. 每条 ASR final chunk 会经过 `utterance_corrector` 修正。
5. 前端显示修正后的 final text。
6. `note_agent` 按批次生成结构化 Markdown 笔记。
7. 可在右侧聊天区使用自然语言调整笔记，或用 `@段落 N ...` 编辑指定段落。

## 后端接口

### `GET /api/health`

返回：

```json
{"ok": true}
```

### `POST /api/sessions`

创建录音会话。

返回：

```json
{
  "session_id": "...",
  "ws_url": "/ws?session_id=..."
}
```

### `WS /ws?session_id=...`

前端通过 WebSocket 发送控制消息和音频二进制。

常见消息：

- `start`: 启动 ASR
- `keepalive`: 心跳
- `flush_note`: 手动 flush 笔记
- `stop`: 停止会话

后端常见事件：

- `session_started`
- `asr_ready`
- `asr_partial`
- `raw_asr_final`
- `clean_asr_final`
- `note_update`
- `session_stopped`
- `error`

### `POST /api/ai/chat`

用于全局聊天或整份笔记调整。

### `POST /api/ai/rewrite`

用于段落级编辑、改写或删除。

## LLM 策略

当前默认全部使用：

```text
gemini-3.1-flash-lite
```

对应三个入口：

- utterance 修正：`UTTERANCE_CORRECTION_MODEL`
- 实时笔记：`NOTE_AGENT_MODEL`
- 交互编辑：`INTERACTIVE_NOTE_MODEL`

这样可以减少高阶模型的 429、503 和 fallback 延迟。后端仍保留基本错误处理和本地 fallback：

- utterance 修正超时后，会返回本地清洗文本。
- note agent 超过 `NOTE_AGENT_DEADLINE_SECONDS` 后，会返回本地结构化 fallback 笔记。
- LLM 行为会写入 `logs/llm.jsonl`。

## 日志

查看后端输出：

```bash
npm run dev
```

查看 LLM 行为：

```bash
tail -f logs/llm.jsonl
```

典型日志 action：

- `utterance_correction`
- `utterance_correction_timeout`
- `utterance_correction_error`
- `note_delta`
- `note_delta_timeout`
- `note_delta_error`
- `interactive_note_chat`
- `interactive_note_rewrite`

## 常见问题

### 腾讯 ASR 提示“资源包耗尽”

先确认：

- 是否误开代理或网络出口异常。
- `.env` 中 `TENCENT_ASR_APPID` 是否是购买资源包的 APPID。
- 当前代码默认使用普通实时识别 `asr/v2`，资源包是否覆盖该产品。
- 是否误开启了 `ENABLE_SPEAKER_DIARIZATION=1`，而资源包只覆盖普通实时识别。

### Gemini 返回 429

当前 README 推荐全部固定到 `gemini-3.1-flash-lite`。如果仍然 429，需要检查 Gemini API 项目计费/配额。Gemini 会员和 Google AI API 项目计费不一定是同一套额度。

### utterance 或 note 长时间无响应

检查这些环境变量：

```bash
UTTERANCE_CORRECTION_TIMEOUT_SECONDS=10
UTTERANCE_CORRECTION_DEADLINE_SECONDS=7
NOTE_AGENT_TIMEOUT_SECONDS=18
NOTE_AGENT_DEADLINE_SECONDS=22
```

后端使用 `request_timeout` 和外层 asyncio deadline，避免单次 LLM 调用长时间拖住实时链路。

### 前端端口不是 5173

如果 `5173` 被占用，Vite 会自动换端口。建议先释放旧进程，再重新运行：

```bash
lsof -nP -iTCP:5173 -sTCP:LISTEN
lsof -nP -iTCP:8765 -sTCP:LISTEN
```

## 构建

```bash
npm run build
```

预览生产构建：

```bash
npm run preview
```

## 安全说明

- 不要提交 `.env`。
- `logs/llm.jsonl` 会包含转写文本和模型输出，可能包含敏感信息。
- 如果用于真实会议或课堂，应先确认录音和转写的授权合规性。
