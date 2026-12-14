import numpy as np

from audio_analyzer import diarize
from audio_analyzer.models import Segment


def _voices(rng, centers, counts):
    rows = [c + 0.05 * rng.standard_normal(len(c)) for c, n in zip(centers, counts) for _ in range(n)]
    return np.array(rows)


def test_speech_windows_cover_segments_and_skip_tiny_ones():
    windows = diarize.speech_windows([Segment(0, 4, "a"), Segment(5, 5.2, "b"), Segment(6, 7, "c")])
    assert windows[0] == (0, 3.0)
    assert windows[-1] == (6, 7)
    assert all(e - s >= diarize.MIN_WINDOW for s, e in windows)
    assert not any(s >= 5 and e <= 5.2 for s, e in windows)


def test_cluster_embeddings_finds_two_voices_and_absorbs_outlier():
    rng = np.random.default_rng(0)
    a, b, odd = (rng.standard_normal(256) for _ in range(3))
    x = np.vstack([_voices(rng, [a, b], [6, 5]), odd[None, :]])
    labels = diarize.cluster_embeddings(x)
    assert len(set(labels)) == 2
    assert len(set(labels[:6])) == 1 and len(set(labels[6:11])) == 1 and labels[0] != labels[6]


def test_cluster_embeddings_respects_speaker_count():
    rng = np.random.default_rng(1)
    a, b, c = (rng.standard_normal(64) for _ in range(3))
    x = _voices(rng, [a, b, c], [4, 4, 4])
    assert len(set(diarize.cluster_embeddings(x, num_speakers=2))) == 2
    assert len(set(diarize.cluster_embeddings(x, max_speakers=2))) == 2
    assert diarize.cluster_embeddings(x[:1]) == [0]


def test_turns_from_windows_merges_runs():
    windows = [(0, 3), (1.5, 4.5), (3, 6), (4.5, 7.5)]
    turns = diarize.turns_from_windows(windows, [0, 0, 1, 1])
    assert [(t.speaker, round(t.start, 2), round(t.end, 2)) for t in turns] == [
        ("SPEAKER_00", 0, 3.75), ("SPEAKER_01", 3.75, 7.5)]
