import os
import re
import time
from datetime import datetime
from typing import List, Optional, TypedDict, Union

from backend.llm_logging import log_llm_event
from backend.llm_runtime import invoke_with_model_limit, is_rate_limit_error, is_transient_model_error


class Utterance(TypedDict, total=False):
    speaker: str
    text: str
    start_time: int
    end_time: int


class NoteState(TypedDict, total=False):
    rolling_note: str
    recent_utterances: List[Utterance]
    new_utterances: List[Utterance]
    chunk_count: int
    updated_at: str


EMPTY_NOTE = ""


SYSTEM_PROMPT = """你是一个高质量会议纪要和课堂笔记 agent，目标是把实时 ASR 转写加工成“说人话、能复盘、能执行”的 Markdown。

你会收到：
1. 上一版 Markdown 笔记；
2. 最近 ASR 滑动窗口，包含 speaker / start_time / end_time / text；
3. 本轮新增 ASR utterances。

请输出一份像真人手写课堂/会议笔记的 Markdown，必须有清晰的结构化信息。
组织方式：时间顺序优先，其次按自然主题分级。不要使用“摘要 / 要点 / 结构脉络 / 结构化信息 / 最新变化”这类空泛功能区标题。
标题必须来自内容本身，例如“开场介绍”“课程信息”“第一位发言人”“讨论到的关键判断”“后续任务”等。
如果某个板块没有真实内容，就不要创建该板块。

Markdown 结构要求：
- 必须使用分级标题：整份笔记用 `#` 或 `##` 表示主题，子议题用 `###`，不要只有一串平铺 bullet。
- 每个主要标题下优先使用无序列表；当内容天然有步骤、顺序、阶段、论证链时使用有序列表。
- 必须适度使用嵌套列表表达“观点-依据-例子-结论”的层级，嵌套深度通常 2 层，最多 3 层。
- 可以使用加粗关键词，例如 `- **判断**：...`，但不要滥用表格。
- 明确的问题、结论要从普通信息中分出来，形成独立小节或二级 bullet。
- 只有原文明确出现“需要/负责/截止/安排/提交/跟进/下周/明天”等任务信号时，才生成行动项。
- 不要把剧情、观点、广告口播、课堂内容、创作想法脑补成 checklist 或待办任务。
- 不要输出单层大纲，不要把每句话都做成同级 bullet。

质量要求：
- 删除寒暄、口头禅、重复句、无意义 filler。
- 不要把整段 ASR 原文搬进笔记；每条 bullet 尽量不超过 45 个汉字。
- 如果内容不足，就先不输出或只输出一个自然小节，不要用“暂无”填满模板。
- 保留 speaker 归因，但不要把 speaker_id 当成人名。
- 维持上一版中仍然正确的信息，合并重复项，修正明显 ASR 错字。
- 标题只描述主题和层级，不要把行动动词写成标题；行动项必须放在正文的 checklist 或 bullet 中。
- 行动项正文要与普通要点区分开，格式建议为 `- [ ] 事项；负责人：...；时间：...；依据：...`。
"""


def compact_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def head_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip("，,。；;、 ") + "..."


def normalize_utterance(item: Union[str, Utterance]) -> Optional[Utterance]:
    if isinstance(item, str):
        text = clean_text(item)
        return {"speaker": "未分配", "text": text} if text else None
    text = clean_text(str(item.get("text", "")))
    if not text:
        return None
    speaker = str(item.get("speaker") or "未分配")
    return {
        "speaker": speaker,
        "text": text,
        "start_time": int(item.get("start_time", 0) or 0),
        "end_time": int(item.get("end_time", 0) or 0),
    }


def clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    filler_patterns = [
        r"^(嗯|呃|啊|那个|就是|然后|对|好)+[，,、\s]*",
        r"(谢谢你[，,、\s]*){2,}",
        r"(hello|Hello)[，,、\s]*(hello|Hello)?",
    ]
    for pattern in filler_patterns:
        text = re.sub(pattern, "", text).strip()
    return text


def format_utterances(utterances: List[Utterance], max_chars: int) -> str:
    lines = []
    total = 0
    for item in utterances:
        speaker = item.get("speaker", "未分配")
        text = item.get("text", "")
        start_time = item.get("start_time", 0)
        line = f"- [{speaker} @ {start_time}ms] {text}"
        total += len(line)
        lines.append(line)
        if total >= max_chars:
            break
    return "\n".join(lines)


def group_by_speaker(utterances: List[Utterance]) -> List[str]:
    grouped = {}
    for item in utterances:
        speaker = item.get("speaker", "未分配")
        if speaker == "未分配":
            continue
        grouped.setdefault(speaker, []).append(item.get("text", ""))
    lines = []
    for speaker, texts in sorted(grouped.items()):
        summary = compact_text("；".join(texts), 120)
        if summary:
            lines.append(f"- {speaker}：{summary}")
    return lines


def structured_facts(utterances: List[Utterance]) -> List[str]:
    facts = []
    joined = "。".join(item.get("text", "") for item in utterances)
    for name in extract_names(joined):
        facts.append(f"- 人物：{name}")
    for marker in ("第一位", "第二位", "第三位", "第四位", "首先", "其次", "最后"):
        if marker in joined:
            facts.append(f"- 流程节点：{marker}")
    for phrase in extract_notable_phrases(joined):
        facts.append(f"- 关键信息：{phrase}")
    return dedupe_lines(facts)[:8]


def topic_bullets(utterances: List[Utterance], limit=8) -> List[str]:
    candidates = []
    for item in utterances:
        text = item.get("text", "")
        pieces = re.split(r"(?<=[。！？!?；;])\s*", text)
        for piece in pieces:
            piece = clean_text(piece)
            if len(piece) >= 12 and not is_low_value_piece(piece):
                candidates.append(piece)
    deduped = []
    seen = set()
    for item in candidates:
        key = item[:36]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped[-limit:]


def infer_actions(utterances: List[Utterance]) -> List[str]:
    action_words = ("需要", "下周", "明天", "提交", "完成", "跟进", "确认", "安排", "准备", "发一下", "负责")
    actions = []
    for item in utterances:
        text = item.get("text", "")
        if any(word in text for word in action_words):
            actions.append(f"- [ ] {compact_text(text, 70)}；负责人：{item.get('speaker', '未明确')}；时间：未明确")
    return actions[-6:]


def fallback_note(state: NoteState) -> NoteState:
    recent = state.get("recent_utterances", [])
    new_items = state.get("new_utterances", [])
    if not recent:
        state["rolling_note"] = ""
        state["updated_at"] = datetime.now().isoformat(timespec="seconds")
        return state
    bullets = topic_bullets(recent, limit=10)
    facts = structured_facts(recent)
    actions = infer_actions(recent)

    title = infer_title(recent, bullets, facts)
    note = [f"# {title}", ""]
    note.extend(build_chronological_sections(recent, bullets, facts, actions))
    state["rolling_note"] = "\n".join(note)
    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    return state


def build_chronological_sections(
    utterances: List[Utterance],
    bullets: List[str],
    facts: List[str],
    actions: List[str],
) -> List[str]:
    text = "。".join(item.get("text", "") for item in utterances)
    sections = []

    process_points = infer_process_points(text)
    if process_points:
        sections.append("## 流程进展")
        for index, point in enumerate(process_points, 1):
            sections.append(f"{index}. {point}")
        sections.append("")

    names = extract_participant_mentions(text)
    if names:
        sections.append("## 相关人物")
        for name in names:
            detail = infer_person_detail(name, text)
            sections.append(f"- **{name}**")
            if detail:
                sections.append(f"  - 背景：{detail}")
        sections.append("")

    knowledge_points = []
    for item in infer_summary_points(utterances, bullets, facts):
        if not item.startswith("相关人物") and "流程" not in item:
            knowledge_points.append(item)
    if knowledge_points:
        sections.append("## 记录重点")
        for point in knowledge_points[:6]:
            label, detail = split_point_label(point)
            sections.append(f"- **{label}**" + (f"：{detail}" if detail else ""))
        sections.append("")

    if actions:
        sections.append("## 后续任务")
        for action in actions:
            sections.append(action)
            sections.append("  - 状态：待确认")
        sections.append("")

    if not sections and bullets:
        sections.append("## 记录")
        for item in bullets[:6]:
            label, detail = split_point_label(rewrite_bullet(item))
            sections.append(f"- **{label}**" + (f"：{detail}" if detail else ""))
        sections.append("")
    return sections


def split_point_label(text: str) -> tuple:
    text = text.strip(" -")
    for sep in ("：", ":", "，", ","):
        if sep in text:
            label, detail = text.split(sep, 1)
            label = head_text(label.strip(), 14)
            return label or "要点", detail.strip()
    if len(text) <= 18:
        return text, ""
    return head_text(text, 14), text


def infer_title(
    utterances_or_bullets: List[Union[Utterance, str]],
    bullets: Optional[List[str]] = None,
    facts: Optional[List[str]] = None,
) -> str:
    if bullets is None:
        bullets = [str(item) for item in utterances_or_bullets]
        utterances: List[Utterance] = []
    else:
        utterances = [item for item in utterances_or_bullets if isinstance(item, dict)]  # type: ignore[list-item]
    joined = "。".join(bullets)
    full_text = "。".join(item.get("text", "") for item in utterances) or joined

    title = select_title_candidate(full_text, bullets, facts or [])
    if title:
        return title

    first = first_informative_bullet(bullets) or "笔记"
    first = normalize_title_text(first)
    if not first:
        return "笔记"
    return first


def select_title_candidate(text: str, bullets: List[str], facts: List[str]) -> str:
    candidates = []
    fact_text = "。".join(facts)

    for pattern in (
        r"(?:讨论|围绕|关于|针对|聚焦|复盘|梳理|评审|同步|汇报)([^，,。；;]{2,24})",
        r"(?:介绍|说明|解释|提到|讲了|分享)([^，,。；;]{2,24})",
        r"([^，,。；;]{2,18})(?:的进展|的方案|的计划|的风险|的问题|的需求|的结论)",
    ):
        for match in re.findall(pattern, text):
            title = normalize_title_text(match)
            if title:
                candidates.append(title)

    domain_keywords = [
        ("需求", "需求讨论"),
        ("产品", "产品讨论"),
        ("方案", "方案讨论"),
        ("项目", "项目进展"),
        ("进度", "进度同步"),
        ("排期", "排期安排"),
        ("上线", "上线计划"),
        ("测试", "测试与验证"),
        ("问题", "问题跟进"),
        ("风险", "风险与问题"),
        ("决策", "决策同步"),
        ("结论", "会议结论"),
        ("客户", "客户沟通"),
        ("销售", "销售进展"),
        ("运营", "运营讨论"),
        ("数据", "数据分析"),
        ("指标", "指标分析"),
        ("课程", "课程内容"),
        ("作业", "作业安排"),
        ("面试", "面试记录"),
        ("培训", "培训内容"),
        ("辩论", "辩论环节"),
    ]
    for keyword, title in domain_keywords:
        if keyword in text or keyword in fact_text:
            candidates.append(title)

    action_hits = sum(1 for word in ("需要", "跟进", "负责", "完成", "确认", "安排", "提交") if word in text)
    if action_hits >= 2:
        candidates.append("任务安排与跟进")

    names = extract_participant_mentions(text)
    process_words = ("开场", "接下来", "首先", "其次", "最后", "第一", "第二", "自我介绍", "我叫", "我是")
    if names and any(word in text for word in process_words):
        candidates.append("人物与发言背景")
    elif any(word in text for word in ("开场", "接下来", "首先", "其次", "最后")):
        candidates.append("流程进展")

    if not candidates and bullets:
        for item in bullets[:3]:
            title = normalize_title_text(item)
            if title:
                candidates.append(title)

    return best_title(candidates)


def normalize_title_text(text: str) -> str:
    text = clean_text(text)
    text = re.sub(r"^[：:，,。；;\s]+", "", text)
    text = re.sub(r"^(?:我们|大家|今天|这里|这个|那个|然后|接下来|首先|其次|最后)[，,、\s]*", "", text)
    text = re.sub(r"[。！？!?；;].*$", "", text).strip()
    topic_match = re.search(r"(?:讨论|关于|围绕|讲了|介绍了|提到|说明|同步|汇报)([^，,。；;]{2,24})", text)
    if topic_match:
        text = topic_match.group(1).strip()
    text = re.sub(r"^(?:一下|一个|这个|那个|相关的?)", "", text).strip()
    if len(text) < 2:
        return ""
    if any(marker in text for marker in ("我叫", "大家好", "谢谢", "好不好")):
        return ""
    if len(text) < 8 and any(marker in text for marker in ("可以吗", "听得到吗", "辛苦了")):
        return ""
    return head_text(text, 18)


def best_title(candidates: List[str]) -> str:
    scores = {}
    for raw in candidates:
        title = normalize_title_text(raw)
        if not title:
            continue
        score = 1
        if any(word in title for word in ("讨论", "进展", "安排", "跟进", "分析", "计划", "背景", "结论")):
            score += 2
        if 4 <= len(title) <= 14:
            score += 1
        if title in scores:
            scores[title] += score
        else:
            scores[title] = score
    if not scores:
        return ""
    return sorted(scores.items(), key=lambda item: (-item[1], len(item[0])))[0][0]


def infer_process_points(text: str) -> List[str]:
    points = []
    process_patterns = [
        ("开场", "进入开场或背景铺垫。"),
        ("接下来", "话题或流程进入下一步。"),
        ("首先", "开始第一个议题或步骤。"),
        ("其次", "推进到后续议题或步骤。"),
        ("最后", "进入收尾、结论或最后步骤。"),
    ]
    for marker, point in process_patterns:
        if marker in text:
            points.append(point)
    ordinal_hits = re.findall(r"第[一二三四五六七八九十\d]+(?:位|个|项|点|部分|环节)", text)
    for item in ordinal_hits[:4]:
        points.append(f"提到{item}。")
    return dedupe_plain(points)[:5]


def extract_names(text: str) -> List[str]:
    results = []
    for match in re.finditer(r"我叫([^，,。；;\s]{2,8})", text):
        name = match.group(1)
        if name not in results:
            results.append(name)
    return results[:6]


def extract_participant_mentions(text: str) -> List[str]:
    results = extract_names(text)
    speaker_names = re.findall(r"(?:我是|这里是|这边是|由)([^，,。；;\s]{2,8})(?:来|负责|汇报|分享|介绍)?", text)
    for name in speaker_names:
        name = sanitize_name(name)
        if name and name not in results:
            results.append(name)
    return results[:8]


def sanitize_name(name: str) -> str:
    name = re.sub(r"(?:老师|同学|经理|总|负责人|主持人)$", "", name.strip())
    if len(name) < 2 or len(name) > 8:
        return ""
    if any(word in name for word in ("我们", "大家", "这个", "那个", "今天", "接下来", "问题")):
        return ""
    return name


def extract_notable_phrases(text: str) -> List[str]:
    candidates = []
    quoted = re.findall(r"[“\"]([^”\"]{2,20})[”\"]", text)
    candidates.extend(quoted)
    for pattern in (r"叫([^，,。；;]{2,16})", r"属于([^，,。；;]{2,18})"):
        candidates.extend(match.strip() for match in re.findall(pattern, text))
    return [head_text(item, 28) for item in candidates if len(item.strip()) >= 2][:6]


def infer_person_detail(name: str, text: str) -> str:
    index = text.find(name)
    if index < 0:
        return ""
    window = text[max(0, index - 40): index + 100]
    details = []
    role_match = re.search(r"(?:负责|主讲|汇报|分享|介绍|对接)([^，,。；;]{2,20})", window)
    if role_match:
        details.append(head_text(role_match.group(1).strip(), 24))
    if any(word in window for word in ("自我介绍", "我叫", "我是", "大家好")):
        details.append("有自我介绍")
    if any(word in window for word in ("负责", "owner", "负责人")):
        details.append("被提到职责或负责人信息")
    return "；".join(details)


def dedupe_lines(lines: List[str]) -> List[str]:
    output = []
    seen = set()
    for line in lines:
        key = re.sub(r"\W+", "", line)
        if key and key not in seen:
            seen.add(key)
            output.append(line)
    return output


def infer_topic_heading(bullets: List[str], facts: Optional[List[str]] = None) -> str:
    title = infer_title(bullets)
    if facts:
        return f"{title}：结构脉络"
    return f"{title}：要点脉络"


def has_real_actions(actions: List[str]) -> bool:
    return bool(actions)


def default_note_model() -> str:
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or not os.getenv("OPENAI_API_KEY"):
        return "gemini-3.1-flash-lite"
    return os.getenv("OPENAI_MODEL", "gpt-4o-mini")


def is_missing_model_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "404" in text or "not found" in text or "not_found" in text


class NoteAgent:
    def __init__(self, max_chunks=120, chunk_max_chars=500, model=None):
        self.max_chunks = max_chunks
        self.chunk_max_chars = chunk_max_chars
        self.model_name = model or os.getenv("NOTE_AGENT_MODEL") or os.getenv("LLM_MODEL") or default_note_model()
        self.resolved_model_name = self.model_name
        self.graph = self._build_graph()
        self.state: NoteState = {
            "rolling_note": EMPTY_NOTE,
            "recent_utterances": [],
            "new_utterances": [],
            "chunk_count": 0,
        }

    def add_chunks(self, chunks: List[Union[str, Utterance]]) -> Optional[str]:
        return self.add_utterances(chunks)

    def add_utterances(self, utterances: List[Union[str, Utterance]]) -> Optional[str]:
        clean_items = []
        for item in utterances:
            normalized = normalize_utterance(item)
            if normalized:
                normalized["text"] = compact_text(normalized["text"], self.chunk_max_chars)
                clean_items.append(normalized)
        if not clean_items:
            return None
        recent = self.state.get("recent_utterances", []) + clean_items
        self.state["recent_utterances"] = recent[-self.max_chunks:]
        self.state["new_utterances"] = clean_items
        self.state["chunk_count"] = int(self.state.get("chunk_count", 0)) + len(clean_items)
        self.state = self.graph.invoke(self.state)
        return self.state.get("rolling_note", "")

    def current_note(self):
        return self.state.get("rolling_note", EMPTY_NOTE)

    def _build_graph(self):
        try:
            from langgraph.graph import END, StateGraph
        except Exception:
            return FallbackGraph()

        workflow = StateGraph(NoteState)
        workflow.add_node("summarize", self._summarize_node)
        workflow.set_entry_point("summarize")
        workflow.add_edge("summarize", END)
        return workflow.compile()

    def _summarize_node(self, state: NoteState) -> NoteState:
        if not os.getenv("GEMINI_API_KEY") and not os.getenv("GOOGLE_API_KEY") and not os.getenv("OPENAI_API_KEY"):
            log_llm_event("note_delta_skipped", {
                "reason": "missing_llm_key",
                "model": self.model_name,
                "new_utterance_count": len(state.get("new_utterances", [])),
            })
            return fallback_note(state)

        recent_text = format_utterances(state.get("recent_utterances", [])[-80:], 9000)
        new_text = format_utterances(state.get("new_utterances", []), 2500)
        previous_note = compact_text(state.get("rolling_note", ""), 6500)
        user_prompt = (
            "上一版 Markdown 笔记（可能为空）:\n"
            f"{previous_note or '(空)'}\n\n"
            "最近 ASR 滑动窗口 JSONL 风格文本:\n"
            f"{recent_text}\n\n"
            "本轮新增 ASR:\n"
            f"{new_text}\n\n"
            "请基于新增内容更新整份笔记，只输出 Markdown。不要沿用固定模板；按内容自然组织层级。"
            "这份笔记必须使用分级标题、有序/无序列表和适度嵌套列表，避免平铺 bullet。"
        )
        started = time.time()
        try:
            response, model_used = self._invoke_note_llm(SYSTEM_PROMPT, user_prompt)
            content = response_content_text(response.content).strip()
            sanitized = self._sanitize_markdown(content)
            if sanitized:
                state["rolling_note"] = sanitized
                source = "llm"
            else:
                state["rolling_note"] = fallback_note(state)["rolling_note"]
                source = "fallback_empty_llm_response"
            state["updated_at"] = datetime.now().isoformat(timespec="seconds")
            log_llm_event("note_delta", {
                "model": model_used,
                "requested_model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "source": source,
                "new_utterance_count": len(state.get("new_utterances", [])),
                "previous_note_chars": len(previous_note),
                "recent_text": compact_text(recent_text, 2000),
                "new_text": new_text,
                "output_note": compact_text(state.get("rolling_note", ""), 4000),
            })
            return state
        except Exception as exc:
            fallback_state = fallback_note(state)
            log_llm_event("note_delta_error", {
                "model": self.model_name,
                "duration_ms": int((time.time() - started) * 1000),
                "new_utterance_count": len(state.get("new_utterances", [])),
                "new_text": new_text,
                "error": str(exc),
                "fallback_note": compact_text(fallback_state.get("rolling_note", ""), 4000),
            })
            return fallback_state

    def _sanitize_markdown(self, content: str) -> str:
        content = content.strip()
        if content.startswith("```"):
            content = re.sub(r"^```(?:markdown|md)?\s*", "", content)
            content = re.sub(r"\s*```$", "", content)
        return content

    def _invoke_note_llm(self, system_prompt: str, user_prompt: str):
        last_error = None
        requested_model = self.model_name
        for model_name in self._note_model_candidates():
            try:
                llm, HumanMessage, SystemMessage = self._build_chat_model(model_name)
                response = invoke_with_model_limit(
                    "note_delta",
                    model_name,
                    lambda: llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]),
                    attempts=1,
                )
                if model_name != requested_model and last_error:
                    log_llm_event("note_model_fallback", {
                        "requested_model": requested_model,
                        "used_model": model_name,
                        "previous_error": str(last_error) if last_error else "",
                    })
                    self.resolved_model_name = model_name
                return response, model_name
            except Exception as exc:
                last_error = exc
                if not is_missing_model_error(exc) and not is_rate_limit_error(exc) and not is_transient_model_error(exc):
                    raise
        raise last_error or RuntimeError("没有可用的 note agent 模型")

    def _note_model_candidates(self) -> List[str]:
        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
            return [self.model_name]
        candidates = [
            self.resolved_model_name,
            self.model_name,
            "gemini-3.1-flash-lite",
        ]
        output = []
        for item in candidates:
            if item not in output:
                output.append(item)
        return output

    def _build_chat_model(self, model_name: Optional[str] = None):
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
        except Exception:
            raise RuntimeError("缺少 langchain-core 依赖")

        gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if gemini_key:
            try:
                from langchain_google_genai import ChatGoogleGenerativeAI
            except Exception as exc:
                raise RuntimeError("缺少 langchain-google-genai 依赖，请安装 requirements.txt") from exc
            llm = ChatGoogleGenerativeAI(
                model=model_name or self.model_name,
                api_key=gemini_key,
                temperature=0.15,
                request_timeout=float(os.getenv("NOTE_AGENT_TIMEOUT_SECONDS", "18")),
                retries=0,
            )
            return llm, HumanMessage, SystemMessage

        try:
            from langchain_openai import ChatOpenAI
        except Exception as exc:
            raise RuntimeError("缺少 langchain-openai 依赖") from exc
        llm = ChatOpenAI(model=model_name or self.model_name, temperature=0.15, timeout=30)
        return llm, HumanMessage, SystemMessage


class FallbackGraph:
    def invoke(self, state: NoteState) -> NoteState:
        return fallback_note(state)


def is_low_value_piece(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    if len(compact) < 12:
        return True
    low_value = ("好不好", "谢谢", "大家好", "辛苦了", "可以吗", "听得到吗")
    return len(compact) < 24 and any(item in compact for item in low_value)


def first_informative_bullet(bullets: List[str]) -> str:
    for item in bullets:
        if not is_low_value_piece(item):
            return item
    return bullets[0] if bullets else ""


def infer_summary(bullets: List[str], facts: List[str]) -> str:
    names = [line.replace("- 人物：", "") for line in facts if line.startswith("- 人物：")]
    if names:
        return "记录了" + "、".join(names[:4]) + "等相关人物。"
    selected = [rewrite_bullet(item) for item in bullets[:2]]
    return "；".join(selected)


def infer_summary_points(utterances: List[Utterance], bullets: List[str], facts: List[str]) -> List[str]:
    points = []
    names = [line.replace("- 人物：", "") for line in facts if line.startswith("- 人物：")]
    if names:
        points.append("相关人物：" + "、".join(names[:4]) + "。")
    joined = "。".join(item.get("text", "") for item in utterances)
    if any(word in joined for word in ("自我介绍", "我叫", "我是", "大家好")):
        points.append("当前内容包含人物背景或发言人介绍。")
    if any(word in joined for word in ("讨论", "同步", "评审", "复盘", "汇报")):
        points.append("当前内容围绕议题同步或信息对齐展开。")
    if any(word in joined for word in ("决定", "结论", "确认", "定下来", "通过")):
        points.append("发言中出现决策、结论或确认信息。")
    if any(word in joined for word in ("问题", "风险", "阻塞", "卡点", "不确定")):
        points.append("发言中出现需要关注的问题或风险。")
    if any(word in joined for word in ("需要", "跟进", "负责", "安排", "提交", "完成")):
        points.append("发言中包含后续任务或待跟进行动。")
    for item in bullets:
        rewritten = rewrite_bullet(item)
        if 10 <= len(rewritten) <= 32 and is_summary_like(rewritten):
            points.append(rewritten + ("。" if not rewritten.endswith("。") else ""))
    return dedupe_plain(points)[:8]


def dedupe_plain(items: List[str]) -> List[str]:
    output = []
    seen = set()
    for item in items:
        key = re.sub(r"\W+", "", item)
        if key and key not in seen:
            seen.add(key)
            output.append(item)
    return output


def rewrite_bullet(text: str) -> str:
    text = clean_text(text)
    text = re.sub(r"那接下来，?", "接下来，", text)
    text = re.sub(r"对大家好，?", "", text)
    text = re.sub(r"啊", "", text)
    text = re.sub(r"呢", "", text)
    text = re.sub(r"所以$", "", text).strip(" ，,。；;、")
    return head_text(text, 70)


def is_summary_like(text: str) -> bool:
    bad_markers = ("我给大家", "我叫", "我的", "你们", "大家好", "好不好", "所以今天", "这是今天")
    return not any(marker in text for marker in bad_markers)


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
