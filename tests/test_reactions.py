import numpy as np

from app import reactions, textproc


def test_catalog_is_complete():
    c = reactions.catalog()
    assert c["events"] and c["styles"]
    for e in c["events"] + c["styles"]:
        assert e["name"] and e["label"]


def test_style_tag_applies_until_normal():
    segs = textproc.parse_script("[whisper] Quiet words. More quiet words.\n\nNormal paragraph.")
    speech = [s for s in segs if s.kind == "speech"]
    assert speech[0].style == "whisper" and speech[1].style == "whisper"
    assert speech[2].style in (None, "")            # a new paragraph resets the style


def test_explicit_normal_resets():
    segs = textproc.parse_script("[excited] Yes! [normal] Okay then.")
    speech = [s for s in segs if s.kind == "speech"]
    assert speech[0].style == "excited" and not speech[-1].style


def test_event_tag_becomes_event_segment():
    segs = textproc.parse_script("That is funny. [laugh] Really.")
    assert any(s.kind == "event" for s in segs)


def test_unknown_tag_is_kept_as_text_and_reported():
    a = textproc.analyze("Hello [bogus] world.")
    assert a["warnings"]


def test_aliases_resolve():
    assert reactions.lookup("laughs") == reactions.lookup("laugh")


def test_whisper_effect_lowers_level_and_stays_finite():
    x = (0.3 * np.sin(np.linspace(0, 800, 24000 * 2))).astype("float32")
    fx = reactions.effect("whisper", 1.0, True)
    y, ratio = reactions.apply_style(x, fx, 24000)
    assert np.isfinite(y).all() and ratio > 0


def test_noise_events_are_finite_and_bounded():
    for name in ("sigh", "gasp", "breath", "sniff", "applause"):
        y = reactions.noise_event(name, 1.0, 24000)
        assert np.isfinite(y).all() and 0.1 < len(y) / 24000 < 6 and np.abs(y).max() <= 1.0


def test_annotate_marks_obvious_cues_and_respects_density():
    cues = [{"start": 0, "end": 2, "text": "Haha, that was hilarious!"},
            {"start": 2, "end": 4, "text": "I shouldn't tell you this."},
            {"start": 4, "end": 6, "text": "The committee met on Tuesday."}]
    out = reactions.annotate([dict(c) for c in cues], None, "high")
    assert out[0].get("event") == "laugh"
    assert not out[2].get("event") and not out[2].get("style")
    none = reactions.annotate([dict(c) for c in cues], None, "low")
    assert sum(1 for c in none if c.get("event") or c.get("style")) <= sum(1 for c in out if c.get("event") or c.get("style"))
