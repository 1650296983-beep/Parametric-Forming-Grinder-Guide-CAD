import { useCallback, useEffect, useRef, useState } from "react";
import { ApiHttpError, api, resetApiBaseUrl } from "./api";
import type {
  DesignInput,
  GenerationProgress,
  ValidationResult,
} from "./types";

const POLL_INTERVAL_MS = 600;
const POLL_RETRY_DELAYS_MS = [600, 1200, 2400] as const;
const LIVE_DEBOUNCE_MS = 400;

const snapshot = (design: DesignInput): DesignInput =>
  JSON.parse(JSON.stringify(design));

export const designFingerprint = (design: DesignInput): string =>
  JSON.stringify(
    Object.keys(design)
      .sort()
      .map((key) => [key, design[key as keyof DesignInput]]),
  );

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

  const epoch = useRef(0);
  const liveEpoch = useRef(0);
  const request = useRef<AbortController | null>(null);
  const liveRequest = useRef<AbortController | null>(null);
  const liveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const submitting = useRef(false);
  const reviewedKey = useRef<string | null>(null);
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
      request.current?.abort();
      request.current = null;
      submitting.current = false;
      reviewedKey.current = null;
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
      request.current?.abort();
      liveRequest.current?.abort();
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

      // Instant snapshot reuse when Step-1 live preview already validated this exact input.
      if (
        liveKey.current === key &&
        livePreviewRef.current &&
        livePreviewRef.current.scene != null
      ) {
        abortLive(false);
        const cached = livePreviewRef.current;
        setError(null);
        reviewedKey.current = key;
        setValidation(cached);
        setReviewed(input);
        setStep(2);
        return;
      }

      abortLive(false);
      submitting.current = true;
      const version = epoch.current;
      const controller = new AbortController();
      request.current = controller;
      setError(null);
      setValidating(true);
      try {
        const result = await api.validate(input, {
          includeScene: true,
          signal: controller.signal,
        });
        if (version !== epoch.current) return;
        connection.current(true);
        reviewedKey.current = key;
        liveKey.current = key;
        livePreviewRef.current = result;
        setLivePreview(result);
        setLiveError(null);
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

  const generate = useCallback(
    async (current: DesignInput) => {
      if (submitting.current || !reviewed || !validation) return;
      if (reviewedKey.current !== designFingerprint(current)) {
        setError("当前参数与已确认的计算快照不一致，请重新确认计算后再生成。");
        setStep(1);
        return;
      }
      abortLive(false);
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
        const job = await api.startJob(snapshot(reviewed), controller.signal);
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
    validate,
    validateLive,
    clearLivePreview,
    generate,
    cancelJob,
    invalidate,
    invalidateReview,
    reconnect,
  };
}
