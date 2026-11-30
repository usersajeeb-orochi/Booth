import json

import pytest

K = {"X-Booth-Client": "web", "Sec-Fetch-Site": "same-origin"}


@pytest.fixture()
def key(client):
    r = client.post("/api/access/enable", headers=K)
    assert r.status_code == 200 and r.json()["enabled"]
    return r.json()["key"]


def auth(key, **extra):
    return {"Authorization": f"Bearer {key}", **extra}


def rpc(client, key, method, params=None, rid=1):
    r = client.post("/mcp", headers=auth(key), json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
    assert r.status_code == 200, r.text
    return r.json()


def call(client, key, name, args=None):
    res = rpc(client, key, "tools/call", {"name": name, "arguments": args or {}})["result"]
    text = res["content"][0]["text"]
    return res["isError"], (text if res["isError"] else json.loads(text))


# ------------------------------------------------------------------ key and guard
def test_mcp_requires_key(client):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]


def test_wrong_key_rejected(client, key):
    r = client.post("/mcp", headers=auth("bth_" + "x" * 40), json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401


def test_key_works_from_any_host_and_without_browser_headers(client, key):
    r = client.get("/api/voices", headers=auth(key, Host="my-tunnel.example.com"))
    assert r.status_code == 200
    # without the key the same request is refused
    assert client.get("/api/voices", headers={"Host": "my-tunnel.example.com"}).status_code in (400, 403)


def test_key_cannot_manage_itself_or_quit(client, key):
    assert client.get("/api/access", headers=auth(key)).status_code == 403
    assert client.post("/api/access/regenerate", headers=auth(key)).status_code == 403
    assert client.post("/api/quit", headers=auth(key)).status_code == 403


def test_ui_can_read_key_but_page_requests_do_not_need_it(client, key):
    j = client.get("/api/access", headers=K).json()
    assert j["key"] == key and j["mcp_url"].endswith("/mcp")
    assert client.get("/api/voices").status_code == 200


def test_regenerate_and_disable(client):
    old = client.get("/api/access", headers=K).json()["key"]
    new = client.post("/api/access/regenerate", headers=K).json()["key"]
    assert new != old
    assert client.post("/mcp", headers=auth(old), json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    assert client.post("/mcp", headers=auth(new), json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 200
    off = client.post("/api/access/disable", headers=K).json()
    assert off["enabled"] is False
    assert client.post("/mcp", headers=auth(new), json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    client.post("/api/access/enable", headers=K)


# ------------------------------------------------------------------ protocol
def test_initialize_and_tools_list(client, key):
    ini = rpc(client, key, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert ini["result"]["protocolVersion"] == "2025-06-18" and ini["result"]["serverInfo"]["name"] == "booth"
    tools = rpc(client, key, "tools/list")["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"speak", "transcribe_audio", "edit_audio", "add_reactions", "reaction_tags", "list_voices", "get_job"} <= names
    for t in tools:
        assert t["inputSchema"]["type"] == "object"


def test_notification_gets_202_and_unknown_method_errors(client, key):
    r = client.post("/mcp", headers=auth(key), json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202
    assert "error" in rpc(client, key, "nope/nothing")


def test_bad_json_and_get(client, key):
    assert client.post("/mcp", headers=auth(key), content=b"{not json").status_code == 400
    assert client.get("/mcp", headers=auth(key)).status_code == 405


# ------------------------------------------------------------------ tools
def test_status_voices_tags(client, key):
    err, st = call(client, key, "booth_status")
    assert not err and st["version"] and "inbox_folder" in st
    err, v = call(client, key, "list_voices")
    assert not err and v["voices"]
    err, t = call(client, key, "reaction_tags")
    assert not err and "usage" in t


def test_speak_with_reactions(client, key):
    err, out = call(client, key, "speak", {"script": "I did not expect that. [gasp] [excited] It worked! [laugh] [normal] Next step.",
                                           "captions": True, "wait_seconds": 30})
    assert not err, out
    assert out["status"] == "done" and out["project_id"]
    assert "voiceover.mp3" in out["download"]
    r = client.get("/api" + out["download"]["voiceover.mp3"][4:], headers=auth(key))
    assert r.status_code == 200 and len(r.content) > 1000


def test_speak_validation(client, key):
    assert call(client, key, "speak", {"script": "  "})[0]
    assert call(client, key, "speak", {"script": "hi", "speed": 9})[0]
    assert call(client, key, "speak", {"script": "hi", "voice": "nope:nope"})[0]
    assert call(client, key, "speak", {"script": "hi", "formats": ["exe"]})[0]


def test_unknown_tool_and_bad_args(client, key):
    assert call(client, key, "does_not_exist")[0]
    res = rpc(client, key, "tools/call", {"name": "speak", "arguments": "oops"})["result"]
    assert res["isError"]


def test_add_reactions_to_srt(client, key):
    srt = "1\n00:00:00,000 --> 00:00:02,000\nHa ha, that is so funny!\n\n2\n00:00:02,500 --> 00:00:05,000\nI am so sorry about that... it makes me sad.\n"
    err, out = call(client, key, "add_reactions", {"srt": srt, "density": "high"})
    assert not err, out
    assert out["cue_count"] == 2 and out["sound_tags"] + out["delivery_tags"] >= 1 and "[" in out["srt"]
    err, out = call(client, key, "add_reactions", {"srt": srt, "output": "script"})
    assert not err and "script" in out
    assert call(client, key, "add_reactions", {"srt": "garbage"})[0]
    assert call(client, key, "add_reactions", {})[0]


def test_inbox_upload_and_path_safety(client, key, wav_bytes):
    r = client.post("/api/inbox", headers=auth(key), files={"file": ("../../evil name.wav", wav_bytes, "audio/wav")})
    assert r.status_code == 200
    name = r.json()["name"]
    assert "/" not in name and ".." not in name
    assert client.post("/api/inbox", headers=auth(key), files={"file": ("x.exe", b"MZ", "application/octet-stream")}).status_code == 400
    assert call(client, key, "edit_audio", {"inbox_file": "../data/api_key.json", "ops": [{"op": "mono"}]})[0]
    assert call(client, key, "edit_audio", {"inbox_file": "missing.wav", "ops": [{"op": "mono"}]})[0]
    assert call(client, key, "edit_audio", {"ops": [{"op": "mono"}]})[0]            # no source
    err, out = call(client, key, "edit_audio", {"inbox_file": name, "ops": [{"op": "fade", "kind": "out", "seconds": 1},
                                                                             {"op": "normalize", "lufs": -16}], "format": "mp3"})
    assert not err, out
    assert out["name"].endswith(".mp3") and len(out["applied"]) == 2
    d = client.get(out["download"], headers=auth(key))
    assert d.status_code == 200 and len(d.content) > 500
    assert call(client, key, "edit_audio", {"inbox_file": name, "ops": [{"op": "bogus"}]})[0]
    assert client.get("/api/exports/../../etc/passwd", headers=auth(key)).status_code in (404, 400)


def test_transcribe_from_inbox(client, key, wav_bytes):
    name = client.post("/api/inbox", headers=auth(key), files={"file": ("talk.wav", wav_bytes, "audio/wav")}).json()["name"]
    err, out = call(client, key, "transcribe_audio", {"inbox_file": name, "wait_seconds": 30, "add_reactions": True})
    assert not err, out
    assert out["status"] == "done" and out["cue_count"] >= 1 and "-->" in out["srt"]
    err, t = call(client, key, "get_transcript", {"transcript_id": out["transcript_id"], "format": "script"})
    assert not err and t["text"]
    assert call(client, key, "transcribe_audio", {"inbox_file": name, "language": "bn"})[0]     # .en model + bn
