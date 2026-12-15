"""Acne severity inference service (IGA0-IGA4) for ``POST /ml/predict``.

The default shipped model is ``app/ml/artifacts/acne04_v3_final.joblib``
(Classical PCVK V3: 294-feature 5-model classical ensemble + Stage 1 Lesion
Patch Verifier + calibrated Clear-Skin Gate with anatomical & hair-strand ROI
filtering). Its output is a 5-way probability vector aligned with ``IGA0..IGA4``.

Legacy ``.tflite`` models (e.g. ``dermascan_custom_cnn.tflite``) remain
supported via ``ML_MODEL_PATH`` without changing any API contract.
"""

from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.config import get_settings

if TYPE_CHECKING:  # pragma: no cover - only for type checkers
    import numpy as np

MODEL_ID = "acne04-classical-pcvk-v3"
LEGACY_TFLITE_MODEL_ID = "dermascan-custom-cnn-v1"

# Output order == IGA0..IGA4 (mapped 1:1 to app severity levels 0-4). The IGA/GEA
# identifiers are kept as internal and API names only.
IGA_LABELS: tuple[str, ...] = ("IGA0", "IGA1", "IGA2", "IGA3", "IGA4")

# Level 0 comes from the Clear-Skin Gate; levels 1-4 are the ACNE04 classes
# mild..very severe. This is not the clinical IGA or GEA scale.
IGA_TO_GEA: tuple[int, ...] = (0, 1, 2, 3, 4)

# Indonesian labels shown by the mobile app (mirrors GeaScale in Flutter).
GEA_LABELS_ID: tuple[str, ...] = (
    "Bersih",
    "Ringan",
    "Sedang",
    "Berat",
    "Sangat berat",
)

_BACKEND_ROOT = Path(__file__).resolve().parents[2]

_interpreter: Any | None = None
_input_index = 0
_output_index = 0
# Inference runners (MediaPipe / TFLite) are not thread-safe; FastAPI runs handlers in a thread pool.
_interpreter_lock = threading.Lock()


class ModelUnavailableError(Exception):
    """Raised when the inference runtime or the model file is not available."""


class InvalidImageError(Exception):
    """Raised when the uploaded bytes are not a decodable image."""


INSTALL_HINT = "inference dependencies are missing (pip install -r requirements-ml.txt)"


def _numpy() -> Any:
    """Import numpy lazily so the API still boots without requirements-ml."""
    try:
        import numpy
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ModelUnavailableError(INSTALL_HINT) from exc
    return numpy


def _pillow() -> tuple[Any, Any, Any]:
    """Return ``(Image, ImageOps, UnidentifiedImageError)``, imported lazily."""
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ModelUnavailableError(INSTALL_HINT) from exc
    return Image, ImageOps, UnidentifiedImageError


def model_path() -> Path:
    """Return the absolute model path (relative settings resolve against backend/)."""
    raw_path = Path(get_settings().ml_model_path)
    return raw_path if raw_path.is_absolute() else _BACKEND_ROOT / raw_path


def active_model_id() -> str:
    """Return the identifier reported in ``POST /ml/predict`` responses."""
    name = model_path().name.lower()
    if name == "acne04_v3_final.joblib":
        return MODEL_ID
    if name == "dermascan_custom_cnn.tflite":
        return LEGACY_TFLITE_MODEL_ID
    return model_path().stem


def _load_interpreter() -> Any:
    """Load and cache the configured model runner (``.joblib`` classical V3 or ``.tflite``)."""
    global _interpreter, _input_index, _output_index

    if _interpreter is not None:
        return _interpreter

    with _interpreter_lock:
        if _interpreter is not None:
            return _interpreter

        artifact = model_path()
        if not artifact.is_file():
            raise ModelUnavailableError(f"model file missing: {artifact}")

        if artifact.suffix.lower() == ".joblib":
            try:
                from app.ml.classical_acne import ClassicalAcneModel
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise ModelUnavailableError(INSTALL_HINT) from exc

            settings = get_settings()
            try:
                runner = ClassicalAcneModel(
                    artifact,
                    {
                        "clear_gate_enabled": settings.ml_clear_gate_enabled,
                        "clear_gate_preset": settings.ml_clear_gate_preset,
                    },
                )
            except (FileNotFoundError, RuntimeError, ValueError, OSError) as exc:
                raise ModelUnavailableError(str(exc)) from exc

            _interpreter = runner
            return runner

        try:
            from ai_edge_litert.interpreter import Interpreter
        except ImportError:
            try:
                from tensorflow.lite.python.interpreter import Interpreter
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise ModelUnavailableError("inference runtime is not installed") from exc

        interpreter = Interpreter(model_path=str(artifact))
        interpreter.allocate_tensors()
        _input_index = int(interpreter.get_input_details()[0]["index"])
        _output_index = int(interpreter.get_output_details()[0]["index"])
        _interpreter = interpreter
        return interpreter


def decode_image(data: bytes) -> Any:
    """Decode and EXIF-orient raw uploaded bytes into an RGB PIL image."""
    Image, ImageOps, unidentified = _pillow()
    try:
        with Image.open(io.BytesIO(data)) as raw:
            return ImageOps.exif_transpose(raw).convert("RGB")
    except (unidentified, OSError, ValueError) as exc:
        raise InvalidImageError("undecodable image") from exc


def preprocess(data: bytes, size: int) -> np.ndarray:
    """Decode, orient and resize one image into a float32 tensor for TFLite models.

    Pixels stay in 0-255: shipped TFLite models normalize internally with ``Rescaling``.
    """
    np = _numpy()
    Image, _, _ = _pillow()
    image = decode_image(data)
    resized = image.resize((size, size), Image.BILINEAR)
    array = np.array(resized, dtype=np.float32)
    return array[None, :, :, :]


def predict_probabilities(data: bytes) -> list[float]:
    """Return the 5 class probabilities (IGA0..IGA4) for one image."""
    np = _numpy()
    runner = _load_interpreter()

    if getattr(runner, "expects_pil", False):
        image = decode_image(data)
        output = runner.predict_pil(image)
        return [float(value) for value in np.asarray(output, dtype=np.float32).reshape(-1)]

    tensor = preprocess(data, get_settings().ml_input_size)
    with _interpreter_lock:
        runner.set_tensor(_input_index, tensor)
        runner.invoke()
        output = runner.get_tensor(_output_index)

    return [float(value) for value in np.asarray(output, dtype=np.float32).reshape(-1)]


def average_probabilities(all_probabilities: list[list[float]]) -> list[float]:
    """Return the element-wise mean of several probability vectors."""
    np = _numpy()
    stacked = np.asarray(all_probabilities, dtype=np.float32)
    return [float(value) for value in stacked.mean(axis=0).reshape(-1)]


def top_index(probabilities: list[float]) -> int:
    """Return the index of the most likely class."""
    np = _numpy()
    return int(np.argmax(np.asarray(probabilities, dtype=np.float32)))


def grade_for(index: int) -> int:
    """Map a model class index to its GEA grade (clamped to the 5 known classes)."""
    return IGA_TO_GEA[max(0, min(index, len(IGA_TO_GEA) - 1))]


def label_for(index: int) -> str:
    """Return the model class name for a class index."""
    return IGA_LABELS[max(0, min(index, len(IGA_LABELS) - 1))]


def grade_label_for(grade: int) -> str:
    """Return the Indonesian label for a severity level."""
    return GEA_LABELS_ID[max(0, min(grade, len(GEA_LABELS_ID) - 1))]


def scores_for(probabilities: list[float]) -> list[dict[str, object]]:
    """Build ``ClassScore`` payloads in model order."""
    return [
        {
            "label": label_for(index),
            "grade": grade_for(index),
            "probability": float(probability),
        }
        for index, probability in enumerate(probabilities)
    ]


def reset_interpreter() -> None:
    """Drop the cached model runner (used by tests and after a config change)."""
    global _interpreter
    with _interpreter_lock:
        _interpreter = None
