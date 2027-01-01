/** RAG knowledge base, PubMed online import, and chunked batch import APIs. */

import {
  apiFetch,
  apiUpload,
  captureAuthSession,
  currentToken,
  isAuthSessionChangedError,
  parseApiErrorStatus,
  USE_MOCK_DATA,
} from "@/api/client";
import {
  mapBatchSession,
  mapEvidenceToRagHit,
  mapKnowledgeDoc,
  mapPubMedFulltext,
  mapPubMedHit,
} from "@/api/mappers";
import { MOCK_RAG_SEARCH_HITS } from "@/api/mockData";
import { PUBMED_IMPORT_ITEM_STATUS_LABELS } from "@/api/types";
import type {
  BatchDeleteResult,
  BatchImportSessionDetail,
  BatchItemPatch,
  BatchSubmission,
  DocumentLifecycleResult,
  KnowledgeDocument,
  KnowledgeDocumentPage,
  PubMedImportItemProgress,
  PubMedImportJob,
  PubMedImportMode,
  PubMedImportRequestItem,
  PubMedQueryTranslation,
  PubMedSearchItem,
  PubMedSearchParams,
  PubMedSearchResult,
  PubMedTranslationFallbackReason,
  PubMedVerifyStrategy,
  RagSearchResult,
  RagTranslationSource,
  UploadKnowledgeResult,
} from "@/api/types";

// Uploads and PubMed imports can change retrieval without a deletion/restoration callback.
const ragIndexEvents = new EventTarget();

export function subscribeToRagImports(reset: () => void) {
  ragIndexEvents.addEventListener("import", reset);
  return () => ragIndexEvents.removeEventListener("import", reset);
}

export async function searchRagApi(
  query: string,
  mode: "HYBRID" | "BM25_ONLY",
): Promise<RagSearchResult> {
  if (!USE_MOCK_DATA) {
    const raw = await apiFetch<{
      mode?: string;
      latency_ms?: number;
      original_query?: string;
      translated_query?: string | null;
      translation_source?: RagTranslationSource;
      cross_lingual?: boolean;
      recall_sources?: string[];
      hits?: Record<string, unknown>[];
    }>("/rag/search", {
      method: "POST",
      token: currentToken(),
      body: JSON.stringify({ query, mode, top_k: 8 }),
    });
    return {
      mode: raw.mode ?? "",
      latencyMs: Number.isFinite(raw.latency_ms) ? Number(raw.latency_ms) : 0,
      originalQuery: raw.original_query ?? query,
      translatedQuery: raw.translated_query ?? null,
      translationSource: raw.translation_source ?? "none",
      crossLingual: raw.cross_lingual === true,
      recallSources: Array.isArray(raw.recall_sources) ? raw.recall_sources : [],
      hits: Array.isArray(raw.hits) ? raw.hits.map(mapEvidenceToRagHit) : [],
    };
  }
  await new Promise((r) => setTimeout(r, 260));
  const q = query.trim().toLowerCase();
  const filtered = q
    ? MOCK_RAG_SEARCH_HITS.filter(
        (h) =>
          h.docTitle.toLowerCase().includes(q) ||
          h.childSnippet.toLowerCase().includes(q) ||
          h.parentContext.toLowerCase().includes(q),
      )
    : MOCK_RAG_SEARCH_HITS;
  return {
    mode,
    latencyMs: 34,
    originalQuery: query,
    translatedQuery: null,
    translationSource: "none",
    crossLingual: false,
    recallSources: [],
    hits: filtered.length > 0 ? filtered : MOCK_RAG_SEARCH_HITS,
  };
}

function buildKnowledgeUploadFile(fileOrName: File | string): File {
  if (fileOrName instanceof File) return fileOrName;
  return new File(
    [
      `# ${fileOrName.replace(/\.(pdf|md|docx)$/i, "")}\n` +
        "慢性难愈合创面纳米酶敷料微环境监测与临床转化专家共识核心要点。\n",
    ],
    fileOrName.endsWith(".md") ? fileOrName : `${fileOrName}.md`,
    { type: "text/markdown" },
  );
}

function mapUploadKnowledgeResult(raw: Record<string, unknown>): UploadKnowledgeResult {
  if (!Number.isInteger(raw.doc_id) || typeof raw.title !== "string") {
    throw new Error("无法确认上传结果，请刷新文献列表核对。");
  }
  if (!raw.in_trash && (!raw.deduplicated || raw.upgraded)) {
    ragIndexEvents.dispatchEvent(new Event("import"));
  }
  return {
    docId: Number(raw.doc_id),
    title: raw.title,
    duplicate: raw.deduplicated === true,
    inTrash: raw.in_trash === true,
    upgraded: raw.upgraded === true,
    upgradable: raw.upgradable === true,
    existingContentScope: String(raw.existing_content_scope ?? "").trim() || null,
    matchedBy: String(raw.matched_by ?? ""),
    contentScope: String(raw.content_scope ?? ""),
    message: String(raw.message ?? ""),
    status: String(raw.status ?? ""),
    chunkCount: Number(raw.parent_chunks) + Number(raw.child_chunks),
  };
}

export async function uploadKnowledgeDocApi(
  fileOrName: File | string,
  sourceType: KnowledgeDocument["sourceType"],
  evidenceLevel: KnowledgeDocument["evidenceLevel"],
  /** Re-submit only after the user confirmed upgrading an existing metadata/abstract record. */
  allowContentUpgrade = false,
): Promise<UploadKnowledgeResult> {
  const form = new FormData();
  const file = buildKnowledgeUploadFile(fileOrName);
  form.append("file", file);
  form.append("title", file.name.replace(/\.(pdf|md|docx)$/i, ""));
  form.append("source_type", sourceType);
  form.append("evidence_level", evidenceLevel);
  form.append("year", "2026");
  if (allowContentUpgrade) form.append("allow_content_upgrade", "true");

  const raw = await apiUpload<Record<string, unknown>>("/rag/documents", form, {
    method: "POST",
    token: currentToken(),
  });
  return mapUploadKnowledgeResult(raw);
}

export async function fetchKnowledgeDocumentsPageApi({
  page,
  pageSize,
  q,
  trash,
}: {
  page: number;
  pageSize: number;
  q: string;
  trash: boolean;
}): Promise<KnowledgeDocumentPage> {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize), q });
  const raw = await apiFetch<{
    items: Record<string, unknown>[];
    total: number;
    page: number;
    page_size: number;
    active_count: number;
    trash_count: number;
  }>(`/rag/documents${trash ? "/trash" : ""}?${params}`, { token: currentToken() });
  return {
    items: raw.items.map(mapKnowledgeDoc),
    total: raw.total,
    page: raw.page,
    pageSize: raw.page_size,
    activeCount: raw.active_count,
    trashCount: raw.trash_count,
  };
}

async function changeDocument(
  docId: number,
  suffix: "" | "/restore" | "/permanent",
): Promise<DocumentLifecycleResult> {
  const raw = await apiFetch<{
    doc_id: number;
    is_deleted: boolean;
    deleted_at: string | null;
    deleted_by_name: string;
    deleted_by_user_id: number | null;
    vector_cleanup_pending: boolean;
    message: string;
  }>(`/rag/documents/${docId}${suffix}`, {
    token: currentToken(),
    method: suffix === "/restore" ? "POST" : "DELETE",
  });
  if (raw.doc_id !== docId || raw.is_deleted !== (suffix !== "/restore")) {
    throw new Error("无法确认文献状态，请刷新列表核对。");
  }
  return {
    docId,
    isDeleted: raw.is_deleted,
    deletedAt: raw.deleted_at,
    deletedByName: raw.deleted_by_name,
    deletedByUserId: raw.deleted_by_user_id,
    vectorCleanupPending: raw.vector_cleanup_pending,
    message: raw.message,
  };
}

export const softDeleteKnowledgeDocApi = (id: number) => changeDocument(id, "");
export const restoreKnowledgeDocApi = (id: number) => changeDocument(id, "/restore");
export const permanentDeleteKnowledgeDocApi = (id: number) => changeDocument(id, "/permanent");

export async function batchSoftDeleteKnowledgeDocsApi(
  docIds: number[],
): Promise<BatchDeleteResult> {
  const raw = await apiFetch<{
    deleted_ids: number[];
    already_deleted_ids: number[];
    failed: { doc_id: number; reason: string }[];
    vector_cleanup_pending_ids: number[];
  }>("/rag/documents/batch-delete", {
    token: currentToken(),
    method: "POST",
    body: JSON.stringify({ doc_ids: docIds }),
  });
  const reported = [
    ...raw.deleted_ids,
    ...raw.already_deleted_ids,
    ...raw.failed.map((f) => f.doc_id),
  ];
  if (reported.length !== docIds.length || !docIds.every((id) => reported.includes(id))) {
    throw new Error("批量处理结果不完整，请刷新列表核对。");
  }
  return {
    deletedIds: raw.deleted_ids,
    alreadyDeletedIds: raw.already_deleted_ids,
    failed: raw.failed.map((f) => ({ docId: f.doc_id, reason: f.reason })),
    vectorCleanupPendingIds: raw.vector_cleanup_pending_ids,
  };
}

const pubMedUnavailable = "PubMed 在线服务暂时不可用，本地医学知识库与离线检索不受影响";

async function pubMedRequest<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  try {
    return await apiFetch<T>("/rag/pubmed/" + path, {
      token: currentToken(),
      method: body === undefined ? "GET" : "POST",
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal
        ? AbortSignal.any([signal, AbortSignal.timeout(60000)])
        : AbortSignal.timeout(60000),
    });
  } catch (err) {
    if (isAuthSessionChangedError(err)) throw err;
    const status = parseApiErrorStatus(err);
    if (status === "401" || status === "403") throw new Error("请使用医护账号重新登录。");
    if (status === "404") throw new Error("未找到导入批次，请刷新知识库核对入库情况。");
    if (status === "409") throw new Error("当前批次没有可重试的失败篇目。");
    if (status === "429") throw new Error("文献任务队列已满，请稍后重试。");
    if (status === "422") {
      throw new Error(
        path === "import"
          ? "请核对文献标识符、标签或减少单批导入数量。"
          : "请仅输入医学检索词或文献标识符，并核对年份与检索式。",
      );
    }
    throw new Error(pubMedUnavailable);
  }
}

export async function translatePubMedQueryApi(
  query: string,
  useAi = false,
): Promise<PubMedQueryTranslation> {
  const r = await pubMedRequest<{
    original_query: string;
    translated_query: string;
    translation_mode: string;
    fallback_reason?: PubMedTranslationFallbackReason | null;
    matched_terms: string[];
    direct_identifiers: Record<string, string>;
    warnings: string[];
  }>("translate-query", { query, use_ai: useAi });
  return {
    originalQuery: r.original_query,
    translatedQuery: r.translated_query,
    translationMode: r.translation_mode,
    fallbackReason: r.fallback_reason ?? null,
    matchedTerms: r.matched_terms,
    directIdentifiers: r.direct_identifiers,
    warnings: r.warnings,
  };
}

export async function searchPubMedApi(p: PubMedSearchParams): Promise<PubMedSearchResult> {
  const r = await pubMedRequest<{
    total: number;
    page: number;
    page_size: number;
    translated_query: string;
    items: Record<string, unknown>[];
  }>("search", {
    query: p.query,
    translated_query: p.translatedQuery,
    year_from: p.yearFrom,
    year_to: p.yearTo,
    study_types: p.studyTypes,
    fulltext_only: p.fulltextOnly,
    sort: p.sort,
    page: p.page,
    page_size: p.pageSize,
  });
  if (!Array.isArray(r?.items)) throw new Error(pubMedUnavailable);
  return {
    total: r.total,
    page: r.page,
    pageSize: r.page_size,
    translatedQuery: r.translated_query,
    items: r.items.map(mapPubMedHit),
  };
}

export async function verifyPubMedFulltextApi(
  items: PubMedSearchItem[],
  strategy: PubMedVerifyStrategy = "PMC_ONLY",
  signal?: AbortSignal,
) {
  if (!items.length || items.length > 20) throw new Error("每次可核验 1 至 20 篇文献。");
  const r = await pubMedRequest<{ items: Record<string, unknown>[] }>(
    "verify-fulltext",
    {
      items: items.map((a) => ({
        pmid: a.pmid,
        pmcid: a.pmcid,
        doi_normalized: a.doiNormalized,
        title: a.title,
        has_abstract: !!a.abstract.trim(),
      })),
      strategy,
    },
    signal,
  );
  const rows = new Map(r.items.map((row) => [row.pmid, row]));
  return items.map((a) => {
    const row = rows.get(a.pmid);
    if (!row || !row.fulltext_status) throw new Error("核验结果不完整，请重试。");
    return mapPubMedFulltext({
      ...row,
      pmcid: row.pmcid ?? a.pmcid,
      doi_normalized: a.doiNormalized,
      abstract: a.abstract,
    });
  });
}

interface RawPubMedImportItem {
  pmid: string;
  source_type: PubMedImportRequestItem["sourceType"];
  evidence_level: PubMedImportRequestItem["evidenceLevel"];
  wound_tags: string[] | null;
  allow_content_upgrade: boolean;
  status: PubMedImportItemProgress["status"];
  doc_id: number | null;
  content_scope: string | null;
  import_mode?: PubMedImportMode;
  fulltext_source_channel?: PubMedImportItemProgress["fulltextSourceChannel"];
  fulltext_source_url?: string;
  fulltext_reason?: string;
  fulltext_reason_code?: string;
  downgraded?: boolean;
  retryable?: boolean;
  fulltext_license: string;
  error: string;
}

interface RawPubMedImportJob {
  job_id: string;
  import_batch_id: string;
  status: PubMedImportJob["status"];
  total: number;
  completed: number;
  failed: number;
  items: RawPubMedImportItem[];
}

function validatePubMedJobResponse(r: RawPubMedImportJob): boolean {
  if (
    !r?.job_id ||
    !Array.isArray(r.items) ||
    !r.total ||
    r.total !== r.items.length ||
    !["QUEUED", "FETCHING", "COMPLETED", "FAILED"].includes(r.status)
  ) {
    throw new Error("未能确认导入进度，请核对知识库。");
  }
  const done = r.status === "COMPLETED" || r.status === "FAILED";
  const hasUnknownStatus = r.items.some(
    (i) => !Object.hasOwn(PUBMED_IMPORT_ITEM_STATUS_LABELS, i.status),
  );
  const doneMismatch =
    done &&
    (r.completed !== r.total ||
      r.failed !== r.items.filter((i) => i.status === "FAILED").length ||
      r.items.some((i) => i.status === "QUEUED" || i.status === "FETCHING"));
  if (hasUnknownStatus || doneMismatch) {
    throw new Error("批次结果不完整，请刷新知识库核对。");
  }
  return done;
}

function mapPubMedImportItem(i: RawPubMedImportItem): PubMedImportItemProgress {
  const errorMessage =
    i.status !== "FAILED"
      ? ""
      : i.error === "任务中断，可重试"
        ? i.error
        : "导入失败，请核对 PMID 或稍后重试";
  return {
    pmid: i.pmid,
    sourceType: i.source_type,
    evidenceLevel: i.evidence_level,
    woundTags: i.wound_tags,
    allowContentUpgrade: i.allow_content_upgrade,
    status: i.status,
    docId: i.doc_id,
    contentScope: i.content_scope,
    fulltextLicense: i.fulltext_license ?? "",
    importMode: i.import_mode ?? "PREFER_FULLTEXT",
    fulltextSourceChannel: i.fulltext_source_channel ?? "",
    fulltextSourceUrl: i.fulltext_source_url ?? "",
    fulltextReason: i.fulltext_reason ?? "",
    fulltextReasonCode: i.fulltext_reason_code ?? "",
    downgraded: i.downgraded === true,
    retryable: i.retryable ?? i.status === "FAILED",
    error: errorMessage,
  };
}

async function pubMedJob(path: string, body?: unknown): Promise<PubMedImportJob> {
  const r = await pubMedRequest<RawPubMedImportJob>(path, body);
  const done = validatePubMedJobResponse(r);
  if (done && r.items.some((i) => i.status === "IMPORTED" || i.status === "UPGRADED")) {
    ragIndexEvents.dispatchEvent(new Event("import"));
  }
  return {
    jobId: r.job_id,
    importBatchId: r.import_batch_id,
    status: r.status,
    total: r.total,
    completed: r.completed,
    failed: r.failed,
    items: r.items.map(mapPubMedImportItem),
  };
}

export function importPubMedDocsApi(
  items: PubMedImportRequestItem[],
  mode: PubMedImportMode = "PREFER_FULLTEXT",
) {
  return pubMedJob("import", {
    async_mode: true,
    import_mode: mode,
    items: items.map((i) => ({
      pmid: i.pmid,
      source_type: i.sourceType,
      evidence_level: i.evidenceLevel,
      wound_tags: i.woundTags,
      allow_content_upgrade: i.allowContentUpgrade,
      import_mode: i.importMode ?? mode,
    })),
  });
}

export const fetchPubMedImportJobApi = (id: string) =>
  pubMedJob("import-jobs/" + encodeURIComponent(id));
export const retryPubMedImportJobApi = (id: string) =>
  pubMedJob("import-jobs/" + encodeURIComponent(id) + "/retry", {});

const batchPath = "/rag/batch-imports/sessions";

async function batchRequest(
  path: string,
  method = "GET",
  payload?: unknown,
  signal?: AbortSignal,
) {
  const raw = await apiFetch<Record<string, unknown>>(batchPath + path, {
    method,
    token: currentToken(),
    body: payload === undefined ? undefined : JSON.stringify(payload),
    signal,
  });
  return mapBatchSession(raw);
}

export async function listBatchSessionsApi() {
  const r = await apiFetch<{ items: Record<string, unknown>[] }>(batchPath, {
    token: currentToken(),
  });
  return r.items.map(mapBatchSession);
}

const sessionPath = (uid: string) => "/" + encodeURIComponent(uid);
export const fetchBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid), "GET", undefined, signal);
export const finalizeBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid) + "/finalize", "POST", undefined, signal);
export const cancelBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid) + "/cancel", "POST", undefined, signal);
export const retryBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid) + "/retry", "POST", undefined, signal);

/** Correct one preview item (identity / attachment) and get the re-verified session detail. */
export function patchBatchItemApi(
  uid: string,
  itemId: number,
  patch: BatchItemPatch,
  signal?: AbortSignal,
) {
  const body: Record<string, unknown> = {};
  if (patch.title !== undefined) body.title = patch.title;
  if (patch.authors !== undefined) body.authors = patch.authors;
  if (patch.year !== undefined) body.year = patch.year;
  if (patch.doiNormalized !== undefined) body.doi_normalized = patch.doiNormalized;
  if (patch.pmid !== undefined) body.pmid = patch.pmid;
  if (patch.useAttachmentIdentity !== undefined) {
    body.use_attachment_identity = patch.useAttachmentIdentity;
  }
  if (patch.detachAttachment !== undefined) body.detach_attachment = patch.detachAttachment;
  if (patch.attachmentKey !== undefined) body.attachment_key = patch.attachmentKey;
  return batchRequest(sessionPath(uid) + "/items/" + itemId, "PATCH", body, signal);
}

export function submitBatchSessionApi(uid: string, v: BatchSubmission) {
  return batchRequest(sessionPath(uid) + "/submit", "POST", {
    import_mode: v.importMode,
    enrich_missing_fulltext: v.enrichMissingFulltext,
    preserve_collection: v.preserveCollection,
    items: v.items.map((i) => ({
      item_id: i.itemId,
      selected: i.selected,
      ...(i.selected
        ? {
            allow_upgrade: i.allowUpgrade,
            confirm_attachment: i.confirmAttachment,
            source_type: i.sourceType,
            evidence_level: i.evidenceLevel,
            wound_tags: i.tags
              .split(/[,，、；;]/)
              .map((t) => t.trim())
              .filter(Boolean),
            ...(i.confirmAttachment
              ? {
                  title: i.title.trim(),
                  authors: i.authors
                    .split(/[；;]/)
                    .map((a) => a.trim())
                    .filter(Boolean),
                  year: i.year ? Number(i.year) : null,
                }
              : {}),
          }
        : {}),
    })),
  });
}

export async function uploadBatchChunkApi(
  uid: string,
  fileIndex: number,
  index: number,
  chunk: Blob,
  signal: AbortSignal,
) {
  const token = currentToken();
  const session = captureAuthSession(token);
  const body = new FormData();
  body.append("file_index", String(fileIndex));
  body.append("chunk", chunk, "chunk");
  if (crypto.subtle) {
    const digest = await crypto.subtle.digest("SHA-256", await chunk.arrayBuffer());
    body.append(
      "chunk_sha256",
      Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join(""),
    );
  }
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted();
    session.assertActive();
    try {
      await apiUpload(batchPath + sessionPath(uid) + "/chunks/" + index, body, {
        method: "PUT",
        token,
        signal: AbortSignal.any([signal, AbortSignal.timeout(90000)]),
      });
      return;
    } catch (error) {
      if (
        signal.aborted ||
        attempt >= 2 ||
        isAuthSessionChangedError(error) ||
        String(error).match(/API (400|401|403|404|409|413|422):/)
      ) {
        throw error;
      }
      await new Promise((resolve) => setTimeout(resolve, 500 * (attempt + 1)));
    }
  }
}

export async function uploadBatchFiles(
  session: BatchImportSessionDetail,
  files: File[],
  signal: AbortSignal,
  onProgress: (name: string, percent: number) => void,
) {
  const authSession = captureAuthSession(currentToken());
  const { files: manifest, chunkSize, sessionUid } = session;
  const pool = [...files];
  if (!manifest.length || chunkSize <= 0 || pool.length !== manifest.length) {
    throw new Error("请重新选择本批次全部原始文件。");
  }
  const parts = manifest.map((f) => {
    const index = pool.findIndex((file) => file.name === f.filename && file.size === f.sizeBytes);
    if (index < 0 || Math.ceil(f.sizeBytes / chunkSize) !== f.totalChunks) {
      throw new Error("文件名或大小不匹配，请选择原始文件。");
    }
    return { f, file: pool.splice(index, 1)[0] };
  });
  const total = files.reduce((n, f) => n + f.size, 0);
  let sent = manifest.reduce(
    (sum, f) =>
      sum +
      f.receivedChunks.reduce((n, j) => n + Math.min(chunkSize, f.sizeBytes - j * chunkSize), 0),
    0,
  );
  for (const { file, f } of parts) {
    const received = new Set(f.receivedChunks);
    onProgress(file.name, Math.floor((100 * sent) / total));
    for (let j = 0; j < f.totalChunks; j++) {
      if (received.has(j)) continue;
      authSession.assertActive();
      const chunk = file.slice(j * chunkSize, (j + 1) * chunkSize);
      await uploadBatchChunkApi(sessionUid, f.fileIndex, j, chunk, signal);
      authSession.assertActive();
      sent += chunk.size;
      onProgress(file.name, Math.floor((100 * sent) / total));
    }
  }
  signal.throwIfAborted();
  authSession.assertActive();
  // finalize answers as soon as the server has queued background parsing; the caller polls the
  // session for real parse progress instead of waiting for the preview here.
  return finalizeBatchSessionApi(sessionUid, signal);
}

export function createBatchSessionApi(files: File[], key: string, signal?: AbortSignal) {
  if (!files.length || files.some((file) => !file.size)) throw new Error("文件为空，请重新选择。");
  const name = files[0].name.toLowerCase();
  return batchRequest(
    "",
    "POST",
    {
      source_kind: name.endsWith(".zip")
        ? "MEDCITE_ZIP"
        : files.some((file) => /\.xlsx$/i.test(file.name))
          ? "EXCEL_LIST"
          : "MULTI_PDF",
      idempotency_key: key,
      files: files.map((file) => ({ filename: file.name, size_bytes: file.size })),
    },
    signal,
  );
}
