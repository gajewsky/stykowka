"""Offline photo orientation detector (0 / 90 / 180 / 270 degrees) using ONNX Runtime.

Uses Duarte Barbosa's MIT-licensed EfficientNetV2-S model
(`DuarteBarbosa/deep-image-orientation-detection`, 98.82% validation accuracy)
to predict the clockwise quarter-turns needed to make a cropped print upright.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

_IMAGE_SIZE = 384
_RESIZE_SIZE = _IMAGE_SIZE + 32  # 416, matches torchvision Resize(size+32) + CenterCrop(size)
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


@dataclass(frozen=True)
class OrientationPrediction:
    """Corrective clockwise quarter-turns (0..3) and model confidence."""

    quarter_turns: int
    confidence: float
    raw_class: int


def _preprocess_rgb(rgb: np.ndarray) -> np.ndarray:
    im = Image.fromarray(rgb, mode="RGB")
    resized = im.resize((_RESIZE_SIZE, _RESIZE_SIZE), Image.Resampling.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    offset = (_RESIZE_SIZE - _IMAGE_SIZE) // 2
    cropped = arr[offset : offset + _IMAGE_SIZE, offset : offset + _IMAGE_SIZE, :]
    normalized = (cropped - _MEAN) / _STD
    return np.transpose(normalized, (2, 0, 1))  # CHW


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=-1, keepdims=True)
    exps = np.exp(shifted)
    return exps / np.sum(exps, axis=-1, keepdims=True)


class PhotoOrientator:
    """Thread-safe lazy ONNX Runtime wrapper for 4-way photo orientation."""

    def __init__(self, model_path: Path | None, *, min_confidence: float = 0.65) -> None:
        self.model_path = model_path
        self.min_confidence = min_confidence
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._session = None
        self._input_name: str = ""
        self._load_failed = False

    @property
    def available(self) -> bool:
        if self._load_failed or self.model_path is None:
            return False
        if self._session is not None:
            return True
        return self.model_path.is_file()

    def _ensure_session(self):
        if self._session is not None:
            return self._session
        if self._load_failed or self.model_path is None or not self.model_path.is_file():
            return None
        with self._lock:
            if self._session is not None:
                return self._session
            try:
                import onnxruntime as ort

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 4
                opts.inter_op_num_threads = 1
                session = ort.InferenceSession(
                    str(self.model_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                self._input_name = session.get_inputs()[0].name
                self._session = session
                logger.info("Loaded orientation ONNX model from %s", self.model_path)
            except Exception as exc:
                self._load_failed = True
                logger.warning("Auto-orientation disabled (could not load %s): %s", self.model_path, exc)
                return None
        return self._session

    def predict(self, rgb: np.ndarray) -> OrientationPrediction:
        session = self._ensure_session()
        if session is None:
            return OrientationPrediction(quarter_turns=0, confidence=0.0, raw_class=0)

        tensor = np.expand_dims(_preprocess_rgb(rgb), axis=0)
        with self._infer_lock:
            outputs = session.run(None, {self._input_name: tensor})
        probs = _softmax(np.asarray(outputs[0], dtype=np.float32))[0]
        raw_class = int(np.argmax(probs))
        confidence = float(probs[raw_class])

        # Model classes:
        # 0 = upright (0°), 1 = rotate 90° CW, 2 = rotate 180°, 3 = rotate 90° CCW (270° CW)
        quarter_turns = raw_class if confidence >= self.min_confidence else 0
        return OrientationPrediction(
            quarter_turns=quarter_turns,
            confidence=confidence,
            raw_class=raw_class,
        )
