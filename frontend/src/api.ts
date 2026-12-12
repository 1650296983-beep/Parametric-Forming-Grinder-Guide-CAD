import { invoke } from "@tauri-apps/api/core";
import { expandSymmetricTolerances, normalizeSpec } from "./spec.ts";
import type {
  BulkDeleteResult,
  CancelTaskResult,
  DesignInput,
  DesktopSettings,
  DesktopSettingsUpdate,
  DimensionLayoutUpdateResponse,
  DimensionOffsetOverride,
  EngineStatus,
  GenerationProgress,
  GenerationResult,
  Machine,
  StorageCleanupResult,
  StorageStats,
  TaskDetail,
  TaskHistoryResult,
  UserSession,
  ValidationResult,
} from "./types";

let apiBaseUrlPromise: Promise<string> | null = null;

const isTauri = () =>
  typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

export class ApiHttpError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(message: string, status: number, detail: unknown) {
    super(message);
    this.name = "ApiHttpError";
    this.status = status;
    this.detail = detail;
  }
}

export interface ValidateDesignOptions {
  includeScene?: boolean;
  signal?: AbortSignal;
}

export interface LatestRequestGuard {
  next: () => {
    token: number;
    signal: AbortSignal;
    isCurrent: () => boolean;
  };
  invalidate: () => void;
}

export function createLatestRequestGuard(): LatestRequestGuard {
  let seq = 0;
  let controller: AbortController | null = null;
  return {
    next() {
      controller?.abort();
      seq += 1;
      const token = seq;
      const currentController = new AbortController();
      controller = currentController;
      return {
        token,
        signal: currentController.signal,
        isCurrent: () => token === seq && !currentController.signal.aborted,
      };
    },
    invalidate() {
      seq += 1;
      controller?.abort();
      controller = null;
    },
  };
}

const FIELD_LABELS: Record<string, string> = {
  machine_type: "机台",
  guide_rail_type: "导轨类型",
  wheel_sequence: "砂轮顺序",
  first_wheel_side: "第一砂轮位置",
  finished_spec: "成品规格",
  pre_grinding_spec: "成型磨前规格",
  product_shape_after: "成品形态",
  product_shape_before: "成型磨前形态",
  relief: "侧部避空",
  wheel_radius: "砂轮半径",
  dimension_offsets: "标注偏移",
  autocad_core_console: "AutoCAD 路径",
  storage_mode: "存储模式",
  task_ids: "任务列表",
  relative_path: "文件路径",
};

function translatePydanticMessage(raw: string): string {
  const msg = raw.trim();
  if (!msg) return "";
  if (/^Field required$/i.test(msg)) return "为必填项";
  if (/^Input should be greater than 0$/i.test(msg)) return "必须大于 0";
  if (/^Input should be a valid number/i.test(msg)) return "必须是有效数字";
  if (/^String should have at least 1 character/i.test(msg)) return "不能为空";
  return msg.replace(/^Value error,\s*/i, "");
}

function formatLoc(loc: unknown): string {
  if (!Array.isArray(loc)) return "";
  const ignored = new Set(["body", "query", "path", "design"]);
  const parts = loc
    .map((segment) => String(segment))
    .filter((segment) => !ignored.has(segment) && !/^\d+$/.test(segment));
  const leaf = parts[parts.length - 1];
  if (!leaf) return "";
  return FIELD_LABELS[leaf] ?? leaf;
}

export function formatApiErrorDetail(detail: unknown, status?: number): string {
  if (typeof detail === "string" && detail.trim()) {
    return detail.trim();
  }
  if (Array.isArray(detail)) {
    const messages: string[] = [];
    const seen = new Set<string>();
    for (const item of detail) {
      if (typeof item === "string" && item.trim()) {
        const text = item.trim();
        if (!seen.has(text)) {
          seen.add(text);
          messages.push(text);
        }
        continue;
      }
      if (item && typeof item === "object") {
        const record = item as { loc?: unknown; msg?: unknown };
        const rawMsg =
          typeof record.msg === "string"
            ? translatePydanticMessage(record.msg)
            : "";
        if (!rawMsg) continue;
        const field = formatLoc(record.loc);
        const formatted = field ? `${field}：${rawMsg}` : rawMsg;
        if (!seen.has(formatted)) {
          seen.add(formatted);
          messages.push(formatted);
        }
      }
    }
    if (messages.length > 0) {
      return messages.join("；");
    }
  }
  if (detail && typeof detail === "object") {
    const record = detail as { message?: unknown; error?: unknown };
    if (typeof record.message === "string" && record.message.trim()) {
      return record.message.trim();
    }
    if (typeof record.error === "string" && record.error.trim()) {
      return record.error.trim();
    }
  }
  if (status === 422) return "请求参数校验失败，请检查输入规格与字段。";
  if (status === 404) return "请求的资源不存在或已被删除。";
  if (status === 503) return "本地 CAD 服务繁忙，请稍后重试。";
  return "本地服务暂时不可用。";
}

function normalizeSpecForPayload(spec: string): string {
  if (!spec) return spec;
  return expandSymmetricTolerances(spec);
}

function normalizeReliefForPayload(relief: string): string {
  if (!relief) return relief;
  return normalizeSpec(relief);
}

function sanitizeDimensionOffsets(
  offsets?: readonly DimensionOffsetOverride[] | null,
): DimensionOffsetOverride[] {
  if (!offsets || offsets.length === 0) return [];
  const byKey = new Map<string, DimensionOffsetOverride>();
  for (const item of offsets) {
    if (!item || typeof item.dim_key !== "string") continue;
    const key = item.dim_key.trim();
    if (!key) continue;
    const clamp = (v: number) => {
      if (!Number.isFinite(v)) return 0;
      const c = Math.max(-60, Math.min(60, v));
      const r = Math.round(c * 10000) / 10000;
      return Math.abs(r) < 1e-9 ? 0 : r;
    };
    const dx = clamp(item.dx);
    const dy = clamp(item.dy);
    if (Math.abs(dx) < 1e-4 && Math.abs(dy) < 1e-4) {
      byKey.delete(key);
      continue;
    }
    const clean: DimensionOffsetOverride = { dim_key: key, dx, dy };
    if (typeof item.handle === "string" && item.handle.trim()) {
      clean.handle = item.handle.trim();
    }
    if (item.role !== undefined && item.role !== null && String(item.role).trim()) {
      clean.role = String(item.role).trim();
    }
    byKey.set(key, clean);
  }
  return Array.from(byKey.values()).sort((a, b) =>
    a.dim_key.localeCompare(b.dim_key),
  );
}

export const canonicalDesignPayload = (
  design: DesignInput,
): Omit<DesignInput, "tolerance"> => {
  const {
    tolerance: _legacyTolerance,
    dimension_offsets: rawOffsets,
    ...payload
  } = design;
  const normalizedOffsets = sanitizeDimensionOffsets(rawOffsets);
  return {
    ...payload,
    finished_spec: normalizeSpecForPayload(payload.finished_spec),
    pre_grinding_spec: normalizeSpecForPayload(payload.pre_grinding_spec),
    relief: normalizeReliefForPayload(payload.relief),
    ...(normalizedOffsets.length > 0
      ? { dimension_offsets: normalizedOffsets }
      : {}),
  };
};

const apiBaseUrl = async (): Promise<string> => {
  if (!apiBaseUrlPromise) {
    if (!isTauri()) {
      apiBaseUrlPromise = Promise.resolve("");
    } else {
      const pending = invoke<EngineStatus>("engine_status")
        .then((status) => {
          if (!status.running || !status.apiBaseUrl) {
            if (apiBaseUrlPromise === pending) apiBaseUrlPromise = null;
            throw new Error(status.error ?? "本地 CAD 引擎未启动。");
          }
          return status.apiBaseUrl;
        })
        .catch((error) => {
          if (apiBaseUrlPromise === pending) apiBaseUrlPromise = null;
          throw error;
        });
      apiBaseUrlPromise = pending;
    }
  }
  return apiBaseUrlPromise;
};

export const resetApiBaseUrl = () => {
  apiBaseUrlPromise = null;
};

const request = async <T>(path: string, options?: RequestInit): Promise<T> => {
  const base = await apiBaseUrl();
  let response: Response;
  try {
    response = await fetch(`${base}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch (error) {
    if (isTauri() && error instanceof TypeError) {
      resetApiBaseUrl();
    }
    throw error;
  }
  if (response.ok) return response.json() as Promise<T>;
  const errorBody = (await response.json().catch(() => null)) as {
    detail?: unknown;
  } | null;
  const detail = errorBody?.detail ?? null;
  throw new ApiHttpError(
    formatApiErrorDetail(detail, response.status),
    response.status,
    detail,
  );
};

const withAbsoluteFileUrls = async <T>(payload: T): Promise<T> => {
  const base = await apiBaseUrl();
  if (!base) return payload;
  const visit = (value: unknown): void => {
    if (!value || typeof value !== "object") return;
    for (const [key, child] of Object.entries(
      value as Record<string, unknown>,
    )) {
      if (
        key === "url" &&
        typeof child === "string" &&
        child.startsWith("/api/")
      ) {
        (value as Record<string, unknown>)[key] = `${base}${child}`;
      } else {
        visit(child);
      }
    }
  };
  visit(payload);
  return payload;
};

export const api = {
  health: () => request<{ status: string }>("/api/health"),
  me: () => request<UserSession>("/api/auth/me"),
  machines: () => request<Machine[]>("/api/machines"),
  settings: () => request<DesktopSettings>("/api/settings"),
  updateSettings: (patch: DesktopSettingsUpdate | string | null) =>
    request<DesktopSettings>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(
        typeof patch === "string" || patch === null
          ? { autocad_core_console: patch }
          : patch,
      ),
    }),
  storageStats: () => request<StorageStats>("/api/settings/storage"),
  cleanupStorage: () =>
    request<StorageCleanupResult>("/api/settings/cleanup-storage", {
      method: "POST",
    }),
  tasks: (limit = 100, signal?: AbortSignal) =>
    request<TaskHistoryResult>(`/api/tasks?limit=${limit}`, { signal }).then(
      withAbsoluteFileUrls,
    ),
  task: (taskId: string, signal?: AbortSignal) =>
    request<TaskDetail>(`/api/tasks/${encodeURIComponent(taskId)}`, {
      signal,
    }).then(withAbsoluteFileUrls),
  openTaskFile: (taskId: string, relativePath: string) =>
    request<{ status: "opened"; name: string }>(
      `/api/tasks/${encodeURIComponent(taskId)}/open`,
      { method: "POST", body: JSON.stringify({ relative_path: relativePath }) },
    ),
  deleteTask: (taskId: string) =>
    request<{ task_id: string; status: "deleted" }>(
      `/api/tasks/${encodeURIComponent(taskId)}`,
      { method: "DELETE" },
    ),
  deleteTasks: (taskIds: string[]) =>
    request<BulkDeleteResult>("/api/tasks/bulk-delete", {
      method: "POST",
      body: JSON.stringify({ task_ids: taskIds }),
    }),
  cancelTask: (taskId: string, signal?: AbortSignal) =>
    request<CancelTaskResult>(
      `/api/tasks/${encodeURIComponent(taskId)}/cancel`,
      {
        method: "POST",
        signal,
      },
    ),
  validate: (
    design: DesignInput,
    signalOrOptions?: AbortSignal | ValidateDesignOptions,
  ) => {
    const options: ValidateDesignOptions =
      signalOrOptions && "aborted" in signalOrOptions
        ? { signal: signalOrOptions }
        : (signalOrOptions ?? {});
    const query = options.includeScene === false ? "?include_scene=false" : "";
    return request<ValidationResult>(`/api/designs/validate${query}`, {
      method: "POST",
      body: JSON.stringify(canonicalDesignPayload(design)),
      signal: options.signal,
    });
  },
  startJob: (design: DesignInput, signal?: AbortSignal) =>
    request<{ task_id: string }>("/api/designs/jobs", {
      method: "POST",
      body: JSON.stringify({ design: canonicalDesignPayload(design) }),
      signal,
    }),
  progress: (taskId: string, signal?: AbortSignal) =>
    request<GenerationProgress>(
      `/api/tasks/${encodeURIComponent(taskId)}/progress`,
      { signal },
    ).then(withAbsoluteFileUrls),
  generate: (design: DesignInput) =>
    request<GenerationResult>("/api/designs/generate", {
      method: "POST",
      body: JSON.stringify({ design: canonicalDesignPayload(design) }),
    }).then(withAbsoluteFileUrls),
  updateTaskDimensionLayout: (
    taskId: string,
    dimensionOffsets: DimensionOffsetOverride[],
    signal?: AbortSignal,
  ) =>
    request<DimensionLayoutUpdateResponse>(
      `/api/tasks/${encodeURIComponent(taskId)}/dimension-layout`,
      {
        method: "POST",
        body: JSON.stringify({
          dimension_offsets: sanitizeDimensionOffsets(dimensionOffsets),
        }),
        signal,
      },
    ).then(withAbsoluteFileUrls),
};

export const validateDesign = api.validate;
export const cancelTask = api.cancelTask;
export const updateTaskDimensionLayout = api.updateTaskDimensionLayout;
