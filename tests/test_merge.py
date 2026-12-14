from audio_analyzer.merge import build_utterances, rename_speakers, speaker_for, speaker_stats
from audio_analyzer.models import Segment, SpeakerTurn, Word


def test_speaker_for_picks_max_overlap_and_nearest_for_gaps():
    turns = [SpeakerTurn(0, 5, "A"), SpeakerTurn(5, 10, "B")]
    assert speaker_for(4, 7, turns) == "B"
    assert speaker_for(1, 2, turns) == "A"
    assert speaker_for(11, 12, turns) == "B"  # after the last turn
    assert speaker_for(1, 2, []) == "SPEAKER_00"


def test_segment_spanning_speaker_change_is_split_by_word():
    seg = Segment(0, 4, "สวัสดีครับ ดีค่ะ", words=[
        Word(0.0, 1.0, "สวัสดี"), Word(1.0, 1.8, "ครับ"),
        Word(2.2, 3.0, " ดี"), Word(3.0, 3.8, "ค่ะ"),
    ])
    turns = [SpeakerTurn(0, 2.0, "SPEAKER_01"), SpeakerTurn(2.0, 4.0, "SPEAKER_00")]
    utts = build_utterances([seg], turns)
    assert [(u.speaker, u.text) for u in utts] == [("SPEAKER_01", "สวัสดีครับ"), ("SPEAKER_00", "ดีค่ะ")]

    mapping = rename_speakers(utts)
    assert mapping == {"SPEAKER_01": "ผู้พูด 1", "SPEAKER_00": "ผู้พูด 2"}
    stats = speaker_stats(utts)
    assert {s["name"] for s in stats} == {"ผู้พูด 1", "ผู้พูด 2"}
    assert round(sum(s["share"] for s in stats)) == 100


def test_long_pause_splits_same_speaker():
    segs = [Segment(0, 1, "a", words=[Word(0, 1, "a")]), Segment(10, 11, "b", words=[Word(10, 11, " b")])]
    utts = build_utterances(segs, [])
    assert [u.text for u in utts] == ["a", "b"]
    assert [u.id for u in utts] == [0, 1]


def test_thai_tone_mark_is_never_split_from_its_consonant():
    # Whisper word timestamps can cut "เท่า" into "เท" + "่า" with a pause between them
    words = [Word(0.0, 1.0, " เงินเท"), Word(3.5, 4.0, "่า"), Word(4.0, 5.0, " เดิม")]
    utts = build_utterances([Segment(0, 6, "", words=words)], [SpeakerTurn(0, 3, "A"), SpeakerTurn(3, 6, "B")])
    assert [(u.speaker, u.text) for u in utts] == [("A", "เงินเท่า"), ("B", "เดิม")]


def test_thai_speaker_changes_only_between_phrases():
    # Thai words have no spaces, so Whisper's word pieces are parts of a word ("มั" + "น")
    words = [Word(0, 0.5, " มั"), Word(0.5, 1.0, "นมีเรื่อง"), Word(1.0, 3.0, "ร้านขาย"), Word(3.2, 4.0, " ครับ")]
    turns = [SpeakerTurn(0, 0.6, "A"), SpeakerTurn(0.6, 3.1, "B"), SpeakerTurn(3.1, 4, "A")]
    utts = build_utterances([Segment(0, 4, "", words=words)], turns)
    assert [(u.speaker, u.text) for u in utts] == [("B", "มันมีเรื่องร้านขาย"), ("A", "ครับ")]


def test_zero_length_words_take_the_turn_they_fall_in():
    turns = [SpeakerTurn(0, 10, "A"), SpeakerTurn(10, 11, "B")]
    assert speaker_for(9.5, 9.5, turns) == "A"


def test_brief_speaker_flicker_is_smoothed():
    words = [Word(0, 1, " I"), Word(1.0, 1.2, " am"), Word(1.2, 2.0, " here"), Word(5, 6, " yes")]
    turns = [SpeakerTurn(0, 1, "A"), SpeakerTurn(1, 1.2, "B"), SpeakerTurn(1.2, 2.0, "A"), SpeakerTurn(4.5, 6, "B")]
    utts = build_utterances([Segment(0, 6, "", words=words)], turns)
    assert [(u.speaker, u.text) for u in utts] == [("A", "I am here"), ("B", "yes")]
