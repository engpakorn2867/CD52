"""Speech-to-text with faster-whisper (runs locally)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Callable

from .config import settings
from .models import Segment, Word


def load_wav(wav_path: Path):
    """Read the 16 kHz mono 16-bit WAV made by audio.to_wav_16k_mono as float32 samples.

    Passing samples (instead of a path) keeps faster-whisper from decoding the file with
    PyAV, whose API changes between releases (PyAV 15+ breaks faster-whisper 1.2's decoder).
    """
    import wave

    import numpy as np

    with wave.open(str(wav_path), "rb") as wf:
        if wf.getframerate() != 16000 or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise ValueError("expected 16 kHz mono 16-bit WAV")
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def _resolve_device() -> tuple[str, str]:
    device = settings.device
    if device == "auto":
        try:
            import torch

            device = "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            device = "cpu"
    compute_type = "float16" if device == "cuda" else "int8"
    return device, compute_type


@lru_cache(maxsize=2)
def _load_model(name: str):
    from faster_whisper import WhisperModel

    device, compute_type = _resolve_device()
    return WhisperModel(name, device=device, compute_type=compute_type)


def pick_model(language: str | None, model_name: str | None = None) -> str:
    """The model a job runs on: the one picked for the job, else the Thai model for Thai, else the default."""
    if model_name:
        return model_name
    if language == "th" and settings.whisper_model_th.lower() not in ("off", "none"):
        return settings.whisper_model_th
    return settings.whisper_model


def transcribe(
    wav_path: Path,
    language: str | None = None,
    model_name: str | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> tuple[list[Segment], str, float]:
    """Return (segments, detected_language, duration)."""
    model = _load_model(pick_model(language, model_name))
    raw_segments, info = model.transcribe(
        load_wav(wav_path),
        language=language or None,
        word_timestamps=True,
        vad_filter=True,
        beam_size=5,
    )
    segments: list[Segment] = []
    duration = float(info.duration or 0.0)
    for seg in raw_segments:  # generator — transcription happens while iterating
        words = [Word(start=w.start, end=w.end, text=w.word) for w in (seg.words or [])]
        segments.append(Segment(start=seg.start, end=seg.end, text=seg.text.strip(), words=words))
        if on_progress and duration:
            on_progress(min(seg.end / duration, 1.0))
    return segments, info.language, duration
