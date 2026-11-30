import io
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Everything runs against a throw-away home folder and the mock engine: no model downloads, no GPU.
_home = tempfile.mkdtemp(prefix="booth-test-")
os.environ["BOOTH_HOME"] = _home
os.environ["BOOTH_ENGINE"] = "mock"

H = {"X-Booth-Client": "web", "Sec-Fetch-Site": "same-origin"}


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from app.server import app
    app.state.port = 7899
    with TestClient(app, base_url="http://127.0.0.1:7899") as c:
        yield c


@pytest.fixture()
def headers():
    return dict(H)


@pytest.fixture()
def wav_bytes():
    t = np.arange(16000 * 6) / 16000
    x = 0.3 * np.sin(2 * np.pi * 220 * t) + 0.01 * np.random.default_rng(1).standard_normal(len(t))
    buf = io.BytesIO()
    sf.write(buf, x.astype("float32"), 16000, format="WAV")
    return buf.getvalue()
