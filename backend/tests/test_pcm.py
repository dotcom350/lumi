"""Raw PCM for iOS displays: files and byte streams decode to 16-bit stereo at the asked rate."""

import asyncio
import io
import math
import struct
import wave

from app.services.streams import pcm_from


def _wav(seconds: float, rate: int = 22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(int(seconds * rate))))
    return buf.getvalue()


async def _collect(gen) -> bytes:
    return b"".join([chunk async for chunk in gen])


def test_a_file_decodes_from_an_offset(tmp_path):
    path = tmp_path / "song.wav"
    path.write_bytes(_wav(2.0))
    data = asyncio.run(_collect(pcm_from(None, 48000, path=str(path), start_s=0.5)))
    assert len(data) % 4 == 0 and abs(len(data) / 4 / 48000 - 1.5) < 0.03
    left, right = struct.unpack("<hh", data[4000:4004])
    assert left == right  # mono source on both channels


def test_a_byte_stream_decodes_as_it_arrives():
    async def station():
        raw = _wav(1.0)
        for i in range(0, len(raw), 1000):
            yield raw[i:i + 1000]
            await asyncio.sleep(0)

    data = asyncio.run(_collect(pcm_from(station(), 44100)))
    assert abs(len(data) / 4 / 44100 - 1.0) < 0.03
