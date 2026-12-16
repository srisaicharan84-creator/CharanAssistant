import time
from pathlib import Path
import numpy as np
import sounddevice as sd

PROFILE_PATH = Path(__file__).resolve().parent / "voice_profile.npz"
SAMPLE_RATE = 16000


def _extract_voiceprint(audio_int16: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray | None:
    """Computes a normalized log-Mel + spectral delta voiceprint vector from voiced frames."""
    x = audio_int16.astype(np.float32).flatten()
    if x.size < sr // 3:
        return None
    x = x / (np.max(np.abs(x)) + 1e-6)

    # Pre-emphasis filter to highlight vocal tract formants
    x = np.append(x[0], x[1:] - 0.97 * x[:-1])

    frame_len = 400   # 25 ms
    hop_len = 160     # 10 ms
    if x.size < frame_len * 4:
        return None

    num_frames = 1 + (x.size - frame_len) // hop_len
    indices = np.arange(frame_len)[None, :] + np.arange(num_frames)[:, None] * hop_len
    frames = x[indices] * np.hamming(frame_len)[None, :]

    energies = np.mean(frames ** 2, axis=1)
    voiced = frames[energies > np.percentile(energies, 35)]
    if voiced.shape[0] < 6:
        return None

    n_fft = 512
    mag = np.abs(np.fft.rfft(voiced, n=n_fft)) ** 2
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    mel_pts = np.linspace(0, 2595 * np.log10(1 + (sr / 2) / 700.0), 34)
    hz_pts = 700.0 * (10 ** (mel_pts / 2595.0) - 1.0)

    fb = np.zeros((32, mag.shape[1]), dtype=np.float32)
    for m in range(1, 33):
        left, center, right = hz_pts[m - 1], hz_pts[m], hz_pts[m + 1]
        up = (freqs >= left) & (freqs <= center)
        down = (freqs > center) & (freqs <= right)
        fb[m - 1, up] = (freqs[up] - left) / (center - left + 1e-6)
        fb[m - 1, down] = (right - freqs[down]) / (right - center + 1e-6)

    mel_spec = np.log(np.dot(mag, fb.T) + 1e-6)
    mel_spec -= np.mean(mel_spec, axis=1, keepdims=True)

    feat = np.concatenate([np.mean(mel_spec, axis=0), np.std(mel_spec, axis=0)])
    norm = np.linalg.norm(feat) + 1e-8
    return (feat / norm).astype(np.float32)


def is_enrolled() -> bool:
    return PROFILE_PATH.exists()


def verify_speaker(audio_int16: np.ndarray, threshold: float = 0.78) -> tuple[bool, float]:
    """Returns (is_owner, similarity_score). Passes all voices if not enrolled yet."""
    if not PROFILE_PATH.exists():
        return True, 1.0
    vec = _extract_voiceprint(audio_int16)
    if vec is None:
        return False, 0.0
    data = np.load(PROFILE_PATH)
    ref = data["embedding"]
    score = float(np.dot(vec, ref))
    return score >= threshold, score


def enroll_owner_voice(speak_fn=None) -> str:
    """Records 3 short voice samples from Charan and saves his voiceprint."""
    prompts = [
        "Lenovo, open my projects folder and check the system status.",
        "Hey Charan, set a timer for five minutes and clear the clipboard.",
        "Good evening, read my screen and close any unknown popup windows.",
    ]
    embeddings = []
    for idx, phrase in enumerate(prompts, start=1):
        if speak_fn:
            speak_fn(f"Sample {idx} of 3. Please say: {phrase}")
        time.sleep(0.3)
        rec = sd.rec(int(4.2 * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="int16")
        sd.wait()
        emb = _extract_voiceprint(rec)
        if emb is not None:
            embeddings.append(emb)

    if len(embeddings) < 2:
        return "Voice enrollment failed because audio was too quiet. Try again closer to the mic."

    master = np.mean(np.stack(embeddings, axis=0), axis=0)
    master /= (np.linalg.norm(master) + 1e-8)
    np.savez(PROFILE_PATH, embedding=master)
    return "Voice recognition enrolled! I will now respond only to your voice, Charan."


def reset_voice_profile() -> str:
    """Deletes saved voiceprint so anyone can use the assistant again."""
    if PROFILE_PATH.exists():
        PROFILE_PATH.unlink()
        return "Voice lock removed. Anyone can speak commands now."
    return "No voice profile was enrolled."
