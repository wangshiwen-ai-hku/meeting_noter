import os
import re
import time
from typing import Dict

from backend.asr_consumer import clean_asr_text
from backend.llm_logging import log_llm_event


UTTERANCE_CORRECTION_SYSTEM_PROMPT = """你是实时 ASR utterance 修正器。

任务：把单条 ASR final chunk 修成更适合作为实时字幕和笔记输入的一句话。
要求：
- 只输出修正后的文本，不要解释。
- 保留说话人的原意、数字、专有名词和口语语气。
- 修正明显错别字、断句、标点、重复词、无意义口头禅。
- 不要扩写、总结、脑补上下文中没有的信息。
- 对人名、品牌名、节目名等专有名词要保守；只有原文发音非常明确或上下文强证据时才改，否则尽量保留原 ASR。
- 如果原文几乎没有有效信息，输出空字符串。
"""


class UtteranceCorrector:
    def __init__(self, model: str = None):
        self.model_name = model or os.getenv("UTTERANCE_CORRECTION_MODEL", "gemini-3.1-flash-lite")

    def correct(self, utterance: Dict) -> Dict:
        raw_text = str(utterance.get("text", "")).strip()
        local_clean_text = clean_asr_text(raw_text)
        result = dict(utterance)
        result["raw_text"] = raw_text
        result["local_clean_text"] = local_clean_text

        if not local_clean_text:
            result["text"] = ""
            result["correction_source"] = "local_empty"
            return result

        if not os.getenv("GEMINI_API_KEY") and not os.getenv("GOOGLE_API_KEY"):
            result["text"] = local_clean_text
            result["correction_source"] = "local_no_llm_key"
            log_llm_event("utterance_correction_skipped", {
                "reason": "missing_gemini_key",
                "model": self.model_name,
                "raw_text": raw_text,
                "local_clean_text": local_clean_text,
            })
            return result

        started = time.time()
        prompt = self._build_prompt(utterance, local_clean_text)
        try:
            llm, HumanMessage, SystemMessage = self._build_chat_model()
            response = llm.invoke([
                SystemMessage(content=UTTERANCE_CORRECTION_SYSTEM_PROMPT),
                HumanMessage(content=prompt),
            ])
            corrected_text = sanitize_corrected_text(response_content_text(response.content))
            if not corrected_text:
                corrected_text = local_clean_text
                source = "llm_empty_fallback"
            else:
                source = "llm"
            result["text"] = corrected_text
            result["correction_source"] = source
            log_llm_event("utterance_correction", {
                "model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "speaker": utterance.get("speaker", "未分配"),
                "raw_text": raw_text,
                "local_clean_text": local_clean_text,
                "corrected_text": corrected_text,
                "source": source,
            })
            return result
        except Exception as exc:
            result["text"] = local_clean_text
            result["correction_source"] = "local_after_llm_error"
            log_llm_event("utterance_correction_error", {
                "model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "speaker": utterance.get("speaker", "未分配"),
                "raw_text": raw_text,
                "local_clean_text": local_clean_text,
                "error": str(exc),
            })
            return result

    def _build_prompt(self, utterance: Dict, local_clean_text: str) -> str:
        speaker = utterance.get("speaker", "未分配")
        return (
            f"speaker: {speaker}\n"
            f"raw_asr: {utterance.get('text', '')}\n"
            f"local_clean: {local_clean_text}\n\n"
            "请输出修正后的 final text："
        )

    def _build_chat_model(self):
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            from langchain_google_genai import ChatGoogleGenerativeAI
        except Exception as exc:
            raise RuntimeError("缺少 Gemini utterance 修正依赖，请安装 requirements.txt") from exc

        gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        os.environ.setdefault("GOOGLE_API_KEY", gemini_key)
        llm = ChatGoogleGenerativeAI(
            model=self.model_name,
            temperature=0,
            timeout=float(os.getenv("UTTERANCE_CORRECTION_TIMEOUT_SECONDS", "6")),
            max_retries=0,
        )
        return llm, HumanMessage, SystemMessage


def sanitize_corrected_text(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:text)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    text = re.sub(r"^(?:修正后|final text|Final text)[:：]\s*", "", text).strip()
    return text.strip(" \n\t")


def response_content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if text:
                    parts.append(str(text))
            else:
                text = getattr(item, "text", None)
                if text:
                    parts.append(str(text))
        return "\n".join(parts)
    return str(content)
