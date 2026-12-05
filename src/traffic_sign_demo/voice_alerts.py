from __future__ import annotations

from array import array
from dataclasses import dataclass
import logging
from pathlib import Path
import wave

logger = logging.getLogger(__name__)
_CLIPS = Path(__file__).resolve().parents[2] / "assets" / "voice_vi"
_GOOGLE_CLIPS = _CLIPS.with_name("voice_google")


@dataclass(frozen=True)
class ClipTiming:
    wav_seconds: float
    slot_seconds: float


def _play_spoken_clip(class_id: int) -> ClipTiming:
    filename = f"{class_id:02}.wav"
    google = _GOOGLE_CLIPS / filename
    if google.is_file():
        try:
            return _start_wav(google, check_tail=True)
        except (OSError, RuntimeError, wave.Error, EOFError):
            logger.warning("Google voice clip %s failed. Playing the eSpeak fallback.", filename)
    return _start_wav(_CLIPS / filename, check_tail=False)


def _clip_timing(clip: wave.Wave_read, *, check_tail: bool) -> ClipTiming:
    frames, rate = clip.getnframes(), clip.getframerate()
    full = frames / rate
    if full <= 0:
        raise wave.Error("Empty voice clip")
    if not check_tail or clip.getnchannels() != 1 or clip.getsampwidth() != 2:
        return ClipTiming(full, full)
    # These Google clips have a low-level MP3 noise floor after speech.
    # Only release the slot after 170 ms below roughly -66 dBFS, and only
    # when an audible sample was found inside the inspected final second.
    tail_frames = min(rate, frames)
    clip.setpos(frames - tail_frames)
    samples = array("h", clip.readframes(tail_frames))
    if len(samples) != tail_frames:
        raise wave.Error("Truncated voice clip")
    quiet_frames = next((i for i, sample in enumerate(reversed(samples)) if abs(sample) >= 16), 0)
    releasable = max(0, quiet_frames / rate - 0.17)
    return ClipTiming(full, full - releasable)


def _start_wav(path: Path, *, check_tail: bool) -> ClipTiming:
    import winsound

    with wave.open(str(path), "rb") as clip:
        timing = _clip_timing(clip, check_tail=check_tail)
    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    return timing


def _stop_clip() -> None:
    import winsound

    winsound.PlaySound(None, 0)
