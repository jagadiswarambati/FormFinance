# FormFinance prototype fixes

What changed to make the upload -> OCR -> extraction -> verification -> decision flow actually work.
Verified with 139 passing tests (`services/api`, `services/worker`) and a live run against a real
uvicorn server using the PDFs in `services/api/tests/fixtures/settlements/`.

## Root causes fixed

| # | Problem | Fix |
|---|---|---|
| 1 | Uploads sat in `storage/quarantine`; OCR read `storage/uploads`; nothing moved them, so OCR always failed with file-not-found | `ocr/jobs.py`: structural check (valid, unencrypted PDF) then release from quarantine before OCR |
| 2 | Frontend read `.ocrStatus`, but the API returns `.status`, so the UI polled for 5 minutes then timed out | `upload-api.ts`, `SettlementProcessor.jsx`: read `status`, poll immediately, show a real error message per error code |
| 3 | Every document was sent through PaddleOCR PP-StructureV3, which was not installable as configured (needs `paddlepaddle` and extra doc-parser deps) and was rebuilt on every call | New `ocr/native.py`: read the PDF text layer first (instant, exact); PaddleOCR (plain `PaddleOCR`, built once per process) only for pages with no text layer |
| 4 | `asyncio.run()` inside a running event loop silently disabled the AI agent; blocking pipeline ran on the event loop | Settlement and OCR routes are sync (threadpool); `_run_coroutine` helper works with or without a running loop |
| 5 | Chargebacks and unexplained adjustments were approved with no evidence; empty deduction lists were approved | Evidence required for `chargeback`, `hold`, `other`; zero deductions always flag; arithmetic check always runs |
| 6 | Evidence was linked to every deduction regardless of content; any file named `chargeback*` was treated as evidence | Content-based type gate; evidence counts only when explicitly attached |
| 7 | Extractor: "Fee 2% 300" returned 2; `hold` matched "household"; "Chargeback dispute" counted twice; date always today; stray `$` forced USD | Line-based parser with whole-word labels, percent-safe amounts, Indian/Western grouping, date + reference parsing, currency from the statement, `issues` list instead of silent defaults |
| 8 | Re-processing a document doubled its deductions | `delete_for_settlement` on deduction repositories |
| 9 | A disputed deduction became "unverifiable" when the AI agent was offline | Deterministic "disputed" finding is kept |
| 10 | `paddleocr` was a hard dependency that did not work without `paddlepaddle` | Moved to optional extra `ocr`; `uv.lock` regenerated |

## Run it

```bash
uv sync --all-packages
# optional, only for scanned PDFs / images:
uv pip install paddlepaddle paddleocr      # first run downloads OCR models (needs internet once)
cp .env.example .env
# API
cd services/api && uvicorn formwise_api.main:app --reload --port 8000
# Web (separate terminal)
cd apps/web && npm install && npm run dev
```

Digital PDFs (the normal gateway exports) need no PaddleOCR and no model download.

## Error codes shown in the UI

`PADDLEOCR_NOT_INSTALLED`, `NO_TEXT_LAYER`, `PDF_ENCRYPTED_OR_EMPTY`, `PDF_UNREADABLE`,
`OCR_TIMEOUT`, `UPLOADED_FILE_MISSING`.

## Known limitations (not fixed here)

- PaddleOCR on scanned pages is **untested against real models** (models could not be downloaded in
  the build sandbox). Install and try a scan; tell me what it returns.
- Firestore mode (`DEMO_AUTH_ENABLED=false`) still has the scanner problem: the real worker uses a
  scanner that always fails closed (`ocr/quarantine.py`, `worker/main.py`). Demo/local mode is fixed.
- Money is still `float`. Evidence matching is by amount (date/reference only if the deduction has them).
- The AI agent needs Ollama running; without it, unresolved deductions stay disputed/unverifiable.
- Extraction handles "Label: value" statements, not arbitrary table layouts or CSV/XLSX yet.
- Data is in memory in demo mode and is lost on restart.
