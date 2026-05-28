import json
import os
import re
import time
from typing import Dict, List, Optional

from backend.llm_logging import log_llm_event
from backend.llm_runtime import invoke_with_model_limit, is_rate_limit_error, is_transient_model_error
from backend.note_agent import compact_text, response_content_text
from backend.note_agent import is_missing_model_error


INTERACTION_SYSTEM_PROMPT = """你是一个实时智能笔记助手的交互编辑 agent。

你可以帮助用户：
- 解释、追问、总结当前转写和笔记；
- 按用户指令调整整份笔记的风格、结构和内容；
- 改写、翻译、压缩、扩展或删除某个笔记段落。

输出必须是 JSON，不要使用 Markdown 代码块：
{
  "reply": "给用户看的简短回复",
  "note": "如果整份笔记需要更新，返回完整 Markdown；否则返回空字符串",
  "block_content": "如果只更新段落，返回新的段落 Markdown；否则返回空字符串",
  "operation": "chat|update_note|update_block|delete_block",
  "style": "brief|detailed|cornell|action_items|default"
}

约束：
- 不要编造转写和笔记里没有的信息。
- 保持 Markdown 可读，标题来自内容本身。
- 如果生成或改写笔记内容，必须优先使用结构化 Markdown：
  - 用 `#` / `##` / `###` 表达主题、子议题和局部层级；
  - 用无序列表表达并列要点；
  - 用有序列表表达步骤、阶段、推理链或时间顺序；
  - 用 2 层以内嵌套列表表达“观点-依据-例子-结论”；
  - 用 `**关键词**：说明` 让要点可扫读。
- 不要只输出单层 bullet；不要把整段 ASR 原文直接搬进笔记。
- 段落级编辑只返回该段落的新内容，不要返回整份笔记。
- 如果用户要求删除段落，operation 返回 delete_block，block_content 为空。
- 如果用户要求把整份笔记改成 Cornell、行动项、简洁版、详细版等，返回完整 note。
"""


class NoteInteractionAgent:
    def __init__(self, model: Optional[str] = None):
        self.model_name = model or os.getenv("INTERACTIVE_NOTE_MODEL") or "gemini-3.1-flash-lite"

    def chat(self, payload: Dict) -> Dict:
        message = str(payload.get("message", "")).strip()
        note = str(payload.get("note", "")).strip()
        transcript = str(payload.get("transcript", "")).strip()
        language = str(payload.get("language", "zh"))
        started = time.time()

        if not message:
            return {"reply": "请输入你想调整的内容。", "note": "", "block_content": "", "operation": "chat"}

        user_prompt = (
            "任务类型：全局聊天或整份笔记调整\n"
            f"界面语言：{language}\n\n"
            f"用户指令：\n{message}\n\n"
            f"当前 Markdown 笔记：\n{compact_text(note, 9000) or '(空)'}\n\n"
            f"当前转写：\n{compact_text(transcript, 6000) or '(空)'}\n\n"
            "如果用户只是聊天或询问，返回 operation=chat；"
            "如果用户要求改变笔记风格/结构/内容，返回 operation=update_note 并给出完整 note。"
            "更新后的 note 必须使用分级标题、有序/无序列表和必要的嵌套列表。"
        )
        try:
            result = self._invoke_json(user_prompt)
            log_llm_event("interactive_note_chat", {
                "model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "message": message,
                "operation": result.get("operation", "chat"),
                "reply": result.get("reply", ""),
                "note_chars": len(result.get("note", "") or ""),
            })
            return normalize_interaction_result(result)
        except Exception as exc:
            log_llm_event("interactive_note_chat_error", {
                "model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "message": message,
                "error": str(exc),
            })
            return {
                "reply": "这次 AI 编辑没有成功，我保留了当前笔记。可以换一种更具体的指令再试。",
                "note": "",
                "block_content": "",
                "operation": "chat",
            }

    def rewrite_block(self, payload: Dict) -> Dict:
        instruction = str(payload.get("instruction", "")).strip()
        block_content = str(payload.get("block_content", "")).strip()
        note = str(payload.get("note", "")).strip()
        transcript = str(payload.get("transcript", "")).strip()
        language = str(payload.get("language", "zh"))
        block_index = int(payload.get("block_index", 0) or 0)
        started = time.time()

        if not block_content:
            return {"reply": "没有找到要编辑的段落。", "note": "", "block_content": "", "operation": "chat"}
        if not instruction:
            instruction = "优化表达并保持原意"

        user_prompt = (
            "任务类型：段落级笔记编辑\n"
            f"界面语言：{language}\n"
            f"段落编号：{block_index + 1}\n\n"
            f"用户指令：\n{instruction}\n\n"
            f"要编辑的段落 Markdown：\n{block_content}\n\n"
            f"整份笔记上下文：\n{compact_text(note, 9000) or '(空)'}\n\n"
            f"转写上下文：\n{compact_text(transcript, 5000) or '(空)'}\n\n"
            "只编辑目标段落。除非用户要求删除，否则 operation=update_block，并在 block_content 返回目标段落的新 Markdown。"
            "如果目标段落包含多个信息点，请用标题、列表和嵌套列表组织，不要返回平铺长段落。"
        )
        try:
            result = self._invoke_json(user_prompt)
            result = normalize_interaction_result(result)
            if result.get("operation") not in ("update_block", "delete_block"):
                result["operation"] = "update_block"
            if result["operation"] == "update_block" and not result.get("block_content"):
                result["block_content"] = block_content
            log_llm_event("interactive_note_rewrite", {
                "model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "block_index": block_index,
                "instruction": instruction,
                "operation": result.get("operation", "update_block"),
                "reply": result.get("reply", ""),
                "block_chars": len(result.get("block_content", "") or ""),
            })
            return result
        except Exception as exc:
            log_llm_event("interactive_note_rewrite_error", {
                "model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "block_index": block_index,
                "instruction": instruction,
                "error": str(exc),
            })
            return {
                "reply": "这次段落编辑没有成功，我保留了原段落。",
                "note": "",
                "block_content": block_content,
                "operation": "update_block",
            }

    def _invoke_json(self, user_prompt: str) -> Dict:
        last_error = None
        requested_model = self.model_name
        for model_name in self._model_candidates():
            try:
                llm, HumanMessage, SystemMessage = self._build_chat_model(model_name)
                response = invoke_with_model_limit(
                    "interactive_note",
                    model_name,
                    lambda: llm.invoke([
                        SystemMessage(content=INTERACTION_SYSTEM_PROMPT),
                        HumanMessage(content=user_prompt),
                    ]),
                    attempts=1,
                )
                if model_name != requested_model and last_error:
                    log_llm_event("interactive_note_model_fallback", {
                        "requested_model": requested_model,
                        "used_model": model_name,
                        "previous_error": str(last_error),
                    })
                text = response_content_text(response.content).strip()
                return parse_json_object(text)
            except Exception as exc:
                last_error = exc
                if not is_missing_model_error(exc) and not is_rate_limit_error(exc) and not is_transient_model_error(exc):
                    raise
        raise last_error or RuntimeError("没有可用的交互笔记模型")

    def _model_candidates(self):
        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
            return [self.model_name]
        candidates = [
            self.model_name,
            # "gemini-3.5-flash",
            # # "gemini-3-flash-preview",
            # "gemini-flash-latest",
            "gemini-3.1-flash-lite",
        ]
        output = []
        for item in candidates:
            if item and item not in output:
                output.append(item)
        return output

    def _build_chat_model(self, model_name: Optional[str] = None):
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
        except Exception as exc:
            raise RuntimeError("缺少 langchain-core 依赖") from exc

        gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if gemini_key:
            try:
                from langchain_google_genai import ChatGoogleGenerativeAI
            except Exception as exc:
                raise RuntimeError("缺少 langchain-google-genai 依赖") from exc
            llm = ChatGoogleGenerativeAI(
                model=model_name or self.model_name,
                api_key=gemini_key,
                temperature=0.2,
                request_timeout=float(os.getenv("INTERACTIVE_NOTE_TIMEOUT_SECONDS", "20")),
                retries=0,
            )
            return llm, HumanMessage, SystemMessage

        try:
            from langchain_openai import ChatOpenAI
        except Exception as exc:
            raise RuntimeError("缺少 langchain-openai 依赖") from exc
        llm = ChatOpenAI(model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), temperature=0.2, timeout=30)
        return llm, HumanMessage, SystemMessage


def parse_json_object(text: str) -> Dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            return json.loads(match.group(0))
        raise


def normalize_interaction_result(result: Dict) -> Dict:
    return {
        "reply": str(result.get("reply") or "已处理。"),
        "note": str(result.get("note") or ""),
        "block_content": str(result.get("block_content") or ""),
        "operation": str(result.get("operation") or "chat"),
        "style": str(result.get("style") or "default"),
    }
