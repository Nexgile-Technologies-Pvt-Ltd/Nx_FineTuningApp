"""The OCR models. RapidOCR runs them with PyTorch, from safetensors only."""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import rapidocr.main
import torch
from direction import as_read
from docling.datamodel.pipeline_options import RapidOcrOptions
from docling.exceptions import OcrLanguageNotSupportedError
from docling.models.stages.ocr.rapid_ocr_model import _resolve_rapidocr
from PIL import Image
from rapidocr import EngineType, RapidOCR
from rapidocr.ch_ppocr_rec import TextRecognizer
from rapidocr.inference_engine.pytorch import main as rapid
from recogniser import ENDING, Loader
from safetensors.torch import load_file

FIND = "PP-OCRv6_det_small.safetensors"
TURN = "ch_ppocr_mobile_v2.0_cls_mobile.safetensors"
MANY_LANGUAGES = ("PP-OCRv6_rec_small.safetensors", "ppocrv6_dict.txt")
"""Reads about fifty languages with Latin, Chinese and Japanese letters."""
LEAST_SCORE = 0.3
"""Doubtful lines are kept. They lower the confidence of the page, so a person sees them."""


def _load_safely(path: Any, **_: Any) -> Any:
    """Stands in for `torch.load`, which opens pickles. So no pickle can be opened here at all."""
    if Path(path).suffix != ".safetensors":
        raise RuntimeError("model weights are only read from safetensors files")
    return load_file(str(path))


class Recogniser(TextRecognizer):
    def __call__(self, *args: Any) -> Any:
        found = super().__call__(*args)
        if found.txts:
            found.txts = tuple(as_read(text) for text in found.txts)
        return found


def prepare() -> None:
    """Changes three parts of RapidOCR, for Docling as well."""
    torch.load = _load_safely
    rapid.ModelLoader = Loader
    rapidocr.main.TextRecognizer = Recogniser


def _files(language: str) -> tuple[str, str]:
    """The model that reads this language, and its letters. Docling knows which one it is."""
    found = _resolve_rapidocr(f"iso:{language}", "onnxruntime")
    if found.ppocr_version.value == "PP-OCRv6":
        return MANY_LANGUAGES
    return f"{found.rapidocr_code}{ENDING}.safetensors", f"{found.rapidocr_code}{ENDING}.txt"


def is_supported(language: str, models: Path) -> bool:
    """Whether there is a model for this language. There is none for Hebrew, for example."""
    try:
        return (models / "RapidOcr" / _files(language)[0]).is_file()
    except OcrLanguageNotSupportedError:
        return False


def docling_options(models: Path, language: str) -> RapidOcrOptions:
    folder = models / "RapidOcr"
    model, letters = _files(language)
    return RapidOcrOptions(
        backend="torch",
        lang=[],  # The files say it. Docling would look for others.
        det_model_path=str(folder / FIND),
        cls_model_path=str(folder / TURN),
        rec_model_path=str(folder / model),
        rec_keys_path=str(folder / letters),
        replace_broken_text_layer=True,
        text_score=LEAST_SCORE,
    )


@dataclass(frozen=True)
class Line:
    text: str
    confidence: float


class Reader:
    """Finds and reads single lines, to check pages before Docling reads them."""

    def __init__(self, models: Path, language: str) -> None:
        options = docling_options(models, language)
        params = {
            "Global.log_level": "error",
            "Global.text_score": 0.0,
            "Det.model_path": options.det_model_path,
            "Cls.model_path": options.cls_model_path,
            "Rec.model_path": options.rec_model_path,
            "Rec.rec_keys_path": options.rec_keys_path,
        }
        params |= {f"{part}.engine_type": EngineType.TORCH for part in ("Det", "Cls", "Rec")}
        self._ocr = RapidOCR(params=params)
        self.language = language
        letters = Path(str(options.rec_keys_path)).read_text(encoding="utf-8")
        self._letters = set(letters.replace("\n", ""))

    def knows(self, text: str) -> bool:
        """Whether nearly all letters of the text are ones that this model can read."""
        letters = [letter for letter in text if letter.isalnum()]
        known = sum(letter in self._letters for letter in letters)
        return bool(letters) and known >= 0.9 * len(letters)

    def find(self, image: Image.Image) -> list[np.ndarray]:
        """The four corners of each line of text."""
        # RapidOCR remembers each switch for the next call, so every call names all three.
        pixels = np.asarray(image.convert("RGB"))
        found = self._ocr(pixels, use_det=True, use_cls=False, use_rec=False)
        return [] if found is None or found.boxes is None else list(found.boxes)

    def read(self, image: Image.Image) -> Line:
        """Reads a picture of one line."""
        pixels = np.asarray(image.convert("RGB"))
        found = self._ocr(pixels, use_det=False, use_cls=False, use_rec=True)
        if found is None or not found.txts:
            return Line("", 0.0)
        return Line(found.txts[0], float(found.scores[0]))
