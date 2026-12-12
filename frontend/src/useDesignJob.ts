import { useCallback, useEffect, useRef, useState } from "react";
import { ApiHttpError, api, resetApiBaseUrl } from "./api";
import { normalizeDimensionOffsets } from "./dimensionEdit";
import type {
  DesignInput,
  DimensionLayoutFileEntry,
  DimensionLayoutUpdateResponse,
  DimensionOffsetOverride,
  GeneratedFile,
  GenerationProgress,
  ValidationResult,
} from "./types";

const POLL_INTERVAL_MS = 600;
const POLL_RETRY_DELAYS_MS = [600, 1200, 2400] as const;
const LIVE_DEBOUNCE_MS = 400;

const snapshot = (design: DesignInput): DesignInput =>
  JSON.parse(JSON.stringify(design));

export const coreDesignFingerprint = (design: DesignInput): string =>
  JSON.stringify(
    Object.keys(design)
      .filter((key) => key !== "dimension_offsets")
      .sort()
      .map((key) => [key, design[key as keyof DesignInput]]),
  );

export const designFingerprint = (design: DesignInput): string => {
  const normalizedOffsets = normalizeDimensionOffsets(design.dimension_offsets);
  const keys = Object.keys(design)
    .filter((key) => key !== "dimension_offsets")
    .sort();
  const entries: Array<[string, unknown]> = keys.map((key) => [
    key,
    design[key as keyof DesignInput],
  ]);
  if (normalizedOffsets.length > 0) {
    entries.push(["dimension_offsets", normalizedOffsets]);
  }
  return JSON.stringify(entries);
};

const isGeneratedFile = (value: unknown): value is GeneratedFile =>
  Boolean(
    value &&
      typeof value === "object" &&
      "url" in value &&
      "name" in value &&
      typeof (value as GeneratedFile).url === "string" &&
      typeof (value as GeneratedFile).name === "string",
  );

const normalizeLayoutFiles = (
  incoming: Record<string, DimensionLayoutFileEntry> | undefined,
  fallback?: Record<string, GeneratedFile>,
): Record<string, GeneratedFile> => {
  if (!incoming) return fallback ?? {};
  const entries = Object.entries(incoming);
  const nonNullEntries = entries.filter(([, value]) => value != null);
  if (nonNullEntries.length === 0) {
    return {};
  }
  const allObjects = nonNullEntries.every(([, value]) => isGeneratedFile(value));
  if (allObjects) {
    const next: Record<string, GeneratedFile> = {};
    for (const [key, value] of nonNullEntries) {
      if (isGeneratedFile(value)) {
        next[key] = value;
      }
    }
    return next;
  }
  // Fallback if backend ever returned string paths: keep existing GeneratedFile entries that remain non-null.
  const merged: Record<string, GeneratedFile> = {};
  for (const [key, value] of nonNullEntries) {
    if (isGeneratedFile(value)) {
      merged[key] = value;
    } else if (fallback?.[key]) {
      merged[key] = fallback[key];
    }
  }
  return merged;
};

const errorMessage = (error: unknown) =>
  error instanceof Error ? error.message : "本地引擎暂时不可用。";

const isTransientPollFailure = (error: unknown): boolean => {
  if (error instanceof TypeError) return true;
  if (error instanceof ApiHttpError) {
    return (
      error.status === 429 ||
      error.status === 502 ||
      error.status === 503 ||
      error.status === 504
    );
  }
  return false;
};

export interface LiveValidateOptions {
  debounceMs?: number;
  includeScene?: boolean;
}

export interface InvalidateOptions {
  keepLivePreview?: boolean;
}

export function useDesignJob(
  onTerminal: () => void,
  onConnectionChange: (online: boolean) => void,
) {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [validation, setValidation] = useState<ValidationResult | null>(null);
  const [reviewed, setReviewed] = useState<DesignInput | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [validating, setValidating] = useState(false);
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [progress, setProgress] = useState<GenerationProgress | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const [pollRetryAttempt, setPollRetryAttempt] = useState(0);
  const [retry, setRetry] = useState(0);

  // Step-1 debounced live parametric preview state (never forces step transitions).
  const [livePreview, setLivePreview] = useState<ValidationResult | null>(null);
  const [liveValidating, setLiveValidating] = useState(false);
  const [liveError, setLiveError] = useState<string | null>(null);

  // Step-2/Step-3 dimension layout synchronization state.
  const [renderedOffsets, setRenderedOffsets] = useState<
    DimensionOffsetOverride[]
  >([]);
  const [layoutSyncing, setLayoutSyncing] = useState(false);
  const [layoutSyncError, setLayoutSyncError] = useState<string | null>(null);

  const epoch = useRef(0);
  const liveEpoch = useRef(0);
  const layoutEpoch = useRef(0);
  const request = useRef<AbortController | null>(null);
  const liveRequest = useRef<AbortController | null>(null);
  const layoutRequest = useRef<AbortController | null>(null);
  const liveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const submitting = useRef(false);
  const reviewedKey = useRef<string | null>(null);
  const reviewedCoreKey = useRef<string | null>(null);
  const reviewedRef = useRef<DesignInput | null>(null);
  reviewedRef.current = reviewed;
  const jobIdRef = useRef<string | null>(null);
  jobIdRef.current = jobId;
  const liveKey = useRef<string | null>(null);
  const livePreviewRef = useRef<ValidationResult | null>(null);
  livePreviewRef.current = livePreview;

  const terminal = useRef(onTerminal);
  terminal.current = onTerminal;
  const connection = useRef(onConnectionChange);
  connection.current = onConnectionChange;

  const abortLive = useCallback((clearData: boolean) => {
    liveEpoch.current += 1;
    if (liveTimer.current) {
      clearTimeout(liveTimer.current);
      liveTimer.current = null;
    }
    liveRequest.current?.abort();
    liveRequest.current = null;
    setLiveValidating(false);
    if (clearData) {
      liveKey.current = null;
      livePreviewRef.current = null;
      setLivePreview(null);
      setLiveError(null);
    }
  }, []);

  const clearLivePreview = useCallback(() => {
    abortLive(true);
  }, [abortLive]);

  const invalidate = useCallback(
    (options?: InvalidateOptions) => {
      epoch.current += 1;
      layoutEpoch.current += 1;
      request.current?.abort();
      request.current = null;
      layoutRequest.current?.abort();
      layoutRequest.current = null;
      submitting.current = false;
      reviewedKey.current = null;
      reviewedCoreKey.current = null;
      setValidation(null);
      setReviewed(null);
      setProgress(null);
      setJobId(null);
      setError(null);
      setConnectionError(null);
      setPollRetryAttempt(0);
      setValidating(false);
      setStarting(false);
      setCancelling(false);
      setRenderedOffsets([]);
      setLayoutSyncing(false);
      setLayoutSyncError(null);
      setStep(1);
      if (!options?.keepLivePreview) {
        abortLive(true);
      }
    },
    [abortLive],
  );

  /**
   * Reset Step 2/3 review & generation state (e.g. when machine or inputs change)
   * while preserving the last live CAD preview until the next debounced update.
   */
  const invalidateReview = useCallback(() => {
    invalidate({ keepLivePreview: true });
  }, [invalidate]);

  useEffect(
    () => () => {
      epoch.current += 1;
      liveEpoch.current += 1;
      layoutEpoch.current += 1;
      request.current?.abort();
      liveRequest.current?.abort();
      layoutRequest.current?.abort();
      if (liveTimer.current) clearTimeout(liveTimer.current);
    },
    [],
  );

  const validateLive = useCallback(
    (design: DesignInput, options: LiveValidateOptions = {}) => {
      const debounceMs = options.debounceMs ?? LIVE_DEBOUNCE_MS;
      const includeScene = options.includeScene ?? true;
      const input = snapshot(design);
      const key = designFingerprint(input);

      // Already have a matching live preview with required scene fidelity.
      if (
        liveKey.current === key &&
        livePreviewRef.current &&
        (!includeScene || livePreviewRef.current.scene != null)
      ) {
        setLiveError(null);
        setLiveValidating(false);
        return;
      }

      abortLive(false);
      const version = liveEpoch.current;
      setLiveError(null);

      const run = async () => {
        if (version !== liveEpoch.current) return;
        const controller = new AbortController();
        liveRequest.current = controller;
        setLiveValidating(true);
        try {
          const result = await api.validate(input, {
            includeScene,
            signal: controller.signal,
          });
          if (version !== liveEpoch.current || controller.signal.aborted) {
            return;
          }
          connection.current(true);
          liveKey.current = key;
          livePreviewRef.current = result;
          setLivePreview(result);
          setLiveError(null);
        } catch (failure) {
          if (version !== liveEpoch.current || controller.signal.aborted) {
            return;
          }
          if (failure instanceof TypeError) {
            connection.current(false);
          }
          setLiveError(errorMessage(failure));
        } finally {
          if (version === liveEpoch.current) {
            setLiveValidating(false);
          }
        }
      };

      if (debounceMs <= 0) {
        void run();
      } else {
        liveTimer.current = setTimeout(() => {
          liveTimer.current = null;
          void run();
        }, debounceMs);
      }
    },
    [abortLive],
  );

  const validate = useCallback(
    async (design: DesignInput) => {
      if (submitting.current) return;
      const input = snapshot(design);
      const key = designFingerprint(input);
      const coreKey = coreDesignFingerprint(input);
      const normalizedOffsets = normalizeDimensionOffsets(
        input.dimension_offsets,
      );

      // Instant snapshot reuse when Step-1 live preview already validated this exact input.
      if (
        liveKey.current === key &&
        livePreviewRef.current &&
        livePreviewRef.current.scene != null
      ) {
        abortLive(false);
        layoutEpoch.current += 1;
        layoutRequest.current?.abort();
        layoutRequest.current = null;
        const cached = livePreviewRef.current;
        setError(null);
        setLayoutSyncing(false);
        setLayoutSyncError(null);
        reviewedKey.current = key;
        reviewedCoreKey.current = coreKey;
        setRenderedOffsets(normalizedOffsets);
        setValidation(cached);
        setReviewed(input);
        setStep(2);
        return;
      }

      abortLive(false);
      layoutEpoch.current += 1;
      layoutRequest.current?.abort();
      layoutRequest.current = null;
      submitting.current = true;
      const version = epoch.current;
      const controller = new AbortController();
      request.current = controller;
      setError(null);
      setLayoutSyncing(false);
      setLayoutSyncError(null);
      setValidating(true);
      try {
        const result = await api.validate(input, {
          includeScene: true,
          signal: controller.signal,
        });
        if (version !== epoch.current) return;
        connection.current(true);
        reviewedKey.current = key;
        reviewedCoreKey.current = coreKey;
        liveKey.current = key;
        livePreviewRef.current = result;
        setLivePreview(result);
        setLiveError(null);
        setRenderedOffsets(normalizedOffsets);
        setValidation(result);
        setReviewed(input);
        setStep(2);
      } catch (failure) {
        if (version === epoch.current && !controller.signal.aborted) {
          if (failure instanceof TypeError) connection.current(false);
          setError(errorMessage(failure));
        }
      } finally {
        if (version === epoch.current) {
          setValidating(false);
          submitting.current = false;
        }
      }
    },
    [abortLive],
  );

  /**
   * Quietly re-validate Step-2 preview after user drags/nudges dimensions so
   * real ezdxf extension lines and leaders refresh in place without resetting step or camera.
   */
  const syncReviewedLayout = useCallback(async (design: DesignInput) => {
    const input = snapshot(design);
    const key = designFingerprint(input);
    const coreKey = coreDesignFingerprint(input);
    if (reviewedCoreKey.current && reviewedCoreKey.current !== coreKey) {
      return;
    }

    layoutEpoch.current += 1;
    layoutRequest.current?.abort();
    const version = epoch.current;
    const layoutVersion = layoutEpoch.current;
    const controller = new AbortController();
    layoutRequest.current = controller;
    setLayoutSyncing(true);
    setLayoutSyncError(null);

    try {
      const result = await api.validate(input, {
        includeScene: true,
        signal: controller.signal,
      });
      if (
        version !== epoch.current ||
        layoutVersion !== layoutEpoch.current ||
        controller.signal.aborted
      ) {
        return;
      }
      connection.current(true);
      const normalizedOffsets = normalizeDimensionOffsets(
        input.dimension_offsets,
      );
      reviewedKey.current = key;
      reviewedCoreKey.current = coreKey;
      liveKey.current = key;
      livePreviewRef.current = result;
      setLivePreview(result);
      setLiveError(null);
      setValidation(result);
      setReviewed(input);
      setRenderedOffsets(normalizedOffsets);
      setLayoutSyncError(null);
    } catch (failure) {
      if (
        version !== epoch.current ||
        layoutVersion !== layoutEpoch.current ||
        controller.signal.aborted
      ) {
        return;
      }
      if (failure instanceof TypeError) connection.current(false);
      setLayoutSyncError(errorMessage(failure));
    } finally {
      if (version === epoch.current && layoutVersion === layoutEpoch.current) {
        setLayoutSyncing(false);
      }
    }
  }, []);

  const generate = useCallback(
    async (current: DesignInput) => {
      if (submitting.current || !reviewed || !validation) return;
      const currentSnapshot = snapshot(current);
      const currentCoreKey = coreDesignFingerprint(currentSnapshot);
      const expectedCoreKey =
        reviewedCoreKey.current ?? coreDesignFingerprint(reviewed);
      if (expectedCoreKey !== currentCoreKey) {
        setError("当前参数与已确认的计算快照不一致，请重新确认计算后再生成。");
        setStep(1);
        return;
      }
      abortLive(false);
      layoutEpoch.current += 1;
      layoutRequest.current?.abort();
      layoutRequest.current = null;
      setLayoutSyncing(false);
      setLayoutSyncError(null);

      // Preserve the latest Step-2 dimension_offsets even if Generate is clicked before debounce finishes.
      reviewedKey.current = designFingerprint(currentSnapshot);
      setReviewed(currentSnapshot);

      submitting.current = true;
      const version = epoch.current;
      const controller = new AbortController();
      request.current = controller;
      setError(null);
      setConnectionError(null);
      setPollRetryAttempt(0);
      setStarting(true);
      setStep(3);
      try {
        const job = await api.startJob(currentSnapshot, controller.signal);
        if (version !== epoch.current) return;
        connection.current(true);
        setJobId(job.task_id);
        terminal.current();
      } catch (failure) {
        if (version === epoch.current && !controller.signal.aborted) {
          if (failure instanceof TypeError) connection.current(false);
          setError(errorMessage(failure));
          setStep(2);
        }
      } finally {
        if (version === epoch.current) {
          setStarting(false);
          submitting.current = false;
        }
      }
    },
    [abortLive, reviewed, validation],
  );

  /**
   * Apply a successful Step-3 POST /api/tasks/{id}/dimension-layout response in place.
   */
  const applyLayoutUpdate = useCallback(
    (response: DimensionLayoutUpdateResponse) => {
      if (!response.task_id || response.task_id !== jobIdRef.current) {
        return;
      }
      const nextOffsets = normalizeDimensionOffsets(response.dimension_offsets);
      setProgress((previous) => {
        if (!previous || previous.task_id !== response.task_id) return previous;
        const nextFiles = normalizeLayoutFiles(
          response.files,
          previous.result?.files,
        );
        return {
          ...previous,
          scene: response.scene ?? previous.scene,
          result: {
            task_id: response.task_id,
            ok: response.ok,
            stderr: previous.result?.stderr ?? "",
            release_allowed: response.release_allowed,
            storage_compacted:
              response.storage_compacted ?? previous.result?.storage_compacted,
            preview: previous.result?.preview ?? null,
            files: nextFiles,
            audit_summary:
              response.audit_summary !== undefined
                ? response.audit_summary
                : previous.result?.audit_summary,
            dwg_export:
              response.dwg_export !== undefined
                ? response.dwg_export
                : previous.result?.dwg_export,
            dimension_offsets: nextOffsets,
          },
        };
      });
      setRenderedOffsets(nextOffsets);
      setReviewed((previous) => {
        if (!previous) return previous;
        const next: DesignInput = { ...previous };
        if (nextOffsets.length > 0) next.dimension_offsets = nextOffsets;
        else delete next.dimension_offsets;
        reviewedKey.current = designFingerprint(next);
        return next;
      });
    },
    [],
  );

  const cancelJob = useCallback(async () => {
    if (!jobId || cancelling) return;
    setCancelling(true);
    try {
      await api.cancelTask(jobId);
      setRetry((value) => value + 1);
    } catch (failure) {
      if (failure instanceof TypeError) connection.current(false);
      setError(errorMessage(failure));
    } finally {
      setCancelling(false);
    }
  }, [jobId, cancelling]);

  const reconnect = useCallback(() => {
    resetApiBaseUrl();
    setConnectionError(null);
    setPollRetryAttempt(0);
    setRetry((value) => value + 1);
  }, []);

  useEffect(() => {
    if (!jobId) return;
    const version = epoch.current;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let active = true;
    let consecutiveTransientErrors = 0;

    const poll = async () => {
      try {
        const result = await api.progress(jobId, controller.signal);
        if (!active || version !== epoch.current || result.task_id !== jobId) {
          return;
        }
        consecutiveTransientErrors = 0;
        connection.current(true);
        setProgress(result);
        setConnectionError(null);
        setPollRetryAttempt(0);
        if (result.status === "running") {
          timer = setTimeout(() => void poll(), POLL_INTERVAL_MS);
        } else {
          if (result.status === "passed") {
            setRenderedOffsets(
              normalizeDimensionOffsets(
                result.result?.dimension_offsets ??
                  reviewedRef.current?.dimension_offsets,
              ),
            );
          }
          setError(
            result.status === "failed" ? result.error || result.message : null,
          );
          terminal.current();
        }
      } catch (failure) {
        if (!active || controller.signal.aborted || version !== epoch.current) {
          return;
        }
        const isNetworkError = failure instanceof TypeError;
        if (
          isTransientPollFailure(failure) &&
          consecutiveTransientErrors < POLL_RETRY_DELAYS_MS.length
        ) {
          const backoffMs = POLL_RETRY_DELAYS_MS[consecutiveTransientErrors];
          consecutiveTransientErrors += 1;
          setPollRetryAttempt(consecutiveTransientErrors);
          timer = setTimeout(() => void poll(), backoffMs);
          return;
        }
        // Only genuine network errors mark the local service as offline;
        // HTTP 4xx/5xx responses prove the server is reachable.
        if (isNetworkError) {
          resetApiBaseUrl();
          connection.current(false);
        }
        setConnectionError(errorMessage(failure));
      }
    };

    void poll();
    return () => {
      active = false;
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [jobId, retry]);

  return {
    step,
    validation,
    reviewed,
    error,
    validating,
    starting,
    cancelling,
    progress,
    jobId,
    connectionError,
    pollRetryAttempt,
    livePreview,
    liveValidating,
    liveError,
    renderedOffsets,
    layoutSyncing,
    layoutSyncError,
    validate,
    validateLive,
    syncReviewedLayout,
    applyLayoutUpdate,
    clearLivePreview,
    generate,
    cancelJob,
    invalidate,
    invalidateReview,
    reconnect,
  };
}
