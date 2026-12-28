"""Zero-OpenCV multi-script CPU OCR engine powered directly by ONNX Runtime + NumPy + Pillow.

Supports Latin, Cyrillic, Chinese (Simplified/Traditional), Japanese (Kanji/Hiragana/Katakana),
and Korean (Hangul) using compact PP-OCRv5 ONNX models without requiring OpenCV (~125 MB saved).
"""

from __future__ import annotations

import math
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np
import onnxruntime as ort
import requests
from PIL import Image

from paths import models_dir, resource_dir


@dataclass(frozen=True)
class ModelSpec:
    key: str
    filename: str
    url: str
    approx_mb: float
    label: str


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "det": ModelSpec(
        key="det",
        filename="ch_PP-OCRv5_det_mobile.onnx",
        url="https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx",
        approx_mb=4.6,
        label="Text Detector",
    ),
    "cyrillic": ModelSpec(
        key="cyrillic",
        filename="cyrillic_PP-OCRv5_rec_mobile.onnx",
        url="https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/cyrillic_PP-OCRv5_rec_mobile.onnx",
        approx_mb=7.7,
        label="Latin + Cyrillic",
    ),
    "cjk": ModelSpec(
        key="cjk",
        filename="ch_PP-OCRv5_rec_mobile.onnx",
        url="https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/ch_PP-OCRv5_rec_mobile.onnx",
        approx_mb=15.9,
        label="Chinese + Japanese + Latin",
    ),
    "korean": ModelSpec(
        key="korean",
        filename="korean_PP-OCRv5_rec_mobile.onnx",
        url="https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile.onnx",
        approx_mb=12.9,
        label="Korean + Latin",
    ),
}

DEFAULT_SCRIPTS = ("cyrillic", "cjk", "korean")


def resolve_model_path(spec: ModelSpec, custom_dir: Path | None = None) -> Path:
    """Locate an ONNX model in custom dir, bundled resources, or persistent user models dir."""
    if custom_dir is not None:
        p = custom_dir / spec.filename
        if p.exists() and p.stat().st_size > 100_000:
            return p

    bundled = resource_dir() / "models" / spec.filename
    if bundled.exists() and bundled.stat().st_size > 100_000:
        return bundled

    return (custom_dir if custom_dir is not None else models_dir()) / spec.filename


def ensure_models_downloaded(
    scripts: tuple[str, ...] = DEFAULT_SCRIPTS,
    custom_dir: Path | None = None,
    on_progress: Callable[[str, float], None] | None = None,
) -> dict[str, Path]:
    """Download any missing PP-OCRv5 ONNX models atomically into the persistent models directory."""
    keys = ["det"] + [k for k in scripts if k in MODEL_REGISTRY and k != "det"]
    resolved: dict[str, Path] = {}
    missing: list[tuple[ModelSpec, Path]] = []

    for key in keys:
        spec = MODEL_REGISTRY[key]
        path = resolve_model_path(spec, custom_dir=custom_dir)
        resolved[key] = path
        if not path.exists() or path.stat().st_size < 100_000:
            missing.append((spec, path))

    if not missing:
        return resolved

    total_mb = sum(spec.approx_mb for spec, _ in missing)
    done_mb = 0.0

    with requests.Session() as session:
        session.headers.update({"User-Agent": "tft-blacklist-checker/1.2"})
        for idx, (spec, target_path) in enumerate(missing, start=1):
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if on_progress:
                on_progress(
                    f"Downloading OCR model ({idx}/{len(missing)}): {spec.label} (~{spec.approx_mb:.1f} MB)...",
                    min(0.99, done_mb / max(0.1, total_mb)),
                )

            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{spec.key}_", suffix=".onnx.tmp", dir=str(target_path.parent)
            )
            try:
                with session.get(spec.url, stream=True, timeout=60) as resp:
                    resp.raise_for_status()
                    content_len = int(resp.headers.get("content-length") or 0)
                    file_mb = (content_len / (1024 * 1024)) if content_len > 0 else spec.approx_mb
                    written = 0
                    with os.fdopen(fd, "wb") as fh:
                        for chunk in resp.iter_content(chunk_size=131072):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            written += len(chunk)
                            if on_progress:
                                cur_mb = written / (1024 * 1024)
                                frac = min(0.99, (done_mb + min(cur_mb, file_mb)) / max(0.1, total_mb))
                                on_progress(
                                    f"Downloading OCR ({idx}/{len(missing)}): {spec.label} "
                                    f"({cur_mb:.1f}/{file_mb:.1f} MB)...",
                                    frac,
                                )
                os.replace(tmp_name, target_path)
                done_mb += spec.approx_mb
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

    if on_progress:
        on_progress("All OCR language models ready.", 1.0)
    return resolved


def _connected_component_boxes(
    mask: np.ndarray,
    prob_map: np.ndarray,
    box_thresh: float = 0.45,
    min_pixels: int = 10,
) -> list[tuple[int, int, int, int, float]]:
    """Fast zero-OpenCV connected-components bbox extractor using horizontal run-length union-find."""
    h, w = mask.shape
    parent: list[int] = [0]
    # Per-root accumulators: [min_x, min_y, max_x, max_y, count, prob_sum]
    stats: dict[int, list[float]] = {}

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> int:
        ra, rb = find(a), find(b)
        if ra == rb:
            return ra
        if ra > rb:
            ra, rb = rb, ra
        parent[rb] = ra
        sa = stats[ra]
        sb = stats.pop(rb)
        if sb[0] < sa[0]:
            sa[0] = sb[0]
        if sb[1] < sa[1]:
            sa[1] = sb[1]
        if sb[2] > sa[2]:
            sa[2] = sb[2]
        if sb[3] > sa[3]:
            sa[3] = sb[3]
        sa[4] += sb[4]
        sa[5] += sb[5]
        return ra

    prev_runs: list[tuple[int, int, int]] = []  # (start_x, end_x_excl, label)
    next_label = 1

    # Row-by-row run-length scan (very fast on small OCR crops)
    for y in range(h):
        row = mask[y]
        if not row.any():
            prev_runs = []
            continue

        # Find start/end indices of True runs in this row
        padded = np.empty(w + 2, dtype=np.bool_)
        padded[0] = False
        padded[1:-1] = row
        padded[-1] = False
        diff = np.flatnonzero(padded[1:] != padded[:-1])
        starts = diff[0::2]
        ends = diff[1::2]

        curr_runs: list[tuple[int, int, int]] = []
        p_idx = 0
        p_len = len(prev_runs)

        for sx_np, ex_np in zip(starts, ends):
            sx = int(sx_np)
            ex = int(ex_np)
            # Advance prev_runs pointer to overlapping 8-connected range [sx-1, ex]
            while p_idx < p_len and prev_runs[p_idx][1] < sx:
                p_idx += 1

            matched_root: int | None = None
            j = p_idx
            while j < p_len and prev_runs[j][0] <= ex:
                lbl = find(prev_runs[j][2])
                if matched_root is None:
                    matched_root = lbl
                elif matched_root != lbl:
                    matched_root = union(matched_root, lbl)
                j += 1

            run_len = ex - sx
            run_sum = float(prob_map[y, sx:ex].sum())

            if matched_root is None:
                lbl = next_label
                next_label += 1
                parent.append(lbl)
                stats[lbl] = [float(sx), float(y), float(ex), float(y + 1), float(run_len), run_sum]
                matched_root = lbl
            else:
                st = stats[matched_root]
                if sx < st[0]:
                    st[0] = float(sx)
                if ex > st[2]:
                    st[2] = float(ex)
                if y + 1 > st[3]:
                    st[3] = float(y + 1)
                st[4] += float(run_len)
                st[5] += run_sum

            curr_runs.append((sx, ex, matched_root))

        prev_runs = curr_runs

    boxes: list[tuple[int, int, int, int, float]] = []
    for st in stats.values():
        count = st[4]
        if count < min_pixels:
            continue
        score = st[5] / count
        if score < box_thresh:
            continue
        boxes.append((int(st[0]), int(st[1]), int(st[2]), int(st[3]), score))

    return boxes


class _RecSession:
    """Single PP-OCRv5 ONNX text recognition model wrapper."""

    def __init__(self, model_path: Path, intra_threads: int = 2) -> None:
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, intra_threads)
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self.session = ort.InferenceSession(
            str(model_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

        meta = self.session.get_modelmeta().custom_metadata_map
        raw_chars = meta.get("character", "")
        if not raw_chars:
            raise ValueError(f"ONNX recognition model missing embedded character dict: {model_path}")
        # Index 0 is CTC blank; 1..N are dictionary characters; append space as safety fallback
        self.vocab = ["<blank>"] + raw_chars.splitlines() + [" "]
        self.img_h = 48

    def recognize_crop(self, crop_rgb: Image.Image) -> tuple[str, float]:
        cw, ch = crop_rgb.size
        if cw < 2 or ch < 2:
            return "", 0.0

        ratio = cw / float(ch)
        target_w = max(16, min(1280, int(math.ceil(self.img_h * ratio))))
        resized = crop_rgb.resize((target_w, self.img_h), Image.Resampling.BILINEAR)

        # PP-OCR rec expects BGR float32 normalized to [-1, 1] in NCHW
        arr = np.asarray(resized, dtype=np.float32)[:, :, ::-1]
        arr = (arr / 255.0 - 0.5) / 0.5
        inp = np.transpose(arr, (2, 0, 1))[np.newaxis, :, :, :]

        preds = self.session.run([self.output_name], {self.input_name: inp})[0]
        # Shape: (1, T, vocab_size)
        probs = preds[0]
        indices = np.argmax(probs, axis=1)
        scores = probs[np.arange(len(indices)), indices]

        chars: list[str] = []
        char_scores: list[float] = []
        prev_idx = -1
        vocab_len = len(self.vocab)

        for idx_np, sc_np in zip(indices, scores):
            idx = int(idx_np)
            if idx != 0 and idx != prev_idx:
                if 0 < idx < vocab_len:
                    chars.append(self.vocab[idx])
                    char_scores.append(float(sc_np))
            prev_idx = idx

        if not chars:
            return "", 0.0
        return "".join(chars).strip(), float(sum(char_scores) / len(char_scores))


class OnnxMultiScriptEngine:
    """Zero-OpenCV PP-OCRv5 engine supporting Latin, Cyrillic, Chinese, Japanese, and Korean."""

    def __init__(
        self,
        scripts: tuple[str, ...] = DEFAULT_SCRIPTS,
        custom_models_dir: Path | None = None,
        text_score: float = 0.35,
        det_thresh: float = 0.30,
        box_thresh: float = 0.45,
        unclip_ratio: float = 1.65,
        fast_accept_score: float = 0.91,
    ) -> None:
        self.scripts = tuple(s for s in scripts if s in MODEL_REGISTRY and s != "det") or ("cyrillic",)
        self.custom_models_dir = custom_models_dir
        self.text_score = float(text_score)
        self.det_thresh = float(det_thresh)
        self.box_thresh = float(box_thresh)
        self.unclip_ratio = float(unclip_ratio)
        self.fast_accept_score = float(fast_accept_score)

        self._lock = threading.Lock()
        self._det_sess: ort.InferenceSession | None = None
        self._det_input: str = ""
        self._det_output: str = ""
        self._model_paths: dict[str, Path] = {}
        self._recs: dict[str, _RecSession] = {}

        cpu_count = os.cpu_count() or 4
        self._threads = max(1, min(4, cpu_count // 2))

    @property
    def display_name(self) -> str:
        script_labels = "+".join(
            {"cyrillic": "Latin/Cyrillic", "cjk": "CN/JP", "korean": "KR"}.get(s, s)
            for s in self.scripts
        )
        return f"ONNX PP-OCRv5 ({script_labels}, CPU)"

    def ensure_ready(self, on_progress: Callable[[str, float], None] | None = None) -> None:
        """Download any missing models and initialize detector + primary recognizer."""
        paths = ensure_models_downloaded(
            scripts=self.scripts,
            custom_dir=self.custom_models_dir,
            on_progress=on_progress,
        )
        with self._lock:
            self._model_paths = paths
            if self._det_sess is None:
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = self._threads
                opts.inter_op_num_threads = 1
                opts.log_severity_level = 3
                self._det_sess = ort.InferenceSession(
                    str(paths["det"]), sess_options=opts, providers=["CPUExecutionProvider"]
                )
                self._det_input = self._det_sess.get_inputs()[0].name
                self._det_output = self._det_sess.get_outputs()[0].name

            # Warm primary recognizer immediately; secondary recognizers load lazily on first need
            primary = self.scripts[0]
            if primary not in self._recs:
                self._recs[primary] = _RecSession(paths[primary], intra_threads=self._threads)

    def _get_rec(self, script_key: str) -> _RecSession:
        rec = self._recs.get(script_key)
        if rec is not None:
            return rec
        with self._lock:
            rec = self._recs.get(script_key)
            if rec is None:
                path = self._model_paths.get(script_key)
                if path is None or not path.exists():
                    paths = ensure_models_downloaded(
                        scripts=(script_key,), custom_dir=self.custom_models_dir
                    )
                    path = paths[script_key]
                    self._model_paths[script_key] = path
                rec = _RecSession(path, intra_threads=self._threads)
                self._recs[script_key] = rec
            return rec

    def _detect_boxes(self, image_rgb: Image.Image) -> list[tuple[int, int, int, int]]:
        if self._det_sess is None:
            self.ensure_ready()
        assert self._det_sess is not None

        orig_w, orig_h = image_rgb.size
        limit_side = 960
        ratio = 1.0
        if max(orig_w, orig_h) > limit_side:
            ratio = limit_side / float(max(orig_w, orig_h))

        resize_w = max(32, int(round((orig_w * ratio) / 32.0) * 32))
        resize_h = max(32, int(round((orig_h * ratio) / 32.0) * 32))
        resized = image_rgb.resize((resize_w, resize_h), Image.Resampling.BILINEAR)

        # DBNet expects BGR ImageNet-normalized float32 NCHW
        arr = np.asarray(resized, dtype=np.float32)[:, :, ::-1] / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        arr = (arr - mean) / std
        inp = np.transpose(arr, (2, 0, 1))[np.newaxis, :, :, :]

        prob_map = self._det_sess.run([self._det_output], {self._det_input: inp})[0][0, 0]
        mask = prob_map > self.det_thresh
        raw_boxes = _connected_component_boxes(mask, prob_map, box_thresh=self.box_thresh)

        scale_x = orig_w / float(resize_w)
        scale_y = orig_h / float(resize_h)

        expanded: list[tuple[int, int, int, int]] = []
        for x1, y1, x2, y2, _score in raw_boxes:
            bw = max(1.0, float(x2 - x1))
            bh = max(1.0, float(y2 - y1))
            # Standard DBNet unclip distance approximated for axis-aligned horizontal UI boxes
            d = (bw * bh * self.unclip_ratio) / (2.0 * (bw + bh))
            pad_x = max(2.0, d * 1.15)
            pad_y = max(2.0, d * 1.10)

            ox1 = max(0, int(math.floor((x1 - pad_x) * scale_x)))
            oy1 = max(0, int(math.floor((y1 - pad_y) * scale_y)))
            ox2 = min(orig_w, int(math.ceil((x2 + pad_x) * scale_x)))
            oy2 = min(orig_h, int(math.ceil((y2 + pad_y) * scale_y)))
            if ox2 - ox1 >= 6 and oy2 - oy1 >= 6:
                expanded.append((ox1, oy1, ox2, oy2))

        expanded.sort(key=lambda b: (b[1], b[0]))
        return expanded

    @staticmethod
    def _looks_like_clean_tag(text: str) -> bool:
        if "#" not in text:
            return False
        left, right = text.split("#", 1)
        left_clean = left.strip("()[]{}<> ")
        return len(left_clean) >= 2 and any(ch.isdigit() for ch in right[:4])

    @staticmethod
    def _score_candidate(text: str, conf: float, crop_w: int, crop_h: int) -> float:
        """Rank multi-script OCR hypotheses, preferring complete AccountName#1234 reads."""
        if not text:
            return -1.0
        score = conf
        if OnnxMultiScriptEngine._looks_like_clean_tag(text):
            score += 0.35
            left = text.split("#", 1)[0].strip("()[]{}<> ")
            # Reward fuller name recovery when a non-matching script silently dropped glyphs
            score += min(0.18, len(left) * 0.025)
        elif "#" in text:
            score += 0.10
        # Penalize heavily truncated reads relative to box aspect ratio
        expected_min_chars = max(3.0, (crop_w / max(1.0, float(crop_h))) * 0.75)
        if len(text) < expected_min_chars:
            score -= 0.15
        return score

    def recognize_image(
        self, image: Image.Image
    ) -> list[tuple[str, float, tuple[float, float, float, float]]]:
        """Detect horizontal UI text boxes and recognize across Latin, Cyrillic, CN/JP, and KR."""
        img_rgb = image.convert("RGB")
        boxes = self._detect_boxes(img_rgb)
        if not boxes:
            return []

        primary = self.scripts[0]
        fallbacks = self.scripts[1:]
        primary_rec = self._get_rec(primary)

        results: list[tuple[str, float, tuple[float, float, float, float]]] = []
        for x1, y1, x2, y2 in boxes:
            crop = img_rgb.crop((x1, y1, x2, y2))
            cw, ch = crop.size
            best_text, best_conf = primary_rec.recognize_crop(crop)
            best_rank = self._score_candidate(best_text, best_conf, cw, ch)

            # Check whether another script (CN/JP/KR) should also inspect this box:
            # A mismatched script can silently skip foreign glyphs and still output high
            # confidence on the remaining ASCII digits/parens (e.g. '(5512)' or '(1#9034)').
            expected_min_chars = max(3.0, (cw / max(1.0, float(ch))) * 0.90)
            has_digits = sum(c.isdigit() for c in best_text) >= 3
            name_part = best_text.split("#", 1)[0].strip("()[]{}<> ") if "#" in best_text else ""

            needs_fallback = bool(fallbacks) and (
                not best_text
                or best_conf < self.fast_accept_score
                or len(best_text) < expected_min_chars
                or (has_digits and (not self._looks_like_clean_tag(best_text) or len(name_part) < 3))
            )

            if needs_fallback:
                for fb_key in fallbacks:
                    fb_text, fb_conf = self._get_rec(fb_key).recognize_crop(crop)
                    if not fb_text:
                        continue
                    fb_rank = self._score_candidate(fb_text, fb_conf, cw, ch)
                    if fb_rank > best_rank:
                        best_text, best_conf, best_rank = fb_text, fb_conf, fb_rank

            if best_text and best_conf >= self.text_score:
                results.append((best_text, best_conf, (float(x1), float(y1), float(x2), float(y2))))

        return results
