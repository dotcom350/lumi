import json
import subprocess
from pathlib import Path

import pytest

from app.services import video_wallpapers as vw


def _clip(path: Path, codec: str = "libx264", seconds: int = 2) -> Path:
    """A short test video with a sound track (the wallpaper must drop it)."""
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=10:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:v", codec, "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


def _streams(path: Path) -> list[str]:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "json", str(path)],
                         capture_output=True, check=True).stdout
    return [f"{s['codec_type']}:{s['codec_name']}" for s in json.loads(out)["streams"]]


def test_youtube_links_are_recognised():
    assert vw.youtube_id("https://youtu.be/MJMCNbn7gU4") == "MJMCNbn7gU4"
    assert vw.youtube_id("https://youtu.be/MJMCNbn7gU4?si=abc") == "MJMCNbn7gU4"
    assert vw.youtube_id("https://www.youtube.com/watch?v=MJMCNbn7gU4&t=3") == "MJMCNbn7gU4"
    assert vw.youtube_id("youtube.com/shorts/MJMCNbn7gU4") == "MJMCNbn7gU4"
    assert vw.youtube_id("https://m.youtube.com/watch?feature=x&v=MJMCNbn7gU4") == "MJMCNbn7gU4"
    assert vw.youtube_id("MJMCNbn7gU4") == "MJMCNbn7gU4"
    assert vw.youtube_id("https://example.com/watch?v=MJMCNbn7gU4") is None
    assert vw.youtube_id("not a link") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("codec", ["libx264", "mpeg4"])
async def test_finish_makes_a_silent_web_video(tmp_path, codec):
    src = _clip(tmp_path / "in.mp4", codec)
    out, thumb = tmp_path / "out.mp4", tmp_path / "out.jpg"
    done = await vw.finish(src, out, thumb)
    assert _streams(out) == ["video:h264"]  # sound removed, H.264 for every browser
    assert thumb.stat().st_size > 500
    assert 1.5 < done["duration"] <= 2.5
    head = out.read_bytes()[:4096]
    assert head.find(b"moov") < head.find(b"mdat") or b"mdat" not in head  # index first: starts playing at once


def test_video_wallpapers_api(client, admin, tmp_path):
    src = _clip(tmp_path / "loop.mp4")
    r = client.post("/api/admin/wallpapers/videos/upload", files={"file": ("Lotus loop.mp4", src.read_bytes(), "video/mp4")}, headers=admin)
    assert r.status_code == 200, r.text
    vid = r.json()["id"]

    videos = client.get("/api/wallpapers/videos", headers=admin).json()
    item = next(v for v in videos if v["id"] == vid)
    assert item["status"] == "ready" and item["title"] == "Lotus loop" and item["url"] == f"/api/wallpapers/videos/{vid}.mp4"
    assert any(v["id"] == vid for v in client.get("/api/wallpapers", headers=admin).json()["videos"])

    assert client.get(f"/api/wallpapers/videos/{vid}.mp4").status_code == 401
    part = client.get(f"/api/wallpapers/videos/{vid}.mp4", headers={**admin, "Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100 and part.headers["content-type"] == "video/mp4"
    assert client.get(f"/api/wallpapers/videos/{vid}.jpg", headers=admin).headers["content-type"] == "image/jpeg"
    assert client.get("/api/wallpapers/videos/..%2Fsecret.mp4", headers=admin).status_code == 404

    bad = client.post("/api/admin/wallpapers/videos/upload", files={"file": ("x.txt", b"hello", "text/plain")}, headers=admin)
    assert bad.status_code == 415
    broken = client.post("/api/admin/wallpapers/videos/upload", files={"file": ("x.mp4", b"not a video", "video/mp4")}, headers=admin)
    assert broken.status_code == 422

    assert client.post("/api/admin/wallpapers/videos", json={"url": "https://example.com/video"}, headers=admin).status_code == 422

    assert client.delete(f"/api/admin/wallpapers/videos/{vid}", headers=admin).json() == {"ok": True}
    assert client.get(f"/api/wallpapers/videos/{vid}.mp4", headers=admin).status_code == 404
    assert client.delete(f"/api/admin/wallpapers/videos/{vid}", headers=admin).status_code == 404


@pytest.mark.asyncio
async def test_youtube_download_flow(tmp_path, monkeypatch):
    """The link is resolved, downloaded (only the first 10 minutes of a long video) and saved."""
    calls: list[tuple[str, ...]] = []
    real_run = vw._run

    async def fake_run(*args, timeout):
        if args[0] != "yt-dlp":
            return await real_run(*args, timeout=timeout)
        calls.append(args)
        if "-J" in args:
            return 0, json.dumps({"title": "Lakeside Garden", "duration": 3600}).encode(), b""
        out = Path(args[args.index("-o") + 1].replace("%(ext)s", "mp4"))
        _clip(out)
        return 0, b"", b""

    class DB:
        rows: list[tuple] = []

        async def execute(self, sql, params):
            self.rows.append(params)

    monkeypatch.setattr(vw, "_run", fake_run)
    service = vw.VideoWallpapers(DB(), tmp_path / "videos")
    job = service.add_youtube("https://youtu.be/MJMCNbn7gU4")
    assert job["status"] == "downloading"
    assert service.add_youtube("https://youtu.be/MJMCNbn7gU4")["id"] == job["id"]  # same link twice: one download
    for t in list(service._tasks):
        await t
    assert calls[0][-1] == "https://www.youtube.com/watch?v=MJMCNbn7gU4"
    assert "--download-sections" in calls[1] and "*0-600" in calls[1]
    assert job["id"] not in service.jobs
    assert DB.rows[-1][:3] == (job["id"], "Lakeside Garden", "youtube:MJMCNbn7gU4")
    assert _streams(service.video_path(job["id"])) == ["video:h264"]
    assert not list((tmp_path / "videos").glob(".*"))  # work folder removed

    # A passing bot check: asked again, it works.
    monkeypatch.setattr(vw, "RETRY_PAUSE_S", 0)
    tries = {"n": 0}

    async def flaky(*args, timeout):
        if args[0] == "yt-dlp" and "-J" in args:
            tries["n"] += 1
            if tries["n"] < 3:
                return 1, b"", b"ERROR: Sign in to confirm you're not a bot"
            assert "youtube:player_client=android_vr" in args
        return await fake_run(*args, timeout=timeout)

    monkeypatch.setattr(vw, "_run", flaky)
    again = service.add_youtube("https://youtu.be/BBBBBBBBBBB")
    for t in list(service._tasks):
        await t
    assert tries["n"] == 3 and again["id"] not in service.jobs and service.video_path(again["id"])

    async def refused(*args, timeout):
        return 1, b"", b"ERROR: Video unavailable"

    monkeypatch.setattr(vw, "_run", refused)
    bad = service.add_youtube("https://youtu.be/AAAAAAAAAAA")
    for t in list(service._tasks):
        await t
    assert bad["status"] == "error" and "Video unavailable" in bad["error"]
    assert await service.delete(bad["id"]) and bad["id"] not in service.jobs


def test_health_gives_the_server_time(client):
    import time as _t

    body = client.get(f"/api/health?c={(_t.time() + 3 * 3600) * 1000}").json()
    assert abs(body["time"] - _t.time()) < 5
