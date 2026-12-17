"""Lumi device agent.

Runs on each smart display / speaker. Connects to the Lumi server over WebSocket,
reports real device state and executes server RPCs (allow-listed).

    LUMI_SERVER_URL=https://lumi.home  LUMI_DEVICE_TOKEN=...  python -m agent
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
from typing import Any, Awaitable, Callable

import websockets

from . import system
from .config import AgentConfig
from .mpv import MpvPlayer
from .spotify import SpotifyBridge

VERSION = "0.1.0"
log = logging.getLogger("agent")


class Agent:
    def __init__(self, cfg: AgentConfig) -> None:
        self.cfg = cfg
        self.ws: Any = None
        self.send_lock = asyncio.Lock()
        self.device: dict[str, Any] = {}
        self.settings: dict[str, Any] = {}
        self.spotify = SpotifyBridge(cfg.spotify_engine_url, self.emit)
        self.mpv = MpvPlayer(cfg.mpv_binary, self.emit) if cfg.enable_mpv else None
        self.voice = None
        if cfg.enable_voice:
            try:
                from .voice import VoiceLoop

                self.voice = VoiceLoop(cfg, self.emit, self.duck, self.unduck)
            except ImportError as exc:
                log.warning("voice disabled (missing dependency: %s)", exc)
        self.rpc: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "spotify.control": self._spotify_control,
            "spotify.logout": lambda p: self.spotify.logout(),
            "spotify.state": self._spotify_state,
            "spotify.token": lambda p: self.spotify.token(p.get("scopes")),
            "mpv.play": self._mpv_play,
            "mpv.control": self._mpv_control,
            "audio.devices": lambda p: asyncio.to_thread(system.audio_devices),
            "audio.set_devices": self._set_audio_devices,
            "audio.test_speaker": self._test_speaker,
            "audio.test_mic": self._test_mic,
            "bluetooth.list": lambda p: system.bt_list(),
            "bluetooth.scan": lambda p: system.bt_scan(int(p.get("seconds", 8))),
            "bluetooth.pair": lambda p: system.bt_action("pair", p.get("mac")),
            "bluetooth.connect": lambda p: system.bt_action("connect", p.get("mac")),
            "bluetooth.disconnect": lambda p: system.bt_action("disconnect", p.get("mac")),
            "bluetooth.remove": lambda p: system.bt_action("remove", p.get("mac")),
            "system.volume": lambda p: system.set_output_volume(int(float(p.get("value", 50)))),
            "system.brightness": lambda p: asyncio.to_thread(system.set_brightness, int(p.get("value", 100)), cfg.backlight_dir),
            "system.display_power": lambda p: system.display_power(bool(p.get("on", True)), cfg.backlight_dir),
            "system.info": lambda p: asyncio.to_thread(system.info),
            "system.restart": self._restart,
            "voice.listen": self._listen,
            "wakeword.models": self._wake_models,
            "wakeword.reload": self._wake_reload,
        }

    @property
    def capabilities(self) -> dict[str, Any]:
        return {
            "spotify": True,
            "mpv": bool(self.mpv and self.mpv.available),
            "voice": self.voice is not None,
            "bluetooth": system.shutil.which("bluetoothctl") is not None,
            "backlight": system._backlight(self.cfg.backlight_dir) is not None,
        }

    # ------------------------------------------------------------------ transport
    async def emit(self, message: dict[str, Any]) -> None:
        if self.ws is None:
            return
        try:
            async with self.send_lock:
                await self.ws.send(json.dumps(message))
        except Exception:  # noqa: BLE001 - reconnect loop handles it
            pass

    async def run(self) -> None:
        if not self.cfg.token:
            log.error("LUMI_DEVICE_TOKEN is not set. Create a device in Admin > Devices and copy its agent token.")
            sys.exit(2)
        self.spotify.start()
        if self.voice:
            self.voice.start()
        backoff = 1
        while True:
            try:
                async with websockets.connect(self.cfg.ws_url, ping_interval=20, ping_timeout=20, max_size=2**22) as ws:
                    self.ws = ws
                    backoff = 1
                    await ws.send(json.dumps({"type": "hello", "version": VERSION, "capabilities": self.capabilities}))
                    log.info("connected to %s", self.cfg.server_url)
                    if self.spotify.state:
                        await self.emit({"type": "spotify_state", "state": self.spotify.state})
                    async for raw in ws:
                        asyncio.create_task(self._handle(json.loads(raw)))
            except asyncio.CancelledError:
                raise
            except websockets.InvalidStatus as exc:
                log.error("server rejected the connection: %s", exc)
            except Exception as exc:  # noqa: BLE001
                log.warning("connection lost: %s", exc)
            finally:
                self.ws = None
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _handle(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "welcome":
            self.device = msg.get("device") or {}
            self._apply_settings(msg.get("settings") or {})
            self._apply_device()
        elif kind == "settings":
            self._apply_settings(msg.get("settings") or {})
        elif kind == "config":
            self.device = msg.get("device") or self.device
            self._apply_device()
        elif kind == "mic" and self.voice:
            await self.voice.set_muted(bool(msg.get("muted")))
        elif kind == "timer_done" and self.voice:
            await self.voice.alarm()
        elif kind == "rpc":
            await self._rpc(msg)

    async def _rpc(self, msg: dict[str, Any]) -> None:
        handler = self.rpc.get(msg.get("method", ""))
        reply: dict[str, Any] = {"type": "rpc_result", "id": msg.get("id")}
        if not handler:
            reply.update(ok=False, error=f"Unsupported on this device: {msg.get('method')}")
        else:
            try:
                reply.update(ok=True, result=await handler(msg.get("params") or {}))
            except Exception as exc:  # noqa: BLE001
                reply.update(ok=False, error=str(exc))
        await self.emit(reply)

    def _apply_settings(self, settings: dict[str, Any]) -> None:
        self.settings = settings
        if self.voice:
            self.voice.update_settings(settings)
        self.spotify.set_levels(bool(settings.get("appearance", {}).get("visualizer")))

    def _apply_device(self) -> None:
        if not self.voice or not self.device:
            return
        self.voice.device_id = self.device.get("id")
        conf = self.device.get("config") or {}
        self.voice.input_device = conf.get("input_device") or None
        self.voice.output_device = conf.get("output_device") or None
        asyncio.create_task(self.voice.set_muted(not conf.get("mic_enabled", True)))

    # ------------------------------------------------------------------ ducking
    async def duck(self) -> None:
        level = int(self.settings.get("audio", {}).get("ducking_level", 20))
        await self.spotify.duck(level)
        if self.mpv:
            await self.mpv.duck(level)

    async def unduck(self) -> None:
        await self.spotify.unduck()
        if self.mpv:
            await self.mpv.unduck()

    # ------------------------------------------------------------------ rpc handlers
    async def _spotify_control(self, p: dict[str, Any]) -> Any:
        action = p.pop("action", None)
        if not action:
            raise RuntimeError("action required")
        return await self.spotify.control(action, **p)

    async def _spotify_state(self, _: dict[str, Any]) -> Any:
        return self.spotify.state

    async def _mpv_play(self, p: dict[str, Any]) -> Any:
        if not self.mpv:
            raise RuntimeError("Native video is disabled on this device")
        return await self.mpv.play(p["url"], p.get("meta"))

    async def _mpv_control(self, p: dict[str, Any]) -> Any:
        if not self.mpv:
            raise RuntimeError("Native video is disabled on this device")
        return await self.mpv.control(p.get("action", ""), p.get("value"))

    async def _set_audio_devices(self, p: dict[str, Any]) -> Any:
        if self.voice:
            self.voice.input_device = p.get("input") or None
            self.voice.output_device = p.get("output") or None
            self.voice._close_stream()  # reopened on the new device by the loop
        return {"ok": True}

    async def _test_speaker(self, _: dict[str, Any]) -> Any:
        if self.voice:
            return await self.voice.test_speaker()
        import sounddevice as sd

        samples, rate = system.tone()
        sd.play(samples, rate)
        await asyncio.to_thread(sd.wait)
        return {"ok": True}

    async def _test_mic(self, p: dict[str, Any]) -> Any:
        if not self.voice:
            raise RuntimeError("Voice is disabled on this device")
        return await self.voice.test_mic(float(p.get("seconds", 3)))

    async def _listen(self, _: dict[str, Any]) -> Any:
        if not self.voice:
            raise RuntimeError("Voice is disabled on this device")
        if self.voice.muted:
            raise RuntimeError("Microphone is muted")
        self.voice.trigger()
        return {"ok": True}

    async def _wake_models(self, _: dict[str, Any]) -> Any:
        if not self.voice or not self.voice._model:
            return {"loaded": []}
        return {"loaded": list(self.voice._model.models)}

    async def _wake_reload(self, _: dict[str, Any]) -> Any:
        if self.voice:
            self.voice._model = None
        return {"ok": True}

    async def _restart(self, _: dict[str, Any]) -> Any:
        if not self.cfg.allow_restart:
            raise RuntimeError("Remote restart is disabled on this device")
        log.warning("restart requested by server")
        asyncio.get_running_loop().call_later(0.5, os.kill, os.getpid(), signal.SIGTERM)
        return {"ok": True}


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    agent = Agent(AgentConfig())
    loop = asyncio.new_event_loop()
    main_task = loop.create_task(agent.run())
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, main_task.cancel)
    try:
        loop.run_until_complete(main_task)
    except asyncio.CancelledError:
        pass
    finally:
        if agent.mpv:
            loop.run_until_complete(agent.mpv.stop(report=False))
        loop.close()


if __name__ == "__main__":
    main()
