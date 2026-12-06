import os
from pathlib import Path
from threading import Lock
from typing import Any

from formwise_worker.ocr.providers import OcrLayoutToken, OcrResult


class PaddleOCRProvider:
    name = "paddleocr"
    enabled = True

    def __init__(self) -> None:
        self._pipeline: Any | None = None
        self._lock = Lock()

    def _get_pipeline(self) -> Any:
        """Build the heavy PaddleOCR pipeline once per process and reuse it."""
        with self._lock:
            if self._pipeline is None:
                # Plain detection+recognition pipeline. (PPStructureV3 needs extra "doc-parser"
                # dependencies that are not installed by default and is far heavier than needed.)
                from paddleocr import PaddleOCR

                self._pipeline = PaddleOCR(
                    lang=os.environ.get("OCR_LANG", "en"),
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                )
            return self._pipeline

    def extract(self, document_path: Path) -> OcrResult:
        pipeline = self._get_pipeline()
        text_parts: list[str] = []
        scores: list[float] = []
        tokens: list[OcrLayoutToken] = []
        for page, result in enumerate(pipeline.predict(input=str(document_path)), start=1):
            value = result.json if not callable(result.json) else result.json()
            self._collect(value, text_parts, scores, tokens, page)
        return OcrResult(text="\n".join(part for part in text_parts if part).strip(), confidence=sum(scores) / len(scores) if scores else None, layout_tokens=tuple(tokens))

    def _collect(self, value: Any, text_parts: list[str], scores: list[float], tokens: list[OcrLayoutToken], page: int, region_type: str = "text", table_id: str | None = None) -> None:
        if isinstance(value, dict):
            texts = value.get("rec_texts", value.get("texts"))
            boxes = value.get("rec_boxes", value.get("boxes"))
            confidences = value.get("rec_scores", value.get("scores"))
            current_region = str(value.get("label", value.get("type", region_type))).lower()
            current_table = str(value.get("table_id")) if value.get("table_id") is not None else table_id
            if isinstance(texts, list):
                for index, text in enumerate(texts):
                    if not isinstance(text, str):
                        continue
                    text_parts.append(text)
                    confidence = float(confidences[index]) if isinstance(confidences, list) and index < len(confidences) and isinstance(confidences[index], (int, float)) else None
                    if confidence is not None:
                        scores.append(confidence)
                    box = boxes[index] if isinstance(boxes, list) and index < len(boxes) else None
                    normalized = self._box(box)
                    if normalized is not None:
                        tokens.append(OcrLayoutToken(text=text, page=page, x=normalized[0], y=normalized[1], width=normalized[2], height=normalized[3], confidence=confidence, reading_order=len(tokens), region_type=current_region, table_id=current_table, widget_id=str(value.get("widget_id")) if value.get("widget_id") is not None else None))
            for key, nested in value.items():
                if key not in {"rec_texts", "texts", "rec_scores", "scores", "rec_boxes", "boxes"}:
                    self._collect(nested, text_parts, scores, tokens, page, current_region, current_table)
        elif isinstance(value, list):
            for nested in value:
                self._collect(nested, text_parts, scores, tokens, page, region_type, table_id)

    @staticmethod
    def _box(value: Any) -> tuple[float, float, float, float] | None:
        if not isinstance(value, list) or not value:
            return None
        points = value if isinstance(value[0], list) else [value]
        coordinates = [(float(point[0]), float(point[1])) for point in points if isinstance(point, list) and len(point) >= 2 and isinstance(point[0], (int, float)) and isinstance(point[1], (int, float))]
        if not coordinates:
            return None
        xs, ys = [point[0] for point in coordinates], [point[1] for point in coordinates]
        return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
