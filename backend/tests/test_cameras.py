import httpx
import pytest
import respx

from app.services import cameras as cammod
from app.services.cameras import CameraError, hide, parse_address, split_jpegs, strip_auth, with_auth

CAM = "http://10.9.9.9:8000"

ENVELOPE = '<?xml version="1.0"?><SOAP-ENV:Envelope xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope" xmlns:tt="http://www.onvif.org/ver10/schema" xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:trt="http://www.onvif.org/ver10/media/wsdl"><SOAP-ENV:Body>{}</SOAP-ENV:Body></SOAP-ENV:Envelope>'

TIME = ENVELOPE.format("<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:UTCDateTime><tt:Time><tt:Hour>1</tt:Hour><tt:Minute>2</tt:Minute><tt:Second>3</tt:Second></tt:Time><tt:Date><tt:Year>2026</tt:Year><tt:Month>12</tt:Month><tt:Day>25</tt:Day></tt:Date></tt:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>")
INFO = ENVELOPE.format("<tds:GetDeviceInformationResponse><tds:Manufacturer>PPS</tds:Manufacturer><tds:Model>Mini 12S</tds:Model><tds:FirmwareVersion>5.3</tds:FirmwareVersion></tds:GetDeviceInformationResponse>")
CAPS = ENVELOPE.format("<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Device><tt:XAddr>http://10.9.9.9:8000/onvif/device_service</tt:XAddr></tt:Device><tt:Media><tt:XAddr>http://192.168.1.50:8000/onvif/Media</tt:XAddr></tt:Media><tt:PTZ><tt:XAddr>http://10.9.9.9:8000/onvif/PTZ</tt:XAddr></tt:PTZ></tds:Capabilities></tds:GetCapabilitiesResponse>")
PROFILES = ENVELOPE.format(
    '<trt:GetProfilesResponse>'
    '<trt:Profiles fixed="true" token="P0"><tt:Name>main</tt:Name><tt:VideoEncoderConfiguration token="V0"><tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution></tt:VideoEncoderConfiguration><tt:PTZConfiguration token="Z"/></trt:Profiles>'
    '<trt:Profiles fixed="true" token="P1"><tt:Name>sub</tt:Name><tt:VideoEncoderConfiguration token="V1"><tt:Resolution><tt:Width>640</tt:Width><tt:Height>360</tt:Height></tt:Resolution></tt:VideoEncoderConfiguration><tt:PTZConfiguration token="Z"/></trt:Profiles>'
    '</trt:GetProfilesResponse>'
)


def uri_reply(uri):
    return ENVELOPE.format(f"<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>{uri}</tt:Uri></trt:MediaUri></trt:GetStreamUriResponse>")


def test_addresses_in_every_form():
    a = parse_address("onvif://admin:Example*Pass2026@192.168.1.64:8000")
    assert (a.scheme, a.host, a.port, a.username, a.password) == ("onvif", "192.168.1.64", 8000, "admin", "Example*Pass2026")
    a = parse_address("rtsp://user:p@ss/w0rd@cam.local:554/Streaming/Channels/101?x=1")
    assert (a.host, a.port, a.username, a.password, a.path) == ("cam.local", 554, "user", "p@ss/w0rd", "/Streaming/Channels/101?x=1")
    a = parse_address("10.0.0.7")
    assert (a.scheme, a.host, a.port, a.username) == ("onvif", "10.0.0.7", None, "")
    assert parse_address("http://10.0.0.8/video.mjpg").scheme == "http"
    with pytest.raises(CameraError):
        parse_address("ftp://x")
    with pytest.raises(CameraError):
        parse_address("")
    uri = with_auth("rtsp://192.168.1.64:8554/ch/101", "admin", "a*b@c")
    assert uri == "rtsp://admin:a%2Ab%40c@192.168.1.64:8554/ch/101"
    assert strip_auth(uri) == "rtsp://192.168.1.64:8554/ch/101"
    assert "a*b@c" not in hide("failed rtsp://admin:a*b@c@host", "a*b@c")


def test_pictures_are_cut_from_the_ffmpeg_output():
    buf = bytearray(b"junk\xff\xd8one\xff\xd9\xff\xd8two\xff\xd9\xff\xd8thr")
    assert split_jpegs(buf) == [b"\xff\xd8one\xff\xd9", b"\xff\xd8two\xff\xd9"]
    assert bytes(buf) == b"\xff\xd8thr"
    buf.extend(b"ee\xff\xd9")
    assert split_jpegs(buf) == [b"\xff\xd8three\xff\xd9"] and not buf


@respx.mock
def test_add_an_onvif_camera_from_one_address(client, admin, device, monkeypatch):
    probed = []

    async def fake_ffprobe(uri, timeout=12.0):
        probed.append(uri)
        return {"codec": "h264", "width": 640, "height": 360, "audio": True}

    monkeypatch.setattr(cammod, "ffprobe", fake_ffprobe)
    calls = []

    def device_service(request):
        body = request.content.decode()
        calls.append(body)
        if "GetSystemDateAndTime" in body:
            return httpx.Response(200, text=TIME)
        if "GetDeviceInformation" in body:
            assert "PasswordDigest" in body and "<Username>admin</Username>" in body
            return httpx.Response(200, text=INFO)
        return httpx.Response(200, text=CAPS)

    def media(request):
        body = request.content.decode()
        calls.append(body)
        if "GetProfiles" in body:
            return httpx.Response(200, text=PROFILES)
        if "GetSnapshotUri" in body:  # a picture on the internet, not the camera's: ignored
            return httpx.Response(200, text=uri_reply("http://www.example.com/pic.jpg"))
        token = "101" if "<ProfileToken>P0<" in body else "102"
        return httpx.Response(200, text=uri_reply(f"rtsp://192.168.1.50:8554/Streaming/Channels/{token}"))

    ptz = []
    respx.post(f"{CAM}/onvif/device_service").mock(side_effect=device_service)
    respx.post(f"{CAM}/onvif/Media").mock(side_effect=media)  # reported on another IP: Lumi keeps the one it reached
    respx.post(f"{CAM}/onvif/PTZ").mock(side_effect=lambda r: (ptz.append(r.content.decode()), httpx.Response(200, text=ENVELOPE.format("")))[1])

    address = "onvif://admin:se*cret@10.9.9.9:8000"
    found = client.post("/api/admin/cameras/probe", json={"address": address}, headers=admin).json()
    assert found["ok"] and found["model"] == "PPS Mini 12S" and found["ptz"] and found["audio"]
    assert [s["uri"] for s in found["streams"]] == ["rtsp://10.9.9.9:8554/Streaming/Channels/101", "rtsp://10.9.9.9:8554/Streaming/Channels/102"]
    assert found["snapshot"] == "" and probed[-1] == "rtsp://admin:se%2Acret@10.9.9.9:8554/Streaming/Channels/102"

    cam = client.post("/api/admin/cameras", json={"address": address, "name": "Cocina", "room": "Cocina"}, headers=admin).json()
    assert cam["name"] == "Cocina" and cam["username"] == "admin" and "password" not in cam

    # Displays see the camera, never its password
    settings = client.get("/api/settings", headers={"Authorization": f"Bearer {device['token']}"}).json()
    assert "se*cret" not in str(settings) and "se%2Acret" not in str(settings)
    assert settings["cameras"]["items"][0]["streams"][0]["uri"] == "rtsp://10.9.9.9:8554/Streaming/Channels/101"
    listed = client.get("/api/cameras", headers={"Authorization": f"Bearer {device['token']}"}).json()
    assert listed[0]["name"] == "Cocina" and listed[0]["ptz"] is True

    admin_list = client.get("/api/admin/cameras", headers=admin).json()
    assert admin_list[0]["has_password"] and admin_list[0]["username"] == "admin"

    # Rename without the password again: the stored one stays
    r = client.put(f"/api/admin/cameras/{cam['id']}", json={"name": "Cocina grande"}, headers=admin).json()
    assert r["name"] == "Cocina grande"
    from app.context import ctx

    assert client.portal.call(ctx().assistant.cameras.credentials, cam["id"]) == ("admin", "se*cret")

    # Nova: show it, list them, move it
    out = client.portal.call(ctx().assistant.run_tool, device["id"], "cameras", {"action": "list"}, "es")
    assert out["cameras"][0]["name"] == "Cocina grande" and out["cameras"][0]["can_move"]
    out = client.portal.call(ctx().assistant.run_tool, device["id"], "cameras", {"action": "show", "camera": "cocina"}, "es")
    assert out.get("showing") == ["Cocina grande"] or "display" in str(out.get("error", ""))
    out = client.portal.call(ctx().assistant.run_tool, device["id"], "cameras", {"action": "move", "direction": "left", "seconds": 0.2}, "es")
    assert out["moved"] == "left"
    assert "ContinuousMove" in ptz[0] and 'x="-0.50"' in ptz[0] and "<ProfileToken>P0</ProfileToken>" in ptz[0]
    assert "<Stop" in ptz[-1]
    out = client.portal.call(ctx().assistant.run_tool, device["id"], "cameras", {"action": "show", "camera": "garaje"}, "es")
    assert out["ok"] is False and "Cocina grande" in out["error"]

    assert client.get("/api/cameras/nope/snapshot.jpg", headers=admin).status_code == 404
    assert client.delete(f"/api/admin/cameras/{cam['id']}", headers=admin).json()["ok"]
    assert client.get("/api/admin/cameras", headers=admin).json() == []
    assert client.portal.call(ctx().assistant.cameras.credentials, cam["id"]) == ("", "")


@respx.mock
def test_a_wrong_password_is_said_plainly(client, admin):
    respx.post(f"{CAM}/onvif/device_service").mock(side_effect=lambda r: httpx.Response(200, text=TIME) if "GetSystemDateAndTime" in r.content.decode()
                                                    else httpx.Response(400, text=ENVELOPE.format("<SOAP-ENV:Fault><SOAP-ENV:Code><SOAP-ENV:Subcode><SOAP-ENV:Value>ter:NotAuthorized</SOAP-ENV:Value></SOAP-ENV:Subcode></SOAP-ENV:Code></SOAP-ENV:Fault>")))
    out = client.post("/api/admin/cameras/probe", json={"address": "onvif://admin:bad@10.9.9.9:8000"}, headers=admin).json()
    assert out == {"ok": False, "error": "The camera refused the user or password"}
    r = client.post("/api/admin/cameras", json={"address": "onvif://admin:bad@10.9.9.9:8000"}, headers=admin)
    assert r.status_code == 400
