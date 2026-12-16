import os
import re
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
import subprocess

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
WORKSPACE_DIR = Path(__file__).resolve().parent / "ai_projects"
DOWNLOADS_DIR = Path.home() / "Downloads"

_pending_permission: dict | None = None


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
