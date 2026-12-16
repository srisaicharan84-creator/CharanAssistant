"""
memory_store.py - Charan's long-term memory (stored locally in charan_memory.json).

"remember that my GATE exam is in February"  ->  saved, and included in every Gemini request.
"what do you remember"                       ->  reads them back.
"forget GATE exam"                           ->  deletes matching facts.
Don't store passwords or card numbers here - the file is plain text.
"""
import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path

MEMORY_FILE = Path(__file__).resolve().parent / "charan_memory.json"
MAX_FACTS = 200
_lock = threading.Lock()


def _load() -> list:
    try:
        return json.loads(MEMORY_FILE.read_text(encoding="utf-8")).get("facts", [])
    except Exception:
        return []


def _save(facts: list):
    tmp = MEMORY_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"facts": facts}, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, MEMORY_FILE)


def remember_fact(fact: str) -> str:
    """Saves a fact about the user or their preferences to Charan's long-term memory."""
    fact = fact.strip().rstrip(".")
    if len(fact) < 3:
        return "What should I remember?"
    if re.search(r"\b(password|passcode|pin|cvv|card number|otp)\b", fact, re.I):
        return "I won't store passwords or card details. Please keep those in a password manager."
    with _lock:
        facts = _load()
        if any(f["text"].lower() == fact.lower() for f in facts):
            return "I already remember that."
        facts.append({"id": uuid.uuid4().hex[:6], "text": fact, "created": datetime.now().strftime("%Y-%m-%d")})
        _save(facts[-MAX_FACTS:])
    return f"Okay, I'll remember that {fact}."


def recall_facts(query: str = "") -> str:
    """Reads back what Charan remembers, optionally filtered by a keyword."""
    facts = _load()
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in ("me", "my", "about", "the", "i", "you", "know", "remember")]
    if words:
        facts = [f for f in facts if any(w in f["text"].lower() for w in words)]
    if not facts:
        return "I don't have anything saved about that yet." if words else "I haven't saved anything yet. Say 'remember that ...' to teach me."
    shown = facts[-8:]
    return f"I remember {len(facts)} thing{'s' if len(facts) != 1 else ''}: " + "; ".join(f["text"] for f in shown) + "."


def forget_fact(query: str) -> str:
    """Deletes remembered facts that contain the given words."""
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in ("that", "the", "my", "about", "i")]
    if not words:
        return "What should I forget?"
    with _lock:
        facts = _load()
        keep = [f for f in facts if not all(w in f["text"].lower() for w in words)]
        removed = len(facts) - len(keep)
        if removed:
            _save(keep)
    return f"Forgot {removed} memor{'ies' if removed != 1 else 'y'}." if removed else "I couldn't find that in my memory."


def prompt_block() -> str:
    """Text appended to Gemini's system prompt so it knows these facts."""
    facts = _load()[-40:]
    if not facts:
        return ""
    return "Things the user asked you to remember (use only when relevant, never recite unprompted):\n" + \
        "\n".join(f"- {f['text']}" for f in facts)


def try_fast_path(prompt: str):
    p = re.sub(r"\s+", " ", prompt.strip().rstrip(".!?"))
    m = re.match(r"^(?:please\s+)?remember\s+(?:that\s+)?(.+)$", p, re.I)
    if m and not re.match(r"^(?:me|to)\b", m.group(1), re.I):
        return remember_fact(m.group(1))
    m = re.match(r"^(?:please\s+)?forget\s+(?:about\s+|that\s+)?(.+)$", p, re.I)
    if m and not re.fullmatch(r"(?:it|that|this|them|everything|about it)", m.group(1).strip(), re.I):
        return forget_fact(m.group(1))
    if re.match(r"^(?:what|tell me what)(?:'s| is| do| did)?\s*(?:you\s+)?(?:remember|know|have saved|have stored)(?:\s+(?:about|on)\s+(.+))?$", p, re.I) \
            or re.match(r"^what do you know about me$", p, re.I):
        m2 = re.search(r"(?:about|on)\s+(.+)$", p, re.I)
        return recall_facts(m2.group(1) if m2 and "about me" not in p.lower() else "")
    return None
