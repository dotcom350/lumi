"""IP cameras: ONVIF, RTSP and HTTP (MJPEG or a JPEG snapshot), shown on the displays.

A camera is added from one address, the way the camera's app or label gives it:

    onvif://user:pass@192.168.1.64:8000     ONVIF: Lumi asks the camera for its streams and PTZ
    rtsp://user:pass@192.168.1.64:554/...   RTSP stream (rtsps:// too)
    http://192.168.1.64/video.mjpg          MJPEG stream, or a JPEG that is fetched again and again
    192.168.1.64                            just the address: ONVIF is looked for on the usual ports

The list (names, rooms, streams without credentials) is in Settings > cameras, which displays
see; the user and password of each camera are stored encrypted (secret "camera:<id>") and never
leave the server. Browsers can't play RTSP, so ffmpeg turns a stream into MJPEG (a multipart
response an <img> shows): one ffmpeg per camera and quality, shared by everyone watching, and
stopped a little after the last viewer leaves (cheap cameras allow few connections).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime
import hashlib
import json
import logging
import re
import secrets as pysecrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx

from .settings_store import SettingsStore

log = logging.getLogger("lumi.cameras")

ONVIF_PORTS = (80, 8000, 8080, 2020, 8899, 5000)
BOUNDARY = "lumiframe"
IDLE_STOP_S = 8.0
TIMEOUT_S = 8.0
PROTOCOLS = ("onvif", "rtsp", "rtsps", "http", "https")


class CameraError(Exception):
    pass


def secret_key(camera_id: str) -> str:
    return f"camera:{camera_id}"


# --------------------------------------------------------------------------- addresses
@dataclass
class Address:
    scheme: str  # onvif, rtsp, rtsps, http, https
    host: str
    port: int | None
    path: str  # with query
    username: str
    password: str

    def netloc(self, with_auth: bool = False) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        hp = f"{host}:{self.port}" if self.port else host
        if with_auth and self.username:
            return f"{quote(self.username, safe='')}:{quote(self.password, safe='')}@{hp}"
        return hp


def parse_address(text: str) -> Address:
    """Any way a camera's address is written, cleaned up. Raises CameraError when it isn't one."""
    raw = (text or "").strip()
    if not raw:
        raise CameraError("Write the camera's address")
    if "://" not in raw:
        raw = "onvif://" + raw
    scheme = raw.split("://", 1)[0].lower()
    if scheme not in PROTOCOLS:
        raise CameraError(f"Unknown protocol {scheme}:// (use onvif, rtsp or http)")
    # A password may hold @ or / (often unencoded): the credentials end at the last @ that is
    # followed by a host[:port] and then a path, a query or nothing.
    rest = raw.split("://", 1)[1]
    auth = ""
    host_re = re.compile(r"^[A-Za-z0-9.\-\[\]]+(:\d+)?(/|\?|$)")
    for at in sorted((i for i, ch in enumerate(rest) if ch == "@"), reverse=True):
        if host_re.match(rest[at + 1 :]):
            auth, rest = rest[:at], rest[at + 1 :]
            break
    parts = urlsplit(f"{scheme}://{rest}")
    if not parts.hostname:
        raise CameraError("The address has no host")
    user, _, pw = auth.partition(":")
    try:
        port = parts.port
    except ValueError as e:
        raise CameraError("The port is not a number") from e
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    return Address(scheme, parts.hostname, port, path, unquote(user), unquote(pw))


def with_auth(uri: str, username: str, password: str) -> str:
    """A stream address from the camera, with the user and password put in."""
    if not uri or not username:
        return uri
    p = urlsplit(uri)
    host = p.hostname or ""
    hp = f"{host}:{p.port}" if p.port else host
    return urlunsplit((p.scheme, f"{quote(username, safe='')}:{quote(password, safe='')}@{hp}", p.path, p.query, ""))


def strip_auth(uri: str) -> str:
    if not uri:
        return uri
    p = urlsplit(uri)
    host = p.hostname or ""
    hp = f"{host}:{p.port}" if p.port else host
    return urlunsplit((p.scheme, hp, p.path, p.query, ""))


def hide(text: str, password: str) -> str:
    """An error message, never with the password in it."""
    out = text or ""
    for p in {password, quote(password, safe="")} - {""}:
        out = out.replace(p, "****")
    return out


# --------------------------------------------------------------------------- ONVIF
_WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
_WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
_DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
_B64 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-soap-message-security-1.0#Base64Binary"
DEVICE_NS = "http://www.onvif.org/ver10/device/wsdl"
MEDIA_NS = "http://www.onvif.org/ver10/media/wsdl"
PTZ_NS = "http://www.onvif.org/ver20/ptz/wsdl"


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _security(username: str, password: str, offset_s: float = 0.0) -> str:
    if not username:
        return ""
    nonce = pysecrets.token_bytes(16)
    created = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    return (
        f'<Security xmlns="{_WSSE}" s:mustUnderstand="1"><UsernameToken><Username>{_esc(username)}</Username>'
        f'<Password Type="{_DIGEST}">{digest}</Password><Nonce EncodingType="{_B64}">{base64.b64encode(nonce).decode()}</Nonce>'
        f'<Created xmlns="{_WSU}">{created}</Created></UsernameToken></Security>'
    )


def _tag(xml: str, name: str) -> list[str]:
    """Text of every element with this local name (any namespace prefix)."""
    return [m.strip() for m in re.findall(rf"<(?:\w+:)?{name}(?:\s[^>]*)?>([^<]*)</(?:\w+:)?{name}>", xml)]


class Onvif:
    """Just what Lumi needs from ONVIF: device info, profiles, stream URIs, PTZ moves."""

    def __init__(self, host: str, port: int, username: str, password: str) -> None:
        self.base = f"http://{host}:{port}"
        self.host = host
        self.username, self.password = username, password
        self.offset = 0.0  # camera clock minus ours (WS-Security is refused when they differ)
        self.xaddrs: dict[str, str] = {}

    async def call(self, xaddr: str, body: str, auth: bool = True) -> str:
        url = xaddr if xaddr.startswith("http") else self.base + xaddr
        # A camera reports its own address; behind NAT or a changed IP it may be wrong: keep ours.
        p = urlsplit(url)
        url = f"{self.base}{p.path}" + (f"?{p.query}" if p.query else "")
        env = (
            '<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tt="http://www.onvif.org/ver10/schema">'
            f"<s:Header>{_security(self.username, self.password, self.offset) if auth else ''}</s:Header><s:Body>{body}</s:Body></s:Envelope>"
        )
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            r = await client.post(url, content=env.encode(), headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        if r.status_code >= 400:
            text = r.text
            if "NotAuthorized" in text or r.status_code == 401 or "Sender" in text and "uthori" in text:
                raise CameraError("The camera refused the user or password")
            reason = (_tag(text, "Text") or [f"HTTP {r.status_code}"])[0]
            raise CameraError(f"The camera answered: {reason}")
        return r.text

    async def sync_clock(self) -> None:
        with contextlib.suppress(Exception):
            xml = await self.call("/onvif/device_service", f'<GetSystemDateAndTime xmlns="{DEVICE_NS}"/>', auth=False)
            utc = xml.split("UTCDateTime", 1)[1] if "UTCDateTime" in xml else ""
            if utc:
                v = {k: int((_tag(utc, k) or ["0"])[0]) for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")}
                cam = datetime.datetime(v["Year"], v["Month"], v["Day"], v["Hour"], v["Minute"], v["Second"], tzinfo=datetime.timezone.utc)
                self.offset = (cam - datetime.datetime.now(datetime.timezone.utc)).total_seconds()

    async def reachable(self) -> bool:
        try:
            xml = await self.call("/onvif/device_service", f'<GetSystemDateAndTime xmlns="{DEVICE_NS}"/>', auth=False)
            return "Envelope" in xml
        except Exception:  # noqa: BLE001
            return False

    async def info(self) -> dict[str, str]:
        xml = await self.call("/onvif/device_service", f'<GetDeviceInformation xmlns="{DEVICE_NS}"/>')
        return {k.lower(): (_tag(xml, k) or [""])[0] for k in ("Manufacturer", "Model", "FirmwareVersion")}

    async def capabilities(self) -> dict[str, str]:
        xml = await self.call("/onvif/device_service", f'<GetCapabilities xmlns="{DEVICE_NS}"><Category>All</Category></GetCapabilities>')
        for svc in ("Media", "PTZ", "Imaging", "Events"):
            m = re.search(rf"<(?:\w+:)?{svc}>\s*<(?:\w+:)?XAddr>([^<]+)<", xml)
            if m:
                self.xaddrs[svc.lower()] = m.group(1).strip()
        return self.xaddrs

    async def profiles(self) -> list[dict[str, Any]]:
        media = self.xaddrs.get("media", "/onvif/media_service")
        xml = await self.call(media, f'<GetProfiles xmlns="{MEDIA_NS}"/>')
        out: list[dict[str, Any]] = []
        for m in re.finditer(r'<(?:\w+:)?Profiles\b[^>]*\btoken="([^"]+)"[^>]*>(.*?)</(?:\w+:)?Profiles>', xml, re.S):
            token, body = m.group(1), m.group(2)
            enc = body.split("VideoEncoderConfiguration", 1)[1] if "VideoEncoderConfiguration" in body else body
            w, h = (_tag(enc, "Width") or ["0"])[0], (_tag(enc, "Height") or ["0"])[0]
            out.append({
                "token": token,
                "name": (_tag(body, "Name") or [token])[0],
                "width": int(w or 0),
                "height": int(h or 0),
                "ptz": "PTZConfiguration" in body,
            })
        return out

    async def stream_uri(self, token: str) -> str:
        media = self.xaddrs.get("media", "/onvif/media_service")
        xml = await self.call(media, (
            f'<GetStreamUri xmlns="{MEDIA_NS}"><StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>'
            f"<tt:Protocol>RTSP</tt:Protocol></tt:Transport></StreamSetup><ProfileToken>{_esc(token)}</ProfileToken></GetStreamUri>"
        ))
        uri = (_tag(xml, "Uri") or [""])[0].replace("&amp;", "&")
        return self._local(uri)

    async def snapshot_uri(self, token: str) -> str:
        media = self.xaddrs.get("media", "/onvif/media_service")
        try:
            xml = await self.call(media, f'<GetSnapshotUri xmlns="{MEDIA_NS}"><ProfileToken>{_esc(token)}</ProfileToken></GetSnapshotUri>')
        except CameraError:
            return ""
        uri = (_tag(xml, "Uri") or [""])[0].replace("&amp;", "&")
        # Some cameras answer with a picture somewhere on the internet: only the camera's own counts.
        return uri if uri and urlsplit(uri).hostname == self.host else ""

    def _local(self, uri: str) -> str:
        """The camera's stream address, on the host Lumi reaches it at (it may report another)."""
        if not uri:
            return uri
        p = urlsplit(uri)
        hp = f"{self.host}:{p.port}" if p.port else self.host
        return urlunsplit((p.scheme, hp, p.path, p.query, ""))

    async def move(self, token: str, pan: float, tilt: float, zoom: float) -> None:
        ptz = self.xaddrs.get("ptz", "/onvif/PTZ")
        await self.call(ptz, (
            f'<ContinuousMove xmlns="{PTZ_NS}"><ProfileToken>{_esc(token)}</ProfileToken><Velocity>'
            f'<tt:PanTilt x="{pan:.2f}" y="{tilt:.2f}"/>' + (f'<tt:Zoom x="{zoom:.2f}"/>' if zoom else "") + "</Velocity></ContinuousMove>"
        ))

    async def stop(self, token: str) -> None:
        ptz = self.xaddrs.get("ptz", "/onvif/PTZ")
        await self.call(ptz, f'<Stop xmlns="{PTZ_NS}"><ProfileToken>{_esc(token)}</ProfileToken><PanTilt>true</PanTilt><Zoom>true</Zoom></Stop>')


# --------------------------------------------------------------------------- ffmpeg
async def ffprobe(uri: str, timeout: float = 12.0) -> dict[str, Any]:
    args = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height", "-of", "json"]
    if uri.startswith("rtsp"):
        args += ["-rtsp_transport", "tcp"]
    proc = await asyncio.create_subprocess_exec(*args, "-i", uri, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise CameraError("The camera did not send video in time") from None
    if proc.returncode != 0:
        msg = err.decode(errors="replace").strip().splitlines()
        text = msg[-1] if msg else "no video"
        if "401" in text or "nauthorized" in text:
            raise CameraError("The camera refused the user or password")
        raise CameraError(f"No video: {text}")
    streams = json.loads(out or b"{}").get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video:
        raise CameraError("The camera sends no video")
    return {
        "codec": video.get("codec_name", ""),
        "width": video.get("width", 0),
        "height": video.get("height", 0),
        "audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def mjpeg_args(source: str, kind: str, fps: int, width: int) -> list[str]:
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
    if source.startswith("rtsp"):
        args += ["-rtsp_transport", "tcp", "-timeout", "10000000"]
    if kind == "mjpeg":
        args += ["-f", "mjpeg"]
    args += ["-i", source, "-an", "-vf", f"fps={fps},scale='min({width},iw)':-2", "-q:v", "6", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]
    return args


def split_jpegs(buf: bytearray) -> list[bytes]:
    """Whole JPEG pictures at the front of buf (removed from it); a partial one stays."""
    out: list[bytes] = []
    while True:
        start = buf.find(b"\xff\xd8")
        if start < 0:
            buf.clear()
            return out
        end = buf.find(b"\xff\xd9", start + 2)
        if end < 0:
            if start:
                del buf[:start]
            return out
        out.append(bytes(buf[start : end + 2]))
        del buf[: end + 2]


@dataclass
class Feed:
    """One camera picture source shared by every viewer."""

    key: str
    source: str
    kind: str  # rtsp, mjpeg, snapshot
    password: str = ""
    fps: int = 10
    width: int = 1280
    frame: bytes = b""
    frame_at: float = 0.0
    error: str = ""
    viewers: int = 0
    last_viewer: float = field(default_factory=time.monotonic)
    task: asyncio.Task | None = None
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)

    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self) -> None:
        if not self.running():
            self.task = asyncio.create_task(self._run())

    async def _publish(self, jpg: bytes) -> None:
        self.frame, self.frame_at, self.error = jpg, time.monotonic(), ""
        async with self.changed:
            self.changed.notify_all()

    async def _run(self) -> None:
        backoff = 1.0
        while True:
            if self.viewers <= 0 and time.monotonic() - self.last_viewer > IDLE_STOP_S:
                return
            try:
                if self.kind == "snapshot":
                    await self._poll()
                else:
                    await self._ffmpeg()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.error = hide(str(e), self.password) or "no picture"
                log.info("camera %s: %s", self.key, self.error)
            async with self.changed:
                self.changed.notify_all()
            await asyncio.sleep(backoff)
            backoff = min(15.0, backoff * 2)

    async def _poll(self) -> None:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=True) as client:
            p = urlsplit(self.source)
            auth = None
            if p.username:
                auth = httpx.DigestAuth(unquote(p.username), unquote(p.password or ""))
            url = strip_auth(self.source)
            while self.viewers > 0 or time.monotonic() - self.last_viewer < IDLE_STOP_S:
                r = await client.get(url, auth=auth)
                if r.status_code == 401 and auth is not None:
                    auth = httpx.BasicAuth(unquote(p.username or ""), unquote(p.password or ""))
                    r = await client.get(url, auth=auth)
                if r.status_code >= 400:
                    raise CameraError(f"HTTP {r.status_code}")
                await self._publish(r.content)
                await asyncio.sleep(max(0.2, 1 / max(1, self.fps)))

    async def _ffmpeg(self) -> None:
        proc = await asyncio.create_subprocess_exec(
            *mjpeg_args(self.source, self.kind, self.fps, self.width),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        buf = bytearray()
        got = False
        try:
            assert proc.stdout is not None
            while self.viewers > 0 or time.monotonic() - self.last_viewer < IDLE_STOP_S:
                try:
                    chunk = await asyncio.wait_for(proc.stdout.read(65536), 15)
                except asyncio.TimeoutError:
                    raise CameraError("The camera stopped sending pictures") from None
                if not chunk:
                    break
                buf.extend(chunk)
                for jpg in split_jpegs(buf):
                    got = True
                    await self._publish(jpg)
        finally:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            err = b""
            with contextlib.suppress(Exception):
                err = await asyncio.wait_for(proc.stderr.read(), 2) if proc.stderr else b""
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 3)
        if not got:
            lines = err.decode(errors="replace").strip().splitlines()
            raise CameraError(lines[-1] if lines else "no picture")


# --------------------------------------------------------------------------- service
class Cameras:
    def __init__(self, store: SettingsStore) -> None:
        self.store = store
        self.feeds: dict[str, Feed] = {}
        self._onvif: dict[str, Onvif] = {}

    # ---------------------------------------------------------------- list
    async def items(self) -> list[dict[str, Any]]:
        return [dict(c) for c in (await self.store.get()).cameras.items]

    async def get(self, camera_id: str) -> dict[str, Any]:
        for c in await self.items():
            if c["id"] == camera_id:
                return c
        raise CameraError("No such camera")

    async def find(self, name: str | None) -> dict[str, Any]:
        """A camera by its spoken name or room ("la de la sala"); the only one if there's one."""
        items = [c for c in await self.items() if c.get("enabled", True)]
        if not items:
            raise CameraError("No cameras are set up (Admin > Cameras)")
        if not name:
            if len(items) == 1:
                return items[0]
            raise CameraError("Which camera? " + ", ".join(c["name"] for c in items))
        needle = name.strip().lower()
        for test in (lambda c: needle in (c["name"].lower(), c.get("room", "").lower()),
                     lambda c: needle in c["name"].lower() or needle in c.get("room", "").lower() or c["name"].lower() in needle):
            for c in items:
                if test(c):
                    return c
        raise CameraError(f"No camera called {name}. Cameras: " + ", ".join(c["name"] for c in items))

    async def credentials(self, camera_id: str) -> tuple[str, str]:
        raw = await self.store.get_secret(secret_key(camera_id))
        if not raw:
            return "", ""
        with contextlib.suppress(Exception):
            d = json.loads(raw)
            return d.get("username", ""), d.get("password", "")
        return "", ""

    async def _save_list(self, items: list[dict[str, Any]]) -> None:
        await self.store.update({"cameras": {"items": items}})

    # ---------------------------------------------------------------- probe
    async def probe(self, address: str, username: str | None = None, password: str | None = None) -> dict[str, Any]:
        """Look at a camera from its address: what it is, its streams, whether it moves."""
        a = parse_address(address)
        user = a.username if username is None or username == "" else username
        pw = a.password if password is None or password == "" else password
        if a.scheme == "onvif":
            return await self._probe_onvif(a, user, pw)
        if a.scheme in ("rtsp", "rtsps"):
            uri = f"{a.scheme}://{a.netloc()}{a.path or '/'}"
            v = await ffprobe(with_auth(uri, user, pw))
            return {
                "protocol": "rtsp", "host": a.netloc(), "model": "",
                "streams": [{"label": f"{v['width']}x{v['height']}", "uri": uri, "width": v["width"], "height": v["height"]}],
                "ptz": False, "audio": v["audio"], "username": user,
            }
        return await self._probe_http(a, user, pw)

    async def _probe_onvif(self, a: Address, user: str, pw: str) -> dict[str, Any]:
        ports = [a.port] if a.port else list(ONVIF_PORTS)
        cam = None
        for port in ports:
            o = Onvif(a.host, port, user, pw)
            if await o.reachable():
                cam = o
                break
        if not cam:
            where = f"{a.host}:{a.port}" if a.port else f"{a.host} (ports {', '.join(map(str, ONVIF_PORTS))})"
            raise CameraError(f"No ONVIF camera answers at {where}. Is ONVIF turned on in the camera's app?")
        await cam.sync_clock()
        info = await cam.info()
        await cam.capabilities()
        profiles = await cam.profiles()
        if not profiles:
            raise CameraError("The camera has no video profiles")
        streams = []
        for p in profiles:
            uri = await cam.stream_uri(p["token"])
            if uri:
                streams.append({"label": f"{p['width']}x{p['height']}" if p["width"] else p["name"], "uri": uri,
                                "width": p["width"], "height": p["height"], "token": p["token"]})
        if not streams:
            raise CameraError("The camera gave no stream address")
        streams.sort(key=lambda s: -(s["width"] * s["height"]))
        snapshot = await cam.snapshot_uri(streams[0]["token"])
        maker, model = info.get("manufacturer", ""), info.get("model", "")
        # Generic makers ("PPS IPC based on ONVIF") add nothing: the model alone then.
        if maker and model and "onvif" not in maker.lower() and len(maker) <= 20 and not model.lower().startswith(maker.lower()):
            model = f"{maker} {model}"
        model = (model or maker).strip()
        # The small stream is what's checked: it opens fastest.
        v = await ffprobe(with_auth(streams[-1]["uri"], user, pw))
        return {
            "protocol": "onvif", "host": f"{a.host}:{cam.base.rsplit(':', 1)[1]}", "model": model,
            "streams": streams, "snapshot": snapshot,
            "ptz": bool(cam.xaddrs.get("ptz")) and any(p["ptz"] for p in profiles),
            "audio": v["audio"], "username": user,
        }

    async def _probe_http(self, a: Address, user: str, pw: str) -> dict[str, Any]:
        uri = f"{a.scheme}://{a.netloc()}{a.path or '/'}"
        auth: httpx.Auth | None = httpx.DigestAuth(user, pw) if user else None
        async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=True) as client:
            try:
                async with client.stream("GET", uri, auth=auth) as r:
                    if r.status_code == 401 and user:
                        auth = None
                    status, ctype = r.status_code, r.headers.get("content-type", "")
                if status == 401 and user:
                    async with client.stream("GET", uri, auth=httpx.BasicAuth(user, pw)) as r:
                        status, ctype = r.status_code, r.headers.get("content-type", "")
            except httpx.HTTPError as e:
                raise CameraError(f"Can't reach {a.netloc()}: {type(e).__name__}") from e
        if status == 401:
            raise CameraError("The camera refused the user or password")
        if status >= 400:
            raise CameraError(f"The camera answered HTTP {status}")
        if "multipart" in ctype:
            kind = "mjpeg"
        elif ctype.startswith("image/"):
            kind = "snapshot"
        else:
            raise CameraError(f"That address is not a video or a picture ({ctype or 'unknown'}). Try the camera's MJPEG or snapshot address.")
        return {"protocol": "http", "host": a.netloc(), "model": "", "http_kind": kind,
                "streams": [{"label": "MJPEG" if kind == "mjpeg" else "Snapshot", "uri": uri, "width": 0, "height": 0}],
                "ptz": False, "audio": False, "username": user}

    # ---------------------------------------------------------------- save
    async def save(self, data: dict[str, Any], camera_id: str | None = None) -> dict[str, Any]:
        """Add a camera (probing it first) or change one. Only the server keeps the password."""
        items = await self.items()
        old = next((c for c in items if c["id"] == camera_id), None) if camera_id else None
        if camera_id and not old:
            raise CameraError("No such camera")
        address = (data.get("address") or "").strip()
        user_in = data.get("username")
        pw_in = data.get("password")
        old_user, old_pw = await self.credentials(camera_id) if old else ("", "")
        entry = dict(old or {})
        if address or not old:
            a = parse_address(address)
            user = user_in if user_in else (a.username or old_user)
            pw = pw_in if pw_in else (a.password or old_pw)
            found = await self.probe(address, user, pw)
            entry.update({
                "protocol": found["protocol"], "host": found["host"], "model": found.get("model", ""),
                "streams": [{k: s.get(k) for k in ("label", "uri", "width", "height", "token")} for s in found["streams"]],
                "snapshot": found.get("snapshot", ""), "ptz": found["ptz"], "audio": found["audio"],
                "http_kind": found.get("http_kind", ""),
            })
        else:
            user = user_in if user_in is not None and user_in != "" else old_user
            pw = pw_in if pw_in else old_pw
        entry["id"] = entry.get("id") or uuid.uuid4().hex[:10]
        entry["name"] = (data.get("name") or entry.get("name") or entry.get("model") or "Camera").strip()[:48]
        entry["room"] = (data.get("room") if data.get("room") is not None else entry.get("room", "")).strip()[:48]
        entry["enabled"] = bool(data["enabled"]) if data.get("enabled") is not None else entry.get("enabled", True)
        entry["quality"] = data.get("quality") or entry.get("quality") or "auto"
        if data.get("alerts") is not None:
            entry["alerts"] = bool(data["alerts"])
        if data.get("alert_labels") is not None:
            from .detector import ALERT_LABELS

            entry["alert_labels"] = [x for x in data["alert_labels"] if x in ALERT_LABELS] or ["person"]
        entry.setdefault("alerts", False)
        entry.setdefault("alert_labels", ["person"])
        await self.store.set_secret(secret_key(entry["id"]), json.dumps({"username": user, "password": pw}))
        if old:
            items = [entry if c["id"] == entry["id"] else c for c in items]
            await self._drop_feeds(entry["id"])
            self._onvif.pop(entry["id"], None)
        else:
            items.append(entry)
        await self._save_list(items)
        return self.public(entry, user)

    async def delete(self, camera_id: str) -> None:
        items = [c for c in await self.items() if c["id"] != camera_id]
        await self._save_list(items)
        await self.store.set_secret(secret_key(camera_id), None)
        await self._drop_feeds(camera_id)
        self._onvif.pop(camera_id, None)

    @staticmethod
    def public(entry: dict[str, Any], username: str = "") -> dict[str, Any]:
        return {**entry, "username": username}

    # ---------------------------------------------------------------- pictures
    def _pick(self, cam: dict[str, Any], quality: str) -> dict[str, Any]:
        streams = cam.get("streams") or []
        if not streams:
            raise CameraError("The camera has no stream")
        q = cam.get("quality", "auto") if quality == "auto" else quality
        if q == "high":
            return streams[0]
        if q == "low":
            return streams[-1]
        # auto: the small stream for a tile, the big one full screen (the caller says which)
        return streams[-1]

    async def feed(self, camera_id: str, quality: str = "low") -> Feed:
        cam = await self.get(camera_id)
        stream = self._pick(cam, quality)
        key = f"{camera_id}:{stream['uri']}"
        f = self.feeds.get(key)
        if f is None:
            user, pw = await self.credentials(camera_id)
            if cam["protocol"] == "http":
                kind = "snapshot" if cam.get("http_kind") == "snapshot" else "mjpeg"
            else:
                kind = "rtsp"
            f = Feed(key=key, source=with_auth(stream["uri"], user, pw), kind=kind, password=pw,
                     fps=10 if quality != "high" else 12, width=1920 if quality == "high" else 960)
            self.feeds[key] = f
        return f

    async def mjpeg(self, camera_id: str, quality: str = "low") -> AsyncIterator[bytes]:
        f = await self.feed(camera_id, quality)
        f.viewers += 1
        f.start()
        try:
            sent_at = 0.0
            waited = time.monotonic()
            while True:
                if f.frame_at > sent_at:
                    sent_at = f.frame_at
                    waited = time.monotonic()
                    yield (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(f.frame)}\r\n\r\n").encode() + f.frame + b"\r\n"
                elif time.monotonic() - waited > 60:
                    return  # nothing for a minute: the viewer's <img> reconnects
                if not f.running():
                    f.start()
                async with f.changed:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(f.changed.wait(), 5)
        finally:
            f.viewers -= 1
            f.last_viewer = time.monotonic()

    async def snapshot(self, camera_id: str) -> bytes:
        """One recent picture: the shared feed's latest, or a short look at the camera."""
        f = await self.feed(camera_id, "low")
        if f.frame and time.monotonic() - f.frame_at < 3:
            return f.frame
        f.viewers += 1
        f.start()
        try:
            deadline = time.monotonic() + 15
            start_at = f.frame_at
            while time.monotonic() < deadline:
                if f.frame_at > start_at:
                    return f.frame
                async with f.changed:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(f.changed.wait(), 2)
            raise CameraError(f.error or "The camera did not send a picture")
        finally:
            f.viewers -= 1
            f.last_viewer = time.monotonic()

    def status(self, camera_id: str) -> str:
        for k, f in self.feeds.items():
            if k.startswith(camera_id + ":") and f.error:
                return f.error
        return ""

    async def _drop_feeds(self, camera_id: str) -> None:
        for k in [k for k in self.feeds if k.startswith(camera_id + ":")]:
            f = self.feeds.pop(k)
            if f.task:
                f.task.cancel()

    async def close(self) -> None:
        for f in self.feeds.values():
            if f.task:
                f.task.cancel()
        self.feeds.clear()

    # ---------------------------------------------------------------- PTZ
    async def _cam(self, camera_id: str) -> tuple[Onvif, str]:
        cam = await self.get(camera_id)
        if cam.get("protocol") != "onvif" or not cam.get("ptz"):
            raise CameraError("This camera can't move")
        o = self._onvif.get(camera_id)
        if o is None:
            user, pw = await self.credentials(camera_id)
            host, _, port = cam["host"].rpartition(":")
            o = Onvif(host.strip("[]"), int(port or 80), user, pw)
            await o.sync_clock()
            await o.capabilities()
            self._onvif[camera_id] = o
        token = next((s.get("token") for s in cam["streams"] if s.get("token")), "")
        return o, token

    async def move(self, camera_id: str, direction: str, seconds: float = 0.5) -> None:
        """Turn the camera: left, right, up, down, zoom_in, zoom_out (a short nudge), or stop."""
        o, token = await self._cam(camera_id)
        if direction == "stop":
            await o.stop(token)
            return
        speed = 0.5
        pan, tilt, zoom = {
            "left": (-speed, 0, 0), "right": (speed, 0, 0), "up": (0, speed, 0), "down": (0, -speed, 0),
            "zoom_in": (0, 0, speed), "zoom_out": (0, 0, -speed),
        }.get(direction, (0, 0, 0))
        if not (pan or tilt or zoom):
            raise CameraError(f"Unknown direction {direction}")
        await o.move(token, pan, tilt, zoom)
        await asyncio.sleep(max(0.15, min(3.0, seconds)))
        with contextlib.suppress(Exception):
            await o.stop(token)
