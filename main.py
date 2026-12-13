import os
import re
import time
from dotenv import load_dotenv

load_dotenv(override=True)

import io
import wave
import threading
import sounddevice as sd
import speech_recognition as sr
from google import genai
from google.genai import types
from tools import (
    speak,
    KNOWN_SITES,
    KNOWN_APPS,
    open_website,
    search_youtube,
    play_on_youtube,
    control_media_playback,
    open_new_browser_tab,
    control_window,
    open_application,
    find_and_open_file,
    type_text_on_screen,
    press_keyboard_shortcut,
    set_timer_or_reminder,
)

ASSISTANT_NAME = "Charan"
WAKE_WORDS = ["charan", "hey charan", "ok charan", "hi charan"]
SAMPLE_RATE = 16000

api_key = os.environ.get("GEMINI_API_KEY")
if not api_key:
    raise ValueError("GEMINI_API_KEY not found in .env file.")

client = genai.Client(api_key=api_key)

SYSTEM_PROMPT = """
You are Charan, a personal Windows 11 laptop assistant.
You have tools to open websites, play videos on YouTube (`play_on_youtube`), search YouTube (`search_youtube`), pause/stop/resume/skip playing songs or videos (`control_media_playback`), open new browser tabs (`open_new_browser_tab`), minimize/maximize/close specific app windows (`control_window`), launch apps (`open_application`), search/open files, type text, press shortcuts, and set timers/reminders.
- When asked to pause, stop, resume, mute, or skip a playing song or YouTube video, ALWAYS call `control_media_playback(action)`.
- When asked to minimize, collapse, maximize, restore, or close any app, ALWAYS call `control_window(app_name, action)`.
- When asked to "play <song/video>", call `play_on_youtube`. When asked to "search <query> on youtube", call `search_youtube`.
- Convert minutes or hours into seconds when calling `set_timer_or_reminder`.
- Keep spoken answers brief and direct.
"""

ALL_TOOLS = [
    open_website,
    search_youtube,
    play_on_youtube,
    control_media_playback,
    open_new_browser_tab,
    control_window,
    open_application,
    find_and_open_file,
    type_text_on_screen,
    press_keyboard_shortcut,
    set_timer_or_reminder,
]

chat = client.chats.create(
    model="gemini-3.5-flash-lite",
    config=types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=ALL_TOOLS,
    ),
)

is_speaking = False

def safe_speak(text: str):
    global is_speaking
    is_speaking = True
    try:
        speak(text)
    finally:
        time.sleep(0.4)
        is_speaking = False

def try_local_fast_path(prompt: str) -> str | None:
    """Executes common commands locally in 0ms without spending Gemini API quota."""
    p = prompt.lower().strip()

    # 0. Media playback controls (handles 'pause song', 'pasue song', 'pause currently playing song in youtube')
    if re.search(r"\b(stop|pause|pasue)\b", p) and (len(p.split()) <= 2 or re.search(r"\b(song|music|video|youtube|playing|it)\b", p)):
        return control_media_playback("pause")
    if re.search(r"\b(resume|continue|unpause)\b", p):
        return control_media_playback("resume")
    if re.search(r"\b(next|skip)\b.*\b(song|music|video|track)\b", p):
        return control_media_playback("next")

    # 1. Window controls
    win_match = re.match(r"^(minimise|minimize|collapse|hide|maximise|maximize|expand|restore|close|exit|quit)\s+(.+)$", p)
    if win_match:
        return control_window(win_match.group(2).strip(), win_match.group(1))

    # 2. New browser tab
    tab_match = re.match(r"^open\s+(?:a\s+)?new\s+tab(?:\s+in\s+(.+))?$", p)
    if tab_match:
        return open_new_browser_tab(tab_match.group(1) or "")

    # 3. Play directly on YouTube: matches "play <song> in youtube" OR "play <song> song"
    play_yt_match = re.match(r"^play\s+(.+?)(?:\s+(?:on|in)\s+youtube)?$", p)
    if play_yt_match and play_yt_match.group(1).strip() not in KNOWN_APPS:
        return play_on_youtube(play_yt_match.group(1))

    # 4. Search on YouTube
    search_yt_match = re.match(r"^search\s+(.+?)\s+(?:on|in)\s+youtube$", p)
    if search_yt_match:
        return search_youtube(search_yt_match.group(1))

    # 5. Open website or app
    open_match = re.match(r"^open\s+(.+)$", p)
    if open_match:
        target = open_match.group(1).strip()
        if target in KNOWN_SITES or "." in target:
            return open_website(target)
        if target in KNOWN_APPS:
            return open_application(target)

    # 6. Type text
    type_match = re.match(r"^type\s+(.+)$", prompt.strip(), re.IGNORECASE)
    if type_match:
        return type_text_on_screen(type_match.group(1))

    return None

def record_audio_chunk(duration_sec: float) -> sr.AudioData:
    recording = sd.rec(
        int(duration_sec * SAMPLE_RATE),
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
    )
    sd.wait()

    wav_buffer = io.BytesIO()
    with wave.open(wav_buffer, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(recording.tobytes())

    wav_buffer.seek(0)
    recognizer = sr.Recognizer()
    with sr.AudioFile(wav_buffer) as source:
        return recognizer.record(source)

def process_command(user_prompt: str):
    cleaned = user_prompt.strip()
    if not cleaned or any(ord(ch) < 32 for ch in cleaned) or "^" in cleaned:
        return

    local_result = try_local_fast_path(cleaned)
    if local_result:
        safe_speak(local_result)
        return

    try:
        response = chat.send_message(cleaned)
        if response.text:
            safe_speak(response.text)
    except Exception as e:
        err_msg = str(e)
        if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
            safe_speak("I hit the free API rate limit of 15 requests per minute. Please wait 60 seconds and try again.")
        elif "503" in err_msg or "UNAVAILABLE" in err_msg:
            safe_speak("Gemini servers are temporarily busy. Please try again in a few seconds.")
        else:
            safe_speak(f"Error: {err_msg}")

def background_voice_listener():
    recognizer = sr.Recognizer()
    while True:
        if is_speaking:
            time.sleep(0.2)
            continue
        try:
            audio = record_audio_chunk(3.5)
            if is_speaking:
                continue
            heard = recognizer.recognize_google(audio, language="en-IN").lower()

            for wake in WAKE_WORDS:
                if wake in heard:
                    command = heard.split(wake, 1)[1].strip()
                    if command:
                        print(f"\n[Voice -> Charan]: {command}")
                        process_command(command)
                    else:
                        safe_speak("Yes? What do you need?")
                        cmd_audio = record_audio_chunk(5.0)
                        command = recognizer.recognize_google(cmd_audio, language="en-IN")
                        print(f"\n[Voice -> Charan]: {command}")
                        process_command(command)
                    break
        except Exception:
            continue

if __name__ == "__main__":
    safe_speak("Charan is online. Say 'Hey Charan' or type a command below.")
    threading.Thread(target=background_voice_listener, daemon=True).start()

    while True:
        user_input = input("\nCommand for Charan (or 'exit'): ").strip()
        if user_input.lower() in ["exit", "quit"]:
            safe_speak("Charan signing off. Goodbye!")
            break
        elif user_input:
            process_command(user_input)