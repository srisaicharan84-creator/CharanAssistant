import ctypes
from ctypes import wintypes
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
WORKSPACE_DIR = Path(__file__).resolve().parent / "ai_projects"
DOWNLOADS_DIR = Path.home() / "Downloads"

_user32 = ctypes.windll.user32
_pending_permission: dict | None = None

# Human-priority cursor control state
_cursor_active = False
_cursor_abort = False
_expected_pos = (0, 0)
_cursor_lock = threading.Lock()


def enable_dpi_awareness():
    """Aligns GetSystemMetrics, SetCursorPos, and mss physical pixels on Windows 11."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                _user32.SetProcessDPIAware()
            except Exception:
                pass


def _get_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def release_cursor_control(reason: str = "voice") -> str:
    """Immediately aborts any AI cursor action, releases mouse buttons, and returns control to Charan."""
    global _cursor_active, _cursor_abort
    _cursor_abort = True
    _cursor_active = False
    try:
        # Release left & right mouse buttons if a drag was in progress
        _user32.mouse_event(0x0004, 0, 0, 0, 0)
        _user32.mouse_event(0x0010, 0, 0, 0, 0)
    except Exception:
        pass
    return "Controls back to you."


def _start_human_mouse_watcher(on_yield_callback=None):
    """Watches at 33 Hz while AI moves/drags/scrolls; yields the instant Charan touches the mouse."""
    def _watch():
        global _cursor_active, _cursor_abort
        while _cursor_active and not _cursor_abort:
            cx, cy = _get_pos()
            ex, ey = _expected_pos
            if abs(cx - ex) > 6 or abs(cy - ey) > 6:
                msg = release_cursor_control("mouse_touch")
                if on_yield_callback:
                    try:
                        on_yield_callback(msg)
                    except Exception:
                        pass
                return
            time.sleep(0.03)

    threading.Thread(target=_watch, daemon=True).start()


def smart_cursor_control(
    action: str = "click",
    x: int = 0,
    y: int = 0,
    x2: int = 0,
    y2: int = 0,
    scroll_amount: int = 0,
    on_yield_callback=None,
) -> str:
    """Moves, clicks, selects (drags), or scrolls with instant human-touch priority."""
    global _cursor_active, _cursor_abort, _expected_pos

    with _cursor_lock:
        act = (action or "click").lower().strip()
        tx, ty = int(x), int(y)

        _cursor_abort = False
        _cursor_active = True
        sx, sy = _get_pos()
        _expected_pos = (sx, sy)
        _start_human_mouse_watcher(on_yield_callback=on_yield_callback)

        def _glide(gx: int, gy: int, steps: int = 14) -> bool:
            global _expected_pos
            start_x, start_y = _get_pos()
            _expected_pos = (start_x, start_y)
            for i in range(1, steps + 1):
                if _cursor_abort:
                    return False
                cx, cy = _get_pos()
                ex, ey = _expected_pos
                if abs(cx - ex) > 6 or abs(cy - ey) > 6:
                    release_cursor_control("mouse_touch")
                    return False
                t = i / steps
                ease = t * t * (3 - 2 * t)
                nx = int(round(start_x + (gx - start_x) * ease))
                ny = int(round(start_y + (gy - start_y) * ease))
                _expected_pos = (nx, ny)
                _user32.SetCursorPos(nx, ny)
                time.sleep(0.01)
            return not _cursor_abort

        try:
            if act in ("scroll", "scroll_down", "scroll_up"):
                if tx > 0 or ty > 0:
                    if not _glide(tx, ty):
                        return "Controls back to you."
                if act == "scroll_up":
                    amt = abs(int(scroll_amount)) if scroll_amount else 480
                elif act == "scroll_down":
                    amt = -abs(int(scroll_amount)) if scroll_amount else -480
                else:
                    amt = int(scroll_amount) if scroll_amount else -480
                _user32.mouse_event(0x0800, 0, 0, amt, 0)
                return f"Scrolled {'up' if amt > 0 else 'down'}."

            if act in ("drag", "select"):
                if not _glide(tx, ty):
                    return "Controls back to you."
                if _cursor_abort:
                    return "Controls back to you."
                _user32.mouse_event(0x0002, 0, 0, 0, 0)
                time.sleep(0.04)
                ok = _glide(int(x2), int(y2), steps=20)
                _user32.mouse_event(0x0004, 0, 0, 0, 0)
                if not ok or _cursor_abort:
                    return "Controls back to you."
                return f"Selected from ({tx}, {ty}) to ({int(x2)}, {int(y2)})."

            if not _glide(tx, ty):
                return "Controls back to you."
            if _cursor_abort:
                return "Controls back to you."

            if act == "move":
                return f"Moved cursor to ({tx}, {ty})."
            if act == "right_click":
                _user32.mouse_event(0x0008, 0, 0, 0, 0)
                _user32.mouse_event(0x0010, 0, 0, 0, 0)
                return f"Right-clicked at ({tx}, {ty})."
            if act == "double_click":
                for _ in range(2):
                    _user32.mouse_event(0x0002, 0, 0, 0, 0)
                    _user32.mouse_event(0x0004, 0, 0, 0, 0)
                    time.sleep(0.04)
                return f"Double-clicked at ({tx}, {ty})."

            _user32.mouse_event(0x0002, 0, 0, 0, 0)
            _user32.mouse_event(0x0004, 0, 0, 0, 0)
            return f"Clicked at ({tx}, {ty})."
        finally:
            _cursor_active = False


def close_single_browser_tab(target_hint: str = "", press_shortcut_fn=None) -> str:
    """Closes ONLY the active or matching browser tab via Ctrl+W instead of killing Chrome."""
    hint = (target_hint or "").strip()
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
$wshell = New-Object -ComObject WScript.Shell
$browsers = Get-Process chrome,msedge,brave -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowHandle -ne 0 }}
if (-not $browsers) {{
    Write-Output "NO_BROWSER"
    exit
}}
$hint = "{hint.replace('"', '')}"
$matched = $null
if ($hint -ne "") {{
    $matched = $browsers | Where-Object {{ $_.MainWindowTitle -like "*$hint*" }} | Select-Object -First 1
}}
if (-not $matched) {{
    $matched = $browsers | Select-Object -First 1
}}
$wshell.AppActivate($matched.Id) | Out-Null
Start-Sleep -Milliseconds 180
[System.Windows.Forms.SendKeys]::SendWait("^w")
Write-Output ("CLOSED_TAB:" + $matched.MainWindowTitle)
"""
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=NO_WINDOW,
        )
        out = (res.stdout or "").strip()
        if "NO_BROWSER" in out:
            return "No open browser window found."
        if "CLOSED_TAB:" in out:
            return f"Closed the {hint or 'current'} browser tab."
    except Exception:
        pass

    if press_shortcut_fn:
        press_shortcut_fn("ctrl+w")
        return f"Closed the {hint or 'current'} tab."
    return "Sent Ctrl+W to close the current tab."


def _clean_for_speech(text: str) -> str:
    """Strips Markdown and code symbols so TTS reads natural English instead of 'underscore' or 'asterisk'."""
    t = re.sub(r"```[\s\S]*?```", " code block ", text)
    t = re.sub(r"`([^`]+)`", r"\1", t)
    t = re.sub(r"https?://\S+", " link ", t)
    t = re.sub(r"[*_#~>|\\]+", " ", t)
    t = re.sub(r"(?<=\w)_(?=\w)", " ", t)
    t = t.replace("_", " ").replace("/", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def write_and_run_code(
    filename: str,
    code: str,
    run_after_saving: bool = True,
    folder: str = "",
) -> str:
    """Writes code (Python, HTML, JS, C, C++, etc.) to a file and optionally executes it silently."""
    base_dir = Path(folder).expanduser() if folder else WORKSPACE_DIR
    base_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    target = base_dir / safe_name
    target.write_text(code, encoding="utf-8")

    if not run_after_saving:
        return f"Saved code to {target}."

    ext = target.suffix.lower()
    if ext == ".py":
        proc = subprocess.run(
            ["python", str(target)],
            cwd=str(base_dir),
            capture_output=True,
            text=True,
            timeout=25,
            creationflags=NO_WINDOW,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode == 0:
            return f"Ran {safe_name} successfully.\nOutput:\n{out[:900] or '(no console output)'}"
        return f"Saved {safe_name}, but hit an error:\n{err[:900]}"

    if ext in (".html", ".htm"):
        webbrowser.open(target.as_uri())
        return f"Saved {safe_name} and opened it in your browser."

    return f"Saved {safe_name} in {base_dir}."


def request_web_or_download_permission(
    action_type: str,
    url: str,
    save_filename: str = "",
    reason: str = "",
) -> str:
    """Queues a website visit or file download and asks Charan for explicit voice/text permission first."""
    global _pending_permission
    act = (action_type or "visit").lower().strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url.lstrip("/")

    _pending_permission = {
        "action_type": act,
        "url": url,
        "save_filename": save_filename.strip(),
        "expires": time.time() + 120.0,
    }
    label = "download a file from" if "download" in act else "open"
    why = f" ({reason})" if reason else ""
    return (
        f"Permission required: Should I {label} {url}{why}? "
        "Say 'Yes, proceed' to allow or 'Cancel' to block."
    )


def handle_permission_reply(user_text: str) -> str | None:
    """Checks if the user is approving or denying a pending web/download permission request."""
    global _pending_permission
    if not _pending_permission:
        return None
    if time.time() > _pending_permission["expires"]:
        _pending_permission = None
        return None

    low = re.sub(r"\s+", " ", user_text.lower().strip().rstrip(".?!,"))
    if re.match(r"^(?:yes|yeah|yep|ok|okay|sure|allow|approve|proceed|go ahead|do it|confirm)\b", low):
        req = _pending_permission
        _pending_permission = None
        return _execute_approved_web_action(req)

    if re.match(r"^(?:no|nope|cancel|stop|deny|block|don't|do not)\b", low):
        _pending_permission = None
        return "Blocked. Cancelled the website and download request."

    return None


def _execute_approved_web_action(req: dict) -> str:
    url = req["url"]
    if "download" in req["action_type"]:
        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
        parsed_name = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).name
        fname = req["save_filename"] or parsed_name or f"download_{int(time.time())}.bin"
        dest = DOWNLOADS_DIR / Path(fname).name
        try:
            opener = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(opener, timeout=30) as resp, open(dest, "wb") as f:
                f.write(resp.read())
            return f"Downloaded {dest.name} to your Downloads folder."
        except Exception as e:
            webbrowser.open(url)
            return f"Direct download failed ({e}), so I opened the link in your browser instead."

    webbrowser.open(url)
    return f"Opened {url} in your browser."
