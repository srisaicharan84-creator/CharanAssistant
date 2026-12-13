"""
voice_check.py - finds out WHY Charan can't hear you.

Run from the CharanAssistant folder (with the .venv active):
    python voice_check.py            # test the default microphone
    python voice_check.py 3          # test input device number 3
    python voice_check.py --scan     # keep talking: tests every input device and shows which one hears you
"""
import io
import sys
import time
import wave
import urllib.request

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
MIC_GAIN = 2.4  # same gain ui_bar.py applies


def list_devices():
    print("\n=== Input devices ===")
    default_in = sd.default.device[0]
    seen = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            mark = "  <-- DEFAULT" if i == default_in else ""
            print(f"  [{i}] {d['name']}  ({sd.query_hostapis(d['hostapi'])['name']}){mark}")
            seen.append(i)
    if not seen:
        print("  No input devices found! Check Windows Settings > System > Sound > Input.")
    return seen


def measure(device, seconds):
    """Returns (rms_per_block, raw_int16_audio)."""
    block = int(SAMPLE_RATE * 0.2)
    levels, frames = [], []
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=block, device=device) as s:
        end = time.time() + seconds
        while time.time() < end:
            data, _ = s.read(block)
            boosted = np.clip(data.astype(np.float32) * MIC_GAIN, -32768, 32767).astype(np.int16)
            rms = float(np.sqrt(np.mean(boosted.astype(np.float32) ** 2)))
            levels.append(rms)
            frames.append(boosted)
            bar = "#" * min(60, int(rms / 40))
            print(f"\r  level {int(rms):5d} {bar:<60}", end="", flush=True)
    print()
    return levels, np.concatenate(frames, axis=0)


def scan(devices):
    print("\nKeep talking normally ('testing one two three') while each device is tested for 2 seconds...\n")
    results = []
    for i in devices:
        name = sd.query_devices(i)["name"]
        try:
            levels, _ = measure(i, 2.0)
            results.append((max(levels), i, name))
        except Exception as e:
            print(f"  [{i}] {name}: could not open ({e})")
    print("\n=== Loudest devices (use the top one) ===")
    for peak, i, name in sorted(results, reverse=True)[:5]:
        print(f"  device {i}: peak level {int(peak)}  -  {name}")
    if results:
        best = max(results)[1]
        print(f"\nPut this line in your .env file:\n    CHARAN_MIC_DEVICE={best}")


def check_internet():
    print("\n=== Internet / Google speech service ===")
    try:
        urllib.request.urlopen("https://www.google.com", timeout=5)
        print("  OK - internet reachable")
        return True
    except Exception as e:
        print(f"  FAILED - {e}\n  Charan's speech recognition needs internet. Text commands work offline, voice does not.")
        return False


def main():
    args = sys.argv[1:]
    devices = list_devices()
    if "--scan" in args:
        scan(devices)
        return

    device = int(args[0]) if args and args[0].isdigit() else None
    online = check_internet()

    print(f"\n=== Recording 5 seconds from {'default mic' if device is None else 'device ' + str(device)} ===")
    print("Speak now:  'Hey Charan, open notepad'")
    try:
        levels, audio = measure(device, 5.0)
    except Exception as e:
        print(f"\nCOULD NOT OPEN THE MICROPHONE: {e}")
        print("Fix: Windows Settings > Privacy & security > Microphone > turn ON 'Let desktop apps access your microphone'.")
        print("Also close apps that lock the mic, or pick another device number from the list above.")
        return

    quiet = float(np.percentile(levels, 20))
    loud = float(np.percentile(levels, 95))
    print(f"\n  quiet level ~{int(quiet)}   speech level ~{int(loud)}   (max {int(max(levels))})")

    if max(levels) < 60:
        print("\nRESULT: the mic is basically silent. It is muted, the wrong device is selected, or Windows blocks mic access.")
        print("Run:  python voice_check.py --scan   to find the device that actually hears you.")
        return
    if loud < 150:
        print("\nRESULT: the mic works but is VERY quiet. Raise the input volume in Windows Sound settings (aim for 80-100%),")
        print("or move closer. Charan now auto-adjusts its threshold, but a quiet mic still hurts recognition.")
    elif quiet > 400:
        print("\nRESULT: the room/mic is noisy (high background level). Use a headset mic or reduce fan/background noise.")
    else:
        print("\nRESULT: microphone level looks healthy.")

    if not online:
        return

    print("\n=== Speech recognition test ===")
    try:
        import speech_recognition as sr

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(audio.tobytes())
        buf.seek(0)
        rec = sr.Recognizer()
        with sr.AudioFile(buf) as src:
            data = rec.record(src)
        try:
            text = rec.recognize_google(data, language="en-IN")
            print(f"  Heard: {text!r}")
            low = text.lower()
            if not any(w in low for w in ("charan", "sharan", "karan", "saran", "charon", "jarvis", "assistant", "sharon")):
                print("  (No wake word in that text - Charan only reacts if you start with 'Hey Charan'.)")
        except sr.UnknownValueError:
            print("  Audio reached Google but no words were understood (too quiet / too noisy / too short).")
        except sr.RequestError as e:
            print(f"  Speech service error: {e}")
    except ImportError:
        print("  speech_recognition is not installed in this environment.")


if __name__ == "__main__":
    main()
