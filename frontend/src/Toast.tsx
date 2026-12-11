import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { AlertTriangle, CheckCircle2, Info, X } from "lucide-react";

export type ToastTone = "success" | "error" | "warning" | "info";

export interface ToastAction {
  label: string;
  onClick: () => void;
}

export interface ToastInput {
  title: string;
  description?: string;
  tone?: ToastTone;
  /** Milliseconds before auto-dismiss. Use 0 to keep it open. */
  duration?: number;
  action?: ToastAction;
}

interface ToastItem extends ToastInput {
  id: number;
  tone: ToastTone;
  closing?: boolean;
}

interface TimerRecord {
  timer: ReturnType<typeof setTimeout> | null;
  remaining: number;
  startedAt: number | null;
  paused: boolean;
}

const TOAST_EXIT_MS = 150;
const MAX_VISIBLE_TOASTS = 4;

interface ToastApi {
  push: (toast: ToastInput) => number;
  dismiss: (id: number) => void;
  success: (title: string, description?: string) => number;
  error: (title: string, description?: string) => number;
  warning: (title: string, description?: string) => number;
  info: (title: string, description?: string) => number;
}

const ToastContext = createContext<ToastApi | null>(null);
const ICONS: Record<ToastTone, typeof Info> = {
  success: CheckCircle2,
  error: AlertTriangle,
  warning: AlertTriangle,
  info: Info,
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextId = useRef(1);
  const timers = useRef(new Map<number, TimerRecord>());
  const exitTimers = useRef(new Map<number, ReturnType<typeof setTimeout>>());

  const clearTimersFor = useCallback((id: number) => {
    const record = timers.current.get(id);
    if (record?.timer) clearTimeout(record.timer);
    timers.current.delete(id);
    const exitTimer = exitTimers.current.get(id);
    if (exitTimer) clearTimeout(exitTimer);
    exitTimers.current.delete(id);
  }, []);

  const removeNow = useCallback(
    (id: number) => {
      clearTimersFor(id);
      setItems((current) => current.filter((item) => item.id !== id));
    },
    [clearTimersFor],
  );

  const dismiss = useCallback(
    (id: number) => {
      const record = timers.current.get(id);
      if (record?.timer) clearTimeout(record.timer);
      timers.current.delete(id);

      const reducedMotion =
        typeof window !== "undefined" &&
        window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      if (reducedMotion) {
        removeNow(id);
        return;
      }
      if (exitTimers.current.has(id)) return;
      setItems((current) =>
        current.map((item) =>
          item.id === id ? { ...item, closing: true } : item,
        ),
      );
      exitTimers.current.set(
        id,
        setTimeout(() => removeNow(id), TOAST_EXIT_MS),
      );
    },
    [removeNow],
  );

  const scheduleTimer = useCallback(
    (id: number, delayMs: number) => {
      const existing = timers.current.get(id);
      if (existing?.timer) clearTimeout(existing.timer);
      const timer = setTimeout(() => dismiss(id), delayMs);
      timers.current.set(id, {
        timer,
        remaining: delayMs,
        startedAt: Date.now(),
        paused: false,
      });
    },
    [dismiss],
  );

  const pauseTimer = useCallback((id: number) => {
    const record = timers.current.get(id);
    if (!record || record.paused || !record.timer) return;
    clearTimeout(record.timer);
    const elapsed =
      record.startedAt != null ? Math.max(0, Date.now() - record.startedAt) : 0;
    timers.current.set(id, {
      timer: null,
      remaining: Math.max(600, record.remaining - elapsed),
      startedAt: null,
      paused: true,
    });
  }, []);

  const resumeTimer = useCallback(
    (id: number) => {
      const record = timers.current.get(id);
      if (!record || !record.paused || exitTimers.current.has(id)) return;
      scheduleTimer(id, record.remaining);
    },
    [scheduleTimer],
  );

  useEffect(() => {
    return () => {
      timers.current.forEach((record) => {
        if (record.timer) clearTimeout(record.timer);
      });
      timers.current.clear();
      exitTimers.current.forEach((timer) => clearTimeout(timer));
      exitTimers.current.clear();
    };
  }, []);

  const push = useCallback(
    (toast: ToastInput) => {
      const id = nextId.current++;
      const tone = toast.tone ?? "info";
      const item: ToastItem = { ...toast, id, tone };
      setItems((current) => {
        const next = [...current, item];
        if (next.length > MAX_VISIBLE_TOASTS) {
          const evicted = next.slice(0, next.length - MAX_VISIBLE_TOASTS);
          for (const old of evicted) {
            clearTimersFor(old.id);
          }
          return next.slice(-MAX_VISIBLE_TOASTS);
        }
        return next;
      });
      const defaultDuration =
        tone === "error" ? 7000 : toast.action ? 6000 : 4200;
      const duration = toast.duration ?? defaultDuration;
      if (duration > 0) {
        scheduleTimer(id, duration);
      }
      return id;
    },
    [clearTimersFor, scheduleTimer],
  );

  const api = useMemo(
    () => ({
      push,
      dismiss,
      success: (title: string, description?: string) =>
        push({ title, description, tone: "success" }),
      error: (title: string, description?: string) =>
        push({ title, description, tone: "error" }),
      warning: (title: string, description?: string) =>
        push({ title, description, tone: "warning" }),
      info: (title: string, description?: string) =>
        push({ title, description, tone: "info" }),
    }),
    [push, dismiss],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="toast-viewport" aria-label="通知">
        {items.map((item) => {
          const Icon = ICONS[item.tone];
          return (
            <div
              className={`toast toast-${item.tone}`}
              data-closing={item.closing ? "true" : undefined}
              key={item.id}
              role={item.tone === "error" ? "alert" : "status"}
              onMouseEnter={() => pauseTimer(item.id)}
              onMouseLeave={() => resumeTimer(item.id)}
              onFocus={() => pauseTimer(item.id)}
              onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                  resumeTimer(item.id);
                }
              }}
            >
              <Icon className="toast-icon" aria-hidden="true" />
              <div className="toast-copy">
                <strong>{item.title}</strong>
                {item.description && <p>{item.description}</p>}
              </div>
              {item.action && (
                <button
                  type="button"
                  className="toast-action"
                  onClick={() => {
                    item.action?.onClick();
                    dismiss(item.id);
                  }}
                >
                  {item.action.label}
                </button>
              )}
              <button
                type="button"
                className="toast-close"
                aria-label="关闭通知"
                onClick={() => dismiss(item.id)}
              >
                <X size={15} aria-hidden="true" />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const context = useContext(ToastContext);
  if (!context) throw new Error("useToast must be used inside ToastProvider");
  return context;
}
