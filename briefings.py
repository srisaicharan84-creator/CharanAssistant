"""
briefings.py - morning briefing, proactive alerts and context awareness.

* "good morning" / "morning briefing": weather + calendar + unread mail + battery + alarms.
* Background monitor: warns you about a meeting 10 minutes before, low battery, and (once per
  morning) offers the briefing automatically. Set CHARAN_AUTO_BRIEFING=0 to turn that part off.
* Context awareness: during calls (Meet/Zoom/Teams/Webex) or fullscreen apps Charan stays quiet -
  alerts appear as a toast but are not spoken.
Weather city:  CHARAN_CITY in .env (default Rajkot). Uses the free Open-Meteo service (no key needed).
"""
import ctypes
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import psutil

CITY = os.environ.get("CHARAN_CITY", "Rajkot").strip() or "Rajkot"
AUTO_BRIEFING = os.environ.get("CHARAN_AUTO_BRIEFING", "1") != "0"
STATE_FILE = Path(__file__).resolve().parent / "briefing_state.json"
MEETING_LEAD_MIN = 10
LOW_BATTERY = 20

_WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
        51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
        71: "light snow", 73: "snow", 75: "heavy snow", 80: "rain showers", 81: "rain showers",
        82: "heavy showers", 95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail"}


# --------------------------------------------------------------------------------- context
def foreground_title() -> str:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value
    except Exception:
        return ""


def _is_fullscreen() -> bool:
    try:
        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
        hwnd = user32.GetForegroundWindow()
        rect = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        title = foreground_title()
        return (rect.r - rect.l >= sw and rect.b - rect.t >= sh and rect.l <= 0 and rect.t <= 0
                and title not in ("", "Program Manager"))
    except Exception:
        return False


def is_busy() -> bool:
    """True during calls or fullscreen apps - Charan should not speak unprompted."""
    t = foreground_title().lower()
    if re.search(r"\bmeet\b.*(google|chrome)|meet\.google|zoom meeting|zoom workplace|\| microsoft teams|"
                 r"microsoft teams|webex|skype", t):
        return True
    return _is_fullscreen()


def get_current_context() -> str:
    """Describes what the user is doing right now (active window) and whether Charan should stay quiet."""
    title = foreground_title() or "no active window"
    return f"Active window: {title}. {'Looks like a call or fullscreen app, so I will stay quiet.' if is_busy() else 'Nothing that needs silence.'}"


# --------------------------------------------------------------------------------- data sources
def _get_json(url: str, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "CharanAssistant/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def weather_summary(city: str = "") -> str:
    """Gets today's weather for a city (defaults to the user's home city)."""
    city = (city or CITY).strip()
    try:
        geo = _get_json("https://geocoding-api.open-meteo.com/v1/search?count=1&name=" + urllib.parse.quote(city))
        loc = geo["results"][0]
        w = _get_json(
            "https://api.open-meteo.com/v1/forecast?latitude={}&longitude={}&current=temperature_2m,weather_code"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=auto&forecast_days=1"
            .format(loc["latitude"], loc["longitude"]))
        cur, day = w["current"], w["daily"]
        desc = _WMO.get(int(cur.get("weather_code", 0)), "mixed conditions")
        rain = day["precipitation_probability_max"][0]
        return (f"{loc['name']}: {round(cur['temperature_2m'])} degrees and {desc}, high {round(day['temperature_2m_max'][0])}, "
                f"low {round(day['temperature_2m_min'][0])}, {rain}% chance of rain.")
    except Exception:
        return ""


def battery_summary() -> str:
    try:
        b = psutil.sensors_battery()
        if b is None:
            return ""
        return f"Battery {int(b.percent)}%{' and charging' if b.power_plugged else ''}."
    except Exception:
        return ""


def _calendar_service():
    import office_workspace as ow
    if not ow.TOKEN_FILE.exists():
        return None
    creds = ow._get_google_creds()
    if not creds:
        return None
    from googleapiclient.discovery import build
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def upcoming_events(max_events=6):
    """[(start_datetime_aware, title)] for upcoming events, or [] if Calendar isn't connected."""
    try:
        svc = _calendar_service()
        if not svc:
            return []
        now = datetime.now(timezone.utc).isoformat()
        items = svc.events().list(calendarId="primary", timeMin=now, maxResults=max_events,
                                  singleEvents=True, orderBy="startTime").execute().get("items", [])
        out = []
        for ev in items:
            s = ev["start"].get("dateTime")
            if s:
                out.append((datetime.fromisoformat(s.replace("Z", "+00:00")), ev.get("summary", "Untitled")))
        return out
    except Exception:
        return []


def _calendar_line() -> str:
    evs = upcoming_events(4)
    if not evs:
        return ""
    today = datetime.now().astimezone().date()
    todays = [(s, t) for s, t in evs if s.astimezone().date() == today]
    if not todays:
        return "No more events today."
    return "Today: " + ", ".join(f"{t} at {s.astimezone().strftime('%I:%M %p').lstrip('0')}" for s, t in todays[:3]) + "."


def _mail_line() -> str:
    try:
        import office_workspace as ow
        if not ow.TOKEN_FILE.exists():
            return ""
        text = ow.check_emails_and_notices("is:unread", 8, False)
        m = re.match(r"Found (\d+) email", text)
        if not m:
            return "No unread emails."
        n = int(m.group(1))
        senders = re.findall(r"^From ([^(]+?) \(", text, re.M)[:3]
        return f"{n}{'+' if n >= 8 else ''} unread email{'s' if n != 1 else ''}" + (f", including from {', '.join(senders)}." if senders else ".")
    except Exception:
        return ""


def morning_briefing() -> str:
    """Gives a spoken briefing: weather, today's calendar, unread email, battery and alarms."""
    hour = datetime.now().hour
    greet = "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"
    parts = [f"{greet}, Charan!", weather_summary(), _calendar_line(), _mail_line(), battery_summary()]
    try:
        import clock_widget
        mgr = clock_widget.get_manager()
        if mgr and mgr.alarms:
            nxt = mgr._next_alarm()
            if nxt:
                parts.append(f"Next alarm at {clock_widget.fmt_time12(nxt[0].hour, nxt[0].minute)}.")
    except Exception:
        pass
    return " ".join(p for p in parts if p)


# --------------------------------------------------------------------------------- proactive monitor
def _state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _set_state(**kw):
    s = _state()
    s.update(kw)
    try:
        STATE_FILE.write_text(json.dumps(s), encoding="utf-8")
    except Exception:
        pass


def start_monitor(notify):
    """notify(text, speak_aloud) - called from a background thread."""
    def say(text):
        notify(text, not is_busy())

    def loop():
        time.sleep(25)
        if AUTO_BRIEFING and 5 <= datetime.now().hour < 12 and _state().get("last_briefing") != datetime.now().strftime("%Y-%m-%d"):
            _set_state(last_briefing=datetime.now().strftime("%Y-%m-%d"))
            try:
                say(morning_briefing())
            except Exception:
                pass
        alerted, low_notified, last_cal = set(), False, 0.0
        events = []
        while True:
            try:
                b = psutil.sensors_battery()
                if b is not None:
                    if b.percent <= LOW_BATTERY and not b.power_plugged and not low_notified:
                        low_notified = True
                        say(f"Battery is at {int(b.percent)} percent. You may want to plug in.")
                    elif b.power_plugged or b.percent > LOW_BATTERY + 10:
                        low_notified = False
                if time.time() - last_cal > 300:
                    last_cal = time.time()
                    events = upcoming_events(6)
                now = datetime.now(timezone.utc)
                for start, title in events:
                    mins = (start - now).total_seconds() / 60
                    key = (start.isoformat(), title)
                    if 0 < mins <= MEETING_LEAD_MIN and key not in alerted:
                        alerted.add(key)
                        say(f"Heads up: {title} starts in {int(round(mins))} minutes.")
            except Exception:
                pass
            time.sleep(60)
    threading.Thread(target=loop, daemon=True).start()


def try_fast_path(prompt: str):
    p = re.sub(r"\s+", " ", prompt.lower().strip().rstrip(".!?,"))
    p = re.sub(r"^(?:please|charan|hey charan)\s+", "", p)
    if re.match(r"^(?:good (?:morning|afternoon|evening)|(?:morning|daily|my) briefing|brief me|"
                r"give me (?:my |the )?(?:morning |daily )?(?:briefing|brief|updates?)|"
                r"what'?s (?:on )?(?:my )?(?:today|agenda|schedule for today))(?: charan)?$", p):
        return morning_briefing()
    if re.match(r"^(?:what(?:'s| is) the )?weather(?: today| now| report)?$", p) or re.match(r"^weather (?:in|for) (.+)$", p):
        m = re.match(r"^weather (?:in|for) (.+)$", p)
        return weather_summary(m.group(1) if m else "") or "I couldn't reach the weather service."
    if re.match(r"^(?:what am i doing|what'?s my context|am i busy)$", p):
        return get_current_context()
    return None
