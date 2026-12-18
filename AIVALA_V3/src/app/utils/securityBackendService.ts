import { toast } from "sonner";
import { offlineStorage, type OfflineClaim } from "./offlineStorage";
import {
  getHFSpaceURL,
  setHFSpaceURL,
  type DamageArea,
  type DetectionFrame,
  type DetectionItem,
  type FourStageSecurityDetails,
  type HFAnalysisResult,
  type QwenCostEstimate,
  type ScreenRecordingCheck,
} from "./huggingFaceService";
import { estimateRepairCost, type DamageContext } from "./repairCostEstimator";
import { computeFraudScore } from "./fraudScoreEngine";
import { auth, getFirebaseIdToken } from "./firebase";
import { accountStorageKey, currentAccountId, readAccountJson, writeAccountJson } from "./accountStorage";

export const DEVELOPMENT_FORENSICS_AVAILABLE =
  import.meta.env.DEV || import.meta.env.VITE_ENABLE_DEVELOPER_FORENSICS === "true";
let developmentAccess: { accountId: string; gateway: string; code: string } | undefined;

export class SecurityGatewayError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly retryable: boolean,
    public readonly category: "invalid_evidence" | "invalid_media" | "infrastructure",
  ) {
    super(message);
    this.name = "SecurityGatewayError";
  }
}

export function getSecurityBackendURL(): string {
  return getHFSpaceURL().replace(/\/+$/, "");
}

export function setSecurityBackendURL(url: string): void {
  localStorage.removeItem("security_backend_url");
  setHFSpaceURL(url);
}

export async function waitForSecurityGatewayReady(): Promise<boolean> {
  try {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 5_000);
    const response = await fetch(`${getSecurityBackendURL()}/`, {
      signal: controller.signal,
      headers: { "ngrok-skip-browser-warning": "true" },
    });
    window.clearTimeout(timeout);
    return response.ok;
  } catch {
    return false;
  }
}

async function authHeaders(): Promise<Record<string, string>> {
  const token = await getFirebaseIdToken(true);
  const isLocal = /^(https?:\/\/)?(localhost|127\.0\.0\.1)(:\d+)?/i.test(getSecurityBackendURL());
  if (!token && !isLocal) {
    throw new SecurityGatewayError(
      "Your sign-in session is not ready. Please sign in again before verifying the claim.",
      401,
      false,
      "infrastructure",
    );
  }
  return {
    "ngrok-skip-browser-warning": "true",
    Authorization: `Bearer ${token || "local-dev-bearer-token"}`,
  };
}

function developmentCode(): string | undefined {
  if (developmentAccess?.accountId === currentAccountId() && developmentAccess.gateway === getSecurityBackendURL()) {
    return developmentAccess.code;
  }
}

export function developmentForensicsSkipped(): boolean {
  return DEVELOPMENT_FORENSICS_AVAILABLE && Boolean(developmentCode());
}

export function clearDevelopmentForensics(): void {
  developmentAccess = undefined;
}

export async function skipDevelopmentForensics(code: string): Promise<void> {
  if (!DEVELOPMENT_FORENSICS_AVAILABLE) throw new Error("Development controls are disabled.");
  const gateway = getSecurityBackendURL();
  const accountId = currentAccountId();
  const form = new FormData();
  form.append("code", code);
  const response = await fetch(`${gateway}/development/forensics`, {
    method: "POST",
    headers: await authHeaders(),
    signal: AbortSignal.timeout(8_000),
    body: form,
  });
  if (!response.ok || (await response.json()).allowed !== true) {
    throw new Error("Development access was declined.");
  }
  developmentAccess = { accountId, gateway, code };
}

export function analysisStorageKey(claimId: string): string {
  return accountStorageKey(`ai_analysis_${claimId}`);
}

export function readStoredAnalysis(claimId?: string): string | null {
  if (!claimId) return null;
  // Results are account-scoped so another signed-in user cannot read them.
  return localStorage.getItem(analysisStorageKey(claimId));
}

function severityToScore(severity = "none"): number {
  return ({
    none: 0,
    minor: 2,
    semi_minor: 3,
    moderate: 5,
    semi_moderate: 6,
    semi_severe: 8,
    severe: 9,
  } as Record<string, number>)[
    severity.toLowerCase()
  ] ?? 0;
}

export function normalizePipeline(raw: any): FourStageSecurityDetails {
  const stage = (number: number, name: string, value: any): FourStageSecurityDetails["stage1_exif"] => ({
    stage: number,
    name: String(value?.name || `Layer ${number}: ${name}`).replace(/^Layer \d+:/, `Layer ${number}:`),
    shortName: String(value?.shortName || name),
    status: ["PASSED", "FAILED", "WARNING", "SKIPPED"].includes(value?.status) ? value.status : "SKIPPED",
    details: String(value?.details || "No result is available for this check."),
    metricLabel: value?.metricLabel,
    metricValue: value?.metricValue,
  });
  // Older records used stage 5 for registration; map it into the current fourth slot.
  return {
    overallStatus: raw?.overallStatus || "FAILED",
    schemaVersion: Number(raw?.schema_version || raw?.schemaVersion || 1),
    timestamp:
      typeof raw?.timestamp === "number"
        ? new Date(raw.timestamp * 1000).toISOString()
        : raw?.timestamp || new Date().toISOString(),
    stage1_exif: stage(1, "Metadata and container integrity", raw?.stage1_exif),
    stage2_phash: stage(2, "Duplicate and motion fingerprint", raw?.stage2_phash),
    stage3_ela: stage(3, "Visual tampering", raw?.stage3_ela),
    stage4_registration: stage(4, "Vehicle registration & policyholder validation", raw?.stage4_registration || raw?.stage5_reverse_search),
  };
}

export function parseStoredAnalysis(raw: string | null): HFAnalysisResult | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw);
    return normalizeStoredAnalysis(value);
  } catch {
    return null;
  }
}

function normalizeStoredAnalysis(value: any): HFAnalysisResult | null {
  if (!value || typeof value !== "object") return null;
  const fourStageSecurity = normalizePipeline(value.fourStageSecurity || value.fiveStageSecurity);
  const { fiveStageSecurity: _legacySecurity, ...storedValue } = value;
  return {
    ...storedValue,
    detections: Array.isArray(value.detections) ? value.detections : [],
    detection_frames: Array.isArray(value.detection_frames) ? value.detection_frames : [],
    damageAreas: Array.isArray(value.damageAreas) ? value.damageAreas : [],
    modelReasoning: Array.isArray(value.modelReasoning) ? value.modelReasoning.map(String) : [],
    fourStageSecurity,
  } as HFAnalysisResult;
}

export async function readStoredAnalysisAsync(claimId?: string): Promise<HFAnalysisResult | null> {
  if (!claimId) return null;
  try {
    const indexedAnalysis = await offlineStorage.getAnalysisAsync(claimId);
    const parsedIndexedAnalysis = normalizeStoredAnalysis(indexedAnalysis);
    if (parsedIndexedAnalysis) return parsedIndexedAnalysis;
  } catch (error) {
    console.warn("Could not load the saved analysis from IndexedDB:", error);
  }
  return parseStoredAnalysis(readStoredAnalysis(claimId));
}

async function persistResult(claimId: string, result: HFAnalysisResult, flagged = false): Promise<void> {
  const compactResult: HFAnalysisResult = {
    ...result,
    annotated_image: "",
    detection_frames: result.detection_frames.map((frame) => ({ ...frame, image: "" })),
    damageAreas: result.damageAreas.map((area) => ({ ...area, cropImage: undefined })),
  };

  // IndexedDB keeps the full image evidence without consuming WebView localStorage quota.
  try {
    await offlineStorage.saveAnalysis(claimId, result);
  } catch (error) {
    console.warn("Could not persist the full claim analysis in IndexedDB:", error);
  }

  try {
    localStorage.setItem(analysisStorageKey(claimId), JSON.stringify(compactResult));
  } catch (error) {
    console.warn("Could not persist the compact claim analysis in localStorage:", error);
  }

  const claims = readAccountJson<any[]>("claims", []);
  let offlineClaim: any = null;
  try {
    offlineClaim = await offlineStorage.getClaimAsync(claimId);
  } catch {
    // The response remains successful even if device history cannot be read.
  }
  const claimMetadata = readAccountJson<Record<string, any>>(`claim_meta_${claimId}`, {});
  const baseClaim = claims.find((claim: any) => claim.id === claimId) || offlineClaim || claimMetadata || {};
  const updatedClaim = {
    ...baseClaim,
    id: claimId,
    type: baseClaim.type || "auto",
    status: result.testMode ? "test_mode" : result.isRejected ? "rejected" : result.isNoDamage ? "no_damage" : flagged ? "review_required" : "approved",
    estimatedCost: result.estimatedCost,
    fraudScore: result.fraudScore,
    summary: result.testMode ? `TEST MODE: ${result.summary}` : result.summary,
    image: baseClaim.image || result.annotated_image || "",
    lastModified: new Date().toISOString(),
  };
  delete updatedClaim.videoBlob;
  delete updatedClaim.videoData;

  const nextClaims = [updatedClaim, ...claims.filter((claim: any) => claim.id !== claimId)].slice(0, 20);
  try {
    writeAccountJson("claims", nextClaims);
  } catch (error) {
    console.warn("Could not update the localStorage claim list:", error);
  }
  try {
    await offlineStorage.upsertRecentClaim(updatedClaim);
  } catch (error) {
    console.warn("Could not update the IndexedDB recent claim list:", error);
  }
}

export async function verifyClaimWithSecurityBackend(
  fileBlobOrFile: Blob | File,
  claimId: string,
  onStatus?: (msg: string) => void,
  persistedFileName?: string,
  allowDevelopmentMode = false,
  savedClaim?: OfflineClaim | null,
): Promise<HFAnalysisResult & { cryptographicLedgerReceipt?: string }> {
  const endpoint = `${getSecurityBackendURL()}/verify-claim/`;
  const offlineClaim = savedClaim === undefined ? await offlineStorage.getClaimAsync(claimId) : savedClaim;
  const legacyMeta = readAccountJson<Record<string, any>>(`claim_meta_${claimId}`, {});
  // IndexedDB stores the submitted form alongside the video. The optional
  // localStorage copy can be missing when device storage quota is exhausted.
  const claimMeta: Record<string, any> = {
    ...legacyMeta,
    ...offlineClaim,
    claimData: { ...legacyMeta.claimData, ...offlineClaim?.claimData },
  };
  const reportedDamageType =
    Array.isArray(claimMeta.damageTypes) && claimMeta.damageTypes.length > 0
      ? claimMeta.damageTypes.join(", ")
      : (claimMeta.damageType || "unspecified");
  const damageContext: DamageContext = {
    location: claimMeta.damageContext?.location || "unspecified",
    partsCount: Number(claimMeta.damageContext?.partsCount) || 1,
    extent: claimMeta.damageContext?.extent || "localized",
    damageTypes: Array.isArray(claimMeta.damageTypes)
      ? claimMeta.damageTypes
      : claimMeta.damageType
        ? [claimMeta.damageType]
        : undefined,
    reportedDamageType,
  };

  const formData = new FormData();
  if (allowDevelopmentMode && developmentForensicsSkipped()) {
    formData.append("development_forensics_code", developmentCode()!);
  }
  const filename =
    fileBlobOrFile instanceof File ? fileBlobOrFile.name : persistedFileName || `claim_${claimId}.${fileBlobOrFile.type.includes("webm") ? "webm" : "mp4"}`;
  formData.append("file", fileBlobOrFile, filename);
  formData.append("claim_id", claimId);
  formData.append("incident_datetime", claimMeta.date || "");
  formData.append("damage_location", damageContext.location);
  formData.append("damaged_parts_count", String(damageContext.partsCount));
  formData.append("damage_extent", damageContext.extent);
  formData.append("reported_damage_type", reportedDamageType);
  formData.append("incident_description", claimMeta.description || "");
  formData.append("vehicle_model", String(claimMeta.vehicleModel || claimMeta.claimData?.vehicleModel || ""));
  formData.append("vehicle_model_id", String(claimMeta.vehicleModelId || claimMeta.claimData?.vehicleModelId || ""));
  formData.append("vehicle_model_year", String(claimMeta.vehicleModelYear || claimMeta.claimData?.vehicleModelYear || ""));
  formData.append("vehicle_variant", String(claimMeta.vehicleVariant || claimMeta.claimData?.vehicleVariant || ""));
  formData.append("vehicle_on_road_price", String(Number(claimMeta.vehicleOnRoadPrice || claimMeta.claimData?.vehicleOnRoadPrice) || 0));
  formData.append("vehicle_price_city", String(claimMeta.vehiclePriceCity || claimMeta.claimData?.vehiclePriceCity || "Mumbai"));
  formData.append("vehicle_price_as_of", String(claimMeta.vehiclePriceAsOf || claimMeta.claimData?.vehiclePriceAsOf || ""));

  const userRaw = localStorage.getItem("user");
  let storedUserName = "";
  try {
    storedUserName = userRaw ? JSON.parse(userRaw)?.name || "" : "";
  } catch {
    // Ignore JSON parse errors
  }

  const vehicleNumber = [
    claimMeta.vehicle,
    claimMeta.vehicleNumber,
    claimMeta.claimData.vehicleInfo,
    claimMeta.claimData.vehicleNumber,
  ].map((value) => typeof value === "string" ? value.trim() : "").find(Boolean);

  const policyholderName = claimMeta.policyholderName || claimMeta.claimantName || "";
  const accountName = auth.currentUser?.displayName || storedUserName || "";

  if (vehicleNumber) {
    formData.append("vehicle_number", vehicleNumber);
  }
  if (policyholderName) {
    formData.append("policyholder_name", policyholderName);
  }
  if (accountName) {
    formData.append("account_name", accountName);
  }

  onStatus?.("Reviewing your recording and preparing an estimate…");
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 300_000);
  let data: any;
  try {
    const response = await fetch(endpoint, {
      method: "POST",
      body: formData,
      signal: controller.signal,
      headers: await authHeaders(),
    });
    if (!response.ok) {
      const body = await response.text().catch(() => "");
      let parsed: any = null;
      try {
        parsed = JSON.parse(body);
      } catch {
        // Not JSON
      }

      if (response.status === 403 && formData.has("development_forensics_code")) {
        clearDevelopmentForensics();
        throw new SecurityGatewayError(
          "Development access was declined. Checks are on again. Your evidence is saved for retry.",
          response.status, true, "infrastructure",
        );
      }
      if (parsed && (parsed.status === "REJECTED_FRAUD" || parsed.status === "FRAUD_DETECTED")) {
        data = parsed;
      } else {
        if (response.status === 400 || response.status === 422) {
          throw new SecurityGatewayError(
            parsed?.status === "INVALID_MEDIA"
              ? "This recording could not be read. Please record the evidence again."
              : "We couldn’t verify this recording. Please record the damage again.",
            response.status,
            false,
            parsed?.status === "INVALID_MEDIA" ? "invalid_media" : "invalid_evidence",
          );
        }

        throw new SecurityGatewayError(
          response.status === 401 || response.status === 403
            ? "Please sign in again to continue."
            : "Damage analysis is temporarily unavailable. Your evidence will be retained for retry.",
          response.status,
          response.status !== 401 && response.status !== 403,
          "infrastructure",
        );
      }
    } else {
      data = await response.json();
    }
  } catch (error: any) {
    if (error instanceof SecurityGatewayError) throw error;
    throw new SecurityGatewayError(
      error?.name === "AbortError"
        ? "The estimate took too long. Your recording is saved for retry."
        : "Verification service unavailable. Your recording has been saved and can be retried.",
      0,
      true,
      "infrastructure",
    );
  } finally {
    window.clearTimeout(timeoutId);
  }

  const pipeline = normalizePipeline(data.security_pipeline);
  if (data.status === "REJECTED_FRAUD" || data.status === "FRAUD_DETECTED" || data.legacy_status === "FRAUD_DETECTED") {
    const isPolicyFailed = data.failed_layer === 4;
    const rejectionReason = isPolicyFailed
      ? "Policy failed"
      : (data.reason || data.message || "We couldn’t verify this recording. Please record the damage again.");

    if (isPolicyFailed && pipeline.stage4_registration) {
      pipeline.stage4_registration.status = "FAILED";
      pipeline.stage4_registration.details = "Policy failed";
    }

    const fraudAnalysis = computeFraudScore([]);
    const result: HFAnalysisResult = {
      annotated_image: "",
      detection_frames: [],
      detections: [],
      summary: rejectionReason,
      costBreakdown: estimateRepairCost([], {
        damageContext,
        vehicleOnRoadPrice: Number(claimMeta.vehicleOnRoadPrice) || undefined,
      }),
      estimatedCost: 0,
      fraudAnalysis: { ...fraudAnalysis, totalScore: 100, riskLevel: "high" },
      fraudScore: 100,
      damageAreas: [],
      isAiGenerated: false,
      damageContext,
      isRejected: true,
      rejectionReason,
      fourStageSecurity: pipeline,
      modelReasoning: [
        rejectionReason,
        "4-layer forensic verification flagged evidence authenticity.",
      ],
      outcome: "FORENSIC_REJECTION",
    };
    await persistResult(claimId, result);
    await offlineStorage.completeUpload(claimId);
    toast.error(isPolicyFailed ? "Policy failed" : "Evidence verification failed");
    return result;
  }

  const ai = data.ai_result || {};
  const detections: DetectionItem[] = Array.isArray(ai.detections) ? ai.detections : [];
  const detectionFrames: DetectionFrame[] = Array.isArray(ai.detection_frames)
    ? ai.detection_frames
    : [];
  const screenRecordingCheck: ScreenRecordingCheck = {
    flagged: Boolean(ai.screen_recording_check?.flagged),
    confidence: Math.max(0, Math.min(1, Number(ai.screen_recording_check?.confidence) || 0)),
    evidence: Array.isArray(ai.screen_recording_check?.evidence)
      ? ai.screen_recording_check.evidence.map(String).slice(0, 4)
      : [],
    source: String(ai.screen_recording_check?.source || "not_assessed"),
  };
  const costBreakdown = estimateRepairCost(detections, {
    damageContext,
    vehicleOnRoadPrice: Number(claimMeta.vehicleOnRoadPrice) || undefined,
  });
  const rawQwenCost = ai.qwen_cost_estimate;
  const qwenCostEstimate: QwenCostEstimate | undefined = rawQwenCost &&
    Number.isFinite(Number(rawQwenCost.total_cost)) &&
    Number.isFinite(Number(rawQwenCost.parts_cost)) &&
    Number.isFinite(Number(rawQwenCost.labor_cost)) &&
    Number.isFinite(Number(rawQwenCost.gst))
    ? {
        totalCost: Number(rawQwenCost.total_cost),
        partsCost: Number(rawQwenCost.parts_cost),
        laborCost: Number(rawQwenCost.labor_cost),
        gst: Number(rawQwenCost.gst),
        model: String(rawQwenCost.model || "Local Qwen"),
        catalogMatches: Array.isArray(rawQwenCost.catalog_matches) ? rawQwenCost.catalog_matches : [],
      }
    : undefined;
  if (!qwenCostEstimate || qwenCostEstimate.totalCost !== qwenCostEstimate.partsCost + qwenCostEstimate.laborCost + qwenCostEstimate.gst) {
    throw new SecurityGatewayError(
      "We couldn’t complete the estimate. Your recording is saved for retry.",
      503,
      true,
      "infrastructure",
    );
  }
  const fraudAnalysis = computeFraudScore(detections);
  const sourceWidth = Math.max(1, Number(ai.source_dimensions?.width) || 1280);
  const sourceHeight = Math.max(1, Number(ai.source_dimensions?.height) || 720);

  const damageAreas: DamageArea[] = detections.map((detection, index) => {
    const bbox = detection.bbox || [0, 0, 0, 0];
    const matchingFrame = detectionFrames.find((frame) => frame.label === detection.label);
    const costItem = costBreakdown.items.find((item) => item.label === detection.label);
    return {
      id: `DNG-${String(index + 1).padStart(3, "0")}`,
      type: detection.label
        ? detection.label.charAt(0).toUpperCase() + detection.label.slice(1)
        : "Damage Area",
      confidence: Math.round((detection.confidence || 0) * 100),
      severity: severityToScore(detection.severity),
      cost: costItem?.finalPartsCost || 0,
      coordinates: {
        x: Math.max(0, Math.min(100, (Number(bbox[0]) / sourceWidth) * 100)),
        y: Math.max(0, Math.min(100, (Number(bbox[1]) / sourceHeight) * 100)),
        width: Math.max(0, Math.min(100, ((Number(bbox[2]) - Number(bbox[0])) / sourceWidth) * 100)),
        height: Math.max(0, Math.min(100, ((Number(bbox[3]) - Number(bbox[1])) / sourceHeight) * 100)),
      },
      cropImage: matchingFrame?.image,
      severityLabel: detection.severity || "none",
      severityNote: detection.severity_note,
      findings: detection.damage_findings,
    };
  });

  const isNoDamage = data.status === "NO_DAMAGE" || (data.test_mode === true && !detections.length);
  const isRejected = data.status === "REJECTED_FRAUD" || data.status === "FRAUD_DETECTED";
  const authenticityFlagged = pipeline.overallStatus === "FLAGGED" || screenRecordingCheck.flagged;
  const receipt = String(data.cryptographic_audit?.receipt || "");
  const result: HFAnalysisResult & { cryptographicLedgerReceipt?: string } = {
    annotated_image: ai.annotated_image || "",
    detection_frames: detectionFrames,
    detections,
    source_frame: ai.source_frame,
    summary: isNoDamage ? "No repairable damage was visible in the recording." : "Damage assessment complete.",
    costBreakdown,
    estimatedCost: costBreakdown.totalCost,
    qwenCostEstimate,
    vehicleDetails: data.vehicle_details,
    fraudAnalysis,
    fraudScore: fraudAnalysis.totalScore,
    damageAreas,
    isAiGenerated: true,
    damageContext,
    screenRecordingCheck,
    isNoDamage,
    isRejected,
    rejectionReason: isNoDamage ? "No repairable damage was confirmed in the evidence" : undefined,
    testMode: data.test_mode === true,
    modelReasoning: [
      ...(data.test_mode === true
        ? ["TEST MODE: Evidence checks were skipped. This result is for development testing."]
        : []),
      ...(Array.isArray(ai.model_reasoning) ? ai.model_reasoning : []),
    ],
    fourStageSecurity: pipeline,
    cryptographicLedgerReceipt: receipt,
    outcome: isNoDamage ? "NO_DAMAGE_DETECTED" : authenticityFlagged ? "REVIEW_REQUIRED" : "DAMAGE_DETECTED",
  };

  await persistResult(claimId, result, authenticityFlagged);
  // Only terminal, successfully persisted responses may remove recoverable evidence.
  await offlineStorage.completeUpload(claimId);
  onStatus?.(authenticityFlagged ? "Analysis complete — manual review required" : "Evidence verification complete");
  toast.success(authenticityFlagged ? "Analysis complete; claim flagged for review" : "Evidence verification complete");
  return result;
}
