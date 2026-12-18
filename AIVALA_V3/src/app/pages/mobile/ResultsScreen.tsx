import { useNavigate, useParams } from "react-router";
import { Button } from "@/app/components/ui/button";
import { Card, CardContent } from "@/app/components/ui/card";
import { Badge } from "@/app/components/ui/badge";
import {
  CheckCircle,
  Eye,
  ArrowRight,
  Home,
  XCircle,
  ShieldAlert,
  Phone,
} from "lucide-react";
import { readAccountJson } from "@/app/utils/accountStorage";
import { useStoredAnalysis } from "@/app/utils/useStoredAnalysis";

const vehicleLookupMessages = {
  found: "Vehicle details retrieved from registration.",
  not_found: "We couldn’t find vehicle details for this registration.",
  ambiguous: "Please confirm your vehicle details.",
  unavailable: "We couldn’t look up your vehicle details right now.",
  unsupported: "Vehicle lookup is unavailable for this registration.",
  not_provided: "No registration was available for this estimate.",
};

export default function ResultsScreen() {
  const { claimId } = useParams();
  const navigate = useNavigate();

  const { analysis: aiData, loaded: analysisLoaded } = useStoredAnalysis(claimId);

  // Rejected evidence can be persisted before an AI payload exists. Recover
  // its user-facing reason from the claim record so history remains actionable.
  let localRejectedReason: string | null = null;
  if (!aiData && claimId) {
    try {
      const claims = readAccountJson<any[]>("claims", []);
      const found = claims.find((claim: any) => claim.id === claimId);
      if (found?.status === "rejected") {
        localRejectedReason =
          found.rejectionReason ||
          "We couldn’t verify this recording.";
      }
    } catch {
      // Ignore malformed local history and keep the normal empty-state screen.
    }
  }

  // If no AI data exists, show an error state
  if (!aiData && !localRejectedReason && !analysisLoaded) {
    return (
      <div className="min-h-screen bg-gray-50 flex items-center justify-center p-6">
        <p className="text-sm text-gray-500">Loading saved analysis…</p>
      </div>
    );
  }

  if (!aiData && !localRejectedReason) {
    return (
      <div className="min-h-screen bg-gray-50 flex flex-col items-center justify-center p-6">
        <XCircle className="h-16 w-16 text-red-400 mb-4" />
        <h1 className="text-xl mb-2">No estimate available</h1>
        <p className="text-gray-500 text-sm text-center mb-6">
          Submit a recording to get a repair estimate for this claim.
        </p>
        <Button onClick={() => navigate("/app/new-claim")}>
          Start New Claim
        </Button>
      </div>
    );
  }

  // All values are derived from the AI analysis — no hardcoded fallbacks
  const isNoDamage = Boolean(
    aiData?.isNoDamage ||
      (aiData?.detections?.length === 0 &&
        aiData?.rejectionReason === "No repairable damage was confirmed in the evidence"),
  );
  const screenReplayFlag = Boolean(aiData?.screenRecordingCheck?.flagged);
  const outcome = aiData?.outcome || (localRejectedReason ? "FORENSIC_REJECTION" : isNoDamage ? "NO_DAMAGE_DETECTED" : screenReplayFlag ? "REVIEW_REQUIRED" : "DAMAGE_DETECTED");
  const isRejected = outcome === "FORENSIC_REJECTION" || Boolean(localRejectedReason || (aiData?.isRejected && !isNoDamage));
  const isReviewRequired = outcome === "REVIEW_REQUIRED" || screenReplayFlag;
  const registrationIssue = (localRejectedReason || aiData?.rejectionReason) === "Policy failed";
  const rejectionText = registrationIssue
    ? "Check your vehicle registration and policy details, then try again."
    : "We couldn’t verify this recording. Please record the damage again.";
  if (isRejected) {
    return (
      <div className="min-h-screen bg-gray-50 flex flex-col">
        <div className="bg-gradient-to-r from-red-600 to-red-700 text-white p-6 rounded-b-3xl">
          <div className="flex items-center gap-3">
            <ShieldAlert className="h-12 w-12" />
            <div>
              <h1 className="text-2xl">Evidence needs attention</h1>
              <p className="text-white/70 text-sm">ID: {claimId}</p>
            </div>
          </div>
        </div>

        <div className="flex-1 p-6 flex flex-col justify-center">
          <Card className="bg-red-50 border-red-300 shadow-sm">
            <CardContent className="p-6 text-center">
              <XCircle className="h-16 w-16 text-red-600 mx-auto mb-4" />
              <h2 className="text-xl font-semibold text-red-900 mb-2">
                We could not approve this claim
              </h2>
              <p className="text-sm text-red-800">
                {rejectionText}
              </p>
              <p className="text-sm text-gray-600 mt-4">
                If you believe this decision is incorrect, please record the evidence again or contact customer service.
              </p>
            </CardContent>
          </Card>
        </div>

        <div className="p-4 bg-white border-t space-y-3">
          <Button
            className="w-full bg-blue-600 hover:bg-blue-700"
            onClick={() => {
              delete (window as any).currentClaimVideoFile;
              delete (window as any).currentClaimThumbnail;
              navigate("/app/video-recording");
            }}
          >
            Record Evidence Again
          </Button>
          <Button asChild variant="outline" className="w-full">
            <a href="tel:18001234567">
              <Phone className="mr-2 h-4 w-4" />
              Call customer service
            </a>
          </Button>
          <Button
            variant="outline"
            className="w-full"
            onClick={() => navigate("/app/dashboard")}
          >
            <Home className="mr-2 h-4 w-4" />
            Go back to homepage
          </Button>
        </div>
      </div>
    );
  }

  const totalCost = isRejected || isNoDamage ? 0 : aiData.estimatedCost;
  const costBreakdown = aiData.costBreakdown;
  const vehicleDetails = aiData.vehicleDetails;
  const registeredModel = vehicleDetails?.model || vehicleDetails?.maker_model;
  const summary = isNoDamage
    ? "No repairable damage was visible in the recording."
    : "Review the damage found in your recording.";
  const headerGradient = isReviewRequired ? "from-orange-500 to-amber-600" : "from-blue-600 to-blue-700";

  return (
    <div className="min-h-screen bg-gray-50 pb-24">
      <div
        className={`bg-gradient-to-r ${headerGradient} text-white p-6 rounded-b-3xl`}
      >
        <div className="flex items-center gap-3 mb-4">
          {isReviewRequired ? (
            <ShieldAlert className="h-12 w-12" />
          ) : (
            <CheckCircle className="h-12 w-12" />
          )}
          <div>
            <h1 className="text-2xl">
              {isNoDamage ? "No damage found" : isReviewRequired ? "Review required" : "Damage assessment"}
            </h1>
            <p className="text-white/70 text-sm">ID: {claimId}</p>
          </div>
        </div>

        <Card className="bg-white/10 border-white/20">
          <CardContent className="p-4">
            <div className="flex justify-between items-center">
              <div>
                <p className="text-white/70 text-sm">Estimated repair cost</p>
                <p className="text-3xl">₹{totalCost.toLocaleString()}</p>
              </div>
              {isReviewRequired && <Badge className="bg-orange-100 text-orange-700">Review required</Badge>}
            </div>
          </CardContent>
        </Card>
      </div>

      <div className="p-4 space-y-4">
        {aiData.testMode && (
          <Card className="border-amber-400 bg-amber-50">
            <CardContent className="p-4">
              <div className="flex items-start gap-3">
                <ShieldAlert className="h-5 w-5 text-amber-700 mt-0.5 shrink-0" />
                <p className="text-sm font-medium text-amber-900">
                  TEST MODE: Evidence checks were skipped. This result is for development testing.
                </p>
              </div>
            </CardContent>
          </Card>
        )}
        {isReviewRequired && (
          <Card className="border-orange-200 bg-orange-50">
            <CardContent className="p-4 text-sm text-orange-900">
              Your recording needs a manual review before you can choose a settlement option.
            </CardContent>
          </Card>
        )}

        {/* Damage Assessment */}
        <Card>
          <CardContent className="p-4">
            <h3 className="mb-2">Damage Assessment</h3>
            <p className="text-sm text-gray-600 mb-3">{summary}</p>
            <Button
              variant="outline"
              className="w-full"
              onClick={() => navigate(`/app/damage/${claimId}`)}
            >
              <Eye className="mr-2 h-4 w-4" />
              View Detailed Analysis
            </Button>
          </CardContent>
        </Card>

        {vehicleDetails && (
          <Card>
            <CardContent className="p-4">
              <h3 className="mb-1">Vehicle details</h3>
              <p className="text-sm text-gray-600">
                {vehicleLookupMessages[vehicleDetails.lookup_status]}
              </p>
              {vehicleDetails.needs_review && (
                <p className="mt-2 text-sm text-amber-800">
                  Please confirm the vehicle details. This estimate uses general repair prices.
                </p>
              )}
              <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
                {[
                  ["Registration", vehicleDetails.registration],
                  ["Manufacturer", vehicleDetails.maker],
                  ["Registered model", registeredModel],
                  ["Claim model", !registeredModel || vehicleDetails.needs_review ? vehicleDetails.claim_model : undefined],
                  ["Fuel", vehicleDetails.fuel_type],
                  ["Body type", vehicleDetails.body_type],
                  ["Vehicle class", vehicleDetails.vehicle_class],
                  ["Build date", vehicleDetails.manufacturing_month_year],
                  ["RC status", vehicleDetails.rc_status],
                ].filter(([, value]) => value).map(([label, value]) => (
                  <div key={label} className="min-w-0">
                    <dt className="text-xs text-gray-500">{label}</dt>
                    <dd className="break-words font-medium text-gray-900">{value}</dd>
                  </div>
                ))}
              </dl>
            </CardContent>
          </Card>
        )}

        {/* Cost Breakdown — all values from cost estimator */}
        {costBreakdown && (
          <Card>
            <CardContent className="p-4">
              <h3 className="mb-3">Cost Breakdown</h3>
              <div className="space-y-2 text-sm">
                {/* Per-item breakdown */}
                {costBreakdown.items.map((item, idx) => (
                  <div key={idx} className="flex justify-between">
                    <span className="text-gray-600">
                      {item.label.charAt(0).toUpperCase() + item.label.slice(1)}{" "}
                      <span className="text-xs text-gray-400">
                        ({item.severity})
                      </span>
                    </span>
                    <span>₹{item.finalPartsCost.toLocaleString()}</span>
                  </div>
                ))}

                <div className="border-t pt-2 mt-2" />

                <div className="flex justify-between">
                  <span className="text-gray-600">Parts & Materials</span>
                  <span>₹{costBreakdown.partsCost.toLocaleString()}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-600">Labor & Bodywork</span>
                  <span>₹{costBreakdown.laborCost.toLocaleString()}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-gray-600">GST (18%)</span>
                  <span>₹{costBreakdown.gst.toLocaleString()}</span>
                </div>
                <div className="border-t pt-2 flex justify-between font-medium">
                  <span>Total</span>
                  <span className="text-blue-600">
                    ₹{costBreakdown.totalCost.toLocaleString()}
                  </span>
                </div>
              </div>
            </CardContent>
          </Card>
        )}

        <div className="flex gap-3">
          <Button
            variant="outline"
            className="flex-1"
            onClick={() => navigate("/app/dashboard")}
          >
            <Home className="mr-2 h-4 w-4" />
            Home
          </Button>
          {!aiData.testMode && !isReviewRequired && !isRejected && !isNoDamage && (
            <Button
              className="flex-1"
              onClick={() => navigate(`/app/settlement/${claimId}`)}
            >
              Choose Settlement <ArrowRight className="ml-2 h-4 w-4" />
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
