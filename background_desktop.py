"""
background_desktop.py - runs apps on Desktop 2 silently, reads/copies lines from Desktop 2
without switching away from Desktop 1, brings apps to screen on request, returns to Desktop 1
without closing, or closes background work and returns to Desktop 1 when requested.
"""
import ctypes
import io
import os
import queue
import re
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
from ctypes import wintypes
from struct import calcsize, pack

import psutil
from PIL import Image

try:
    from google import genai
    from google.genai import types as genai_types
except Exception:
    genai = None
    genai_types = None

try:
    from tools import KNOWN_APPS, KNOWN_SITES, open_application
except Exception:
    KNOWN_APPS, KNOWN_SITES = {}, {}

    def open_application(name):
        subprocess.Popen(f'start "" {name}', shell=True)
        return f"Opening {name}."

BG_DESKTOP_NUMBER = 2
WM_CLOSE = 0x0010

_user32 = ctypes.windll.user32 if os.name == "nt" else None
_gdi32 = ctypes.windll.gdi32 if os.name == "nt" else None
_kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None

if _kernel32 is not None and _user32 is not None:
    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = wintypes.LPVOID
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL

_IGNORED_TITLES = {"", "program manager", "default ime", "msctfime ui", "windows input experience"}


def _set_clipboard_utf16(text: str):
    """64-bit safe Windows clipboard writer."""
    if _user32 is None or _kernel32 is None or not text:
        return
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    data = text.encode("utf-16-le") + b"\x00\x00"
    h_mem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h_mem:
        return
    ptr = _kernel32.GlobalLock(h_mem)
    if not ptr:
        return
    ctypes.memmove(ptr, data, len(data))
    _kernel32.GlobalUnlock(h_mem)
    if _user32.OpenClipboard(0):
        try:
            _user32.EmptyClipboard()
            _user32.SetClipboardData(CF_UNICODETEXT, h_mem)
        finally:
            _user32.CloseClipboard()


def _enum_windows():
    if _user32 is None:
        return []
    out = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            if _user32.GetWindow(hwnd, 4):
                return True
            if _user32.GetWindowLongW(hwnd, -20) & 0x80:
                return True
            n = _user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            _user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if title.lower() in _IGNORED_TITLES or title.startswith(("Charan", "Lenovo")):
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
    return name.lower().strip() in (
        "", "all", "everything", "all apps", "all windows", "background apps",
        "background windows", "background stuff", "background work", "them", "it all",
    )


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


def _ensure_bg(m):
    for _ in range(4):
        if len(m.get_virtual_desktops()) >= BG_DESKTOP_NUMBER:
            break
        m.VirtualDesktop.create()
        time.sleep(0.15)
    if len(m.get_virtual_desktops()) < BG_DESKTOP_NUMBER:
        raise RuntimeError("Could not create Desktop 2. Press Win+Ctrl+D once, then try again.")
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


_CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]


def _looks_like_site(key: str) -> bool:
    return (
        key in KNOWN_SITES
        or bool(re.match(r"^(https?://|www\.)", key))
        or bool(re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", key))
    )


def _launch_chrome_new_window(url: str) -> bool:
    for path in _CHROME_PATHS:
        if os.path.exists(path):
            subprocess.Popen([path, "--new-window", url])
            return True
    return False


def _wait_for_new_windows(before_hwnds, timeout=10.0):
    deadline = time.time() + timeout
    first_seen = None
    while time.time() < deadline:
        new = [w for w in _enum_windows() if w["hwnd"] not in before_hwnds]
        if new and first_seen is None:
            first_seen = time.time()
        if first_seen and time.time() - first_seen > 0.9:
            return [w for w in _enum_windows() if w["hwnd"] not in before_hwnds]
        time.sleep(0.2)
    return [w for w in _enum_windows() if w["hwnd"] not in before_hwnds]


# --------------------------------------------------------------------------------------
# Silent Desktop 2 Text Extraction (UIA + Off-Screen PrintWindow Vision Fallback)
# --------------------------------------------------------------------------------------
def _extract_uia_text_by_hwnd(hwnd: int) -> str:
    """Reads text controls from an occluded Desktop 2 window using Windows UI Automation with thread-safe COM."""
    try:
        ctypes.windll.ole32.CoInitialize(None)
    except Exception:
        pass
    try:
        from pywinauto import Application
        app = Application(backend="uia").connect(handle=hwnd, timeout=4)
        win = app.window(handle=hwnd)
        chunks = []
        for ctrl_type in ("Document", "Edit", "Text"):
            try:
                for ctrl in win.descendants(control_type=ctrl_type):
                    val = ""
                    try:
                        val = ctrl.iface_value.CurrentValue
                    except Exception:
                        pass
                    if not val:
                        try:
                            val = ctrl.window_text()
                        except Exception:
                            pass
                    if val and val.strip() and val.strip() not in chunks:
                        chunks.append(val.strip())
            except Exception:
                continue
        return "\n".join(chunks).strip()
    except Exception:
        return ""
    finally:
        try:
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass


def _capture_hwnd_image(hwnd: int):
    """Captures an off-screen Desktop 2 window bitmap via PrintWindow(PW_RENDERFULLCONTENT)."""
    if _user32 is None or _gdi32 is None or _user32.IsIconic(hwnd):
        return None
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w <= 10 or h <= 10:
        return None

    dc = _user32.GetWindowDC(hwnd)
    mem_dc = _gdi32.CreateCompatibleDC(dc)
    bmp = _gdi32.CreateCompatibleBitmap(dc, w, h)
    old_obj = _gdi32.SelectObject(mem_dc, bmp)
    try:
        PW_RENDERFULLCONTENT = 2
        ok = _user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            _user32.PrintWindow(hwnd, mem_dc, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        bmi = ctypes.c_buffer(
            pack("IiiHHIIiiII", calcsize("IiiHHIIiiII"), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        )
        _gdi32.GetDIBits(mem_dc, bmp, 0, h, ctypes.byref(buf), ctypes.byref(bmi), 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX")
    except Exception:
        return None
    finally:
        _gdi32.SelectObject(mem_dc, old_obj)
        _gdi32.DeleteObject(bmp)
        _gdi32.DeleteDC(mem_dc)
        _user32.ReleaseDC(hwnd, dc)


def _filter_or_extract_lines(raw_text: str, query: str) -> str:
    """Uses Gemini or keyword matching to extract the exact requested lines from raw window text."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if api_key and genai is not None and query and query.lower() not in ("all", "everything", "read", "text"):
        try:
            client = genai.Client(api_key=api_key)
            prompt = (
                f"Extract ONLY the exact lines or text matching this request from the background window content below. "
                f"Do not add commentary or markdown fences unless part of the text.\n"
                f"Request: {query}\n\nWindow Content:\n{raw_text[:12000]}"
            )
            for model_id in ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"):
                try:
                    resp = client.models.generate_content(model=model_id, contents=prompt)
                    if resp and resp.text:
                        return resp.text.strip()
                except Exception:
                    continue
        except Exception:
            pass

    if query and query.lower() not in ("all", "everything", "read", "text"):
        keywords = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
        matched = [ln for ln in raw_text.splitlines() if any(k in ln.lower() for k in keywords)]
        if matched:
            return "\n".join(matched)
    return raw_text


def _vision_read_background_image(img, query: str) -> str:
    """Uses Gemini Vision to read/extract specific lines from an off-screen Desktop 2 window image."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key or genai is None or genai_types is None:
        return ""
    client = genai.Client(api_key=api_key)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    prompt = (
        f"Read this background window screenshot. {query or 'Transcribe all visible text cleanly.'} "
        "Return ONLY the extracted lines/text with no extra commentary."
    )
    for model_id in ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"):
        try:
            resp = client.models.generate_content(
                model=model_id,
                contents=[
                    genai_types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png"),
                    prompt,
                ],
            )
            if resp and resp.text:
                return resp.text.strip()
        except Exception:
            continue
    return ""


def read_or_copy_from_background(app_name: str = "", query: str = "", copy_to_clipboard: bool = True) -> str:
    """Reads text or extracts specific lines from an app running on Desktop 2 WITHOUT switching away from Desktop 1,
    and copies the extracted lines to the clipboard when copy_to_clipboard is True."""
    try:
        bg_wins = _vd(lambda m: _windows_on(m, BG_DESKTOP_NUMBER))
    except Exception as e:
        return _explain(e)

    if not bg_wins:
        return "Nothing is running on the background desktop (Desktop 2) right now."

    sel = bg_wins if _is_all(app_name) else _match(app_name, bg_wins)
    if not sel:
        return f"I couldn't find '{app_name}' running on Desktop 2."

    target = sel[-1]
    hwnd = target["hwnd"]
    label = target["proc"].replace(".exe", "") or target["title"]

    raw_text = _extract_uia_text_by_hwnd(hwnd)
    if raw_text and len(raw_text) >= 4:
        extracted = _filter_or_extract_lines(raw_text, query)
    else:
        img = _capture_hwnd_image(hwnd)
        if img is None:
            return f"I found {label} on Desktop 2, but couldn't read its text silently (it may be minimized)."
        extracted = _vision_read_background_image(img, query)

    if not extracted:
        return f"I checked {label} on Desktop 2, but couldn't find matching text."

    if copy_to_clipboard:
        _set_clipboard_utf16(extracted)
        preview = extracted if len(extracted) <= 180 else extracted[:177] + "..."
        return f"Copied from {label} on Desktop 2 without switching desktops:\n{preview}"

    preview = extracted if len(extracted) <= 320 else extracted[:317] + "..."
    return f"From {label} on Desktop 2:\n{preview}"


# --------------------------------------------------------------------------------------
# Public virtual desktop actions
# --------------------------------------------------------------------------------------
def open_app_in_background(app_or_site: str) -> str:
    """Opens an app or website on the background virtual desktop (Desktop 2) without disturbing Desktop 1."""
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
        return (
            f"I launched {name}, but no new window appeared that I could move "
            "(it may have opened inside an existing window), so I left it where it is."
        )
    try:
        moved = _vd(lambda m: _move_windows(m, [w["hwnd"] for w in new], _ensure_bg(m)))
    except Exception as e:
        return _explain(e)
    if not moved:
        return f"{name} opened, but I couldn't move it to the background desktop."
    return f"Opened {name} in the background on desktop {BG_DESKTOP_NUMBER}. Say 'show {name}' when you want it."


def bring_background_app_to_screen(app_name: str = "all") -> str:
    """Moves an app (or all background work) from Desktop 2 onto your active screen and focuses it."""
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
        return "You're already on the background desktop. Say 'direct me to my previous work' to return to desktop 1."
    if status == "none":
        return "There's nothing running in the background right now." if _is_all(app_name) or not items else \
            f"I couldn't find {app_name} in the background."
    names = ", ".join(sorted({(w["proc"].replace(".exe", "") or w["title"]) for w in items})[:4])
    return f"Brought {names} to your screen."


def send_app_to_background(app_name: str) -> str:
    """Moves an open app from the current screen to Desktop 2 without closing it."""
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
        return "You're on the background desktop right now. Say 'direct me to my previous work' first."
    if status == "none" or not items:
        return f"I couldn't find an open {app_name} window on this screen."
    return f"Sent {app_name} to the background without closing it."


def list_background_apps() -> str:
    """Lists all windows currently running on the background desktop (Desktop 2)."""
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
    """Switches to Desktop 1 (your main work) or Desktop 2 (background desktop) WITHOUT closing any background work."""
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
    if not ok:
        return f"Desktop {number} doesn't exist."
    if number == 1:
        return "Returned to your main work on desktop 1. Your background apps are still running on desktop 2."
    return f"Switched to background desktop {number}."


def close_background_work_and_return(app_name: str = "all") -> str:
    """Closes background apps on Desktop 2 (only when explicitly asked to close) and returns you to Desktop 1."""
    def job(m):
        wins = _windows_on(m, BG_DESKTOP_NUMBER)
        sel = wins if _is_all(app_name) else _match(app_name, wins)
        closed = 0
        for w in sel:
            try:
                _user32.PostMessageW(w["hwnd"], WM_CLOSE, 0, 0)
                closed += 1
            except Exception:
                pass
        if len(m.get_virtual_desktops()) >= 1:
            m.VirtualDesktop(1).go()
        return closed

    try:
        closed_count = _vd(job)
    except Exception as e:
        return _explain(e)
    if closed_count == 0:
        return "Returned to desktop 1. No matching background windows were open to close."
    return f"Closed {closed_count} background window(s) and returned you to your previous work on desktop 1."


# --------------------------------------------------------------------------------------
# Voice / text fast-path
# --------------------------------------------------------------------------------------
_BG = (
    r"(?:the\s+)?(?:background(?:\s+(?:desktop|work|space))?|desktop\s*(?:2|two)|second\s+desktop|"
    r"other\s+desktop|virtual\s+desktop|back\s*ground)"
)
_PREV = r"(?:previous\s+(?:desktop|work|screen|space)|main\s+desktop|first\s+desktop|home\s+desktop|desktop\s*(?:1|one)|my\s+work)"
_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "1": 1, "2": 2, "3": 3, "4": 4}


def try_fast_path(prompt: str):
    p = re.sub(r"\s+", " ", prompt.lower().strip().rstrip(".?!,"))
    p = re.sub(r"^(?:please|lenovo|hey lenovo|assistant|hey assistant|charan|hey charan|chara|can you|could you)\s+", "", p)

    # 0. Read or copy lines from an app on Desktop 2 without switching away from Desktop 1
    m_rc = re.match(
        rf"^(read|copy)\s+(?:(?:the\s+)?(.+?)\s+)?from\s+(?:the\s+)?(.+?)\s+(?:in|on)\s+{_BG}$",
        p,
    )
    if m_rc:
        is_copy = m_rc.group(1) == "copy"
        query_part = (m_rc.group(2) or "").strip()
        app_part = (m_rc.group(3) or "").strip()
        return read_or_copy_from_background(app_name=app_part, query=query_part, copy_to_clipboard=is_copy)

    # 1. Explicit CLOSE background work + return to Desktop 1
    if re.search(r"\bclose\b.*\b(?:background(?:\s+work|\s+apps|\s+windows)?|desktop\s*(?:2|two))\b", p):
        m_specific = re.search(r"\bclose\s+(.+?)\s+(?:in|on|from)\s+(?:the\s+)?(?:background|desktop\s*(?:2|two))\b", p)
        target = m_specific.group(1).strip() if m_specific else "all"
        return close_background_work_and_return(target)

    # 2. Direct me back to previous work / Desktop 1 WITHOUT closing background work
    if re.search(rf"\b(?:direct\s+me\s+to|go\s+(?:back\s+)?to|switch\s+(?:back\s+)?to|return\s+to|take\s+me\s+(?:back\s+)?to|back\s+to)\s+(?:my\s+)?{_PREV}\b", p):
        return switch_virtual_desktop(1)

    # 3. Open in background
    m = (
        re.match(rf"^(?:open|launch|start|run|do)\s+(.+?)\s+(?:in|on)\s+{_BG}$", p)
        or re.match(rf"^(?:open|launch|start|run)\s+(.+?)\s+(?:silently|quietly)$", p)
        or re.match(rf"^(?:in|on)\s+{_BG}\s*,?\s*(?:open|launch|start|run)\s+(.+)$", p)
    )
    if m:
        return open_app_in_background(m.group(1).strip())

    # 4. Show / bring background work to current screen
    if re.match(
        rf"^(?:show|bring|get|pull|restore|fetch)\s+(?:me\s+)?(?:everything|all(?:\s+(?:the\s+)?(?:apps|windows|work))?|"
        rf"(?:the\s+)?background\s+(?:apps|windows|stuff|work)|it)(?:\s+(?:from\s+{_BG}|here|back|to\s+(?:the\s+|my\s+)?screen))?$",
        p,
    ):
        return bring_background_app_to_screen("all")

    m = re.match(
        rf"^(?:show|bring|get|pull|restore|fetch)\s+(?:me\s+)?(?:the\s+)?(.+?)\s+"
        rf"(?:from\s+{_BG}|(?:to|on)\s+(?:the\s+|my\s+)?(?:screen|front|foreground)|here|back)$",
        p,
    )
    if m:
        return bring_background_app_to_screen(m.group(1).strip())

    # 5. Send active app to background without closing
    m = re.match(rf"^(?:send|move|put|push|hide)\s+(.+?)\s+(?:to|in|into|on)\s+{_BG}$", p)
    if m:
        return send_app_to_background(m.group(1).strip())

    # 6. List background apps
    if (
        re.search(rf"\b(?:what|list|show|which)\b.*\b(?:running|open|opened|apps|windows|work)\b.*\b{_BG}$", p)
        or re.match(r"^(?:list|show)\s+(?:the\s+)?background\s+(?:apps|windows|work)$", p)
    ):
        return list_background_apps()

    # 7. Switch virtual desktop
    m = re.match(
        rf"^(?:go|switch|jump|take me|direct me)\s+(?:back\s+)?to\s+(?:{_BG}|(?:the\s+)?desktop\s*(\w+)|"
        r"(?:the\s+)?(?:main|first|home|previous)\s+(?:desktop|work))$",
        p,
    )
    if m:
        if m.group(1):
            n = _NUM.get(m.group(1))
            return switch_virtual_desktop(n) if n else None
        if re.search(r"main|first|home|previous", p):
            return switch_virtual_desktop(1)
        return switch_virtual_desktop(BG_DESKTOP_NUMBER)
    return None