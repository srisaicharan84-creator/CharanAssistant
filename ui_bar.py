import os
import sys
import ctypes

# Prevent duplicate instances when clicked twice
_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "CharanOrbSingleInstanceMutex_v1")
if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
    sys.exit(0)

import re
import io
import json
import math
import wave
import time
import threading
import tkinter as tk
from collections import deque
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv

load_dotenv(override=True)

import sounddevice as sd
import speech_recognition as sr
from google import genai
from google.genai import types
import clock_widget
import background_desktop
from tools import (
    speak,
    KNOWN_SITES,
    KNOWN_APPS,
    analyze_screen,
    take_screenshot,
    toggle_screen_recording,
    clear_clipboard,
    list_open_windows,
    snap_window,
    split_screen_windows,
    close_all_open_windows,
    manage_wifi,
    check_windows_updates,
    delete_file_to_recycle_bin,
    uninstall_application,
    open_website,
    search_youtube,
    play_on_youtube,
    control_media_playback,
    open_new_browser_tab,
    list_browser_tabs,
    control_window,
    open_application,
    find_and_open_file,
    get_system_health,
    system_power_action,
    type_text_on_screen,
    press_keyboard_shortcut,
    set_timer_or_reminder,
)
from office_workspace import (
    read_or_edit_word,
    read_or_edit_excel,
    read_or_edit_powerpoint,
    check_emails_and_notices,
    delete_emails_to_trash,
    compose_or_send_email,
    check_calendar_reminders,
    manage_google_workspace,
)

WAKE_WORDS = [
    "hey charan", "ok charan", "hi charan", "charan",
    "hey sharan", "ok sharan", "hi sharan", "sharan",
    "hey karan", "karan", "saran", "charon",
    "assistant", "jarvis",
]
SAMPLE_RATE = 16000
MIC_GAIN = 2.4
RMS_THRESHOLD = 260
TRANSPARENT_KEY = "#010101"
GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen")
HISTORY_FILE = Path(__file__).resolve().parent / "chat_history.jsonl"

api_key = os.environ.get("GEMINI_API_KEY")
client = genai.Client(api_key=api_key) if api_key else None


def _now_ist() -> datetime:
    """Returns the exact current date and time in Indian Standard Time (Asia/Kolkata, UTC+05:30)."""
    try:
        return datetime.now(ZoneInfo("Asia/Kolkata"))
    except Exception:
        return datetime.now(timezone(timedelta(hours=5, minutes=30)))


def _append_history_entry(user_cmd: str, assistant_reply: str, source: str = "gemini"):
    """Persists every user command and Charan reply to disk with IST timestamps."""
    try:
        entry = {
            "timestamp": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
            "user": user_cmd.strip(),
            "assistant": assistant_reply.strip(),
            "source": source,
        }
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _load_recent_history(limit: int = 20) -> list[dict]:
    """Reads the most recent saved command/response records from disk."""
    if not HISTORY_FILE.exists():
        return []
    records = []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
    except Exception:
        return []
    return records[-limit:]


def get_command_history(limit: int = 10) -> str:
    """Retrieves previous commands the user gave and what Charan answered from persistent disk history."""
    items = _load_recent_history(limit=max(1, min(30, int(limit))))
    if not items:
        return "No saved command history found yet."
    lines = []
    for idx, item in enumerate(items, start=1):
        ts = item.get("timestamp", "")
        u = item.get("user", "")
        a = item.get("assistant", "")
        lines.append(f"{idx}. [{ts}] You: {u} -> Charan: {a}")
    return "\n".join(lines)


def delete_command_history(target: str = "last") -> str:
    """Deletes saved command history entries from disk ('last' for the most recent entry, or 'all' to clear all)."""
    if not HISTORY_FILE.exists():
        return "No saved command history to delete."
    t = (target or "last").lower().strip()
    if any(w in t for w in ("all", "everything", "clear", "wipe")):
        HISTORY_FILE.write_text("", encoding="utf-8")
        return "Cleared all saved command history."
    records = _load_recent_history(limit=500)
    if not records:
        return "No saved command history to delete."
    removed = records.pop()
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        for item in records:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    return f"Deleted last history entry: '{removed.get('user', '')}'."


def get_current_ist_time() -> str:
    """Returns the exact current local time and date in Indian Standard Time (IST / Asia/Kolkata)."""
    now = _now_ist()
    return f"It is {now.strftime('%I:%M %p')} IST on {now.strftime('%A, %B %d, %Y')}."


def _build_system_prompt() -> str:
    now_ist = _now_ist()
    now_str = now_ist.strftime("%A, %B %d, %Y at %I:%M %p IST (UTC+05:30)")
    return f"""
You are Charan, a conversational Windows 11 personal assistant for Charan Sri Sai in Rajkot, Gujarat, India.
Current local date and time: {now_str}.
- Always use Indian Standard Time (IST / UTC+05:30) when answering questions about time, schedules, or today's date. Call `get_current_ist_time` if you need the exact live clock time.
- When checking emails, call `check_emails_and_notices(query=..., read_full=False)` first and ask "Yes, you have N email(s). Want to look at them?" before calling `read_full=True`.
- Before deleting files (`delete_file_to_recycle_bin`), uninstalling applications (`uninstall_application`), or trashing emails (`delete_emails_to_trash`), ask the user to confirm first unless they already confirmed in the previous turn.
- Use `list_open_windows` when asked what windows or apps are open, `snap_window` to move a window left/right/up/bottom, and `split_screen_windows` to split two apps side-by-side.
- Use `analyze_screen` when asked about what is visible on the screen.
- Use `get_command_history` or `delete_command_history` when asked to check, delete, or clear saved command history.
- Use `manage_timer`, `manage_stopwatch`, `manage_alarm`, and `control_clock_widget` for timers, stopwatches, and alarms.
- Use `open_app_in_background`, `bring_background_app_to_screen`, `send_app_to_background`, `list_background_apps`, and `switch_virtual_desktop` for background desktop control.
- Keep replies natural, concise, and easy to listen to.
"""


ALL_TOOLS = [
    get_current_ist_time,
    get_command_history,
    delete_command_history,
    clock_widget.manage_timer,
    clock_widget.manage_stopwatch,
    clock_widget.manage_alarm,
    clock_widget.control_clock_widget,
    background_desktop.open_app_in_background,
    background_desktop.bring_background_app_to_screen,
    background_desktop.send_app_to_background,
    background_desktop.list_background_apps,
    background_desktop.switch_virtual_desktop,
    analyze_screen,
    take_screenshot,
    toggle_screen_recording,
    clear_clipboard,
    list_open_windows,
    snap_window,
    split_screen_windows,
    close_all_open_windows,
    manage_wifi,
    check_windows_updates,
    delete_file_to_recycle_bin,
    uninstall_application,
    open_website,
    search_youtube,
    play_on_youtube,
    control_media_playback,
    open_new_browser_tab,
    list_browser_tabs,
    control_window,
    open_application,
    find_and_open_file,
    get_system_health,
    system_power_action,
    read_or_edit_word,
    read_or_edit_excel,
    read_or_edit_powerpoint,
    check_emails_and_notices,
    delete_emails_to_trash,
    compose_or_send_email,
    check_calendar_reminders,
    manage_google_workspace,
    type_text_on_screen,
    press_keyboard_shortcut,
    set_timer_or_reminder,
]


class CharanGlowingOrb:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Charan Orb")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_KEY)
        self.root.wm_attributes("-transparentcolor", TRANSPARENT_KEY)

        self.orb_size = 96
        self.bar_width = 390
        self.input_open = False
        self.state = "listening"
        self.phase = 0.0
        self.is_speaking = False
        self.last_spoke_end = 0.0
        self.last_spoken_text = ""
        self.mic_muted = False
        self._drag_x = 0
        self._drag_y = 0
        self._toast_hovered = False
        self.history_win = None

        self.chat_history = []
        self.last_interaction = 0.0
        self.awaiting_followup_until = 0.0
        self.wake_armed_until = 0.0

        self.screen_w = self.root.winfo_screenwidth()
        self.screen_h = self.root.winfo_screenheight()
        self.x = self.screen_w - self.orb_size - 28
        self.y = self.screen_h - self.orb_size - 64
        self.root.geometry(f"{self.orb_size}x{self.orb_size}+{self.x}+{self.y}")

        self._build_orb_ui()
        self._build_corner_toast(self.screen_w)
        clock_widget.init(self.root, speak_fn=speak, notify_fn=self._notify)

        threading.Thread(target=self._background_voice_listener, daemon=True).start()
        self._animate_ring()

        self._notify("Welcome back, Charan! Systems online.", speak_aloud=True)

    def _build_orb_ui(self):
        self.canvas = tk.Canvas(
            self.root,
            width=self.orb_size,
            height=self.orb_size,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            cursor="hand2",
        )
        self.canvas.pack(side="right")

        self.canvas.bind("<Button-1>", self._on_orb_press)
        self.canvas.bind("<B1-Motion>", self._on_orb_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_orb_release)
        self.canvas.bind("<Button-3>", lambda e: self._toggle_mic())

        self.input_frame = tk.Frame(self.root, bg="#0F172A", highlightbackground="#38BDF8", highlightthickness=1)
        self.entry = tk.Entry(
            self.input_frame,
            bg="#0F172A",
            fg="#F8FAFC",
            insertbackground="#38BDF8",
            relief="flat",
            font=("Segoe UI", 10),
            width=22,
        )
        self.entry.pack(side="left", padx=(10, 4), pady=7)
        self.entry.bind("<Return>", self._on_submit)
        self.entry.bind("<Escape>", lambda e: self._collapse_input())

        close_lbl = tk.Label(
            self.input_frame,
            text="✕",
            bg="#0F172A",
            fg="#94A3B8",
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        close_lbl.pack(side="right", padx=(2, 8))
        close_lbl.bind("<Button-1>", lambda e: self._quit_app())

        hist_lbl = tk.Label(
            self.input_frame,
            text="History",
            bg="#1E293B",
            fg="#38BDF8",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=2,
            cursor="hand2",
        )
        hist_lbl.pack(side="right", padx=(4, 4))
        hist_lbl.bind("<Button-1>", lambda e: self._open_history_viewer())

    def _build_corner_toast(self, screen_w: int):
        self.toast = tk.Toplevel(self.root)
        self.toast.overrideredirect(True)
        self.toast.attributes("-topmost", True)
        self.toast.attributes("-alpha", 0.95)
        self.toast.configure(bg="#0F172A")
        self.toast_w = 400
        self.toast_x = screen_w - self.toast_w - 24
        self.toast.geometry(f"{self.toast_w}x130+{self.toast_x}+24")

        border = tk.Frame(self.toast, bg="#38BDF8", padx=1, pady=1)
        border.pack(fill="both", expand=True)
        inner = tk.Frame(border, bg="#0F172A", padx=12, pady=8)
        inner.pack(fill="both", expand=True)

        header = tk.Frame(inner, bg="#0F172A")
        header.pack(fill="x", pady=(0, 4))

        tk.Label(
            header,
            text="CHARAN",
            fg="#38BDF8",
            bg="#0F172A",
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")

        dismiss_btn = tk.Label(
            header,
            text="✕",
            fg="#94A3B8",
            bg="#0F172A",
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        )
        dismiss_btn.pack(side="right", padx=(6, 0))
        dismiss_btn.bind("<Button-1>", lambda e: self.toast.withdraw())

        hist_btn = tk.Label(
            header,
            text="History",
            fg="#38BDF8",
            bg="#1E293B",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=1,
            cursor="hand2",
        )
        hist_btn.pack(side="right")
        hist_btn.bind("<Button-1>", lambda e: self._open_history_viewer())

        self.toast_var = tk.StringVar(value="Welcome back, Charan!")
        self.toast_lbl = tk.Label(
            inner,
            textvariable=self.toast_var,
            fg="#E2E8F0",
            bg="#0F172A",
            font=("Segoe UI", 9),
            wraplength=370,
            justify="left",
            anchor="nw",
        )
        self.toast_lbl.pack(fill="both", expand=True)
        self._hide_timer = None

        self.toast.bind("<Enter>", self._on_toast_enter)
        self.toast.bind("<Leave>", self._on_toast_leave)

    def _on_toast_enter(self, event=None):
        self._toast_hovered = True
        if self._hide_timer:
            self.root.after_cancel(self._hide_timer)
            self._hide_timer = None

    def _on_toast_leave(self, event=None):
        self._toast_hovered = False
        self._schedule_toast_hide(12000)

    def _schedule_toast_hide(self, delay_ms: int = 22000):
        if self._hide_timer:
            self.root.after_cancel(self._hide_timer)
        if not self._toast_hovered:
            self._hide_timer = self.root.after(delay_ms, self.toast.withdraw)

    def _delete_last_history_ui(self):
        delete_command_history("last")
        self._refresh_history_viewer()

    def _clear_all_history_ui(self):
        delete_command_history("all")
        self._refresh_history_viewer()

    def _open_history_viewer(self):
        """Opens a scrollable popup showing saved commands and Charan's responses with delete controls."""
        if self.history_win and self.history_win.winfo_exists():
            self.history_win.lift()
            self._refresh_history_viewer()
            return

        self.history_win = tk.Toplevel(self.root)
        self.history_win.title("Charan Command History")
        self.history_win.attributes("-topmost", True)
        self.history_win.configure(bg="#0F172A")
        w, h = 500, 420
        x = max(20, self.screen_w - w - 32)
        y = max(20, self.screen_h - h - 175)
        self.history_win.geometry(f"{w}x{h}+{x}+{y}")

        top = tk.Frame(self.history_win, bg="#1E293B", padx=12, pady=8)
        top.pack(fill="x")
        tk.Label(
            top,
            text="Saved Command History",
            fg="#F8FAFC",
            bg="#1E293B",
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left")

        clear_btn = tk.Button(
            top,
            text="Clear All",
            command=self._clear_all_history_ui,
            bg="#991B1B",
            fg="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            cursor="hand2",
        )
        clear_btn.pack(side="right", padx=(6, 0))

        del_btn = tk.Button(
            top,
            text="Delete Last",
            command=self._delete_last_history_ui,
            bg="#334155",
            fg="#F8FAFC",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            cursor="hand2",
        )
        del_btn.pack(side="right", padx=(6, 0))

        refresh_btn = tk.Button(
            top,
            text="Refresh",
            command=self._refresh_history_viewer,
            bg="#0284C7",
            fg="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            cursor="hand2",
        )
        refresh_btn.pack(side="right")

        body = tk.Frame(self.history_win, bg="#0F172A", padx=10, pady=10)
        body.pack(fill="both", expand=True)

        scroll = tk.Scrollbar(body)
        scroll.pack(side="right", fill="y")

        self.history_text = tk.Text(
            body,
            bg="#090D16",
            fg="#E2E8F0",
            font=("Segoe UI", 9),
            wrap="word",
            relief="flat",
            padx=10,
            pady=8,
            yscrollcommand=scroll.set,
        )
        self.history_text.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.history_text.yview)

        self.history_text.tag_configure("time", foreground="#64748B", font=("Segoe UI", 8))
        self.history_text.tag_configure("user", foreground="#38BDF8", font=("Segoe UI", 9, "bold"))
        self.history_text.tag_configure("bot", foreground="#E2E8F0", font=("Segoe UI", 9))

        self._refresh_history_viewer()

    def _refresh_history_viewer(self):
        if not (self.history_win and self.history_win.winfo_exists()):
            return
        records = _load_recent_history(limit=50)
        self.history_text.config(state="normal")
        self.history_text.delete("1.0", tk.END)
        if not records:
            self.history_text.insert(tk.END, "No saved commands yet. Speak or type a command to Charan.", "time")
        else:
            for item in records:
                self.history_text.insert(tk.END, f"[{item.get('timestamp', '')}]\n", "time")
                self.history_text.insert(tk.END, f"You: {item.get('user', '')}\n", "user")
                self.history_text.insert(tk.END, f"Charan: {item.get('assistant', '')}\n\n", "bot")
        self.history_text.see(tk.END)
        self.history_text.config(state="disabled")

    def _notify(self, text: str, speak_aloud: bool = True):
        def _show():
            self.toast_var.set(text)
            lines = max(3, min(18, text.count("\n") + (len(text) // 46) + 2))
            height = max(100, lines * 20 + 28)
            self.toast.geometry(f"{self.toast_w}x{height}+{self.toast_x}+24")
            self.toast.deiconify()
            self._schedule_toast_hide(22000)
            if self.history_win and self.history_win.winfo_exists():
                self._refresh_history_viewer()

        self.root.after(0, _show)

        if speak_aloud:
            def _tts():
                self.is_speaking = True
                self.state = "speaking"
                self.last_spoken_text = text.lower()
                try:
                    speak(text[:700])
                finally:
                    time.sleep(1.0)
                    self.last_spoke_end = time.time()
                    if "?" in text:
                        self.awaiting_followup_until = time.time() + 10.0
                    self.is_speaking = False
                    self.state = "muted" if self.mic_muted else "listening"
            threading.Thread(target=_tts, daemon=True).start()

    def _animate_ring(self):
        self.canvas.delete("all")
        cx = cy = self.orb_size / 2
        self.phase += 0.14
        pulse = math.sin(self.phase)

        palette = {
            "listening": ("#0284C7", "#38BDF8", "#7DD3FC"),
            "active":    ("#7C3AED", "#A78BFA", "#DDD6FE"),
            "speaking":  ("#059669", "#34D399", "#A7F3D0"),
            "muted":     ("#991B1B", "#EF4444", "#FCA5A5"),
        }
        outer_c, mid_c, core_c = palette.get(self.state, palette["listening"])

        r1 = 38 + pulse * 3.5
        r2 = 31 + pulse * 2.0
        self.canvas.create_oval(cx - r1, cy - r1, cx + r1, cy + r1, outline=outer_c, width=2)
        self.canvas.create_oval(cx - r2, cy - r2, cx + r2, cy + r2, outline=mid_c, width=3)
        self.canvas.create_oval(cx - 25, cy - 25, cx + 25, cy + 25, fill="#090D16", outline=core_c, width=2)
        label = "MUTE" if self.mic_muted else "AI"
        self.canvas.create_text(cx, cy, text=label, fill=core_c, font=("Segoe UI", 9, "bold"))

        self.root.after(45, self._animate_ring)

    def _on_orb_press(self, event):
        self._drag_x = event.x
        self._drag_y = event.y
        self._moved = False

    def _on_orb_drag(self, event):
        if abs(event.x - self._drag_x) > 4 or abs(event.y - self._drag_y) > 4:
            self._moved = True
        nx = self.root.winfo_x() + (event.x - self._drag_x)
        ny = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{nx}+{ny}")

    def _on_orb_release(self, event):
        if not self._moved:
            if self.input_open:
                self._collapse_input()
            else:
                self._expand_input()

    def _expand_input(self):
        self.input_open = True
        cur_x = self.root.winfo_x() - (self.bar_width - self.orb_size)
        cur_y = self.root.winfo_y()
        self.root.geometry(f"{self.bar_width}x{self.orb_size}+{max(10, cur_x)}+{cur_y}")
        self.input_frame.pack(side="left", pady=28, padx=(4, 6))
        self.entry.focus_force()

    def _collapse_input(self):
        if not self.input_open:
            return
        self.input_open = False
        self.input_frame.pack_forget()
        cur_x = self.root.winfo_x() + (self.bar_width - self.orb_size)
        cur_y = self.root.winfo_y()
        self.root.geometry(f"{self.orb_size}x{self.orb_size}+{cur_x}+{cur_y}")

    def _toggle_mic(self):
        self.mic_muted = not self.mic_muted
        self.state = "muted" if self.mic_muted else "listening"
        self._notify("Microphone muted." if self.mic_muted else "Listening for 'Hey Charan'.", speak_aloud=False)

    def _on_submit(self, event=None):
        prompt = self.entry.get().strip()
        if not prompt:
            return
        self.entry.delete(0, tk.END)
        self._collapse_input()
        threading.Thread(target=self._execute_prompt, args=(prompt,), daemon=True).start()

    def _capture_and_read_screen(self, prompt: str) -> str:
        self.root.after(0, self.toast.withdraw)
        time.sleep(0.18)
        return analyze_screen(prompt)

    def _try_direct_fast_path(self, prompt: str) -> str | None:
        """Handles instant offline OS commands without consuming Gemini API quota."""
        p = prompt.lower().strip()

        if p.startswith(("open chrome tabs (", "currently open windows (")):
            return None

        # Offline Current Time & Date in IST (must run before clock_widget gate)
        if not re.search(r"\b(timer|stopwatch|alarm)\b", p):
            if re.search(r"\b(what(?:'s|\s+is)?\s+(?:the\s+)?(?:current\s+)?time|time\s+now|time\s+in\s+ist|current\s+time|tell\s+(?:me\s+)?(?:the\s+)?time)\b", p):
                now_ist = _now_ist()
                return f"The current time is {now_ist.strftime('%I:%M %p')} IST."
            if re.search(r"\b(what(?:'s|\s+is)?\s+(?:the\s+|today'?s\s+)?date|today'?s\s+date|which\s+day\s+is\s+today|what\s+day\s+is\s+it)\b", p):
                now_ist = _now_ist()
                return f"Today is {now_ist.strftime('%A, %B %d, %Y')}."

        # Delete / Clear Command History
        if re.search(r"\b(clear|delete|wipe|erase|remove)\b.*\b(all\s+)?(?:command\s+|chat\s+)?history\b", p):
            mode = "all" if re.search(r"\b(all|everything|clear|wipe)\b", p) else "last"
            msg = delete_command_history(mode)
            self.root.after(0, self._refresh_history_viewer)
            return msg

        # Standalone Timer, Stopwatch & Alarm Clock
        clock_reply = clock_widget.try_fast_path(prompt)
        if clock_reply:
            return clock_reply

        # Background Virtual Desktop (Desktop 2)
        bg_reply = background_desktop.try_fast_path(prompt)
        if bg_reply:
            return bg_reply

        # Direct MS Office & Gmail fast-paths
        if re.search(r"\bopen\s+(?:ms\s+|microsoft\s+)?word(?:\s+document)?\b", p):
            return open_application("winword")
        if re.search(r"\bopen\s+(?:ms\s+|microsoft\s+)?excel\b", p):
            return open_application("excel")
        if re.search(r"\bopen\s+(?:ms\s+|microsoft\s+)?powerpoint\b", p):
            return open_application("powerpnt")
        if re.search(r"\bopen\s+(?:my\s+)?(?:g?mail|inbox)\b", p):
            return open_website("gmail")

        # Open History Popup Window
        if re.search(r"\b(open|show|view)\s+(?:command\s+|chat\s+)?history\b", p):
            self.root.after(0, self._open_history_viewer)
            recent = _load_recent_history(limit=3)
            if not recent:
                return "Opened history window. No saved commands yet."
            last = recent[-1]
            return f"Opened history window. Last command was '{last['user']}'."

        # Repeat / Read Last Response
        if re.search(r"\b(what\s+did\s+you\s+(?:just\s+)?say|repeat\s+(?:that|last)|last\s+response)\b", p):
            recent = _load_recent_history(limit=1)
            if recent:
                return f"Last time you asked '{recent[-1]['user']}', and I replied: {recent[-1]['assistant']}"
            return "I haven't answered any saved commands yet."

        # 0. Take Screenshot
        if re.search(r"\b(take\s+(?:a\s+)?screenshot|take\s+screen\s*shot|capture\s+screen)\b", p):
            self.root.after(0, self.toast.withdraw)
            time.sleep(0.18)
            return take_screenshot()

        # 1. Screen Recording
        if re.search(r"\b(screen\s*record|record\s+(?:my\s+)?screen|stop\s+recording)\b", p):
            return toggle_screen_recording(p)

        # 2. Clear Clipboard
        if re.search(r"\b(clear|empty|wipe)\s+(?:the\s+)?clipboard\b", p):
            return clear_clipboard()

        # 3. Split Screen & Window Snapping (left / right / up / bottom)
        split_match = re.search(r"\bsplit\s+(?:screen\s+)?(?:between\s+|with\s+)?(.+?)\s+(?:and|&)\s+(.+)$", p)
        if split_match:
            return split_screen_windows(split_match.group(1).strip(), split_match.group(2).strip())

        snap_match = re.match(r"^(?:move|snap)\s+(?:(.+?)\s+)?(?:to\s+(?:the\s+)?)?(left|right|up|top|down|bottom)$", p)
        if snap_match:
            return snap_window(snap_match.group(2), (snap_match.group(1) or "").strip())

        # 4. List Currently Open Windows (VS Code, Chrome, etc.)
        if re.search(r"\b(what|which|list|show|tell|say)\b.*\bwindows?\b", p):
            return list_open_windows()

        # 5. Close All Open Windows
        if re.search(r"\bclose\s+all\s+(?:open\s+)?windows\b", p):
            return close_all_open_windows()

        # 6. Wi-Fi List & Connect
        if re.search(r"\b(check|list|show|scan)\s+(?:available\s+)?wi-?fi\b", p):
            return manage_wifi("list")
        wifi_conn = re.match(r"^(?:connect\s+to\s+(?:wi-?fi\s+)?|select\s+wi-?fi\s+)(.+)$", p)
        if wifi_conn:
            return manage_wifi("connect", wifi_conn.group(1))

        # 7. Check for Windows Updates
        if re.search(r"\b(check\s+(?:for\s+)?windows\s+updates?|windows\s+update)\b", p):
            return check_windows_updates()

        # 8. Screen Reading / Vision
        if re.search(r"\b(read|see|look at|explain|summarize|what'?s on|what is on)\b.*\b(screen|display|this page|error|window)\b", p) or p in ("read screen", "can you read screen", "read my screen"):
            return self._capture_and_read_screen(prompt)

        # 9. Media playback controls
        if re.search(r"\b(stop|pause|pasue)\b", p) and (len(p.split()) <= 2 or re.search(r"\b(song|music|video|youtube|playing|it)\b", p)):
            return control_media_playback("pause")
        if re.search(r"\b(resume|continue|unpause)\b", p):
            return control_media_playback("resume")
        if re.search(r"\b(next|skip)\b", p):
            return control_media_playback("next")
        if re.search(r"\b(previous|prev)\b.*\b(song|video|track)\b", p):
            return control_media_playback("previous")

        # 10. Offline System Health & Storage
        if re.search(r"\b(ram|memory|heat|temp|temperature|cpu|storage|disk|space|running apps|open apps|system status|health)\b", p):
            return get_system_health(p)

        # 11. Offline Power & User Controls
        if re.search(r"\b(shutdown|shut down|power off|restart|reboot|change user|switch user|sign out|lock laptop|lock screen)\b", p):
            return system_power_action(p)

        # 12. List currently open Chrome tabs
        if re.search(r"\b(what|which|list|show|tell|say)\b.*\btabs?\b", p):
            return list_browser_tabs("chrome")

        # 13. Offline Local File Browser
        file_match = re.match(r"^(?:open\s+file|find\s+file|find|search\s+file)\s+(.+)$", p)
        if file_match:
            return find_and_open_file(file_match.group(1))

        # 14. Window & browser tab controls
        win_match = re.match(r"^(minimise|minimize|collapse|hide|maximise|maximize|expand|restore|close|exit|quit)\s+(?:the\s+)?(.+)$", p)
        if win_match:
            return control_window(win_match.group(2).strip(), win_match.group(1))

        # Reopen / Undo closed browser tab
        if re.search(r"\b(undo|reopen|restore)\b.*\b(close|closed)?\s*tab\b", p):
            return press_keyboard_shortcut("ctrl+shift+t")

        # 15. New browser tab
        tab_match = re.match(r"^open\s+(?:a\s+)?new\s+tab(?:\s+in\s+(.+))?$", p)
        if tab_match:
            return open_new_browser_tab(tab_match.group(1) or "")

        # 16. Play directly in existing YouTube tab
        play_yt_match = re.match(r"^play\s+(.+?)(?:\s+(?:on|in)\s+youtube)?$", p)
        if play_yt_match and play_yt_match.group(1).strip() not in KNOWN_APPS:
            return play_on_youtube(play_yt_match.group(1))

        # 17. Open website, UWP app (Camera/Store), or desktop app (VS Code)
        open_match = re.match(r"^open\s+(?:the\s+)?(.+)$", p)
        if open_match and ":" not in p and "tab" not in p:
            target = open_match.group(1).strip()
            if target in KNOWN_SITES or ("." in target and " " not in target):
                return open_website(target)
            if target in KNOWN_APPS:
                return open_application(target)
            return find_and_open_file(target)

        # 18. Type text
        type_match = re.match(r"^type\s+(.+)$", prompt.strip(), re.IGNORECASE)
        if type_match:
            return type_text_on_screen(type_match.group(1))

        return None

    def _execute_prompt(self, prompt: str):
        if any(ord(ch) < 32 for ch in prompt) or "^" in prompt:
            return

        self.state = "active"
        self._notify(f"You: {prompt}", speak_aloud=False)

        direct_result = self._try_direct_fast_path(prompt)
        if direct_result:
            _append_history_entry(prompt, direct_result, source="fast_path")
            self._notify(direct_result, speak_aloud=True)
            return

        if not client:
            self._notify("No Gemini API key configured.", speak_aloud=True)
            return

        now = time.time()
        if now - self.last_interaction > 120:
            self.chat_history.clear()
        self.last_interaction = now

        try:
            response = None
            last_err = None
            for model_id in GEMINI_MODELS:
                try:
                    chat = client.chats.create(
                        model=model_id,
                        history=self.chat_history,
                        config=types.GenerateContentConfig(
                            system_instruction=_build_system_prompt(),
                            tools=ALL_TOOLS,
                        ),
                    )
                    response = chat.send_message(prompt)
                    self.chat_history = chat.get_history()[-8:]
                    break
                except Exception as m_err:
                    last_err = m_err
                    if "404" in str(m_err) or "NOT_FOUND" in str(m_err):
                        continue
                    raise

            if response is None and last_err:
                raise last_err
            if response and response.text:
                _append_history_entry(prompt, response.text, source="gemini")
                self._notify(response.text, speak_aloud=True)
        except Exception as e:
            err_msg = str(e)
            print(f"[GEMINI ERROR] {err_msg}")
            self.chat_history.clear()
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                self._notify("API rate limit hit. Wait 60s.", speak_aloud=True)
            elif "404" in err_msg or "NOT_FOUND" in err_msg:
                self._notify("Model name error. Check terminal.", speak_aloud=True)
            elif "401" in err_msg or "403" in err_msg or "API_KEY" in err_msg:
                self._notify("Invalid or expired Gemini API key.", speak_aloud=True)
            else:
                self._notify(f"Error: {err_msg[:90]}", speak_aloud=True)
        finally:
            if not self.is_speaking:
                self.state = "muted" if self.mic_muted else "listening"

    def _background_voice_listener(self):
        recognizer = sr.Recognizer()
        block_duration = 0.20
        block_size = int(SAMPLE_RATE * block_duration)
        pre_roll = deque(maxlen=4)

        while True:
            try:
                with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=block_size) as stream:
                    chunks = []
                    heard_speech = False
                    silent_blocks = 0
                    max_blocks = int(10.0 / block_duration)

                    while True:
                        if self.is_speaking or self.mic_muted or (time.time() - self.last_spoke_end < 1.0):
                            chunks.clear()
                            pre_roll.clear()
                            heard_speech = False
                            silent_blocks = 0
                            time.sleep(0.15)
                            continue

                        data, _ = stream.read(block_size)
                        boosted = np.clip(data.astype(np.float32) * MIC_GAIN, -32768, 32767).astype(np.int16)
                        rms = float(np.sqrt(np.mean(boosted.astype(np.float32) ** 2)))

                        if rms > RMS_THRESHOLD:
                            if not heard_speech:
                                heard_speech = True
                                chunks.extend(pre_roll)
                                pre_roll.clear()
                                self.state = "active"
                            silent_blocks = 0
                            chunks.append(boosted)
                        elif heard_speech:
                            chunks.append(boosted)
                            silent_blocks += 1
                            if silent_blocks >= 9 or len(chunks) >= max_blocks:
                                full_audio = np.concatenate(chunks, axis=0)
                                chunks.clear()
                                heard_speech = False
                                silent_blocks = 0
                                if not self.is_speaking and not self.mic_muted:
                                    self.state = "listening"
                                threading.Thread(
                                    target=self._transcribe_and_dispatch,
                                    args=(recognizer, full_audio),
                                    daemon=True,
                                ).start()
                        else:
                            pre_roll.append(boosted)
            except Exception as e:
                print(f"[MIC STREAM ERROR] {e}")
                time.sleep(0.5)

    def _transcribe_and_dispatch(self, recognizer: sr.Recognizer, full_audio: np.ndarray):
        """Transcribes captured audio in a separate thread so the mic never stops listening."""
        try:
            wav_buffer = io.BytesIO()
            with wave.open(wav_buffer, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(full_audio.tobytes())

            wav_buffer.seek(0)
            with sr.AudioFile(wav_buffer) as source:
                audio = recognizer.record(source)

            heard = recognizer.recognize_google(audio, language="en-IN").lower().strip()
            print(f"[HEARD] {heard}")

            if "welcome back" in heard or "systems online" in heard:
                return
            if self.last_spoken_text and len(heard) >= 6 and heard in self.last_spoken_text:
                return

            if time.time() < self.awaiting_followup_until and len(heard.split()) >= 1:
                self.awaiting_followup_until = 0.0
                self._execute_prompt(heard)
                return

            if time.time() < self.wake_armed_until and len(heard.split()) >= 1:
                self.wake_armed_until = 0.0
                for wake in WAKE_WORDS:
                    if heard.startswith(wake):
                        heard = heard[len(wake):].strip()
                if heard:
                    self._execute_prompt(heard)
                return

            for wake in WAKE_WORDS:
                if wake in heard:
                    command = heard.rsplit(wake, 1)[1].strip()
                    if command and len(command.split()) >= 1:
                        self._execute_prompt(command)
                    else:
                        self.wake_armed_until = time.time() + 6.0
                        self.state = "active"
                    break
        except sr.UnknownValueError:
            pass
        except Exception as e:
            print(f"[STT ERROR] {e}")

    def _quit_app(self):
        self.root.destroy()
        os._exit(0)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    CharanGlowingOrb().run()