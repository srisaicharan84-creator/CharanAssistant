"""
workflows.py - one-phrase routines ("study mode", "good morning", anything you create).

    "start study mode"                                   -> runs every step in order
    "create workflow gaming: open steam; open discord"   -> saves a new routine
    "list my workflows" / "delete workflow gaming"

Each step is just a normal Charan command (anything that works offline by voice/text works here).
Steps are stored in workflows.json, so you can also edit that file by hand.
"""
import json
import os
import re
import threading
import time
from pathlib import Path

WORKFLOW_FILE = Path(__file__).resolve().parent / "workflows.json"
DEFAULTS = {
    "study mode": ["set a timer for 25 minutes", "play lofi study music on youtube"],
    "good morning": ["morning briefing"],
}
_runner = None          # callable(step:str) -> str | None   (set by extras.init)
_depth = threading.local()
_lock = threading.Lock()


def set_runner(fn):
    global _runner
    _runner = fn


def _load() -> dict:
    try:
        data = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data:
            return {k.lower(): v for k, v in data.items() if isinstance(v, list)}
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"[WORKFLOWS] could not read workflows.json: {e}")
    return dict(DEFAULTS)


def _save(data: dict):
    tmp = WORKFLOW_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, WORKFLOW_FILE)


def _find(name: str, data: dict):
    n = re.sub(r"\s+(?:workflow|routine|macro)$", "", name.lower().strip())
    for key in (n, n + " mode", re.sub(r"\s+mode$", "", n)):
        if key in data:
            return key
    return None


def list_workflows() -> str:
    """Lists the saved workflows (routines)."""
    data = _load()
    return "Your workflows: " + ", ".join(data) + "." if data else "You have no workflows yet."


def create_workflow(name: str, steps: str) -> str:
    """Creates or replaces a workflow. `steps` is a list of normal Charan commands separated by semicolons or the word 'then'."""
    name = name.lower().strip()
    parts = [s.strip(" .") for s in re.split(r";|\bthen\b|\band then\b", steps) if s.strip(" .")]
    if not name or not parts:
        return "I need a name and at least one step, for example: create workflow gaming: open steam; open discord."
    with _lock:
        data = _load()
        data[name] = parts
        _save(data)
    return f"Saved workflow '{name}' with {len(parts)} step{'s' if len(parts) != 1 else ''}."


def delete_workflow(name: str) -> str:
    """Deletes a saved workflow by name."""
    with _lock:
        data = _load()
        key = _find(name, data)
        if not key:
            return f"I couldn't find a workflow called {name}."
        del data[key]
        _save(data)
    return f"Deleted workflow '{key}'."


def run_workflow(name: str) -> str:
    """Runs a saved workflow step by step (for example 'study mode')."""
    data = _load()
    key = _find(name, data)
    if not key:
        return f"I couldn't find a workflow called {name}."
    if _runner is None:
        return "Workflows aren't ready yet."
    if getattr(_depth, "n", 0) >= 2:
        return "That workflow calls itself, so I stopped."
    _depth.n = getattr(_depth, "n", 0) + 1
    done, skipped = [], []
    try:
        for step in data[key]:
            try:
                out = _runner(step)
            except Exception as e:
                out = f"error: {e}"
            (done if out else skipped).append((step, out))
            time.sleep(0.8)
    finally:
        _depth.n -= 1
    msg = f"{key.title()} started: {len(done)} step{'s' if len(done) != 1 else ''} done."
    if skipped:
        msg += f" Skipped {len(skipped)} that need the internet or AI: " + "; ".join(s for s, _ in skipped) + "."
    return msg


def try_fast_path(prompt: str):
    p = re.sub(r"\s+", " ", prompt.strip().rstrip(".!?"))
    m = re.match(r"^(?:please\s+)?(?:create|make|save|add)\s+(?:a\s+)?(?:new\s+)?(?:workflow|routine|macro)\s+"
                 r"(?:called\s+|named\s+)?(.+?)\s*(?::|\bthat does\b|\bto do\b|\bwith steps?\b)\s*(.+)$", p, re.I)
    if m:
        return create_workflow(m.group(1), m.group(2))
    m = re.match(r"^(?:delete|remove)\s+(?:the\s+)?(?:workflow|routine|macro)\s+(.+)$", p, re.I)
    if m:
        return delete_workflow(m.group(1))
    if re.match(r"^(?:list|show|what are)\s+(?:my\s+|the\s+)?(?:workflows|routines|macros)$", p, re.I) or \
            re.match(r"^what (?:workflows|routines|macros) do i have$", p, re.I):
        return list_workflows()
    m = re.match(r"^(?:run|start|begin|activate|launch|do|enable|turn on)\s+(?:the\s+|my\s+)?(.+)$", p, re.I)
    if m and _find(m.group(1), _load()):
        return run_workflow(m.group(1))
    if _find(p, _load()) and re.search(r"\bmode$", p, re.I):
        return run_workflow(p)
    return None
