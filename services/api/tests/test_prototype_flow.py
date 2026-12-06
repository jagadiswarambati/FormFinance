"""End-to-end prototype flow through the real HTTP API.

upload intent -> signed PUT -> complete -> OCR -> /settlements/process-document

Uses the real PDF fixtures and the real OCR provider selection (no stub), so it fails
whenever the upload -> OCR hand-off is broken. PaddleOCR is not required: the fixtures
carry a text layer, which the native provider reads directly.
"""

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from formwise_api.config import Settings, get_settings
from formwise_api.main import app

FIXTURES = Path(__file__).parent / "fixtures" / "settlements"


@pytest.fixture
def client(tmp_path: Path):
    settings = Settings(
        demo_auth_enabled=True,
        upload_signing_secret="test-secret-for-prototype-flow",
        local_storage_path=str(tmp_path / "uploads"),
        quarantine_storage_path=str(tmp_path / "quarantine"),
        ocr_result_storage_path=str(tmp_path / "ocr"),
        ocr_provider="auto",
    )
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _headers(uid: str) -> dict[str, str]:
    return {"X-Demo-User-ID": uid}


def _upload_and_ocr(client: TestClient, uid: str, name: str) -> str:
    data = (FIXTURES / name).read_bytes()
    intent = client.post(
        "/api/v1/documents/upload-intents",
        headers=_headers(uid),
        json={"originalFilename": name, "contentType": "application/pdf", "fileSize": len(data)},
    )
    assert intent.status_code == 201, intent.text
    body = intent.json()
    put = client.put(body["uploadUrl"], content=data, headers={"content-type": "application/pdf"})
    assert put.status_code == 204, put.text
    document_id = body["documentId"]
    complete = client.post(f"/api/v1/documents/{document_id}/complete", headers=_headers(uid))
    assert complete.status_code == 200, complete.text
    start = client.post(f"/api/v1/documents/{document_id}/ocr", headers=_headers(uid))
    assert start.status_code == 202, start.text
    status = client.get(f"/api/v1/documents/{document_id}/ocr", headers=_headers(uid))
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "completed", status.json()
    return document_id


def test_valid_settlement_flows_from_upload_to_decision(client: TestClient) -> None:
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_and_ocr(client, uid, "valid_settlement.pdf")

    result = client.post(
        "/api/v1/settlements/process-document",
        headers=_headers(uid),
        json={"documentId": document_id, "evidenceDocumentIds": []},
    )
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload["grossAmount"] == 100000.0
    assert payload["netAmount"] == 96500.0
    types = sorted(d["type"] for d in payload["deductions"])
    assert types == ["chargeback", "fee", "refund"], types
    assert payload["decision"]["status"] in {"approve", "flag", "escalate"}


def _process(client: TestClient, uid: str, document_id: str, evidence_ids: list[str]) -> dict:
    result = client.post(
        "/api/v1/settlements/process-document",
        headers=_headers(uid),
        json={"documentId": document_id, "evidenceDocumentIds": evidence_ids},
    )
    assert result.status_code == 200, result.text
    return result.json()


def test_chargeback_without_evidence_is_not_approved(client: TestClient) -> None:
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_and_ocr(client, uid, "valid_settlement.pdf")
    payload = _process(client, uid, document_id, [])
    assert payload["decision"]["status"] in {"flag", "escalate"}, payload["decision"]


def test_chargeback_with_matching_evidence_is_approved(client: TestClient) -> None:
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_and_ocr(client, uid, "valid_settlement.pdf")
    evidence_id = _upload_and_ocr(client, uid, "chargeback_evidence_match.pdf")
    payload = _process(client, uid, document_id, [evidence_id])
    assert payload["decision"]["status"] == "approve", payload["decision"]


def test_chargeback_with_mismatched_evidence_is_not_approved(client: TestClient) -> None:
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_and_ocr(client, uid, "valid_settlement.pdf")
    evidence_id = _upload_and_ocr(client, uid, "chargeback_evidence_mismatch.pdf")
    payload = _process(client, uid, document_id, [evidence_id])
    assert payload["decision"]["status"] == "flag", payload["decision"]  # disputed amount, agent offline


def test_settlement_without_deductions_is_never_auto_approved(client: TestClient) -> None:
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_and_ocr(client, uid, "missing_evidence_settlement.pdf")
    payload = _process(client, uid, document_id, [])
    assert payload["decision"]["status"] != "approve", payload["decision"]


def _scanned_pdf_bytes() -> bytes:
    import pymupdf

    source = pymupdf.open()
    source.new_page().insert_text((72, 72), "Gross Amount: INR 5,000.00\nNet Amount: INR 5,000.00", fontsize=14)
    png = source.get_pixmap(dpi=100).tobytes("png") if hasattr(source, "get_pixmap") else source[0].get_pixmap(dpi=100).tobytes("png")
    scanned = pymupdf.open()
    page = scanned.new_page()
    page.insert_image(page.rect, stream=png)
    return scanned.tobytes()


def _upload_bytes(client: TestClient, uid: str, name: str, data: bytes) -> str:
    intent = client.post(
        "/api/v1/documents/upload-intents",
        headers=_headers(uid),
        json={"originalFilename": name, "contentType": "application/pdf", "fileSize": len(data)},
    ).json()
    assert client.put(intent["uploadUrl"], content=data, headers={"content-type": "application/pdf"}).status_code == 204
    assert client.post(f"/api/v1/documents/{intent['documentId']}/complete", headers=_headers(uid)).status_code == 200
    assert client.post(f"/api/v1/documents/{intent['documentId']}/ocr", headers=_headers(uid)).status_code == 202
    return intent["documentId"]


def test_scanned_pdf_without_paddle_fails_with_actionable_code(client: TestClient, monkeypatch) -> None:
    from formwise_worker.ocr.factory import get_ocr_provider

    class NotInstalled:
        def __init__(self) -> None:
            raise ImportError("No module named 'paddle'")

    monkeypatch.setattr("formwise_worker.ocr.paddle.PaddleOCRProvider", NotInstalled)
    get_ocr_provider.cache_clear()
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_bytes(client, uid, "scan.pdf", _scanned_pdf_bytes())
    status = client.get(f"/api/v1/documents/{document_id}/ocr", headers=_headers(uid)).json()
    assert status["status"] == "failed"
    assert status["errorCode"] == "PADDLEOCR_NOT_INSTALLED"
    get_ocr_provider.cache_clear()


def test_scanned_pdf_uses_paddle_fallback_when_available(client: TestClient, monkeypatch) -> None:
    from formwise_worker.ocr.factory import get_ocr_provider
    from formwise_worker.ocr.providers import OcrResult

    class FakePaddle:
        def extract(self, path):
            return OcrResult(text="Gross Amount: INR 5,000.00\nNet Amount: INR 5,000.00", confidence=0.93, layout_tokens=())

    monkeypatch.setattr("formwise_worker.ocr.paddle.PaddleOCRProvider", FakePaddle)
    get_ocr_provider.cache_clear()
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_bytes(client, uid, "scan.pdf", _scanned_pdf_bytes())
    status = client.get(f"/api/v1/documents/{document_id}/ocr", headers=_headers(uid)).json()
    assert status["status"] == "completed"
    assert status["confidence"] == pytest.approx(0.93)
    get_ocr_provider.cache_clear()


def test_uploaded_evidence_is_ignored_unless_explicitly_supplied(client: TestClient) -> None:
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_and_ocr(client, uid, "valid_settlement.pdf")
    _upload_and_ocr(client, uid, "chargeback_evidence_match.pdf")  # uploaded, but not attached
    payload = _process(client, uid, document_id, [])
    assert payload["decision"]["status"] in {"flag", "escalate"}, payload["decision"]


def test_reprocessing_a_document_does_not_double_deductions(client: TestClient) -> None:
    uid = f"user-{uuid4().hex[:8]}"
    document_id = _upload_and_ocr(client, uid, "valid_settlement.pdf")
    evidence_id = _upload_and_ocr(client, uid, "chargeback_evidence_match.pdf")
    first = _process(client, uid, document_id, [evidence_id])
    second = _process(client, uid, document_id, [evidence_id])
    assert len(first["deductions"]) == len(second["deductions"]) == 3
    assert second["decision"]["status"] == "approve", second["decision"]
