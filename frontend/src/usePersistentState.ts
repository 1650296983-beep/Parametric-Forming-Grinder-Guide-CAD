import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";

const PREFIX = "forming-grinder-cad:";

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return (
    value !== null &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.getPrototypeOf(value) === Object.prototype
  );
}

/**
 * Merge a persisted JSON value with default schema keys so missing or
 * newly added properties inherit defaults and corrupt types fall back safely.
 */
export function mergePersistedValue<T>(parsed: unknown, fallback: T): T {
  if (parsed === undefined || parsed === null) {
    return fallback;
  }
  if (isPlainObject(fallback)) {
    if (!isPlainObject(parsed)) return { ...fallback };
    const result: Record<string, unknown> = { ...fallback };
    for (const [entryKey, entryValue] of Object.entries(parsed)) {
      if (entryValue === undefined) continue;
      if (entryKey in fallback) {
        const defaultValue = fallback[entryKey];
        result[entryKey] =
          defaultValue === null || defaultValue === undefined
            ? entryValue
            : mergePersistedValue(entryValue, defaultValue);
      } else {
        result[entryKey] = entryValue;
      }
    }
    return result as T;
  }
  if (Array.isArray(fallback)) {
    return (Array.isArray(parsed) ? parsed : [...fallback]) as T;
  }
  if (typeof fallback === "number") {
    return (
      typeof parsed === "number" && Number.isFinite(parsed) ? parsed : fallback
    ) as T;
  }
  if (typeof fallback !== typeof parsed) {
    return fallback;
  }
  return parsed as T;
}

function cloneValue<T>(value: T): T {
  if (isPlainObject(value)) return { ...value };
  if (Array.isArray(value)) return [...value] as T;
  return value;
}

function getStorage(): Storage | null {
  try {
    if (typeof window === "undefined" || !window.localStorage) return null;
    return window.localStorage;
  } catch {
    return null;
  }
}

export function readStored<T>(key: string, fallback: T): T {
  try {
    const storage = getStorage();
    if (!storage) return fallback;
    const raw = storage.getItem(PREFIX + key);
    if (raw == null) return fallback;
    return mergePersistedValue(JSON.parse(raw) as unknown, fallback);
  } catch {
    return fallback;
  }
}

export function readStoredString(key: string): string | null {
  try {
    return getStorage()?.getItem(PREFIX + key) ?? null;
  } catch {
    return null;
  }
}

export function writeStoredString(key: string, value: string): void {
  try {
    getStorage()?.setItem(PREFIX + key, value);
  } catch {
    // Storage can be unavailable in a locked-down webview; the UI still works.
  }
}

export function writeStored<T>(key: string, value: T): void {
  try {
    getStorage()?.setItem(PREFIX + key, JSON.stringify(value));
  } catch {
    // Ignore quota or privacy-mode failures; this is a convenience draft.
  }
}

export function removeStored(key: string): void {
  try {
    getStorage()?.removeItem(PREFIX + key);
  } catch {
    // Ignore.
  }
}

export function usePersistentState<T>(
  key: string,
  initial: T,
  options: { delay?: number } = {},
): {
  value: T;
  setValue: Dispatch<SetStateAction<T>>;
  clear: () => void;
  flush: () => void;
  restored: boolean;
} {
  const initialRef = useRef(initial);
  const restoredRef = useRef(false);
  const [value, setRawValue] = useState<T>(() => {
    try {
      const storage = getStorage();
      if (!storage) return cloneValue(initial);
      const raw = storage.getItem(PREFIX + key);
      if (raw == null) return cloneValue(initial);
      const merged = mergePersistedValue(
        JSON.parse(raw) as unknown,
        initialRef.current,
      );
      restoredRef.current =
        JSON.stringify(merged) !== JSON.stringify(initialRef.current);
      return merged;
    } catch {
      return cloneValue(initial);
    }
  });
  const [restored, setRestored] = useState(restoredRef.current);

  const keyRef = useRef(key);
  const latestValueRef = useRef(value);
  const dirtyRef = useRef(false);
  const skipNextWriteRef = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const delay = options.delay ?? 250;

  latestValueRef.current = value;

  const flush = useCallback(() => {
    if (timer.current) {
      clearTimeout(timer.current);
      timer.current = null;
    }
    if (!dirtyRef.current) return;
    dirtyRef.current = false;
    writeStored(keyRef.current, latestValueRef.current);
  }, []);

  // Flush pending edits if key changes before switching to the new key.
  useEffect(() => {
    if (keyRef.current !== key) {
      flush();
      keyRef.current = key;
    }
  }, [key, flush]);

  const setValue: Dispatch<SetStateAction<T>> = useCallback((next) => {
    skipNextWriteRef.current = false;
    dirtyRef.current = true;
    const resolved =
      typeof next === "function"
        ? (next as (prevState: T) => T)(latestValueRef.current)
        : next;
    latestValueRef.current = resolved;
    setRawValue(resolved);
  }, []);

  useEffect(() => {
    if (skipNextWriteRef.current) {
      skipNextWriteRef.current = false;
      return;
    }
    if (!dirtyRef.current) return;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      timer.current = null;
      if (!dirtyRef.current) return;
      dirtyRef.current = false;
      writeStored(keyRef.current, latestValueRef.current);
    }, delay);
    return () => {
      if (timer.current) {
        clearTimeout(timer.current);
        timer.current = null;
      }
    };
  }, [key, value, delay]);

  // Flush any buffered write on unmount and browser/webview teardown.
  useEffect(() => {
    const handleTearDown = () => {
      flush();
    };
    if (typeof window !== "undefined") {
      window.addEventListener("pagehide", handleTearDown);
      window.addEventListener("beforeunload", handleTearDown);
    }
    return () => {
      if (typeof window !== "undefined") {
        window.removeEventListener("pagehide", handleTearDown);
        window.removeEventListener("beforeunload", handleTearDown);
      }
      flush();
    };
  }, [flush]);

  const clear = useCallback(() => {
    if (timer.current) {
      clearTimeout(timer.current);
      timer.current = null;
    }
    dirtyRef.current = false;
    skipNextWriteRef.current = true;
    removeStored(keyRef.current);
    const resetValue = cloneValue(initialRef.current);
    latestValueRef.current = resetValue;
    setRestored(false);
    setRawValue(resetValue);
  }, []);

  return {
    value,
    setValue,
    clear,
    flush,
    restored,
  };
}
