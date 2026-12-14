"""Speaker diarization (who spoke when) with pyannote.audio."""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

from .config import settings
from .models import Segment, SpeakerTurn

log = logging.getLogger(__name__)

# pyannote.audio 4 sends usage metrics to pyannote.ai unless told not to. Meeting audio
# is private, so keep it off unless the user opts in by setting the variable themselves.
os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "false")


class DiarizationUnavailable(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _load_pipeline():
    if not settings.hf_token:
        raise DiarizationUnavailable(
            "ยังไม่ได้ตั้งค่า HF_TOKEN สำหรับ pyannote (ดูวิธีตั้งค่าใน README)"
        )
    try:
        import torch
        from pyannote.audio import Pipeline
    except ImportError as exc:
        raise DiarizationUnavailable("ยังไม่ได้ติดตั้ง pyannote.audio") from exc

    try:
        pipeline = Pipeline.from_pretrained(settings.diarization_model, token=settings.hf_token)
    except TypeError:  # pyannote.audio 3.x names the argument differently
        pipeline = Pipeline.from_pretrained(settings.diarization_model, use_auth_token=settings.hf_token)
    if pipeline is None:
        raise DiarizationUnavailable(
            f"โหลดโมเดล {settings.diarization_model} ไม่ได้ — ต้องกดยอมรับเงื่อนไขของโมเดลบน Hugging Face ก่อน"
        )
    if settings.device in ("auto", "cuda") and torch.cuda.is_available():
        pipeline.to(torch.device("cuda"))
    return pipeline


def diarize(
    wav_path: Path,
    num_speakers: int | None = None,
    min_speakers: int | None = None,
    max_speakers: int | None = None,
) -> list[SpeakerTurn]:
    pipeline = _load_pipeline()
    kwargs = {}
    if num_speakers:
        kwargs["num_speakers"] = num_speakers
    else:
        if min_speakers:
            kwargs["min_speakers"] = min_speakers
        if max_speakers:
            kwargs["max_speakers"] = max_speakers
    annotation = pipeline(str(wav_path), **kwargs)
    # pyannote >= 3.3 may wrap the annotation in an output object
    annotation = getattr(annotation, "speaker_diarization", annotation)
    turns = [
        SpeakerTurn(start=turn.start, end=turn.end, speaker=label)
        for turn, _, label in annotation.itertracks(yield_label=True)
    ]
    turns.sort(key=lambda t: t.start)
    return turns


# ---------------------------------------------------------------------------
# Fallback: no Hugging Face token needed.
#
# The pyannote diarization pipelines are gated (they need HF_TOKEN). The speaker
# embedding model below is not, so without a token we cut the speech Whisper found
# into short windows, embed each window and cluster the embeddings. It is less
# precise than the full pipeline at overlaps and very short turns, but it tells
# speakers apart without any account setup.

EMBEDDING_MODEL = "pyannote/wespeaker-voxceleb-resnet34-LM"
WINDOW = 3.0  # seconds of audio per embedding
HOP = 1.5
MIN_WINDOW = 0.5
# Cosine distance above which two clusters are treated as different speakers.
# Tuned on real Thai phone-call audio: 0.6 split one speaker into many on a 10-minute
# clip, 0.9 merged the two speakers; 0.75 found both with ~92% of windows right.
CLUSTER_THRESHOLD = 0.75
# Clusters with fewer windows than this (at least 2, or this share of all windows)
# are folded into the nearest larger one: a cough or a noisy window is not a speaker.
MIN_CLUSTER_WINDOWS = 2
MIN_CLUSTER_SHARE = 0.03


@lru_cache(maxsize=1)
def _load_embedder():
    try:
        import torch
        from pyannote.audio import Inference, Model
    except ImportError as exc:
        raise DiarizationUnavailable("ยังไม่ได้ติดตั้ง pyannote.audio") from exc
    model = Model.from_pretrained(EMBEDDING_MODEL, token=settings.hf_token or None)
    if model is None:
        raise DiarizationUnavailable(f"โหลดโมเดล {EMBEDDING_MODEL} ไม่ได้")
    device = "cuda" if settings.device in ("auto", "cuda") and torch.cuda.is_available() else "cpu"
    return Inference(model, window="whole", device=torch.device(device))


def speech_windows(segments: list[Segment]) -> list[tuple[float, float]]:
    """Split the speech regions into overlapping windows of about WINDOW seconds."""
    windows: list[tuple[float, float]] = []
    for seg in segments:
        start, end = seg.start, seg.end
        if end - start < MIN_WINDOW:
            continue
        t = start
        while True:
            w_end = min(t + WINDOW, end)
            if w_end - t >= MIN_WINDOW:
                windows.append((t, w_end))
            if w_end >= end:
                break
            t += HOP
    return windows


def cluster_embeddings(
    embeddings,
    num_speakers: int | None = None,
    min_speakers: int | None = None,
    max_speakers: int | None = None,
    threshold: float = CLUSTER_THRESHOLD,
) -> list[int]:
    import numpy as np
    from sklearn.cluster import AgglomerativeClustering

    x = np.asarray(embeddings, dtype=np.float32)
    n = len(x)
    if n == 0:
        return []
    if n == 1 or num_speakers == 1:
        return [0] * n
    x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-8)

    def fit(**kw) -> list[int]:
        return AgglomerativeClustering(metric="cosine", linkage="average", **kw).fit_predict(x).tolist()

    if num_speakers:
        return fit(n_clusters=min(num_speakers, n))
    labels = _absorb_small_clusters(x, fit(n_clusters=None, distance_threshold=threshold))
    k = len(set(labels))
    lo, hi = min_speakers or 1, min(max_speakers or n, n)
    if k < lo or k > hi:
        labels = fit(n_clusters=max(lo, min(k, hi)))
    return labels


def _absorb_small_clusters(x, labels: list[int]) -> list[int]:
    """Move windows of tiny clusters (a cough, a noisy window) to the closest big cluster."""
    import numpy as np

    labels_arr = np.asarray(labels)
    ids, counts = np.unique(labels_arr, return_counts=True)
    min_size = max(MIN_CLUSTER_WINDOWS, int(MIN_CLUSTER_SHARE * len(labels)))
    big = [i for i, c in zip(ids, counts) if c >= min_size]
    if not big or len(big) == len(ids):
        return labels
    centroids = np.stack([x[labels_arr == i].mean(axis=0) for i in big])
    centroids /= np.maximum(np.linalg.norm(centroids, axis=1, keepdims=True), 1e-8)
    for idx in np.where(~np.isin(labels_arr, big))[0]:
        labels_arr[idx] = big[int(np.argmax(centroids @ x[idx]))]
    # renumber 0..k-1 in order of first appearance
    order = {old: new for new, old in enumerate(dict.fromkeys(labels_arr.tolist()))}
    return [order[label] for label in labels_arr.tolist()]


def turns_from_windows(windows: list[tuple[float, float]], labels: list[int]) -> list[SpeakerTurn]:
    """Give each window the span up to the midpoint of its neighbours, then merge runs."""
    turns: list[SpeakerTurn] = []
    for i, ((start, end), label) in enumerate(zip(windows, labels)):
        if i > 0 and windows[i - 1][1] > start:
            start = (start + windows[i - 1][1]) / 2
        if i + 1 < len(windows) and windows[i + 1][0] < end:
            end = (end + windows[i + 1][0]) / 2
        speaker = f"SPEAKER_{label:02d}"
        if turns and turns[-1].speaker == speaker and start - turns[-1].end < 0.5:
            turns[-1].end = end
        else:
            turns.append(SpeakerTurn(start=start, end=end, speaker=speaker))
    return turns


def diarize_by_embeddings(
    wav_path: Path,
    segments: list[Segment],
    num_speakers: int | None = None,
    min_speakers: int | None = None,
    max_speakers: int | None = None,
) -> list[SpeakerTurn]:
    from pyannote.core import Segment as Span

    windows = speech_windows(segments)
    if not windows:
        return []
    embedder = _load_embedder()
    embeddings = [embedder.crop(str(wav_path), Span(s, e)) for s, e in windows]
    labels = cluster_embeddings(embeddings, num_speakers, min_speakers, max_speakers)
    return turns_from_windows(windows, labels)
