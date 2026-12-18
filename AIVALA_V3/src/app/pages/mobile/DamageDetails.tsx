import { useNavigate, useParams } from "react-router";
import { Button } from "@/app/components/ui/button";
import { Card, CardContent } from "@/app/components/ui/card";
import { ArrowLeft, Car, XCircle } from "lucide-react";
import { useStoredAnalysis } from "@/app/utils/useStoredAnalysis";

const severityNames: Record<string, string> = {
  minor: "Minor",
  semi_minor: "Mild",
  moderate: "Moderate",
  semi_moderate: "Significant",
  semi_severe: "Very significant",
  severe: "Severe",
};

export default function DamageDetails() {
  const { claimId } = useParams();
  const navigate = useNavigate();

  const { analysis: aiData, loaded: analysisLoaded } = useStoredAnalysis(claimId);

  const damageAreas = aiData?.damageAreas || [];
  const annotatedImage = aiData?.annotated_image;
  const damageTypes = [...new Set(damageAreas.flatMap((area) =>
    area.findings?.map((finding) => finding.damage_type) ?? [],
  ))];
  const evidenceByFrame = new Map(
    aiData?.detection_frames.filter((frame) => frame.frame_id && frame.image).map((frame) => [frame.frame_id, frame.image]),
  );

  return (
    <div className="min-h-screen bg-gray-50 pb-12">
      <div className="bg-white border-b p-4 flex items-center gap-3">
        <Button
          variant="ghost"
          size="icon"
          onClick={() => navigate(`/app/results/${claimId}`)}
        >
          <ArrowLeft className="h-5 w-5" />
        </Button>
        <div>
          <h1 className="text-xl">Damage Analysis</h1>
        </div>
      </div>

      <div className="p-6 space-y-4">
        {!aiData && !analysisLoaded && (
          <Card>
            <CardContent className="p-6 text-center text-sm text-gray-500">
              Loading saved analysis…
            </CardContent>
          </Card>
        )}
        {!aiData && analysisLoaded && (
          <Card className="bg-red-50 border-red-200">
            <CardContent className="p-6 text-center">
              <XCircle className="h-12 w-12 text-red-400 mx-auto mb-3" />
              <h3 className="font-medium mb-2">No Analysis Available</h3>
              <p className="text-sm text-gray-600 mb-4">
                Submit a recording to get a damage assessment.
              </p>
              <Button onClick={() => navigate("/app/new-claim")}>
                Start New Claim
              </Button>
            </CardContent>
          </Card>
        )}

        {damageTypes.length > 0 && (
          <Card>
            <CardContent className="p-4">
              <h2 className="font-semibold">Damage types found</h2>
              <ul className="mt-2 flex flex-wrap gap-2">
                {damageTypes.map((type) => (
                  <li key={type} className="rounded-full bg-blue-50 px-3 py-1 text-sm capitalize text-blue-900">{type}</li>
                ))}
              </ul>
            </CardContent>
          </Card>
        )}

        {/* Annotated image or fallback vehicle icon */}
        {aiData && (
          <Card>
            <CardContent className="p-4">
              <div className="relative w-full h-64 bg-gray-900 rounded-lg flex items-center justify-center overflow-hidden">
                {annotatedImage ? (
                  <img
                    src={annotatedImage}
                    alt="Vehicle damage highlighted in your recording"
                    className="w-full h-full object-contain"
                  />
                ) : (
                  <>
                    <Car className="h-32 w-32 text-gray-600" />
                    {damageAreas.map((area) => (
                      <div
                        key={area.id}
                        className="absolute border-4 border-red-500 rounded"
                        style={{
                          left: `${area.coordinates.x}%`,
                          top: `${area.coordinates.y}%`,
                          width: `${area.coordinates.width}%`,
                          height: `${area.coordinates.height}%`,
                        }}
                      >
                      </div>
                    ))}
                  </>
                )}
              </div>
              <p className="text-xs text-gray-500 mt-2 text-center">
                {annotatedImage
                  ? "Overview from your recording"
                  : damageAreas.length > 0
                    ? "Highlighted damage areas"
                    : "No damage areas detected"}
              </p>
            </CardContent>
          </Card>
        )}

        {/* Damage area cards */}
        {damageAreas.length === 0 && aiData && (
          <Card>
            <CardContent className="p-6 text-center text-gray-500">
              No damage was visible in the recording.
            </CardContent>
          </Card>
        )}

        {damageAreas.map((area) => (
          <Card key={area.id}>
            <CardContent className="p-4">
              <div className="flex justify-between items-start mb-3">
                <div>
                  <h3 className="font-medium capitalize">{area.type}</h3>
                  {!area.findings?.length && severityNames[area.severityLabel] && (
                    <p className="text-xs text-gray-600">{severityNames[area.severityLabel]}</p>
                  )}
                </div>
                <div className="text-right">
                  <p className="font-medium">
                    ₹{area.cost.toLocaleString()}
                  </p>
                  <p className="text-xs text-gray-500">Est. parts cost</p>
                </div>
              </div>

              {!area.findings?.length && area.cropImage && (
                <div className="mb-3 rounded-lg overflow-hidden border border-gray-200 h-28 bg-black">
                  <img
                    src={area.cropImage}
                    alt={area.type}
                    className="w-full h-full object-contain"
                  />
                </div>
              )}

              {!area.findings?.length && area.severityNote && (
                <p className="text-sm leading-relaxed text-gray-700">
                  {area.severityNote.replace(/^Average severity [^.]+\.\s*/i, "")}
                </p>
              )}

              {area.findings?.map((finding) => {
                const still = evidenceByFrame.get(finding.evidence_frame_id);
                const box = finding.bbox;
                const severity = severityNames[finding.severity];
                return (
                  <section key={`${finding.damage_type}-${finding.location || ""}`} className="mt-3 space-y-2 border-t border-gray-100 pt-3">
                    <div>
                      <h4 className="font-medium capitalize">{finding.damage_type}</h4>
                      {(finding.location || severity) && (
                        <p className="text-xs text-gray-600">{[finding.location, severity].filter(Boolean).join(" · ")}</p>
                      )}
                    </div>
                    {finding.observations?.map((observation) => (
                      <p key={observation} className="text-sm leading-relaxed text-gray-700">{observation}</p>
                    ))}
                    {still && (
                      <figure className="relative overflow-hidden rounded-lg bg-gray-900">
                        <img src={still} alt={`${finding.damage_type} on the ${area.type.toLowerCase()}`} className="block w-full" />
                        {box && box.length === 4 && (
                          <div
                            aria-hidden="true"
                            className="pointer-events-none absolute rounded-sm border-2 border-amber-400"
                            style={{
                              left: `${box[0] * 100}%`,
                              top: `${box[1] * 100}%`,
                              width: `${(box[2] - box[0]) * 100}%`,
                              height: `${(box[3] - box[1]) * 100}%`,
                            }}
                          />
                        )}
                      </figure>
                    )}
                  </section>
                );
              })}
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}
