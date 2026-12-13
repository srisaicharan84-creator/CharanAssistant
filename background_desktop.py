"""
background_desktop.py - lets Charan run apps on a separate Windows virtual desktop ("Desktop 2")
so they don't disturb you, and bring them back on request.

Voice / text examples (wired into ui_bar.py):
    "open chrome in the background"          "open youtube in background"
    "in the background open vs code"         "open notepad on desktop 2"
    "show chrome from the background"        "bring everything here"
    "send chrome to the background"          "what's running in the background"
    "go to the background desktop"           "go back to desktop 1"

Requires:  pip install pyvda
NOTE: Windows has no official virtual-desktop API. pyvda uses undocumented Windows internals, so a big
Windows update can break it. Run `python background_desktop.py` once to self-test.
"""
import ctypes
import os
import queue
import re
import subprocess
import threading
import time
from ctypes import wintypes

import psutil

try:
    from tools import KNOWN_APPS, KNOWN_SITES, open_application
except Exception:  # lets the module be imported stand-alone for testing
    KNOWN_APPS, KNOWN_SITES = {}, {}

    def open_application(name):
        subprocess.Popen(f'start "" {name}', shell=True)
        return f"Opening {name}."

BG_DESKTOP_NUMBER = 2  # the desktop Charan uses for background work

_user32 = ctypes.windll.user32 if os.name == "nt" else None
_IGNORED_TITLES = {"", "program manager", "default ime", "msctfime ui", "windows input experience"}


# --------------------------------------------------------------------------------------
# Window enumeration (plain ctypes, sees windows on ALL virtual desktops)
# --------------------------------------------------------------------------------------
def _enum_windows():
    if _user32 is None:
        return []
    out = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            if _user32.GetWindow(hwnd, 4):  # GW_OWNER: skip owned popups/dialog helpers
                return True
            if _user32.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
                return True
            n = _user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            _user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if title.lower() in _IGNORED_TITLES or title.startswith("Charan"):
                return True
            pid = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                proc = psutil.Process(pid.value).name()
            except Exception:
                proc = ""
            out.append({"hwnd": int(hwnd), "title": title, "pid": pid.value, "proc": proc})
        except Exception:
            pass
        return True

    _user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def _match(name: str, windows):
    n = name.lower().strip()
    hint = str(KNOWN_APPS.get(n, n)).lower().replace(".exe", "")
    return [
        w for w in windows
        if n in w["title"].lower() or n in w["proc"].lower() or (hint and hint in w["proc"].lower())
    ]


def _is_all(name: str) -> bool:
    return name.lower().strip() in ("", "all", "everything", "all apps", "all windows", "background apps",
                                    "background windows", "background stuff", "them", "it all")


# --------------------------------------------------------------------------------------
# pyvda runs on ONE dedicated thread (its COM objects belong to the thread that imported it)
# --------------------------------------------------------------------------------------
class _VDWorker:
    def __init__(self):
        self.q = queue.Queue()
        self.ready = threading.Event()
        self.mod = None
        self.err = None
        self.lock = threading.Lock()
        self.thread = None

    def _run(self):
        try:
            import pyvda
            self.mod = pyvda
        except Exception as e:
            self.err = e
        self.ready.set()
        while True:
            fn, box, done = self.q.get()
            try:
                box["v"] = fn(self.mod)
            except Exception as e:
                box["e"] = e
            done.set()

    def call(self, fn, timeout=20):
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
        self.ready.wait(10)
        if self.mod is None:
            raise RuntimeError(f"pyvda is not available ({self.err}). Install it with: pip install pyvda")
        box, done = {}, threading.Event()
        self.q.put((fn, box, done))
        if not done.wait(timeout):
            raise TimeoutError("Windows virtual desktop service did not respond.")
        if "e" in box:
            raise box["e"]
        return box.get("v")


_worker = _VDWorker()


def _vd(fn):
    return _worker.call(fn)


def _explain(e: Exception) -> str:
    text = str(e)
    if "pyvda" in text:
        return text
    return f"Virtual desktop error: {type(e).__name__}: {text[:120]}"


# ---- helpers that run INSIDE the worker thread (receive the pyvda module `m`)
def _ensure_bg(m):
    for _ in range(4):
        if len(m.get_virtual_desktops()) >= BG_DESKTOP_NUMBER:
            break
        m.VirtualDesktop.create()
        time.sleep(0.2)
    if len(m.get_virtual_desktops()) < BG_DESKTOP_NUMBER:
        raise RuntimeError("Could not create the background desktop. Press Win+Ctrl+D once to create Desktop 2, then try again.")
    return m.VirtualDesktop(BG_DESKTOP_NUMBER)


def _desktop_number(m, hwnd):
    try:
        return m.AppView(hwnd).desktop.number
    except Exception:
        return None


def _windows_on(m, number):
    return [w for w in _enum_windows() if _desktop_number(m, w["hwnd"]) == number]


def _move_windows(m, hwnds, target):
    moved = 0
    for h in hwnds:
        try:
            m.AppView(h).move(target)
            moved += 1
        except Exception:
            pass
    return moved


def _focus(m, hwnd):
    try:
        m.AppView(hwnd).set_focus()
    except Exception:
        try:
            _user32.SetForegroundWindow(hwnd)
        except Exception:
            pass


def _friendly(w):
    app = w["proc"].replace(".exe", "").replace(".EXE", "") or "App"
    title = w["title"] if len(w["title"]) <= 40 else w["title"][:37] + "..."
    return f"{app} ({title})"


# --------------------------------------------------------------------------------------
# Launching
# --------------------------------------------------------------------------------------
_CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]


def _looks_like_site(key: str) -> bool:
    return key in KNOWN_SITES or bool(re.match(r"^(https?://|www\.)", key)) or \
        bool(re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", key))


def _launch_chrome_new_window(url: str) -> bool:
    for path in _CHROME_PATHS:
        if os.path.exists(path):
            subprocess.Popen([path, "--new-window", url])
            return True
    return False


def _wait_for_new_windows(before_hwnds, timeout=12.0):
    """Waits for new top-level windows, then lets splash screens settle."""
    deadline = time.time() + timeout
    first_seen = None
    while time.time() < deadline:
        new = [w for w in _enum_windows() if w["hwnd"] not in before_hwnds]
        if new and first_seen is None:
            first_seen = time.time()
        if first_seen and time.time() - first_seen > 1.2:
            return [w for w in _enum_windows() if w["hwnd"] not in before_hwnds]
        time.sleep(0.25)
    return [w for w in _enum_windows() if w["hwnd"] not in before_hwnds]


# --------------------------------------------------------------------------------------
# Public actions (also exposed to Gemini as tools)
# --------------------------------------------------------------------------------------
def open_app_in_background(app_or_site: str) -> str:
    """Opens an app or website on the background virtual desktop (Desktop 2) so it doesn't disturb the current screen."""
    name = app_or_site.strip()
    key = name.lower()
    try:
        _vd(_ensure_bg)
    except Exception as e:
        return _explain(e)

    before = {w["hwnd"] for w in _enum_windows()}
    if _looks_like_site(key):
        url = KNOWN_SITES.get(key) or (name if name.startswith("http") else f"https://{name.lstrip('/')}")
        if not _launch_chrome_new_window(url):
            return "I couldn't find Chrome to open that in a separate window."
    else:
        result = open_application(name)
        if result.lower().startswith("could not"):
            return result

    new = _wait_for_new_windows(before)
    if not new:
        return (f"I launched {name}, but no new window appeared that I could move "
                "(it may have opened inside an existing window), so I left it where it is.")
    try:
        moved = _vd(lambda m: _move_windows(m, [w["hwnd"] for w in new], _ensure_bg(m)))
    except Exception as e:
        return _explain(e)
    if not moved:
        return f"{name} opened, but I couldn't move it to the background desktop."
    return f"Opened {name} in the background on desktop {BG_DESKTOP_NUMBER}. Say 'show {name}' when you want it."


def bring_background_app_to_screen(app_name: str = "all") -> str:
    """Moves an app (or everything) from the background desktop to the current screen and focuses it."""
    def job(m):
        current = m.VirtualDesktop.current()
        if current.number == BG_DESKTOP_NUMBER:
            return "already_there", []
        wins = _windows_on(m, BG_DESKTOP_NUMBER)
        sel = wins if _is_all(app_name) else _match(app_name, wins)
        if not sel:
            return "none", wins
        done = [w for w in sel if _move_windows(m, [w["hwnd"]], current)]
        if done:
            _focus(m, done[-1]["hwnd"])
        return "ok", done

    try:
        status, items = _vd(job)
    except Exception as e:
        return _explain(e)
    if status == "already_there":
        return "You're already on the background desktop. Say 'go back to desktop 1' to return."
    if status == "none":
        return "There's nothing in the background right now." if _is_all(app_name) or not items else \
            f"I couldn't find {app_name} in the background."
    names = ", ".join(sorted({(w['proc'].replace('.exe', '') or w['title']) for w in items})[:4])
    return f"Brought {names} to your screen."


def send_app_to_background(app_name: str) -> str:
    """Moves an app's windows from the current screen to the background desktop."""
    def job(m):
        current = m.VirtualDesktop.current()
        if current.number == BG_DESKTOP_NUMBER:
            return "on_bg", []
        wins = _windows_on(m, current.number)
        sel = _match(app_name, wins)
        if not sel:
            return "none", []
        target = _ensure_bg(m)
        done = [w for w in sel if _move_windows(m, [w["hwnd"]], target)]
        return "ok", done

    try:
        status, items = _vd(job)
    except Exception as e:
        return _explain(e)
    if status == "on_bg":
        return "You're on the background desktop right now. Go back to desktop 1 first."
    if status == "none" or not items:
        return f"I couldn't find an open {app_name} window on this screen."
    return f"Sent {app_name} to the background."


def list_background_apps() -> str:
    """Lists the windows currently on the background desktop."""
    try:
        items = _vd(lambda m: _windows_on(m, BG_DESKTOP_NUMBER))
    except Exception as e:
        return _explain(e)
    if not items:
        return "Nothing is running on the background desktop."
    shown = ", ".join(_friendly(w) for w in items[:6])
    more = f" and {len(items) - 6} more" if len(items) > 6 else ""
    return f"In the background: {shown}{more}."


def switch_virtual_desktop(number: int = 1) -> str:
    """Switches to a virtual desktop by its number (1 = main desktop, 2 = Charan's background desktop)."""
    number = int(number)

    def job(m):
        if number == BG_DESKTOP_NUMBER:
            _ensure_bg(m).go()
        elif 1 <= number <= len(m.get_virtual_desktops()):
            m.VirtualDesktop(number).go()
        else:
            return False
        return True

    try:
        ok = _vd(job)
    except Exception as e:
        return _explain(e)
    return f"Switched to desktop {number}." if ok else f"Desktop {number} doesn't exist."


# --------------------------------------------------------------------------------------
# Voice / text fast-path
# --------------------------------------------------------------------------------------
_BG = (r"(?:the\s+)?(?:background(?:\s+desktop)?|desktop\s*(?:2|two)|second\s+desktop|other\s+desktop|"
       r"virtual\s+desktop|back\s*ground)")
_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "1": 1, "2": 2, "3": 3, "4": 4}


def try_fast_path(prompt: str):
    p = re.sub(r"\s+", " ", prompt.lower().strip().rstrip(".?!,"))
    p = re.sub(r"^(?:please|charan|hey charan|can you|could you)\s+", "", p)

    m = re.match(rf"^(?:open|launch|start|run)\s+(.+?)\s+(?:in|on)\s+{_BG}$", p) \
        or re.match(rf"^(?:open|launch|start|run)\s+(.+?)\s+(?:silently|quietly)$", p) \
        or re.match(rf"^(?:in|on)\s+{_BG}\s*,?\s*(?:open|launch|start|run)\s+(.+)$", p)
    if m:
        return open_app_in_background(m.group(1).strip())

    if re.match(rf"^(?:show|bring|get|pull|restore|fetch)\s+(?:me\s+)?(?:everything|all(?:\s+(?:the\s+)?(?:apps|windows))?|"
                rf"(?:the\s+)?background\s+(?:apps|windows|stuff))(?:\s+(?:from\s+{_BG}|here|back|to\s+(?:the\s+)?screen))?$", p):
        return bring_background_app_to_screen("all")

    m = re.match(rf"^(?:show|bring|get|pull|restore|fetch)\s+(?:me\s+)?(?:the\s+)?(.+?)\s+"
                 rf"(?:from\s+{_BG}|(?:to|on)\s+(?:the\s+|my\s+)?(?:screen|front|foreground)|here|back)$", p)
    if m:
        return bring_background_app_to_screen(m.group(1).strip())

    m = re.match(rf"^(?:send|move|put|push|hide)\s+(.+?)\s+(?:to|in|into|on)\s+{_BG}$", p)
    if m:
        return send_app_to_background(m.group(1).strip())

    if re.search(rf"\b(?:what|list|show|which)\b.*\b(?:running|open|opened|apps|windows)\b.*\b{_BG}$", p) or \
            re.match(r"^(?:list|show)\s+(?:the\s+)?background\s+(?:apps|windows)$", p):
        return list_background_apps()

    m = re.match(rf"^(?:go|switch|jump|take me)\s+(?:back\s+)?to\s+(?:{_BG}|(?:the\s+)?desktop\s*(\w+)|"
                 r"(?:the\s+)?(?:main|first|home)\s+desktop)$", p)
    if m:
        if m.group(1):
            n = _NUM.get(m.group(1))
            return switch_virtual_desktop(n) if n else None
        if re.search(r"main|first|home", p):
            return switch_virtual_desktop(1)
        return switch_virtual_desktop(BG_DESKTOP_NUMBER)
    return None


# --------------------------------------------------------------------------------------
# Self-test:  python background_desktop.py
# --------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Charan background-desktop self-test (Notepad will open on Desktop 2, then come back)\n")
    print("1.", open_app_in_background("notepad"))
    time.sleep(2)
    print("2.", list_background_apps())
    time.sleep(2)
    print("3.", bring_background_app_to_screen("notepad"))
    time.sleep(2)
    print("4.", send_app_to_background("notepad"))
    time.sleep(1)
    print("5.", bring_background_app_to_screen("all"))
    print("\nIf these steps worked you can close the Notepad window.")
