import re
import time
from typing import Dict, List, Optional, Tuple


FILLER_WORDS = (
    "嗯", "呃", "啊", "那个", "就是", "然后", "对", "好", "好的", "谢谢", "谢谢大家",
)

STRUCTURE_CUES = (
    "首先", "第一", "第二", "第三", "接下来", "下面", "最后", "总结", "观点", "论点",
    "辩题", "正方", "反方", "辩手", "主席", "评委", "嘉宾", "选手", "介绍", "开场",
    "有请", "请", "我们认为", "我的观点", "今天", "本场",
)

ACTION_CUES = (
    "需要", "请", "安排", "确认", "提交", "完成", "跟进", "准备", "负责", "记得", "发一下",
)

NOISE_PATTERNS = (
    r"^(好+|嗯+|啊+|呃+|那个|就是|然后)[，,、\s]*",
    r"(谢谢你[，,、\s]*){2,}",
    r"(hello|Hello)[，,、\s]*(hello|Hello)?",
)


class AsrConsumer:
    def __init__(self, min_chars=28, force_silence_seconds=10, max_pending=12):
        self.min_chars = min_chars
        self.force_silence_seconds = force_silence_seconds
        self.max_pending = max_pending
        self.pending: List[Dict] = []
        self.seen_keys = set()
        self.last_pending_at = 0.0

    def consume(self, utterance: Dict) -> Tuple[Optional[Dict], List[Dict], str]:
        input_text = str(utterance.get("text", "")).strip()
        raw_text = str(utterance.get("raw_text", input_text)).strip()
        clean_text = clean_asr_text(input_text)
        if not is_meaningful_clean_text(clean_text):
            return None, [], "noise"

        clean_utterance = dict(utterance)
        clean_utterance["raw_text"] = raw_text
        clean_utterance["text"] = clean_text

        key = fingerprint(clean_text)
        if key in self.seen_keys:
            return clean_utterance, [], "duplicate"
        self.seen_keys.add(key)

        self.pending.append(clean_utterance)
        self.pending = self.pending[-self.max_pending:]
        self.last_pending_at = time.time()

        if should_flush(self.pending, self.min_chars):
            return clean_utterance, self.pop_pending(), "content"
        return clean_utterance, [], "pending"

    def flush_if_silent(self) -> List[Dict]:
        if not self.pending:
            return []
        if time.time() - self.last_pending_at >= self.force_silence_seconds:
            return self.pop_pending()
        return []

    def flush_all(self) -> List[Dict]:
        return self.pop_pending()

    def pop_pending(self) -> List[Dict]:
        items = self.pending[:]
        self.pending.clear()
        return items


def clean_asr_text(text: str) -> str:
    text = normalize_punctuation(text)
    text = re.sub(r"\b未分配[:：]\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    for pattern in NOISE_PATTERNS:
        text = re.sub(pattern, "", text).strip()
    text = re.sub(r"^对?面的这个", "", text).strip()
    text = re.sub(r"^八希望", "希望", text).strip()
    text = re.sub(r"^了[，,、\s]*", "", text).strip()
    text = remove_repeated_fillers(text)
    text = collapse_repeated_phrases(text)
    return text.strip(" ，,。；;、")


def is_meaningful_clean_text(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    if len(compact) < 6:
        return False
    low_value = ("好不好", "谢谢", "大家好", "打几个环")
    if len(compact) < 18 and any(item in compact for item in low_value):
        return False
    return True


def normalize_punctuation(text: str) -> str:
    text = text.replace(" 未分配：", "。未分配：")
    text = text.replace("： ", "：")
    return text


def remove_repeated_fillers(text: str) -> str:
    for word in FILLER_WORDS:
        text = re.sub(f"(?:{re.escape(word)}[，,、\\s]*){{2,}}", word, text)
    return text


def collapse_repeated_phrases(text: str) -> str:
    pieces = split_sentences(text)
    output = []
    seen = set()
    for piece in pieces:
        key = fingerprint(piece)
        if key and key not in seen:
            seen.add(key)
            output.append(piece)
    return "。".join(output)


def split_sentences(text: str) -> List[str]:
    parts = re.split(r"[。！？!?；;]\s*", text)
    return [part.strip(" ，,、") for part in parts if part.strip(" ，,、")]


def fingerprint(text: str) -> str:
    text = re.sub(r"[\W_]+", "", text)
    return text[:48]


def should_flush(pending: List[Dict], min_chars: int) -> bool:
    text = "。".join(item.get("text", "") for item in pending)
    char_count = len(re.sub(r"\s+", "", text))
    if char_count < min_chars:
        return False
    if len(pending) < 2:
        return False
    if any(cue in text for cue in ACTION_CUES):
        return True
    if any(cue in text for cue in STRUCTURE_CUES):
        return True
    return char_count >= min_chars * 2
