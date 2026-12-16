"""Host integration: audio devices, output volume, Bluetooth, backlight, display power.

Everything shells out to standard Linux tools (pactl / amixer, bluetoothctl,
/sys/class/backlight, wlr-randr / xset). Missing tools produce a clear error instead
of a silent no-op.
"""

from __future__ import annotations

import asyncio
import math
import os
import platform
import re
import shutil
import socket
from pathlib import Path
from typing import Any


async def run(*cmd: str, timeout: float = 10) -> str:
    if not shutil.which(cmd[0]):
        raise RuntimeError(f"{cmd[0]} is not installed on this device")
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError(f"{cmd[0]} timed out") from None
    if proc.returncode != 0:
        raise RuntimeError((err or out).decode(errors="ignore").strip()[:300] or f"{cmd[0]} failed")
    return out.decode(errors="ignore")


# ---------------------------------------------------------------------- audio
def audio_devices() -> dict[str, Any]:
    import sounddevice as sd

    devices = sd.query_devices()
    default_in, default_out = sd.default.device
    inputs, outputs = [], []
    for idx, d in enumerate(devices):
        entry = {"index": idx, "name": d["name"], "rate": d["default_samplerate"]}
        if d["max_input_channels"] > 0:
            inputs.append({**entry, "default": idx == default_in})
        if d["max_output_channels"] > 0:
            outputs.append({**entry, "default": idx == default_out})
    return {"inputs": inputs, "outputs": outputs}


async def set_output_volume(percent: int) -> dict[str, Any]:
    percent = max(0, min(100, int(percent)))
    if shutil.which("pactl"):
        await run("pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%")
    elif shutil.which("amixer"):
        await run("amixer", "-q", "sset", "Master", f"{percent}%")
    else:
        raise RuntimeError("Neither pactl nor amixer is available to change the volume")
    return {"volume": percent}


def tone(seconds: float = 1.2, freq: float = 660.0, rate: int = 24000) -> Any:
    import numpy as np

    t = np.arange(int(seconds * rate)) / rate
    env = np.minimum(1, np.minimum(t / 0.05, (seconds - t) / 0.2))
    return (0.25 * env * np.sin(2 * math.pi * freq * t)).astype("float32"), rate


def chime(rate: int = 24000) -> Any:
    """Short two-note activation sound."""
    import numpy as np

    parts = []
    for f, d in ((880, 0.09), (1320, 0.14)):
        t = np.arange(int(d * rate)) / rate
        env = np.exp(-t * 18) * np.minimum(1, t / 0.005)
        parts.append(0.22 * env * np.sin(2 * math.pi * f * t))
    return np.concatenate(parts).astype("float32"), rate


# ---------------------------------------------------------------------- bluetooth
_MAC = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$", re.I)


def _mac(value: Any) -> str:
    if not isinstance(value, str) or not _MAC.match(value):
        raise RuntimeError("Invalid Bluetooth address")
    return value


async def bt_list() -> list[dict[str, Any]]:
    out = await run("bluetoothctl", "devices")
    paired_out = await run("bluetoothctl", "devices", "Paired")
    paired = {line.split()[1] for line in paired_out.splitlines() if line.startswith("Device ")}
    devices = []
    for line in out.splitlines():
        parts = line.split(" ", 2)
        if len(parts) == 3 and parts[0] == "Device":
            info = await run("bluetoothctl", "info", parts[1])
            devices.append({"mac": parts[1], "name": parts[2], "paired": parts[1] in paired,
                            "connected": "Connected: yes" in info})
    return devices


async def bt_scan(seconds: int = 8) -> list[dict[str, Any]]:
    await run("bluetoothctl", "--timeout", str(max(3, min(20, seconds))), "scan", "on", timeout=seconds + 5)
    return await bt_list()


async def bt_action(action: str, mac: Any) -> dict[str, Any]:
    mac = _mac(mac)
    if action == "pair":
        await run("bluetoothctl", "--timeout", "20", "pair", mac, timeout=25)
        await run("bluetoothctl", "trust", mac)
    elif action in ("connect", "disconnect", "remove"):
        await run("bluetoothctl", action, mac, timeout=20)
    else:
        raise RuntimeError("Unsupported Bluetooth action")
    return {"ok": True}


# ---------------------------------------------------------------------- display
def _backlight(configured: str) -> Path | None:
    if configured:
        p = Path(configured)
        return p if p.exists() else None
    base = Path("/sys/class/backlight")
    if base.exists():
        for d in sorted(base.iterdir()):
            if (d / "brightness").exists():
                return d
    return None


def set_brightness(percent: int, configured: str = "") -> dict[str, Any]:
    bl = _backlight(configured)
    if not bl:
        raise RuntimeError("This display has no controllable backlight")
    max_b = int((bl / "max_brightness").read_text())
    value = max(1 if percent > 0 else 0, round(max_b * max(0, min(100, percent)) / 100))
    try:
        (bl / "brightness").write_text(str(value))
    except PermissionError as exc:
        raise RuntimeError(f"No permission to write {bl}/brightness (add a udev rule, see docs)") from exc
    return {"brightness": percent}


async def display_power(on: bool, backlight: str = "") -> dict[str, Any]:
    errors = []
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wlr-randr"):
        out = await run("wlr-randr")
        outputs = [line.split()[0] for line in out.splitlines() if line and not line.startswith(" ")]
        for o in outputs:
            await run("wlr-randr", "--output", o, "--on" if on else "--off")
        return {"on": on, "method": "wlr-randr"}
    if os.environ.get("DISPLAY") and shutil.which("xset"):
        await run("xset", "dpms", "force", "on" if on else "off")
        return {"on": on, "method": "xset"}
    bl = _backlight(backlight)
    if bl and (bl / "bl_power").exists():
        try:
            (bl / "bl_power").write_text("0" if on else "4")
            return {"on": on, "method": "bl_power"}
        except PermissionError as exc:
            errors.append(str(exc))
    raise RuntimeError("No supported way to switch the display power" + (f": {errors[0]}" if errors else ""))


def info() -> dict[str, Any]:
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
    temp = None
    tz = Path("/sys/class/thermal/thermal_zone0/temp")
    if tz.exists():
        try:
            temp = int(tz.read_text()) / 1000
        except ValueError:
            pass
    mem = {}
    if Path("/proc/meminfo").exists():
        for line in Path("/proc/meminfo").read_text().splitlines()[:3]:
            k, v = line.split(":")
            mem[k] = int(v.split()[0]) * 1024
    return {"hostname": socket.gethostname(), "platform": platform.platform(), "machine": platform.machine(),
            "load": load, "cpu_temp_c": temp, "memory": mem}
