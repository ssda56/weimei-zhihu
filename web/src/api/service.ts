/**
 * Compatibility barrel re-exporting domain API modules.
 *
 * Domain modules live in sibling files (`auth.ts`, `clinical.ts`, `demo.ts`, `ai.ts`,
 * `knowledge.ts`) and share transport helpers from `client.ts`; none of them import from here.
 */

export { USE_MOCK_DATA } from "@/api/client";

export { DEMO_ACCOUNTS, loginApi, registerApi } from "@/api/auth";

export {
  fetchDemoPatchLifecycleApi,
  initializeDemoScenarioApi,
  mapDemoOverview,
  resetDemoScenarioApi,
  rotateDemoPatchApi,
  setDemoPatchProgressApi,
  updateDemoLifecycleSettingsApi,
  updateDemoPatientAutoRotateApi,
  updateDemoPatientSettingsApi,
} from "@/api/demo";

export {
  createCareEventApi,
  createMeasurementApi,
  createMonitoringSessionApi,
  fetchActivePatchSessionsApi,
  fetchBootstrapData,
  fetchCareEventsApi,
  fetchSessionReadingsApi,
  fetchWoundSessionsApi,
  injectSimulatorApi,
  isMissingSessionsRoute,
  toggleSimulatorStreamApi,
  triggerSosApi,
  updateAlertStatusApi,
  type BootstrapBundle,
  type SessionTelemetry,
} from "@/api/clinical";

export {
  AiSessionMismatchError,
  archiveAiReportFromMessageApi,
  deleteAiReportApi,
  deleteAiSessionApi,
  fetchAiSessionsApi,
  generateAiReportApi,
  isAiSessionMismatch,
  streamAiAnalysis,
  type StreamAiCallbacks,
} from "@/api/ai";

export {
  batchSoftDeleteKnowledgeDocsApi,
  cancelBatchSessionApi,
  createBatchSessionApi,
  fetchBatchSessionApi,
  fetchKnowledgeDocumentsPageApi,
  fetchPubMedImportJobApi,
  finalizeBatchSessionApi,
  importPubMedDocsApi,
  listBatchSessionsApi,
  patchBatchItemApi,
  permanentDeleteKnowledgeDocApi,
  restoreKnowledgeDocApi,
  retryBatchSessionApi,
  retryPubMedImportJobApi,
  searchPubMedApi,
  searchRagApi,
  softDeleteKnowledgeDocApi,
  submitBatchSessionApi,
  subscribeToRagImports,
  translatePubMedQueryApi,
  uploadBatchChunkApi,
  uploadBatchFiles,
  uploadKnowledgeDocApi,
  verifyPubMedFulltextApi,
} from "@/api/knowledge";
