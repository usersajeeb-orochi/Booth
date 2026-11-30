from app import captions, textproc


def test_numbers_and_money():
    n = textproc.normalize
    assert "five million dollars" in n("It cost $5 million.").lower()
    assert "twenty twenty" in n("In 2020 we met.").lower()
    assert "third" in n("the 3rd floor").lower()


def test_abbreviation_does_not_split_sentence():
    segs = textproc.parse_script("Dr. Smith arrived at 5 p.m. and left.")
    assert len([s for s in segs if s.kind == "speech"]) == 1


def test_no_space_text_terminates_quickly():
    # A long run with no spaces used to be able to hang the sentence splitter.
    segs = textproc.parse_script("a" * 5000)
    assert segs and all(len(s.text) <= 400 for s in segs if s.kind == "speech")


def test_pause_directive_and_comment():
    segs = textproc.parse_script("Hello. [pause 2s] There. // a note\nBye.")
    pauses = [s for s in segs if s.kind == "pause"]
    assert pauses and abs(pauses[0].pause - 2.0) < 1e-6
    assert "note" not in " ".join(s.text for s in segs)


def test_srt_roundtrip():
    srt = "1\n00:00:01,000 --> 00:00:02,500\nHello there\n\n2\n00:00:03,000 --> 00:00:04,000\nBye\n"
    cues = captions.parse_srt(srt)
    assert [c["text"] for c in cues] == ["Hello there", "Bye"]
    assert abs(cues[0]["start"] - 1.0) < 1e-6 and abs(cues[0]["end"] - 2.5) < 1e-6


def test_vtt_parse():
    vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\nHi\n"
    cues = captions.parse_srt(vtt)
    assert cues and cues[0]["text"] == "Hi"


def test_srt_garbage_is_empty_not_crash():
    assert captions.parse_srt("not a subtitle file") == []
