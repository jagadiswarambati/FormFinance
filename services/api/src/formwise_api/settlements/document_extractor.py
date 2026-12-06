"""Settlement extraction from FormWise documents."""

import re
from datetime import date, datetime
from typing import Any, Optional
from formwise_api.documents.repository import DocumentRepository
from formwise_api.documents.models import DocumentResponse
from formwise_api.settlements.models import Settlement, SettlementDeduction
from formwise_api.audit.finance_audit_events import FinanceAuditEvent
from formwise_api.audit.repository import FinanceAuditEventRepository


class DocumentSettlementExtractor:
    """Extracts settlement information from FormWise documents.

    Workflow:
    1. Load document from DocumentRepository
    2. Retrieve OCR-extracted text
    3. Parse settlement structure (amounts, deductions, dates)
    4. Create Settlement and SettlementDeduction records
    5. Log extraction events
    """

    def __init__(
        self,
        document_repo: DocumentRepository,
        audit_repo: FinanceAuditEventRepository,
    ):
        self._document_repo = document_repo
        self._audit_repo = audit_repo

    def extract_from_document(
        self,
        document_id: str,
        owner_uid: str,
        ocr_text: Optional[str] = None,
    ) -> Optional[tuple[Settlement, list[SettlementDeduction]]]:
        """
        Extract settlement from FormWise document.

        Args:
            document_id: Document ID in FormWise
            owner_uid: Owner user ID
            ocr_text: OCR text (if already extracted; otherwise will use document's OCR)

        Returns:
            (Settlement, [SettlementDeduction]) or None if extraction fails
        """
        # Load document from FormWise
        document = self._document_repo.get_for_owner(document_id, owner_uid)
        if not document and not ocr_text:
            return None

        # Get OCR text
        if ocr_text is None:
            # TODO (production): Load from ocr_text_storage_key
            # For now, return None if no text provided
            return None

        # Parse settlement from OCR text
        settlement_data = self._parse_settlement_data(ocr_text)
        if not settlement_data:
            return None

        # Create Settlement
        settlement = Settlement(
            id=document_id,  # Use document ID as settlement ID
            owner_uid=owner_uid,
            source=settlement_data.get("source", "unknown"),
            settlement_date=settlement_data.get("settlement_date", date.today()),
            gross_amount=settlement_data.get("gross_amount", 0.0),
            net_amount=settlement_data.get("net_amount", 0.0),
            currency=settlement_data.get("currency", "INR"),
        )

        # Create deductions
        deductions = []
        for deduction_data in settlement_data.get("deductions", []):
            deduction = SettlementDeduction(
                settlement_id=settlement.id,
                type=deduction_data.get("type", "other"),
                description=deduction_data.get("description", ""),
                amount=deduction_data.get("amount", 0.0),
                reference_id=deduction_data.get("reference_id"),
                reference_date=deduction_data.get("reference_date"),
                extracted_with_confidence=deduction_data.get("confidence", 0.85),
            )
            deductions.append(deduction)

        # Log extraction event
        self._audit_repo.create(
            FinanceAuditEvent(
                settlement_id=settlement.id,
                action="settlement_uploaded",
                resource_type="settlement",
                resource_id=settlement.id,
                details={
                    "document_id": document_id,
                    "source": settlement.source,
                    "deduction_count": len(deductions),
                    "gross_amount": settlement.gross_amount,
                    "issues": settlement_data.get("issues", []),
                },
            )
        )

        return settlement, deductions

    def extract_deductions(self, ocr_text: str) -> list[dict[str, Any]]:
        """Extract normalized deduction data from OCR text for a caller to persist."""
        return self._extract_deductions(ocr_text)

    # --- parsing -----------------------------------------------------------------------------

    # A money amount: Indian (1,23,456.78) or Western (123,456.78) grouping. It must not be glued to
    # letters/hyphens (reference ids such as RZP-DEMO-001) and must not be a percentage ("2%").
    _AMOUNT = re.compile(r"(?<![\w\-./])(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?![\d%]|\s*%)")
    _SUMMARY_LINE = re.compile(r"^\s*(?:total|sub\s*-?total|net|gross|settlement\s+amount|payout)\b", re.IGNORECASE)
    # Whole-word labels, in priority order. One line yields at most one deduction, so
    # "Chargeback dispute: 500" is counted once.
    _DEDUCTION_LABELS: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("chargeback", re.compile(r"\b(?:chargebacks?|disputes?)\b", re.IGNORECASE)),
        ("refund", re.compile(r"\brefunds?\b", re.IGNORECASE)),
        ("fee", re.compile(r"\b(?:fees?|commission)\b", re.IGNORECASE)),
        ("hold", re.compile(r"\b(?:holds?|reserves?)\b", re.IGNORECASE)),
        ("other", re.compile(r"\b(?:adjustments?|penalt(?:y|ies))\b", re.IGNORECASE)),
    )
    _DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y")

    @classmethod
    def _amounts_in(cls, line: str) -> list[float]:
        values: list[float] = []
        for match in cls._AMOUNT.finditer(line):
            try:
                values.append(float(match.group(1).replace(",", "")))
            except ValueError:
                continue
        return values

    @classmethod
    def _line_amount(cls, line: str) -> Optional[float]:
        """The amount on a line is its right-most money value (the amount column)."""
        values = cls._amounts_in(line)
        return values[-1] if values else None

    @classmethod
    def _parse_date_text(cls, text: str) -> Optional[date]:
        text = text.strip().rstrip(".,")
        for pattern in cls._DATE_FORMATS:
            try:
                return datetime.strptime(text, pattern).date()
            except ValueError:
                continue
        return None

    @staticmethod
    def _currency_of(text: str) -> Optional[str]:
        upper = text.upper()
        for code in ("INR", "USD", "EUR", "GBP"):
            if re.search(rf"\b{code}\b", upper):
                return code
        if "₹" in text or re.search(r"\bRS\.?(?=\s|\d)", upper):
            return "INR"
        if "$" in text:
            return "USD"
        if "€" in text:
            return "EUR"
        if "£" in text:
            return "GBP"
        return None

    def _parse_settlement_data(self, ocr_text: str) -> Optional[dict[str, Any]]:
        """Parse a settlement statement (Razorpay/Stripe/PayPal style) from document text.

        Returns None when no gross amount can be found. Values that could not be found are
        reported in ``issues`` rather than silently defaulted.
        """
        if not ocr_text or len(ocr_text) < 20:
            return None

        issues: list[str] = []
        lines = [line.strip() for line in ocr_text.splitlines() if line.strip()]
        text_lower = ocr_text.lower()

        source = "other"
        for name in ("razorpay", "stripe", "paypal"):
            if re.search(rf"\b{name}\b", text_lower):
                source = name
                break

        gross: Optional[float] = None
        net: Optional[float] = None
        statement_total: Optional[float] = None
        currency: Optional[str] = None
        settlement_date: Optional[date] = None
        reference: Optional[str] = None
        amount_lines: list[str] = []

        for line in lines:
            lower = line.lower()
            if (match := re.match(r"currency\s*[:=-]\s*([A-Za-z]{3})\b", line, re.IGNORECASE)):
                currency = match.group(1).upper()
            if settlement_date is None and (
                match := re.match(r"(?:settlement|payout|statement)?\s*date\s*[:=-]\s*(.+)$", line, re.IGNORECASE)
            ):
                settlement_date = self._parse_date_text(match.group(1))
            if reference is None and (
                match := re.match(r"(?:settlement|payout)\s*(?:id|ref(?:erence)?)\s*[:=#-]\s*(\S+)", line, re.IGNORECASE)
            ):
                reference = match.group(1)
            amount = self._line_amount(line)
            if amount is None:
                continue
            if gross is None and re.match(r"\s*(?:gross|total\s+(?:revenue|amount|collected))\b", lower):
                gross, amount_lines = amount, amount_lines + [line]
            elif net is None and re.match(
                r"\s*(?:net|settlement\s+amount|total\s+payout|payout\s+amount)\b", lower
            ):
                net, amount_lines = amount, amount_lines + [line]
            elif statement_total is None and re.match(r"\s*total\s+deductions?\b", lower):
                statement_total = amount

        if currency is None:
            # Look at the amount lines themselves, not at any stray symbol elsewhere in the text.
            for line in amount_lines:
                currency = self._currency_of(line)
                if currency:
                    break
        if currency is None:
            currency = "INR"
            issues.append("CURRENCY_ASSUMED_INR")
        if settlement_date is None:
            settlement_date = date.today()
            issues.append("SETTLEMENT_DATE_NOT_FOUND")
        if gross is None or gross <= 0:
            return None
        if net is None:
            net = 0.0
            issues.append("NET_AMOUNT_NOT_FOUND")

        deductions = self._extract_deductions(ocr_text)
        if statement_total is not None and abs(sum(d["amount"] for d in deductions) - statement_total) > 0.01:
            issues.append("DEDUCTIONS_TOTAL_MISMATCH")

        return {
            "source": source,
            "settlement_date": settlement_date,
            "gross_amount": gross,
            "net_amount": net,
            "currency": currency,
            "reference_id": reference,
            "deductions": deductions,
            "issues": issues,
        }

    def _extract_deductions(self, ocr_text: str) -> list[dict[str, Any]]:
        """Extract deductions line by line (one deduction per line, summary rows excluded)."""
        deductions: list[dict[str, Any]] = []
        for line in ocr_text.splitlines():
            line = line.strip()
            if not line or self._SUMMARY_LINE.match(line):
                continue
            amount = self._line_amount(line)
            if amount is None or amount <= 0:
                continue
            for dtype, label in self._DEDUCTION_LABELS:
                if label.search(line):
                    deductions.append(
                        {
                            "type": dtype,
                            "description": line[:120],
                            "amount": amount,
                            "reference_id": None,
                            "reference_date": None,
                            "confidence": 0.80,  # pattern-matched, not model-scored
                        }
                    )
                    break
        return deductions
