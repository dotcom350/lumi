"""Play history and the search screen's recommendations (providers faked, no network)."""

import pytest

from app.services.discover import artist_name


@pytest.fixture()
def app_ctx(client):
    from app.context import ctx

    c = ctx()
    c.discover._cache.clear()
    return c


def _station(uri, title):
    return {"provider": "radio", "id": uri, "uri": uri, "title": title, "subtitle": "Spain, salsa", "artwork": None, "kind": "station"}


def test_played_item_shows_as_recent_and_is_not_recommended_again(client, device, app_ctx, monkeypatch):
    async def displays_ok(*args, **kwargs):
        return True

    async def popular(language, limit=12, near=None):
        assert language in ("en", "es")
        return [_station("https://stream.test/salsa", "Salsa FM"), _station("https://stream.test/jazz", "Jazz FM")]

    monkeypatch.setattr(app_ctx.hub, "to_displays", displays_ok)
    monkeypatch.setattr(app_ctx.radio, "popular", popular)
    auth = {"Authorization": f"Bearer {device['token']}"}
    r = client.post(f"/api/media/{device['id']}/play", json={"provider": "radio", "uri": "https://stream.test/salsa", "title": "Salsa FM", "subtitle": "Spain, salsa"}, headers=auth)
    assert r.status_code == 200, r.text

    body = client.get("/api/discover?providers=radio", headers=auth).json()
    assert body["recent"]["radio"][0]["title"] == "Salsa FM" and body["recent"]["radio"][0]["kind"] == "station"
    assert [s["title"] for s in body["results"]["radio"]] == ["Jazz FM"]  # already-played station left out


def test_youtube_recommendations_follow_recent_artists(client, device, app_ctx, monkeypatch):
    client.portal.call(app_ctx.history.record, "youtube", "seen1", "Tití Me Preguntó", "BadBunnyVEVO", None, "video")
    queries = []

    async def search(query, limit=12, music=False):
        queries.append((query, music))
        prefix = "a" if music else "h"
        return [{"provider": "youtube", "id": f"{prefix}{i}", "uri": f"{prefix}{i}", "title": f"{query} {i}", "kind": "video"} for i in range(3)] + [
            {"provider": "youtube", "id": "seen1", "uri": "seen1", "title": "already played", "kind": "video"}]

    monkeypatch.setattr(app_ctx.youtube, "search", search)
    body = client.get("/api/discover?providers=youtube", headers={"Authorization": f"Bearer {device['token']}"}).json()
    assert ("BadBunny", True) in queries  # VEVO suffix stripped, searched as music
    assert any(not music for _, music in queries)  # plus current hits
    uris = [i["uri"] for i in body["results"]["youtube"]]
    assert "seen1" not in uris and uris[:2] == ["a0", "h0"]  # interleaved artist / hits


def test_youtube_failure_is_reported_not_blank(client, device, app_ctx, monkeypatch):
    async def broken(query, limit=12, music=False):
        raise RuntimeError("yt-dlp down")

    monkeypatch.setattr(app_ctx.youtube, "search", broken)
    body = client.get("/api/discover?providers=youtube", headers={"Authorization": f"Bearer {device['token']}"}).json()
    assert "youtube" in body["errors"] and "youtube" not in body["results"]


def test_spotify_needs_link(client, device):
    body = client.get("/api/discover?providers=spotify", headers={"Authorization": f"Bearer {device['token']}"}).json()
    assert body["unavailable"] == ["spotify"]


def test_artist_name_cleanup():
    assert artist_name("youtube", "Shakira - Topic") == "Shakira"
    assert artist_name("youtube", "KarolGVEVO") == "KarolG"
    assert artist_name("local", "Héctor Lavoe · La Voz") == "Héctor Lavoe"
    assert artist_name("spotify", "Rauw Alejandro, Bad Bunny") == "Rauw Alejandro"


def test_radio_popular_puts_nearby_stations_first():
    import asyncio

    import httpx
    import respx

    from app.services.catalog import RadioSearch

    def station(uuid, url):
        return {"stationuuid": uuid, "url_resolved": url, "url": url, "name": uuid, "country": "US", "tags": "latin", "favicon": ""}

    def directory(request):
        params = dict(request.url.params)
        if "geo_lat" in params:
            assert params["geo_distance"] == "120000"
            return httpx.Response(200, json=[station("near1", "https://s.test/near1"), station("plain", "http://s.test/plain")])
        assert params["language"] == "spanish"
        return httpx.Response(200, json=[station("near1", "https://s.test/near1"), station("pop1", "https://s.test/pop1")])

    with respx.mock:
        respx.get(RadioSearch.API).mock(side_effect=directory)
        items = asyncio.run(RadioSearch().popular("es", limit=5, near=(25.77, -80.19)))
    assert [i["id"] for i in items] == ["near1", "pop1"]  # nearby first, http-only and duplicates dropped
