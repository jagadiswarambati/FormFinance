from functools import lru_cache

from formwise_worker.ocr.providers import OCRProvider

SUPPORTED_PROVIDERS = ("auto", "native", "paddleocr")


@lru_cache(maxsize=None)
def get_ocr_provider(provider_name: str) -> OCRProvider:
    """Return a process-wide provider instance (models are loaded once, not per document)."""
    if provider_name == "auto":
        from formwise_worker.ocr.native import AutoOcrProvider

        return AutoOcrProvider()
    if provider_name == "native":
        from formwise_worker.ocr.native import NativePdfProvider

        return NativePdfProvider()
    if provider_name == "paddleocr":
        from formwise_worker.ocr.paddle import PaddleOCRProvider

        return PaddleOCRProvider()
    raise RuntimeError(
        f"OCR provider '{provider_name}' is disabled or unknown. Use one of: {', '.join(SUPPORTED_PROVIDERS)}."
    )
