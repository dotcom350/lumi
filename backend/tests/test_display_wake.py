"""Browser wake word on displays: on by default, the heard word reaches every display, diagnostics are logged."""

import json
import logging

from test_resume import _display, _display_token


def test_display_wake_word_is_on_by_default(client, admin):
    voice = client.get("/api/settings", headers=admin).json()["voice"]
    assert voice["display_wake_word"] is True and voice["wake_words"] == ["hey_jarvis"]


def test_wake_word_state_and_diagnostics(client, admin, device, caplog):
    token = _display_token(client, admin, device)
    with _display(client, token) as (ws, snap):
        assert snap["settings"]["voice"]["display_wake_word"] is True
        ws.send_json({"type": "assistant_state", "state": "listening", "wake_word": "hey_jarvis"})
        msg = ws.receive_json()
        assert msg["type"] == "assistant"
        assert msg["assistant"]["state"] == "listening" and msg["assistant"]["wake_word"] == "hey_jarvis"

        with caplog.at_level(logging.INFO, logger="lumi.ws"):
            ws.send_json({"type": "wake", "event": "near_miss", "word": "hey_jarvis", "score": 0.31, "threshold": 0.5, "junk": "x" * 500})
            ws.send_json({"type": "wake", "event": "status", "status": "listening"})
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}
    lines = [r.getMessage() for r in caplog.records if "display wake word" in r.getMessage()]
    assert any("near_miss" in line and "score=0.31" in line and "threshold=0.5" in line for line in lines)
    assert any("status" in line and "status=listening" in line for line in lines)
    assert not any("junk" in line for line in lines)


def test_vague_request_gets_a_question_that_keeps_the_conversation_open(client, admin, device):
    import httpx
    import respx

    client.patch("/api/admin/settings", json={"voice": {"user_title": "señor", "llm_provider": "ollama"}}, headers=admin)
    sent = []

    def ollama(request):
        sent.append(json.loads(request.read()))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "¿Qué quiere ver en YouTube, señor?"}})

    auth = {"Authorization": f"Bearer {device['token']}"}
    try:
        with respx.mock:
            respx.post("http://ollama.test/api/chat").mock(side_effect=ollama)
            r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "abre YouTube", "speak": False}, headers=auth)
            assert r.status_code == 200 and r.json()["expects_reply"] is True
            system = sent[0]["messages"][0]["content"]
            assert "“señor”" in system and "ask one short question" in system

            sent.clear()
            respx.post("http://ollama.test/api/chat").mock(return_value=httpx.Response(200, json={"message": {"role": "assistant", "content": "Listo."}}))
            r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "videos de música de los ochenta", "speak": False}, headers=auth)
            assert r.json()["expects_reply"] is False
    finally:
        client.patch("/api/admin/settings", json={"voice": {"user_title": ""}}, headers=admin)


def test_follow_up_not_meant_for_lumi_is_ignored(client, admin, device):
    """Words heard without the wake word (a video, people talking) get no reply and stay out of the history."""
    import httpx
    import respx

    from app.context import ctx

    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "ollama", "stt_provider": "whisper"}}, headers=admin)
    sent = []
    answers = iter(["IGNORE", "Claro, señor, ¿qué video?"])

    def ollama(request):
        sent.append(json.loads(request.read()))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": next(answers)}})

    auth = {"Authorization": f"Bearer {device['token']}"}
    wav = b"RIFF" + b"\0" * 400
    ctx().assistant._history.pop(device["id"], None)
    with respx.mock:
        respx.post("http://ollama.test/api/chat").mock(side_effect=ollama)
        respx.post("http://voice.test/stt").mock(return_value=httpx.Response(200, json={"text": "Mi amor, apuesto todo para ganar 20 mil.", "language": "es"}))
        tts = respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=wav))
        r = client.post(f"/api/assistant/{device['id']}/utterance", files={"file": ("speech.wav", wav, "audio/wav")},
                        data={"follow_up": "true"}, headers=auth)
        assert r.status_code == 200, r.text
        assert r.json()["reply"] is None and r.json()["ignored"] is True
        assert "reply with exactly IGNORE" in sent[0]["messages"][0]["content"]
        assert not tts.called and not ctx().assistant._history.get(device["id"])

        # With the wake word the same prompt has no such escape hatch.
        r = client.post(f"/api/assistant/{device['id']}/utterance", files={"file": ("speech.wav", wav, "audio/wav")}, headers=auth)
        assert r.json()["reply"] == "Claro, señor, ¿qué video?" and r.json()["expects_reply"] is True
        assert "IGNORE" not in sent[1]["messages"][0]["content"]


def test_transcripts_in_other_scripts_are_noise():
    from app.services.assistant import _is_noise

    assert _is_noise("انت تركي النار") and _is_noise("打烊了") and _is_noise("you")
    assert not _is_noise("¿Qué canción es esta?") and not _is_noise("Play Beyoncé")


def test_spanish_requests_get_spanish_replies():
    from app.services.assistant import _guess_language

    for text in ("Regresa a la pantalla de inicio", "Escucha la que dice la la li la li la la", "No, solamente la parte que dice eso",
                 "¿Qué hora es?", "Pon música de los ochenta", "sube el volumen"):
        assert _guess_language(text, "en") == "es", text
    for text in ("What time is it in Miami?", "Play something relaxing on YouTube.", "Music videos from the 80s.", "turn it up"):
        assert _guess_language(text, "es") == "en", text
