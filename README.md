# Meeting Noter

会议摘要 / 课堂录音笔记助手。前端使用 Vite + React + TypeScript + Tailwind CSS，后端使用 Python WebSocket + 腾讯 ASR SDK + LangGraph note-agent。

## 环境

后续启动请使用 conda base：

```bash
conda activate base
```

base 环境需要安装：

```bash
pip install -r requirements.txt
npm install
```

## .env

`.env` 放在项目根目录：

```text
/Users/wangshiwen/Desktop/workspace/meeting_noter/.env
```

至少需要：

```bash
TENCENT_ASR_APPID=你的APPID
TENCENT_ASR_SECRET_ID=你的SecretId
TENCENT_ASR_SECRET_KEY=你的SecretKey
GEMINI_API_KEY=你的GeminiKey
LLM_MODEL=gemini-3.1-flash-lite
ENABLE_SPEAKER_DIARIZATION=0
TENCENT_ASR_STANDARD_ENGINE_MODEL_TYPE=16k_zh
# 如果你的腾讯 ASR 资源包支持会议话者分离，再打开下面配置：
# ENABLE_SPEAKER_DIARIZATION=1
# TENCENT_ASR_ENGINE_MODEL_TYPE=16k_zh_en_speaker
# ASR_SENTENCE_STRATEGY=1
```

说话人分离默认关闭，以避免普通实时 ASR 资源包无法覆盖会议话者分离引擎时返回“资源包耗尽”。如果你的资源包支持 `16k_zh_en_speaker`，再打开 `ENABLE_SPEAKER_DIARIZATION=1`。后端也会在说话人分离启动失败时尝试回退普通识别。

## 启动

```bash
conda activate base
npm run dev
```

打开 Vite 输出的前端地址，默认是：

```text
http://127.0.0.1:5173
```

前端会先 `POST /api/sessions` 创建会话，再连接 `/ws?session_id=...`。点击停止按钮前，后端不会主动结束录音会话。
