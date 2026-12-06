from pathlib import Path

import pymupdf
import pytest

from formwise_worker.ocr.native import (
    AutoOcrProvider,
    NativePdfProvider,
    NoTextLayerError,
    OcrEngineUnavailableError,
)
from formwise_worker.ocr.providers import OcrLayoutToken, OcrResult

DIGITAL_TEXT = "SETTLEMENT REPORT\nGross Amount: INR 100,000.00\nProcessing Fee: INR 2,000.00\nNet Amount: INR 98,000.00"


def make_digital_pdf(path: Path, text: str = DIGITAL_TEXT) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    return path


def make_scanned_pdf(path: Path) -> Path:
    """A PDF page that is only an image (no text layer), like a scan."""
    source = pymupdf.open()
    page = source.new_page()
    page.insert_text((72, 72), DIGITAL_TEXT, fontsize=14)
    png = page.get_pixmap(dpi=120).tobytes("png")
    scanned = pymupdf.open()
    new_page = scanned.new_page()
    new_page.insert_image(new_page.rect, stream=png)
    scanned.save(path)
    return path


class FakePaddle:
    calls = 0

    def extract(self, document_path: Path) -> OcrResult:
        FakePaddle.calls += 1
        token = OcrLayoutToken(text="Gross", page=1, x=0.1, y=0.1, width=0.1, height=0.02, confidence=0.9, reading_order=0)
        return OcrResult(text="Gross Amount: INR 100,000.00", confidence=0.9, layout_tokens=(token,))


def test_native_reads_text_layer_exactly(tmp_path):
    result = NativePdfProvider().extract(make_digital_pdf(tmp_path / "a.pdf"))
    assert "Gross Amount: INR 100,000.00" in result.text
    assert result.confidence == 1.0
    assert result.layout_tokens and all(0 <= t.x <= 1 and 0 <= t.y <= 1 for t in result.layout_tokens)


def test_native_refuses_pages_without_text_layer(tmp_path):
    with pytest.raises(NoTextLayerError):
        NativePdfProvider().extract(make_scanned_pdf(tmp_path / "scan.pdf"))


def test_auto_never_calls_paddle_for_digital_pdf(tmp_path, monkeypatch):
    FakePaddle.calls = 0
    monkeypatch.setattr("formwise_worker.ocr.paddle.PaddleOCRProvider", FakePaddle)
    result = AutoOcrProvider().extract(make_digital_pdf(tmp_path / "a.pdf"))
    assert "Net Amount" in result.text
    assert FakePaddle.calls == 0


def test_auto_falls_back_to_paddle_for_scanned_page_and_reuses_engine(tmp_path, monkeypatch):
    FakePaddle.calls = 0
    created: list[int] = []

    class CountingPaddle(FakePaddle):
        def __init__(self) -> None:
            created.append(1)

    monkeypatch.setattr("formwise_worker.ocr.paddle.PaddleOCRProvider", CountingPaddle)
    provider = AutoOcrProvider()
    first = provider.extract(make_scanned_pdf(tmp_path / "s1.pdf"))
    provider.extract(make_scanned_pdf(tmp_path / "s2.pdf"))
    assert "Gross Amount" in first.text
    assert FakePaddle.calls == 2
    assert len(created) == 1  # models are loaded once, not per document


def test_mixed_document_uses_text_layer_for_digital_pages_only(tmp_path, monkeypatch):
    FakePaddle.calls = 0
    monkeypatch.setattr("formwise_worker.ocr.paddle.PaddleOCRProvider", FakePaddle)
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), DIGITAL_TEXT, fontsize=11)
    scanned = pymupdf.open(make_scanned_pdf(tmp_path / "s.pdf"))
    doc.insert_pdf(scanned)
    path = tmp_path / "mixed.pdf"
    doc.save(path)
    result = AutoOcrProvider().extract(path)
    assert FakePaddle.calls == 1
    assert {t.page for t in result.layout_tokens} == {1, 2}


def test_missing_paddle_gives_actionable_error(tmp_path, monkeypatch):
    class Broken:
        def __init__(self) -> None:
            raise ImportError("No module named 'paddle'")

    monkeypatch.setattr("formwise_worker.ocr.paddle.PaddleOCRProvider", Broken)
    with pytest.raises(OcrEngineUnavailableError, match="PADDLEOCR_NOT_INSTALLED"):
        AutoOcrProvider().extract(make_scanned_pdf(tmp_path / "s.pdf"))


def test_scanned_page_boxes_are_normalised_to_page_size(tmp_path, monkeypatch):
    class PixelPaddle:
        def extract(self, path):
            from PIL import Image

            width, height = Image.open(path).size
            token = OcrLayoutToken(
                text="Gross", page=1, x=width * 0.1, y=height * 0.2, width=width * 0.3, height=height * 0.05,
                confidence=0.9, reading_order=0,
            )
            return OcrResult(text="Gross", confidence=0.9, layout_tokens=(token,))

    monkeypatch.setattr("formwise_worker.ocr.paddle.PaddleOCRProvider", PixelPaddle)
    token = AutoOcrProvider().extract(make_scanned_pdf(tmp_path / "s.pdf")).layout_tokens[0]
    assert (round(token.x, 3), round(token.y, 3), round(token.width, 3), round(token.height, 3)) == (0.1, 0.2, 0.3, 0.05)
