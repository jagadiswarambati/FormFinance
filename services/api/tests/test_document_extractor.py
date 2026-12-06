from formwise_api.settlements.document_extractor import DocumentSettlementExtractor
from datetime import date
import pytest


@pytest.fixture
def extractor() -> DocumentSettlementExtractor:
    return DocumentSettlementExtractor(document_repo=None, audit_repo=None)  # type: ignore[arg-type]


def deductions(extractor: DocumentSettlementExtractor, text: str) -> list[tuple[str, float]]:
    return [(d["type"], d["amount"]) for d in extractor.extract_deductions(text)]


def test_percentage_is_never_read_as_the_amount(extractor):
    assert deductions(extractor, "Platform Fee 2% 300.00") == [("fee", 300.0)]
    assert deductions(extractor, "Processing Fee (2%): INR 2,000.00") == [("fee", 2000.0)]


@pytest.mark.parametrize("line", ["Household items: 400", "Reserved seating: 400", "Feedback bonus: 400"])
def test_labels_match_whole_words_only(extractor, line):
    assert deductions(extractor, line) == []


def test_chargeback_dispute_line_counts_once(extractor):
    assert deductions(extractor, "Chargeback dispute: 500") == [("chargeback", 500.0)]


def test_summary_rows_are_not_deductions(extractor):
    text = "Refund: 1,000\nTotal Deductions: 3,500\nNet Refund Adjustments: 900\nSubtotal Fees: 200"
    assert deductions(extractor, text) == [("refund", 1000.0)]


def test_reference_numbers_are_not_amounts(extractor):
    assert deductions(extractor, "Chargeback ref RZP-DEMO-001: INR 500.00") == [("chargeback", 500.0)]


def test_indian_and_western_grouping(extractor):
    assert deductions(extractor, "Fee: Rs. 1,23,456.78") == [("fee", 123456.78)]
    assert deductions(extractor, "Fee: $123,456.78") == [("fee", 123456.78)]


def test_header_facts_are_parsed_not_defaulted(extractor):
    text = (
        "RAZORPAY SETTLEMENT REPORT\nSettlement ID: RZP-1\nSettlement Date: 21/08/2026\n"
        "Currency: INR\nGross Amount: INR 100,000.00\nProcessing Fee: INR 2,000.00\nNet Amount: INR 98,000.00\n"
    )
    data = extractor._parse_settlement_data(text)
    assert data["settlement_date"] == date(2026, 8, 21)  # day-first
    assert data["reference_id"] == "RZP-1"
    assert data["gross_amount"] == 100000.0 and data["net_amount"] == 98000.0
    assert data["issues"] == []


def test_currency_comes_from_the_statement_not_a_stray_symbol(extractor):
    text = (
        "SETTLEMENT REPORT\nSettlement Date: 2026-08-21\nGross Amount: INR 50,000.00\n"
        "Net Amount: INR 49,000.00\nNote: customer paid $20 outside the platform\n"
    )
    assert extractor._parse_settlement_data(text)["currency"] == "INR"


def test_missing_values_are_reported_not_hidden(extractor):
    data = extractor._parse_settlement_data("Gross Amount: 5,000.00\nProcessing Fee: 100.00\nSome other filler text")
    assert "SETTLEMENT_DATE_NOT_FOUND" in data["issues"]
    assert "NET_AMOUNT_NOT_FOUND" in data["issues"]
    assert "CURRENCY_ASSUMED_INR" in data["issues"]


def test_no_gross_means_no_settlement(extractor):
    assert extractor._parse_settlement_data("Random invoice text with Fee: 100 and nothing else useful") is None


def test_deduction_total_mismatch_is_flagged(extractor):
    text = (
        "Settlement Date: 2026-08-21\nGross Amount: 10,000\nRefund: 100\nTotal Deductions: 900\nNet Amount: 9,100\nCurrency: INR"
    )
    assert "DEDUCTIONS_TOTAL_MISMATCH" in extractor._parse_settlement_data(text)["issues"]
