from app.security import Vault, hash_password, verify_password
from app.services.speech import pcm_to_wav
from app.services.weather import describe


def test_password_hashing():
    h = hash_password("hunter2!")
    assert verify_password("hunter2!", h) and not verify_password("nope", h)


def test_vault_roundtrip_and_wrong_key():
    v = Vault(b"a" * 32)
    token = v.encrypt("secret")
    assert v.decrypt(token) == "secret"
    assert Vault(b"b" * 32).decrypt(token) is None


def test_pcm_to_wav_header():
    wav = pcm_to_wav(b"\x00\x00" * 100, 22050)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"


def test_weather_codes_localised():
    assert describe(3, "en") == ("cloudy", "Cloudy")
    assert describe(3, "es") == ("cloudy", "Nublado")
