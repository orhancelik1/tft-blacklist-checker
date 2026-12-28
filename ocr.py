"""Modular CPU OCR layer (Latin + Cyrillic) and PoE 2 account tag extraction."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFont


@dataclass(frozen=True)
class OcrTextBox:
    """Single recognized text span returned by any OCR backend."""

    text: str
    confidence: float = 1.0
    bbox: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class OcrLine:
    """Visually reconstructed horizontal text line."""

    text: str
    center: tuple[float, float] | None = None


@dataclass(frozen=True)
class OcrScanResult:
    """Full result of OCR recognition + PoE 2 tag extraction."""

    tags: tuple[str, ...]
    raw_lines: tuple[str, ...]
    boxes: tuple[OcrTextBox, ...]
    elapsed_ms: float


_TAG_PATTERN = re.compile(
    r"(?<!\w)([^\W\s]{2,32})\s*#\s*([0-9ЗзОоOoIl]{4})(?!\w)",
    re.UNICODE,
)

_DISCRIM_HOMOGLYPHS = str.maketrans(
    {
        "З": "3",
        "з": "3",
        "О": "0",
        "о": "0",
        "O": "0",
        "o": "0",
        "I": "1",
        "l": "1",
    }
)


def _is_valid_poe_name(name: str, min_len: int, max_len: int) -> bool:
    if not (min_len <= len(name) <= max_len):
        return False

    has_alnum = False
    for ch in name:
        if ch == "_":
            continue
        if "0" <= ch <= "9" or ch.isalpha():
            has_alnum = True
            continue
        return False
    return has_alnum


def group_boxes_into_lines(boxes: Sequence[OcrTextBox]) -> list[OcrLine]:
    """Reconstruct horizontal lines so split tokens like ['Name', '#1234'] merge cleanly."""
    if not boxes:
        return []

    with_bbox = [b for b in boxes if b.bbox is not None and b.text.strip()]
    without_bbox = [b for b in boxes if b.bbox is None and b.text.strip()]
    lines: list[OcrLine] = []

    if with_bbox:
        sorted_boxes = sorted(
            with_bbox,
            key=lambda b: ((b.bbox[1] + b.bbox[3]) * 0.5, b.bbox[0]),  # type: ignore[index]
        )

        groups: list[list[OcrTextBox]] = []
        for box in sorted_boxes:
            x1, y1, x2, y2 = box.bbox  # type: ignore[misc]
            cy = (y1 + y2) * 0.5
            h = max(1.0, y2 - y1)

            placed = False
            for group in groups:
                g_y1 = min(item.bbox[1] for item in group)  # type: ignore[index]
                g_y2 = max(item.bbox[3] for item in group)  # type: ignore[index]
                g_cy = (g_y1 + g_y2) * 0.5
                g_h = max(1.0, g_y2 - g_y1)
                if abs(cy - g_cy) <= 0.55 * max(h, g_h):
                    group.append(box)
                    placed = True
                    break
            if not placed:
                groups.append([box])

        groups.sort(key=lambda grp: min(item.bbox[1] for item in grp))  # type: ignore[index]

        for group in groups:
            group.sort(key=lambda item: item.bbox[0])  # type: ignore[index]
            parts: list[str] = []
            for idx, item in enumerate(group):
                txt = item.text.strip()
                if not txt:
                    continue
                if idx > 0 and parts:
                    prev = group[idx - 1]
                    prev_x2 = prev.bbox[2]  # type: ignore[index]
                    curr_x1 = item.bbox[0]  # type: ignore[index]
                    avg_h = max(
                        1.0,
                        ((prev.bbox[3] - prev.bbox[1]) + (item.bbox[3] - item.bbox[1])) * 0.5,  # type: ignore[index]
                    )
                    gap = curr_x1 - prev_x2
                    if (parts[-1].endswith("_") or txt.startswith("#")) and gap <= avg_h * 0.9:
                        parts[-1] = parts[-1] + txt
                        continue
                parts.append(txt)

            joined = " ".join(parts).strip()
            if joined:
                gx1 = min(item.bbox[0] for item in group)  # type: ignore[index]
                gy1 = min(item.bbox[1] for item in group)  # type: ignore[index]
                gx2 = max(item.bbox[2] for item in group)  # type: ignore[index]
                gy2 = max(item.bbox[3] for item in group)  # type: ignore[index]
                lines.append(
                    OcrLine(text=joined, center=((gx1 + gx2) * 0.5, (gy1 + gy2) * 0.5))
                )

    for box in without_bbox:
        lines.append(OcrLine(text=box.text.strip(), center=None))

    return lines


def extract_poe_tags(
    lines: Sequence[OcrLine],
    extraction_cfg: dict[str, Any] | None = None,
    cursor_point: tuple[float, float] | None = None,
) -> list[str]:
    """Extract valid PoE 2 AccountName#1234 tags from OCR lines, filtering UI noise."""
    cfg = extraction_cfg or {}
    min_len = int(cfg.get("min_name_length", 2))
    max_len = int(cfg.get("max_name_length", 32))
    max_tags = int(cfg.get("max_tags_per_scan", 0))
    ignored = {
        str(t).strip().casefold()
        for t in cfg.get("ignore_tags", [])
        if str(t).strip()
    }

    candidates: list[tuple[float, int, str]] = []
    order_idx = 0

    for line in lines:
        for match in _TAG_PATTERN.finditer(line.text):
            raw_name = match.group(1)
            raw_discrim = match.group(2)

            if not _is_valid_poe_name(raw_name, min_len, max_len):
                continue
            if not any("0" <= ch <= "9" for ch in raw_discrim):
                continue

            discrim = raw_discrim.translate(_DISCRIM_HOMOGLYPHS)
            if len(discrim) != 4 or not discrim.isascii() or not discrim.isdigit():
                continue

            tag = f"{raw_name}#{discrim}"
            if tag.casefold() in ignored:
                continue

            if cursor_point is not None and line.center is not None:
                dist = math.hypot(
                    line.center[0] - cursor_point[0],
                    line.center[1] - cursor_point[1],
                )
            else:
                dist = float(order_idx)

            candidates.append((dist, order_idx, tag))
            order_idx += 1

    if cursor_point is not None:
        candidates.sort(key=lambda item: (item[0], item[1]))

    unique_tags: list[str] = []
    seen_local: set[str] = set()
    for _, _, tag in candidates:
        norm = tag.casefold()
        if norm not in seen_local:
            seen_local.add(norm)
            unique_tags.append(tag)

    if max_tags > 0:
        return unique_tags[:max_tags]
    return unique_tags


class OcrBackend(ABC):
    """Abstract OCR engine interface so backends can be swapped via config.json."""

    name: str = "base"

    @abstractmethod
    def recognize(self, image: Image.Image) -> list[OcrTextBox]:
        """Run OCR on a preprocessed RGB PIL image and return recognized text boxes."""

    def warmup(self, on_progress: Callable[[str, float], None] | None = None) -> None:
        """Optional model warmup at startup so the first live scan is fast."""

    def get_startup_notes(self) -> list[str]:
        return []


class OnnxOcrBackend(OcrBackend):
    """Lightweight zero-OpenCV multi-script PP-OCRv5 CPU backend (Latin, Cyrillic, CN/JP, KR)."""

    def __init__(self, onnx_cfg: dict[str, Any]) -> None:
        from onnx_ocr import DEFAULT_SCRIPTS, OnnxMultiScriptEngine

        raw_scripts = onnx_cfg.get("scripts", list(DEFAULT_SCRIPTS))
        scripts = tuple(str(s).lower() for s in raw_scripts if str(s).strip())
        custom_dir_raw = onnx_cfg.get("models_dir")
        custom_dir = Path(custom_dir_raw) if custom_dir_raw else None

        self._engine = OnnxMultiScriptEngine(
            scripts=scripts or DEFAULT_SCRIPTS,
            custom_models_dir=custom_dir,
            text_score=float(onnx_cfg.get("text_score", 0.35)),
            det_thresh=float(onnx_cfg.get("det_thresh", 0.30)),
            box_thresh=float(onnx_cfg.get("box_thresh", 0.45)),
        )
        self.name = self._engine.display_name

    def warmup(self, on_progress: Callable[[str, float], None] | None = None) -> None:
        self._engine.ensure_ready(on_progress=on_progress)
        _ = self.recognize(_make_warmup_image())

    def recognize(self, image: Image.Image) -> list[OcrTextBox]:
        return [
            OcrTextBox(text=txt, confidence=conf, bbox=bbox)
            for txt, conf, bbox in self._engine.recognize_image(image)
        ]


def _make_warmup_image() -> Image.Image:
    img = Image.new("RGB", (220, 64), color=(20, 20, 20))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("segoeui.ttf", 20)
    except OSError:
        font = ImageFont.load_default()
    draw.text((16, 18), "Warmup#1234", fill=(235, 225, 200), font=font)
    return img


class RapidOcrBackend(OcrBackend):
    """Fast local CPU OCR using RapidOCR + ONNX Runtime with PP-OCRv5 Cyrillic/Latin models."""

    def __init__(self, rapid_cfg: dict[str, Any]) -> None:
        from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR

        lang_str = str(rapid_cfg.get("rec_lang", "cyrillic")).lower()
        lang_map = {
            "cyrillic": LangRec.CYRILLIC,
            "eslav": LangRec.ESLAV,
            "en": LangRec.EN,
            "latin": LangRec.LATIN,
        }
        rec_lang = lang_map.get(lang_str, LangRec.CYRILLIC)

        ver_str = str(rapid_cfg.get("ocr_version", "PP-OCRv5")).upper()
        ocr_ver = OCRVersion.PPOCRV4 if "V4" in ver_str else OCRVersion.PPOCRV5
        if ocr_ver == OCRVersion.PPOCRV4 and rec_lang == LangRec.ESLAV:
            rec_lang = LangRec.CYRILLIC

        use_cls = bool(rapid_cfg.get("use_angle_cls", False))
        text_score = float(rapid_cfg.get("text_score", 0.35))

        self.name = f"RapidOCR ({ocr_ver.value}, {rec_lang.value}, CPU)"
        self._engine = RapidOCR(
            params={
                "Global.use_cls": use_cls,
                "Global.text_score": text_score,
                "Det.engine_type": EngineType.ONNXRUNTIME,
                "Det.ocr_version": ocr_ver,
                "Det.lang_type": LangDet.CH,
                "Det.model_type": ModelType.MOBILE,
                "Rec.engine_type": EngineType.ONNXRUNTIME,
                "Rec.ocr_version": ocr_ver,
                "Rec.lang_type": rec_lang,
                "Rec.model_type": ModelType.MOBILE,
            }
        )

    def warmup(self, on_progress: Callable[[str, float], None] | None = None) -> None:
        _ = self.recognize(_make_warmup_image())
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)

    def recognize(self, image: Image.Image) -> list[OcrTextBox]:
        arr = np.asarray(image.convert("RGB"))
        res = self._engine(arr)
        if res is None or not getattr(res, "txts", None):
            return []

        txts = res.txts
        scores = res.scores if getattr(res, "scores", None) is not None else [1.0] * len(txts)
        boxes = res.boxes if getattr(res, "boxes", None) is not None else [None] * len(txts)

        output: list[OcrTextBox] = []
        for idx, text in enumerate(txts):
            if not text:
                continue
            conf = float(scores[idx]) if idx < len(scores) else 1.0
            bbox: tuple[float, float, float, float] | None = None
            raw_box = boxes[idx] if idx < len(boxes) else None
            if raw_box is not None:
                pts = np.asarray(raw_box, dtype=np.float32)
                if pts.ndim == 2 and pts.shape[1] == 2:
                    bbox = (
                        float(pts[:, 0].min()),
                        float(pts[:, 1].min()),
                        float(pts[:, 0].max()),
                        float(pts[:, 1].max()),
                    )
            output.append(OcrTextBox(text=str(text), confidence=conf, bbox=bbox))
        return output


class WindowsOcrBackend(OcrBackend):
    """Windows 10/11 native WinRT OCR API backend."""

    def __init__(self, win_cfg: dict[str, Any]) -> None:
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine
        except ImportError as exc:
            raise RuntimeError(
                "Windows OCR backend requires PyWinRT packages (see requirements.txt)."
            ) from exc

        preferred = [str(lang) for lang in win_cfg.get("languages", ["ru-RU", "en-US"])]
        available = [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
        self._notes: list[str] = []
        self._engine = None
        selected_lang = "user-profile"

        for tag in preferred:
            lang_obj = Language(tag)
            if OcrEngine.is_language_supported(lang_obj):
                self._engine = OcrEngine.try_create_from_language(lang_obj)
                if self._engine is not None:
                    selected_lang = tag
                    break

        if self._engine is None:
            self._engine = OcrEngine.try_create_from_user_profile_languages()

        if self._engine is None:
            raise RuntimeError(f"No Windows OCR engine available. Installed: {available}")

        if not any(tag.lower().startswith(("ru", "uk", "bg", "sr", "be")) for tag in available):
            self._notes.append(
                f"Windows OCR languages ({', '.join(available) or 'none'}) lack Cyrillic support."
            )

        self.name = f"Windows Native OCR ({selected_lang})"

    def get_startup_notes(self) -> list[str]:
        return list(self._notes)

    async def _recognize_async(self, image: Image.Image) -> list[OcrTextBox]:
        from winrt.windows.graphics.imaging import (
            BitmapAlphaMode,
            BitmapPixelFormat,
            SoftwareBitmap,
        )
        from winrt.windows.storage.streams import DataWriter

        rgba = image.convert("RGBA")
        writer = DataWriter()
        writer.write_bytes(rgba.tobytes())
        buf = writer.detach_buffer()

        bitmap = SoftwareBitmap.create_copy_from_buffer(
            buf,
            BitmapPixelFormat.RGBA8,
            rgba.width,
            rgba.height,
            BitmapAlphaMode.PREMULTIPLIED,
        )
        result = await self._engine.recognize_async(bitmap)

        output: list[OcrTextBox] = []
        for line in result.lines:
            words = list(line.words)
            if words:
                x1 = min(w.bounding_rect.x for w in words)
                y1 = min(w.bounding_rect.y for w in words)
                x2 = max(w.bounding_rect.x + w.bounding_rect.width for w in words)
                y2 = max(w.bounding_rect.y + w.bounding_rect.height for w in words)
                bbox: tuple[float, float, float, float] | None = (
                    float(x1),
                    float(y1),
                    float(x2),
                    float(y2),
                )
            else:
                bbox = None
            output.append(OcrTextBox(text=str(line.text), confidence=1.0, bbox=bbox))
        return output

    def recognize(self, image: Image.Image) -> list[OcrTextBox]:
        return asyncio.run(self._recognize_async(image))


class EasyOcrBackend(OcrBackend):
    """Alternative CPU OCR backend using EasyOCR configured for Latin + Cyrillic."""

    def __init__(self, easy_cfg: dict[str, Any]) -> None:
        try:
            import easyocr
        except ImportError as exc:
            raise RuntimeError("EasyOCR backend requires 'easyocr': pip install easyocr") from exc

        langs = [str(lang) for lang in easy_cfg.get("languages", ["en", "ru"])]
        self.name = f"EasyOCR ({'+'.join(langs)}, CPU)"
        self._reader = easyocr.Reader(langs, gpu=False, verbose=False)

    def recognize(self, image: Image.Image) -> list[OcrTextBox]:
        arr = np.asarray(image.convert("RGB"))
        results = self._reader.readtext(arr, detail=1)
        output: list[OcrTextBox] = []
        for raw_box, text, conf in results:
            if not text:
                continue
            pts = np.asarray(raw_box, dtype=np.float32)
            bbox = (
                float(pts[:, 0].min()),
                float(pts[:, 1].min()),
                float(pts[:, 0].max()),
                float(pts[:, 1].max()),
            )
            output.append(OcrTextBox(text=str(text), confidence=float(conf), bbox=bbox))
        return output


def create_ocr_backend(ocr_cfg: dict[str, Any]) -> OcrBackend:
    """Instantiate the configured modular OCR engine."""
    engine = str(ocr_cfg.get("engine", "onnx")).lower()
    if engine == "onnx":
        return OnnxOcrBackend(ocr_cfg.get("onnx", {}))
    if engine == "rapidocr":
        return RapidOcrBackend(ocr_cfg.get("rapidocr", {}))
    if engine == "windows":
        return WindowsOcrBackend(ocr_cfg.get("windows", {}))
    if engine == "easyocr":
        return EasyOcrBackend(ocr_cfg.get("easyocr", {}))
    raise ValueError(f"Unsupported OCR engine: {engine!r}")


def run_ocr_and_extract(
    backend: OcrBackend,
    preprocessed_image: Image.Image,
    extraction_cfg: dict[str, Any],
    pre_cfg: dict[str, Any] | None = None,
    cursor_rel: tuple[float, float] | None = None,
) -> OcrScanResult:
    """Run OCR, reconstruct lines, and extract PoE 2 AccountName#1234 tags."""
    t0 = time.perf_counter()
    boxes = backend.recognize(preprocessed_image)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    lines = group_boxes_into_lines(boxes)

    cursor_scaled: tuple[float, float] | None = None
    if cursor_rel is not None:
        scale = float((pre_cfg or {}).get("scale_factor", 1.0))
        pad = float((pre_cfg or {}).get("padding", 0))
        cursor_scaled = (cursor_rel[0] * scale + pad, cursor_rel[1] * scale + pad)

    tags = extract_poe_tags(lines, extraction_cfg=extraction_cfg, cursor_point=cursor_scaled)
    return OcrScanResult(
        tags=tuple(tags),
        raw_lines=tuple(line.text for line in lines),
        boxes=tuple(boxes),
        elapsed_ms=elapsed_ms,
    )
