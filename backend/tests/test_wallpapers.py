import io
import json
import time

import pytest
from PIL import Image

from app.services.wallpapers import Wallpaper, WallpaperService


def photo():
    image = Image.effect_noise((2560, 1440), 32).convert("RGB")
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=95)
    return buf.getvalue()


def test_upload_webp(client, admin):
    data = photo()
    response = client.post("/api/admin/wallpapers", headers=admin, files={"file": ("photo.jpg", data, "image/jpeg")})
    assert response.status_code == 200
    result = client.get(response.json()["url"], headers=admin)
    assert result.headers["content-type"] == "image/webp"
    with Image.open(io.BytesIO(result.content)) as image:
        assert image.format == "WEBP"
        assert image.size == (1920, 1080)
    assert len(result.content) < len(data)
    assert client.delete("/api/admin/wallpapers/" + response.json()["id"], headers=admin).is_success
    assert client.get(response.json()["url"], headers=admin).status_code == 404


def test_invalid_upload(client, admin):
    result = client.post("/api/admin/wallpapers", headers=admin, files={"file": ("bad.jpg", b"invalid", "image/jpeg")})
    assert result.status_code == 422


@pytest.mark.asyncio
async def test_old_collection_offline(tmp_path):
    service = WallpaperService(tmp_path, "test")
    name = "ocean-0123456789abcdef.jpg"
    item = Wallpaper("0123456789abcdef", "ocean", "Sea", "A", "CC", "", "", 2560, 1440, name)
    (service.dir / name).write_bytes(photo())
    (service.dir / "ocean.json").write_text(json.dumps({"items": [vars(item)], "fetched_at": time.time()}))
    entry, = await service.list("ocean")
    assert entry["url"].endswith(".webp")
    path = await service.file_path(entry["url"].split("/")[-1])
    assert path == await service.file_path(name)
    assert path.read_bytes()[8:12] == b"WEBP"
    assert await service.file_path("../" + name) is None
