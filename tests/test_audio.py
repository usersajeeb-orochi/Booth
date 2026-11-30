import numpy as np

from app import audio


def test_limiter_respects_ceiling():
    x = (np.sin(np.linspace(0, 200, 48000)) * 1.8).astype("float32")
    y = audio.limit(x, audio.SR, ceiling_db=-1.0)
    assert audio.true_peak_db(y, audio.SR) <= -0.8


def test_lufs_normalise_hits_target():
    rng = np.random.default_rng(3)
    x = (rng.standard_normal(audio.SR * 5) * 0.05).astype("float32")
    y, _ = audio.normalize_lufs(x, -16.0, audio.SR)
    assert abs(audio.measure_lufs(y, audio.SR) + 16.0) < 0.7


def test_peaks_length():
    assert len(audio.peaks(np.zeros(48000, dtype="float32"), 100)) == 200
