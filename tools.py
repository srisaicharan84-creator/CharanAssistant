import ctypes
import difflib
import io
import os
import re
import shutil
import subprocess
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_orig_run = subprocess.run
_orig_popen = subprocess.Popen

def _silent_run(*args, **kwargs):
    kwargs.setdefault("creationflags", _NO_WINDOW)
    return _orig_run(*args, **kwargs)

def _silent_popen(*args, **kwargs):
    kwargs.setdefault("creationflags", _NO_WINDOW)
    return _orig_popen(*args, **kwargs)

subprocess.run = _silent_run
subprocess.Popen = _silent_popen

import threading
import time
import urllib.parse
import webbrowser
import mss
import mss.tools

from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import psutil


try:
    from google import genai
    from google.genai import types as genai_types
except Exception:
    genai = None
    genai_types = None

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

_speak_lock = threading.Lock()
_recording_proc = None
_recording_file = None
_APP_CACHE: dict[str, str] = {}

KNOWN_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "spotify": "https://open.spotify.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "drive": "https://drive.google.com",
    "docs": "https://docs.google.com",
    "sheets": "https://sheets.google.com",
    "calendar": "https://calendar.google.com",
    "maps": "https://maps.google.com",
    "codechef": "https://www.codechef.com",
    "leetcode": "https://leetcode.com",
    "vercel": "https://vercel.com",
    "supabase": "https://supabase.com",
}

KNOWN_APPS: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "this pc": "explorer.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "powershell": "powershell.exe",
    "task manager": "taskmgr.exe",
    "control panel": "control.exe",
    "settings": "ms-settings:",
    "snipping tool": "snippingtool.exe",
    "vs code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "cursor": "cursor",
    "word": "winword.exe",
    "ms word": "winword.exe",
    "microsoft word": "winword.exe",
    "excel": "excel.exe",
    "ms excel": "excel.exe",
    "microsoft excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "ms powerpoint": "powerpnt.exe",
    "microsoft powerpoint": "powerpnt.exe",
    "vlc": "vlc.exe",
    "obs": "obs64.exe",
}

_IGNORED_WINDOW_TITLES = {
    "",
    "program manager",
    "default ime",
    "msctfime ui",
    "windows input experience",
    "microsoft text input application",
}


# --------------------------------------------------------------------------------------
# Speech Synthesizer (TTS)
# --------------------------------------------------------------------------------------
def speak(text: str):
    """Speaks text aloud cleanly using Windows built-in SAPI voice synthesizer without cutting off or reading symbols."""
    if not text:
        return

    raw = str(text)
    raw = re.sub(r"```[\s\S]*?```", " code block ", raw)
    raw = re.sub(r"https?://\S+", " link ", raw)
    raw = re.sub(r"[`*_#~>|\\\[\]{}^]+", " ", raw)
    raw = raw.replace("_", " ").replace("/", " ").replace('"', "'")
    clean = re.sub(r"\s+", " ", raw).strip()

    if not clean:
        return

    # Scale timeout with text length (~14 chars/sec at Rate 1) so long answers never cut off mid-sentence
    dynamic_timeout = max(25, min(180, (len(clean) // 10) + 15))

    with _speak_lock:
        try:
            ps_cmd = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$s.Rate = 1; "
                "$s.Speak($env:CHARAN_TTS_TEXT);"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                capture_output=True,
                timeout=dynamic_timeout,
                creationflags=_NO_WINDOW,
                env=dict(os.environ, CHARAN_TTS_TEXT=clean[:4000]),
            )
        except Exception as e:
            print(f"[TTS ERROR] {e}")


# --------------------------------------------------------------------------------------
# Universal App, Folder, and File Discovery
# --------------------------------------------------------------------------------------
def _refresh_installed_apps_cache() -> dict[str, str]:
    """Scans Start Menu shortcuts and Microsoft Store (UWP) apps."""
    apps: dict[str, str] = {}
    start_dirs = [
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs"),
    ]
    for base in start_dirs:
        if os.path.exists(base):
            for root, _, files in os.walk(base):
                for f in files:
                    if f.lower().endswith((".lnk", ".url")):
                        clean = os.path.splitext(f)[0].lower().strip()
                        if "uninstall" not in clean and "help" not in clean:
                            apps[clean] = os.path.join(root, f)

    try:
        ps = subprocess.run(
            ["powershell", "-NoProfile", "-Command", 'Get-StartApps | ForEach-Object { "$($_.Name)|$($_.AppID)" }'],
            capture_output=True,
            text=True,
            timeout=6,
        )
        for line in ps.stdout.splitlines():
            if "|" in line:
                name, app_id = line.split("|", 1)
                key = name.lower().strip()
                if key and key not in apps:
                    apps[key] = f"shell:AppsFolder\\{app_id.strip()}"
    except Exception:
        pass

    _APP_CACHE.clear()
    _APP_CACHE.update(apps)
    return _APP_CACHE


def open_anything_on_laptop(query: str) -> str:
    """Universally opens ANY installed application (desktop or Store/UWP), folder, file, or Windows setting."""
    q = re.sub(r"^(?:the\s+|my\s+|folder\s+|app\s+|application\s+)", "", query.strip(), flags=re.IGNORECASE).strip()
    q_low = q.lower()

    expanded = os.path.expandvars(os.path.expanduser(q))
    if os.path.exists(expanded):
        os.startfile(expanded)
        return f"Opened {expanded}."

    shell_targets = {
        "settings": "ms-settings:",
        "control panel": "control",
        "task manager": "taskmgr",
        "device manager": "devmgmt.msc",
        "recycle bin": "shell:RecycleBinFolder",
        "downloads": os.path.expanduser(r"~\Downloads"),
        "documents": os.path.expanduser(r"~\Documents"),
        "desktop": os.path.expanduser(r"~\Desktop"),
        "pictures": os.path.expanduser(r"~\Pictures"),
        "videos": os.path.expanduser(r"~\Videos"),
        "music": os.path.expanduser(r"~\Music"),
        "onedrive": os.path.expandvars(r"%OneDrive%"),
        "c drive": "C:\\",
        "d drive": "D:\\",
        "this pc": "explorer shell:MyComputerFolder",
    }
    if q_low in shell_targets:
        target = shell_targets[q_low]
        if target.startswith("explorer "):
            subprocess.Popen(target, shell=True)
        else:
            os.startfile(target)
        return f"Opened {q}."

    if not _APP_CACHE:
        _refresh_installed_apps_cache()

    if q_low in _APP_CACHE:
        os.startfile(_APP_CACHE[q_low])
        return f"Opened {q}."

    partial_apps = [k for k in _APP_CACHE if q_low in k]
    if partial_apps:
        best_key = min(partial_apps, key=len)
        os.startfile(_APP_CACHE[best_key])
        return f"Opened {best_key.title()}."

    close_apps = difflib.get_close_matches(q_low, list(_APP_CACHE.keys()), n=1, cutoff=0.72)
    if close_apps:
        os.startfile(_APP_CACHE[close_apps[0]])
        return f"Opened {close_apps[0].title()}."

    search_roots = [os.path.expanduser("~"), os.path.expandvars(r"%OneDrive%")]
    for drive in ("C:\\", "D:\\", "E:\\"):
        if os.path.exists(drive) and drive not in search_roots:
            search_roots.append(drive)

    skip_dirs = {
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "appdata",
        "$recycle.bin",
        "node_modules",
        ".git",
        ".venv",
        "__pycache__",
    }
    folder_matches: list[str] = []
    file_matches: list[str] = []

    for root_dir in search_roots:
        if not os.path.exists(root_dir):
            continue
        for current_root, dirs, files in os.walk(root_dir):
            dirs[:] = [d for d in dirs if d.lower() not in skip_dirs and not d.startswith(".")]
            if current_root[len(root_dir):].count(os.sep) > 5:
                dirs[:] = []
                continue

            for d in dirs:
                if q_low == d.lower():
                    os.startfile(os.path.join(current_root, d))
                    return f"Opened folder '{d}'."
                if q_low in d.lower():
                    folder_matches.append(os.path.join(current_root, d))

            for f in files:
                stem = os.path.splitext(f)[0].lower()
                if q_low == stem or q_low == f.lower():
                    os.startfile(os.path.join(current_root, f))
                    return f"Opened '{f}'."
                if q_low in stem:
                    file_matches.append(os.path.join(current_root, f))

    if folder_matches:
        best_folder = min(folder_matches, key=lambda p: len(os.path.basename(p)))
        os.startfile(best_folder)
        return f"Opened folder '{os.path.basename(best_folder)}'."

    if file_matches:
        best_file = min(file_matches, key=lambda p: len(os.path.basename(p)))
        os.startfile(best_file)
        return f"Opened '{os.path.basename(best_file)}'."

    try:
        subprocess.Popen(f'start "" "{q}"', shell=True)
        return f"Launched {q}."
    except Exception:
        return f"Could not find any app, folder, or file matching '{q}'."


def open_application(app_name: str) -> str:
    """Opens a desktop application or delegates to open_anything_on_laptop."""
    key = app_name.lower().strip()
    target = KNOWN_APPS.get(key)
    if target:
        try:
            if target.startswith("ms-"):
                os.startfile(target)
            else:
                subprocess.Popen(f'start "" "{target}"', shell=True)
            return f"Opened {app_name}."
        except Exception:
            pass
    return open_anything_on_laptop(app_name)


def find_and_open_file(query: str) -> str:
    """Finds and opens any file or folder matching `query`."""
    return open_anything_on_laptop(query)


# --------------------------------------------------------------------------------------
# Screen Vision, Screenshot, Screen Recording & Clipboard
# --------------------------------------------------------------------------------------
def analyze_screen(question: str = "What is currently on my screen?") -> str:
    """Captures the active screen and analyzes or transcribes it using Gemini Vision."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key or genai is None or genai_types is None:
        return "Error: GEMINI_API_KEY is not configured for screen vision."
    try:
        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[1])
            png_bytes = mss.tools.to_png(shot.rgb, shot.size)
        client = genai.Client(api_key=api_key)
        for model_id in ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"):
            try:
                resp = client.models.generate_content(
                    model=model_id,
                    contents=[
                        genai_types.Part.from_bytes(data=png_bytes, mime_type="image/png"),
                        question,
                    ],
                )
                if resp and resp.text:
                    return resp.text.strip()
            except Exception:
                continue
        return "Error: Could not analyze screen."
    except Exception as e:
        return f"Error capturing screen: {e}"


def take_screenshot(filename: str = "") -> str:
    """Captures a full-screen screenshot and saves it to Pictures/Screenshots."""
    save_dir = Path.home() / "Pictures" / "Screenshots"
    save_dir.mkdir(parents=True, exist_ok=True)
    if not filename:
        filename = f"Screenshot_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.png"
    elif not filename.lower().endswith(".png"):
        filename += ".png"
    out_path = save_dir / filename
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])
        mss.tools.to_png(shot.rgb, shot.size, output=str(out_path))
    return f"Screenshot saved to {out_path.name}."


def toggle_screen_recording(command: str = "start") -> str:
    """Starts or stops screen recording using ffmpeg if installed, otherwise opens Windows Snipping Tool recorder."""
    global _recording_proc, _recording_file
    cmd = command.lower()
    if "stop" in cmd:
        if _recording_proc and _recording_proc.poll() is None:
            try:
                _recording_proc.communicate(input=b"q", timeout=5)
            except Exception:
                _recording_proc.terminate()
            _recording_proc = None
            return f"Screen recording saved to {_recording_file}."
        press_keyboard_shortcut("win+alt+r")
        return "Stopped screen recording."

    if shutil.which("ffmpeg"):
        out_dir = Path.home() / "Videos"
        out_dir.mkdir(parents=True, exist_ok=True)
        _recording_file = out_dir / f"Recording_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
        _recording_proc = subprocess.Popen(
            ["ffmpeg", "-y", "-f", "gdigrab", "-framerate", "24", "-i", "desktop", str(_recording_file)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return f"Started screen recording to {_recording_file.name}. Say 'stop recording' when done."

    press_keyboard_shortcut("win+alt+r")
    return "Toggled Windows Game Bar screen recording."


def clear_clipboard() -> str:
    """Empties the Windows system clipboard."""
    if _user32.OpenClipboard(0):
        try:
            _user32.EmptyClipboard()
        finally:
            _user32.CloseClipboard()
    return "Clipboard cleared."


# --------------------------------------------------------------------------------------
# Window Management (List, Control, Snap, Split, Close All)
# --------------------------------------------------------------------------------------
def _enumerate_top_windows() -> list[dict]:
    windows = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            if _user32.GetWindow(hwnd, 4):
                return True
            if _user32.GetWindowLongW(hwnd, -20) & 0x80:
                return True
            length = _user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if title.lower() in _IGNORED_WINDOW_TITLES or title.startswith(("Lenovo Assistant", "Charan")):
                return True
            pid = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                proc = psutil.Process(pid.value).name()
            except Exception:
                proc = ""
            windows.append({"hwnd": int(hwnd), "title": title, "proc": proc})
        except Exception:
            pass
        return True

    _user32.EnumWindows(WNDENUMPROC(cb), 0)
    return windows


def _find_window(app_or_title: str) -> dict | None:
    """Finds any open window by pronoun ('this', 'that', 'active', 'popup'), exact/partial match, or fuzzy match."""
    q = re.sub(r"^(?:the\s+|that\s+|this\s+|unknown\s+|opened?\s+|window\s+|app\s+)", "", app_or_title.lower().strip()).strip()
    wins = _enumerate_top_windows()
    if not wins:
        return None

    # 1. Active/foreground window when user says "this", "that", "it", "current", "popup", or "window"
    if q in ("", "this", "that", "it", "current", "active", "foreground", "popup", "pop up", "window", "screen"):
        fg = int(_user32.GetForegroundWindow())
        for w in wins:
            if w["hwnd"] == fg:
                return w
        return wins[0]

    hint = str(KNOWN_APPS.get(q, q)).lower().replace(".exe", "")

    # 2. Exact / substring match on title or process name
    for w in wins:
        if q in w["title"].lower() or q in w["proc"].lower() or (hint and hint in w["proc"].lower()):
            return w

    # 3. Token overlap match (e.g., "photo frame" -> "DesktopPhotoFrame")
    tokens = [t for t in re.findall(r"\w+", q) if len(t) > 1]
    if tokens:
        for w in wins:
            hay = f"{w['title']} {w['proc']}".lower()
            if all(t in hay for t in tokens):
                return w

    # 4. Fuzzy match against all open window titles and process names
    candidates = {w["title"].lower(): w for w in wins}
    candidates.update({w["proc"].lower().replace(".exe", ""): w for w in wins if w["proc"]})
    close = difflib.get_close_matches(q, list(candidates.keys()), n=1, cutoff=0.55)
    if close:
        return candidates[close[0]]

    return None


def list_open_windows() -> str:
    """Lists all visible open windows on the active desktop."""
    wins = _enumerate_top_windows()
    if not wins:
        return "No open application windows found."
    names = [f"{w['proc'].replace('.exe', '')}: {w['title'][:42]}" for w in wins[:8]]
    return f"Currently open windows ({len(wins)}): " + "; ".join(names)


def control_window(target: str, action: str) -> str:
    """Minimizes, maximizes, restores, focuses, or closes ANY window (including unknown/active popups)."""
    act = action.lower().strip()
    if "tab" in target.lower() and any(w in act for w in ("close", "exit", "quit")):
        press_keyboard_shortcut("ctrl+w")
        return "Closed active browser tab."

    win = _find_window(target)
    if not win:
        return f"Could not find an open window matching '{target}'."
    hwnd = win["hwnd"]
    label = win["title"][:35] or win["proc"]

    if any(w in act for w in ("minim", "collapse", "hide")):
        _user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return f"Minimized {label}."
    if any(w in act for w in ("maxim", "expand")):
        _user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        _user32.SetForegroundWindow(hwnd)
        return f"Maximized {label}."
    if any(w in act for w in ("restore", "focus", "show")):
        _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        _user32.SetForegroundWindow(hwnd)
        return f"Focused {label}."
    if any(w in act for w in ("close", "exit", "quit")):
        _user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        time.sleep(0.55)
        # If the unknown/frozen window ignored WM_CLOSE, force-close its process
        if _user32.IsWindow(hwnd) and _user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                proc = psutil.Process(pid.value)
                if proc.name().lower() not in ("explorer.exe", "python.exe", "pythonw.exe", "code.exe"):
                    proc.terminate()
            except Exception:
                pass
        return f"Closed {label}."
    return f"Unsupported window action '{action}'."

def snap_window(direction: str, target: str = "") -> str:
    """Snaps the active or named window to left, right, up, or down."""
    if target:
        win = _find_window(target)
        if win:
            _user32.ShowWindow(win["hwnd"], 9)
            _user32.SetForegroundWindow(win["hwnd"])
            time.sleep(0.15)
    d = direction.lower().strip()
    key_map = {"left": "win+left", "right": "win+right", "up": "win+up", "top": "win+up", "down": "win+down", "bottom": "win+down"}
    combo = key_map.get(d, "win+left")
    press_keyboard_shortcut(combo)
    return f"Snapped {target or 'active window'} to the {d}."


def split_screen_windows(app1: str, app2: str) -> str:
    """Places two open applications side-by-side in split screen."""
    w1 = _find_window(app1)
    w2 = _find_window(app2)
    if not w1 or not w2:
        return f"Make sure both '{app1}' and '{app2}' are open first."
    _user32.ShowWindow(w1["hwnd"], 9)
    _user32.SetForegroundWindow(w1["hwnd"])
    time.sleep(0.15)
    press_keyboard_shortcut("win+left")
    time.sleep(0.25)
    _user32.ShowWindow(w2["hwnd"], 9)
    _user32.SetForegroundWindow(w2["hwnd"])
    time.sleep(0.15)
    press_keyboard_shortcut("win+right")
    return f"Split screen between {app1} and {app2}."


def close_all_open_windows() -> str:
    """Sends WM_CLOSE to all user windows on the current desktop."""
    wins = _enumerate_top_windows()
    for w in wins:
        _user32.PostMessageW(w["hwnd"], 0x0010, 0, 0)
    return f"Closed {len(wins)} open window(s)."


# --------------------------------------------------------------------------------------
# Browser, Web, YouTube & Media Playback
# --------------------------------------------------------------------------------------
def open_website(site_or_url: str) -> str:
    """Opens a website in the default web browser."""
    s = site_or_url.strip()
    url = KNOWN_SITES.get(s.lower()) or (s if s.startswith(("http://", "https://")) else f"https://{s}")
    webbrowser.open(url)
    return f"Opened {s}."


def search_youtube(query: str) -> str:
    """Opens YouTube search results for `query`."""
    q = urllib.parse.quote_plus(query.strip())
    webbrowser.open(f"https://www.youtube.com/results?search_query={q}")
    return f"Searching YouTube for {query}."


def play_on_youtube(query: str) -> str:
    """Searches and plays a video/song on YouTube."""
    q = urllib.parse.quote_plus(query.strip())
    webbrowser.open(f"https://www.youtube.com/results?search_query={q}")
    return f"Opening YouTube for {query}."


def control_media_playback(action: str) -> str:
    """Controls system media playback (pause, resume, next, previous) using hardware media virtual keys."""
    act = action.lower().strip()
    vk_map = {
        "pause": 0xB3,     # VK_MEDIA_PLAY_PAUSE
        "resume": 0xB3,
        "play": 0xB3,
        "next": 0xB0,      # VK_MEDIA_NEXT_TRACK
        "previous": 0xB1,  # VK_MEDIA_PREV_TRACK
        "stop": 0xB2,      # VK_MEDIA_STOP
    }
    vk = vk_map.get(act, 0xB3)
    _user32.keybd_event(vk, 0, 0, 0)
    _user32.keybd_event(vk, 0, 2, 0)
    return f"Media {act}."


def open_new_browser_tab(browser: str = "") -> str:
    """Opens a new tab in the active or named browser."""
    if browser:
        win = _find_window(browser)
        if win:
            _user32.ShowWindow(win["hwnd"], 9)
            _user32.SetForegroundWindow(win["hwnd"])
            time.sleep(0.15)
    press_keyboard_shortcut("ctrl+t")
    return "Opened a new browser tab."


def list_browser_tabs(browser: str = "chrome") -> str:
    """Lists visible browser windows/tabs."""
    wins = [w for w in _enumerate_top_windows() if browser.lower() in w["proc"].lower() or browser.lower() in w["title"].lower()]
    if not wins:
        return f"No open {browser} windows found."
    return f"Open {browser} tabs ({len(wins)}): " + "; ".join(w["title"][:50] for w in wins)


# --------------------------------------------------------------------------------------
# Keyboard Injection & Shortcuts
# --------------------------------------------------------------------------------------
_VK_CODES: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f11": 0x7A,
    "f12": 0x7B,
}


def press_keyboard_shortcut(shortcut: str) -> str:
    """Presses a keyboard combination such as 'ctrl+c', 'ctrl+v', 'win+left', or 'alt+f4'."""
    parts = [p.strip().lower() for p in shortcut.split("+") if p.strip()]
    vks = []
    for p in parts:
        if p in _VK_CODES:
            vks.append(_VK_CODES[p])
        elif len(p) == 1:
            vks.append(ord(p.upper()))
    for vk in vks:
        _user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    for vk in reversed(vks):
        _user32.keybd_event(vk, 0, 2, 0)
    return f"Pressed {shortcut}."


def type_text_on_screen(text: str) -> str:
    """Types Unicode text directly into the currently focused window via clipboard paste."""
    if not text:
        return "Nothing to type."
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = wintypes.LPVOID
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

    data = text.encode("utf-16-le") + b"\x00\x00"
    h_mem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if h_mem:
        ptr = _kernel32.GlobalLock(h_mem)
        if ptr:
            ctypes.memmove(ptr, data, len(data))
            _kernel32.GlobalUnlock(h_mem)
            if _user32.OpenClipboard(0):
                try:
                    _user32.EmptyClipboard()
                    _user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                finally:
                    _user32.CloseClipboard()
    press_keyboard_shortcut("ctrl+v")
    return f"Typed '{text[:60]}'."


# --------------------------------------------------------------------------------------
# System Health, Wi-Fi, Updates, Recycle Bin, Uninstall, Power & Timer Bridge
# --------------------------------------------------------------------------------------
def get_system_health(query: str = "") -> str:
    """Reports real-time CPU, RAM, disk space, and battery status."""
    cpu = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    batt = psutil.sensors_battery()
    batt_str = f", Battery {batt.percent}% ({'charging' if batt.power_plugged else 'on battery'})" if batt else ""
    return (
        f"CPU: {cpu}% | RAM: {mem.percent}% ({mem.used // (1024**3)}/{mem.total // (1024**3)} GB) | "
        f"C: Drive Free: {disk.free // (1024**3)} GB{batt_str}."
    )


def manage_wifi(action: str = "list", ssid: str = "") -> str:
    """Lists available Wi-Fi networks or connects to a saved profile."""
    if action.lower() == "connect" and ssid:
        res = subprocess.run(["netsh", "wlan", "connect", f"name={ssid.strip()}"], capture_output=True, text=True)
        return res.stdout.strip() or f"Connecting to Wi-Fi '{ssid}'."
    res = subprocess.run(["netsh", "wlan", "show", "networks"], capture_output=True, text=True)
    ssids = re.findall(r"SSID\s+\d+\s*:\s*(.+)", res.stdout)
    clean = [s.strip() for s in ssids if s.strip()]
    return "Available Wi-Fi networks: " + (", ".join(clean[:8]) if clean else "None found.")


def check_windows_updates() -> str:
    """Opens Windows Update settings page."""
    os.startfile("ms-settings:windowsupdate")
    return "Opened Windows Update settings."


def delete_file_to_recycle_bin(file_path: str) -> str:
    """Moves a file to the Windows Recycle Bin safely via PowerShell Shell.Application."""
    p = os.path.expandvars(os.path.expanduser(file_path.strip()))
    if not os.path.exists(p):
        return f"File not found: {p}"
    ps = (
        "$sh = New-Object -ComObject Shell.Application; "
        f"$item = $sh.Namespace(0).ParseName('{p}'); "
        "if ($item) { $item.InvokeVerb('delete') }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    return f"Sent '{os.path.basename(p)}' to the Recycle Bin."


def uninstall_application(app_name: str) -> str:
    """Opens Windows Installed Apps settings so the user can uninstall `app_name`."""
    os.startfile("ms-settings:appsfeatures")
    return f"Opened Installed Apps settings so you can uninstall {app_name}."


def system_power_action(command: str) -> str:
    """Handles lock screen, sign out, restart, or shutdown."""
    c = command.lower()
    if "lock" in c:
        _user32.LockWorkStation()
        return "Locked screen."
    if "sign out" in c or "switch user" in c or "change user" in c:
        subprocess.Popen("shutdown /l", shell=True)
        return "Signing out."
    if "restart" in c or "reboot" in c:
        subprocess.Popen("shutdown /r /t 5", shell=True)
        return "Restarting laptop in 5 seconds."
    if "shutdown" in c or "shut down" in c or "power off" in c:
        subprocess.Popen("shutdown /s /t 5", shell=True)
        return "Shutting down laptop in 5 seconds."
    return "Unknown power command."


def set_timer_or_reminder(description: str) -> str:
    """Delegates timer/alarm requests to clock_widget."""
    try:
        import clock_widget
        res = clock_widget.try_fast_path(description)
        return res or f"Scheduled: {description}"
    except Exception as e:
        return f"Timer error: {e}"

def send_whatsapp_message(recipient: str, message: str, use_web: bool = False) -> str:
    """Sends a WhatsApp message via the Windows WhatsApp Desktop app (default) or WhatsApp Web (when use_web=True)."""
    rec = recipient.strip()
    msg = message.strip()
    if not rec or not msg:
        return "Please specify both the recipient and the message to send."

    digits = re.sub(r"\D", "", rec)
    is_phone = len(digits) >= 10 and digits.isdigit()
    if is_phone and len(digits) == 10:
        digits = "91" + digits

    def _copy_unicode(text: str):
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        _kernel32.GlobalLock.restype = wintypes.LPVOID
        _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        _user32.OpenClipboard.argtypes = [wintypes.HWND]
        _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

        data = text.encode("utf-16-le") + b"\x00\x00"
        h_mem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if h_mem:
            ptr = _kernel32.GlobalLock(h_mem)
            if ptr:
                ctypes.memmove(ptr, data, len(data))
                _kernel32.GlobalUnlock(h_mem)
                if _user32.OpenClipboard(0):
                    try:
                        _user32.EmptyClipboard()
                        _user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                    finally:
                        _user32.CloseClipboard()

    if use_web:
        if is_phone:
            encoded_msg = urllib.parse.quote(msg)
            webbrowser.open(f"https://web.whatsapp.com/send?phone={digits}&text={encoded_msg}")
            time.sleep(7.5)
            press_keyboard_shortcut("enter")
            return f"Sent WhatsApp Web message to {rec}."
        else:
            webbrowser.open("https://web.whatsapp.com")
            time.sleep(6.5)
            press_keyboard_shortcut("ctrl+alt+/")
            time.sleep(0.4)
            _copy_unicode(rec)
            press_keyboard_shortcut("ctrl+v")
            time.sleep(1.5)
            press_keyboard_shortcut("enter")
            time.sleep(0.8)
            _copy_unicode(msg)
            press_keyboard_shortcut("ctrl+v")
            time.sleep(0.3)
            press_keyboard_shortcut("enter")
            return f"Sent WhatsApp Web message to {rec}."

    try:
        os.startfile("whatsapp:")
    except Exception:
        open_anything_on_laptop("whatsapp")
    time.sleep(2.4)

    win = _find_window("whatsapp")
    if win:
        _user32.ShowWindow(win["hwnd"], 9)
        _user32.SetForegroundWindow(win["hwnd"])
        time.sleep(0.4)

    press_keyboard_shortcut("ctrl+f")
    time.sleep(0.45)
    press_keyboard_shortcut("ctrl+a")
    time.sleep(0.1)
    _copy_unicode(digits if is_phone else rec)
    press_keyboard_shortcut("ctrl+v")
    time.sleep(1.4)
    press_keyboard_shortcut("down")
    time.sleep(0.25)
    press_keyboard_shortcut("enter")
    time.sleep(0.7)
    _copy_unicode(msg)
    press_keyboard_shortcut("ctrl+v")
    time.sleep(0.3)
    press_keyboard_shortcut("enter")
    return f"Sent WhatsApp message to {rec}."
        