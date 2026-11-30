import time

from conftest import H


def wait(client, job_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.1)
    raise AssertionError("job did not finish")


# ---------------------------------------------------------------- security
def test_blocks_foreign_host(client):
    assert client.get("/api/reactions", headers={"Host": "evil.example"}).status_code in (400, 403)


def test_post_needs_client_header_and_same_origin(client, wav_bytes):
    files = {"file": ("a.wav", wav_bytes, "audio/wav")}
    assert client.post("/api/edit", files=files).status_code == 403
    assert client.post("/api/edit", headers={"X-Booth-Client": "web", "Origin": "http://evil.example"}, files=files).status_code == 403


def test_csp_forbids_inline_script(client):
    csp = client.get("/").headers.get("content-security-policy", "")
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp.split("style-src")[0]


def test_path_traversal_is_refused(client):
    for url in ("/api/edit/zzzz", "/api/edit/x%2f..%2fy", "/api/transcripts/zzzz", "/api/transcripts/x%2f..%2fy",
                "/api/transcripts/x%2f..%2fy/audio", "/api/projects/x%2f..%2f..%2fy"):
        assert client.get(url).status_code in (400, 404, 422), url


def test_upload_type_and_size_rules(client, wav_bytes):
    r = client.post("/api/transcribe", headers=H, data={"model": "small.en"}, files={"file": ("x.exe", wav_bytes)})
    assert r.status_code == 400
    r = client.post("/api/edit", headers=H, files={"file": ("empty.wav", b"", "audio/wav")})
    assert r.status_code == 400
    r = client.post("/api/transcribe", headers=H, data={"model": "small.en", "language": "fr"}, files={"file": ("a.wav", wav_bytes)})
    assert r.status_code == 400 and "multilingual" in r.json()["error"].lower()


# ---------------------------------------------------------------- editor
def test_editor_flow(client, wav_bytes):
    r = client.post("/api/edit", headers=H, files={"file": ("my voice.wav", wav_bytes, "audio/wav")})
    assert r.status_code == 200
    sid = r.json()["id"]
    r = client.post(f"/api/edit/{sid}/op", headers=H, json={"op": "cut", "start": 1, "end": 2})
    assert r.status_code == 200 and len(r.json()["history"]) == 2
    assert client.post(f"/api/edit/{sid}/op", headers=H, json={"op": "nope"}).status_code == 422
    assert client.post(f"/api/edit/{sid}/undo", headers=H).json()["cursor"] == 0
    assert client.get(f"/api/edit/{sid}/audio").headers["content-type"] == "audio/wav"
    assert len(client.get(f"/api/edit/{sid}/peaks?start=0&end=4&n=300").json()["peaks"]) == 600
    e = client.get(f"/api/edit/{sid}/export?format=mp3")
    assert e.status_code == 200 and "attachment" in e.headers["content-disposition"]
    assert client.delete(f"/api/edit/{sid}", headers=H).json()["ok"]
    assert client.get(f"/api/edit/{sid}").status_code in (400, 404)


# ---------------------------------------------------------------- transcribe + reactions (mock recogniser)
def test_transcribe_react_export(client, wav_bytes):
    r = client.post("/api/transcribe", headers=H, data={"model": "small.en", "language": "en"}, files={"file": ("talk.wav", wav_bytes, "audio/wav")})
    assert r.status_code == 200 and r.json()["kind"] == "transcribe"
    j = wait(client, r.json()["id"])
    assert j["status"] == "done", j
    tid = j["result"]["id"]
    t = client.get(f"/api/transcripts/{tid}").json()
    assert t["cues"] and t["has_audio"]
    rr = client.post(f"/api/transcripts/{tid}/react", headers=H, json={"density": "high"})
    assert rr.status_code == 200
    srt = client.get(f"/api/transcripts/{tid}/export?fmt=srt&tags=0").text
    assert "-->" in srt and "[" not in srt
    script = client.get(f"/api/transcripts/{tid}/export?fmt=script").text
    assert script.strip()
    saved = client.put(f"/api/transcripts/{tid}/cues", headers=H, json={"cues": [{"start": 0, "end": 2, "text": "Hi", "style": "sad"}]}).json()
    assert saved["cues"][0]["style"] == "sad"
    cleared = client.post(f"/api/transcripts/{tid}/clear-reactions", headers=H).json()
    assert not cleared["cues"][0].get("style")
    assert client.delete(f"/api/transcripts/{tid}", headers=H).json()["ok"]


def test_import_srt_then_react(client):
    srt = b"1\n00:00:00,000 --> 00:00:02,000\nHaha, oh well.\n\n2\n00:00:02,500 --> 00:00:04,000\nBye\n"
    r = client.post("/api/transcripts/import", headers=H, files={"file": ("sub.srt", srt)})
    assert r.status_code == 200
    t = r.json()
    assert len(t["cues"]) == 2 and not t["has_audio"]
    out = client.post(f"/api/transcripts/{t['id']}/react", headers=H, json={"density": "high", "use_audio": True}).json()
    assert out["cues"][0].get("event") or out["cues"][0].get("style")


# ---------------------------------------------------------------- studio with reactions
def test_preview_with_tags_and_strength(client):
    body = {"text": "[laughs] That is funny. [whisper] Shh.", "voice": "kokoro:af_heart", "reaction_strength": 1.0}
    r = client.post("/api/preview", headers=H, json=body)
    assert r.status_code == 200
    off = client.post("/api/preview", headers=H, json={**body, "reaction_strength": 0})
    assert off.status_code == 200


def test_render_job_with_event_rows(client):
    body = {"title": "react test", "script": "Hello there. [sigh] Well. [excited] It works!", "voice": "kokoro:af_heart", "reaction_strength": 1.0,
            "formats": ["wav"]}
    r = client.post("/api/jobs", headers=H, json=body)
    assert r.status_code == 200, r.text
    j = wait(client, r.json()["id"], timeout=40)
    assert j["status"] == "done", j
    pid = j["result"]["id"]
    segs = client.get(f"/api/projects/{pid}").json()["timeline"]["segments"]
    assert any(x["kind"] == "event" and x["name"] == "sigh" for x in segs)
    assert any(x["kind"] == "speech" and x.get("style") == "excited" for x in segs)
