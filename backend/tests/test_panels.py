"""Closing phrases, Market View planning/trend and the reading panel of skills."""

import datetime as dt

import pytest


@pytest.mark.parametrize(("text", "asked", "closes"), [
    ("Gracias.", False, True),
    ("Nova, gracias", False, True),
    ("Ok, gracias señor", False, True),
    ("Entendido.", False, True),
    ("Para.", False, True),
    ("Eso es todo, gracias", False, True),
    ("Thank you!", False, True),
    ("Está bien, gracias", True, True),  # answers the question and closes
    ("Entendido.", True, False),  # may be the answer to the question
    ("Sí", True, False),
    ("Para la música", False, False),
    ("Perfecto, ponme música", False, False),
    ("¿Qué hora es?", False, False),
    ("", False, False),
])
def test_closing_phrases(text, asked, closes):
    from app.services.assistant import is_closing

    assert is_closing(text, "Nova", asked) is closes


@pytest.mark.parametrize(("asset", "quote", "market", "code", "q"), [
    ("bitcoin", None, "crypto", "BTC", "USD"),
    ("ETH", "EUR", "crypto", "ETH", "EUR"),
    ("dólar", None, "cuba", "USD", "CUP"),
    ("dólar en Cuba", None, "cuba", "USD", "CUP"),
    ("USD/CUP", None, "cuba", "USD", "CUP"),
    ("MLC", None, "cuba", "MLC", "CUP"),
    ("peso cubano", "dólar", "cuba", "USD", "CUP"),
    ("USD/EUR", None, "forex", "USD", "EUR"),
    ("dólar", "euro", "forex", "USD", "EUR"),
])
def test_market_plan(asset, quote, market, code, q):
    from app.services.markets import plan

    assert plan(asset, quote) == {"market": market, "code": code, "quote": q}


def test_unknown_asset_is_an_error():
    from app.services.markets import MarketError, plan

    with pytest.raises(MarketError):
        plan("zzzz")


def test_trend_marks_extremes_and_direction():
    from app.services.markets import trend

    pts = [(i * 1000.0, v) for i, v in enumerate([100, 102, 101, 110, 108, 95, 97, 120])]
    tr = trend(pts, "es")
    assert tr["direction"] == "up" and tr["high"] == 120 and tr["low"] == 95
    labels = [h["label"] for h in tr["highlights"]]
    assert "Máximo" in labels and "Mínimo" in labels


def test_despike_drops_isolated_bad_readings():
    from app.services.markets import _despike

    pts = [(float(i), v) for i, v in enumerate([500, 505, 510, 100, 515, 520, 525])]
    assert 100 not in [v for _, v in _despike(pts)]


def test_reading_panel_guesses_roles_from_field_names():
    from app.services.skills import SkillField, SkillIn, reading_panel

    skill = SkillIn(name="Texto diario", url="https://x.test", display="reading", reading_title="Texto del día", fields=[
        SkillField(path="titulo", label="titulo"), SkillField(path="texto_biblico", label="texto_biblico"),
        SkillField(path="referencia_biblica", label="referencia_biblica"), SkillField(path="comentario", label="comentario"),
        SkillField(path="fuente", label="fuente"),
    ])
    data = {"titulo": "Martes 22 de diciembre", "texto_biblico": "Él soportó el castigo.", "referencia_biblica": "Is. 53:5",
            "comentario": "La Biblia utiliza una comparación.", "fuente": "https://example.test"}
    p = reading_panel(skill, data, dt.datetime(2026, 12, 22, 8), "es")
    assert p["title"] == "Texto del día" and p["subtitle"] == "Martes 22 de diciembre"
    assert p["reference"] == "Is. 53:5" and p["text"] == "Él soportó el castigo."
    assert p["sections"] == [{"label": "Comentario", "text": "La Biblia utiliza una comparación."}]


def test_reading_panel_roles_override_and_date_fallback():
    from app.services.skills import SkillField, SkillIn, reading_panel

    skill = SkillIn(name="Noticias", url="https://x.test", display="reading", fields=[
        SkillField(path="a", label="Titular", role="text"), SkillField(path="b", label="Cuerpo", role="section"),
    ])
    p = reading_panel(skill, {"a": "Hola", "b": "Mundo"}, dt.datetime(2026, 12, 23, 8), "es")
    assert p["title"] == "Noticias" and p["text"] == "Hola" and p["sections"][0]["label"] == "Cuerpo"
    assert "23 de diciembre" in p["subtitle"]


def test_skill_without_reading_display_has_no_panel(monkeypatch):
    import asyncio

    from app.services import skills as sk

    async def fake_call(skill, user_input="", now=None):
        return {"t": "Hola mundo, esto es una prueba larga"}, 200

    monkeypatch.setattr(sk, "call", fake_call)
    store = sk.SkillStore.__new__(sk.SkillStore)

    async def by_name(name):
        return sk.SkillIn(name="X", url="https://x.test", fields=[sk.SkillField(path="t", label="t")])

    store.by_name = by_name
    out = asyncio.run(store.run("X", now=dt.datetime(2026, 12, 23, 8).astimezone()))
    assert "_panel" not in out


def test_failed_stream_moves_to_the_next_result_then_searches_the_title():
    import asyncio

    from app.services.media import MediaService

    class Radio:
        queries: list[str] = []

        async def search(self, query, limit=12):
            self.queries.append(query)
            return [{"uri": "u9", "title": "Otra"}]

    m = MediaService.__new__(MediaService)
    m.radio = Radio()
    m._options = {"d": {"provider": "radio", "results": [{"uri": "u1", "title": "A"}, {"uri": "u2", "title": "B"}],
                        "tried": {"u1"}, "query": "jazz", "kind": None}}
    assert asyncio.run(m.alternative("d", "radio", "u1", "A"))["uri"] == "u2"
    m._options["d"]["tried"].add("u2")
    assert asyncio.run(m.alternative("d", "radio", "u2", "B"))["uri"] == "u9"
    assert m.radio.queries == ["B"]
    assert asyncio.run(m.alternative("d", "spotify", "x", "y")) is None


@pytest.mark.asyncio
async def test_gemini_rotates_keys_on_quota():
    import httpx
    import respx

    from app.services import gemini

    gemini._resting.clear()
    gemini._last_good = ""
    seen: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        key = request.headers["x-goog-api-key"]
        seen.append(key)
        if key == "AAA":
            return httpx.Response(429, json={"error": {"message": "quota"}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "hola"}]}}]})

    with respx.mock:
        respx.post(url__regex=r".*generateContent").mock(side_effect=reply)
        assert await gemini.transcribe("AAA, BBB", b"wav") == "hola"
        assert seen == ["AAA", "BBB"]
        # The key that worked goes first next time; the one over quota rests.
        assert await gemini.transcribe("AAA\nBBB", b"wav") == "hola"
        assert seen[-1] == "BBB" and len(seen) == 3


def test_split_keys():
    from app.services import gemini

    assert gemini.split_keys(' "k1", k2\nk3 ;k1 ') == ["k1", "k2", "k3"]
