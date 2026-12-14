"""Combine Whisper words with diarization turns into speaker-labelled utterances."""

from __future__ import annotations

import unicodedata

from .models import Segment, SpeakerTurn, Utterance, Word

UNKNOWN_SPEAKER = "SPEAKER_00"
# Start a new utterance when the same speaker pauses this long (seconds)
PAUSE_SPLIT = 2.0
# ...or when an utterance grows past this length (seconds)
MAX_UTTERANCE = 45.0
# A speaker change that lasts less than this (seconds) is treated as noise and
# folded into the surrounding speaker, so text is not chopped into single letters.
MIN_SPEAKER_RUN = 0.5


def _overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def speaker_for(start: float, end: float, turns: list[SpeakerTurn]) -> str:
    """Speaker with the most overlap; falls back to the nearest turn for gaps."""
    if not turns:
        return UNKNOWN_SPEAKER
    best, best_overlap = None, 0.0
    for turn in turns:
        if turn.start > end:
            break
        ov = _overlap(start, end, turn.start, turn.end)
        if ov > best_overlap:
            best, best_overlap = turn.speaker, ov
    if best is not None:
        return best
    # Zero-length words (common with Thai word timestamps) have no overlap with anything:
    # use the turn that contains the point, else the closest one.
    mid = (start + end) / 2

    def distance(t: SpeakerTurn) -> float:
        return 0.0 if t.start <= mid <= t.end else min(abs(mid - t.start), abs(mid - t.end))

    return min(turns, key=distance).speaker


def _smooth(tokens: list[tuple[Word, str]]) -> list[tuple[Word, str]]:
    """Relabel speaker runs shorter than MIN_SPEAKER_RUN with the previous run's speaker."""
    runs: list[list[int]] = []
    for i, (_, spk) in enumerate(tokens):
        if runs and tokens[runs[-1][0]][1] == spk:
            runs[-1].append(i)
        else:
            runs.append([i])
    out = list(tokens)
    for r, run in enumerate(runs):
        span = tokens[run[-1]][0].end - tokens[run[0]][0].start
        if span >= MIN_SPEAKER_RUN or len(runs) == 1:
            continue
        neighbour = r - 1 if r > 0 else r + 1
        new = out[runs[neighbour][0]][1]
        for i in run:
            out[i] = (tokens[i][0], new)
    return out


def _continues_previous(text: str) -> bool:
    """True when a Whisper "word" starts with a combining mark (Thai vowel or tone mark).

    Thai has no spaces, so Whisper's word timestamps can cut "เท่า" into "เท" + "่า".
    Such a piece must stay with the character before it, or the text gets broken.
    """
    # "ๆ" (mai yamok) repeats the word before it, so it belongs with that word too
    return bool(text) and (unicodedata.category(text[0]) in ("Mn", "Mc") or text[0] == "ๆ")


def _phrases(words: list[Word]) -> list[list[Word]]:
    phrases: list[list[Word]] = []
    for w in words:
        starts_new = not phrases or (w.text[:1].isspace() and not _continues_previous(w.text.lstrip()))
        if starts_new:
            phrases.append([w])
        else:
            phrases[-1].append(w)
    return phrases


def build_utterances(segments: list[Segment], turns: list[SpeakerTurn]) -> list[Utterance]:
    # Work below segment level when timestamps exist — a Whisper segment can span a
    # speaker change. The unit is a phrase: the words up to the next space. In English
    # that is one word; in Thai, which has no spaces between words, Whisper's "words"
    # are fragments of a word, so a phrase keeps the speaker from changing mid-word.
    tokens: list[tuple[Word, str]] = []
    for seg in segments:
        words = seg.words or [Word(start=seg.start, end=seg.end, text=seg.text)]
        for phrase in _phrases(words):
            speaker = speaker_for(phrase[0].start, phrase[-1].end, turns)
            tokens.extend((w, speaker) for w in phrase)
    tokens = _smooth(tokens)

    utterances: list[Utterance] = []
    cur_words: list[Word] = []
    cur_speaker: str | None = None

    def flush() -> None:
        if not cur_words:
            return
        text = "".join(w.text for w in cur_words).strip()
        if text:
            utterances.append(
                Utterance(
                    id=len(utterances),
                    start=round(cur_words[0].start, 2),
                    end=round(cur_words[-1].end, 2),
                    speaker=cur_speaker or UNKNOWN_SPEAKER,
                    text=" ".join(text.split()),
                )
            )

    for word, speaker in tokens:
        if cur_words and _continues_previous(word.text.lstrip()):
            cur_words.append(word)
            continue
        if cur_words:
            new_speaker = speaker != cur_speaker
            long_pause = word.start - cur_words[-1].end > PAUSE_SPLIT
            too_long = word.end - cur_words[0].start > MAX_UTTERANCE
            if new_speaker or long_pause or too_long:
                flush()
                cur_words = []
        if not cur_words:
            cur_speaker = speaker
        cur_words.append(word)
    flush()
    return utterances


def rename_speakers(utterances: list[Utterance]) -> dict[str, str]:
    """Map raw labels (SPEAKER_03) to friendly names in order of first appearance."""
    mapping: dict[str, str] = {}
    for u in utterances:
        if u.speaker not in mapping:
            mapping[u.speaker] = f"ผู้พูด {len(mapping) + 1}"
        u.speaker = mapping[u.speaker]
    return mapping


def speaker_stats(utterances: list[Utterance]) -> list[dict]:
    totals: dict[str, dict] = {}
    for u in utterances:
        s = totals.setdefault(u.speaker, {"name": u.speaker, "talk_time": 0.0, "turns": 0})
        s["talk_time"] += u.end - u.start
        s["turns"] += 1
    grand = sum(s["talk_time"] for s in totals.values()) or 1.0
    for s in totals.values():
        s["talk_time"] = round(s["talk_time"], 1)
        s["share"] = round(100 * s["talk_time"] / grand, 1)
    return sorted(totals.values(), key=lambda s: -s["talk_time"])
