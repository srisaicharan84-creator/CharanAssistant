"""
stt_engine.py - optional OFFLINE speech recognition (faster-whisper) for Charan.

* Works without internet and handles Indian-English accents much better than the free Google recognizer.
* Biased with a vocabulary hint so "Charan", "Chrome", "VS Code" etc. are heard correctly.
* If faster-whisper is not installed (or fails to load), transcribe() returns None and ui_bar.py
  automatically falls back to Google speech recognition. Nothing breaks.

Install (inside the .venv):   pip install faster-whisper
  If that fails on Python 3.14 (ctranslate2 wheels may be missing), create a Python 3.12 venv for Charan.
Choose the model in .env:      CHARAN_WHISPER_MODEL=base.en   (fast)  |  small.en (more accurate)  |  small
Disable it:                    CHARAN_OFFLINE_STT=0
"""
import os
import re
import threading

import numpy as np

MODEL_NAME = os.environ.get("CHARAN_WHISPER_MODEL", "base.en").strip() or "base.en"
ENABLED = os.environ.get("CHARAN_OFFLINE_STT", "1") != "0"
PROMPT = ("Hey Charan. Charan, open Chrome, YouTube, VS Code, Notepad, Excel, PowerPoint. "
          "Set a timer, set an alarm, start stopwatch, in the background, show history, send email.")

_model = None
_failed = False
_error = ""
_lock = threading.Lock()
_HALLUCINATIONS = {"thank you", "thanks for watching", "you", "bye", "thank you for watching", "so", "okay"}


def _load():
    global _model, _failed, _error
    if _model is not None or _failed or not ENABLED:
        return _model
    with _lock:
        if _model is not None or _failed:
            return _model
        try:
            from faster_whisper import WhisperModel
            _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", cpu_threads=4)
        except Exception as e:
            _failed, _error = True, f"{type(e).__name__}: {e}"
    return _model


def preload(log=None):
    """Loads the model in a background thread so the first command isn't slow."""
    def run():
        m = _load()
        if log:
            log(f"Offline speech engine ready ({MODEL_NAME})" if m else f"Offline speech unavailable, using Google: {_error or 'disabled'}")
    threading.Thread(target=run, daemon=True).start()


def available() -> bool:
    return ENABLED and not _failed


def engine_name() -> str:
    return f"faster-whisper ({MODEL_NAME})" if _model else "google"


def normalize(text: str) -> str:
    """Whisper adds punctuation; Charan's wake-word / command matching expects plain lowercase words."""
    t = text.lower()
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)   # keep decimal points / times like 6.30
    t = re.sub(r"[,!?;\"]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def transcribe(audio_int16: np.ndarray):
    """Returns text ('' if nothing understood) or None when the offline engine is unavailable."""
    m = _load()
    if m is None:
        return None
    try:
        audio = audio_int16.astype(np.float32).flatten() / 32768.0
        segments, _ = m.transcribe(audio, language="en", beam_size=1, vad_filter=True,
                                   initial_prompt=PROMPT, condition_on_previous_text=False)
        text = normalize(" ".join(s.text for s in segments))
        if text in _HALLUCINATIONS:
            return ""
        return text
    except Exception:
        return None
