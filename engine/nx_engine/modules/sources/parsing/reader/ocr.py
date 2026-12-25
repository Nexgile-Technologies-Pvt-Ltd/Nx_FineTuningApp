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
from published import LETTERS, WEIGHTS, Loader, letters
from rapidocr import EngineType, RapidOCR
from rapidocr.ch_ppocr_cls import TextClassifier
from rapidocr.ch_ppocr_rec import TextRecognizer
from rapidocr.inference_engine.pytorch import main as rapid
from rapidocr.utils.typings import OCRVersion

FOLDER = "text"
FIND = "PP-OCRv6_small_det"
TURN = "PP-LCNet_x0_25_textline_ori"
"""Says whether a line stands on its head."""
MANY_LANGUAGES = "PP-OCRv6_small_rec"
"""Reads about fifty languages with Latin, Chinese and Japanese letters."""
ONE_SCRIPT = "_PP-OCRv5_mobile_rec"
"""The ending of the models for a single script, such as Arabic."""
LEAST_SCORE = 0.3
"""Doubtful lines are kept. They lower the confidence of the page, so a person sees them."""


def _never(*_: Any, **__: Any) -> Any:
    """Stands in for `torch.load`, which opens pickles. So no pickle can be opened here at all."""
    raise RuntimeError("model weights are only read from safetensors files")


class Turner(TextClassifier):
    """Looks at the middle of a long line. RapidOCR squeezes the whole line into a small picture
    for this model, and then it turned lines of a poor scan that stood upright."""

    def __init__(self, cfg: Any) -> None:
        super().__init__(cfg)
        self.crop_long_lines = True


class Recogniser(TextRecognizer):
    def get_character_dict(self, cfg: Any) -> Any:
        return letters(Path(cfg["rec_keys_path"])), None

    def __call__(self, *args: Any) -> Any:
        found = super().__call__(*args)
        if found.txts:
            found.txts = tuple(as_read(text) for text in found.txts)
        return found


def prepare() -> None:
    """Changes four parts of RapidOCR, for Docling as well."""
    torch.load = _never
    rapid.ModelLoader = Loader
    rapidocr.main.TextClassifier = Turner
    rapidocr.main.TextRecognizer = Recogniser


def _reads(language: str) -> str:
    """The model that reads this language. Docling knows which one it is."""
    found = _resolve_rapidocr(f"iso:{language}", "onnxruntime")
    many = found.ppocr_version.value == "PP-OCRv6"
    return MANY_LANGUAGES if many else f"{found.rapidocr_code}{ONE_SCRIPT}"


def is_supported(language: str, models: Path) -> bool:
    """Whether there is a model for this language. There is none for Hebrew, for example."""
    try:
        return (models / FOLDER / _reads(language) / WEIGHTS).is_file()
    except OcrLanguageNotSupportedError:
        return False


SHAPE_OF_A_LINE = {"Cls.ocr_version": OCRVersion.PPOCRV5}
"""The model for lines on their head wants another size of picture than the one before."""


def docling_options(models: Path, language: str) -> RapidOcrOptions:
    folder, reads = models / FOLDER, _reads(language)
    return RapidOcrOptions(
        backend="torch",
        lang=[],  # The files say it. Docling would look for others.
        det_model_path=str(folder / FIND / WEIGHTS),
        cls_model_path=str(folder / TURN / WEIGHTS),
        rec_model_path=str(folder / reads / WEIGHTS),
        rec_keys_path=str(folder / reads / LETTERS),
        replace_broken_text_layer=True,
        text_score=LEAST_SCORE,
        rapidocr_params=SHAPE_OF_A_LINE,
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
        params |= SHAPE_OF_A_LINE
        params |= {f"{part}.engine_type": EngineType.TORCH for part in ("Det", "Cls", "Rec")}
        self._ocr = RapidOCR(params=params)
        self.language = language
        self._letters = set("".join(letters(Path(str(options.rec_keys_path)))))

    def knows(self, text: str) -> bool:
        """Whether nearly all letters of the text are ones that this model can read."""
        found = [letter for letter in text if letter.isalnum()]
        known = sum(letter in self._letters for letter in found)
        return bool(found) and known >= 0.9 * len(found)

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
