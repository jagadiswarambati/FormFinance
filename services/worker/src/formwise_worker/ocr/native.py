"""Local OCR providers that read a PDF's embedded text layer before falling back to PaddleOCR.

Settlement statements exported by payment gateways are almost always digital PDFs that already
contain exact text. Reading that text layer is instant, exact and needs no model download, so it
is tried first. PaddleOCR is only used for pages that have no usable text layer (scans, photos).
"""

import tempfile
from pathlib import Path
from threading import Lock

from formwise_worker.ocr.providers import OcrLayoutToken, OcrResult

# A page with fewer visible characters than this is treated as image-only.
MIN_TEXT_LAYER_CHARS = 20
RASTER_DPI = 200
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


class OcrEngineUnavailableError(RuntimeError):
    """The page needs OCR but the local OCR engine (PaddleOCR) is not installed or not ready."""


class NoTextLayerError(RuntimeError):
    """A page has no text layer and the provider is not allowed to run OCR."""


def _page_tokens(page: object, page_number: int) -> list[OcrLayoutToken]:
    width = float(page.rect.width) or 1.0  # type: ignore[attr-defined]
    height = float(page.rect.height) or 1.0  # type: ignore[attr-defined]
    tokens: list[OcrLayoutToken] = []
    words = page.get_text("words", sort=True)  # type: ignore[attr-defined]
    for x0, y0, x1, y1, text, *_ in words:
        tokens.append(
            OcrLayoutToken(
                text=str(text),
                page=page_number,
                x=float(x0) / width,
                y=float(y0) / height,
                width=float(x1 - x0) / width,
                height=float(y1 - y0) / height,
                confidence=1.0,  # exact: read from the PDF, not estimated
                reading_order=len(tokens),
                region_type="text_layer",
            )
        )
    return tokens


class NativePdfProvider:
    """Reads the embedded text layer only. Fails clearly if a page has none."""

    name = "native"
    enabled = True

    def extract(self, document_path: Path) -> OcrResult:
        import pymupdf

        with pymupdf.open(document_path) as pdf:
            texts: list[str] = []
            tokens: list[OcrLayoutToken] = []
            for index, page in enumerate(pdf, start=1):
                text = page.get_text("text", sort=True).strip()
                if len(text) < MIN_TEXT_LAYER_CHARS:
                    raise NoTextLayerError(f"PAGE_{index}_HAS_NO_TEXT_LAYER")
                texts.append(text)
                tokens.extend(_page_tokens(page, index))
        return OcrResult(text="\n".join(texts).strip(), confidence=1.0, layout_tokens=tuple(tokens))


class AutoOcrProvider:
    """Text layer first, PaddleOCR only for pages without one."""

    name = "auto"
    enabled = True

    def __init__(self) -> None:
        self._fallback: object | None = None
        self._lock = Lock()

    def _paddle(self) -> object:
        with self._lock:
            if self._fallback is None:
                from formwise_worker.ocr.paddle import PaddleOCRProvider

                self._fallback = PaddleOCRProvider()
            return self._fallback

    def extract(self, document_path: Path) -> OcrResult:
        if document_path.suffix.lower() in _IMAGE_SUFFIXES:
            return self._ocr_file(document_path, page_offset=0)
        import pymupdf

        texts: list[str] = []
        tokens: list[OcrLayoutToken] = []
        confidences: list[float] = []
        with pymupdf.open(document_path) as pdf:
            for index, page in enumerate(pdf, start=1):
                text = page.get_text("text", sort=True).strip()
                if len(text) >= MIN_TEXT_LAYER_CHARS:
                    texts.append(text)
                    tokens.extend(_page_tokens(page, index))
                    confidences.append(1.0)
                    continue
                with tempfile.TemporaryDirectory(prefix="formwise-ocr-") as tmp:
                    image_path = Path(tmp) / f"page-{index}.png"
                    pixmap = page.get_pixmap(dpi=RASTER_DPI, alpha=False)
                    pixmap.save(str(image_path))
                    result = self._ocr_file(
                        image_path, page_offset=index - 1, image_size=(pixmap.width, pixmap.height)
                    )
                if result.text:
                    texts.append(result.text)
                tokens.extend(result.layout_tokens)
                if result.confidence is not None:
                    confidences.append(result.confidence)
        confidence = sum(confidences) / len(confidences) if confidences else None
        return OcrResult(text="\n".join(texts).strip(), confidence=confidence, layout_tokens=tuple(tokens))

    def _ocr_file(
        self, path: Path, page_offset: int, image_size: tuple[int, int] | None = None
    ) -> OcrResult:
        """OCR one image. Boxes come back in pixels; normalise to 0..1 like text-layer tokens."""
        try:
            engine = self._paddle()
            result: OcrResult = engine.extract(path)  # type: ignore[attr-defined]
        except ImportError as error:
            raise OcrEngineUnavailableError(
                "PADDLEOCR_NOT_INSTALLED: this page has no text layer and needs OCR. "
                "Install it with: uv pip install paddlepaddle paddleocr"
            ) from error
        if page_offset == 0 and image_size is None:
            return result
        scale_x = 1.0 / image_size[0] if image_size else 1.0
        scale_y = 1.0 / image_size[1] if image_size else 1.0
        shifted = tuple(
            OcrLayoutToken(
                text=t.text,
                page=t.page + page_offset,
                x=t.x * scale_x,
                y=t.y * scale_y,
                width=t.width * scale_x,
                height=t.height * scale_y,
                confidence=t.confidence,
                reading_order=t.reading_order,
                region_type=t.region_type,
                table_id=t.table_id,
                widget_id=t.widget_id,
            )
            for t in result.layout_tokens
        )
        return OcrResult(text=result.text, confidence=result.confidence, layout_tokens=shifted)
