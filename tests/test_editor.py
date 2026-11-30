import numpy as np
import pytest

from app import audio, editor


def tone(seconds=4, sr=16000, noise=0.0):
    t = np.arange(int(seconds * sr)) / sr
    x = 0.3 * np.sin(2 * np.pi * 220 * t)
    if noise:
        x = x + noise * np.random.default_rng(0).standard_normal(len(t))
    return np.stack([x, x], axis=1).astype("float32"), sr


def make(**kw):
    x, sr = tone(**kw)
    return editor.create("test", x, sr)


def test_cut_trim_and_undo_redo():
    s = make()
    n0 = s["stats"]["duration"]
    s = editor.apply(s["id"], editor.EditOp(op="cut", start=1.0, end=2.0))
    assert abs(s["stats"]["duration"] - (n0 - 1.0)) < 0.02
    s = editor.apply(s["id"], editor.EditOp(op="trim", start=0.0, end=1.0))
    assert abs(s["stats"]["duration"] - 1.0) < 0.02
    s = editor.move(s["id"], "undo")
    assert abs(s["stats"]["duration"] - (n0 - 1.0)) < 0.02 and s["can_redo"]
    s = editor.move(s["id"], "revert")
    assert abs(s["stats"]["duration"] - n0) < 0.02
    editor.delete(s["id"])


def test_new_edit_after_undo_drops_redo_branch():
    s = make()
    s = editor.apply(s["id"], editor.EditOp(op="gain", db=3))
    s = editor.move(s["id"], "undo")
    s = editor.apply(s["id"], editor.EditOp(op="mono"))
    assert not s["can_redo"]


def test_normalize_hits_target():
    s = make()
    s = editor.apply(s["id"], editor.EditOp(op="normalize", lufs=-16))
    assert abs(s["stats"]["lufs"] + 16) < 1.0


def test_denoise_lowers_noise_floor():
    x, sr = tone(seconds=4, noise=0.02)
    s = editor.create("noisy", x, sr)
    before, _ = audio.load_any(editor.current_path(s["id"])[0])
    s = editor.apply(s["id"], editor.EditOp(op="denoise", amount=0.8))
    after, _ = audio.load_any(editor.current_path(s["id"])[0])
    # Compare the quiet tail where only noise sits: use a high band the tone does not touch.
    def hf(v):
        spec = np.abs(np.fft.rfft(v[:, 0]))
        return spec[len(spec) // 2:].mean()
    assert hf(after) < hf(before) * 0.8


def test_speed_changes_length_not_pitch_much():
    s = make(seconds=4)
    s = editor.apply(s["id"], editor.EditOp(op="speed", factor=2.0))
    assert 1.8 < s["stats"]["duration"] < 2.2


def test_remove_silences_shortens():
    x, sr = tone(seconds=2)
    gap = np.zeros((int(sr * 3), 2), dtype="float32")
    s = editor.create("gappy", np.concatenate([x, gap, x]), sr)
    s = editor.apply(s["id"], editor.EditOp(op="remove_silence", min_ms=500, keep_ms=150))
    assert s["stats"]["duration"] < 5.0


def test_bad_ranges_are_rejected():
    s = make()
    # A reversed range is treated as the same range, not an error.
    n0 = s["stats"]["duration"]
    s2 = editor.apply(s["id"], editor.EditOp(op="cut", start=3.0, end=1.0))
    assert abs(s2["stats"]["duration"] - (n0 - 2.0)) < 0.02
    # Deleting everything is refused; Undo is the right tool.
    with pytest.raises(editor.EditError):
        editor.apply(s["id"], editor.EditOp(op="cut", start=0.0, end=99.0))


def test_session_id_validation():
    for bad in ("../x", "..", "zz", "a" * 12 + "/", ""):
        with pytest.raises(Exception):
            editor.load_meta(bad)


def test_export_formats():
    s = make(seconds=2)
    for fmt, magic in (("wav", b"RIFF"), ("flac", b"fLaC"), ("mp3", None)):
        data, ext = editor.export_bytes(s["id"], fmt, 128)
        assert ext == fmt and len(data) > 500
        if magic:
            assert data[:4] == magic
