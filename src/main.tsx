import React from "react";
import ReactDOM from "react-dom/client";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Download, FileText, Mic, Square, Trash2, Send, Sparkles } from "lucide-react";
import "./styles.css";

type ServerEvent = {
  type: string;
  text?: string;
  speaker?: string;
  note?: string;
  transcript?: string;
  raw_transcript?: string;
  raw_text?: string;
  message?: string;
  scope?: string;
  reason?: string;
  updated_at?: string;
  session_id?: string;
};

type AiInteractionResponse = {
  reply?: string;
  note?: string;
  block_content?: string;
  operation?: "chat" | "update_note" | "update_block" | "delete_block";
  style?: string;
};

type RecorderHandle = {
  stop: () => Promise<void>;
};

const NOTE_INTERVAL_SECONDS = 20;
const EMPTY_NOTE = "";

function downsampleTo16k(input: Float32Array, inputRate: number) {
  if (inputRate === 16000) return input;
  const ratio = inputRate / 16000;
  const length = Math.round(input.length / ratio);
  const output = new Float32Array(length);
  for (let i = 0; i < length; i += 1) {
    const start = Math.floor(i * ratio);
    const end = Math.min(Math.floor((i + 1) * ratio), input.length);
    let sum = 0;
    for (let j = start; j < end; j += 1) sum += input[j];
    output[i] = sum / Math.max(1, end - start);
  }
  return output;
}

function floatTo16BitPcm(float32: Float32Array) {
  const buffer = new ArrayBuffer(float32.length * 2);
  const view = new DataView(buffer);
  for (let i = 0; i < float32.length; i += 1) {
    const sample = Math.max(-1, Math.min(1, float32[i]));
    view.setInt16(i * 2, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true);
  }
  return buffer;
}

function downloadText(filename: string, text: string, mime = "text/plain;charset=utf-8") {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

async function createSession() {
  const response = await fetch("/api/sessions", { method: "POST" });
  if (!response.ok) throw new Error("创建录音会话失败");
  return response.json() as Promise<{ session_id: string; ws_url: string }>;
}

async function postJson<T>(url: string, payload: unknown): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(`请求失败: ${response.status}`);
  return response.json() as Promise<T>;
}

async function startRecorder(
  onEvent: (event: ServerEvent) => void,
  onStatus: (status: string) => void,
): Promise<RecorderHandle> {
  onStatus("创建会话...");
  const session = await createSession();
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${protocol}://${location.host}${session.ws_url}`);
  ws.binaryType = "arraybuffer";

  await new Promise<void>((resolve, reject) => {
    ws.onopen = () => resolve();
    ws.onerror = () => reject(new Error("WebSocket 连接失败"));
  });

  onStatus("申请麦克风权限...");
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });

  const audioContext = new AudioContext();
  const source = audioContext.createMediaStreamSource(stream);
  const processor = audioContext.createScriptProcessor(4096, 1, 1);
  let active = true;

  ws.onmessage = (message) => onEvent(JSON.parse(message.data) as ServerEvent);
  ws.onclose = () => {
    active = false;
    onStatus("连接已断开");
  };
  ws.send(JSON.stringify({ type: "start", note_interval: NOTE_INTERVAL_SECONDS }));

  processor.onaudioprocess = (event) => {
    if (!active || ws.readyState !== WebSocket.OPEN) return;
    const input = event.inputBuffer.getChannelData(0);
    const pcm = floatTo16BitPcm(downsampleTo16k(input, audioContext.sampleRate));
    ws.send(pcm);
  };

  const keepAliveTimer = window.setInterval(() => {
    if (active && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "keepalive", timestamp: Date.now() }));
    }
  }, 10_000);

  source.connect(processor);
  processor.connect(audioContext.destination);
  onStatus(`录音中，采样率 ${audioContext.sampleRate}Hz`);

  return {
    stop: async () => {
      active = false;
      window.clearInterval(keepAliveTimer);
      processor.disconnect();
      source.disconnect();
      stream.getTracks().forEach((track) => track.stop());
      await audioContext.close();
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "stop" }));
        ws.close();
      }
    },
  };
}

function formatTime(date = new Date()) {
  return date.toLocaleTimeString("zh-CN", { hour12: false });
}

function parseLine(line: string) {
  const colonIndex = line.indexOf("：");
  if (colonIndex !== -1) {
    return {
      speaker: line.substring(0, colonIndex).trim(),
      text: line.substring(colonIndex + 1).trim(),
    };
  }
  const engColonIndex = line.indexOf(":");
  if (engColonIndex !== -1) {
    return {
      speaker: line.substring(0, engColonIndex).trim(),
      text: line.substring(engColonIndex + 1).trim(),
    };
  }
  return {
    speaker: "",
    text: line.trim(),
  };
}

// i18n support
type Language = "zh" | "en";
type ViewMode = "chat" | "workspace";

const translations = {
  zh: {
    title: "会议摘要 & 课堂录音笔记助手",
    subtitle: "AI 驱动的实时转写、结构化纪要及 Cornell 复习线索整理",
    startRecord: "开始录音",
    stopRecord: "停止",
    clear: "清空",
    smartNotes: "智能会议笔记",
    downloadNotes: "下载笔记",
    notesEmptyTitle: "智能会议笔记会在这里自动生成",
    notesEmptySubtitle: "录音开始后，AI 会根据实时转写内容整理出结构化纪要与要点",
    transcriptTitle: "会议转写记录",
    downloadClean: "下载原文",
    downloadRaw: "原始 ASR",
    transcriptEmptyTitle: "等待语音输入...",
    transcriptEmptySubtitle: "开始录音后，系统将自动进行实时转写",
    systemLog: "系统状态日志",
    noEvents: "暂无事件",
    collapse: "收起 ▲",
    expand: "展开 ▼",
    speaking: "正在转写...",
    welcome: "你好！我是您的智能录音与会议笔记助手。您可以直接点击下方的 **开始录音** 开始记录会话。录音过程中我会实时为您转写并生成结构化会议笔记。您也可以在下方输入指令与我聊天，或者通过点击 **悬浮 AI 鼠标** 并在左侧笔记区选择特定段落，输入指令（如：`@段落 1 翻译成英文`）来进行交互式编辑修改。",
    chatPlaceholder: "输入消息或使用 @ 引用段落...",
    send: "发送",
    targetingModeBanner: "请在左侧笔记中选择要修改的段落...",
    cancelTargeting: "取消定位",
    floatingCursorTooltip: "定位编辑笔记",
    backToHome: "◀ 返回主页",
    suggestChips: [
      "帮我整理今天会议的重点",
      "生成一份 Cornell 格式的复习线索",
      "开始录音，记录今天的讲座"
    ],
    loadingRewrite: "AI 正在重构此段落...",
    chatTitle: "AI 智能对话"
  },
  en: {
    title: "Meeting Summarizer & Class Recorder",
    subtitle: "AI-powered real-time transcription, structured minutes & Cornell notes",
    startRecord: "Start Recording",
    stopRecord: "Stop",
    clear: "Clear",
    smartNotes: "Smart Meeting Notes",
    downloadNotes: "Download Notes",
    notesEmptyTitle: "Smart Meeting Notes will generate here",
    notesEmptySubtitle: "Once recording starts, AI will generate structured minutes and key points based on the transcript.",
    transcriptTitle: "Meeting Transcript",
    downloadClean: "Download Clean",
    downloadRaw: "Raw ASR",
    transcriptEmptyTitle: "Waiting for audio input...",
    transcriptEmptySubtitle: "Once recording starts, real-time transcription will appear here.",
    systemLog: "System Status Log",
    noEvents: "No events",
    collapse: "Collapse ▲",
    expand: "Expand ▼",
    speaking: "Transcribing...",
    welcome: "Hello! I am your smart recorder & meeting notes assistant. You can click **Start Recording** below to begin. During recording, I will transcribe and generate structured notes in real-time. You can also chat with me here, or click the **Floating AI Cursor** and select a paragraph in the notes, then type instructions (e.g., `@Paragraph 1 translate to English`) for interactive edits.",
    chatPlaceholder: "Type a message or use @ to reference a paragraph...",
    send: "Send",
    targetingModeBanner: "Please select a paragraph in the notes to edit...",
    cancelTargeting: "Cancel Targeting",
    floatingCursorTooltip: "Target & Edit Notes",
    backToHome: "◀ Back to Home",
    suggestChips: [
      "Help me summarize today's meeting key points",
      "Generate Cornell notes format review outline",
      "Start recording to log today's lecture"
    ],
    loadingRewrite: "AI is rewriting this paragraph...",
    chatTitle: "AI Assistant Chat"
  }
};

function translateStatus(status: string, lang: Language) {
  if (lang === "zh") return status;
  if (status === "未开始") return "Not Started";
  if (status === "已停止") return "Stopped";
  if (status === "启动中...") return "Starting...";
  if (status === "正在停止...") return "Stopping...";
  if (status === "创建会话...") return "Creating session...";
  if (status === "申请麦克风权限...") return "Requesting microphone permission...";
  if (status === "连接已断开") return "Connection disconnected";
  if (status.startsWith("录音中，采样率")) {
    const hz = status.match(/\d+Hz/)?.[0] || "16000Hz";
    return `Recording, sample rate ${hz}`;
  }
  return status;
}

function translateSpeaker(speaker: string, lang: Language) {
  if (lang === "zh") return speaker;
  if (speaker === "未分配") return "Unassigned";
  if (speaker.startsWith("发言人")) {
    const num = speaker.replace("发言人", "").trim();
    return `Speaker ${num}`;
  }
  return speaker;
}

function translateEvent(eventStr: string, lang: Language) {
  if (lang === "zh") return eventStr;
  
  if (eventStr.length < 9) return eventStr;
  const timePart = eventStr.substring(0, 9);
  const textPart = eventStr.substring(9);
  
  let translatedText = textPart;
  if (textPart === "会话已开始") translatedText = "Session started";
  else if (textPart === "ASR 已连接") translatedText = "ASR connected";
  else if (textPart === "会话已停止") translatedText = "Session stopped";
  else if (textPart.startsWith("笔记已更新")) {
    const reason = textPart.match(/\((.*?)\)/)?.[1];
    translatedText = `Notes updated${reason ? ` (${reason === "silence" ? "silence" : reason === "interval" ? "interval" : reason})` : ""}`;
  }
  else if (textPart.startsWith("错误: ")) {
    translatedText = `Error: ${textPart.substring(4)}`;
  }
  else if (textPart.startsWith("提示: ")) {
    translatedText = `Notice: ${textPart.substring(4)}`;
  }
  else if (textPart.startsWith("启动失败: ")) {
    translatedText = `Failed to start: ${textPart.substring(5)}`;
  }

  return `${timePart}${translatedText}`;
}

function App() {
  const [lang, setLang] = React.useState<Language>("zh");
  const [viewMode, setViewMode] = React.useState<ViewMode>("chat");
  const [status, setStatus] = React.useState("未开始");
  const [isRecording, setIsRecording] = React.useState(false);
  const [partial, setPartial] = React.useState("");
  const [rawLines, setRawLines] = React.useState<string[]>([]);
  const [transcriptLines, setTranscriptLines] = React.useState<string[]>([]);
  const [note, setNote] = React.useState(EMPTY_NOTE);
  const [events, setEvents] = React.useState<string[]>([]);
  const [showEvents, setShowEvents] = React.useState(false);
  
  // Chat States
  const [chatMessages, setChatMessages] = React.useState<Array<{ role: "user" | "assistant"; text: string }>>([]);
  const [chatInput, setChatInput] = React.useState("");
  const [isTargetingMode, setIsTargetingMode] = React.useState(false);
  const [loadingParagraphId, setLoadingParagraphId] = React.useState<number | null>(null);

  const recorderRef = React.useRef<RecorderHandle | null>(null);
  const inputRef = React.useRef<HTMLInputElement>(null);
  
  // Container refs for auto scroll
  const notesScrollRef = React.useRef<HTMLDivElement>(null);
  const transcriptScrollRef = React.useRef<HTMLDivElement>(null);
  const chatScrollRef = React.useRef<HTMLDivElement>(null);

  const rawTranscript = rawLines.join("\n");
  const transcript = transcriptLines.join("\n");

  const t = translations[lang];

  // Initialize welcome message once
  React.useEffect(() => {
    setChatMessages([
      {
        role: "assistant",
        text: translations[lang].welcome
      }
    ]);
  }, [lang]);

  const pushEvent = React.useCallback((line: string) => {
    setEvents((prev) => [`${formatTime()} ${line}`, ...prev].slice(0, 80));
  }, []);

  const handleServerEvent = React.useCallback((event: ServerEvent) => {
    if (event.type === "session_started") {
      if (event.note) setNote(event.note);
      pushEvent("会话已开始");
      return;
    }
    if (event.type === "asr_ready") {
      pushEvent("ASR 已连接");
      return;
    }
    if (event.type === "asr_partial") {
      setPartial(event.text || "");
      return;
    }
    if (event.type === "raw_asr_final") {
      const text = (event.text || "").trim();
      const speaker = event.speaker || "未分配";
      setPartial("");
      if (text) setRawLines((prev) => [...prev, `${speaker}：${text}`]);
      return;
    }
    if (event.type === "clean_asr_final") {
      const text = (event.text || "").trim();
      const speaker = event.speaker || "未分配";
      if (text) setTranscriptLines((prev) => [...prev, `${speaker}：${text}`]);
      return;
    }
    if (event.type === "note_update") {
      if (event.note) setNote(event.note);
      pushEvent(`笔记已更新${event.reason ? ` (${event.reason})` : ""}`);
      return;
    }
    if (event.type === "session_stopped") {
      if (event.transcript) setTranscriptLines(event.transcript.split("\n").filter(Boolean));
      if (event.raw_transcript) setRawLines(event.raw_transcript.split("\n").filter(Boolean));
      if (event.note) setNote(event.note);
      pushEvent("会话已停止");
      setIsRecording(false);
      setStatus("已停止");
      return;
    }
    if (event.type === "error") {
      pushEvent(`错误: ${event.message || event.scope || "未知错误"}`);
      setStatus(event.message || "发生错误");
      return;
    }
    if (event.type === "warning") {
      pushEvent(`提示: ${event.message || event.scope || "注意"}`);
    }
  }, [pushEvent]);

  const start = async () => {
    setEvents([]);
    setPartial("");
    setRawLines([]);
    setTranscriptLines([]);
    setStatus("启动中...");
    setViewMode("workspace"); // Transition layout
    try {
      recorderRef.current = await startRecorder(handleServerEvent, setStatus);
      setIsRecording(true);
    } catch (error) {
      setIsRecording(false);
      const message = error instanceof Error ? error.message : "启动失败";
      setStatus(message);
      pushEvent(`启动失败: ${message}`);
    }
  };

  const stop = async () => {
    setStatus("正在停止...");
    await recorderRef.current?.stop();
    recorderRef.current = null;
    setIsRecording(false);
  };

  const clear = () => {
    setPartial("");
    setRawLines([]);
    setTranscriptLines([]);
    setEvents([]);
    setNote(EMPTY_NOTE);
    setLoadingParagraphId(null);
  };

  // Memoized parsed structures
  const parsedTranscript = React.useMemo(() => {
    return transcriptLines.map(parseLine);
  }, [transcriptLines]);

  const parsedPartial = React.useMemo(() => {
    if (!partial) return [];
    return partial.split("\n").filter((l) => l.trim().length > 0).map(parseLine);
  }, [partial]);

  // Split notes into block level elements
  const noteBlocks = React.useMemo(() => {
    if (!note.trim()) return [];
    return note.split("\n\n").map((content, index) => ({
      id: index,
      content: content.trim()
    }));
  }, [note]);

  // Auto scroll helper
  const scrollToBottom = (ref: React.RefObject<HTMLDivElement | null>) => {
    if (ref.current) {
      ref.current.scrollTo({
        top: ref.current.scrollHeight,
        behavior: "smooth",
      });
    }
  };

  React.useEffect(() => {
    scrollToBottom(notesScrollRef);
  }, [note, loadingParagraphId]);

  React.useEffect(() => {
    scrollToBottom(transcriptScrollRef);
  }, [transcriptLines, partial]);

  React.useEffect(() => {
    scrollToBottom(chatScrollRef);
  }, [chatMessages]);

  // Autocomplete suggest menu checks when typing @
  const lastAtIdx = chatInput.lastIndexOf("@");
  const isTypingTag = lastAtIdx !== -1 && (lastAtIdx === 0 || chatInput[lastAtIdx - 1] === " ") && !chatInput.slice(lastAtIdx).includes(" ");

  const handleSendMessage = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!chatInput.trim()) return;

    const message = chatInput.trim();
    setChatInput("");

    // Add user message
    setChatMessages((prev) => [...prev, { role: "user", text: message }]);
    setTimeout(() => scrollToBottom(chatScrollRef), 50);

    // Regex check for block instructions: @段落 1 or @Paragraph 1
    const match = message.match(/^@(?:段落|Paragraph)\s*(\d+)(.*)/i);
    if (match) {
      const blockNum = parseInt(match[1]);
      const blockIndex = blockNum - 1;
      const instruction = match[2].trim();

      if (blockIndex >= 0 && blockIndex < noteBlocks.length) {
        setLoadingParagraphId(blockIndex);
        pushEvent(lang === "zh" ? `AI 正在对段落 ${blockNum} 进行定位编辑...` : `AI is editing paragraph ${blockNum}...`);
        try {
          const currentBlockContent = noteBlocks[blockIndex].content;
          const result = await postJson<AiInteractionResponse>("/api/ai/rewrite", {
            instruction,
            block_index: blockIndex,
            block_content: currentBlockContent,
            note,
            transcript,
            language: lang,
          });

          if (result.operation === "delete_block") {
            const updatedBlocks = noteBlocks.filter((block) => block.id !== blockIndex);
            setNote(updatedBlocks.map((block) => block.content).join("\n\n"));
          } else {
            const updatedBlocks = [...noteBlocks];
            updatedBlocks[blockIndex] = {
              ...updatedBlocks[blockIndex],
              content: result.block_content || currentBlockContent,
            };
            setNote(updatedBlocks.map((block) => block.content).join("\n\n"));
          }
          setChatMessages((prev) => [
            ...prev,
            {
              role: "assistant",
              text: result.reply || (lang === "zh" ? `段落 ${blockNum} 已更新。` : `Paragraph ${blockNum} updated.`),
            }
          ]);
          pushEvent(lang === "zh" ? `段落 ${blockNum} 编辑完成。` : `Paragraph ${blockNum} editing complete.`);
          setTimeout(() => scrollToBottom(chatScrollRef), 50);
        } catch (error) {
          const errorMessage = error instanceof Error ? error.message : "AI 编辑失败";
          setChatMessages((prev) => [
            ...prev,
            {
              role: "assistant",
              text: lang === "zh" ? `这次段落编辑失败：${errorMessage}` : `Paragraph editing failed: ${errorMessage}`,
            }
          ]);
          pushEvent(lang === "zh" ? `段落 ${blockNum} 编辑失败。` : `Paragraph ${blockNum} editing failed.`);
        } finally {
          setLoadingParagraphId(null);
        }
      } else {
        setChatMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            text: lang === "zh" 
              ? `未找到段落 ${blockNum}，请确认左侧笔记中包含该标号的段落。` 
              : `Paragraph ${blockNum} not found. Please confirm the label exists in the notes.`
          }
        ]);
        setTimeout(() => scrollToBottom(chatScrollRef), 50);
      }
    } else {
      try {
        const result = await postJson<AiInteractionResponse>("/api/ai/chat", {
          message,
          note,
          transcript,
          raw_transcript: rawTranscript,
          language: lang,
        });
        if (result.operation === "update_note" && result.note) {
          setNote(result.note);
          if (viewMode !== "workspace") setViewMode("workspace");
          pushEvent(lang === "zh" ? "AI 已更新整份笔记。" : "AI updated the full note.");
        }
        setChatMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            text: result.reply || (lang === "zh" ? "已处理。" : "Done."),
          }
        ]);
        setTimeout(() => scrollToBottom(chatScrollRef), 50);
      } catch (error) {
        const errorMessage = error instanceof Error ? error.message : "AI 请求失败";
        setChatMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            text: lang === "zh" ? `这次请求失败：${errorMessage}` : `Request failed: ${errorMessage}`,
          }
        ]);
      }
    }
  };

  return (
    <main className="h-screen bg-[#cbd5e1] text-ink flex flex-col p-2 md:p-3 overflow-hidden">
      {/* Header Section */}
      <header className="w-full max-w-[98%] mx-auto px-4 py-2 flex flex-col gap-2 border border-slate-200/50 md:flex-row md:items-center md:justify-between shrink-0 bg-white/90 backdrop-blur shadow-sm rounded-xl mb-2">
        <div className="flex items-center gap-2.5">
          <div className="h-8 w-8 bg-accent text-white rounded-lg flex items-center justify-center shadow-md shrink-0">
            <FileText size={16} />
          </div>
          <div>
            <h1 className="text-base font-bold tracking-tight text-slate-900 font-display select-none">{t.title}</h1>
            <p className="text-[9px] text-slate-500 font-medium select-none">{t.subtitle}</p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 ml-auto md:ml-0">
          {/* Unified Sleek Recorder Control Panel */}
          <div className="flex items-center gap-1.5 bg-slate-100 rounded-full px-2.5 py-1 border border-slate-200/60 shadow-inner">
            <div className="flex items-center gap-1 px-1">
              <span className={`h-2 w-2 rounded-full ${isRecording ? "bg-red-500 pulse-dot" : "bg-slate-400"}`} />
              <span className="text-[10px] font-semibold text-slate-600 select-none">
                {translateStatus(status, lang)}
              </span>
            </div>
            <div className="h-3.5 w-px bg-slate-300 mx-0.5" />
            <div className="flex gap-1">
              <button
                onClick={isRecording ? stop : start}
                disabled={status === "启动中..." || status === "正在停止..."}
                className={`control rounded-full text-[9px] h-6 px-2.5 flex items-center gap-1 transition-all ${
                  isRecording
                    ? "bg-red-50 text-red-600 border-red-200 hover:bg-red-100/70"
                    : "bg-accent/10 text-accent border-accent/20 hover:bg-accent hover:text-white"
                }`}
              >
                {isRecording ? <Square size={8} className="text-red-500" /> : <Mic size={8} />}
                {isRecording ? t.stopRecord : t.startRecord}
              </button>
              <button
                onClick={clear}
                className="control rounded-full text-[9px] h-6 px-2 bg-slate-50 text-slate-600 border-slate-200 hover:bg-slate-100/70 flex items-center gap-1"
                title={t.clear}
              >
                <Trash2 size={8} />
                {t.clear}
              </button>
            </div>
          </div>

          {/* View Mode Back to Home Button */}
          {viewMode === "workspace" && (
            <button
              className="control rounded-full text-[9px] h-7 px-3 bg-white border border-slate-200 text-slate-700 hover:bg-slate-50 hover:text-accent shadow-sm"
              onClick={() => {
                setViewMode("chat");
                setIsTargetingMode(false);
              }}
            >
              {t.backToHome}
            </button>
          )}

          {/* Language Switcher */}
          <div className="flex items-center rounded-full border border-slate-200 bg-slate-100 p-0.5 shadow-inner">
            <button
              className={`px-2 py-0.5 text-[9px] font-bold rounded-full transition-all duration-200 ${
                lang === "zh"
                  ? "bg-accent text-white shadow-sm"
                  : "text-slate-600 hover:text-slate-900 hover:bg-white/50"
              }`}
              onClick={() => setLang("zh")}
            >
              中
            </button>
            <button
              className={`px-2 py-0.5 text-[9px] font-bold rounded-full transition-all duration-200 ${
                lang === "en"
                  ? "bg-accent text-white shadow-sm"
                  : "text-slate-600 hover:text-slate-900 hover:bg-white/50"
              }`}
              onClick={() => setLang("en")}
            >
              EN
            </button>
          </div>
        </div>
      </header>

      {/* VIEW MODE A: Large Welcome Chat (Homepage styled like a closed Single Notebook) */}
      {viewMode === "chat" && (
        <section className="flex-grow max-w-4xl w-full mx-auto px-4 py-2 flex flex-col gap-4 min-h-0">
          <div className="flex-1 bg-[#13227a] rounded-2xl p-1 md:p-1.5 shadow-2xl flex flex-col min-h-0 relative border border-slate-700/30">
            <div className="flex-1 bg-white rounded-xl shadow-inner border border-slate-200 p-6 flex flex-col min-h-0 relative pl-12 pr-6">
              {/* Spiral binders on the left edge of the page */}
              <div className="absolute left-0 top-4 bottom-4 w-6 flex flex-col justify-between py-4 pointer-events-none select-none z-20">
                {Array.from({ length: 12 }).map((_, i) => (
                  <div key={i} className="flex items-center w-6 h-3 relative">
                    <div className="absolute left-2.5 w-1 h-2 bg-slate-900 rounded-sm shadow-inner" />
                    <div className="w-5 h-2 bg-gradient-to-r from-slate-400 via-slate-100 to-slate-500 rounded-full border border-slate-600/30 shadow-md -translate-x-0.5" />
                  </div>
                ))}
              </div>

              {/* Scrollable messages container */}
              <div ref={chatScrollRef} className="flex-grow overflow-y-auto space-y-4 pr-2 mb-4 min-h-0">
                {chatMessages.map((msg, idx) => (
                  <div key={idx} className={`flex flex-col ${msg.role === "user" ? "items-end" : "items-start"}`}>
                    <div className={`chat-msg ${msg.role === "user" ? "user" : "assistant"} !leading-relaxed tracking-wide text-[14px]`}>
                      <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.text}</ReactMarkdown>
                    </div>
                  </div>
                ))}
              </div>

              {/* Quick Suggestion Chips */}
              <div className="flex flex-wrap gap-1.5 mb-3 shrink-0">
                {t.suggestChips.map((chip, idx) => (
                  <button
                    key={idx}
                    onClick={() => {
                      setChatInput(chip);
                      inputRef.current?.focus();
                    }}
                    className="px-2.5 py-1 text-[11px] rounded-full border border-slate-200 text-slate-600 bg-slate-50 hover:bg-slate-100 hover:text-accent transition duration-150 font-medium"
                  >
                    {chip}
                  </button>
                ))}
              </div>

              {/* Bottom Input Area inside Chat Panel */}
              <form onSubmit={handleSendMessage} className="relative border-t border-slate-100 pt-3 shrink-0">
                <div className="flex items-center gap-2 border border-slate-300 rounded-xl bg-white px-3 py-1.5 shadow-sm focus-within:border-accent transition">
                  <input
                    ref={inputRef}
                    type="text"
                    value={chatInput}
                    onChange={(e) => setChatInput(e.target.value)}
                    placeholder={t.chatPlaceholder}
                    className="flex-1 bg-transparent text-sm text-slate-800 focus:outline-none"
                  />
                  <button type="submit" className="icon-control text-accent border-none h-7 w-7 hover:bg-slate-50 rounded-lg">
                    <Send size={14} />
                  </button>
                </div>
              </form>
            </div>
          </div>
        </section>
      )}

      {/* VIEW MODE B: Split Panels Workspace styled like an open Double-Page Notebook */}
      {viewMode === "workspace" && (
        <section className="flex-grow mx-auto w-full max-w-[98%] px-4 py-1 flex flex-col gap-4 min-h-0">
          {/* Interactive Targeting mode indicator */}
          {isTargetingMode && (
            <div className="flex items-center justify-between bg-accent/10 border border-accent/20 px-4 py-1.5 rounded-xl animate-pulse shrink-0">
              <span className="text-xs font-semibold text-accent flex items-center gap-2">
                <Sparkles size={14} className="animate-spin" />
                {t.targetingModeBanner}
              </span>
              <button
                className="text-xs text-accent hover:underline font-bold"
                onClick={() => setIsTargetingMode(false)}
              >
                {t.cancelTargeting}
              </button>
            </div>
          )}

          {/* Double-page Notebook cover container with very narrow blue borders */}
          <div className="flex-grow flex flex-col md:flex-row gap-0 bg-[#13227a] rounded-2xl p-1 md:p-1.5 pb-1.5 md:pb-2 shadow-2xl relative min-h-0 border border-slate-700/30">
            
            {/* Left Page (Smart Notes) */}
            <section className="flex-grow flex-[1.4] bg-white rounded-xl shadow-md border-r border-slate-100 p-5 md:p-6 flex flex-col min-h-0 relative pr-8">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-2 mb-3 shrink-0">
                <div className="panel-title text-base font-semibold text-slate-900">
                  <FileText size={18} className="text-accent" />
                  {t.smartNotes}
                </div>
                <button
                  className="control text-xs h-7 px-3 rounded-full"
                  onClick={() => downloadText(`meeting-note-${Date.now()}.md`, note, "text/markdown;charset=utf-8")}
                  disabled={!note.trim()}
                >
                  <Download size={12} />
                  {t.downloadNotes}
                </button>
              </div>
              <div ref={notesScrollRef} className="flex-grow overflow-y-auto pr-2 space-y-2">
                {note.trim() ? (
                  noteBlocks.map((block) => {
                    const isTargeting = isTargetingMode;
                    const isLoading = loadingParagraphId === block.id;

                    return (
                      <div
                        key={block.id}
                        onClick={() => {
                          if (isTargeting) {
                            setIsTargetingMode(false);
                            setChatInput((prev) => {
                              const cleanInput = prev.startsWith("@") ? prev.replace(/^@[^\s]*\s*/, "") : prev;
                              return `@段落 ${block.id + 1} ${cleanInput}`;
                            });
                            inputRef.current?.focus();
                          }
                        }}
                        className={`group ${
                          isTargeting ? "editable-paragraph-hover" : "p-1 rounded"
                        } ${isLoading ? "shimmer-active py-4 px-3" : ""}`}
                      >
                        {isTargeting && (
                          <span className="absolute top-1 right-2 text-[9px] font-bold bg-accent/10 text-accent px-1 py-0.5 rounded border border-accent/20 select-none pointer-events-none font-sans">
                            @段落 {block.id + 1}
                          </span>
                        )}
                        {isLoading ? (
                          <div className="flex items-center gap-2 text-xs text-accent font-medium">
                            <span className="h-1.5 w-1.5 rounded-full bg-accent animate-ping" />
                            {t.loadingRewrite}
                          </div>
                        ) : (
                          <div className="markdown-body">
                            <ReactMarkdown remarkPlugins={[remarkGfm]}>{block.content}</ReactMarkdown>
                          </div>
                        )}
                      </div>
                    );
                  })
                ) : (
                  <div className="flex h-full min-h-[250px] flex-col items-center justify-center text-center text-sm text-slate-400">
                    <div className="p-4 rounded-full bg-slate-50 mb-3 border border-slate-100">
                      <FileText className="h-8 w-8 text-slate-300" />
                    </div>
                    <p className="font-semibold text-slate-700">{t.notesEmptyTitle}</p>
                    <p className="text-xs text-slate-400 mt-1 max-w-[280px]">{t.notesEmptySubtitle}</p>
                  </div>
                )}
              </div>
            </section>

            {/* Center divider: Binder rings mimicking the double-page SVG binding */}
            <div className="absolute left-1/2 top-4 bottom-4 w-8 -ml-4 flex flex-col justify-between py-4 pointer-events-none select-none z-20 hidden md:flex">
              {Array.from({ length: 14 }).map((_, i) => (
                <div key={i} className="flex items-center justify-center w-8 h-3 relative">
                  <div className="absolute left-0 w-1 h-2.5 bg-slate-900 rounded-sm shadow-inner" />
                  <div className="absolute right-0 w-1 h-2.5 bg-slate-900 rounded-sm shadow-inner" />
                  <div className="w-8 h-2 bg-gradient-to-r from-slate-400 via-slate-100 to-slate-500 rounded-full border border-slate-600/30 shadow-md -mx-0.5" />
                </div>
              ))}
            </div>

            {/* Right Page (Transcript + Chat stacked vertically) */}
            <section className="flex-grow flex-[1] bg-white rounded-xl shadow-md border-l border-slate-100 p-5 md:p-6 flex flex-col min-h-0 relative pl-8 mt-4 md:mt-0">
              
              {/* Upper Section: Transcript (Rendered inline to fit more text, smaller font) */}
              <div className="h-[35%] flex flex-col min-h-0 border-b border-slate-100 pb-2 mb-3">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-2 mb-2 shrink-0">
                  <div className="panel-title text-sm font-semibold text-slate-900">
                    <Mic size={16} className="text-accent" />
                    {t.transcriptTitle}
                  </div>
                  <div className="flex gap-2">
                    <button
                      className="control text-[10px] h-6 px-2.5 rounded-full"
                      onClick={() => downloadText(`transcript-${Date.now()}.txt`, transcript)}
                      disabled={!transcript}
                    >
                      <Download size={10} />
                      {t.downloadClean}
                    </button>
                    <button
                      className="control text-[10px] h-6 px-2.5 rounded-full"
                      onClick={() => downloadText(`raw-asr-${Date.now()}.txt`, rawTranscript)}
                      disabled={!rawTranscript}
                    >
                      <Download size={10} />
                      {t.downloadRaw}
                    </button>
                  </div>
                </div>
                <div ref={transcriptScrollRef} className="flex-grow overflow-y-auto pr-2">
                  {parsedTranscript.length === 0 && parsedPartial.length === 0 ? (
                    <div className="flex h-full min-h-[100px] flex-col items-center justify-center text-center text-xs text-slate-400">
                      <p className="font-semibold text-slate-700">{t.transcriptEmptyTitle}</p>
                      <p className="text-[10px] text-slate-400 mt-0.5 max-w-[200px]">{t.transcriptEmptySubtitle}</p>
                    </div>
                  ) : (
                    <div className="text-xs leading-relaxed tracking-wide text-slate-700 font-normal">
                      {parsedTranscript.map((item, idx) => (
                        <span key={`final-${idx}`} className="text-slate-800 font-normal mr-1.5">
                          {item.text}
                        </span>
                      ))}
                      {parsedPartial.map((item, idx) => (
                        <span key={`partial-${idx}`} className="text-slate-400 italic animate-pulse mr-1.5">
                          {item.text}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              {/* Lower Section: AI Chat Panel */}
              <div className="h-[65%] flex flex-col min-h-0">
                <div className="flex items-center gap-2 border-b border-slate-100 pb-2 mb-2 shrink-0">
                  <Sparkles size={16} className="text-accent" />
                  <span className="text-sm font-semibold text-slate-900">
                    {t.chatTitle}
                  </span>
                </div>

                {/* Chat message history container */}
                <div ref={chatScrollRef} className="flex-1 overflow-y-auto space-y-3 pr-2 mb-2 min-h-0">
                  {chatMessages.map((msg, idx) => (
                    <div key={idx} className={`flex flex-col ${msg.role === "user" ? "items-end" : "items-start"}`}>
                      <div className={`chat-msg ${msg.role === "user" ? "user" : "assistant"} !p-3 !text-[13px] !leading-relaxed tracking-wide`}>
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.text}</ReactMarkdown>
                      </div>
                    </div>
                  ))}
                </div>

                {/* Suggested Chips inside Workspace Chat */}
                <div className="flex flex-wrap gap-1 mb-2 shrink-0 max-h-16 overflow-y-auto">
                  {t.suggestChips.map((chip, idx) => (
                    <button
                      key={idx}
                      onClick={() => {
                        setChatInput(chip);
                        inputRef.current?.focus();
                      }}
                      className="px-2.5 py-0.5 text-[10px] rounded-full border border-slate-200 text-slate-600 bg-slate-50 hover:bg-slate-100 hover:text-accent transition duration-150 font-medium"
                    >
                      {chip}
                    </button>
                  ))}
                </div>

                {/* Workspace Chat Input Form */}
                <form onSubmit={handleSendMessage} className="relative shrink-0 pt-2 border-t border-slate-100">
                  {/* @ Autocomplete Menu */}
                  {isTypingTag && noteBlocks.length > 0 && (
                    <div className="absolute bottom-full mb-2 left-0 w-full rounded-xl border border-slate-200 bg-white p-2 shadow-lg z-50 max-h-36 overflow-y-auto">
                      <div className="text-[9px] font-bold text-slate-400 uppercase px-2 py-1 tracking-wider border-b border-slate-100 mb-1">
                        {lang === "zh" ? "引用笔记段落" : "Reference Note Paragraph"}
                      </div>
                      {noteBlocks.map((block) => (
                        <button
                          key={block.id}
                          type="button"
                          className="w-full text-left px-2 py-1 rounded-lg text-[10px] text-slate-700 hover:bg-slate-50 hover:text-accent font-medium truncate flex items-center"
                          onClick={() => {
                            const beforeAt = chatInput.substring(0, lastAtIdx);
                            setChatInput(`${beforeAt}@段落 ${block.id + 1} `);
                            inputRef.current?.focus();
                          }}
                        >
                          <span className="font-semibold text-accent mr-2 shrink-0">@段落 {block.id + 1}</span>
                          <span className="truncate">{block.content.substring(0, 20)}</span>
                        </button>
                      ))}
                    </div>
                  )}

                  <div className="flex items-center gap-2 border border-slate-300 rounded-xl bg-white px-3 py-1.5 shadow-sm focus-within:border-accent transition">
                    <input
                      ref={inputRef}
                      type="text"
                      value={chatInput}
                      onChange={(e) => setChatInput(e.target.value)}
                      placeholder={t.chatPlaceholder}
                      className="flex-1 bg-transparent text-sm text-slate-800 focus:outline-none"
                    />
                    <button type="submit" className="icon-control text-accent border-none h-7 w-7 hover:bg-slate-50 rounded-lg shrink-0">
                      <Send size={14} />
                    </button>
                  </div>
                </form>

              </div>

            </section>
          </div>

          {/* Floating AI Mouse Cursor Badge */}
          <div className="fixed bottom-8 right-8 z-40">
            <button
              onClick={() => setIsTargetingMode(!isTargetingMode)}
              className={`p-3 rounded-full bg-accent text-white shadow-lg pulse-ai hover:bg-[#0c164f] transition-all flex items-center justify-center ${
                isTargetingMode ? "bg-[#0c164f] ring-2 ring-accent/30" : ""
              }`}
              title={t.floatingCursorTooltip}
            >
              <Sparkles size={18} className={isTargetingMode ? "animate-spin" : ""} />
            </button>
          </div>

        </section>
      )}
    </main>
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
