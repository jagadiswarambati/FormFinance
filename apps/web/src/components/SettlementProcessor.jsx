'use client';

import React, { useState } from 'react';
import { AlertCircle, CheckCircle2, FileText, LoaderCircle, UploadCloud, XCircle } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useAuth } from '@/contexts/auth-context';
import {
  completeUpload,
  createUploadIntent,
  getOcrStatus,
  startOcr,
  uploadToTarget,
} from '@/services/documents/upload-api';
import { processSettlementDocument } from '@/services/settlements/settlement-api';

const wait = (milliseconds) => new Promise((resolve) => window.setTimeout(resolve, milliseconds));

function formatAmount(value, currency = 'INR') {
  return new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(value ?? 0);
}

function validatePdf(file) {
  if (file.type !== 'application/pdf' && !file.name.toLowerCase().endsWith('.pdf')) {
    return 'Choose a PDF settlement or evidence document.';
  }
  if (file.size === 0) return 'The selected PDF is empty.';
  if (file.size > 10 * 1024 * 1024) return 'PDFs must not exceed 10 MB.';
  return null;
}

function decisionLabel(status) {
  return { approve: 'APPROVED', flag: 'FLAGGED', escalate: 'ESCALATED' }[status] ?? status.toUpperCase();
}

function DecisionIcon({ status }) {
  if (status === 'approve') return <CheckCircle2 className="h-6 w-6" aria-hidden="true" />;
  if (status === 'escalate') return <XCircle className="h-6 w-6" aria-hidden="true" />;
  return <AlertCircle className="h-6 w-6" aria-hidden="true" />;
}

async function uploadDocument(file, idToken) {
  const intent = await createUploadIntent(file, idToken);
  await uploadToTarget(file, intent.uploadUrl);
  await completeUpload(intent.documentId, idToken);
  return intent.documentId;
}

const OCR_FAILURE_MESSAGES = {
  PADDLEOCR_NOT_INSTALLED:
    'This document is a scan and needs OCR, but PaddleOCR is not installed. Run: uv pip install paddlepaddle paddleocr (digital PDFs work without it).',
  NO_TEXT_LAYER: 'This PDF has no readable text. Install PaddleOCR to read scanned documents.',
  PDF_ENCRYPTED_OR_EMPTY: 'This PDF is password-protected or empty. Upload an unlocked copy.',
  PDF_UNREADABLE: 'This PDF is damaged or not a valid PDF. Try exporting it again.',
  OCR_TIMEOUT: 'Reading the document took too long and was stopped. Try a smaller file.',
  UPLOADED_FILE_MISSING: 'The uploaded file could not be found on the server. Please upload it again.',
};

function describeOcrFailure(errorCode) {
  return OCR_FAILURE_MESSAGES[errorCode] ?? `OCR failed${errorCode ? ` (${errorCode})` : ''}.`;
}

async function waitForOcr(documentId, idToken, setOcrStatus) {
  await startOcr(documentId, idToken);
  for (let attempt = 0; attempt < 60; attempt += 1) {
    const result = await getOcrStatus(documentId, idToken);
    setOcrStatus(result.status);
    if (result.status === 'completed') return;
    if (result.status === 'failed') throw new Error(describeOcrFailure(result.errorCode));
    await wait(attempt < 3 ? 1000 : 3000);
  }
  throw new Error('OCR is still processing. Please try again shortly.');
}

export default function SettlementProcessor() {
  const { firebaseUser } = useAuth();
  const [settlementFile, setSettlementFile] = useState(null);
  const [evidenceFiles, setEvidenceFiles] = useState([]);
  const [settlementDocumentId, setSettlementDocumentId] = useState(null);
  const [evidenceDocumentIds, setEvidenceDocumentIds] = useState([]);
  const [status, setStatus] = useState('idle');
  const [ocrStatus, setOcrStatus] = useState(null);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  const selectSettlement = (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const validationError = validatePdf(file);
    setError(validationError);
    if (!validationError) setSettlementFile(file);
  };

  const uploadSettlement = async () => {
    if (!settlementFile) return;
    if (!firebaseUser) {
      setError('Live settlement processing requires backend demo access to be configured.');
      return;
    }
    setError(null);
    setStatus('uploading');
    try {
      const id = await uploadDocument(settlementFile, await firebaseUser.getIdToken());
      setSettlementDocumentId(id);
      setStatus('uploaded');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Settlement upload failed.');
      setStatus('idle');
    }
  };

  const uploadEvidence = async (event) => {
    const files = Array.from(event.target.files ?? []);
    if (files.length === 0) return;
    const invalidFile = files.map(validatePdf).find(Boolean);
    if (invalidFile) {
      setError(invalidFile);
      return;
    }
    if (!firebaseUser) {
      setError('Live evidence processing requires backend demo access to be configured.');
      return;
    }
    setError(null);
    setStatus('uploading_evidence');
    try {
      const token = await firebaseUser.getIdToken();
      const ids = [];
      for (const file of files) ids.push(await uploadDocument(file, token));
      setEvidenceFiles((current) => [...current, ...files]);
      setEvidenceDocumentIds((current) => [...current, ...ids]);
      setStatus('uploaded');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Evidence upload failed.');
      setStatus('uploaded');
    }
  };

  const process = async () => {
    if (!settlementDocumentId) return;
    if (!firebaseUser) {
      setError('Live settlement processing requires backend demo access to be configured.');
      return;
    }
    setError(null);
    setResult(null);
    try {
      const token = await firebaseUser.getIdToken();
      setStatus('starting_ocr');
      await waitForOcr(settlementDocumentId, token, setOcrStatus);
      for (const evidenceDocumentId of evidenceDocumentIds) {
        await waitForOcr(evidenceDocumentId, token, setOcrStatus);
      }
      setOcrStatus('completed');
      setStatus('processing');
      setResult(await processSettlementDocument(settlementDocumentId, evidenceDocumentIds, token));
      setStatus('results');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Settlement processing failed.');
      setStatus('failed');
    }
  };

  const reset = () => {
    setSettlementFile(null);
    setEvidenceFiles([]);
    setSettlementDocumentId(null);
    setEvidenceDocumentIds([]);
    setResult(null);
    setOcrStatus(null);
    setError(null);
    setStatus('idle');
  };

  if (status === 'results' && result) {
    const decision = result.decision ?? { status: result.status, confidence: 0, explanation: 'No decision details returned.' };
    const decisionStatus = decision.status === 'approved' ? 'approve' : decision.status;
    const currency = result.currency ?? 'INR';
    return (
      <section className="mx-auto max-w-5xl space-y-6">
        <div className={`rounded-2xl border p-6 ${decisionStatus === 'approve' ? 'border-emerald-200 bg-emerald-50 text-emerald-950' : decisionStatus === 'escalate' ? 'border-rose-200 bg-rose-50 text-rose-950' : 'border-amber-200 bg-amber-50 text-amber-950'}`}>
          <div className="flex items-center gap-3"><DecisionIcon status={decisionStatus} /><div><p className="text-sm font-medium">Final decision</p><h1 className="text-2xl font-bold">{decisionLabel(decisionStatus)}</h1></div></div>
          <p className="mt-4 text-sm">{decision.explanation}</p>
          <p className="mt-2 text-sm font-medium">Confidence: {Math.round((decision.confidence ?? 0) * 100)}%</p>
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Summary label="Settlement ID" value={result.settlementId} />
          <Summary label="Reference" value={result.reference ?? result.documentId} />
          <Summary label="Gross amount" value={formatAmount(result.grossAmount, currency)} />
          <Summary label="Net amount" value={formatAmount(result.netAmount, currency)} />
        </div>
        <section className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-950">
          <h2 className="font-semibold">Deductions</h2>
          <div className="mt-4 divide-y divide-slate-200 dark:divide-slate-800">
            {result.deductions?.map((deduction) => <div className="flex flex-wrap items-center gap-3 py-3" key={deduction.id}><span className="w-28 text-sm font-medium capitalize">{deduction.type}</span><span className="text-sm">{formatAmount(deduction.amount, currency)}</span><span className="flex-1 text-sm text-slate-500">{deduction.reason ?? deduction.description}</span></div>)}
          </div>
          <p className="mt-4 text-sm text-slate-600 dark:text-slate-300">Total deductions: {formatAmount(result.totalDeductions ?? result.deductions?.reduce((sum, item) => sum + item.amount, 0), currency)}</p>
        </section>
        <VerificationPanel verification={result.verification} />
        <EvidencePanel evidence={result.evidence} />
        <AuditPanel events={result.auditEvents} />
        <Button onClick={reset}>Process another settlement</Button>
      </section>
    );
  }

  if (status === 'failed') {
    return <section className="mx-auto max-w-3xl space-y-4"><div className="rounded-xl border border-rose-200 bg-rose-50 p-6 text-rose-950"><div className="flex items-center gap-3"><XCircle className="h-6 w-6" aria-hidden="true" /><h1 className="text-2xl font-bold">FAILED</h1></div><p className="mt-3 text-sm">{error}</p></div><Button onClick={reset}>Try again</Button></section>;
  }

  const busy = ['uploading', 'uploading_evidence', 'starting_ocr', 'processing'].includes(status);
  return (
    <section className="mx-auto max-w-3xl space-y-6">
      <div><h1 className="text-3xl font-semibold">Settlement verification</h1><p className="mt-2 text-slate-600 dark:text-slate-300">Upload settlement and evidence PDFs for FormWise OCR and finance verification.</p></div>
      <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-6 dark:border-slate-700 dark:bg-slate-950">
        <UploadCloud className="h-8 w-8 text-sky-700" aria-hidden="true" /><h2 className="mt-4 font-semibold">Settlement PDF</h2>
        <input className="mt-3 block w-full text-sm" type="file" accept="application/pdf,.pdf" onChange={selectSettlement} disabled={busy} />
        {settlementFile && <div className="mt-3 flex items-center justify-between gap-3 text-sm text-slate-600"><span className="min-w-0 truncate">{settlementFile.name} · {(settlementFile.size / 1024 / 1024).toFixed(2)} MB</span><button className="shrink-0 text-rose-700 hover:underline" onClick={() => { setSettlementFile(null); setError(null); }}>Remove</button></div>}
        {!settlementDocumentId && <Button className="mt-4" onClick={() => void uploadSettlement()} disabled={!settlementFile || busy}>{status === 'uploading' ? 'Uploading…' : 'Upload settlement'}</Button>}
        {settlementDocumentId && <p className="mt-3 text-sm text-emerald-700">Uploaded document: {settlementDocumentId}</p>}
      </div>
      {settlementDocumentId && <div className="rounded-2xl border border-slate-200 bg-white p-6 dark:border-slate-800 dark:bg-slate-950"><h2 className="font-semibold">Evidence PDFs</h2><input className="mt-3 block w-full text-sm" type="file" accept="application/pdf,.pdf" multiple onChange={(event) => void uploadEvidence(event)} disabled={busy} />{evidenceFiles.length > 0 && <ul className="mt-3 space-y-2 text-sm">{evidenceFiles.map((file, index) => <li className="flex items-center gap-2" key={`${file.name}-${index}`}><FileText className="h-4 w-4" aria-hidden="true" />{file.name}</li>)}</ul>}<Button className="mt-5" onClick={() => void process()} disabled={busy}>{busy ? <><LoaderCircle className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />{status === 'processing' ? 'Processing settlement…' : 'Preparing…'}</> : 'Run settlement verification'}</Button></div>}
      {ocrStatus && <p className="text-sm text-slate-600" role="status">OCR status: {ocrStatus}</p>}
      <ol className="grid gap-2 text-xs text-slate-500 sm:grid-cols-3"><li className={status !== 'idle' ? 'font-semibold text-emerald-700' : ''}>1. Document uploaded</li><li className={['starting_ocr', 'processing', 'results'].includes(status) ? 'font-semibold text-emerald-700' : ''}>2. OCR processing</li><li className={status === 'results' ? 'font-semibold text-emerald-700' : ''}>3. Decision generated</li></ol>
      {error && <p className="text-sm text-rose-700" role="alert">{error}</p>}
    </section>
  );
}

function Summary({ label, value }) { return <div className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-950"><p className="text-xs uppercase tracking-wide text-slate-500">{label}</p><p className="mt-2 break-words font-semibold">{value ?? 'Not returned'}</p></div>; }
function VerificationPanel({ verification }) { return <section className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-950"><h2 className="font-semibold">Verification</h2>{verification?.length ? <ul className="mt-3 space-y-2 text-sm">{verification.map((item) => <li key={item.id ?? item.deductionId} className="flex justify-between gap-3"><span>{item.reason ?? 'Verification result'}</span><strong>{item.status ?? 'Not returned'}</strong></li>)}</ul> : <p className="mt-3 text-sm text-slate-500">Verification details were not returned.</p>}</section>; }
function EvidencePanel({ evidence }) { return <section className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-950"><h2 className="font-semibold">Evidence verification</h2>{evidence?.length ? <div className="mt-4 space-y-3">{evidence.map((item, index) => <div key={item.id ?? `evidence-${index}`} className="grid gap-2 sm:grid-cols-2"><EvidenceValue label="Evidence found" value={item.evidenceFound} /><EvidenceValue label="Amount match" value={item.amountMatch} /><EvidenceValue label="Date match" value={item.dateMatch} /><EvidenceValue label="Reference match" value={item.referenceMatch} /></div>)}</div> : <p className="mt-3 text-sm text-slate-500">Evidence comparison was not returned for this processing run.</p>}</section>; }
function EvidenceValue({ label, value }) { return <div className="flex justify-between border-b border-slate-100 py-2 text-sm dark:border-slate-800"><span>{label}</span><strong>{value === true ? 'Yes' : value === false ? 'No' : 'Not returned'}</strong></div>; }
function AuditPanel({ events }) { return <section className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-950"><h2 className="font-semibold">Audit events</h2>{events?.length ? <ul className="mt-3 space-y-2 text-sm">{events.map((event, index) => <li key={`${event.id ?? 'event'}-${index}`} className="flex justify-between gap-3"><span>{event.action ?? 'Event'}</span><span className="text-slate-500">{event.timestamp ?? ''}</span></li>)}</ul> : <p className="mt-3 text-sm text-slate-500">Audit events are stored by the backend but were not included in this response.</p>}</section>; }
