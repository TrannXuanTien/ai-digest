"""Tiny JSON state file: remembers every kept item so nothing is scored twice."""
import json
from pathlib import Path


def load(path):
    p = Path(path)
    if p.exists():
        try:
            state = json.loads(p.read_text(encoding="utf-8"))
            state.setdefault("items", {})
            return state
        except ValueError:
            pass
    return {"items": {}}


def save(path, state):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
