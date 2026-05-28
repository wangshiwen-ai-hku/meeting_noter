import asyncio
import os
import sys
import threading
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional

from backend.asr_consumer import AsrConsumer
from backend.env import ASR_SDK_DIR
from backend.llm_logging import log_llm_event
from backend.note_agent import NoteAgent, fallback_note
from backend.utterance_corrector import UtteranceCorrector


if str(ASR_SDK_DIR) not in sys.path:
    sys.path.insert(0, str(ASR_SDK_DIR))


def load_tencent_asr_sdk():
    try:
        from asr import speaker_recognizer, speech_recognizer
        from common import credential
    except ModuleNotFoundError as exc:
        if exc.name == "websocket":
            raise RuntimeError("缺少依赖 websocket-client，请运行: python3 -m pip install -r requirements.txt") from exc
        raise
    return speech_recognizer, speaker_recognizer, credential


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


class BrowserAsrListener:
    def __init__(self, loop, emit: Callable[[Dict], object], on_final_text: Callable[[str], None]):
        self.loop = loop
        self.emit = emit
        self.on_final_text = on_final_text

    def _send(self, payload):
        payload["timestamp"] = now_iso()
        asyncio.run_coroutine_threadsafe(self.emit(payload), self.loop)

    def on_recognition_start(self, response):
        self._send({"type": "asr_ready", "voice_id": response.get("voice_id"), "response": response})

    def on_sentence_begin(self, response):
        self._send({"type": "asr_sentence_begin", "response": response})

    def on_recognition_result_change(self, response):
        result = response.get("result") or {}
        self._send({
            "type": "asr_partial",
            "text": result.get("voice_text_str", ""),
            "response": response,
        })

    def on_sentence_end(self, response):
        result = response.get("result") or {}
        text = result.get("voice_text_str", "").strip()
        if text:
            self.on_final_text(text)
        self._send({
            "type": "raw_asr_final",
            "text": text,
            "response": response,
        })

    def on_recognition_complete(self, response):
        self._send({"type": "asr_complete", "response": response})

    def on_fail(self, response):
        self._send({
            "type": "error",
            "scope": "asr",
            "message": response.get("message", "ASR recognition failed"),
            "response": response,
        })


class BrowserSpeakerAsrListener:
    def __init__(self, loop, emit: Callable[[Dict], object], on_final_utterance: Callable[[Dict], None]):
        self.loop = loop
        self.emit = emit
        self.on_final_utterance = on_final_utterance
        self.confirmed_sentence_ids = set()

    def _send(self, payload):
        payload["timestamp"] = now_iso()
        asyncio.run_coroutine_threadsafe(self.emit(payload), self.loop)

    def _speaker_name(self, speaker_id):
        if speaker_id is None or speaker_id == "":
            return "未分配"
        return f"发言人 {int(speaker_id) + 1}"

    def on_recognition_start(self, response):
        self._send({
            "type": "asr_ready",
            "mode": "speaker_diarization",
            "voice_id": response.get("voice_id"),
            "response": response,
        })

    def on_recognition_sentences(self, response):
        sentence_list = ((response.get("sentences") or {}).get("sentence_list") or [])
        partial_lines = []
        final_events = []
        for item in sentence_list:
            text = str(item.get("sentence", "")).strip()
            if not text:
                continue
            speaker = self._speaker_name(item.get("speaker_id"))
            sentence_id = item.get("sentence_id")
            utterance = {
                "speaker": speaker,
                "text": text,
                "start_time": int(item.get("start_time", 0) or 0),
                "end_time": int(item.get("end_time", 0) or 0),
                "sentence_id": sentence_id,
            }
            if int(item.get("sentence_type", 0) or 0) == 1:
                if sentence_id not in self.confirmed_sentence_ids:
                    self.confirmed_sentence_ids.add(sentence_id)
                    self.on_final_utterance(utterance)
                    final_events.append(utterance)
            else:
                partial_lines.append(f"{speaker}：{text}")

        if partial_lines:
            self._send({
                "type": "asr_partial",
                "text": "\n".join(partial_lines[-3:]),
                "response": response,
            })
        for utterance in final_events:
            self._send({
                "type": "raw_asr_final",
                "speaker": utterance["speaker"],
                "text": utterance["text"],
                "utterance": utterance,
                "response": response,
            })

    def on_sentence_end(self, response):
        self._send({"type": "asr_complete", "response": response})

    def on_fail(self, response):
        self._send({
            "type": "error",
            "scope": "asr",
            "message": response.get("message", "ASR speaker recognition failed"),
            "response": response,
        })


class MeetingSession:
    def __init__(self, session_id: str, loop, emit: Callable[[Dict], object], note_interval=20, note_min_chunks=1):
        self.session_id = session_id
        self.loop = loop
        self.emit = emit
        self.note_interval = note_interval
        self.note_min_chunks = note_min_chunks
        self.note_agent = NoteAgent()
        self.utterance_corrector = UtteranceCorrector()
        self.asr_consumer = AsrConsumer()
        self.recognizer = None
        self.lock = threading.Lock()
        self.correction_lock = asyncio.Lock()
        self.correction_futures = []
        self.pending_note_utterances: List[Dict] = []
        self.all_clean_utterances: List[Dict] = []
        self.all_raw_utterances: List[Dict] = []
        self.note_task: Optional[asyncio.Task] = None
        self.started_at = now_iso()
        self.running = False
        self.last_audio_at = time.time()
        self.use_speaker_diarization = os.getenv("ENABLE_SPEAKER_DIARIZATION", "0") == "1"

    async def start(self):
        missing = [
            name for name, value in (
                ("TENCENT_ASR_APPID", os.getenv("TENCENT_ASR_APPID", "")),
                ("TENCENT_ASR_SECRET_ID", os.getenv("TENCENT_ASR_SECRET_ID", "")),
                ("TENCENT_ASR_SECRET_KEY", os.getenv("TENCENT_ASR_SECRET_KEY", "")),
            )
            if not value
        ]
        if missing:
            await self.emit({"type": "error", "scope": "config", "message": "缺少环境变量: " + ", ".join(missing)})
            return
        try:
            await asyncio.to_thread(self._start_recognizer)
        except Exception as exc:
            if self.use_speaker_diarization and looks_like_speaker_resource_error(exc):
                await self.emit({
                    "type": "warning",
                    "scope": "asr",
                    "message": "说话人分离 ASR 启动失败，已自动回退到普通实时识别。",
                    "detail": str(exc),
                })
                self.use_speaker_diarization = False
                await asyncio.to_thread(self._start_recognizer)
            else:
                raise
        self.running = True
        self.note_task = asyncio.create_task(self._note_loop())
        await self.emit({
            "type": "session_started",
            "session_id": self.session_id,
            "note": self.note_agent.current_note(),
            "started_at": self.started_at,
            "asr_mode": "speaker_diarization" if self.use_speaker_diarization else "standard",
        })

    def _start_recognizer(self):
        speech_recognizer, speaker_recognizer, credential_module = load_tencent_asr_sdk()
        credential_var = credential_module.Credential(os.getenv("TENCENT_ASR_SECRET_ID"), os.getenv("TENCENT_ASR_SECRET_KEY"))
        if self.use_speaker_diarization:
            listener = BrowserSpeakerAsrListener(self.loop, self.emit, self.add_final_utterance)
            recognizer = speaker_recognizer.SpeakerRecognizer(
                os.getenv("TENCENT_ASR_APPID"),
                credential_var,
                os.getenv("TENCENT_ASR_ENGINE_MODEL_TYPE", "16k_zh_en_speaker"),
                listener,
            )
            recognizer.set_speaker_diarization(1)
            recognizer.set_sentence_strategy(int(os.getenv("ASR_SENTENCE_STRATEGY", "1")))
            recognizer.set_need_vad(1)
            recognizer.set_voice_format(1)
            recognizer.set_convert_num_mode(1)
        else:
            listener = BrowserAsrListener(self.loop, self.emit, self.add_final_text)
            recognizer = speech_recognizer.SpeechRecognizer(
                os.getenv("TENCENT_ASR_APPID"),
                credential_var,
                os.getenv("TENCENT_ASR_STANDARD_ENGINE_MODEL_TYPE", "16k_zh"),
                listener,
            )
            recognizer.set_filter_modal(1)
            recognizer.set_filter_punc(1)
            recognizer.set_filter_dirty(1)
            recognizer.set_need_vad(1)
            recognizer.set_voice_format(1)
            recognizer.set_word_info(1)
            recognizer.set_convert_num_mode(1)
        recognizer.start()
        with self.lock:
            self.recognizer = recognizer

    def add_final_text(self, text):
        self.add_final_utterance({"speaker": "未分配", "text": text, "start_time": 0, "end_time": 0})

    def add_final_utterance(self, utterance):
        with self.lock:
            self.all_raw_utterances.append(dict(utterance))
            future = asyncio.run_coroutine_threadsafe(self._process_final_utterance(dict(utterance)), self.loop)
            self.correction_futures.append(future)

    async def _process_final_utterance(self, utterance):
        async with self.correction_lock:
            deadline = float(os.getenv("UTTERANCE_CORRECTION_DEADLINE_SECONDS", "7"))
            try:
                corrected_utterance = await asyncio.wait_for(
                    asyncio.to_thread(self.utterance_corrector.correct, utterance),
                    timeout=deadline,
                )
            except asyncio.TimeoutError:
                corrected_utterance = self._local_correction_timeout_fallback(utterance, deadline)
            self._consume_corrected_utterance(corrected_utterance)

    def _local_correction_timeout_fallback(self, utterance, deadline):
        from backend.asr_consumer import clean_asr_text

        raw_text = str(utterance.get("text", "")).strip()
        local_clean_text = clean_asr_text(raw_text)
        result = dict(utterance)
        result["raw_text"] = raw_text
        result["local_clean_text"] = local_clean_text
        result["text"] = local_clean_text
        result["correction_source"] = "local_after_llm_timeout"
        log_llm_event("utterance_correction_timeout", {
            "model": self.utterance_corrector.model_name,
            "deadline_seconds": deadline,
            "speaker": utterance.get("speaker", "未分配"),
            "raw_text": raw_text,
            "local_clean_text": local_clean_text,
        })
        return result

    def _consume_corrected_utterance(self, utterance):
        clean_utterance, ready_utterances, reason = self.asr_consumer.consume(utterance)
        if clean_utterance:
            asyncio.run_coroutine_threadsafe(self.emit({
                "type": "clean_asr_final",
                "speaker": clean_utterance.get("speaker", "未分配"),
                "text": clean_utterance.get("text", ""),
                "raw_text": clean_utterance.get("raw_text", ""),
                "local_clean_text": clean_utterance.get("local_clean_text", ""),
                "correction_source": clean_utterance.get("correction_source", ""),
                "reason": reason,
                "utterance": clean_utterance,
                "timestamp": now_iso(),
            }), self.loop)
        with self.lock:
            if clean_utterance:
                self.all_clean_utterances.append(clean_utterance)
            if ready_utterances:
                self.pending_note_utterances.extend(ready_utterances)

    async def write_audio(self, payload: bytes):
        self.last_audio_at = time.time()
        recognizer = None
        with self.lock:
            recognizer = self.recognizer
        if recognizer:
            await asyncio.to_thread(recognizer.write, payload)

    async def flush_notes(self, reason="manual"):
        utterances = []
        with self.lock:
            if self.pending_note_utterances:
                utterances = self.pending_note_utterances[:]
                self.pending_note_utterances.clear()
        if len(utterances) < self.note_min_chunks:
            return
        deadline = float(os.getenv("NOTE_AGENT_DEADLINE_SECONDS", "22"))
        try:
            note = await asyncio.wait_for(
                asyncio.to_thread(self.note_agent.add_utterances, utterances),
                timeout=deadline,
            )
        except asyncio.TimeoutError:
            with self.lock:
                self.pending_note_utterances = utterances + self.pending_note_utterances
            fallback_state = fallback_note(self.note_agent.state)
            note = fallback_state.get("rolling_note", "")
            log_llm_event("note_delta_timeout", {
                "deadline_seconds": deadline,
                "reason": reason,
                "new_utterance_count": len(utterances),
                "fallback_note": note,
            })
        if note:
            await self.emit({
                "type": "note_update",
                "reason": reason,
                "note": note,
                "chunk_count": len(utterances),
                "updated_at": now_iso(),
            })

    async def _note_loop(self):
        while self.running:
            await asyncio.sleep(1)
            silent_items = self.asr_consumer.flush_if_silent()
            if silent_items:
                with self.lock:
                    self.pending_note_utterances.extend(silent_items)
                await self.flush_notes(reason="silence")
            elif self.note_interval > 0 and int(time.time() - self.last_audio_at) >= self.note_interval:
                await self.flush_notes(reason="interval")

    async def stop(self):
        self.running = False
        if self.note_task:
            self.note_task.cancel()
            try:
                await self.note_task
            except asyncio.CancelledError:
                pass
        await self.wait_for_corrections()
        await self.flush_notes(reason="stop")
        final_items = self.asr_consumer.flush_all()
        if final_items:
            with self.lock:
                self.pending_note_utterances.extend(final_items)
            await self.flush_notes(reason="stop")
        recognizer = None
        with self.lock:
            recognizer = self.recognizer
            self.recognizer = None
        if recognizer:
            await asyncio.to_thread(recognizer.stop)
        await self.emit({
            "type": "session_stopped",
            "session_id": self.session_id,
            "transcript": self.transcript_text(),
            "raw_transcript": self.raw_transcript_text(),
            "note": self.note_agent.current_note(),
            "stopped_at": now_iso(),
        })

    async def wait_for_corrections(self):
        with self.lock:
            futures = [future for future in self.correction_futures if not future.done()]
            self.correction_futures = [future for future in self.correction_futures if not future.done()]
        if not futures:
            return
        await asyncio.gather(*(asyncio.wrap_future(future) for future in futures), return_exceptions=True)

    def transcript_text(self):
        lines = []
        for item in self.all_clean_utterances:
            speaker = item.get("speaker", "未分配")
            text = item.get("text", "")
            if text:
                lines.append(f"{speaker}：{text}")
        return "\n".join(lines)

    def raw_transcript_text(self):
        lines = []
        for item in self.all_raw_utterances:
            speaker = item.get("speaker", "未分配")
            text = item.get("text", "")
            if text:
                lines.append(f"{speaker}：{text}")
        return "\n".join(lines)


def looks_like_speaker_resource_error(exc):
    text = str(exc)
    markers = ("资源包", "耗尽", "余额", "欠费", "Resource", "Quota", "resource", "quota")
    return any(marker in text for marker in markers)
