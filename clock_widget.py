"""
clock_widget.py - Charan's Timer, Stopwatch and Alarm Clock subsystem.

* One dark-slate floating widget (#0F172A / #38BDF8) with Timer, Stopwatch and Alarm Clock tabs.
* Minimize (—) collapses it into a tiny always-on-top "pill" showing the live countdown /
  stopwatch time. Click the pill to expand it again. Closing (✕) while something is running
  also collapses to the pill so a running timer is never lost.
* Alarms persist in alarms.json (next to this file) and survive restarts.
* Everything works offline. Voice/text commands are handled by `try_fast_path()`;
  Gemini gets the four tool functions at the bottom (manage_timer, manage_stopwatch,
  manage_alarm, control_clock_widget).

Integration (done once, from ui_bar.py):
    import clock_widget
    clock_widget.init(root, speak_fn=speak, notify_fn=self._notify)
    reply = clock_widget.try_fast_path(prompt)      # returns None if not a clock command
"""

import json
import math
import os
import re
import threading
import time
import tkinter as tk
import uuid
from datetime import datetime, timedelta
from pathlib import Path

try:
    import winsound
except ImportError:  # non-Windows (only for testing)
    winsound = None

ALARMS_FILE = Path(__file__).resolve().parent / "alarms.json"

BG = "#0F172A"
PANEL = "#1E293B"
ACCENT = "#38BDF8"
TEXT = "#F8FAFC"
MUTED = "#94A3B8"
DANGER = "#EF4444"
OK = "#22C55E"
WARN = "#F59E0B"

SNOOZE_SECONDS = 5 * 60
RING_AUTOSTOP_MS = 2 * 60 * 1000
ALARM_GRACE = timedelta(minutes=10)  # still ring if the PC was asleep at the exact minute


# --------------------------------------------------------------------------------------
# Parsing helpers (pure functions - easy to test, no Tk needed)
# --------------------------------------------------------------------------------------
_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}


def _normalize_numbers(text: str) -> str:
    """'twenty five minutes' -> '25 minutes', 'six thirty' -> '6 30'."""
    words = text.split()
    out, i = [], 0
    while i < len(words):
        w = words[i]
        if w in _TENS:
            val = _TENS[w]
            if i + 1 < len(words) and words[i + 1] in _UNITS and 1 <= _UNITS[words[i + 1]] <= 9:
                val += _UNITS[words[i + 1]]
                i += 1
            out.append(str(val))
        elif w in _UNITS:
            out.append(str(_UNITS[w]))
        else:
            out.append(w)
        i += 1
    return " ".join(out)


def fmt_hms(total_seconds: float) -> str:
    s = max(0, int(total_seconds))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def fmt_stopwatch(elapsed: float) -> str:
    e = max(0.0, elapsed)
    cs = int(e * 100) % 100
    secs = int(e)
    if secs >= 3600:
        return f"{secs // 3600}:{(secs % 3600) // 60:02d}:{secs % 60:02d}.{cs:02d}"
    return f"{secs // 60:02d}:{secs % 60:02d}.{cs:02d}"


def fmt_time12(hour: int, minute: int) -> str:
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def say_duration(seconds: float) -> str:
    s = int(round(seconds))
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    parts = []
    if h:
        parts.append(f"{h} hour{'s' if h != 1 else ''}")
    if m:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    if sec or not parts:
        parts.append(f"{sec} second{'s' if sec != 1 else ''}")
    return " ".join(parts)


def parse_duration(text: str):
    """'10 minutes', '1 hour 30 minutes', 'half an hour', '90 sec', '01:30:00' -> seconds (int) or None."""
    t = _normalize_numbers(text.lower())
    t = re.sub(r"\bminuites?\b", "minutes", t)  # common speech-to-text misspelling
    t = re.sub(r"\bhalf an? hour\b", "30 minutes", t)
    t = re.sub(r"\ban? hour and a half\b", "90 minutes", t)
    t = re.sub(
        r"\b(\d+(?:\.\d+)?) and a half (hours?|hrs?|minutes?|mins?)\b",
        lambda m: f"{float(m.group(1)) + 0.5} {m.group(2)}", t)
    t = re.sub(r"\ban?\s+(?=(?:hours?|hrs?|minutes?|mins?|seconds?|secs?)\b)", "1 ", t)

    total, found = 0.0, False
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", t):
        n, u = float(m.group(1)), m.group(2)[0]
        total += n * (3600 if u == "h" else 60 if u == "m" else 1)
        found = True
    if found:
        return int(round(total)) if total > 0 else None

    m = re.search(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b", t)
    if m:
        a, b, c = int(m.group(1)), int(m.group(2)), m.group(3)
        secs = a * 3600 + b * 60 + int(c) if c is not None else a * 60 + b
        return secs if secs > 0 else None
    return None


def parse_hms_entry(text: str):
    """Timer entry box: 'HH:MM:SS', 'MM:SS' or just minutes -> seconds, or None."""
    parts = text.strip().split(":")
    if not parts or any(not p.strip().isdigit() for p in parts) or len(parts) > 3:
        return None
    nums = [int(p) for p in parts]
    if len(nums) == 3:
        secs = nums[0] * 3600 + nums[1] * 60 + nums[2]
    elif len(nums) == 2:
        secs = nums[0] * 60 + nums[1]
    else:
        secs = nums[0] * 60
    return secs if secs > 0 else None


def parse_clock_time(text: str):
    """
    Extracts a time of day. Returns (hour, minute, definite, matched_text) or None.
    `definite` is False when AM/PM was not given and the hour is 1-12 (ambiguous).
    """
    t = _normalize_numbers(text.lower())
    t = re.sub(r"\b([ap])\.?\s?m\.?(?=\W|$)", r"\1m", t)
    t = t.replace("o'clock", "").replace("oclock", "")

    if re.search(r"\bmidnight\b", t):
        return 0, 0, True, "midnight"
    if re.search(r"\bnoon\b", t):
        return 12, 0, True, "noon"

    m = re.search(r"\bhalf past (\d{1,2})\b", t)
    if m:
        h = int(m.group(1))
        return (h % 24, 30, h > 12, m.group(0)) if 0 <= h <= 23 else None
    m = re.search(r"\bquarter past (\d{1,2})\b", t)
    if m:
        h = int(m.group(1))
        return (h % 24, 15, h > 12, m.group(0)) if 0 <= h <= 23 else None
    m = re.search(r"\bquarter to (\d{1,2})\b", t)
    if m:
        h = int(m.group(1))
        return ((h - 1) % 24, 45, h > 12, m.group(0)) if 1 <= h <= 23 else None

    hour = minute = meridiem = matched = None
    m = re.search(r"\b(\d{1,2})(?:\s*[:.]\s*|\s+)(\d{2})\s*(am|pm)?\b", t)
    if m:
        hour, minute, meridiem, matched = int(m.group(1)), int(m.group(2)), m.group(3), m.group(0)
    else:
        m = re.search(r"\b(\d{1,2})\s*(am|pm)\b", t)
        if m:
            hour, minute, meridiem, matched = int(m.group(1)), 0, m.group(2), m.group(0)
        else:
            m = re.search(r"\b(?:at|for)\s+(\d{1,2})\b(?!\s*(?:minutes?|mins?|hours?|hrs?|seconds?|secs?|alarms?))", t)
            if m:
                hour, minute, matched = int(m.group(1)), 0, m.group(0)
    if hour is None or minute > 59:
        return None

    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
        return hour, minute, True, matched
    if hour > 23:
        return None
    return hour, minute, (hour > 12 or hour == 0), matched


def resolve_alarm_time(hour: int, minute: int, definite: bool, now: datetime = None):
    """If AM/PM is unknown, pick whichever occurrence comes next."""
    now = now or datetime.now()
    if definite:
        return hour, minute
    cands = sorted({hour % 12, hour % 12 + 12})
    best, best_delta = cands[0], None
    for h in cands:
        sched = now.replace(hour=h, minute=minute, second=0, microsecond=0)
        if sched <= now:
            sched += timedelta(days=1)
        delta = sched - now
        if best_delta is None or delta < best_delta:
            best, best_delta = h, delta
    return best, minute


# --------------------------------------------------------------------------------------
# Manager (all Tk work happens on the Tk main thread)
# --------------------------------------------------------------------------------------
class ClockManager:
    def __init__(self, root, speak_fn=None, notify_fn=None):
        self.root = root
        self.speak_fn = speak_fn
        self.notify_fn = notify_fn
        self.screen_w = root.winfo_screenwidth()
        self.screen_h = root.winfo_screenheight()

        # timer
        self.timer_total = 600
        self.timer_remaining = 600.0
        self.timer_end = 0.0
        self.timer_state = "idle"  # idle | running | paused | finished

        # stopwatch
        self.sw_running = False
        self.sw_accum = 0.0
        self.sw_start = 0.0
        self.laps = []  # (lap_seconds, total_seconds)

        # alarms
        self.alarms = []
        self.snoozes = []
        self._last_alarm_check = 0

        # ringing
        self.ringing = None
        self._ring_stop = None
        self.ring_win = None
        self._ring_timeout_id = None

        self.mode = "hidden"  # hidden | full | pill
        self.active_tab = "timer"
        self._pill_last_text = ""
        self._pill_drag = (0, 0, 0, 0, False)

        self._load_alarms()
        self._build_window()
        self._build_pill()
        self._tick()

    # ------------------------------------------------------------------ thread bridge
    def _call(self, fn, *args, **kwargs):
        """Run fn on the Tk main thread and return its result (safe to call from any thread)."""
        if threading.current_thread() is threading.main_thread():
            return fn(*args, **kwargs)
        box, done = {}, threading.Event()

        def run():
            try:
                box["v"] = fn(*args, **kwargs)
            except Exception as e:  # never let the UI thread die
                box["v"] = f"Clock error: {e}"
            finally:
                done.set()

        self.root.after(0, run)
        done.wait(3.0)
        return box.get("v", "The clock is busy, please try again.")

    def execute(self, domain: str, action: str, **kw) -> str:
        return self._call(self._execute, domain, action, kw)

    def is_ringing(self) -> bool:
        return self.ringing is not None

    # ------------------------------------------------------------------ persistence
    def _load_alarms(self):
        try:
            data = json.loads(ALARMS_FILE.read_text(encoding="utf-8"))
            for a in data.get("alarms", []):
                self.alarms.append({
                    "id": str(a.get("id") or uuid.uuid4().hex[:8]),
                    "hour": int(a["hour"]) % 24,
                    "minute": int(a["minute"]) % 60,
                    "label": str(a.get("label", "")),
                    "enabled": bool(a.get("enabled", True)),
                    "repeat": bool(a.get("repeat", False)),
                    "last_fired": str(a.get("last_fired", "")),
                })
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[CLOCK] could not read alarms.json: {e}")
        self.alarms.sort(key=lambda a: (a["hour"], a["minute"]))

    def _save_alarms(self):
        try:
            tmp = ALARMS_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"alarms": self.alarms}, indent=2), encoding="utf-8")
            os.replace(tmp, ALARMS_FILE)
        except Exception as e:
            print(f"[CLOCK] could not save alarms.json: {e}")

    # ------------------------------------------------------------------ window construction
    def _btn(self, parent, text, cmd, bg=PANEL, fg=TEXT, padx=12):
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, activebackground=ACCENT,
                         activeforeground=BG, relief="flat", bd=0, font=("Segoe UI", 9, "bold"),
                         padx=padx, pady=5, cursor="hand2")

    def _build_window(self):
        self.win_w, self.win_h = 360, 470
        self.win = tk.Toplevel(self.root)
        self.win.title("Charan Clock")
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=BG, highlightbackground=ACCENT, highlightthickness=1)
        x = max(20, self.screen_w - self.win_w - 540)
        y = max(20, self.screen_h - self.win_h - 140)
        self.win.geometry(f"{self.win_w}x{self.win_h}+{x}+{y}")

        # header (drag handle)
        header = tk.Frame(self.win, bg=PANEL, padx=10, pady=6)
        header.pack(fill="x")
        title = tk.Label(header, text="Charan Clock", bg=PANEL, fg=ACCENT, font=("Segoe UI", 10, "bold"))
        title.pack(side="left")
        close = tk.Label(header, text="✕", bg=PANEL, fg=MUTED, font=("Segoe UI", 10, "bold"), cursor="hand2", padx=6)
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self._close_clicked())
        mini = tk.Label(header, text="—", bg=PANEL, fg=MUTED, font=("Segoe UI", 10, "bold"), cursor="hand2", padx=6)
        mini.pack(side="right")
        mini.bind("<Button-1>", lambda e: self._minimize())
        for w in (header, title):
            w.bind("<ButtonPress-1>", self._win_press)
            w.bind("<B1-Motion>", self._win_drag)

        # tab bar
        bar = tk.Frame(self.win, bg=PANEL)
        bar.pack(fill="x")
        self.tab_labels, self.tab_frames = {}, {}
        for key, text in (("timer", "Timer"), ("stopwatch", "Stopwatch"), ("alarm", "Alarm Clock")):
            lbl = tk.Label(bar, text=text, bg=PANEL, fg=MUTED, font=("Segoe UI", 9, "bold"),
                           padx=14, pady=7, cursor="hand2")
            lbl.pack(side="left", expand=True, fill="x")
            lbl.bind("<Button-1>", lambda e, k=key: self._select_tab(k))
            self.tab_labels[key] = lbl

        self.content = tk.Frame(self.win, bg=BG)
        self.content.pack(fill="both", expand=True)

        self._build_timer_tab()
        self._build_stopwatch_tab()
        self._build_alarm_tab()
        self._select_tab("timer")
        self.win.withdraw()

    def _win_press(self, e):
        self._win_off = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

    def _win_drag(self, e):
        ox, oy = getattr(self, "_win_off", (0, 0))
        self.win.geometry(f"+{e.x_root - ox}+{e.y_root - oy}")

    def _select_tab(self, key):
        self.active_tab = key
        for k, lbl in self.tab_labels.items():
            lbl.config(bg=BG if k == key else PANEL, fg=ACCENT if k == key else MUTED)
        for k, frame in self.tab_frames.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

    # ---- timer tab
    def _build_timer_tab(self):
        f = tk.Frame(self.content, bg=BG, padx=16, pady=14)
        self.tab_frames["timer"] = f

        self.timer_label = tk.Label(f, text="00:10:00", bg=BG, fg=TEXT, font=("Consolas", 44, "bold"))
        self.timer_label.pack(pady=(10, 6))
        self.timer_msg = tk.Label(f, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.timer_msg.pack()

        presets = tk.Frame(f, bg=BG)
        presets.pack(pady=12)
        for text, secs in (("1m", 60), ("5m", 300), ("10m", 600), ("25m", 1500)):
            self._btn(presets, text, lambda s=secs: self.timer_set(s), padx=14).pack(side="left", padx=4)

        entry_row = tk.Frame(f, bg=BG)
        entry_row.pack(pady=6)
        tk.Label(entry_row, text="Custom (HH:MM:SS)", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        self.timer_var = tk.StringVar(value="00:10:00")
        self.timer_entry = tk.Entry(entry_row, textvariable=self.timer_var, width=9, justify="center",
                                    bg=PANEL, fg=TEXT, insertbackground=ACCENT, relief="flat",
                                    font=("Consolas", 13))
        self.timer_entry.pack(side="left")
        self.timer_entry.bind("<Button-1>", lambda e: self.timer_entry.focus_force())
        self.timer_entry.bind("<KeyRelease>", self._on_timer_entry)
        self.timer_entry.bind("<Return>", lambda e: self._ui_timer_toggle())

        ctrl = tk.Frame(f, bg=BG)
        ctrl.pack(pady=18)
        self.timer_btn = self._btn(ctrl, "Start", self._ui_timer_toggle, bg=ACCENT, fg=BG, padx=26)
        self.timer_btn.pack(side="left", padx=6)
        self._btn(ctrl, "Reset", self.timer_reset, padx=22).pack(side="left", padx=6)

    def _on_timer_entry(self, event=None):
        if self.timer_state in ("idle", "finished"):
            secs = parse_hms_entry(self.timer_var.get())
            if secs:
                self.timer_total, self.timer_remaining = secs, float(secs)
                self.timer_state = "idle"
                self._refresh_timer()

    def _ui_timer_toggle(self):
        if self.timer_state == "running":
            self.timer_pause()
        elif self.timer_state == "paused":
            self.timer_resume()
        else:
            secs = parse_hms_entry(self.timer_var.get())
            if not secs:
                self.timer_msg.config(text="Enter a time like 00:05:00", fg=WARN)
                return
            self.timer_set(secs)

    # ---- stopwatch tab
    def _build_stopwatch_tab(self):
        f = tk.Frame(self.content, bg=BG, padx=16, pady=14)
        self.tab_frames["stopwatch"] = f
        self.sw_label = tk.Label(f, text="00:00.00", bg=BG, fg=TEXT, font=("Consolas", 44, "bold"))
        self.sw_label.pack(pady=(10, 12))

        ctrl = tk.Frame(f, bg=BG)
        ctrl.pack(pady=4)
        self.sw_btn = self._btn(ctrl, "Start", self._ui_sw_toggle, bg=ACCENT, fg=BG, padx=22)
        self.sw_btn.pack(side="left", padx=5)
        self._btn(ctrl, "Lap", self.sw_lap, padx=20).pack(side="left", padx=5)
        self._btn(ctrl, "Reset", self.sw_reset, padx=18).pack(side="left", padx=5)

        box = tk.Frame(f, bg=BG)
        box.pack(fill="both", expand=True, pady=(14, 0))
        scroll = tk.Scrollbar(box)
        scroll.pack(side="right", fill="y")
        self.lap_list = tk.Listbox(box, bg="#090D16", fg="#E2E8F0", selectbackground=PANEL, relief="flat",
                                   highlightthickness=0, font=("Consolas", 10), height=8,
                                   yscrollcommand=scroll.set, activestyle="none")
        self.lap_list.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.lap_list.yview)

    def _ui_sw_toggle(self):
        self.sw_stop() if self.sw_running else self.sw_start_()

    # ---- alarm tab
    def _build_alarm_tab(self):
        f = tk.Frame(self.content, bg=BG, padx=14, pady=10)
        self.tab_frames["alarm"] = f

        row1 = tk.Frame(f, bg=BG)
        row1.pack(fill="x", pady=(2, 4))
        now = datetime.now()
        self.al_24h = tk.BooleanVar(value=False)
        self.al_ampm = tk.StringVar(value="AM" if now.hour < 12 else "PM")
        spin_kw = dict(bg=PANEL, fg=TEXT, buttonbackground=PANEL, insertbackground=ACCENT, relief="flat",
                       font=("Consolas", 15, "bold"), width=3, justify="center", wrap=True)
        self.al_hour = tk.Spinbox(row1, from_=1, to=12, format="%02.0f", **spin_kw)
        self.al_hour.pack(side="left")
        tk.Label(row1, text=":", bg=BG, fg=TEXT, font=("Consolas", 15, "bold")).pack(side="left", padx=2)
        self.al_min = tk.Spinbox(row1, from_=0, to=59, format="%02.0f", **spin_kw)
        self.al_min.pack(side="left")
        for sp in (self.al_hour, self.al_min):
            sp.bind("<Button-1>", lambda e, w=sp: w.focus_force())
        self.al_ampm_btn = tk.OptionMenu(row1, self.al_ampm, "AM", "PM")
        self.al_ampm_btn.config(bg=PANEL, fg=TEXT, activebackground=ACCENT, activeforeground=BG, relief="flat",
                                highlightthickness=0, font=("Segoe UI", 9, "bold"), width=3)
        self.al_ampm_btn["menu"].config(bg=PANEL, fg=TEXT)
        self.al_ampm_btn.pack(side="left", padx=(8, 4))
        tk.Checkbutton(row1, text="24h", variable=self.al_24h, command=self._apply_alarm_format, bg=BG, fg=MUTED,
                       selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
                       font=("Segoe UI", 9)).pack(side="left", padx=4)

        row2 = tk.Frame(f, bg=BG)
        row2.pack(fill="x", pady=4)
        tk.Label(row2, text="Label", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self.al_label = tk.Entry(row2, bg=PANEL, fg=TEXT, insertbackground=ACCENT, relief="flat",
                                 font=("Segoe UI", 10), width=14)
        self.al_label.pack(side="left", padx=(0, 6))
        self.al_label.bind("<Button-1>", lambda e: self.al_label.focus_force())
        self.al_repeat = tk.BooleanVar(value=False)
        tk.Checkbutton(row2, text="Daily", variable=self.al_repeat, bg=BG, fg=MUTED, selectcolor=PANEL,
                       activebackground=BG, activeforeground=TEXT, font=("Segoe UI", 9)).pack(side="left")
        self._btn(row2, "Add", self._ui_add_alarm, bg=ACCENT, fg=BG, padx=14).pack(side="right")

        self.al_status = tk.Label(f, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.al_status.pack(fill="x")

        holder = tk.Frame(f, bg="#090D16")
        holder.pack(fill="both", expand=True, pady=(6, 0))
        self.al_canvas = tk.Canvas(holder, bg="#090D16", highlightthickness=0)
        scroll = tk.Scrollbar(holder, command=self.al_canvas.yview)
        self.al_canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.al_canvas.pack(side="left", fill="both", expand=True)
        self.al_list = tk.Frame(self.al_canvas, bg="#090D16")
        self.al_canvas_win = self.al_canvas.create_window((0, 0), window=self.al_list, anchor="nw")
        self.al_list.bind("<Configure>", lambda e: self.al_canvas.configure(scrollregion=self.al_canvas.bbox("all")))
        self.al_canvas.bind("<Configure>", lambda e: self.al_canvas.itemconfig(self.al_canvas_win, width=e.width))
        self.al_canvas.bind("<MouseWheel>", lambda e: self.al_canvas.yview_scroll(int(-e.delta / 120), "units"))

        self._set_spin(self.al_hour, now.hour % 12 or 12)
        self._set_spin(self.al_min, now.minute)
        self._render_alarms()

    @staticmethod
    def _set_spin(spin, value):
        spin.delete(0, "end")
        spin.insert(0, f"{int(value):02d}")

    def _apply_alarm_format(self):
        if self.al_24h.get():
            self.al_hour.config(from_=0, to=23)
            h = int(self.al_hour.get() or 0) % 12 + (12 if self.al_ampm.get() == "PM" else 0)
            self._set_spin(self.al_hour, h)
            self.al_ampm_btn.pack_forget()
        else:
            h24 = int(self.al_hour.get() or 0) % 24
            self.al_hour.config(from_=1, to=12)
            self.al_ampm.set("AM" if h24 < 12 else "PM")
            self._set_spin(self.al_hour, h24 % 12 or 12)
            self.al_ampm_btn.pack(side="left", padx=(8, 4), after=self.al_min)

    def _ui_add_alarm(self):
        try:
            h = int(self.al_hour.get())
            m = int(self.al_min.get())
        except ValueError:
            self.al_status.config(text="Enter a valid time.", fg=WARN)
            return
        if self.al_24h.get():
            valid = 0 <= h <= 23
        else:
            valid = 1 <= h <= 12
            h = h % 12 + (12 if self.al_ampm.get() == "PM" else 0)
        if not valid or not 0 <= m <= 59:
            self.al_status.config(text="That time is not valid.", fg=WARN)
            return
        msg = self.alarm_add(h, m, self.al_label.get().strip(), self.al_repeat.get())
        self.al_status.config(text=msg, fg=OK)
        self.al_label.delete(0, "end")

    def _render_alarms(self):
        for child in self.al_list.winfo_children():
            child.destroy()
        if not self.alarms:
            tk.Label(self.al_list, text="No alarms yet", bg="#090D16", fg=MUTED,
                     font=("Segoe UI", 9), pady=14).pack()
            return
        for a in self.alarms:
            row = tk.Frame(self.al_list, bg="#090D16", pady=4, padx=8)
            row.pack(fill="x")
            on = a["enabled"]
            tk.Label(row, text=fmt_time12(a["hour"], a["minute"]), bg="#090D16", fg=TEXT if on else MUTED,
                     font=("Consolas", 15, "bold")).pack(side="left")
            sub = (a["label"] or "Alarm") + ("  ·  Daily" if a["repeat"] else "")
            tk.Label(row, text=sub, bg="#090D16", fg=MUTED, font=("Segoe UI", 8), padx=8).pack(side="left")
            d = tk.Label(row, text="✕", bg="#090D16", fg=DANGER, font=("Segoe UI", 10, "bold"), cursor="hand2", padx=4)
            d.pack(side="right")
            d.bind("<Button-1>", lambda e, i=a["id"]: self._delete_alarm_id(i))
            t = tk.Label(row, text="ON" if on else "OFF", bg=OK if on else PANEL, fg=BG if on else MUTED,
                         font=("Segoe UI", 8, "bold"), padx=7, pady=1, cursor="hand2")
            t.pack(side="right", padx=6)
            t.bind("<Button-1>", lambda e, i=a["id"]: self._toggle_alarm_id(i))

    # ---- pill
    def _build_pill(self):
        self.pill = tk.Toplevel(self.root)
        self.pill.overrideredirect(True)
        self.pill.attributes("-topmost", True)
        self.pill.configure(bg=BG, highlightbackground=ACCENT, highlightthickness=1)
        self.pill_label = tk.Label(self.pill, text="", bg=BG, fg=ACCENT, font=("Consolas", 12, "bold"),
                                   padx=12, pady=4, cursor="hand2")
        self.pill_label.pack()
        self.pill_x = max(10, (self.screen_w - 190) // 2)
        self.pill_y = 10
        self.pill.geometry(f"+{self.pill_x}+{self.pill_y}")
        self.pill_label.bind("<ButtonPress-1>", self._pill_press)
        self.pill_label.bind("<B1-Motion>", self._pill_motion)
        self.pill_label.bind("<ButtonRelease-1>", self._pill_release)
        self.pill.withdraw()

    def _pill_press(self, e):
        self._pill_drag = (e.x_root, e.y_root, self.pill.winfo_x(), self.pill.winfo_y(), False)

    def _pill_motion(self, e):
        sx, sy, ox, oy, moved = self._pill_drag
        dx, dy = e.x_root - sx, e.y_root - sy
        if moved or abs(dx) + abs(dy) > 5:
            self.pill_x, self.pill_y = ox + dx, oy + dy
            self.pill.geometry(f"+{self.pill_x}+{self.pill_y}")
            self._pill_drag = (sx, sy, ox, oy, True)

    def _pill_release(self, e):
        if not self._pill_drag[4]:
            self._show_full()

    def _pill_text(self) -> str:
        parts = []
        if self.timer_state in ("running", "paused"):
            parts.append(("⏳ " if self.timer_state == "running" else "⏸ ") + fmt_hms(math.ceil(self.timer_remaining)))
        if self.sw_running or self.sw_accum > 0:
            e = self._sw_elapsed()
            parts.append(f"⏱ {int(e) // 60:02d}:{int(e) % 60:02d}.{int(e * 10) % 10}")
        if not parts:
            nxt = self._next_alarm()
            if nxt:
                parts.append("⏰ " + fmt_time12(nxt[0].hour, nxt[0].minute))
            else:
                parts.append(datetime.now().strftime("%H:%M"))
        return "  ·  ".join(parts)

    # ------------------------------------------------------------------ window state
    def _anything_active(self) -> bool:
        return self.timer_state in ("running", "paused") or self.sw_running or self.sw_accum > 0

    def _show_full(self, tab=None):
        if tab:
            self._select_tab(tab)
        self.pill.withdraw()
        self.win.deiconify()
        self.win.lift()
        self.mode = "full"

    def _minimize(self):
        self.win.withdraw()
        self._pill_last_text = ""
        self.pill.deiconify()
        self.pill.lift()
        self.mode = "pill"

    def _hide_all(self):
        self.win.withdraw()
        self.pill.withdraw()
        self.mode = "hidden"

    def _close_clicked(self):
        if self._anything_active():
            self._minimize()
        else:
            self._hide_all()

    def _reveal_for(self, tab):
        """Spec: setting a timer / starting a stopwatch opens (or updates) its tab."""
        if self.mode == "pill":
            self._select_tab(tab)
        else:
            self._show_full(tab)

    # ------------------------------------------------------------------ timer logic
    def _refresh_timer(self):
        shown = math.ceil(self.timer_remaining) if self.timer_state == "running" else int(round(self.timer_remaining))
        self.timer_label.config(text=fmt_hms(shown),
                                fg=DANGER if self.timer_state == "finished" else (ACCENT if self.timer_state == "running" else TEXT))
        self.timer_btn.config(text={"running": "Pause", "paused": "Resume"}.get(self.timer_state, "Start"))
        self.timer_msg.config(text={"running": "Counting down...", "paused": "Paused",
                                    "finished": "Time's up!"}.get(self.timer_state, ""), fg=MUTED)

    def timer_set(self, seconds):
        seconds = int(max(1, seconds))
        self.timer_total, self.timer_remaining = seconds, float(seconds)
        self.timer_end = time.monotonic() + seconds
        self.timer_state = "running"
        self.timer_var.set(fmt_hms(seconds))
        self._refresh_timer()

    def timer_pause(self):
        if self.timer_state == "running":
            self.timer_remaining = max(0.0, self.timer_end - time.monotonic())
            self.timer_state = "paused"
            self._refresh_timer()

    def timer_resume(self):
        if self.timer_state == "paused":
            self.timer_end = time.monotonic() + self.timer_remaining
            self.timer_state = "running"
            self._refresh_timer()

    def timer_reset(self):
        self.timer_state = "idle"
        self.timer_remaining = float(self.timer_total)
        if self.ringing and self.ringing["kind"] == "timer":
            self._stop_ring()
        self._refresh_timer()

    def timer_cancel(self):
        self.timer_state = "idle"
        self.timer_remaining = float(self.timer_total)
        self._refresh_timer()

    # ------------------------------------------------------------------ stopwatch logic
    def _sw_elapsed(self) -> float:
        return self.sw_accum + (time.monotonic() - self.sw_start if self.sw_running else 0.0)

    def sw_start_(self):
        if not self.sw_running:
            self.sw_start = time.monotonic()
            self.sw_running = True
            self.sw_btn.config(text="Stop")

    def sw_stop(self):
        if self.sw_running:
            self.sw_accum += time.monotonic() - self.sw_start
            self.sw_running = False
            self.sw_btn.config(text="Start")
            self.sw_label.config(text=fmt_stopwatch(self.sw_accum))

    def sw_lap(self):
        if not self.sw_running:
            return None
        total = self._sw_elapsed()
        prev = self.laps[-1][1] if self.laps else 0.0
        self.laps.append((total - prev, total))
        n = len(self.laps)
        self.lap_list.insert(0, f"Lap {n:<3} {fmt_stopwatch(total - prev)}   {fmt_stopwatch(total)}")
        return n, total - prev, total

    def sw_reset(self):
        self.sw_running = False
        self.sw_accum = 0.0
        self.laps.clear()
        self.lap_list.delete(0, "end")
        self.sw_btn.config(text="Start")
        self.sw_label.config(text=fmt_stopwatch(0))

    # ------------------------------------------------------------------ alarm logic
    @staticmethod
    def _sched_today(alarm, now):
        return now.replace(hour=alarm["hour"], minute=alarm["minute"], second=0, microsecond=0)

    def _arm(self, alarm):
        """Mark today's occurrence as 'already handled' if its time has passed, so it can't ring instantly."""
        now = datetime.now()
        sched = self._sched_today(alarm, now)
        alarm["last_fired"] = sched.strftime("%Y-%m-%d %H:%M") if sched <= now else ""

    def alarm_add(self, hour, minute, label="", repeat=False) -> str:
        alarm = {"id": uuid.uuid4().hex[:8], "hour": int(hour) % 24, "minute": int(minute) % 60,
                 "label": label.strip(), "enabled": True, "repeat": bool(repeat), "last_fired": ""}
        self._arm(alarm)
        self.alarms.append(alarm)
        self.alarms.sort(key=lambda a: (a["hour"], a["minute"]))
        self._save_alarms()
        self._render_alarms()
        now = datetime.now()
        sched = self._sched_today(alarm, now)
        when = "today" if sched > now else "tomorrow"
        t = fmt_time12(alarm["hour"], alarm["minute"])
        tag = f" ({alarm['label']})" if alarm["label"] else ""
        if alarm["repeat"]:
            return f"Daily alarm set for {t}{tag}."
        return f"Alarm set for {t} {when}{tag}."

    def _find_alarms(self, hour=None, minute=None):
        return [a for a in self.alarms if (hour is None or (a["hour"] == hour and a["minute"] == minute))]

    def _delete_alarm_id(self, alarm_id):
        self.alarms = [a for a in self.alarms if a["id"] != alarm_id]
        self._save_alarms()
        self._render_alarms()

    def _toggle_alarm_id(self, alarm_id):
        for a in self.alarms:
            if a["id"] == alarm_id:
                a["enabled"] = not a["enabled"]
                if a["enabled"]:
                    self._arm(a)
        self._save_alarms()
        self._render_alarms()

    def _next_alarm(self):
        now = datetime.now()
        best = None
        for a in self.alarms:
            if not a["enabled"]:
                continue
            sched = self._sched_today(a, now)
            if sched <= now:
                sched += timedelta(days=1)
            if best is None or sched < best[0]:
                best = (sched, a)
        for s in self.snoozes:
            at = datetime.fromtimestamp(s["at"])
            if best is None or at < best[0]:
                best = (at, {"hour": at.hour, "minute": at.minute, "label": s["label"]})
        return best

    def _check_alarms(self):
        now = datetime.now()
        changed = False
        for a in self.alarms:
            if not a["enabled"]:
                continue
            sched = self._sched_today(a, now)
            key = sched.strftime("%Y-%m-%d %H:%M")
            if sched <= now < sched + ALARM_GRACE and a["last_fired"] != key:
                a["last_fired"] = key
                if not a["repeat"]:
                    a["enabled"] = False
                changed = True
                self._ring_alarm(a["label"], fmt_time12(a["hour"], a["minute"]))
        due = [s for s in self.snoozes if s["at"] <= time.time()]
        for s in due:
            self.snoozes.remove(s)
            self._ring_alarm(s["label"], fmt_time12(datetime.now().hour, datetime.now().minute))
        if changed:
            self._save_alarms()
            self._render_alarms()

    # ------------------------------------------------------------------ ringing
    def _ring_alarm(self, label, time_text):
        spoken = f"Wake up, Charan! It's {time_text}." + (f" {label}." if label else "")
        self._start_ring("alarm", "⏰  Alarm", f"{time_text}" + (f"  -  {label}" if label else ""), spoken, label)

    def _ring_timer(self):
        self._start_ring("timer", "⏳  Timer finished", f"{say_duration(self.timer_total)} are up", "Time's up, Charan!")

    def _start_ring(self, kind, title, message, spoken, label=""):
        if self.ringing:
            self._stop_ring()
        self.ringing = {"kind": kind, "label": label}
        self._ring_stop = threading.Event()
        self._show_ring_popup(kind, title, message)
        try:
            if self.notify_fn:
                self.notify_fn(spoken, True)
            elif self.speak_fn:
                threading.Thread(target=self.speak_fn, args=(spoken,), daemon=True).start()
        except Exception:
            pass
        threading.Thread(target=self._ring_loop, args=(self._ring_stop,), daemon=True).start()
        self._ring_timeout_id = self.root.after(RING_AUTOSTOP_MS, self._stop_ring)

    def _ring_loop(self, stop: threading.Event):
        if stop.wait(2.2):  # let the spoken announcement finish first
            return
        while not stop.is_set():
            for freq, dur in ((880, 150), (1175, 150), (1568, 260)):
                if stop.is_set():
                    return
                self._beep(freq, dur)
            stop.wait(0.8)

    @staticmethod
    def _beep(freq, dur):
        try:
            if winsound:
                winsound.Beep(freq, dur)
            else:
                time.sleep(dur / 1000)
        except Exception:
            try:
                if winsound:
                    winsound.MessageBeep()
            except Exception:
                time.sleep(dur / 1000)

    def _show_ring_popup(self, kind, title, message):
        w, h = 340, 175
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=BG, highlightbackground=WARN, highlightthickness=2)
        win.geometry(f"{w}x{h}+{(self.screen_w - w) // 2}+{max(40, self.screen_h // 4)}")
        tk.Label(win, text=title, bg=BG, fg=WARN, font=("Segoe UI", 15, "bold")).pack(pady=(18, 4))
        tk.Label(win, text=message, bg=BG, fg=TEXT, font=("Segoe UI", 11), wraplength=300).pack()
        row = tk.Frame(win, bg=BG)
        row.pack(pady=18)
        if kind == "alarm":
            self._btn(row, "Snooze (5 min)", self.snooze, bg=PANEL, padx=14).pack(side="left", padx=6)
        else:
            self._btn(row, "Restart", self._restart_timer_from_ring, bg=PANEL, padx=18).pack(side="left", padx=6)
        self._btn(row, "Dismiss", self._stop_ring, bg=ACCENT, fg=BG, padx=20).pack(side="left", padx=6)
        self.ring_win = win
        win.lift()

    def _restart_timer_from_ring(self):
        self._stop_ring()
        self.timer_set(self.timer_total)

    def _stop_ring(self):
        if self._ring_timeout_id:
            try:
                self.root.after_cancel(self._ring_timeout_id)
            except Exception:
                pass
            self._ring_timeout_id = None
        if self._ring_stop:
            self._ring_stop.set()
            self._ring_stop = None
        if self.ring_win:
            try:
                self.ring_win.destroy()
            except Exception:
                pass
            self.ring_win = None
        was = self.ringing
        self.ringing = None
        if was and was["kind"] == "timer" and self.timer_state == "finished":
            self.timer_state = "idle"
            self.timer_remaining = float(self.timer_total)
            self._refresh_timer()

    def snooze(self):
        ring = self.ringing
        if not ring:
            return "Nothing is ringing right now."
        label = ring["label"]
        self._stop_ring()
        if ring["kind"] == "timer":
            self.timer_set(SNOOZE_SECONDS)
            return "Timer restarted for 5 minutes."
        self.snoozes.append({"at": time.time() + SNOOZE_SECONDS, "label": label})
        return "Snoozed for 5 minutes."

    # ------------------------------------------------------------------ main tick
    def _tick(self):
        try:
            now_m = time.monotonic()
            if self.timer_state == "running":
                self.timer_remaining = self.timer_end - now_m
                if self.timer_remaining <= 0:
                    self.timer_remaining = 0.0
                    self.timer_state = "finished"
                    self._refresh_timer()
                    self._ring_timer()
                else:
                    self.timer_label.config(text=fmt_hms(math.ceil(self.timer_remaining)))

            if self.mode == "full" and self.active_tab == "stopwatch" or self.sw_running:
                self.sw_label.config(text=fmt_stopwatch(self._sw_elapsed()))

            if self.mode == "pill":
                text = self._pill_text()
                if text != self._pill_last_text:
                    self._pill_last_text = text
                    self.pill_label.config(text=text)

            sec = int(time.time())
            if sec != self._last_alarm_check:
                self._last_alarm_check = sec
                self._check_alarms()
        except Exception as e:
            print(f"[CLOCK TICK ERROR] {e}")
        finally:
            self.root.after(50, self._tick)

    # ------------------------------------------------------------------ command executor
    def _execute(self, domain: str, action: str, kw: dict) -> str:
        a = (action or "").lower().strip()

        if domain == "widget":
            req = (kw.get("tab") or "").lower()
            tab = {"stopwatch": "stopwatch", "alarm": "alarm", "alarms": "alarm", "timer": "timer"}.get(req)
            if a in ("open", "show", "expand", "maximize", "restore"):
                self._show_full(tab or ("timer" if a in ("open", "show") else None))
                return f"Opened the {'alarm clock' if self.active_tab == 'alarm' else self.active_tab}."
            if a == "minimize":
                self._minimize()
                return "Minimized the clock."
            if a in ("close", "hide"):
                self._hide_all()
                return "Closed the clock." + (" Your timer and alarms keep running in the background."
                                              if self._anything_active() or any(x["enabled"] for x in self.alarms) else "")
            return f"I don't know the clock action '{action}'."

        if domain == "timer":
            if a in ("start", "set", "begin", "create"):
                secs = kw.get("seconds")
                if secs and int(secs) > 0:
                    self.timer_set(int(secs))
                    self._reveal_for("timer")
                    return f"Timer started for {say_duration(int(secs))}."
                if self.timer_state == "paused":
                    self.timer_resume()
                    self._reveal_for("timer")
                    return "Timer resumed."
                return "How long should the timer run?"
            if a == "pause":
                if self.timer_state != "running":
                    return "No timer is running."
                self.timer_pause()
                return f"Timer paused with {say_duration(self.timer_remaining)} left."
            if a in ("resume", "continue"):
                if self.timer_state != "paused":
                    return "The timer isn't paused."
                self.timer_resume()
                return f"Timer resumed with {say_duration(self.timer_remaining)} left."
            if a == "reset":
                self.timer_reset()
                return "Timer reset."
            if a in ("cancel", "stop", "delete", "clear"):
                if self.timer_state in ("idle", "finished") and not self.ringing:
                    return "No timer is running."
                if self.ringing and self.ringing["kind"] == "timer":
                    self._stop_ring()
                self.timer_cancel()
                return "Timer cancelled."
            if a == "status":
                if self.timer_state == "running":
                    return f"{say_duration(self.timer_remaining)} left on the timer."
                if self.timer_state == "paused":
                    return f"The timer is paused with {say_duration(self.timer_remaining)} left."
                return "No timer is running."
            return f"I don't know the timer action '{action}'."

        if domain == "stopwatch":
            if a in ("start", "begin", "resume"):
                if self.sw_running:
                    return "The stopwatch is already running."
                self.sw_start_()
                self._reveal_for("stopwatch")
                return "Stopwatch started."
            if a in ("stop", "pause"):
                if not self.sw_running:
                    return "The stopwatch isn't running."
                self.sw_stop()
                return f"Stopwatch stopped at {say_duration(self.sw_accum)}."
            if a == "lap":
                lap = self.sw_lap()
                if not lap:
                    return "Start the stopwatch first."
                n, lap_t, total = lap
                return f"Lap {n}: {say_duration(lap_t)}. Total {say_duration(total)}."
            if a == "reset":
                self.sw_reset()
                return "Stopwatch reset."
            if a == "status":
                e = self._sw_elapsed()
                if e <= 0:
                    return "The stopwatch is at zero."
                return f"Stopwatch {'is at' if self.sw_running else 'stopped at'} {say_duration(e)}."
            return f"I don't know the stopwatch action '{action}'."

        if domain == "alarm":
            if a in ("dismiss", "stop"):
                if not self.ringing:
                    return "Nothing is ringing right now."
                self._stop_ring()
                return "Dismissed."
            if a == "snooze":
                return self.snooze()
            if a in ("add", "set", "create"):
                if kw.get("hour") is None:
                    return "What time should I set the alarm for?"
                msg = self.alarm_add(kw["hour"], kw["minute"], kw.get("label", ""), kw.get("repeat", False))
                self._reveal_for("alarm")
                return msg
            if a == "list":
                if not self.alarms:
                    return "You have no alarms set."
                items = [fmt_time12(x["hour"], x["minute"])
                         + (f" ({x['label']})" if x["label"] else "")
                         + (" daily" if x["repeat"] else "")
                         + ("" if x["enabled"] else " - off") for x in self.alarms]
                return f"You have {len(items)} alarm{'s' if len(items) != 1 else ''}: " + ", ".join(items) + "."
            if a in ("delete", "remove", "cancel", "delete_all", "enable", "disable"):
                if a == "delete_all":
                    n = len(self.alarms)
                    self.alarms.clear()
                    self._save_alarms()
                    self._render_alarms()
                    return f"Deleted {n} alarm{'s' if n != 1 else ''}." if n else "You have no alarms."
                matches = self._find_alarms(kw.get("hour"), kw.get("minute"))
                if not matches:
                    return "I couldn't find that alarm." if kw.get("hour") is not None else "You have no alarms set."
                if kw.get("hour") is None and len(matches) > 1:
                    return "Which alarm? Tell me its time, for example 'delete the 6:30 AM alarm'."
                for m in matches:
                    if a in ("delete", "remove", "cancel"):
                        self.alarms = [x for x in self.alarms if x["id"] != m["id"]]
                    else:
                        m["enabled"] = (a == "enable")
                        if m["enabled"]:
                            self._arm(m)
                self._save_alarms()
                self._render_alarms()
                t = fmt_time12(matches[0]["hour"], matches[0]["minute"])
                verb = {"delete": "Deleted", "remove": "Deleted", "cancel": "Deleted",
                        "enable": "Turned on", "disable": "Turned off"}[a]
                return f"{verb} the {t} alarm."
            return f"I don't know the alarm action '{action}'."

        return "Unknown clock command."


# --------------------------------------------------------------------------------------
# Module-level API
# --------------------------------------------------------------------------------------
_manager = None


def init(root, speak_fn=None, notify_fn=None) -> ClockManager:
    """Create the clock subsystem once, on the Tk main thread."""
    global _manager
    if _manager is None:
        _manager = ClockManager(root, speak_fn=speak_fn, notify_fn=notify_fn)
    return _manager


def get_manager():
    return _manager


# --------------------------------------------------------------------------------------
# Offline voice / text fast-path
# --------------------------------------------------------------------------------------
_CLOCK_GATE = re.compile(r"\b(timers?|stop\s?watch|alarms?|clock|snooze|wake me)\b")
_FILLER = re.compile(r"\b(please|charan|hey|can you|could you|would you|will you|for me|kindly)\b")


def try_fast_path(prompt: str):
    """Returns a spoken reply if `prompt` is a clock command, otherwise None."""
    mgr = _manager
    if mgr is None:
        return None
    p = prompt.lower().strip().rstrip(".?!,")

    # something is ringing: allow short "stop" / "snooze" replies
    if mgr.is_ringing():
        if "snooze" in p:
            return mgr.execute("alarm", "snooze")
        if len(p.split()) <= 4 and re.search(r"\b(stop|dismiss|silence|quiet|off|enough|ok|okay|cancel|mute)\b", p):
            return mgr.execute("alarm", "dismiss")

    if not _CLOCK_GATE.search(p):
        return None

    p = _FILLER.sub(" ", p)
    p = re.sub(r"\bstop\s+watch\b", "stopwatch", p)
    p = re.sub(r"\bminimi[sz]e\b", "minimize", p)
    p = _normalize_numbers(re.sub(r"\s+", " ", p).strip())

    has_timer = bool(re.search(r"\btimers?\b", p))
    has_sw = "stopwatch" in p
    has_alarm = bool(re.search(r"\b(alarms?|wake me)\b", p))
    has_clock = bool(re.search(r"\bclock\b", p)) or has_timer or has_sw or has_alarm

    def tab_for(text):
        return "stopwatch" if "stopwatch" in text else "alarm" if re.search(r"\balarms?\b", text) else "timer"

    # --- widget window controls ---
    if has_clock and re.search(r"\b(minimize|collapse|shrink)\b", p):
        return mgr.execute("widget", "minimize")
    if has_clock and re.search(r"\b(expand|maximi[sz]e|restore|enlarge)\b", p):
        return mgr.execute("widget", "expand", tab=tab_for(p) if re.search(r"\b(timer|stopwatch|alarm)\b", p) else "")
    if has_clock and re.search(r"\b(close|hide|exit|quit)\b", p) and re.search(r"\b(clock|widget|window|app|timer|stopwatch|alarm clock)\b", p):
        return mgr.execute("widget", "close")

    # --- stopwatch ---
    if has_sw:
        if re.search(r"\b(open|show|launch|display|bring up|pull up)\b", p):
            return mgr.execute("widget", "open", tab="stopwatch")
        if re.search(r"\b(lap|split)\b", p):
            return mgr.execute("stopwatch", "lap")
        if re.search(r"\b(restart)\b", p):
            mgr.execute("stopwatch", "reset")
            return mgr.execute("stopwatch", "start")
        if re.search(r"\b(reset|clear|zero)\b", p):
            return mgr.execute("stopwatch", "reset")
        if re.search(r"\b(stop|pause|halt|end)\b", p):
            return mgr.execute("stopwatch", "stop")
        if re.search(r"\b(start|begin|go|run|resume|turn on)\b", p):
            return mgr.execute("stopwatch", "start")
        if re.search(r"\b(time|status|check|what|how long|read)\b", p):
            return mgr.execute("stopwatch", "status")
        return None

    # --- alarm: list ---
    if has_alarm and not re.search(r"\b(set|add|create|make|new|delete|remove|cancel|clear|disable|enable|turn|switch|snooze|wake)\b", p):
        if re.search(r"\b(list|what|which|how many|do i have|any|next|show|check|tell)\b", p):
            return mgr.execute("alarm", "list")

    # --- open / show the widget ---
    if has_clock and re.search(r"\b(open|show|launch|display|bring up|pull up)\b", p) and not re.search(r"\d", p):
        return mgr.execute("widget", "open", tab=tab_for(p))

    # --- timer ---
    if has_timer:
        if re.search(r"\b(cancel|delete|remove|clear|stop|end|kill|abort|discard|turn off|switch off)\b", p):
            return mgr.execute("timer", "cancel")
        if re.search(r"\bpause\b", p):
            return mgr.execute("timer", "pause")
        if re.search(r"\b(resume|continue|unpause)\b", p):
            return mgr.execute("timer", "resume")
        if re.search(r"\brestart\b", p) and not parse_duration(p):
            mgr.execute("timer", "reset")
            return mgr.execute("timer", "start", seconds=mgr.timer_total)
        if re.search(r"\breset\b", p):
            return mgr.execute("timer", "reset")
        if re.search(r"\b(how much|how long|time left|remaining|status|check|what)\b", p) and not re.search(r"\b(set|start)\b", p):
            return mgr.execute("timer", "status")
        secs = parse_duration(p)
        if secs:
            return mgr.execute("timer", "start", seconds=secs)
        if re.search(r"\b(set|start|begin|create|make|run|new)\b", p):
            return mgr.execute("timer", "start")
        return None

    # --- alarm: set / delete / toggle / snooze ---
    if has_alarm or re.search(r"\bsnooze\b", p):
        if re.search(r"\bsnooze\b", p):
            return mgr.execute("alarm", "snooze")
        parsed = parse_clock_time(p)
        hour = minute = None
        if parsed:
            hour, minute = resolve_alarm_time(parsed[0], parsed[1], parsed[2])

        if re.search(r"\b(stop|dismiss|silence)\b", p):
            return mgr.execute("alarm", "dismiss")
        if re.search(r"\b(delete|remove|cancel|clear|erase)\b", p):
            if re.search(r"\ball\b", p):
                return mgr.execute("alarm", "delete_all")
            return mgr.execute("alarm", "delete", hour=hour, minute=minute)
        if re.search(r"\b(disable|turn off|switch off|deactivate)\b", p):
            return mgr.execute("alarm", "disable", hour=hour, minute=minute)
        if re.search(r"\b(enable|turn on|switch on|activate)\b", p):
            return mgr.execute("alarm", "enable", hour=hour, minute=minute)

        if re.search(r"\b(set|add|create|make|new|wake me|alarm)\b", p):
            if not parsed:
                if re.search(r"\b(set|add|create|make|new|wake me)\b", p):
                    return mgr.execute("alarm", "add")  # asks for the time
                return None
            rest = p.replace(parsed[3], " ", 1) if parsed[3] in p else p
            repeat = bool(re.search(r"\b(daily|every\s?day|everyday|each day|repeat(?:ing)?)\b", rest))
            rest = re.sub(r"\b(daily|every\s?day|everyday|each day|repeating|repeat)\b", " ", rest)
            lm = re.search(r"\b(?:called|labell?ed|named|saying|titled|to)\s+(.+)$", rest)
            label = re.sub(r"\s+(?:at|for)$", "", lm.group(1).strip(" .")) if lm else ""
            return mgr.execute("alarm", "add", hour=hour, minute=minute, label=label, repeat=repeat)
    return None


# --------------------------------------------------------------------------------------
# Gemini tools (plain types + docstrings so automatic function calling works)
# --------------------------------------------------------------------------------------
def _need_manager():
    return None if _manager else "The clock widget isn't available."


def manage_timer(action: str, duration_seconds: int = 0) -> str:
    """Controls Charan's on-screen countdown timer.
    action: 'start' (requires duration_seconds - convert minutes/hours to seconds), 'pause', 'resume',
    'reset', 'cancel', or 'status'."""
    return _need_manager() or _manager.execute("timer", action, seconds=int(duration_seconds or 0))


def manage_stopwatch(action: str) -> str:
    """Controls Charan's on-screen stopwatch. action: 'start', 'stop', 'lap', 'reset', or 'status'."""
    return _need_manager() or _manager.execute("stopwatch", action)


def manage_alarm(action: str, time_text: str = "", label: str = "", repeat_daily: bool = False) -> str:
    """Manages persistent alarms. action: 'add' (time_text like '6:30 AM' or '18:45'; optional label;
    repeat_daily), 'list', 'delete' (time_text optional), 'delete_all', 'enable', 'disable', 'snooze', 'dismiss'."""
    if _need_manager():
        return _need_manager()
    hour = minute = None
    if time_text:
        parsed = parse_clock_time(time_text if re.search(r"\b(at|for)\b", time_text) else "at " + time_text)
        if not parsed:
            return f"I couldn't understand the time '{time_text}'."
        hour, minute = resolve_alarm_time(parsed[0], parsed[1], parsed[2])
    return _manager.execute("alarm", action, hour=hour, minute=minute, label=label, repeat=repeat_daily)


def control_clock_widget(action: str, tab: str = "timer") -> str:
    """Opens, minimizes, expands or closes the clock window. action: 'open', 'minimize', 'expand', or 'close';
    tab (for open): 'timer', 'stopwatch', or 'alarm'."""
    return _need_manager() or _manager.execute("widget", action, tab=tab)


if __name__ == "__main__":
    # Stand-alone demo:  python clock_widget.py
    demo_root = tk.Tk()
    demo_root.withdraw()
    init(demo_root, notify_fn=lambda text, speak=True: print("[NOTIFY]", text))
    _manager.execute("widget", "open", tab="timer")
    demo_root.mainloop()