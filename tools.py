import os
import re
import io
import time
import threading
import urllib.parse
import urllib.request
import webbrowser
import subprocess
from datetime import datetime
from pathlib import Path
import psutil
import pyttsx3
import pyautogui
import pygetwindow as gw
from google import genai
from google.genai import types

KNOWN_SITES = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "linkedin": "https://www.linkedin.com",
    "spotify": "https://open.spotify.com",
    "netflix": "https://www.netflix.com",
    "drive": "https://drive.google.com",
    "docs": "https://docs.google.com",
    "sheets": "https://sheets.google.com",
    "calendar": "https://calendar.google.com",
}

KNOWN_APPS = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "vs code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "visual": "code",
    "camera": "microsoft.windows.camera:",
    "notepad": "notepad",
    "calculator": "calc",
    "paint": "mspaint",
    "cmd": "cmd",
    "terminal": "wt",
    "powershell": "powershell",
    "explorer": "explorer",
    "file explorer": "explorer",
    "task manager": "taskmgr",
    "settings": "ms-settings:",
    "windows update": "ms-settings:windowsupdate",
    "wifi settings": "ms-settings:network-wifi",
    "storage settings": "ms-settings:storagesense",
    "apps settings": "ms-settings:appsfeatures",
    "clock": "ms-clock:",
    "alarms": "ms-clock:",
    "store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "word": "winword",
    "ms word": "winword",
    "microsoft word": "winword",
    "word document": "winword",
    "ms excel": "excel",
    "microsoft excel": "excel",
    "ms powerpoint": "powerpnt",
    "microsoft powerpoint": "powerpnt",
}

LAST_SCANNED_TABS: list[dict] = []
VISION_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen")

def _open_in_chrome(url: str):
    """Forces URLs to open in Google Chrome instead of Microsoft Edge."""
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for path in chrome_paths:
        if os.path.exists(path):
            subprocess.Popen([path, url])
            return
    try:
        subprocess.Popen(["cmd", "/c", "start", "chrome", url], shell=False)
    except Exception:
        webbrowser.open(url)

def speak(text: str):
    """Speaks text aloud cleanly using Windows SAPI5 TTS."""
    clean = text.replace("*", "").replace("#", "").replace("`", "").strip()
    if not clean:
        return
    try:
        engine = pyttsx3.init()
        engine.setProperty("rate", 185)
        engine.say(clean)
        engine.runAndWait()
        engine.stop()
    except Exception:
        pass

def analyze_screen(question: str = "What is currently on my screen? Summarize key details clearly.") -> str:
    """Captures the current Windows screen and uses Gemini Vision to read, explain, or debug what is visible."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return "No Gemini API key configured to read the screen."

    try:
        screenshot = pyautogui.screenshot()
        max_w = 1600
        if screenshot.width > max_w:
            ratio = max_w / screenshot.width
            screenshot = screenshot.resize((max_w, int(screenshot.height * ratio)))

        buf = io.BytesIO()
        screenshot.save(buf, format="JPEG", quality=85)
        img_bytes = buf.getvalue()

        vision_client = genai.Client(api_key=api_key)
        prompt = (
            f"You are Charan, a helpful Windows desktop assistant. "
            f"Look at this screenshot of the user's screen and answer concisely in 2-4 spoken sentences "
            f"without markdown formatting: {question}"
        )

        last_err = None
        for model_id in VISION_MODELS:
            try:
                res = vision_client.models.generate_content(
                    model=model_id,
                    contents=[
                        types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"),
                        prompt,
                    ],
                )
                return res.text.strip() if res.text else "I captured the screen, but couldn't read any clear text."
            except Exception as m_err:
                last_err = m_err
                if "404" in str(m_err) or "NOT_FOUND" in str(m_err):
                    continue
                raise

        return f"Could not read screen: {last_err}"
    except Exception as e:
        return f"Could not read screen: {e}"

def take_screenshot() -> str:
    """Saves a PNG screenshot to Pictures/Screenshots."""
    save_dir = Path.home() / "Pictures" / "Screenshots"
    save_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    out_path = save_dir / f"Screenshot_{ts}.png"
    img = pyautogui.screenshot()
    img.save(str(out_path))
    return f"Screenshot saved to Pictures/Screenshots as {out_path.name}."

def toggle_screen_recording(action: str = "toggle") -> str:
    """Starts or stops Windows Xbox Game Bar screen recording (Win+Alt+R)."""
    pyautogui.hotkey("win", "alt", "r")
    act = action.lower().strip()
    if "stop" in act:
        return "Stopped screen recording. Saved to Videos/Captures."
    if "start" in act:
        return "Started screen recording via Windows Game Bar. Say 'stop screen recording' when done."
    return "Toggled Windows screen recording (Win + Alt + R)."

def clear_clipboard() -> str:
    """Clears all text, files, and images currently stored in the Windows clipboard."""
    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $null"], check=False)
    return "Windows clipboard cleared."

def list_open_windows() -> str:
    """Lists all visible open desktop windows (e.g. VS Code, Chrome, File Explorer)."""
    ignore_titles = {"", "charan orb", "program manager", "windows input experience", "microsoft text input application"}
    open_list = []
    seen = set()

    for win in gw.getAllWindows():
        raw = win.title.strip()
        low = raw.lower()
        if not win.visible or low in ignore_titles:
            continue

        if "visual studio code" in low:
            proj = raw.split(" - ")[0].strip()
            label = f"VS Code ({proj})" if proj and "visual studio" not in proj.lower() else "VS Code"
        elif "google chrome" in low:
            tab = _summarize_tab_title(raw)
            label = f"Chrome ({tab})"
        else:
            label = raw.split(" - ")[-1].strip()[:32]

        if label not in seen:
            seen.add(label)
            open_list.append(label)

    if not open_list:
        return "No visible application windows are currently open."
    return f"Currently open windows ({len(open_list)}): {', '.join(open_list)}."

def snap_window(direction: str, window_name: str = "") -> str:
    """Moves/snaps the active window or a named window to left, right, up (maximize), or down (minimize/bottom)."""
    dir_low = direction.lower().strip()
    key_map = {
        "left": "left",
        "right": "right",
        "up": "up",
        "top": "up",
        "maximize": "up",
        "down": "down",
        "bottom": "down",
        "minimize": "down",
    }
    arrow = key_map.get(dir_low)
    if not arrow:
        return f"Unsupported direction '{direction}'. Use left, right, up, or bottom."

    target = window_name.lower().strip()
    if target in ("vs code", "vscode", "visual"):
        target = "visual studio code"

    if target and target not in ("this window", "window", "current window", "screen"):
        matches = [w for w in gw.getAllWindows() if target in w.title.lower() and w.visible]
        if not matches:
            return f"Could not find an open '{window_name}' window to move."
        win = matches[0]
        try:
            if win.isMinimized:
                win.restore()
            win.activate()
            time.sleep(0.25)
        except Exception:
            pass

    pyautogui.hotkey("win", arrow)
    who = window_name if window_name else "Active window"
    return f"Moved {who} {dir_low}."

def split_screen_windows(left_app: str, right_app: str) -> str:
    """Places left_app on the left half of the screen and right_app on the right half."""
    snap_window("left", left_app)
    time.sleep(0.45)
    snap_window("right", right_app)
    return f"Split screen: {left_app} on left, {right_app} on right."

def close_all_open_windows() -> str:
    """Closes all open user application windows cleanly while keeping desktop and Charan Orb intact."""
    ignore_titles = {"", "charan orb", "program manager", "settings", "windows input experience"}
    closed = 0
    for win in gw.getAllWindows():
        title_low = win.title.strip().lower()
        if title_low in ignore_titles or not win.visible:
            continue
        try:
            win.close()
            closed += 1
        except Exception:
            continue
    return f"Closed {closed} open window(s)." if closed else "No open user windows to close."

def manage_wifi(action: str = "list", network_name: str = "") -> str:
    """Scans available Wi-Fi networks or connects to a specified Wi-Fi profile."""
    act = action.lower().strip()
    if act == "connect" and network_name.strip():
        ssid = network_name.strip()
        res = subprocess.run(
            ["netsh", "wlan", "connect", f"name={ssid}"],
            capture_output=True, text=True, check=False
        )
        if res.returncode == 0:
            return f"Connecting to Wi-Fi network '{ssid}'."
        return f"Could not connect to '{ssid}'. Make sure it is a saved profile or open Wi-Fi Settings."

    res = subprocess.run(["netsh", "wlan", "show", "networks"], capture_output=True, text=True, check=False)
    ssids = []
    for line in res.stdout.splitlines():
        m = re.match(r"^\s*SSID\s+\d+\s*:\s*(.+)$", line)
        if m and m.group(1).strip():
            name = m.group(1).strip()
            if name not in ssids:
                ssids.append(name)

    cur = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, check=False)
    connected_to = ""
    for line in cur.stdout.splitlines():
        m = re.match(r"^\s*SSID\s*:\s*(.+)$", line)
        if m:
            connected_to = m.group(1).strip()
            break

    if not ssids:
        return "No Wi-Fi networks detected. Check if Wi-Fi is turned on."
    status = f"Connected to {connected_to}. " if connected_to else ""
    return f"{status}Available Wi-Fi networks: {', '.join(ssids[:8])}. Say 'connect to [name]' to switch."

def check_windows_updates() -> str:
    """Opens Windows Update settings and triggers an update scan."""
    os.startfile("ms-settings:windowsupdate")
    try:
        subprocess.Popen(["usoclient", "StartScan"], shell=False)
    except Exception:
        pass
    return "Opened Windows Update and started checking for updates."

def delete_file_to_recycle_bin(filename_query: str) -> str:
    """Finds a file matching filename_query and sends it safely to the Windows Recycle Bin."""
    q = filename_query.lower().strip()
    if not q or len(q) < 3:
        return "Specify a clearer filename to delete."

    search_roots = [
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path.home() / "OneDrive" / "Documents",
        Path.home() / "OneDrive" / "Desktop",
    ]
    for root in search_roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".venv")]
            for fname in filenames:
                if q in fname.lower():
                    full_path = os.path.join(dirpath, fname)
                    ps_cmd = (
                        f"Add-Type -AssemblyName Microsoft.VisualBasic; "
                        f"[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile("
                        f"'{full_path.replace(chr(39), chr(39)*2)}', 'OnlyErrorDialogs', 'SendToRecycleBin')"
                    )
                    subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=False)
                    return f"Moved '{fname}' to the Recycle Bin."
    return f"Could not find any file matching '{filename_query}' to delete."

def uninstall_application(app_name: str) -> str:
    """Uninstalls an installed Windows application via winget or opens Installed Apps settings."""
    target = app_name.strip()
    if not target:
        os.startfile("ms-settings:appsfeatures")
        return "Opened Installed Apps settings."
    res = subprocess.run(
        ["winget", "uninstall", "--name", target, "--silent", "--accept-source-agreements"],
        capture_output=True, text=True, check=False
    )
    if res.returncode == 0:
        return f"Uninstalled {target}."
    os.startfile("ms-settings:appsfeatures")
    return f"Could not auto-uninstall {target} silently; opened Installed Apps settings so you can remove it."

def open_website(site_or_url: str) -> str:
    """Opens a known website or URL in Google Chrome."""
    key = site_or_url.lower().strip()
    url = KNOWN_SITES.get(key)
    if not url:
        url = site_or_url if site_or_url.startswith(("http://", "https://")) else f"https://{key}"
    _open_in_chrome(url)
    return f"Opening {site_or_url} in Chrome."

def search_youtube(query: str) -> str:
    """Opens a YouTube search page in Google Chrome."""
    encoded = urllib.parse.quote_plus(query.strip())
    _open_in_chrome(f"https://www.youtube.com/results?search_query={encoded}")
    return f"Searching YouTube for {query}."

def _fetch_first_youtube_video_url(query: str) -> str | None:
    """Fetches the direct watch?v=... URL for the top YouTube search result without fragile screen clicks."""
    try:
        encoded = urllib.parse.quote_plus(query.strip())
        req = urllib.request.Request(
            f"https://www.youtube.com/results?search_query={encoded}",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        matches = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
        for vid in matches:
            return f"https://www.youtube.com/watch?v={vid}"
    except Exception:
        pass
    return None

def play_on_youtube(song_or_video: str) -> str:
    """Finds an open YouTube tab (active or background) and plays the song directly inside that same tab."""
    video_url = _fetch_first_youtube_video_url(song_or_video)
    fallback_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(song_or_video.strip())}"
    target_url = video_url or fallback_url

    chrome_wins = [w for w in gw.getAllWindows() if "chrome" in w.title.lower() and w.title.strip()]
    for win in chrome_wins:
        try:
            if win.isMinimized:
                win.restore()
            win.activate()
            time.sleep(0.3)

            first_raw = None
            for step in range(25):
                active = gw.getActiveWindow()
                raw = (active.title if active else win.title).strip()
                if "youtube" in raw.lower():
                    pyautogui.hotkey("ctrl", "l")
                    time.sleep(0.15)
                    pyautogui.write(target_url, interval=0.01)
                    pyautogui.press("enter")
                    return f"Playing {song_or_video} in your existing YouTube tab."

                if step == 0:
                    first_raw = raw
                elif raw == first_raw:
                    break

                pyautogui.hotkey("ctrl", "tab")
                time.sleep(0.24)
        except Exception:
            continue

    _open_in_chrome(target_url)
    return f"Playing {song_or_video} on YouTube."

def control_media_playback(action: str) -> str:
    """Controls system media playback (pause, resume, next, previous)."""
    act = action.lower().strip()
    if act in ("pause", "stop", "resume", "play"):
        pyautogui.press("playpause")
        return "Toggled playback."
    if act in ("next", "skip"):
        pyautogui.press("nexttrack")
        return "Skipped to next track."
    if act in ("previous", "prev"):
        pyautogui.press("prevtrack")
        return "Went to previous track."
    return f"Unknown media action: {action}"

def open_new_browser_tab(browser_name: str = "") -> str:
    """Focuses Chrome and opens a new tab with Ctrl+T."""
    for win in gw.getAllWindows():
        if "chrome" in win.title.lower():
            try:
                if win.isMinimized:
                    win.restore()
                win.activate()
                time.sleep(0.2)
                pyautogui.hotkey("ctrl", "t")
                return "Opened a new Chrome tab."
            except Exception:
                pass
    _open_in_chrome("https://www.google.com")
    return "Opened a new Chrome tab."

def _summarize_tab_title(raw_title: str) -> str:
    """Converts verbose Chrome window titles into short, clean spoken tab names."""
    title = raw_title
    for suffix in (" - Google Chrome", " - Microsoft Edge", " - Brave"):
        if title.endswith(suffix):
            title = title[: -len(suffix)].strip()

    title = re.sub(r"^\(\d+\)\s*", "", title).strip()
    low = title.lower()

    if "youtube" in low:
        clean_yt = re.sub(r"\s*-\s*youtube$", "", title, flags=re.IGNORECASE).strip()
        short_yt = clean_yt.split("|")[0].split("(")[0].strip()[:26]
        return f"YouTube ({short_yt})" if short_yt and short_yt.lower() != "youtube" else "YouTube"
    if "gmail" in low or "inbox" in low or "@gmail.com" in low:
        return "Gmail"
    if "github" in low:
        return "GitHub"
    if "chatgpt" in low:
        return "ChatGPT"
    if "gemini" in low:
        return "Gemini"
    if "whatsapp" in low:
        return "WhatsApp"
    if "google docs" in low:
        return "Google Docs"
    if "google sheets" in low:
        return "Google Sheets"
    if "google drive" in low:
        return "Google Drive"
    if "new tab" in low:
        return "New Tab"

    short = re.split(r"\s*[\|\-–]\s*", title)[0].strip()
    return short[:30] if short else "Chrome Tab"

def list_browser_tabs(browser_keyword: str = "chrome") -> str:
    """Scans all open Chrome windows and returns short, numbered tab names."""
    global LAST_SCANNED_TABS
    chrome_wins = [w for w in gw.getAllWindows() if "chrome" in w.title.lower() and w.title.strip()]
    if not chrome_wins:
        return "No open Chrome windows found."

    LAST_SCANNED_TABS = []
    seen_raw = set()

    for win in chrome_wins:
        try:
            if win.isMinimized:
                win.restore()
            win.activate()
            time.sleep(0.3)

            first_raw = None
            for step in range(25):
                active = gw.getActiveWindow()
                raw = (active.title if active else win.title).strip()
                if raw and raw not in seen_raw:
                    seen_raw.add(raw)
                    LAST_SCANNED_TABS.append({
                        "raw": raw,
                        "short": _summarize_tab_title(raw),
                    })

                if step == 0:
                    first_raw = raw
                elif raw == first_raw:
                    break

                pyautogui.hotkey("ctrl", "tab")
                time.sleep(0.26)
        except Exception:
            continue

    if not LAST_SCANNED_TABS:
        return "Could not read open Chrome tabs."

    numbered = ", ".join(f"{i+1}. {t['short']}" for i, t in enumerate(LAST_SCANNED_TABS))
    return f"Open Chrome tabs ({len(LAST_SCANNED_TABS)}): {numbered}."

def _close_specific_browser_tab(tab_query: str) -> str | None:
    """Closes a Chrome tab by number (e.g. '1', 'tab 2') or short keyword (e.g. 'youtube', 'gmail')."""
    chrome_wins = [w for w in gw.getAllWindows() if "chrome" in w.title.lower() and w.title.strip()]
    if not chrome_wins:
        return None

    kw = tab_query.lower().strip()
    target_raw = None

    num_match = re.search(r"\b(\d+)\b", kw)
    if num_match and LAST_SCANNED_TABS:
        idx = int(num_match.group(1)) - 1
        if 0 <= idx < len(LAST_SCANNED_TABS):
            target_raw = LAST_SCANNED_TABS[idx]["raw"].lower()

    aliases = {kw}
    if kw == "gmail":
        aliases.update({"inbox", "mail", "gmail"})
    elif kw in ("yt", "youtube"):
        aliases.add("youtube")
    elif kw in ("gpt", "chatgpt"):
        aliases.add("chatgpt")

    for win in chrome_wins:
        try:
            if win.isMinimized:
                win.restore()
            win.activate()
            time.sleep(0.3)

            first_raw = None
            for step in range(25):
                active = gw.getActiveWindow()
                raw = (active.title if active else win.title).strip()
                short_name = _summarize_tab_title(raw)
                raw_low = raw.lower()
                short_low = short_name.lower()

                matched = (target_raw and raw_low == target_raw) or any(
                    a in raw_low or a in short_low for a in aliases if len(a) >= 2
                )
                if matched:
                    pyautogui.hotkey("ctrl", "w")
                    return f"Closed {short_name} tab in Chrome."

                if step == 0:
                    first_raw = raw
                elif raw == first_raw:
                    break

                pyautogui.hotkey("ctrl", "tab")
                time.sleep(0.26)
        except Exception:
            continue

    return f"Could not find an open '{tab_query}' tab in Chrome."

def control_window(window_name: str, action: str) -> str:
    """Minimizes, maximizes, restores, or closes a window or a specific Chrome tab."""
    act = action.lower().strip()
    target = window_name.lower().strip()

    if target in ("vs code", "vscode", "visual"):
        target = "visual studio code"

    if act in ("close", "exit", "quit") and ("tab" in target or "in chrome" in target):
        tab_kw = (
            target.replace("in chrome", "")
            .replace("in browser", "")
            .replace("tab", "")
            .strip()
        )
        if tab_kw:
            res = _close_specific_browser_tab(tab_kw)
            if res:
                return res

    if act in ("close", "exit", "quit") and target not in ("chrome", "google chrome", "edge", "microsoft edge", "visual studio code"):
        res = _close_specific_browser_tab(target)
        if res and res.startswith("Closed"):
            return res

    matches = [w for w in gw.getAllWindows() if target in w.title.lower() and w.title.strip()]
    if not matches:
        return f"No open {window_name} window found."

    win = matches[0]
    try:
        if act in ("minimise", "minimize", "collapse", "hide"):
            win.minimize()
            return f"Minimized {window_name}."
        if act in ("maximise", "maximize", "expand"):
            win.maximize()
            return f"Maximized {window_name}."
        if act == "restore":
            win.restore()
            return f"Restored {window_name}."
        if act in ("close", "exit", "quit"):
            win.close()
            return f"Closed {window_name}."
    except Exception as e:
        return f"Could not {action} {window_name}: {e}"
    return f"Unsupported action: {action}"

def open_application(app_name: str) -> str:
    """Launches a local Windows application, UWP app (Camera/Store), or Windows Settings page."""
    key = app_name.lower().strip()
    cmd = KNOWN_APPS.get(key, key)
    try:
        if ":" in cmd:
            os.startfile(cmd)
        else:
            subprocess.Popen(f"start \"\" {cmd}", shell=True)
        return f"Opening {app_name}."
    except Exception as e:
        return f"Could not open {app_name}: {e}"

def find_and_open_file(filename_query: str) -> str:
    """Searches user folders and drives for a file matching filename_query and opens it."""
    q = filename_query.lower().strip()
    search_roots = [
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path.home() / "OneDrive" / "Documents",
        Path.home() / "OneDrive" / "Desktop",
    ]
    for drive_letter in ["D:\\", "E:\\"]:
        if os.path.exists(drive_letter):
            search_roots.append(Path(drive_letter))

    for root in search_roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".venv", "Windows", "Program Files")]
            for fname in filenames:
                if q in fname.lower():
                    full_path = os.path.join(dirpath, fname)
                    os.startfile(full_path)
                    return f"Opened {fname}."
    return f"Could not find any file matching {filename_query}."

def get_system_health(query: str = "") -> str:
    """Reports CPU, RAM, disk storage, and top memory-consuming processes offline."""
    cpu = psutil.cpu_percent(interval=0.4)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    procs = sorted(psutil.process_iter(["name", "memory_info"]), key=lambda p: p.info["memory_info"].rss if p.info["memory_info"] else 0, reverse=True)
    top_apps = ", ".join(p.info["name"].replace(".exe", "") for p in procs[:3] if p.info["name"])
    return (
        f"CPU: {cpu}% | RAM: {ram.percent}% ({ram.used // (1024**3)}/{ram.total // (1024**3)} GB) | "
        f"C Drive free: {disk.free // (1024**3)} GB | Top apps: {top_apps}."
    )

def system_power_action(command: str) -> str:
    """Executes Windows lock, sign out, restart, or shutdown commands."""
    c = command.lower()
    if "lock" in c:
        subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"])
        return "Locking laptop."
    if "sign out" in c or "switch user" in c or "change user" in c:
        subprocess.run(["shutdown", "/l"])
        return "Signing out."
    if "restart" in c or "reboot" in c:
        subprocess.Popen(["shutdown", "/r", "/t", "5"])
        return "Restarting in 5 seconds."
    if "shutdown" in c or "power off" in c:
        subprocess.Popen(["shutdown", "/s", "/t", "5"])
        return "Shutting down in 5 seconds."
    return "Unknown power command."

def type_text_on_screen(text: str) -> str:
    """Types text into the currently active window."""
    pyautogui.write(text, interval=0.02)
    return "Typed text."

def press_keyboard_shortcut(keys: str) -> str:
    """Presses a keyboard shortcut like 'ctrl+c' or 'alt+tab'."""
    parts = [k.strip().lower() for k in keys.replace("-", "+").split("+") if k.strip()]
    if parts:
        pyautogui.hotkey(*parts)
        return f"Pressed {keys}."
    return "No keys provided."

def set_timer_or_reminder(seconds: int, message: str = "Time is up!") -> str:
    """Runs a background countdown timer and speaks the reminder when done."""
    def _wait():
        time.sleep(max(1, int(seconds)))
        speak(f"Reminder: {message}")
    threading.Thread(target=_wait, daemon=True).start()
    return f"Timer set for {seconds} seconds."