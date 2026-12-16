"""
phone_link.py - talk to Charan from your phone through a private Telegram bot.

Setup (one time, 2 minutes):
  1. In Telegram open @BotFather -> /newbot -> copy the token.
  2. Message your new bot once, then open @userinfobot to get YOUR numeric id.
  3. Add to .env:   TELEGRAM_BOT_TOKEN=123456:ABC...      TELEGRAM_CHAT_ID=123456789
Only the chat id(s) you list can talk to Charan; everyone else is ignored.

Phone commands:  any normal Charan command, plus /screenshot  /status  /help
For safety these are BLOCKED from the phone: shutdown/restart/lock/sign out, delete/uninstall, typing, clicking,
clipboard, WhatsApp/email sending, exiting Charan. Gemini is also limited to a read-only tool list for phone commands.
"""
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ALLOWED = {int(x) for x in re.findall(r"-?\d+", os.environ.get("TELEGRAM_CHAT_ID", ""))}
BLOCKED = re.compile(
    r"\b(shut\s?down|power\s?off|restart|reboot|sign\s?out|log\s?off|lock|hibernate|sleep|delete|remove|uninstall|erase|wipe|"
    r"format|type|press|send|compose|draft|close all|kill|clear history|clear clipboard|whatsapp|click|drag|scroll|"
    r"paste|copy|exit|quit|terminate|goodbye|close yourself|go silent|enroll|voice lock|voice profile|uninstall)\b", re.I)


def enabled() -> bool:
    return bool(TOKEN and ALLOWED)


def _api(method: str, payload: dict = None, timeout: int = 60):
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}",
                                 data=json.dumps(payload or {}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def send_text(chat_id: int, text: str):
    for i in range(0, max(1, len(text)), 3500):
        try:
            _api("sendMessage", {"chat_id": chat_id, "text": text[i:i + 3500]}, 20)
        except Exception as e:
            print(f"[PHONE] send failed: {e}")


def send_photo(chat_id: int, png: bytes, caption: str = ""):
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'.encode(),
             f'--{boundary}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'.encode(),
             f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="screen.png"\r\n'
             f'Content-Type: image/png\r\n\r\n'.encode(), png, f"\r\n--{boundary}--\r\n".encode()]
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendPhoto", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        urllib.request.urlopen(req, timeout=40).read()
    except Exception as e:
        send_text(chat_id, f"Couldn't send the screenshot: {e}")


def is_blocked(text: str) -> bool:
    return bool(BLOCKED.search(text))


def start(handler, screenshot_fn=None, status_fn=None, log=print):
    """handler(text) -> reply string (runs the command like a typed one). Returns True if the bridge started."""
    if not enabled():
        return False

    def loop():
        offset, backoff = None, 2
        log("Phone link started (Telegram)")
        try:
            send_text(next(iter(ALLOWED)), "Charan is online. Send a command, /screenshot or /status.")
        except Exception:
            pass
        while True:
            try:
                data = _api("getUpdates", {"timeout": 50, "offset": offset, "allowed_updates": ["message"]}, 65)
                backoff = 2
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or {}
                    chat_id = (msg.get("chat") or {}).get("id")
                    sender = (msg.get("from") or {}).get("id")
                    text = (msg.get("text") or "").strip()
                    if chat_id not in ALLOWED or sender not in ALLOWED:
                        log(f"Phone link ignored a message from {sender}")
                        continue
                    if not text:
                        continue
                    threading.Thread(target=_handle, args=(chat_id, text), daemon=True).start()
            except Exception as e:
                log(f"Phone link error: {type(e).__name__}: {e}")
                time.sleep(backoff)
                backoff = min(60, backoff * 2)

    def _handle(chat_id, text):
        low = text.lower()
        try:
            if low in ("/start", "/help"):
                send_text(chat_id, "Send any Charan command (e.g. 'what's my battery', 'set a timer for 10 minutes', "
                                   "'good morning'), or /screenshot, /status.")
            elif low == "/screenshot":
                if screenshot_fn:
                    send_photo(chat_id, screenshot_fn(), "Your screen right now")
            elif low == "/status":
                send_text(chat_id, status_fn() if status_fn else "No status available.")
            elif is_blocked(text):
                send_text(chat_id, "That command is disabled from the phone for safety.")
            else:
                send_text(chat_id, handler(text) or "Done.")
        except Exception as e:
            send_text(chat_id, f"Error: {e}")

    threading.Thread(target=loop, daemon=True).start()
    return True
