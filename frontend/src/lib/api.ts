export interface FieldSource {
  page: number | null;
  bbox: [number, number, number, number] | null;
  snippet: string | null;
  cell_ref: string | null;
}

export interface FieldMeta {
  value: string | null;
  confidence: number;
  source: FieldSource | null;
  method: "rule" | "llm" | "both" | "spreadsheet" | "manual";
  ungrounded_reason: string | null;
  currency_ambiguous?: boolean;
}

export interface LineItemRecord {
  id: string;
  line_index: number;
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
  currency: string | null;
  confidence: number | null;
  source: FieldSource & { method?: string; ungrounded_reason?: string | null };
}

export interface ValidationIssueRecord {
  id: string;
  rule_code: string;
  severity: "error" | "warning";
  field_name: string | null;
  message: string;
  details: Record<string, unknown> | null;
  resolved: boolean;
}

export interface ExtractionPayload {
  id: string;
  document_id: string;
  version: number;
  is_current: boolean;
  overall_confidence: number | null;
  document_type?: "invoice" | "receipt" | "other";
  not_an_invoice?: boolean;
  created_by: string;
  created_at: string;
  fields: Record<string, FieldMeta>;
  values: {
    invoice_number: string | null;
    invoice_date: string | null;
    supplier_name: string | null;
    customer_name: string | null;
    subtotal: string | null;
    tax: string | null;
    total: string | null;
    currency: string | null;
  };
  line_items: LineItemRecord[];
  validation_issues: ValidationIssueRecord[];
}

export interface DocumentSummary {
  id: string;
  file_id: string;
  filename: string;
  detected_mime: string;
  page_count: number;
  page_start: number;
  page_end: number;
  invoice_index: number;
  status: string;
  failure_reason: string | null;
  extraction_mode: string;
  document_type?: "invoice" | "receipt" | "other";
  not_an_invoice?: boolean;
  open_issues_count: number;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  total: string | null;
  currency: string | null;
  overall_confidence: number | null;
  created_at: string;
}

export interface DocumentDetail {
  id: string;
  file_id: string;
  filename: string | null;
  detected_mime: string | null;
  file_size_bytes: number;
  page_start: number;
  page_end: number;
  status: string;
  failure_reason: string | null;
  extraction_mode: string;
  document_type?: "invoice" | "receipt" | "other";
  not_an_invoice?: boolean;
  created_at: string;
  updated_at: string;
  job: {
    id: string;
    status: string;
    total_pages: number;
    processed_pages: number;
    failed_pages: number;
  } | null;
  pages: Array<{
    page_number: number;
    width: number | null;
    height: number | null;
    ocr_used: boolean;
    ocr_confidence: number | null;
    status: string;
    error_message: string | null;
    has_image: boolean;
  }>;
  extraction: ExtractionPayload | null;
}

export interface ExtractionHistoryResponse {
  document_id: string;
  status: string;
  extraction_mode: string;
  current: ExtractionPayload;
  versions: Array<{
    id: string;
    version: number;
    is_current: boolean;
    created_by: string;
    created_at: string;
  }>;
  corrections: Array<{
    id: string;
    actor: string;
    reason: string | null;
    changes: Record<string, unknown>;
    created_at: string;
  }>;
}

export interface SearchHit {
  document_id: string;
  filename: string;
  detected_mime: string;
  page_start: number;
  page_end: number;
  status: string;
  extraction_mode: string;
  open_issues_count: number;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  total: string | null;
  currency: string | null;
  overall_confidence: number | null;
  score: number;
  keyword_rank: number | null;
  semantic_rank: number | null;
  semantic_score: number | null;
  snippet: string;
}

export interface SearchResponse {
  query: string;
  mode: "keyword" | "semantic" | "hybrid";
  total: number;
  limit: number;
  offset: number;
  items: SearchHit[];
}

export interface ReconciliationSummary {
  matched: number;
  mismatched: number;
  missing_in_a: number;
  missing_in_b: number;
  total_items: number;
  source_a_count: number;
  source_b_count: number;
  total_absolute_delta: string;
}

export interface ReconciliationDocSnap {
  document_id: string;
  filename: string;
  detected_mime: string;
  status: string;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  subtotal: string | null;
  tax: string | null;
  total: string | null;
  currency: string | null;
}

export interface ReconciliationItemRecord {
  id: string;
  match_status: "matched" | "mismatched" | "missing_in_a" | "missing_in_b";
  match_method: string;
  match_score: number | null;
  doc_a: ReconciliationDocSnap | null;
  doc_b: ReconciliationDocSnap | null;
  field_diffs: Record<string, { a?: string | null; b?: string | null; delta?: string | null; delta_days?: number | null; similarity?: number }>;
}

export interface ReconciliationDetail {
  id: string;
  name: string;
  source_a_label: string;
  source_b_label: string;
  source_a_doc_ids: string[];
  source_b_doc_ids: string[];
  status: string;
  summary: ReconciliationSummary;
  created_at: string;
  finished_at: string | null;
  items: ReconciliationItemRecord[];
}

export interface ReconciliationListItem {
  id: string;
  name: string;
  source_a_label: string;
  source_b_label: string;
  status: string;
  summary: ReconciliationSummary;
  created_at: string;
  finished_at: string | null;
}

export interface HealthResponse {
  service: string;
  version: string;
  status: string;
  timestamp: string;
  extraction_mode: string;
  extraction_mode_label: string;
  llm_model: string | null;
  services: Record<string, { status: string; detail: string }>;
  queues: string[];
}

export interface MetricsResponse {
  operational: {
    total_documents: number;
    processed_today: number;
    by_status: Record<string, number>;
    extracted_count: number;
    needs_review_count: number;
    approved_count: number;
    failed_count: number;
    failure_rate_pct: number;
    open_issues_count: number;
    avg_confidence: number | null;
    avg_processing_ms: number | null;
    total_reconciliations: number;
    extraction_mode: string;
    extraction_mode_label: string;
    llm_model: string | null;
  };
  evaluation: Record<string, unknown> | null;
  stress_1000_page: Record<string, unknown> | null;
  stress_200_scanned?: Record<string, unknown> | null;
}

export const PROXY_BASE = "/api/proxy";

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const url =
    path.startsWith("/api/proxy/") || path === "/api/health"
      ? path
      : `${PROXY_BASE}${path.startsWith("/") ? path : `/${path}`}`;
  const res = await fetch(url, { cache: "no-store", ...init });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body && typeof body.detail === "string") detail = body.detail;
    } catch {
      // ignore non-json errors
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export function pageImageUrl(documentId: string, pageNumber: number): string {
  return `${PROXY_BASE}/api/v1/documents/${encodeURIComponent(documentId)}/pages/${pageNumber}/image`;
}

export function jobEventsUrl(jobId: string): string {
  return `${PROXY_BASE}/api/v1/jobs/${encodeURIComponent(jobId)}/events`;
}

export function reconciliationExportUrl(recId: string, fmt: "csv" | "xlsx"): string {
  return `${PROXY_BASE}/api/v1/reconciliations/${encodeURIComponent(recId)}?export=${fmt}`;
}

export function statusBadgeClass(status: string): string {
  switch (status) {
    case "approved":
      return "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border-emerald-500/30";
    case "extracted":
      return "bg-blue-500/12 text-blue-800 dark:text-blue-300 border-blue-500/25";
    case "needs_review":
      return "bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30";
    case "failed":
      return "bg-red-500/15 text-red-800 dark:text-red-300 border-red-500/30";
    default:
      return "bg-well text-muted border-border";
  }
}

export function confidenceBadgeClass(conf: number | null | undefined): string {
  if (conf === null || conf === undefined) {
    return "bg-well text-muted border-border";
  }
  if (conf >= 0.88) {
    return "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border-emerald-500/30";
  }
  if (conf >= 0.72) {
    return "bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30";
  }
  return "bg-red-500/15 text-red-800 dark:text-red-300 border-red-500/30";
}

export function shortMime(mime: string | null | undefined): string {
  if (!mime) return "FILE";
  if (mime.includes("pdf")) return "PDF";
  if (mime.includes("png")) return "PNG";
  if (mime.includes("jpeg") || mime.includes("jpg")) return "JPG";
  if (mime.includes("tiff")) return "TIFF";
  if (mime.includes("spreadsheetml")) return "XLSX";
  if (mime.includes("ms-excel")) return "XLS";
  if (mime.includes("csv")) return "CSV";
  return mime.split("/").pop()?.toUpperCase() || "FILE";
}
