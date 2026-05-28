import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.asr_consumer import AsrConsumer
from backend.note_agent import NoteAgent


FALLBACK_ASR = (
    "未分配：对面的这个辩手能打几个环 未分配：八希望今天我能看到陆老师啊，"
    "出色的表现好不好？那接下来，旁边两位这样，我给大家打个招呼。"
    "第一位，叫自带眼线的，对大家好，我叫罗表。我的眼线呢，是属于天生的，"
    "所以是画那个皱纹的，所以 未分配：你们羡慕也羡慕过来，谢谢好，"
    "那我们再来下一位，给我们大家打个招呼啊，大家好，我叫刘晶欣。"
    "你不过刚听了听给我的介绍啊，我觉得显然是没有找出过其他的什么优点啊，"
    "君子啊，儒雅有孙想房了，这个人就剩个性好，我没有其他的能耐了。"
    "所以今天到这个辩论的舞台上来质义一下自己。好了，这是今天我们的四位低馆赛的对手。"
)


def load_text():
    path = ROOT / "asr.txt"
    if path.exists() and path.read_text(encoding="utf-8").strip():
        return path.read_text(encoding="utf-8").strip()
    return FALLBACK_ASR


def split_asr_text(text):
    text = re.sub(r"\s*未分配[:：]\s*", "\n未分配：", text).strip()
    parts = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if "：" in line:
            speaker, content = line.split("：", 1)
        else:
            speaker, content = "未分配", line
        sentences = re.split(r"(?<=[。！？!?；;])", content)
        buffer = ""
        for sentence in sentences:
            buffer += sentence.strip()
            if len(buffer) >= 28 or re.search(r"[。！？!?；;]$", buffer):
                parts.append({"speaker": speaker or "未分配", "text": buffer})
                buffer = ""
        if buffer:
            parts.append({"speaker": speaker or "未分配", "text": buffer})
    return parts


def main():
    consumer = AsrConsumer(min_chars=40, force_silence_seconds=10)
    agent = NoteAgent()
    all_ready = []

    for index, utterance in enumerate(split_asr_text(load_text()), start=1):
        clean, ready, reason = consumer.consume(utterance)
        print(f"[{index:02d}] {reason:9s} raw={utterance['text']}")
        if clean:
            print(f"     clean={clean['text']}")
        if ready:
            print(f"     -> flush {len(ready)} utterance(s)")
            all_ready.extend(ready)
            note = agent.add_utterances(ready)
            if note:
                print("     -> note updated")
        time.sleep(0.01)

    final_ready = consumer.flush_all()
    if final_ready:
        print(f"[final] flush {len(final_ready)} pending utterance(s)")
        all_ready.extend(final_ready)
        agent.add_utterances(final_ready)

    print("\n=== CLEAN UTTERANCES ===")
    for item in all_ready:
        print(f"{item.get('speaker', '未分配')}：{item.get('text', '')}")

    print("\n=== NOTE ===")
    print(agent.current_note())


if __name__ == "__main__":
    main()
