import React from "react";
import ReactDOM from "react-dom/client";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Download, FileText, Mic, Square, Trash2 } from "lucide-react";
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

const translations = {
  zh: {
    title: "会议摘要 & 课堂录音笔记助手",
    subtitle: "AI 驱动的话者分离、实时转写、结构化纪要及 Cornell 复习线索整理",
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
    transcriptEmptySubtitle: "开始录音后，系统将自动进行话者分离与实时转写",
    systemLog: "系统状态日志",
    noEvents: "暂无事件",
    collapse: "收起 ▲",
    expand: "展开 ▼",
    speaking: "正在说话...",
  },
  en: {
    title: "Meeting Summarizer & Class Recorder",
    subtitle: "AI-powered speaker diarization, real-time transcription, structured minutes & Cornell notes",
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
    transcriptEmptySubtitle: "Once recording starts, speaker diarization & real-time transcription will appear here.",
    systemLog: "System Status Log",
    noEvents: "No events",
    collapse: "Collapse ▲",
    expand: "Expand ▼",
    speaking: "Speaking...",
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
  
  // Format is typically "HH:MM:SS text"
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
  const [status, setStatus] = React.useState("未开始");
  const [isRecording, setIsRecording] = React.useState(false);
  const [partial, setPartial] = React.useState("");
  const [rawLines, setRawLines] = React.useState<string[]>([]);
  const [transcriptLines, setTranscriptLines] = React.useState<string[]>([]);
  const [note, setNote] = React.useState(EMPTY_NOTE);
  const [events, setEvents] = React.useState<string[]>([]);
  const [showEvents, setShowEvents] = React.useState(false);
  const recorderRef = React.useRef<RecorderHandle | null>(null);

  const rawTranscript = rawLines.join("\n");
  const transcript = transcriptLines.join("\n");

  const t = translations[lang];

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
  };

  // Memoized parsed structures
  const parsedTranscript = React.useMemo(() => {
    return transcriptLines.map(parseLine);
  }, [transcriptLines]);

  const parsedPartial = React.useMemo(() => {
    if (!partial) return [];
    return partial.split("\n").filter((l) => l.trim().length > 0).map(parseLine);
  }, [partial]);

  return (
    <main className="min-h-screen bg-[#fbfbf8] text-ink">
      <div className="mx-auto flex min-h-screen w-full max-w-7xl flex-col px-6 py-6 md:px-8 md:py-8 gap-6 md:gap-8">
        
        {/* Header Section */}
        <header className="flex flex-col gap-4 border-b border-[#e4e6e3] pb-6 md:flex-row md:items-center md:justify-between">
          <div>
            <h1 className="text-3xl font-bold tracking-tight text-zinc-950 font-display">{t.title}</h1>
            <p className="mt-2 text-sm text-muted">{t.subtitle}</p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            {/* Language Switcher */}
            <div className="flex items-center rounded-lg border border-[#d8ddd9] bg-white p-0.5 mr-2">
              <button
                className={`px-3 py-1 text-xs font-semibold rounded-md transition-all duration-200 ${
                  lang === "zh"
                    ? "bg-accent text-white shadow-sm"
                    : "text-zinc-600 hover:text-zinc-900 hover:bg-neutral-50"
                }`}
                onClick={() => setLang("zh")}
              >
                中
              </button>
              <button
                className={`px-3 py-1 text-xs font-semibold rounded-md transition-all duration-200 ${
                  lang === "en"
                    ? "bg-accent text-white shadow-sm"
                    : "text-zinc-600 hover:text-zinc-900 hover:bg-neutral-50"
                }`}
                onClick={() => setLang("en")}
              >
                EN
              </button>
            </div>

            <div className="flex items-center gap-2 mr-2">
              <span className={`h-2.5 w-2.5 rounded-full ${isRecording ? "bg-red-500 pulse-dot" : "bg-zinc-300"}`} />
              <span className="min-w-28 text-sm font-medium text-zinc-600">
                {translateStatus(status, lang)}
              </span>
            </div>
            <button className="control primary" onClick={start} disabled={isRecording}>
              <Mic size={16} />
              {t.startRecord}
            </button>
            <button className="control" onClick={stop} disabled={!isRecording}>
              <Square size={14} />
              {t.stopRecord}
            </button>
            <button 
              className="icon-control text-zinc-500 hover:text-red-500 hover:border-red-200" 
              onClick={clear} 
              aria-label={t.clear}
              title={t.clear}
            >
              <Trash2 size={16} />
            </button>
          </div>
        </header>

        {/* Content Section: 2 Columns */}
        <section className="grid flex-1 grid-cols-1 gap-6 md:gap-8 lg:grid-cols-[1.3fr_1fr] min-h-0">
          
          {/* LEFT PANEL: Smart Notes (Wider main panel) */}
          <section className="panel flex min-h-[600px] flex-col">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-100 pb-4 mb-4">
              <div className="panel-title text-base font-semibold text-zinc-900">
                <FileText size={18} className="text-accent" />
                {t.smartNotes}
              </div>
              <button
                className="control text-xs h-8 px-3"
                onClick={() => downloadText(`meeting-note-${Date.now()}.md`, note, "text/markdown;charset=utf-8")}
                disabled={!note.trim()}
              >
                <Download size={14} />
                {t.downloadNotes}
              </button>
            </div>
            <article className="markdown-body flex-1 overflow-auto bg-white pr-2">
              {note.trim() ? (
                <ReactMarkdown remarkPlugins={[remarkGfm]}>{note}</ReactMarkdown>
              ) : (
                <div className="flex h-full min-h-[450px] flex-col items-center justify-center text-center text-sm text-zinc-400">
                  <div className="p-4 rounded-full bg-zinc-50 mb-3 border border-zinc-100">
                    <FileText className="h-8 w-8 text-zinc-300" />
                  </div>
                  <p className="font-medium text-zinc-700">{t.notesEmptyTitle}</p>
                  <p className="text-xs text-zinc-400 mt-1 max-w-[280px]">{t.notesEmptySubtitle}</p>
                </div>
              )}
            </article>
          </section>

          {/* RIGHT PANEL: Merged Transcript + Actions + Collapsible Events */}
          <aside className="flex min-h-0 flex-col gap-6 md:gap-8">
            
            {/* Merged Transcript Feed */}
            <section className="panel flex min-h-[450px] flex-1 flex-col">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-100 pb-4 mb-4">
                <div className="panel-title text-base font-semibold text-zinc-900">
                  <Mic size={18} className="text-accent" />
                  {t.transcriptTitle}
                </div>
                <div className="flex gap-2">
                  <button
                    className="control text-xs h-8 px-3"
                    onClick={() => downloadText(`transcript-${Date.now()}.txt`, transcript)}
                    disabled={!transcript}
                  >
                    <Download size={14} />
                    {t.downloadClean}
                  </button>
                  <button
                    className="control text-xs h-8 px-3"
                    onClick={() => downloadText(`raw-asr-${Date.now()}.txt`, rawTranscript)}
                    disabled={!rawTranscript}
                  >
                    <Download size={14} />
                    {t.downloadRaw}
                  </button>
                </div>
              </div>
              
              {/* Scrollable feed of conversation */}
              <div className="flex-1 overflow-auto pr-2 min-h-0">
                {parsedTranscript.length === 0 && parsedPartial.length === 0 ? (
                  <div className="flex h-full min-h-[350px] flex-col items-center justify-center text-center text-sm text-zinc-400">
                    <div className="p-4 rounded-full bg-zinc-50 mb-3 border border-zinc-100">
                      <Mic className="h-8 w-8 text-zinc-300" />
                    </div>
                    <p className="font-medium text-zinc-700">{t.transcriptEmptyTitle}</p>
                    <p className="text-xs text-zinc-400 mt-1 max-w-[280px]">{t.transcriptEmptySubtitle}</p>
                  </div>
                ) : (
                  <div className="space-y-4">
                    {/* Finalized Lines */}
                    {parsedTranscript.map((item, idx) => (
                      <div key={`final-${idx}`} className="group flex flex-col border-l-2 border-zinc-100 pl-3 py-0.5 hover:border-accent transition-colors duration-200">
                        {item.speaker && (
                          <span className="text-[11px] font-bold tracking-wider text-accent uppercase mb-1">
                            {translateSpeaker(item.speaker, lang)}
                          </span>
                        )}
                        <p className="text-sm leading-relaxed text-zinc-800 font-normal">{item.text}</p>
                      </div>
                    ))}
                    
                    {/* Live/Partial Lines */}
                    {parsedPartial.map((item, idx) => (
                      <div key={`partial-${idx}`} className="flex flex-col border-l-2 border-dashed border-zinc-300 pl-3 py-0.5 opacity-55 animate-pulse">
                        <div className="flex items-center gap-1.5 mb-1">
                          <span className="text-[11px] font-bold tracking-wider text-zinc-500 uppercase">
                            {translateSpeaker(item.speaker, lang) || t.speaking}
                          </span>
                          <span className="h-1.5 w-1.5 rounded-full bg-accent/70 animate-ping" />
                        </div>
                        <p className="text-sm leading-relaxed text-zinc-500 font-normal italic">{item.text}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </section>

            {/* Collapsible Events Panel */}
            <section className="panel p-4">
              <button 
                onClick={() => setShowEvents(!showEvents)} 
                className="flex w-full items-center justify-between text-left text-xs font-semibold text-zinc-500 hover:text-zinc-800 transition-colors"
              >
                <span className="flex items-center gap-2 uppercase tracking-wider">
                  {t.systemLog} ({events.length})
                </span>
                <span className="text-zinc-400">{showEvents ? t.collapse : t.expand}</span>
              </button>
              {showEvents && (
                <div className="mt-3 max-h-32 overflow-auto rounded-lg border border-zinc-100 bg-zinc-50/50 p-3 font-mono text-[10px] text-zinc-500 leading-normal space-y-1">
                  {events.length ? events.map((event, idx) => (
                    <div key={idx}>{translateEvent(event, lang)}</div>
                  )) : t.noEvents}
                </div>
              )}
            </section>
          </aside>

        </section>
      </div>
    </main>
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
