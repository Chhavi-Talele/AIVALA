import { useEffect, useState } from "react";
import type { HFAnalysisResult } from "./huggingFaceService";
import {
  parseStoredAnalysis,
  readStoredAnalysis,
  readStoredAnalysisAsync,
} from "./securityBackendService";

export function useStoredAnalysis(claimId?: string): {
  analysis: HFAnalysisResult | null;
  loaded: boolean;
} {
  const [analysis, setAnalysis] = useState<HFAnalysisResult | null>(() =>
    parseStoredAnalysis(readStoredAnalysis(claimId)),
  );
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    let active = true;
    setAnalysis(parseStoredAnalysis(readStoredAnalysis(claimId)));
    setLoaded(!claimId);
    if (!claimId) return () => {
      active = false;
    };

    void readStoredAnalysisAsync(claimId)
      .then((savedAnalysis) => {
        if (active) setAnalysis(savedAnalysis);
      })
      .finally(() => {
        if (active) setLoaded(true);
      });

    return () => {
      active = false;
    };
  }, [claimId]);

  return { analysis, loaded };
}
