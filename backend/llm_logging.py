import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict


LOG_LOCK = threading.Lock()
ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_LOG_PATH = ROOT_DIR / "logs" / "llm.jsonl"


def log_llm_event(action: str, payload: Dict[str, Any]) -> None:
    path = Path(os.getenv("LLM_LOG_PATH", str(DEFAULT_LOG_PATH)))
    record = {
        "timestamp": datetime.now().isoformat(timespec="milliseconds"),
        "action": action,
        **payload,
    }
    line = json.dumps(record, ensure_ascii=False, default=str)
    try:
        with LOG_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as file:
                file.write(line + "\n")
    except Exception:
        pass

