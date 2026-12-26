"""Object detection on camera pictures: EfficientDet-Lite0 (COCO, 90 kinds of things) with LiteRT.

About 30 ms a picture on one CPU core. The model file is fetched when the image is built
(Dockerfile); its labels are inside it. One interpreter, used by one caller at a time.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import zipfile
from pathlib import Path
from typing import Any

log = logging.getLogger("lumi.detector")

MODEL_PATH = Path(os.environ.get("LUMI_DETECTOR_MODEL", "/app/models/efficientdet_lite0.tflite"))

# What people ask for, in Spanish (the rest stay in English).
LABELS_ES = {
    "person": "persona", "bicycle": "bicicleta", "car": "carro", "motorcycle": "moto", "bus": "autobús", "truck": "camión",
    "bird": "pájaro", "cat": "gato", "dog": "perro", "horse": "caballo", "backpack": "mochila", "umbrella": "paraguas",
    "handbag": "bolso", "suitcase": "maleta", "bottle": "botella", "cup": "taza", "chair": "silla", "couch": "sofá",
    "potted plant": "planta", "bed": "cama", "dining table": "mesa", "tv": "televisor", "laptop": "portátil",
    "cell phone": "celular", "book": "libro", "clock": "reloj", "vase": "florero", "refrigerator": "nevera",
    "oven": "horno", "microwave": "microondas", "sink": "fregadero", "toilet": "inodoro", "teddy bear": "peluche",
    "sports ball": "pelota", "knife": "cuchillo", "bowl": "tazón", "remote": "control remoto", "keyboard": "teclado",
}

# Kinds that can trigger an alert (moving things worth knowing about).
ALERT_LABELS = ("person", "car", "dog", "cat", "bird", "bicycle", "motorcycle", "truck", "bus", "horse", "backpack", "suitcase", "handbag")


def label_es(name: str) -> str:
    return LABELS_ES.get(name, name)


class Detector:
    def __init__(self, path: Path = MODEL_PATH) -> None:
        self.path = path
        self._it: Any = None
        self._labels: list[str] = []
        self._lock = asyncio.Lock()
        self.error = ""

    @property
    def available(self) -> bool:
        return self.path.exists()

    def _load(self) -> None:
        if self._it is not None:
            return
        from ai_edge_litert.interpreter import Interpreter  # imported late: tests run without it

        self._labels = zipfile.ZipFile(self.path).read("labelmap.txt").decode().splitlines()
        it = Interpreter(model_path=str(self.path), num_threads=2)
        it.allocate_tensors()
        self._it = it

    def _run(self, jpg: bytes, min_score: float) -> list[dict[str, Any]]:
        import numpy as np
        from PIL import Image

        self._load()
        it = self._it
        inp = it.get_input_details()[0]
        h, w = int(inp["shape"][1]), int(inp["shape"][2])
        img = Image.open(io.BytesIO(jpg)).convert("RGB")
        x = np.asarray(img.resize((w, h)), dtype=np.uint8)[None]
        it.set_tensor(inp["index"], x)
        it.invoke()
        outs = [(len(o["shape"]), it.get_tensor(o["index"])) for o in it.get_output_details()]
        boxes = next(v for n, v in outs if n == 3)[0]
        twos = [v[0] for n, v in outs if n == 2]  # classes and scores have the same shape
        # classes are whole numbers, scores are 0..1
        classes, scores = (twos[0], twos[1]) if float(twos[0].max(initial=0)) > 1.0 else (twos[1], twos[0])
        found: list[dict[str, Any]] = []
        for box, c, s in zip(boxes, classes, scores):
            if float(s) < min_score:
                continue
            i = int(c)
            name = self._labels[i] if 0 <= i < len(self._labels) else "object"
            if name == "???":
                continue
            y0, x0, y1, x1 = (max(0.0, min(1.0, float(v))) for v in box)
            found.append({"label": name, "label_es": label_es(name), "score": round(float(s), 2),
                          "box": [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]})
        return found

    async def detect(self, jpg: bytes, min_score: float = 0.5) -> list[dict[str, Any]]:
        """Things in a picture: label, score and box [x, y, width, height] as parts of the picture."""
        if not self.available:
            raise RuntimeError("The object detection model is missing")
        async with self._lock:
            return await asyncio.to_thread(self._run, jpg, min_score)


def draw(jpg: bytes, found: list[dict[str, Any]], spanish: bool = True) -> bytes:
    """The picture with a box and a name on each thing found (for alerts)."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.open(io.BytesIO(jpg)).convert("RGB")
    d = ImageDraw.Draw(img)
    W, H = img.size
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", max(12, H // 28))
    except OSError:
        font = ImageFont.load_default()
    for f in found:
        x, y, w, h = f["box"]
        x0, y0, x1, y1 = x * W, y * H, (x + w) * W, (y + h) * H
        color = (56, 189, 248) if f["label"] != "person" else (250, 204, 21)
        d.rectangle([x0, y0, x1, y1], outline=color, width=max(2, H // 180))
        text = f"{f['label_es'] if spanish else f['label']} {round(f['score'] * 100)}%"
        tw, th = d.textbbox((0, 0), text, font=font)[2:]
        ty = y0 - th - 6 if y0 - th - 6 > 0 else y0 + 2
        d.rectangle([x0, ty, x0 + tw + 10, ty + th + 6], fill=color)
        d.text((x0 + 5, ty + 2), text, fill=(10, 10, 10), font=font)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()
