import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { invoke } from "@tauri-apps/api/core";
import { getVersion } from "@tauri-apps/api/app";
import { open, save } from "@tauri-apps/plugin-dialog";
import { writeFile } from "@tauri-apps/plugin-fs";
import { relaunch } from "@tauri-apps/plugin-process";
import { check, type Update } from "@tauri-apps/plugin-updater";
import {
  AlertTriangle,
  ArrowUpRight,
  BookOpen,
  Boxes,
  Check,
  Clock,
  Copy,
  Cpu,
  FileText,
  History as HistoryIcon,
  Loader2,
  Monitor,
  Moon,
  Plus,
  RefreshCw,
  Search,
  Settings as SettingsIcon,
  Sun,
  Trash2,
  WifiOff,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import {
  api,
  createLatestRequestGuard,
  resetApiBaseUrl,
  type LatestRequestGuard,
} from "./api";
import { CommandPalette, type Command } from "./CommandPalette";
import { ConfirmDialog } from "./ConfirmDialog";
import { DrawingCanvas } from "./DrawingCanvas";
import { normalizeDimensionOffsets } from "./dimensionEdit";
import { useInterruptibleDrawer, usePointerSpringPress } from "./motion";
import { useToast } from "./Toast";
import { CopyIconButton, CrossfadeIcon } from "./UiControls";
import { GateAuditStrip, Workbench } from "./Workbench";
import { exampleSpec, formatFixedHalfUp } from "./spec";
import { useDesignJob } from "./useDesignJob";
import {
  readStoredString,
  usePersistentState,
  writeStoredString,
} from "./usePersistentState";
import type {
  DesignInput,
  DesktopSettings,
  DimensionOffsetOverride,
  GeneratedFile,
  Machine,
  StorageMode,
  TaskDetail,
  TaskHistoryResult,
  TaskStatus,
  TaskSummary,
} from "./types";

declare const __APP_VERSION__: string | undefined;

const FALLBACK_APP_VERSION =
  typeof __APP_VERSION__ === "string" && __APP_VERSION__
    ? __APP_VERSION__
    : "1.3.5";

type Page = "workspace" | "history" | "templates" | "rules" | "settings";
type ThemeMode = "system" | "light" | "dark";
type HistorySortOrder = "newest" | "oldest" | "status";

const PAGES: Page[] = [
  "workspace",
  "history",
  "templates",
  "rules",
  "settings",
];

const PAGE_COPY: Record<Page, { title: string; subtitle?: string }> = {
  workspace: { title: "导轨工作台" },
  history: { title: "历史任务" },
  templates: { title: "机台模板" },
  rules: { title: "规则与说明" },
  settings: { title: "设置与更新" },
};

const initialDesign: DesignInput = {
  machine_type: "triple_single_down_up",
  guide_rail_type: "single_guide",
  wheel_sequence: ["下", "上"],
  first_wheel_side: "lower",
  template_coordinate_system: "section_xy_y_up",
  finished_spec: "",
  pre_grinding_spec: "",
  product_shape_after: "bread_shape",
  product_shape_before: "rectangular_block",
  relief: "4-1",
  single_side_or_high_requirement: false,
  high_symmetry_requirement: false,
  large_tile_clearance: false,
  wheel_radius: 80,
};

const navItems: Array<{ id: Page; icon: LucideIcon; label: string }> = [
  { id: "workspace", icon: Boxes, label: "导轨工作台" },
  { id: "history", icon: HistoryIcon, label: "历史任务" },
  { id: "templates", icon: FileText, label: "机台模板" },
  { id: "rules", icon: BookOpen, label: "规则与说明" },
  { id: "settings", icon: SettingsIcon, label: "设置与更新" },
];

const machineFirstSide = (machine: Machine) =>
  ({ 上: "upper", 下: "lower", 左: "left", 右: "right" })[
    machine.wheel_positions[0]
  ] ?? "lower";

const isTauri = () => "__TAURI_INTERNALS__" in window;

const hasOpenDialog = () => Boolean(document.querySelector("dialog[open]"));
const hasOpenDrawer = () =>
  Boolean(document.querySelector(".task-detail-layer.is-visible"));

const saveGeneratedFile = async (
  file: GeneratedFile,
): Promise<string | null> => {
  if (!isTauri()) {
    const anchor = document.createElement("a");
    anchor.href = file.url;
    anchor.download = file.name;
    anchor.rel = "noreferrer";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    return "浏览器默认下载目录";
  }

  const source = new URL(file.url);
  if (
    source.protocol !== "http:" ||
    !["127.0.0.1", "localhost"].includes(source.hostname)
  ) {
    throw new Error("只允许保存本地 CAD 引擎生成的文件。");
  }

  const safeName = file.name.replace(/[<>:"/\\|?*\u0000-\u001F]/g, "_");
  const extension = safeName.includes(".")
    ? safeName.split(".").pop()?.toLowerCase()
    : undefined;
  const target = await save({
    defaultPath: safeName,
    filters: extension
      ? [{ name: file.label, extensions: [extension] }]
      : undefined,
  });
  if (!target) return null;

  const response = await fetch(source);
  if (!response.ok)
    throw new Error(`本地文件读取失败（HTTP ${response.status}）。`);
  const content = new Uint8Array(await response.arrayBuffer());
  if (content.byteLength === 0) throw new Error("生成文件为空，未执行保存。");
  await writeFile(target, content);
  return target;
};

const designForMachine = (
  machine: Machine,
  design: DesignInput,
): DesignInput => ({
  ...design,
  machine_type: machine.id,
  guide_rail_type: machine.guide_type,
  wheel_sequence: machine.wheel_positions,
  first_wheel_side: machineFirstSide(machine),
  template_coordinate_system: machine.template_coordinate_system,
});

const withoutDimensionOffsets = (design: DesignInput): DesignInput => {
  if (!design.dimension_offsets?.length) return design;
  const { dimension_offsets: _dropped, ...rest } = design;
  return rest;
};

const isPage = (value: string | null): value is Page =>
  value != null && PAGES.includes(value as Page);

const initialPage = (): Page => {
  const hash = window.location.hash.replace(/^#\/?/, "");
  if (isPage(hash)) return hash;
  const stored = readStoredString("page");
  return isPage(stored) ? stored : "workspace";
};

const THEME_MODES: Array<{
  id: ThemeMode;
  label: string;
  icon: LucideIcon;
}> = [
  { id: "system", label: "跟随系统", icon: Monitor },
  { id: "light", label: "浅色", icon: Sun },
  { id: "dark", label: "深色", icon: Moon },
];

export default function App() {
  usePointerSpringPress();
  const toast = useToast();
  const [page, setPage] = useState<Page>(initialPage);
  const themeState = usePersistentState<ThemeMode>("theme", "system");
  const themeMode = themeState.value;
  const setThemeMode = themeState.setValue;
  const designState = usePersistentState<DesignInput>(
    "design",
    initialDesign,
    { delay: 400 },
  );
  const design = designState.value;
  const setDesign = designState.setValue;
  const designRef = useRef(design);
  designRef.current = design;

  const [draftNotice, setDraftNotice] = useState(designState.restored);
  const [designEpoch, setDesignEpoch] = useState(0);
  const [machines, setMachines] = useState<Machine[]>([]);
  const [machinesLoading, setMachinesLoading] = useState(true);
  const [machinesError, setMachinesError] = useState<string | null>(null);
  const [isServiceOnline, setIsServiceOnline] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [startupUpdate, setStartupUpdate] = useState<Update | null>(null);

  // History data & persisted filter/sort/selection state across tab switches.
  const [taskHistory, setTaskHistory] = useState<TaskHistoryResult | null>(
    null,
  );
  const [isTasksLoading, setIsTasksLoading] = useState(false);
  const [taskHistoryError, setTaskHistoryError] = useState<string | null>(null);
  const [historyQuery, setHistoryQuery] = useState("");
  const [historyStatusFilter, setHistoryStatusFilter] = useState<
    TaskStatus | "all"
  >("all");
  const [historySortOrder, setHistorySortOrder] =
    useState<HistorySortOrder>("newest");
  const [historySelectedTaskId, setHistorySelectedTaskId] = useState<
    string | null
  >(null);

  const historyGuardRef = useRef<LatestRequestGuard>(
    createLatestRequestGuard(),
  );
  const initialized = useRef(false);
  const firstPageRender = useRef(true);
  const newTaskRef = useRef<() => void>(() => undefined);
  const paletteOpenRef = useRef(paletteOpen);
  paletteOpenRef.current = paletteOpen;

  useEffect(() => {
    firstPageRender.current = false;
    const guard = historyGuardRef.current;
    return () => guard.invalidate();
  }, []);

  const refresh = useCallback(
    (silent = false) =>
      refreshTaskHistory(
        historyGuardRef.current,
        setTaskHistory,
        setIsTasksLoading,
        setTaskHistoryError,
        silent,
      ),
    [],
  );

  const job = useDesignJob(() => void refresh(true), setIsServiceOnline);
  const invalidateReviewRef = useRef(job.invalidateReview);
  invalidateReviewRef.current = job.invalidateReview;

  const loadMachines = useCallback(async () => {
    resetApiBaseUrl();
    setMachinesLoading(true);
    setMachinesError(null);
    try {
      await api.health();
      setIsServiceOnline(true);
    } catch (error) {
      setIsServiceOnline(false);
      setMachinesError(
        error instanceof Error ? error.message : "本地 CAD 引擎未连接。",
      );
      setMachinesLoading(false);
      return;
    }
    try {
      const items = await api.machines();
      setMachines(items);
      const currentMachineId = designRef.current.machine_type;
      const resolved =
        items.find((item) => item.id === currentMachineId) ??
        items.find((item) => item.supported_by_web_generation) ??
        items[0];
      if (resolved) {
        if (resolved.id !== currentMachineId) {
          invalidateReviewRef.current();
        }
        setDesign((previous) => designForMachine(resolved, previous));
      }
    } catch (error) {
      setMachinesError(
        error instanceof Error ? error.message : "机台配置读取失败。",
      );
    } finally {
      setMachinesLoading(false);
    }
  }, [setDesign]);

  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    void loadMachines();
    void refresh(false);
    if (isTauri()) {
      void check()
        .then((found) => {
          if (found) setStartupUpdate(found);
        })
        .catch(() => undefined);
    }
  }, [loadMachines, refresh]);

  // Quietly auto-poll History every 3s while any task is running.
  const hasRunningHistoryTasks = Boolean(
    taskHistory?.items.some((item) => item.status === "running"),
  );
  useEffect(() => {
    if (page !== "history" || !hasRunningHistoryTasks) return;
    const timer = setInterval(() => {
      void refresh(true);
    }, 3000);
    return () => clearInterval(timer);
  }, [page, hasRunningHistoryTasks, refresh]);

  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      const resolved =
        themeMode === "system"
          ? media.matches
            ? "dark"
            : "light"
          : themeMode;
      document.documentElement.dataset.theme = resolved;
      document.documentElement.style.colorScheme = resolved;
    };
    apply();
    if (themeMode === "system") media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, [themeMode]);

  useEffect(() => {
    writeStoredString("page", page);
    const hash = `#/${page}`;
    if (window.location.hash !== hash)
      window.history.replaceState(
        null,
        "",
        `${window.location.pathname}${window.location.search}${hash}`,
      );
  }, [page]);

  const selectedMachine = useMemo(
    () =>
      machines.find((machine) => machine.id === design.machine_type) ?? null,
    [design.machine_type, machines],
  );

  const newTask = () => {
    const previousSnapshot = JSON.parse(JSON.stringify(design)) as DesignInput;
    const hadCustomValues =
      Boolean(previousSnapshot.finished_spec.trim()) ||
      Boolean(previousSnapshot.pre_grinding_spec.trim()) ||
      previousSnapshot.relief !== initialDesign.relief ||
      previousSnapshot.wheel_radius !== initialDesign.wheel_radius ||
      previousSnapshot.single_side_or_high_requirement ||
      previousSnapshot.high_symmetry_requirement ||
      previousSnapshot.large_tile_clearance ||
      Boolean(previousSnapshot.dimension_offsets?.length);

    const activeMachine =
      selectedMachine ??
      machines.find((machine) => machine.id === design.machine_type) ??
      machines.find((machine) => machine.supported_by_web_generation) ??
      machines[0] ??
      null;

    job.invalidate();
    setDesign(
      activeMachine
        ? designForMachine(activeMachine, initialDesign)
        : { ...initialDesign },
    );
    setDesignEpoch((value) => value + 1);
    setDraftNotice(false);
    setPage("workspace");

    if (hadCustomValues) {
      toast.push({
        tone: "info",
        title: "已新建空白任务",
        description: activeMachine
          ? `保留机台：${activeMachine.name}`
          : undefined,
        duration: 6000,
        action: {
          label: "撤销",
          onClick: () => {
            job.invalidate();
            setDesign(previousSnapshot);
            setDesignEpoch((value) => value + 1);
            setPage("workspace");
          },
        },
      });
    }
  };
  newTaskRef.current = newTask;

  const update = <K extends keyof DesignInput>(
    key: K,
    value: DesignInput[K],
  ) => {
    job.invalidateReview();
    setDraftNotice(false);
    setDesign((previous) => {
      const base =
        key === "dimension_offsets"
          ? previous
          : withoutDimensionOffsets(previous);
      return { ...base, [key]: value };
    });
  };

  const patchDesign = (patch: Partial<DesignInput>) => {
    job.invalidateReview();
    setDraftNotice(false);
    setDesign((previous) => {
      const base =
        "dimension_offsets" in patch
          ? previous
          : withoutDimensionOffsets(previous);
      return { ...base, ...patch };
    });
  };

  const updateDimensionOffsets = useCallback(
    (offsets: DimensionOffsetOverride[]) => {
      const normalized = normalizeDimensionOffsets(offsets);
      setDesign((previous) => {
        const next: DesignInput = { ...previous };
        if (normalized.length > 0) next.dimension_offsets = normalized;
        else delete next.dimension_offsets;
        return next;
      });
    },
    [setDesign],
  );

  const selectMachine = (id: string, switchToWorkspace = false) => {
    const machine = machines.find((item) => item.id === id);
    if (!machine) return;
    job.invalidate();
    setDraftNotice(false);
    setDesign((previous) =>
      designForMachine(machine, withoutDimensionOffsets(previous)),
    );
    if (switchToWorkspace) {
      setPage("workspace");
      toast.success("已切换机台", machine.name);
    }
  };

  const copyTask = (input: DesignInput) => {
    job.invalidate();
    setDraftNotice(false);
    const cloned = JSON.parse(JSON.stringify(input)) as DesignInput;
    if (
      typeof cloned.wheel_radius !== "number" ||
      !Number.isFinite(cloned.wheel_radius) ||
      cloned.wheel_radius <= 0
    ) {
      cloned.wheel_radius = initialDesign.wheel_radius;
    }
    setDesign(cloned);
    setDesignEpoch((value) => value + 1);
    setHistorySelectedTaskId(null);
    setPage("workspace");
    toast.success("已载入历史任务参数", input.finished_spec || undefined);
  };

  const openHistoryTask = (taskId: string) => {
    setHistorySelectedTaskId(taskId);
    setPage("history");
  };

  const fillExample = () => {
    job.invalidateReview();
    setDraftNotice(false);
    setDesign((previous) => ({
      ...withoutDimensionOffsets(previous),
      finished_spec: exampleSpec("finished", previous.product_shape_after),
      pre_grinding_spec: exampleSpec("preform", previous.product_shape_before),
    }));
    setPage("workspace");
    toast.push({
      tone: "success",
      title: "已填入示例规格",
    });
  };

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      const mod = event.metaKey || event.ctrlKey;
      if (!mod) return;
      const key = event.key.toLowerCase();
      if (key === "k") {
        // Do not open command palette over another open modal dialog (e.g. ConfirmDialog).
        if (!paletteOpenRef.current && hasOpenDialog()) return;
        event.preventDefault();
        setPaletteOpen((value) => !value);
        return;
      }
      // Guard global shortcuts when any modal dialog, palette, or drawer is open.
      if (paletteOpenRef.current || hasOpenDialog() || hasOpenDrawer()) {
        return;
      }
      if (key === "n") {
        event.preventDefault();
        newTaskRef.current();
        return;
      }
      if (key === ",") {
        event.preventDefault();
        setPage("settings");
        return;
      }
      if (/^[1-5]$/.test(key)) {
        event.preventDefault();
        setPage(PAGES[Number(key) - 1]);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  const modKey = /Mac|iPhone|iPad/.test(navigator.userAgent) ? "⌘" : "Ctrl+";
  const recentTasksForPalette = useMemo(
    () => (taskHistory?.items ?? []).slice(0, 5),
    [taskHistory],
  );

  const commands: Command[] = [
    ...navItems.map((item, index) => ({
      id: `page-${item.id}`,
      label: item.label,
      group: "页面",
      hint: `${modKey}${index + 1}`,
      icon: <item.icon size={16} />,
      run: () => setPage(item.id),
    })),
    {
      id: "new-task",
      label: "新建任务",
      group: "操作",
      hint: `${modKey}N`,
      icon: <Plus size={16} />,
      run: newTask,
    },
    {
      id: "refresh-history",
      label: "刷新历史任务",
      group: "操作",
      icon: <RefreshCw size={16} />,
      run: () => void refresh(false),
    },
    {
      id: "fill-example",
      label: "填入示例规格",
      group: "操作",
      icon: <FileText size={16} />,
      run: fillExample,
    },
    ...machines
      .filter((machine) => machine.supported_by_web_generation)
      .map((machine) => ({
        id: `machine-${machine.id}`,
        label: machine.name,
        group: "切换机台",
        hint: machine.wheel_positions.join("/"),
        keywords: `${machine.id} ${machine.guide_length} ${machine.wheel_positions.join(" ")}`,
        icon: <Cpu size={16} />,
        run: () => selectMachine(machine.id, true),
      })),
    ...recentTasksForPalette.map((task) => ({
      id: `task-${task.task_id}`,
      label: task.finished_spec || task.task_id,
      group: "最近任务",
      hint: task.machine_name,
      keywords: `${task.task_id} ${task.pre_grinding_spec} ${task.machine_id}`,
      icon: <HistoryIcon size={16} />,
      run: () => openHistoryTask(task.task_id),
    })),
    ...THEME_MODES.map((mode) => ({
      id: `theme-${mode.id}`,
      label: `外观：${mode.label}`,
      group: "外观",
      icon: <mode.icon size={16} />,
      run: () => setThemeMode(mode.id),
    })),
  ];

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button
          type="button"
          className="brand-text is-static"
          onClick={() => setPage("workspace")}
          aria-label="返回导轨工作台"
        >
          <span className="brand-glyph">
            <Boxes size={25} strokeWidth={2} aria-hidden="true" />
          </span>
          <span>
            <strong>成型磨导轨</strong>
          </span>
        </button>
        <button
          type="button"
          className="sidebar-search is-static"
          onClick={() => setPaletteOpen(true)}
          aria-label="打开命令面板"
          title={`${modKey}K`}
        >
          <Search size={15} strokeWidth={1.5} aria-hidden="true" />
          <span>搜索与命令</span>
          <kbd>{modKey}K</kbd>
        </button>
        <nav>
          {navItems.map(({ id, label, icon: Icon }) => (
            <button
              type="button"
              className={`nav-item is-static ${page === id ? "active" : ""}`}
              key={id}
              aria-label={
                id === "settings" && startupUpdate
                  ? `${label}（有新版本 ${startupUpdate.version}）`
                  : label
              }
              aria-current={page === id ? "page" : undefined}
              title={
                id === "settings" && startupUpdate
                  ? `发现新版本 ${startupUpdate.version}`
                  : undefined
              }
              onClick={() => setPage(id)}
            >
              <Icon size={20} strokeWidth={1.5} aria-hidden="true" />
              <span>{label}</span>
              {id === "settings" && startupUpdate && (
                <span className="nav-badge-dot" aria-hidden="true" />
              )}
            </button>
          ))}
        </nav>
        <div
          className={`sidebar-bottom ${isServiceOnline && !job.connectionError ? "" : "offline"}`}
          title={
            job.connectionError
              ? "任务进度流断开"
              : isServiceOnline
                ? "本地 CAD 引擎已连接，所有任务与文件保存在本机"
                : "本地 CAD 引擎未连接"
          }
        >
          <span className="connection-dot" />
          {job.connectionError
            ? "进度连接中断"
            : isServiceOnline
              ? "引擎就绪"
              : "引擎未连接"}
        </div>
      </aside>
      <main className="main-content">
        <header className="topbar">
          <div>
            <h1>{PAGE_COPY[page].title}</h1>
            {PAGE_COPY[page].subtitle && <p>{PAGE_COPY[page].subtitle}</p>}
          </div>
          <div className="topbar-actions">
            <button
              type="button"
              className="button primary with-icon"
              onClick={newTask}
              title={`新建任务（${modKey}N）`}
            >
              <Plus size={16} aria-hidden="true" />
              新建任务
            </button>
          </div>
        </header>
        {(!isServiceOnline || machinesError) && (
          <div
            className={`engine-banner ${isServiceOnline ? "warning" : ""}`}
            role="alert"
          >
            {isServiceOnline ? (
              <AlertTriangle size={17} aria-hidden="true" />
            ) : (
              <WifiOff size={17} aria-hidden="true" />
            )}
            <div>
              <strong>
                {isServiceOnline
                  ? "机台配置读取失败"
                  : "本地 CAD 引擎未连接"}
              </strong>
              <span>
                {isServiceOnline
                  ? machinesError
                  : "生成、校验与历史任务暂不可用，请确认本地引擎已启动。"}
              </span>
            </div>
            <button
              type="button"
              className="button secondary mini with-icon"
              onClick={() => void loadMachines()}
              disabled={machinesLoading}
            >
              <CrossfadeIcon
                active={machinesLoading}
                activeIcon={<Loader2 className="spin" size={14} />}
                inactiveIcon={<RefreshCw size={14} />}
              />
              重新连接
            </button>
          </div>
        )}
        {/* Keep Workbench mounted across tab switches so canvas camera, layers & live preview stay intact. */}
        <div
          className={`page-stage ${page === "workspace" ? "" : "is-hidden"}`}
          hidden={page !== "workspace"}
          aria-hidden={page !== "workspace"}
        >
          <Workbench
            design={design}
            designEpoch={designEpoch}
            machines={machines}
            machinesLoading={machinesLoading}
            machinesError={machinesError}
            selectedMachine={selectedMachine}
            job={job}
            onMachine={(id) => selectMachine(id, false)}
            onUpdate={update}
            onPatchDesign={patchDesign}
            onDimensionOffsetsChange={updateDimensionOffsets}
            onHistoryRefresh={() => void refresh(true)}
            onNew={newTask}
            onRetryMachines={() => void loadMachines()}
            onOpenSettings={() => setPage("settings")}
            draftRestored={draftNotice}
            onDismissDraft={() => setDraftNotice(false)}
            onClearDraft={() => {
              designState.clear();
              setDesignEpoch((value) => value + 1);
              setDraftNotice(false);
              job.invalidate();
            }}
            artifactActions={(file) => (
              <ArtifactActions
                key={`${file.task_id}-${file.name}`}
                file={file}
              />
            )}
          />
        </div>
        {page !== "workspace" && (
          <div
            className={`page-stage is-scrollable ${firstPageRender.current ? "" : "is-animated"}`}
            key={page}
          >
            {page === "history" && (
              <History
                history={taskHistory}
                isLoading={isTasksLoading}
                error={taskHistoryError}
                query={historyQuery}
                statusFilter={historyStatusFilter}
                sortOrder={historySortOrder}
                selectedTaskId={historySelectedTaskId}
                onQueryChange={setHistoryQuery}
                onStatusFilterChange={setHistoryStatusFilter}
                onSortOrderChange={setHistorySortOrder}
                onSelectTaskId={setHistorySelectedTaskId}
                onRefresh={() => refresh(false)}
                onCopy={copyTask}
                onOpenSettings={() => setPage("settings")}
              />
            )}
            {page === "templates" && (
              <Templates
                machines={machines}
                activeMachineId={design.machine_type}
                onUseMachine={(id) => selectMachine(id, true)}
              />
            )}
            {page === "rules" && <Rules />}
            {page === "settings" && (
              <DesktopSettingsPage
                onEngineState={setIsServiceOnline}
                themeMode={themeMode}
                onThemeMode={setThemeMode}
                startupUpdate={startupUpdate}
                onUpdateChange={setStartupUpdate}
                onStorageCleaned={() => void refresh(true)}
              />
            )}
          </div>
        )}
      </main>
      <CommandPalette
        open={paletteOpen}
        commands={commands}
        onClose={() => setPaletteOpen(false)}
      />
    </div>
  );
}

function PanelTitle({
  number,
  title,
  subtitle,
}: {
  number: string;
  title: string;
  subtitle?: string;
}) {
  return (
    <div className="panel-title">
      <span>{number}</span>
      <div>
        <h2>{title}</h2>
        {subtitle && <p>{subtitle}</p>}
      </div>
    </div>
  );
}

function ArtifactSaveButton({ file }: { file: GeneratedFile }) {
  const [state, setState] = useState<"idle" | "saving" | "saved" | "error">(
    "idle",
  );
  const [message, setMessage] = useState<string | null>(null);

  const saveFile = async () => {
    setState("saving");
    setMessage(null);
    try {
      const target = await saveGeneratedFile(file);
      if (!target) {
        setState("idle");
        return;
      }
      setState("saved");
      setMessage(`已保存到：${target}`);
    } catch (error) {
      setState("error");
      setMessage(
        error instanceof Error
          ? `保存失败：${error.message}`
          : "保存失败，请重新选择保存位置。",
      );
    }
  };

  return (
    <div className={`artifact-save ${state}`}>
      <button
        type="button"
        onClick={() => void saveFile()}
        disabled={state === "saving"}
      >
        {state === "saving"
          ? "保存中…"
          : state === "saved"
            ? "再次另存副本"
            : "另存副本"}
      </button>
      {message && (
        <small role="status" title={message}>
          {message}
        </small>
      )}
    </div>
  );
}

function ArtifactOpenButton({ file }: { file: GeneratedFile }) {
  const [state, setState] = useState<"idle" | "opening" | "opened" | "error">(
    "idle",
  );
  const [message, setMessage] = useState<string | null>(null);
  const isDrawing = /\.(dxf|dwg)$/i.test(file.name);
  const canOpen = Boolean(file.can_open && file.task_id && file.relative_path);

  if (!canOpen) return null;

  const openFile = async () => {
    setState("opening");
    setMessage(null);
    try {
      await api.openTaskFile(file.task_id!, file.relative_path!);
      setState("opened");
      setMessage("已交给本机默认程序打开。");
    } catch (openError) {
      setState("error");
      setMessage(
        openError instanceof Error ? openError.message : "文件打开失败。",
      );
    }
  };

  return (
    <div className={`artifact-open ${state}`}>
      <button
        type="button"
        onClick={() => void openFile()}
        disabled={state === "opening"}
      >
        {state === "opening"
          ? "正在打开…"
          : isDrawing
            ? "打开图纸"
            : "打开文件"}
      </button>
      {message && (
        <small role="status" title={message}>
          {message}
        </small>
      )}
    </div>
  );
}

function ArtifactActions({ file }: { file: GeneratedFile }) {
  return (
    <div className="artifact-actions">
      <ArtifactOpenButton file={file} />
      <ArtifactSaveButton file={file} />
    </div>
  );
}

function History({
  history,
  isLoading,
  error,
  query,
  statusFilter,
  sortOrder,
  selectedTaskId,
  onQueryChange,
  onStatusFilterChange,
  onSortOrderChange,
  onSelectTaskId,
  onRefresh,
  onCopy,
  onOpenSettings,
}: {
  history: TaskHistoryResult | null;
  isLoading: boolean;
  error: string | null;
  query: string;
  statusFilter: TaskStatus | "all";
  sortOrder: HistorySortOrder;
  selectedTaskId: string | null;
  onQueryChange: (value: string) => void;
  onStatusFilterChange: (value: TaskStatus | "all") => void;
  onSortOrderChange: (value: HistorySortOrder) => void;
  onSelectTaskId: (taskId: string | null) => void;
  onRefresh: () => Promise<void>;
  onCopy: (input: DesignInput) => void;
  onOpenSettings: () => void;
}) {
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [isDetailLoading, setIsDetailLoading] = useState(false);
  const [cloningTaskId, setCloningTaskId] = useState<string | null>(null);
  const [deletingTaskId, setDeletingTaskId] = useState<string | null>(null);
  const [selectedTaskIds, setSelectedTaskIds] = useState<Set<string>>(
    new Set(),
  );
  const [isBulkDeleting, setIsBulkDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteMessage, setDeleteMessage] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<
    { task: TaskSummary } | { count: number } | null
  >(null);
  const toast = useToast();
  const selectAll = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setDetail(null);
    setDetailError(null);
    if (!selectedTaskId) {
      setIsDetailLoading(false);
      return;
    }
    const controller = new AbortController();
    let active = true;
    setIsDetailLoading(true);
    void api
      .task(selectedTaskId, controller.signal)
      .then((result) => {
        if (active && result.task_id === selectedTaskId) setDetail(result);
      })
      .catch((loadError) => {
        if (active && !controller.signal.aborted)
          setDetailError(
            loadError instanceof Error
              ? loadError.message
              : "任务详情读取失败。",
          );
      })
      .finally(() => {
        if (active) setIsDetailLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [selectedTaskId]);

  const normalizedQuery = query.trim().toLowerCase();
  const tasks = (history?.items ?? [])
    .filter((task) => {
      if (statusFilter !== "all" && task.status !== statusFilter) return false;
      if (!normalizedQuery) return true;
      return [
        task.task_id,
        task.finished_spec,
        task.pre_grinding_spec,
        task.machine_name,
      ].some((value) => value.toLowerCase().includes(normalizedQuery));
    })
    .sort((a, b) => {
      if (sortOrder === "status") {
        const weight = { running: 0, failed: 1, passed: 2 };
        const delta = weight[a.status] - weight[b.status];
        if (delta !== 0) return delta;
      }
      const delta =
        new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      return sortOrder === "oldest" ? -delta : delta;
    });

  const selectableTaskIds = tasks
    .filter((task) => task.can_delete)
    .map((task) => task.task_id);
  const allSelectableTasksSelected =
    selectableTaskIds.length > 0 &&
    selectableTaskIds.every((taskId) => selectedTaskIds.has(taskId));
  const someSelectableTasksSelected = selectableTaskIds.some((taskId) =>
    selectedTaskIds.has(taskId),
  );

  useEffect(() => {
    if (selectAll.current) {
      selectAll.current.indeterminate =
        someSelectableTasksSelected && !allSelectableTasksSelected;
    }
  }, [someSelectableTasksSelected, allSelectableTasksSelected]);

  const toggleTaskSelection = (taskId: string, checked: boolean) => {
    setSelectedTaskIds((previous) => {
      const next = new Set(previous);
      if (checked) next.add(taskId);
      else next.delete(taskId);
      return next;
    });
  };

  const toggleAllVisibleTasks = (checked: boolean) => {
    setSelectedTaskIds((previous) => {
      const next = new Set(previous);
      for (const taskId of selectableTaskIds) {
        if (checked) next.add(taskId);
        else next.delete(taskId);
      }
      return next;
    });
  };

  const cloneHistoryTask = async (task: TaskSummary) => {
    if (cloningTaskId) return;
    setCloningTaskId(task.task_id);
    try {
      const taskDetail =
        detail?.task_id === task.task_id
          ? detail
          : await api.task(task.task_id);
      onCopy(taskDetail.input);
    } catch (cloneError) {
      toast.error(
        "复用任务参数失败",
        cloneError instanceof Error ? cloneError.message : "请打开详情后重试。",
      );
    } finally {
      setCloningTaskId(null);
    }
  };

  const deleteHistoryTask = async (task: TaskSummary) => {
    setDeletingTaskId(task.task_id);
    setDeleteError(null);
    setDeleteMessage(null);
    try {
      await api.deleteTask(task.task_id);
      if (selectedTaskId === task.task_id) onSelectTaskId(null);
      setSelectedTaskIds((previous) => {
        const next = new Set(previous);
        next.delete(task.task_id);
        return next;
      });
      setDeleteMessage("任务已删除。");
      toast.success("任务已删除", task.finished_spec || task.task_id);
      await onRefresh();
    } catch (deleteTaskError) {
      const message =
        deleteTaskError instanceof Error
          ? deleteTaskError.message
          : "历史任务删除失败。";
      setDeleteError(message);
      toast.error("任务删除失败", message);
    } finally {
      setDeletingTaskId(null);
    }
  };

  const deleteSelectedTasks = async () => {
    const taskIds = Array.from(selectedTaskIds);
    if (taskIds.length === 0) return;
    setIsBulkDeleting(true);
    setDeleteError(null);
    setDeleteMessage(null);
    try {
      const result = await api.deleteTasks(taskIds);
      const deleted = new Set(result.deleted);
      setSelectedTaskIds(
        (previous) =>
          new Set(
            Array.from(previous).filter((taskId) => !deleted.has(taskId)),
          ),
      );
      if (selectedTaskId && deleted.has(selectedTaskId)) onSelectTaskId(null);
      const skippedSummary =
        result.skipped.length > 0
          ? `，跳过 ${result.skipped.length} 项：${result.skipped.map((item) => `${item.task_id} ${item.reason}`).join("；")}`
          : "";
      setDeleteMessage(
        `已删除 ${result.deleted.length} 个任务${skippedSummary}`,
      );
      toast.success(
        `已删除 ${result.deleted.length} 个任务`,
        result.skipped.length
          ? `跳过 ${result.skipped.length} 项，详见列表说明。`
          : undefined,
      );
      await onRefresh();
    } catch (bulkDeleteError) {
      const message =
        bulkDeleteError instanceof Error
          ? bulkDeleteError.message
          : "批量删除失败。";
      setDeleteError(message);
      toast.error("批量删除失败", message);
    } finally {
      setIsBulkDeleting(false);
    }
  };

  const isDeleteBusy = Boolean(deletingTaskId) || isBulkDeleting;

  return (
    <section className="history-page">
      <section className="panel history-list-panel">
        <div className="history-heading">
          <PanelTitle number="任务" title="历史任务" />
          <button
            type="button"
            className="button secondary mini"
            onClick={() => void onRefresh()}
            disabled={isLoading}
          >
            {isLoading ? (
              <Loader2 className="spin" size={14} aria-hidden="true" />
            ) : (
              <RefreshCw size={14} aria-hidden="true" />
            )}
            {isLoading ? "刷新中…" : "刷新记录"}
          </button>
        </div>
        <div className="history-filters">
          <input
            aria-label="搜索历史任务"
            placeholder="搜索规格、机台或任务 ID"
            value={query}
            onChange={(event) => {
              onQueryChange(event.target.value);
              setSelectedTaskIds(new Set());
            }}
          />
          <select
            aria-label="筛选任务状态"
            value={statusFilter}
            onChange={(event) => {
              onStatusFilterChange(event.target.value as TaskStatus | "all");
              setSelectedTaskIds(new Set());
            }}
          >
            <option value="all">全部状态</option>
            <option value="passed">已通过</option>
            <option value="failed">失败 / 阻断</option>
            <option value="running">执行中</option>
          </select>
          <select
            aria-label="排序方式"
            value={sortOrder}
            onChange={(event) =>
              onSortOrderChange(event.target.value as HistorySortOrder)
            }
          >
            <option value="newest">最新优先</option>
            <option value="oldest">最早优先</option>
            <option value="status">按状态</option>
          </select>
          <span>共 {tasks.length} 条</span>
        </div>
        {selectedTaskIds.size > 0 && (
          <div className="history-bulk-actions">
            <span>
              已选择 <strong>{selectedTaskIds.size}</strong> 项
            </span>
            <button
              type="button"
              className="button danger mini"
              disabled={isBulkDeleting}
              onClick={() => setPendingDelete({ count: selectedTaskIds.size })}
            >
              {isBulkDeleting ? (
                <>
                  <Loader2 className="spin" size={13} aria-hidden="true" />
                  批量删除中…
                </>
              ) : (
                <>
                  <Trash2 size={13} aria-hidden="true" />
                  批量删除
                </>
              )}
            </button>
            <button
              type="button"
              className="link-button"
              onClick={() => setSelectedTaskIds(new Set())}
            >
              取消选择
            </button>
          </div>
        )}
        {error && <div className="table-message error">{error}</div>}
        {deleteError && (
          <div className="history-action-error">{deleteError}</div>
        )}
        {deleteMessage && (
          <div className="history-action-message">{deleteMessage}</div>
        )}
        <div className="history-table-scroll">
          <div className="table-head selectable">
            <label className="task-selector">
              <input
                ref={selectAll}
                type="checkbox"
                aria-label="全选当前可删除任务"
                checked={allSelectableTasksSelected}
                disabled={selectableTaskIds.length === 0}
                onChange={(event) =>
                  toggleAllVisibleTasks(event.target.checked)
                }
              />
            </label>
            <span>任务规格</span>
            <span>机台</span>
            <span>槽宽 × 厚度</span>
            <span>形态</span>
            <span className="task-status-head">状态</span>
            <span>操作</span>
          </div>
          {!error && isLoading && !history && (
            <div className="table-message">正在读取本地任务记录…</div>
          )}
          {!error && tasks.length > 0 && (
            <TaskRows
              tasks={tasks}
              selectedTaskId={selectedTaskId}
              selectedTaskIds={selectedTaskIds}
              cloningTaskId={cloningTaskId}
              deletingTaskId={deletingTaskId}
              onView={onSelectTaskId}
              onClone={(task) => void cloneHistoryTask(task)}
              onToggleSelection={toggleTaskSelection}
              onDelete={(task) => setPendingDelete({ task })}
            />
          )}
          {!error && !isLoading && tasks.length === 0 && (
            <TaskEmpty filtered={Boolean(query || statusFilter !== "all")} />
          )}
        </div>
      </section>
      <TaskDetailDrawer
        open={Boolean(selectedTaskId)}
        detail={detail?.task_id === selectedTaskId ? detail : null}
        isLoading={
          isDetailLoading ||
          Boolean(
            selectedTaskId &&
              detail?.task_id !== selectedTaskId &&
              !detailError,
          )
        }
        error={detailError}
        onClose={() => onSelectTaskId(null)}
        onCopy={onCopy}
        onOpenSettings={() => {
          onSelectTaskId(null);
          onOpenSettings();
        }}
      />
      <ConfirmDialog
        open={Boolean(pendingDelete)}
        title={
          pendingDelete && "task" in pendingDelete
            ? "删除这个任务？"
            : "批量删除所选任务？"
        }
        description={
          pendingDelete && "task" in pendingDelete ? (
            <>
              <strong>
                {pendingDelete.task.finished_spec || pendingDelete.task.task_id}
              </strong>
              <br />
              DXF、DWG、预览和校验报告将一并删除，无法恢复。
            </>
          ) : (
            <>
              将删除已选择的 {pendingDelete?.count ?? 0}{" "}
              个任务，相关图纸和报告无法恢复。
            </>
          )
        }
        confirmLabel="删除"
        busy={isDeleteBusy}
        onClose={() => {
          if (!isDeleteBusy) setPendingDelete(null);
        }}
        onConfirm={async () => {
          const pending = pendingDelete;
          if (!pending) return;
          try {
            if ("task" in pending) await deleteHistoryTask(pending.task);
            else await deleteSelectedTasks();
          } finally {
            setPendingDelete(null);
          }
        }}
      />
    </section>
  );
}

const STATUS_LABELS: Record<TaskStatus, string> = {
  running: "执行中",
  passed: "已通过",
  failed: "失败 / 阻断",
};

function isInterruptedFailure(
  status: TaskStatus,
  error?: string | null,
): boolean {
  return (
    status === "failed" &&
    Boolean(error && /取消|中断|重启|interrupted|cancel/i.test(error))
  );
}

function TaskStatusDot({
  status,
  error,
}: {
  status: TaskStatus;
  error?: string | null;
}) {
  const interrupted = isInterruptedFailure(status, error);
  const dotClass = interrupted ? "interrupted" : status;
  const baseLabel = interrupted ? "已中断" : STATUS_LABELS[status];
  const tooltip =
    status === "failed" && error ? `${baseLabel}：${error}` : baseLabel;
  return (
    <span
      className="task-status-cell"
      title={tooltip}
      aria-label={tooltip}
      role="img"
    >
      <span className={`status-dot ${dotClass}`} aria-hidden="true" />
      <span className="sr-only">{baseLabel}</span>
    </span>
  );
}

function TaskStatusBadge({
  status,
  error,
}: {
  status: TaskStatus;
  error?: string | null;
}) {
  const interrupted = isInterruptedFailure(status, error);
  const toneClass = interrupted ? "interrupted" : status;
  const label = interrupted ? "已中断" : STATUS_LABELS[status];
  return (
    <span className={`task-status ${toneClass}`}>
      <span className={`status-dot ${toneClass}`} aria-hidden="true" />
      {label}
    </span>
  );
}

function formatSlotThickness(task: TaskSummary): string {
  const w = task.derived?.slot_width;
  const t = task.derived?.guide_thickness;
  if (w == null && t == null) return "—";
  return `${w != null ? formatFixedHalfUp(w, 2) : "—"} × ${t != null ? formatFixedHalfUp(t, 2) : "—"}`;
}

function TaskRows({
  tasks,
  selectedTaskId,
  selectedTaskIds,
  cloningTaskId = null,
  deletingTaskId = null,
  onView,
  onClone,
  onToggleSelection,
  onDelete,
}: {
  tasks: TaskSummary[];
  selectedTaskId?: string | null;
  selectedTaskIds?: ReadonlySet<string>;
  cloningTaskId?: string | null;
  deletingTaskId?: string | null;
  onView: (taskId: string) => void;
  onClone: (task: TaskSummary) => void;
  onToggleSelection?: (taskId: string, checked: boolean) => void;
  onDelete?: (task: TaskSummary) => void;
}) {
  const selectable = Boolean(onToggleSelection);
  return (
    <div className="task-rows">
      {tasks.map((task) => (
        <div
          className={`task-row is-clickable ${selectable ? "selectable" : ""} ${selectedTaskId === task.task_id ? "selected" : ""}`}
          key={task.task_id}
          onClick={() => onView(task.task_id)}
        >
          {selectable && (
            <label
              className="task-selector"
              onClick={(event) => event.stopPropagation()}
            >
              <input
                type="checkbox"
                aria-label={`选择任务 ${task.finished_spec || task.task_id}`}
                checked={selectedTaskIds?.has(task.task_id) ?? false}
                disabled={!task.can_delete}
                onChange={(event) =>
                  onToggleSelection?.(task.task_id, event.target.checked)
                }
              />
            </label>
          )}
          <div className="task-name">
            <button
              type="button"
              className="task-name-trigger is-static"
              onClick={(event) => {
                event.stopPropagation();
                onView(task.task_id);
              }}
            >
              <strong>{task.finished_spec || task.task_id}</strong>
            </button>
            <small>
              {formatTaskTime(task.created_at)} · {task.task_id}
            </small>
          </div>
          <span className="task-machine" title={task.machine_name}>
            {task.machine_name}
          </span>
          <span className="task-dims" title="槽宽 × 导轨厚度 (mm)">
            {formatSlotThickness(task)}
          </span>
          <span className="task-shapes">
            {shapeLabel(task.finished_shape)} /{" "}
            {shapeLabel(task.pre_grinding_shape)}
          </span>
          <TaskStatusDot status={task.status} error={task.error} />
          <div
            className="task-actions"
            onClick={(event) => event.stopPropagation()}
          >
            <button
              type="button"
              className="icon-button mini"
              title="复用参数到工作台"
              aria-label={`复用任务 ${task.finished_spec || task.task_id}`}
              disabled={cloningTaskId === task.task_id}
              onClick={() => onClone(task)}
            >
              {cloningTaskId === task.task_id ? (
                <Loader2 className="spin" size={14} aria-hidden="true" />
              ) : (
                <Copy size={14} aria-hidden="true" />
              )}
            </button>
            {task.can_delete && onDelete && (
              <button
                type="button"
                className="icon-button mini danger"
                title="删除任务"
                aria-label={`删除任务 ${task.finished_spec || task.task_id}`}
                disabled={deletingTaskId === task.task_id}
                onClick={() => onDelete(task)}
              >
                {deletingTaskId === task.task_id ? (
                  <Loader2 className="spin" size={14} aria-hidden="true" />
                ) : (
                  <Trash2 size={14} aria-hidden="true" />
                )}
              </button>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

function TaskEmpty({ filtered = false }: { filtered?: boolean }) {
  return (
    <div className="empty-table">
      <span>
        <Clock size={22} aria-hidden="true" />
      </span>
      <div>
        <strong>{filtered ? "没有符合条件的任务" : "暂无任务记录"}</strong>
        {filtered && <p>请调整搜索词或状态筛选。</p>}
      </div>
    </div>
  );
}

function TaskDetailDrawer({
  open,
  detail,
  isLoading,
  error,
  onClose,
  onCopy,
  onOpenSettings,
}: {
  open: boolean;
  detail: TaskDetail | null;
  isLoading: boolean;
  error: string | null;
  onClose: () => void;
  onCopy: (input: DesignInput) => void;
  onOpenSettings: () => void;
}) {
  const backdropRef = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  const lastDetail = useRef<TaskDetail | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  if (detail) lastDetail.current = detail;

  const { mounted } = useInterruptibleDrawer({
    open,
    backdropRef,
    panelRef: panel,
  });

  useEffect(() => {
    if (!open || !mounted) return;
    const origin = document.activeElement as HTMLElement | null;
    const frame = requestAnimationFrame(() =>
      panel.current?.querySelector<HTMLButtonElement>("button")?.focus(),
    );
    const keydown = (event: KeyboardEvent) => {
      // Never intercept Escape or Tab when a top-layer native <dialog> (e.g. CommandPalette) is open above.
      if (hasOpenDialog()) return;
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const elements = Array.from(
        panel.current?.querySelectorAll<HTMLElement>(
          "button:not(:disabled), a[href], input, select, textarea, summary, [tabindex='0']",
        ) ?? [],
      );
      const first = elements[0];
      const last = elements[elements.length - 1];
      if (
        event.shiftKey &&
        (document.activeElement === first ||
          !panel.current?.contains(document.activeElement))
      ) {
        event.preventDefault();
        last?.focus();
      } else if (
        !event.shiftKey &&
        (document.activeElement === last ||
          !panel.current?.contains(document.activeElement))
      ) {
        event.preventDefault();
        first?.focus();
      }
    };
    document.addEventListener("keydown", keydown);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("keydown", keydown);
      if (origin?.isConnected) origin.focus();
    };
  }, [open, mounted]);

  if (!mounted) return null;
  const shownDetail = open ? detail : lastDetail.current;

  return (
    <div
      className={`task-detail-layer ${open ? "is-visible" : "is-closing"}`}
      aria-hidden={!open}
    >
      <button
        ref={backdropRef}
        type="button"
        className="task-detail-backdrop is-static"
        aria-label="关闭任务详情"
        tabIndex={-1}
        onClick={onClose}
      />
      <aside
        ref={panel}
        className="task-detail-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="任务详情"
      >
        <div className="task-detail-toolbar">
          <strong>任务详情</strong>
          <button
            type="button"
            className="drawer-close-btn"
            aria-label="关闭任务详情"
            onClick={onClose}
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>
        {isLoading ? (
          <div className="table-message">正在读取任务详情…</div>
        ) : error ? (
          <div className="table-message error">{error}</div>
        ) : shownDetail ? (
          <>
            <div className="drawer-copy">
              <button
                type="button"
                className="button primary with-icon"
                onClick={() => onCopy(shownDetail.input)}
              >
                <Copy size={15} aria-hidden="true" />
                复制为新任务
              </button>
            </div>
            <TaskDetailContent
              key={shownDetail.task_id}
              detail={shownDetail}
              onOpenSettings={onOpenSettings}
            />
          </>
        ) : null}
      </aside>
    </div>
  );
}

function TaskDetailContent({
  detail,
  onOpenSettings,
}: {
  detail: TaskDetail;
  onOpenSettings: () => void;
}) {
  const toast = useToast();
  const [previewZoomed, setPreviewZoomed] = useState(false);
  const files = Object.entries(detail.files)
    .filter((entry): entry is [string, GeneratedFile] => Boolean(entry[1]))
    .sort(([a], [b]) =>
      a === "release_dwg" ? -1 : b === "release_dwg" ? 1 : 0,
    );
  const hasReleaseDwg = Boolean(detail.files.release_dwg);
  const hasReleaseDxf = Boolean(detail.files.release_dxf);
  const isStorageCompacted =
    hasReleaseDwg && (Boolean(detail.storage_compacted) || !hasReleaseDxf);

  const handleCanvasNotify = useCallback(
    (
      message: string,
      tone: "success" | "info" | "warning" | "error" = "success",
    ) => {
      if (tone === "error") toast.error(message);
      else if (tone === "warning") toast.warning(message);
      else if (tone === "info") toast.info(message);
      else toast.success(message);
    },
    [toast],
  );

  return (
    <section className="task-detail">
      <div className="task-detail-header">
        <div>
          <p className="eyebrow task-detail-id-row">
            <span>任务 {detail.task_id}</span>
            <CopyIconButton
              value={detail.task_id}
              size={12}
              ariaLabel="复制任务 ID"
              title="复制任务 ID"
              successMessage="任务 ID 已复制"
            />
          </p>
          <h2>{detail.finished_spec}</h2>
          <small>
            {formatTaskTime(detail.created_at)} · {detail.machine_name}
          </small>
        </div>
        <TaskStatusBadge status={detail.status} error={detail.error} />
      </div>
      <div className="drawer-gate-wrap">
        <GateAuditStrip
          auditSummary={detail.audit_summary}
          dwgExport={detail.dwg_export}
          releaseAllowed={detail.audit.release_allowed}
          hasDwgFile={Boolean(detail.files.release_dwg)}
          inspectionPassed={detail.audit.inspection_passed}
          dimensionPointsPassed={detail.audit.dimension_points_passed}
          onOpenSettings={onOpenSettings}
        />
      </div>
      {detail.error && (
        <div className="task-error">
          <strong>失败原因</strong>
          <span>{detail.error}</span>
        </div>
      )}
      <div className="task-detail-grid">
        {detail.scene ? (
          <div className="task-drawer-scene">
            <h3>图纸交互预览</h3>
            <div className="task-drawer-canvas">
              <DrawingCanvas
                scene={detail.scene}
                taskId={detail.task_id}
                onNotify={handleCanvasNotify}
              />
            </div>
          </div>
        ) : (
          detail.preview && (
            <div className="task-preview">
              <div className="task-preview-head">
                <h3>截面预览</h3>
                <div className="task-preview-tools">
                  <button
                    type="button"
                    className="link-button"
                    onClick={() => setPreviewZoomed((value) => !value)}
                  >
                    {previewZoomed ? (
                      <>
                        <ZoomOut size={13} aria-hidden="true" />
                        还原
                      </>
                    ) : (
                      <>
                        <ZoomIn size={13} aria-hidden="true" />
                        放大
                      </>
                    )}
                  </button>
                  <a
                    href={detail.preview.url}
                    target="_blank"
                    rel="noreferrer"
                    className="link-button"
                  >
                    原图
                    <ArrowUpRight size={13} aria-hidden="true" />
                  </a>
                </div>
              </div>
              <div
                className={`task-preview-stage ${previewZoomed ? "is-zoomed" : ""}`}
                onClick={() => setPreviewZoomed((value) => !value)}
                title={previewZoomed ? "点击还原" : "点击放大查看"}
              >
                <img
                  src={detail.preview.url}
                  alt={`${detail.finished_spec} 导轨截面预览`}
                />
              </div>
            </div>
          )
        )}
        <div>
          <h3>输入快照</h3>
          <dl>
            <dt>成品规格</dt>
            <dd>{detail.input.finished_spec}</dd>
            <dt>磨前规格</dt>
            <dd>{detail.input.pre_grinding_spec}</dd>
            <dt>成品 / 磨前形态</dt>
            <dd>
              {shapeLabel(detail.input.product_shape_after)} /{" "}
              {shapeLabel(detail.input.product_shape_before)}
            </dd>
            <dt>避空 / 砂轮半径</dt>
            <dd>
              {detail.input.relief || "—"} /{" "}
              {formatWheelRadius(detail.input.wheel_radius)}
            </dd>
          </dl>
        </div>
        <div>
          <h3>计算与门禁</h3>
          <dl>
            <dt>槽宽</dt>
            <dd>{formatMillimeter(detail.derived.slot_width)}</dd>
            <dt>导轨厚度</dt>
            <dd>{formatMillimeter(detail.derived.guide_thickness)}</dd>
            <dt>DXF 几何检查</dt>
            <dd>{auditLabel(detail.audit.inspection_passed)}</dd>
            <dt>尺寸定义点</dt>
            <dd>{auditLabel(detail.audit.dimension_points_passed)}</dd>
          </dl>
        </div>
      </div>
      <div className="task-files">
        <h3>任务图纸库</h3>
        {files.length === 0 ? (
          <p>该任务没有可打开的授权文件。</p>
        ) : (
          <>
            {files.map(([key, file]) => (
              <div
                className={`task-file-row ${key === "release_dwg" ? "is-primary" : ""}`}
                key={key}
              >
                <span>{file.label}</span>
                <small>{file.name}</small>
                <ArtifactActions file={file} />
              </div>
            ))}
            {isStorageCompacted && (
              <p className="task-files-compacted-hint">
                已按精简模式释放 DXF，保留正式 DWG
              </p>
            )}
          </>
        )}
      </div>
    </section>
  );
}

function formatTaskTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(date);
}

function shapeLabel(shape: string) {
  return (
    {
      tile_shape: "瓦型",
      bread_shape: "馒头型",
      rectangular_block: "方块",
      same_r_tile: "同 R 瓦型",
    }[shape] ?? shape
  );
}

function formatMillimeter(value: number | null | undefined) {
  return typeof value === "number" && Number.isFinite(value)
    ? `${formatFixedHalfUp(value, 2)} mm`
    : "—";
}

function formatWheelRadius(value: number | null | undefined) {
  return typeof value === "number" && Number.isFinite(value) && value > 0
    ? `R${formatFixedHalfUp(value, 2)}`
    : "—";
}

function auditLabel(passed: boolean) {
  return passed ? "通过" : "未通过 / 无报告";
}

async function refreshTaskHistory(
  guard: LatestRequestGuard,
  setHistory: Dispatch<SetStateAction<TaskHistoryResult | null>>,
  setLoading: Dispatch<SetStateAction<boolean>>,
  setError: Dispatch<SetStateAction<string | null>>,
  silent = false,
) {
  const req = guard.next();
  if (!silent) {
    setLoading(true);
    setError(null);
  }
  try {
    const result = await api.tasks(200, req.signal);
    if (!req.isCurrent()) return;
    setHistory(result);
    setError(null);
  } catch (loadError) {
    if (!req.isCurrent() || req.signal.aborted) return;
    if (!silent) {
      setError(
        loadError instanceof Error ? loadError.message : "历史任务读取失败。",
      );
    }
  } finally {
    if (req.isCurrent() && !silent) {
      setLoading(false);
    }
  }
}

function Templates({
  machines,
  activeMachineId,
  onUseMachine,
}: {
  machines: Machine[];
  activeMachineId: string;
  onUseMachine: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const normalized = query.trim().toLowerCase();
  const filtered = machines.filter((machine) =>
    [machine.name, machine.id, machine.wheel_positions.join(" ")]
      .join(" ")
      .toLowerCase()
      .includes(normalized),
  );
  return (
    <section className="panel page-panel">
      <PanelTitle number="配置" title="机台模板" />
      <div className="template-tools">
        <input
          aria-label="搜索机台模板"
          placeholder="搜索机台名称、ID 或砂轮顺序"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <span>共 {filtered.length} 台</span>
      </div>
      <div className="template-table">
        <div className="template-head">
          <span>机台</span>
          <span>结构 / 砂轮</span>
          <span>外宽 / 长度</span>
          <span>入丝口上限 / 底高</span>
          <span>默认砂轮</span>
          <span>操作</span>
        </div>
        {filtered.map((machine) => {
          const isActive = machine.id === activeMachineId;
          return (
            <div
              className={`template-row ${isActive ? "is-active" : ""}`}
              key={machine.id}
            >
              <div className="template-name">
                <strong>{machine.name}</strong>
                <small>
                  <code>{machine.id}</code>
                  <CopyIconButton
                    value={machine.id}
                    size={12}
                    ariaLabel={`复制机台 ID ${machine.id}`}
                    title="复制机台 ID"
                    successMessage="机台 ID 已复制"
                  />
                  {!machine.supported_by_web_generation && (
                    <span className="support-badge unsupported">仅桌面</span>
                  )}
                </small>
              </div>
              <span>
                {machine.guide_sections}段
                {machine.guide_type === "double_guide" ? "双" : "单"}导轨 ·{" "}
                {machine.wheel_positions.join("/")}
              </span>
              <span className="mono-cell">
                {machine.section_outer_width.toFixed(1)} × {machine.guide_length} mm
              </span>
              <span className="mono-cell">
                ≤ {machine.section_center_opening_max.toFixed(2)} /{" "}
                {machine.section_slot_base_height.toFixed(1)} mm
              </span>
              <span className="mono-cell">R{machine.wheel_radius}</span>
              <div>
                <button
                  type="button"
                  className={`button mini ${isActive ? "secondary" : "primary"}`}
                  disabled={!machine.supported_by_web_generation}
                  onClick={() => onUseMachine(machine.id)}
                >
                  {isActive ? "当前使用中" : "使用此机台"}
                </button>
              </div>
            </div>
          );
        })}
        {filtered.length === 0 && (
          <div className="table-message">
            {machines.length
              ? "没有匹配的机台。"
              : "尚未读取到机台配置，请确认本地引擎已连接。"}
          </div>
        )}
      </div>
    </section>
  );
}

function Rules() {
  return (
    <section className="panel page-panel">
      <PanelTitle number="规则" title="生成与 release 门禁" />
      <div className="rule-list">
        {[
          [
            "规格来源",
            "成品规格与成型磨前规格必须独立；槽宽与导轨厚度取磨前数据。",
          ],
          ["几何一致性", "相邻图元误差不大于 0.001 mm，闭合轮廓必须严格闭合。"],
          [
            "正式图纸",
            "release 只会在候选 DXF 通过图层、残留图元和尺寸定义点审计后输出。",
          ],
          [
            "尺寸审计",
            "显示值、定义点与真实几何必须一致；双导轨定义点误差不大于 0.01 mm。",
          ],
        ].map(([title, detail]) => (
          <article key={title}>
            <span>✓</span>
            <div>
              <h3>{title}</h3>
              <p>{detail}</p>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}

function formatMegabytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0.0 MB";
  const mb = bytes / (1024 * 1024);
  if (mb < 0.1) return "<0.1 MB";
  return `${mb.toFixed(1)} MB`;
}

const STORAGE_MODE_OPTIONS: ReadonlyArray<[StorageMode, string]> = [
  ["compact", "精简模式（仅保留 DWG，推荐）"],
  ["full", "完整归档（保留 DXF + DWG）"],
];

function DesktopSettingsPage({
  onEngineState,
  themeMode,
  onThemeMode,
  startupUpdate,
  onUpdateChange,
  onStorageCleaned,
}: {
  onEngineState: (online: boolean) => void;
  themeMode: ThemeMode;
  onThemeMode: (mode: ThemeMode) => void;
  startupUpdate: Update | null;
  onUpdateChange: (update: Update | null) => void;
  onStorageCleaned?: () => void;
}) {
  const toast = useToast();
  const [settings, setSettings] = useState<DesktopSettings | null>(null);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [savingStorageMode, setSavingStorageMode] = useState(false);
  const [cleaningStorage, setCleaningStorage] = useState(false);
  const [cleanupConfirmOpen, setCleanupConfirmOpen] = useState(false);
  const [version, setVersion] = useState(FALLBACK_APP_VERSION);
  const [availableUpdate, setAvailableUpdate] = useState<Update | null>(
    startupUpdate,
  );
  const [updateMessage, setUpdateMessage] = useState(() =>
    startupUpdate
      ? `发现新版本 ${startupUpdate.version}`
      : "尚未检查更新。",
  );
  const [checking, setChecking] = useState(false);
  const [installing, setInstalling] = useState(false);
  const [downloadProgress, setDownloadProgress] = useState(0);
  const tauri = isTauri();

  useEffect(() => {
    if (startupUpdate && !availableUpdate) {
      setAvailableUpdate(startupUpdate);
      setUpdateMessage(`发现新版本 ${startupUpdate.version}`);
    }
  }, [startupUpdate, availableUpdate]);

  const loadSettings = async () => {
    setSettingsError(null);
    setStorageError(null);
    try {
      setSettings(await api.settings());
    } catch (error) {
      setSettingsError(
        error instanceof Error ? error.message : "设置读取失败。",
      );
    }
  };

  const resetAutoCad = async () => {
    try {
      setSettings(await api.updateSettings({ autocad_core_console: null }));
      setSettingsError(null);
      toast.success("已恢复 AutoCAD 自动检测");
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "恢复自动检测失败。";
      setSettingsError(message);
      toast.error(message);
    }
  };

  const selectStorageMode = async (mode: StorageMode) => {
    if (!settings || settings.storage_mode === mode || savingStorageMode) return;
    setSavingStorageMode(true);
    setStorageError(null);
    try {
      const updated = await api.updateSettings({ storage_mode: mode });
      setSettings(updated);
      if (mode === "compact") {
        toast.success(
          "已切换为精简模式",
          updated.storage_stats.reclaimable_bytes > 0
            ? `可释放 ${formatMegabytes(updated.storage_stats.reclaimable_bytes)} 历史 DXF`
            : undefined,
        );
      } else {
        toast.success("已切换为完整归档");
      }
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "存储模式保存失败。";
      setStorageError(message);
      toast.error(message);
    } finally {
      setSavingStorageMode(false);
    }
  };

  const runStorageCleanup = async () => {
    if (cleaningStorage) return;
    setCleaningStorage(true);
    setStorageError(null);
    try {
      const result = await api.cleanupStorage();
      setSettings((previous) =>
        previous
          ? {
              ...previous,
              storage_mode: result.storage_stats.storage_mode,
              storage_stats: result.storage_stats,
            }
          : previous,
      );
      onStorageCleaned?.();
      if (result.bytes_freed > 0) {
        toast.success(
          `已释放 ${formatMegabytes(result.bytes_freed)}，DWG 与报告已保留`,
        );
      } else if (result.files_removed > 0) {
        toast.success("已清理历史 DXF，DWG 与报告已保留");
      } else {
        toast.info("暂无可释放的历史文件");
      }
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "历史存储清理失败。";
      setStorageError(message);
      toast.error(message);
    } finally {
      setCleaningStorage(false);
    }
  };

  const checkForUpdate = async (quiet = false) => {
    if (!tauri) {
      if (!quiet) setUpdateMessage("浏览器开发模式不执行桌面更新。");
      return;
    }
    setChecking(true);
    if (!quiet) setUpdateMessage("正在检查更新…");
    try {
      const found = await check();
      setAvailableUpdate(found);
      onUpdateChange(found);
      setUpdateMessage(
        found ? `发现新版本 ${found.version}` : "当前已是最新版本。",
      );
    } catch {
      setUpdateMessage("无法访问更新服务；离线 CAD 功能不受影响。");
    } finally {
      setChecking(false);
    }
  };

  useEffect(() => {
    void loadSettings();
    if (tauri) {
      void getVersion()
        .then(setVersion)
        .catch(() => undefined);
      if (!startupUpdate) {
        void checkForUpdate(true);
      }
    }
  }, []);

  const chooseAutoCad = async () => {
    if (!tauri) return;
    const selected = await open({
      multiple: false,
      directory: false,
      title: "选择 AcCoreConsole",
    });
    if (typeof selected !== "string") return;
    try {
      setSettings(await api.updateSettings({ autocad_core_console: selected }));
      setSettingsError(null);
      toast.success("AutoCAD 路径已保存");
    } catch (error) {
      setSettingsError(
        error instanceof Error ? error.message : "AutoCAD 路径保存失败。",
      );
    }
  };

  const installUpdate = async () => {
    if (!availableUpdate) return;
    setInstalling(true);
    setDownloadProgress(0);
    let downloaded = 0;
    let total = 0;
    let stage: "download" | "install" = "download";
    let engineStopped = false;
    try {
      setUpdateMessage(`正在下载并验证版本 ${availableUpdate.version}…`);
      await availableUpdate.download(
        (event) => {
          if (event.event === "Started") total = event.data.contentLength ?? 0;
          if (event.event === "Progress") {
            downloaded += event.data.chunkLength;
            if (total > 0)
              setDownloadProgress(
                Math.min(100, Math.round((downloaded / total) * 100)),
              );
          }
          if (event.event === "Finished") setDownloadProgress(100);
        },
        { timeout: 10 * 60 * 1000 },
      );
      setUpdateMessage("下载和签名验证已通过，正在关闭本地引擎并安装…");
      stage = "install";
      await invoke("prepare_for_update");
      engineStopped = true;
      onEngineState(false);
      await availableUpdate.install();
      setUpdateMessage("更新安装完成，正在重新启动应用…");
      await relaunch();
    } catch (error) {
      if (engineStopped) {
        try {
          await invoke("restart_engine");
          resetApiBaseUrl();
          await api.health();
          onEngineState(true);
        } catch {
          onEngineState(false);
        }
      }
      setUpdateMessage(updateFailureMessage(stage, error));
      setInstalling(false);
    }
  };

  const restartEngine = async () => {
    if (!tauri) return;
    onEngineState(false);
    try {
      await invoke("restart_engine");
      resetApiBaseUrl();
      await api.health();
      onEngineState(true);
      await loadSettings();
      toast.success("本地 CAD 引擎已重启");
    } catch (error) {
      setSettingsError(
        error instanceof Error ? error.message : "本地 CAD 引擎重启失败。",
      );
    }
  };

  return (
    <section className="settings-page">
      <section className="panel page-panel">
        <PanelTitle number="外观" title="界面主题" />
        <div className="theme-options" role="group" aria-label="界面主题">
          {(
            [
              ["system", "跟随系统", Monitor],
              ["light", "浅色", Sun],
              ["dark", "深色", Moon],
            ] as const
          ).map(([mode, label, Icon]) => (
            <button
              key={mode}
              type="button"
              className={`theme-option ${themeMode === mode ? "active" : ""}`}
              aria-pressed={themeMode === mode}
              onClick={() => onThemeMode(mode)}
            >
              <Icon size={18} strokeWidth={1.5} aria-hidden="true" />
              <span>{label}</span>
              <span
                className={`theme-check icon-swap-layer ${themeMode === mode ? "is-shown" : "is-hidden"}`}
                aria-hidden="true"
              >
                <Check size={15} />
              </span>
            </button>
          ))}
        </div>
      </section>
      <section className="panel page-panel">
        <PanelTitle number="本机" title="AutoCAD 与数据目录" />
        {settingsError && <div className="alert error">{settingsError}</div>}
        <dl className="settings-list">
          <dt>应用数据目录</dt>
          <dd className="setting-value">
            <span>
              {settings?.app_data_root ??
                (settingsError ? "引擎未连接" : "读取中…")}
            </span>
            {settings?.app_data_root && (
              <CopyIconButton
                value={settings.app_data_root}
                size={13}
                ariaLabel="复制应用数据目录"
                title="复制路径"
                successMessage="应用数据目录已复制"
              />
            )}
          </dd>
          <dt>AutoCAD 状态</dt>
          <dd>
            {settings
              ? settings.autocad.available
                ? `已检测到 AutoCAD ${settings.autocad.version ?? "未知版本"}`
                : "未检测到"
              : settingsError
                ? "引擎未连接（暂无法检测）"
                : "读取中…"}
          </dd>
          <dt>AcCoreConsole</dt>
          <dd className="setting-value">
            <span>
              {settings
                ? (settings.autocad.path ?? "未配置")
                : settingsError
                  ? "引擎未连接"
                  : "读取中…"}
            </span>
            {settings?.autocad.path && (
              <CopyIconButton
                value={settings.autocad.path}
                size={13}
                ariaLabel="复制 AcCoreConsole 路径"
                title="复制路径"
                successMessage="AcCoreConsole 路径已复制"
              />
            )}
          </dd>
        </dl>
        <div className="settings-actions">
          <button
            type="button"
            className="button secondary"
            disabled={!tauri}
            title={
              !tauri
                ? "浏览器开发模式请设置环境变量 CAD_AUTOCAD_CORE_CONSOLE"
                : undefined
            }
            onClick={() => void chooseAutoCad()}
          >
            手动选择 AcCoreConsole
          </button>
          <button
            type="button"
            className="button secondary"
            onClick={() => void resetAutoCad()}
          >
            恢复自动检测
          </button>
          <button
            type="button"
            className="button secondary"
            disabled={!tauri}
            onClick={() => void restartEngine()}
          >
            <RefreshCw size={14} aria-hidden="true" />
            重启本地 CAD 引擎
          </button>
        </div>
      </section>
      <section className="panel page-panel">
        <PanelTitle number="存储" title="存储与自动清理" />
        {storageError && <div className="alert error">{storageError}</div>}
        <p className="storage-summary">
          {settings?.storage_stats
            ? `当前占用 ${formatMegabytes(settings.storage_stats.total_bytes)} · ${settings.storage_stats.task_count} 条任务 · 可释放 ${formatMegabytes(settings.storage_stats.reclaimable_bytes)}`
            : settingsError
              ? "本地 CAD 引擎未连接，暂无法读取存储统计。"
              : "正在统计本地存储…"}
        </p>
        <div
          className="storage-mode-options"
          role="group"
          aria-label="存储模式"
        >
          {STORAGE_MODE_OPTIONS.map(([mode, label]) => {
            const active = settings?.storage_mode === mode;
            return (
              <button
                key={mode}
                type="button"
                className={`theme-option ${active ? "active" : ""}`}
                aria-pressed={active}
                disabled={!settings || savingStorageMode || cleaningStorage}
                onClick={() => void selectStorageMode(mode)}
              >
                <span>{label}</span>
                <span
                  className={`theme-check icon-swap-layer ${active ? "is-shown" : "is-hidden"}`}
                  aria-hidden="true"
                >
                  <Check size={15} />
                </span>
              </button>
            );
          })}
        </div>
        <div className="settings-actions">
          <button
            type="button"
            className="button secondary with-icon"
            disabled={
              cleaningStorage ||
              savingStorageMode ||
              !settings?.storage_stats ||
              settings.storage_stats.reclaimable_bytes === 0
            }
            onClick={() => setCleanupConfirmOpen(true)}
          >
            {cleaningStorage ? (
              <Loader2 className="spin" size={14} aria-hidden="true" />
            ) : (
              <Trash2 size={14} aria-hidden="true" />
            )}
            {cleaningStorage ? "清理中…" : "立即清理历史 DXF 与调试图"}
          </button>
        </div>
      </section>
      <section className="panel page-panel">
        <PanelTitle
          number="更新"
          title={`Forming Grinder CAD ${version}`}
        />
        <p className="update-status">{updateMessage}</p>
        {availableUpdate && (
          <div className="update-detail">
            <strong>版本 {availableUpdate.version}</strong>
            <span>{availableUpdate.date ?? "发布时间未提供"}</span>
            <p>{availableUpdate.body ?? "此版本未提供更新说明。"}</p>
          </div>
        )}
        {installing && (
          <progress value={downloadProgress} max="100">
            {downloadProgress}%
          </progress>
        )}
        <div className="settings-actions">
          <button
            type="button"
            className="button secondary"
            disabled={checking || installing || !tauri}
            onClick={() => void checkForUpdate()}
          >
            {checking ? "检查中…" : "检查更新"}
          </button>
          <button
            type="button"
            className="button primary"
            disabled={!availableUpdate || installing}
            onClick={() => void installUpdate()}
          >
            {installing ? `下载与安装 ${downloadProgress}%` : "下载并安装"}
          </button>
        </div>
      </section>
      <ConfirmDialog
        open={cleanupConfirmOpen}
        title="清理历史 DXF 与调试图？"
        description={
          <>
            将释放约{" "}
            <strong>
              {formatMegabytes(settings?.storage_stats.reclaimable_bytes ?? 0)}
            </strong>{" "}
            空间，保留全部正式 DWG、预览图与校验报告；失败及运行中任务不受影响。
          </>
        }
        confirmLabel="立即清理"
        tone="primary"
        busy={cleaningStorage}
        onClose={() => {
          if (!cleaningStorage) setCleanupConfirmOpen(false);
        }}
        onConfirm={async () => {
          try {
            await runStorageCleanup();
          } finally {
            setCleanupConfirmOpen(false);
          }
        }}
      />
    </section>
  );
}

function updateFailureMessage(
  stage: "download" | "install",
  error: unknown,
): string {
  const detail = error instanceof Error ? error.message : String(error ?? "");
  if (/signature|public key|verify|verification/i.test(detail)) {
    return "更新包签名验证失败，已拒绝安装；当前版本已保留。";
  }
  if (/timed?\s*out|timeout/i.test(detail)) {
    return "更新下载超时，请检查网络后重试；离线 CAD 功能不受影响。";
  }
  if (stage === "download") {
    return "更新包下载失败，可能无法稳定访问 GitHub；当前版本已保留。";
  }
  return "更新安装失败，本地 CAD 引擎已尝试恢复；当前版本已保留。";
}
