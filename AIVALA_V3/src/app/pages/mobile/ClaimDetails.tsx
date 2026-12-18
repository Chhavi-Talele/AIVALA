import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { Button } from "@/app/components/ui/button";
import { Input } from "@/app/components/ui/input";
import { Label } from "@/app/components/ui/label";
import { Textarea } from "@/app/components/ui/textarea";
import { Card, CardContent } from "@/app/components/ui/card";
import {
  ArrowLeft,
  Calendar,
  Car,
  Check,
  CheckCircle2,
  Loader2,
  MapPin,
  User,
} from "lucide-react";
import { toast } from "sonner";
import { offlineStorage } from "@/app/utils/offlineStorage";
import { accountStorageKey, readAccountJson, writeAccountJson } from "@/app/utils/accountStorage";
import {
  CAR_MODEL_PRICE_AS_OF,
  CAR_MODEL_PRICE_CITY,
  CAR_MODELS,
} from "@/app/data/carModels";

export default function ClaimDetails() {
  const navigate = useNavigate();
  const [isStartingAnalysis, setIsStartingAnalysis] = useState(false);
  const [isVehiclePickerOpen, setIsVehiclePickerOpen] = useState(false);
  const [vehicleQuery, setVehicleQuery] = useState("");
  const vehiclePickerRef = useRef<HTMLDivElement>(null);
  const vehicleInputRef = useRef<HTMLInputElement>(null);
  const now = new Date();
  const defaultDateTime = new Date(now.getTime() - now.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);

  const [formData, setFormData] = useState({
    policyholderName: "",
    vehicle: "",
    vehicleModelId: "",
    vehicleModelYear: "",
    vehicleVariant: "",
    damageTypes: [] as string[],
    damageLocation: "",
    damagedPartsCount: 1,
    damageExtent: "localized",
    date: defaultDateTime,
    location: "",
    description: "",
  });
  const hydrated = useRef(false);
  const draftIdKey = accountStorageKey("current_claim_draft_id");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const draftId = localStorage.getItem(draftIdKey);
      const draft = draftId ? await offlineStorage.getClaimAsync(draftId) : null;
      if (cancelled) return;
      const data = (draft?.claimData || {}) as Record<string, any>;
      const userRaw = localStorage.getItem("user");
      let storedName = "";
      try {
        storedName = userRaw ? JSON.parse(userRaw)?.name || "" : "";
      } catch {
        // Safe ignore
      }
      setFormData((prev) => ({
        ...prev,
        policyholderName: String(
          (draft as any)?.policyholderName ||
          data.policyholderName ||
          storedName ||
          prev.policyholderName ||
          "Rahul Sharma",
        ),
        vehicle: String(
          (draft as any)?.vehicle ||
          data.vehicleInfo ||
          prev.vehicle ||
          "MH12AB1234",
        ),
        vehicleModelId: String(
          data.vehicleModelId ||
          CAR_MODELS.find((model) => `${model.brand} ${model.model}` === data.vehicleModel)?.id ||
          prev.vehicleModelId,
        ),
        vehicleModelYear: String(data.vehicleModelYear || prev.vehicleModelYear || ""),
        vehicleVariant: String(data.vehicleVariant || prev.vehicleVariant || ""),
        damageTypes: Array.isArray((draft as any)?.damageTypes)
          ? (draft as any).damageTypes
          : Array.isArray(data.damageTypes) ? data.damageTypes : [],
        damageLocation: String((draft as any)?.damageContext?.location || data.damageContext?.location || ""),
        damagedPartsCount: Number((draft as any)?.damageContext?.partsCount || data.damageContext?.partsCount || 1),
        damageExtent: String((draft as any)?.damageContext?.extent || data.damageContext?.extent || "localized"),
        date: String((draft as any)?.date || data.date || prev.date),
        location: String((draft as any)?.location || data.location || ""),
        description: String((draft as any)?.description || data.description || ""),
      }));
      hydrated.current = true;
    })();
    return () => { cancelled = true; };
  }, [draftIdKey]);

  const selectedCarModel = CAR_MODELS.find((model) => model.id === formData.vehicleModelId);
  const modelTerms = vehicleQuery.toLowerCase().match(/[a-z0-9]+/g) ?? [];
  const matchingCarModels = CAR_MODELS.filter(({ brand, model }) =>
    modelTerms.every((term) => `${brand} ${model}`.toLowerCase().includes(term)),
  );

  useEffect(() => {
    if (!isVehiclePickerOpen) return;
    const closeOnOutsidePress = (event: PointerEvent) => {
      if (event.target instanceof Node && !vehiclePickerRef.current?.contains(event.target)) {
        setIsVehiclePickerOpen(false);
      }
    };
    document.addEventListener("pointerdown", closeOnOutsidePress);
    return () => document.removeEventListener("pointerdown", closeOnOutsidePress);
  }, [isVehiclePickerOpen]);

  const selectCarModel = (modelId: string) => {
    setFormData((previous) => ({ ...previous, vehicleModelId: modelId }));
    setVehicleQuery("");
    setIsVehiclePickerOpen(false);
    vehicleInputRef.current?.blur();
  };

  useEffect(() => {
    if (!hydrated.current) return;
    const draftId = localStorage.getItem(draftIdKey);
    if (!draftId) return;
    void offlineStorage.updateClaim(draftId, {
      policyholderName: formData.policyholderName,
      vehicle: formData.vehicle,
      vehicleModelId: formData.vehicleModelId,
      vehicleModel: selectedCarModel ? `${selectedCarModel.brand} ${selectedCarModel.model}` : "",
      vehicleModelYear: formData.vehicleModelYear,
      vehicleVariant: formData.vehicleVariant,
      vehicleOnRoadPrice: selectedCarModel?.mumbaiOnRoadPrice ?? null,
      vehiclePriceCity: CAR_MODEL_PRICE_CITY,
      vehiclePriceAsOf: CAR_MODEL_PRICE_AS_OF,
      damageTypes: formData.damageTypes,
      damageContext: {
        location: formData.damageLocation,
        partsCount: formData.damagedPartsCount,
        extent: formData.damageExtent,
        damageTypes: formData.damageTypes,
      },
      date: formData.date.replace("T", " "),
      location: formData.location,
      description: formData.description,
      claimData: {
        policyholderName: formData.policyholderName,
        vehicleInfo: formData.vehicle,
        vehicleModelId: formData.vehicleModelId,
        vehicleModel: selectedCarModel ? `${selectedCarModel.brand} ${selectedCarModel.model}` : "",
        vehicleModelYear: formData.vehicleModelYear,
        vehicleVariant: formData.vehicleVariant,
        vehicleOnRoadPrice: selectedCarModel?.mumbaiOnRoadPrice ?? null,
        vehiclePriceCity: CAR_MODEL_PRICE_CITY,
        vehiclePriceAsOf: CAR_MODEL_PRICE_AS_OF,
        damageTypes: formData.damageTypes,
        damageContext: {
          location: formData.damageLocation,
          partsCount: formData.damagedPartsCount,
          extent: formData.damageExtent,
        },
        date: formData.date,
        location: formData.location,
        description: formData.description,
      },
    });
  }, [formData, draftIdKey]);

  const handleSubmitAnalysis = async () => {
    if (isStartingAnalysis) return;

    if (!formData.vehicle.trim() || !formData.date || !formData.location.trim()) {
      toast.error("Enter the vehicle registration, incident date and incident location.");
      return;
    }
    const vehicleModelYear = Number(formData.vehicleModelYear);
    if (formData.vehicleModelYear && (!Number.isInteger(vehicleModelYear) || vehicleModelYear < 1980 || vehicleModelYear > now.getFullYear())) {
      toast.error(`Enter a valid vehicle model year from 1980 to ${now.getFullYear()}.`);
      return;
    }
    if (new Date(formData.date).getTime() > Date.now()) {
      toast.error("Incident date and time cannot be in the future.");
      return;
    }

    setIsStartingAnalysis(true);
    try {
      const draftId = localStorage.getItem(draftIdKey);
      const draftClaim = draftId
        ? await offlineStorage.getClaimAsync(draftId)
        : null;
      const videoFile: Blob | File | undefined =
        draftClaim?.videoBlob instanceof Blob
          ? draftClaim.videoBlob
          : draftId
            ? undefined
            : (window as any).currentClaimVideoFile;
      if (!videoFile) {
        toast.error("Saved evidence was not found. Please record the video again.");
        navigate("/app/video-recording");
        return;
      }

      const claimId = draftId || `CLM-${Date.now()}`;
      const thumbnail =
        (window as any).currentClaimThumbnail ||
        localStorage.getItem(accountStorageKey("claimCapture")) ||
        "";

      const vehicleModel = selectedCarModel ? `${selectedCarModel.brand} ${selectedCarModel.model}` : "";
      const formattedDamageType = formData.damageTypes.join(", ");
      const damageContext = {
        location: formData.damageLocation,
        partsCount: Math.min(12, Math.max(1, Number(formData.damagedPartsCount))),
        extent: formData.damageExtent,
        damageTypes: formData.damageTypes,
        reportedDamageType: formattedDamageType,
      };

      const newClaim = {
        id: claimId,
        type: "auto",
        status: "pending_upload",
        policyholderName: formData.policyholderName,
        vehicle: formData.vehicle,
        vehicleModelId: selectedCarModel?.id || "",
        vehicleModel,
        vehicleModelYear: formData.vehicleModelYear,
        vehicleVariant: formData.vehicleVariant,
        vehicleOnRoadPrice: selectedCarModel?.mumbaiOnRoadPrice ?? null,
        vehiclePriceCity: CAR_MODEL_PRICE_CITY,
        vehiclePriceAsOf: CAR_MODEL_PRICE_AS_OF,
        damageType: formattedDamageType,
        damageTypes: formData.damageTypes,
        damageContext,
        date: formData.date.replace("T", " "),
        location: formData.location,
        description: formData.description,
        image: thumbnail,
        createdAt: new Date().toISOString(),
        lastModified: new Date().toISOString(),
        submittedAt: new Date().toISOString(),
        videoBlob: videoFile,
        videoFileName:
          videoFile instanceof File ? videoFile.name : draftClaim?.videoFileName,
        videoMimeType: videoFile.type || draftClaim?.videoMimeType,
        claimData: {
          policyholderName: formData.policyholderName,
          description: formData.description,
          location: formData.location,
          vehicleInfo: formData.vehicle,
          vehicleModelId: selectedCarModel?.id || "",
          vehicleModel,
          vehicleModelYear: formData.vehicleModelYear,
          vehicleVariant: formData.vehicleVariant,
          vehicleOnRoadPrice: selectedCarModel?.mumbaiOnRoadPrice ?? null,
          vehiclePriceCity: CAR_MODEL_PRICE_CITY,
          vehiclePriceAsOf: CAR_MODEL_PRICE_AS_OF,
          damageType: formattedDamageType,
          damageTypes: formData.damageTypes,
          damageContext,
        },
        size: videoFile.size,
      };

      // The processing screen owns an immediate online submission. Only place
      // the claim in the background queue when the device is actually offline.
      const saved = await offlineStorage.saveClaim(newClaim as any, !navigator.onLine);
      if (!saved) {
        toast.error("Unable to save incident details. Check available storage and try again.");
        return;
      }

      const { videoBlob: _videoBlob, ...claimMetadata } = newClaim;
      try {
        const existingClaims = readAccountJson<any[]>("claims", []);
        const deduplicatedClaims = existingClaims.filter(
          (claim: any) => claim.id !== claimId,
        );
        deduplicatedClaims.unshift(claimMetadata);
        if (deduplicatedClaims.length > 20) deduplicatedClaims.length = 20;
        writeAccountJson("claims", deduplicatedClaims);
      } catch (quotaErr) {
        console.warn("LocalStorage claims list full, continuing:", quotaErr);
      }

      try {
        writeAccountJson(`claim_meta_${claimId}`, claimMetadata);
      } catch (metaErr) {
        console.warn("LocalStorage claim_meta full, continuing:", metaErr);
      }

      try {
        localStorage.removeItem(draftIdKey);
        localStorage.removeItem(accountStorageKey("pending_claim_draft"));
        localStorage.removeItem(accountStorageKey("claimCapture"));
      } catch {
        // Safe ignore
      }

      if (!navigator.onLine) {
        toast.success("Claim saved offline. It will submit when service returns.");
        navigate("/app/dashboard");
        return;
      }

      toast.success("Claim details saved.");
      navigate(`/app/processing/${claimId}`);
    } catch (error) {
      console.error("Unable to start claim analysis:", error);
      toast.error("We couldn’t submit the claim. Your recording is saved for retry.");
    } finally {
      setIsStartingAnalysis(false);
    }
  };

  return (
    <div className="min-h-screen bg-gray-50 pb-24">
      {/* Top Header */}
      <div className="bg-white border-b px-4 py-3 flex items-center gap-3 sticky top-0 z-20 shadow-xs">
        <Button
          variant="ghost"
          size="icon"
          aria-label="Back to video recording"
          onClick={() => navigate("/app/video-recording")}
        >
          <ArrowLeft className="h-5 w-5" />
        </Button>
        <div className="min-w-0">
          <h1 className="text-lg font-semibold text-gray-900">Incident Details</h1>
          <p className="text-xs text-gray-500">Add the details of your incident.</p>
        </div>
      </div>

      <div className="p-4 space-y-4 max-w-lg mx-auto">
        {/* Vehicle and Incident Info Card */}
        <Card className="border-gray-200/80 shadow-xs">
          <CardContent className="p-4 space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5 min-w-0">
                <Label htmlFor="policyholder-name" className="flex items-center gap-1.5 text-xs font-semibold text-gray-700">
                  <User className="h-4 w-4 text-blue-600" />
                  Policyholder Name
                </Label>
                <Input
                  id="policyholder-name"
                  placeholder="e.g. Rahul Sharma"
                  value={formData.policyholderName}
                  className="bg-white text-xs"
                  onChange={(event) =>
                    setFormData({ ...formData, policyholderName: event.target.value })
                  }
                />
              </div>

              <div className="space-y-1.5 min-w-0">
                <Label htmlFor="vehicle" className="flex items-center gap-1.5 text-xs font-semibold text-gray-700">
                  <Car className="h-4 w-4 text-blue-600" />
                  Vehicle Registration
                </Label>
                <Input
                  id="vehicle"
                  placeholder="e.g. MH12AB1234"
                  value={formData.vehicle}
                  className="bg-white text-xs"
                  onChange={(event) =>
                    setFormData({ ...formData, vehicle: event.target.value })
                  }
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5 min-w-0">
                <Label htmlFor="incident-date" className="flex items-center gap-2 text-xs font-semibold text-gray-700">
                  <Calendar className="h-4 w-4 text-blue-600" />
                  Date & Time
                </Label>
                <Input
                  id="incident-date"
                  type="datetime-local"
                  max={defaultDateTime}
                  value={formData.date}
                  className="min-w-0 w-full bg-white text-xs"
                  onChange={(event) =>
                    setFormData({ ...formData, date: event.target.value })
                  }
                />
              </div>
              <div className="space-y-1.5 min-w-0">
                <Label htmlFor="incident-location" className="flex items-center gap-2 text-xs font-semibold text-gray-700">
                  <MapPin className="h-4 w-4 text-red-600" />
                  Incident City / Area
                </Label>
                <Input
                  id="incident-location"
                  value={formData.location}
                  className="min-w-0 w-full bg-white text-xs"
                  onChange={(event) =>
                    setFormData({ ...formData, location: event.target.value })
                  }
                />
              </div>
            </div>

            <details className="border-t border-gray-100 pt-3">
              <summary className="cursor-pointer text-sm font-medium text-gray-700">Add vehicle details (optional)</summary>
              <div className="mt-3 space-y-1.5">
                <Label htmlFor="vehicle-model" className="flex items-center gap-1.5 text-xs font-semibold text-gray-700">
                  <Car className="h-4 w-4 text-blue-600" />
                  Car Make &amp; Model
                </Label>
                <div ref={vehiclePickerRef}>
                  <input
                    ref={vehicleInputRef}
                    id="vehicle-model"
                    type="search"
                    autoComplete="off"
                    autoCapitalize="off"
                    placeholder="Enter car make or model"
                    aria-controls={isVehiclePickerOpen ? "vehicle-model-matches" : undefined}
                    className="h-10 w-full rounded-md border border-gray-300 bg-white px-3 text-base focus-visible:outline-2 focus-visible:outline-blue-600"
                    value={selectedCarModel ? `${selectedCarModel.brand} ${selectedCarModel.model}` : vehicleQuery}
                    onFocus={(event) => {
                      setIsVehiclePickerOpen(true);
                      if (selectedCarModel) event.currentTarget.select();
                    }}
                    onClick={() => setIsVehiclePickerOpen(true)}
                    onChange={(event) => {
                      setVehicleQuery(event.currentTarget.value);
                      setFormData((previous) => previous.vehicleModelId ? { ...previous, vehicleModelId: "" } : previous);
                      setIsVehiclePickerOpen(true);
                    }}
                    onKeyDown={(event) => {
                      if (event.key === "Escape") setIsVehiclePickerOpen(false);
                      if (event.key === "Enter" && isVehiclePickerOpen && !event.nativeEvent.isComposing && vehicleQuery.trim() && matchingCarModels[0]) {
                        event.preventDefault();
                        selectCarModel(matchingCarModels[0].id);
                      }
                    }}
                  />
                  {isVehiclePickerOpen && (
                    <ul id="vehicle-model-matches" aria-label="Matching car models" className="mt-1 max-h-48 touch-pan-y overflow-y-auto overscroll-contain rounded-md border bg-white">
                      {matchingCarModels.length === 0 && (
                        <li className="px-3 py-3 text-sm text-gray-500">No matching car models.</li>
                      )}
                      {matchingCarModels.map((model) => (
                        <li key={model.id}>
                          <button
                            type="button"
                            className="flex min-h-11 w-full items-center justify-between px-3 py-2 text-left text-sm hover:bg-gray-100 focus-visible:bg-gray-100"
                            onClick={() => selectCarModel(model.id)}
                          >
                            {model.brand} {model.model}
                            {model.id === formData.vehicleModelId && <Check aria-hidden="true" className="h-4 w-4 shrink-0" />}
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div className="grid grid-cols-2 gap-2 pt-1">
                  <div className="space-y-1">
                    <Label htmlFor="vehicle-model-year" className="text-[11px] font-semibold text-gray-700">
                      Model year (optional)
                    </Label>
                    <Input
                      id="vehicle-model-year"
                      type="number"
                      inputMode="numeric"
                      min="1980"
                      max={now.getFullYear()}
                      placeholder="e.g. 2023"
                      value={formData.vehicleModelYear}
                      className="h-9 bg-white text-xs"
                      onChange={(event) => setFormData({ ...formData, vehicleModelYear: event.target.value })}
                    />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="vehicle-variant" className="text-[11px] font-semibold text-gray-700">
                      Trim / variant (optional)
                    </Label>
                    <Input
                      id="vehicle-variant"
                      placeholder="e.g. SX(O), VXi"
                      value={formData.vehicleVariant}
                      className="h-9 bg-white text-xs"
                      onChange={(event) => setFormData({ ...formData, vehicleVariant: event.target.value })}
                    />
                  </div>
                </div>
              </div>
            </details>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-4">
            <div className="space-y-1.5">
              <Label htmlFor="description" className="text-xs font-semibold text-gray-700">
                Incident notes (optional)
              </Label>
              <Textarea
                id="description"
                rows={2}
                placeholder="Anything about the incident or damage we should know?"
                value={formData.description}
                className="text-xs bg-white resize-none"
                onChange={(event) =>
                  setFormData({ ...formData, description: event.target.value })
                }
              />
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Sticky Bottom Action Bar */}
      <div className="p-3 bg-white border-t fixed bottom-0 left-0 right-0 sm:left-1/2 sm:-translate-x-1/2 sm:max-w-md z-30 shadow-lg">
        <Button
          type="button"
          className="w-full bg-blue-600 hover:bg-blue-700 h-12 font-semibold text-sm shadow-md cursor-pointer disabled:opacity-50"
          onClick={handleSubmitAnalysis}
          disabled={isStartingAnalysis}
        >
          {isStartingAnalysis ? (
            <>
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              Saving Incident Details...
            </>
          ) : (
            <>
              <CheckCircle2 className="mr-2 h-4 w-4" />
              Submit claim
            </>
          )}
        </Button>
      </div>
    </div>
  );
}
