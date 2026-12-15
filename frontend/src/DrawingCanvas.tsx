import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { save } from "@tauri-apps/plugin-dialog";
import { writeFile } from "@tauri-apps/plugin-fs";
import { formatFixedHalfUp } from "./spec";
import { gsap } from "gsap";
import {
  AlertTriangle,
  Camera,
  Check,
  Focus,
  Loader2,
  Maximize2,
  Moon,
  RotateCcw,
  Ruler,
  Save,
  Sun,
  Undo2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  DIM_NUDGE_COARSE_MM,
  DIM_NUDGE_FINE_MM,
  DIM_NUDGE_NORMAL_MM,
  DIM_OFFSET_SNAP_FINE_MM,
  DIM_OFFSET_SNAP_NORMAL_MM,
  TEXT_OVERLAP_MARGIN_MM,
  computeConstrainedDragOffset,
  computeEffectiveSvgOffsetMap,
  computeLinearExtensionPreview,
  computeViewDimensionRadialPreview,
  computeVisualSvgDeltaMap,
  extractViewDimensions,
  findSceneDimensionOverlaps,
  findViewDimensionOverlaps,
  getEffectiveDimensionTextBounds,
  getOffsetForDimKey,
  getOverlapsForDimKey,
  isLinearExtensionLinePrimitive,
  nudgeDimensionOffset,
  removeDimensionOffset,
  resolveRadialStyle,
  svgDeltaToCadDelta,
  upsertDimensionOffset,
  type RadialPreview,
  type SvgDelta,
} from "./dimensionEdit";
import {
  SCHEME_A_TIMINGS,
  getDraftingPhaseRank,
  mapGenerationStageToDraftingPhase,
  prefersReducedMotion,
} from "./motion";
import {
  deliverPngExport,
  loadSvgImageFromDataUri,
  resolveSvgCssVars,
} from "./svgExport";
import { readStoredString, writeStoredString } from "./usePersistentState";
import type {
  DimensionAxis,
  DimensionOffsetOverride,
  DrawingPoint2D,
  DrawingPrimitive,
  DrawingPrimitiveGroup,
  DrawingScene,
  GenerationStage,
} from "./types";

export type CanvasTheme = "dark" | "light";

export interface DrawingCanvasProps {
  scene: DrawingScene | null;
  taskId?: string | null;
  highlightRole?: string | null;
  highlightGroup?: DrawingPrimitiveGroup | null;
  generationStage?: GenerationStage | string | null;
  generationRunning?: boolean;
  generationFailed?: boolean;
  onNotify?: (
    message: string,
    tone?: "success" | "info" | "warning" | "error",
  ) => void;
  onSelectRole?: (role: string | null) => void;
  defaultCanvasTheme?: CanvasTheme;
  editableDimensions?: boolean;
  dimensionEditMode?: "preview" | "release" | null;
  dimensionOffsets?: DimensionOffsetOverride[];
  renderedDimensionOffsets?: DimensionOffsetOverride[];
  canUndoDimensionOffsets?: boolean;
  dimensionLayoutSyncing?: boolean;
  dimensionLayoutSaving?: boolean;
  dimensionLayoutError?: string | null;
  hasUnsavedDimensionOffsets?: boolean;
  onChangeDimensionOffsets?: (next: DimensionOffsetOverride[]) => void;
  onUndoDimensionOffsets?: () => void;
  onResetDimensionOffsets?: () => void;
  onSaveDimensionOffsets?: () => void;
}

type Group = DrawingPrimitiveGroup;

interface Camera {
  zoom: number;
  x: number;
  y: number;
}

interface SnapCandidate {
  x: number;
  y: number;
  kind: "vertex" | "center";
}

interface MeasureHoverState {
  point: [number, number];
  snapped: boolean;
  snapKind?: "vertex" | "center";
}

const GROUP_LABELS: Array<[Group, string]> = [
  ["outline", "轮廓"],
  ["cavity", "型腔"],
  ["dimensions", "尺寸"],
  ["center", "中心线"],
];

const GROUP_NAME_MAP: Record<Group, string> = {
  outline: "轮廓",
  cavity: "型腔",
  dimensions: "尺寸",
  center: "中心线",
};

const ROLE_LABELS: Record<string, string> = {
  section_center_opening: "中心入丝口",
  center_opening: "中心入丝口",
  slot_width: "导轨槽宽",
  guide_thickness: "导轨厚度",
  slot_base_height: "型腔底高",
  top_gap: "顶部余量",
  relief_diameter: "侧部避空",
  relief_radius: "侧部避空 R",
  relief: "侧部避空",
  R_form: "型腔主 R",
  arc_radius: "型腔主 R",
  fixed_section_height: "导轨外高",
  fixed_section_width: "导轨外宽",
  lower_wheel_notch_opening: "下砂轮缺口",
  lower_wheel_key_process_height: "下砂轮关键高",
  upper_wheel_key_process_height: "上砂轮关键高",
  upper_wheel_local_cut_in_depth: "上砂轮局部吃刀",
};

const ROLE_ALIAS_GROUPS: ReadonlyArray<ReadonlySet<string>> = [
  new Set(["section_center_opening", "center_opening"]),
  new Set(["relief_diameter", "relief_radius", "relief"]),
  new Set(["R_form", "r_form", "arc_radius"]),
];

const STROKE_WEIGHTS: Record<Group, { normal: number; active: number }> = {
  cavity: { normal: 1.6, active: 2.6 },
  outline: { normal: 1.15, active: 2.0 },
  dimensions: { normal: 0.9, active: 1.8 },
  center: { normal: 0.9, active: 1.6 },
};

const LIGHT_CANVAS_VARS: CSSProperties = {
  "--cad-bg": "#f8fafc",
  "--cad-bg-deep": "#eef3f8",
  "--cad-outline": "#162638",
  "--cad-cavity": "#0d8a55",
  "--cad-dimensions": "#0c6f8a",
  "--cad-center": "#d6333f",
  "--cad-grid": "#dce4ee",
  "--cad-text": "#33475c",
} as CSSProperties;

const SOURCE_META: Record<
  DrawingScene["source"],
  { label: string; dotClass: string; dotColor: string }
> = {
  parametric_preview: {
    label: "预览",
    dotClass: "is-preview",
    dotColor: "#f59e0b",
  },
  debug_dxf: {
    label: "校验中",
    dotClass: "is-debug",
    dotColor: "#3b82f6",
  },
  release_dxf: {
    label: "正式图纸",
    dotClass: "is-release",
    dotColor: "#22c55e",
  },
};

const DRAG_SLOP_PX = 4;
const SNAP_RADIUS_PX = 8;

const finite = (values: number[]) => values.every(Number.isFinite);

const formatCoord = (value: number): string => {
  if (!Number.isFinite(value)) return "—";
  return formatFixedHalfUp(value, 2);
};

const formatSignedDelta = (value: number): string => {
  if (!Number.isFinite(value)) return "0.0";
  const clean = Math.abs(value) < 0.0005 ? 0 : value;
  const sign = clean > 0 ? "+" : "";
  return `${sign}${clean.toFixed(1)}`;
};

const viewFamily = (id: string): string => {
  if (id.startsWith("section_")) return "section";
  if (id.startsWith("side_")) return "side";
  return id;
};

const primitiveInspectKey = (primitive: DrawingPrimitive): string => {
  if (primitive.dim_key) return `dimkey:${primitive.dim_key}`;
  if (primitive.dim_handle) return `dim:${primitive.dim_handle}`;
  if (primitive.handle) return `ent:${primitive.handle}`;
  return `id:${primitive.id}`;
};

const rolesMatch = (
  primitiveRole: string | null | undefined,
  targetRole: string | null | undefined,
): boolean => {
  if (!primitiveRole || !targetRole) return false;
  if (primitiveRole === targetRole) return true;
  for (const aliasGroup of ROLE_ALIAS_GROUPS) {
    if (aliasGroup.has(primitiveRole) && aliasGroup.has(targetRole)) {
      return true;
    }
  }
  return false;
};

const primitiveCenter = (
  primitive: DrawingPrimitive,
): DrawingPoint2D | null => {
  if (
    primitive.center &&
    Number.isFinite(primitive.center.x) &&
    Number.isFinite(primitive.center.y)
  ) {
    return primitive.center;
  }
  if (
    typeof primitive.cx === "number" &&
    typeof primitive.cy === "number" &&
    Number.isFinite(primitive.cx) &&
    Number.isFinite(primitive.cy)
  ) {
    return { x: primitive.cx, y: primitive.cy };
  }
  return null;
};

const isInspectable = (primitive: DrawingPrimitive): boolean =>
  primitive.group === "dimensions" ||
  primitive.group === "cavity" ||
  Boolean(
    primitive.role ||
      primitive.display_text ||
      primitive.radius != null ||
      primitive.layer,
  );

function niceGridStep(width: number): number {
  const raw = Math.max(width / 8, 1e-4);
  const power = 10 ** Math.floor(Math.log10(raw));
  const normalized = raw / power;
  const factor =
    normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 5 ? 5 : 10;
  return factor * power;
}

function buildInspectSummary(primitive: DrawingPrimitive): {
  title: string;
  detail: string | null;
  auditOk: boolean | null;
  auditTitle: string | null;
} {
  const roleLabel = primitive.role
    ? (ROLE_LABELS[primitive.role] ?? primitive.role)
    : null;
  const auditOk =
    typeof primitive.audit_ok === "boolean" ? primitive.audit_ok : null;
  const auditTitle =
    typeof primitive.point_error === "number" &&
    Number.isFinite(primitive.point_error)
      ? `定义点偏差 ${primitive.point_error.toFixed(4)} mm`
      : null;

  if (
    roleLabel ||
    primitive.display_text ||
    (primitive.measurement != null && Number.isFinite(primitive.measurement))
  ) {
    const valueText =
      primitive.display_text?.trim() ||
      (primitive.measurement != null && Number.isFinite(primitive.measurement)
        ? `${formatCoord(primitive.measurement)} mm`
        : null);
    const title = roleLabel ?? (primitive.group === "dimensions" ? "尺寸" : GROUP_NAME_MAP[primitive.group]);
    const parts = [valueText, primitive.layer].filter(Boolean);
    return {
      title,
      detail: parts.length ? parts.join(" · ") : null,
      auditOk,
      auditTitle,
    };
  }

  if (typeof primitive.radius === "number" && Number.isFinite(primitive.radius)) {
    const center = primitiveCenter(primitive);
    const centerText = center
      ? `圆心 (${formatCoord(center.x)}, ${formatCoord(-center.y)})`
      : null;
    const parts = [primitive.layer, centerText].filter(Boolean);
    return {
      title: `R${formatCoord(primitive.radius)} mm`,
      detail: parts.length ? parts.join(" · ") : null,
      auditOk,
      auditTitle,
    };
  }

  if (primitive.kind === "text" && primitive.text.trim()) {
    return {
      title: primitive.text.trim(),
      detail: primitive.layer ?? GROUP_NAME_MAP[primitive.group],
      auditOk,
      auditTitle,
    };
  }

  return {
    title: GROUP_NAME_MAP[primitive.group],
    detail:
      [primitive.layer, primitive.entity_type].filter(Boolean).join(" · ") ||
      null,
    auditOk,
    auditTitle,
  };
}

function isEditableEventTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
}

function safeGeometryLength(node: SVGGeometryElement): number {
  try {
    const length = node.getTotalLength();
    return Number.isFinite(length) && length > 0.001 ? length : 1;
  } catch {
    return 1;
  }
}

function clearInlineDraftStyles(svgNode: SVGSVGElement | null): void {
  if (!svgNode) return;
  const strokes = svgNode.querySelectorAll<SVGPolylineElement>(
    'polyline[data-cad-stroke="true"]',
  );
  if (strokes.length) {
    gsap.set(strokes, {
      clearProps:
        "strokeDasharray,strokeDashoffset,vectorEffect,strokeWidth,opacity",
    });
    strokes.forEach((stroke) => stroke.removeAttribute("mask"));
  }
  const maskLines = svgNode.querySelectorAll<SVGPolylineElement>(
    'polyline[data-center-mask-line="true"]',
  );
  if (maskLines.length) {
    gsap.set(maskLines, { clearProps: "strokeDasharray,strokeDashoffset" });
  }
  const texts = svgNode.querySelectorAll<SVGTextElement>(
    'text[data-cad-text="true"]',
  );
  if (texts.length) {
    gsap.set(texts, { clearProps: "opacity,transform" });
  }
  const groups = svgNode.querySelectorAll<SVGGElement>("g[data-cad-group]");
  if (groups.length) {
    gsap.set(groups, { clearProps: "opacity,transform" });
  }
}

function Primitive({
  primitive,
  highlighted,
  selected = false,
  colliding = false,
  dimmed,
  interactive,
  editableDim = false,
  isDraggingThis = false,
  visualDelta = null,
  dimAxis = null,
  isDimmedByDoglegPreview = false,
  isStaleLinearExtension = false,
  canvasTheme = "dark",
  centerMaskId,
  onHoverStart,
  onHoverEnd,
  onSelect,
}: {
  primitive: DrawingPrimitive;
  highlighted: boolean;
  selected?: boolean;
  colliding?: boolean;
  dimmed: boolean;
  interactive: boolean;
  editableDim?: boolean;
  isDraggingThis?: boolean;
  visualDelta?: SvgDelta | null;
  dimAxis?: DimensionAxis | null;
  isDimmedByDoglegPreview?: boolean;
  isStaleLinearExtension?: boolean;
  canvasTheme?: CanvasTheme;
  centerMaskId?: string;
  onHoverStart?: (primitive: DrawingPrimitive) => void;
  onHoverEnd?: () => void;
  onSelect?: (primitive: DrawingPrimitive) => void;
}) {
  const baseColor = {
    outline: "var(--cad-outline)",
    cavity: "var(--cad-cavity)",
    dimensions: "var(--cad-dimensions)",
    center: "var(--cad-center)",
  }[primitive.group];
  const selectColor = canvasTheme === "light" ? "#d97706" : "#f59e0b";
  const warnColor = canvasTheme === "light" ? "#dc2626" : "#fb923c";
  const color = colliding
    ? warnColor
    : selected
      ? selectColor
      : highlighted
        ? "var(--accent, #3b82f6)"
        : baseColor;
  const weights = STROKE_WEIGHTS[primitive.group];
  const strokeWidth =
    selected || colliding || highlighted ? weights.active : weights.normal;
  const suppressStaticTransform =
    isDimmedByDoglegPreview ||
    (primitive.kind === "polyline" && isStaleLinearExtension);
  const opacity = suppressStaticTransform ? 0.14 : dimmed ? 0.32 : 1;
  const className = `cad-primitive${highlighted ? " is-highlighted" : ""}${selected ? " is-dim-selected" : ""}${colliding ? " is-dim-colliding" : ""}${dimmed ? " is-dimmed" : ""}`;
  const cursorStyle = isDraggingThis
    ? "grabbing"
    : selected && editableDim
      ? "grab"
      : "pointer";
  const dimDataAttr =
    editableDim && primitive.dim_key
      ? { "data-dim-key": primitive.dim_key }
      : undefined;

  const hoverProps = interactive
    ? {
        onPointerEnter: () => onHoverStart?.(primitive),
        onPointerLeave: (event: ReactPointerEvent<SVGElement>) => {
          if (editableDim && primitive.dim_key) {
            const nextKey = (event.relatedTarget as Element | null)
              ?.closest?.("[data-dim-key]")
              ?.getAttribute("data-dim-key");
            if (nextKey === primitive.dim_key) return;
          }
          onHoverEnd?.();
        },
        onClick: editableDim ? undefined : () => onSelect?.(primitive),
      }
    : undefined;

  if (primitive.kind === "polyline") {
    if (!primitive.points.length || !primitive.points.every(finite)) {
      return null;
    }
    const pointsAttr = primitive.points
      .map((point) => point.join(","))
      .join(" ");
    const dashArray =
      primitive.group === "center"
        ? "14 3 2 3"
        : primitive.dash
          ? "7 4"
          : undefined;
    let polyTransform: string | undefined;
    if (visualDelta && !suppressStaticTransform) {
      const tx = dimAxis === "y" ? 0 : visualDelta.svgDx;
      const ty = dimAxis === "x" ? 0 : visualDelta.svgDy;
      if (Math.abs(tx) > 1e-4 || Math.abs(ty) > 1e-4) {
        polyTransform = `translate(${tx} ${ty})`;
      }
    }
    return (
      <g className={className} opacity={opacity} transform={polyTransform}>
        <polyline
          data-cad-stroke="true"
          data-cad-group={primitive.group}
          data-base-weight={weights.normal}
          data-center-mask-id={centerMaskId}
          points={pointsAttr}
          fill="none"
          stroke={color}
          strokeWidth={strokeWidth}
          strokeLinecap="round"
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
          strokeDasharray={dashArray}
          pointerEvents="none"
        />
        {interactive && (
          <polyline
            data-hit-target="true"
            {...dimDataAttr}
            points={pointsAttr}
            fill="none"
            stroke="transparent"
            strokeWidth={10}
            vectorEffect="non-scaling-stroke"
            style={{ cursor: cursorStyle }}
            {...hoverProps}
          />
        )}
      </g>
    );
  }

  if (
    !finite([...primitive.position, primitive.height, primitive.rotation || 0])
  ) {
    return null;
  }

  const textElement = (
    <text
      data-cad-text="true"
      data-cad-group={primitive.group}
      {...dimDataAttr}
      className={className}
      x={primitive.position[0]}
      y={primitive.position[1]}
      fill={color}
      opacity={opacity}
      stroke="var(--cad-bg)"
      strokeWidth={primitive.height * 0.16}
      strokeLinejoin="round"
      paintOrder="stroke"
      fontSize={primitive.height}
      fontWeight={selected || colliding || highlighted ? 600 : undefined}
      textAnchor={primitive.anchor ?? "start"}
      dominantBaseline={primitive.baseline ?? "alphabetic"}
      transform={
        primitive.rotation
          ? `rotate(${primitive.rotation} ${primitive.position[0]} ${primitive.position[1]})`
          : undefined
      }
      style={interactive ? { cursor: cursorStyle } : undefined}
      {...hoverProps}
    >
      {primitive.text}
    </text>
  );

  if (
    visualDelta &&
    !suppressStaticTransform &&
    (Math.abs(visualDelta.svgDx) > 1e-4 || Math.abs(visualDelta.svgDy) > 1e-4)
  ) {
    return (
      <g transform={`translate(${visualDelta.svgDx} ${visualDelta.svgDy})`}>
        {textElement}
      </g>
    );
  }

  return textElement;
}

export function DrawingCanvas({
  scene,
  taskId,
  highlightRole = null,
  highlightGroup = null,
  generationStage = null,
  generationRunning = false,
  generationFailed = false,
  onNotify,
  onSelectRole,
  defaultCanvasTheme,
  editableDimensions = false,
  dimensionEditMode = null,
  dimensionOffsets = [],
  renderedDimensionOffsets = [],
  canUndoDimensionOffsets = false,
  dimensionLayoutSyncing = false,
  dimensionLayoutSaving = false,
  dimensionLayoutError = null,
  hasUnsavedDimensionOffsets = false,
  onChangeDimensionOffsets,
  onUndoDimensionOffsets,
  onResetDimensionOffsets,
  onSaveDimensionOffsets,
}: DrawingCanvasProps) {
  const [viewId, setViewId] = useState("");
  const [camera, setCamera] = useState<Camera>({ zoom: 1, x: 0, y: 0 });
  const cameraRef = useRef<Camera>(camera);
  const cameraByViewRef = useRef<
    Map<string, { camera: Camera; width: number; height: number }>
  >(new Map());
  const lastViewMetaRef = useRef<{
    id: string;
    family: string;
    width: number;
    height: number;
    box: [number, number, number, number];
  } | null>(null);

  const [announcement, setAnnouncement] = useState("");
  const [layers, setLayers] = useState<Record<Group, boolean>>({
    outline: true,
    cavity: true,
    dimensions: true,
    center: true,
  });
  const [canvasTheme, setCanvasTheme] = useState<CanvasTheme>(() => {
    if (defaultCanvasTheme) return defaultCanvasTheme;
    const stored = readStoredString("canvas-theme");
    return stored === "light" || stored === "dark" ? stored : "dark";
  });

  // Interactive tool states
  const [measureMode, setMeasureMode] = useState(false);
  const [measureStart, setMeasureStart] = useState<[number, number] | null>(
    null,
  );
  const [measureEnd, setMeasureEnd] = useState<[number, number] | null>(null);
  const [measureHover, setMeasureHover] = useState<MeasureHoverState | null>(
    null,
  );
  const [hoveredPrimitive, setHoveredPrimitive] =
    useState<DrawingPrimitive | null>(null);
  const [isPanning, setIsPanning] = useState(false);
  const [copiedPng, setCopiedPng] = useState(false);

  // Zero-mode direct-manipulation dimension editing state
  const [selectedDimKey, setSelectedDimKey] = useState<string | null>(null);
  const [draggingDimKey, setDraggingDimKey] = useState<string | null>(null);
  const [dimDragPreview, setDimDragPreview] = useState<{
    dimKey: string;
    dx: number;
    dy: number;
    fine: boolean;
    parallelUnlocked: boolean;
  } | null>(null);

  // Scheme A (GSAP Blueprint Pen Draft) overlay & session refs
  const [draftVisualsMounted, setDraftVisualsMounted] = useState(false);
  const [dwgElapsedSec, setDwgElapsedSec] = useState(0);
  const draftCtxRef = useRef<gsap.Context | null>(null);
  const stageOverlaysCtxsRef = useRef<gsap.Context[]>([]);
  const dwgCtxRef = useRef<gsap.Context | null>(null);
  const convergeCtxRef = useRef<gsap.Context | null>(null);
  const penCursorRef = useRef<SVGGElement>(null);
  const dwgOverlayRef = useRef<SVGGElement>(null);
  const dwgFramePathRef = useRef<SVGPathElement>(null);
  const dwgReticleRef = useRef<SVGGElement>(null);
  const datumCornerRef = useRef<SVGGElement>(null);
  const draftDefpointsRef = useRef<SVGGElement>(null);
  const wasRunningRef = useRef(false);
  const sessionDraftedRef = useRef(false);
  const sessionViewIdRef = useRef("");
  const sessionDefpointsLockedRef = useRef(false);
  const sessionPromotionConfirmedRef = useRef(false);

  const panelRef = useRef<HTMLElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const coordinates = useRef<HTMLOutputElement>(null);
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastDragMovedRef = useRef(false);
  const drag = useRef<
    | {
        mode: "pan";
        id: number;
        button: number;
        startX: number;
        startY: number;
        lastX: number;
        lastY: number;
        moved: boolean;
        pressedDimKey: string | null;
      }
    | {
        mode: "dim-drag";
        id: number;
        button: number;
        startX: number;
        startY: number;
        moved: boolean;
        dimKey: string;
        dimAxis: DimensionAxis | null;
        startSvgX: number;
        startSvgY: number;
        baseCadDx: number;
        baseCadDy: number;
        lastCadDx: number;
        lastCadDy: number;
      }
    | null
  >(null);

  const gridId = useId().replace(/:/g, "");
  const view =
    scene?.views.find((item) => item.id === viewId) ?? scene?.views[0];
  const viewKey = view?.id ?? "";

  useEffect(() => {
    if (defaultCanvasTheme) setCanvasTheme(defaultCanvasTheme);
  }, [defaultCanvasTheme]);

  useEffect(
    () => () => {
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
    },
    [],
  );

  const box = useMemo<[number, number, number, number]>(() => {
    const b = view?.bounds;
    if (!b || !finite(b) || b[2] <= b[0] || b[3] <= b[1]) {
      return [0, 0, 100, 80];
    }
    const padding = Math.max(b[2] - b[0], b[3] - b[1]) * 0.07;
    return [
      b[0] - padding,
      b[1] - padding,
      b[2] - b[0] + padding * 2,
      b[3] - b[1] + padding * 2,
    ];
  }, [view]);

  // Preserve camera across Section 1 <-> Section 2 and preview -> release transitions.
  // Never wipe layer toggles automatically on view or taskId changes.
  useEffect(() => {
    if (!viewKey) {
      lastViewMetaRef.current = null;
      setHoveredPrimitive(null);
      setMeasureStart(null);
      setMeasureEnd(null);
      setMeasureHover(null);
      setSelectedDimKey(null);
      setDraggingDimKey(null);
      setDimDragPreview(null);
      return;
    }

    const prev = lastViewMetaRef.current;
    const nextFamily = viewFamily(viewKey);
    const nextWidth = box[2];
    const nextHeight = box[3];

    if (!prev) {
      const initial: Camera = { zoom: 1, x: 0, y: 0 };
      cameraRef.current = initial;
      setCamera(initial);
    } else if (prev.id === viewKey) {
      // Same view refreshed (e.g. preview -> debug -> release or live dimension sync).
      const wRatio = prev.width > 0 ? nextWidth / prev.width : 1;
      const hRatio = prev.height > 0 ? nextHeight / prev.height : 1;
      if (wRatio < 0.35 || wRatio > 3 || hRatio < 0.35 || hRatio > 3) {
        const reset: Camera = { zoom: 1, x: 0, y: 0 };
        cameraRef.current = reset;
        setCamera(reset);
      } else {
        const boxChanged =
          Math.abs(prev.box[0] - box[0]) > 1e-4 ||
          Math.abs(prev.box[1] - box[1]) > 1e-4 ||
          Math.abs(prev.box[2] - box[2]) > 1e-4 ||
          Math.abs(prev.box[3] - box[3]) > 1e-4;
        const prevCam = cameraRef.current;
        const userMovedCamera =
          Math.abs(prevCam.zoom - 1) > 0.001 ||
          Math.abs(prevCam.x) > 0.01 ||
          Math.abs(prevCam.y) > 0.01;
        if (boxChanged && userMovedCamera && prev.width > 0) {
          const prevCenterX = prev.box[0] + prev.box[2] / 2 + prevCam.x;
          const prevCenterY = prev.box[1] + prev.box[3] / 2 + prevCam.y;
          const nextZoom = Math.max(
            0.25,
            Math.min(12, prevCam.zoom * (nextWidth / prev.width)),
          );
          const stabilized: Camera = {
            zoom: nextZoom,
            x: prevCenterX - (box[0] + box[2] / 2),
            y: prevCenterY - (box[1] + box[3] / 2),
          };
          cameraRef.current = stabilized;
          setCamera(stabilized);
        }
      }
    } else {
      // Switched to a different view tab: save previous camera and restore/carry intelligently.
      cameraByViewRef.current.set(prev.id, {
        camera: cameraRef.current,
        width: prev.width,
        height: prev.height,
      });
      setHoveredPrimitive(null);
      setMeasureStart(null);
      setMeasureEnd(null);
      setMeasureHover(null);
      setSelectedDimKey(null);
      setDraggingDimKey(null);
      setDimDragPreview(null);
      const wRatio = prev.width > 0 ? nextWidth / prev.width : 1;
      const hRatio = prev.height > 0 ? nextHeight / prev.height : 1;
      const sameScale =
        wRatio >= 0.5 && wRatio <= 2 && hRatio >= 0.5 && hRatio <= 2;
      if (prev.family === nextFamily && sameScale) {
        // Section 1 <-> Section 2 (or Side 1 <-> Side 2): keep identical zoom & relative pan.
        cameraByViewRef.current.set(viewKey, {
          camera: cameraRef.current,
          width: nextWidth,
          height: nextHeight,
        });
      } else {
        const saved = cameraByViewRef.current.get(viewKey);
        const savedCompatible =
          saved &&
          saved.width > 0 &&
          saved.height > 0 &&
          nextWidth / saved.width >= 0.5 &&
          nextWidth / saved.width <= 2 &&
          nextHeight / saved.height >= 0.5 &&
          nextHeight / saved.height <= 2;
        const restored = savedCompatible
          ? saved.camera
          : { zoom: 1, x: 0, y: 0 };
        cameraRef.current = restored;
        setCamera(restored);
      }
    }

    lastViewMetaRef.current = {
      id: viewKey,
      family: nextFamily,
      width: nextWidth,
      height: nextHeight,
      box,
    };
  }, [viewKey, box]);

  const visible = useMemo(
    () => [
      box[0] + box[2] / 2 - box[2] / camera.zoom / 2 + camera.x,
      box[1] + box[3] / 2 - box[3] / camera.zoom / 2 + camera.y,
      box[2] / camera.zoom,
      box[3] / camera.zoom,
    ],
    [box, camera],
  );

  const gridStep = useMemo(() => niceGridStep(visible[2]), [visible]);

  const hasDimensionPrimitives = useMemo(
    () =>
      Boolean(
        view?.primitives.some((primitive) => primitive.group === "dimensions"),
      ),
    [view],
  );

  const canEditDimensions = Boolean(
    editableDimensions &&
      !measureMode &&
      !generationRunning &&
      layers.dimensions &&
      view,
  );

  const viewDimensions = useMemo(
    () => extractViewDimensions(view),
    [view],
  );
  const viewDimensionMap = useMemo(
    () => new Map(viewDimensions.map((item) => [item.dim_key, item])),
    [viewDimensions],
  );
  const representativePrimitiveByDimKey = useMemo(() => {
    const map = new Map<string, DrawingPrimitive>();
    if (!view) return map;
    for (const primitive of view.primitives) {
      if (primitive.group !== "dimensions" || !primitive.dim_key) continue;
      if (!map.has(primitive.dim_key) || primitive.kind === "text") {
        map.set(primitive.dim_key, primitive);
      }
    }
    return map;
  }, [view]);

  // Keep selectedDimKey valid across mode/layer/view changes, while preserving it
  // across same-view refreshes where the stable dim_key remains present.
  useEffect(() => {
    if (!selectedDimKey) return;
    if (!canEditDimensions || !viewDimensionMap.has(selectedDimKey)) {
      setSelectedDimKey(null);
      setDraggingDimKey(null);
      setDimDragPreview(null);
    }
  }, [canEditDimensions, selectedDimKey, viewDimensionMap]);

  const selectedDim = useMemo(
    () =>
      canEditDimensions && selectedDimKey
        ? (viewDimensionMap.get(selectedDimKey) ?? null)
        : null,
    [canEditDimensions, selectedDimKey, viewDimensionMap],
  );

  const visualSvgDeltaByKey = useMemo(
    () =>
      editableDimensions
        ? computeVisualSvgDeltaMap(
            dimensionOffsets,
            renderedDimensionOffsets,
            dimDragPreview,
          )
        : new Map<string, SvgDelta>(),
    [
      editableDimensions,
      dimensionOffsets,
      renderedDimensionOffsets,
      dimDragPreview,
    ],
  );

  const effectiveSvgOffsetByKey = useMemo(
    () =>
      editableDimensions
        ? computeEffectiveSvgOffsetMap(dimensionOffsets, dimDragPreview)
        : new Map<string, SvgDelta>(),
    [editableDimensions, dimensionOffsets, dimDragPreview],
  );

  const radialPreviewByKey = useMemo(() => {
    const map = new Map<string, RadialPreview>();
    if (!canEditDimensions) return map;
    for (const dim of viewDimensions) {
      if (dim.dim_axis !== "radial") continue;
      const delta = visualSvgDeltaByKey.get(dim.dim_key);
      const effectiveOffset = effectiveSvgOffsetByKey.get(dim.dim_key) ?? null;
      const preview = computeViewDimensionRadialPreview(
        dim,
        delta,
        draggingDimKey === dim.dim_key,
        effectiveOffset,
      );
      if (preview) {
        map.set(dim.dim_key, preview);
      }
    }
    return map;
  }, [
    canEditDimensions,
    viewDimensions,
    visualSvgDeltaByKey,
    effectiveSvgOffsetByKey,
    draggingDimKey,
  ]);

  const activeViewOverlaps = useMemo(
    () =>
      canEditDimensions
        ? findViewDimensionOverlaps(
            viewDimensions,
            visualSvgDeltaByKey,
            TEXT_OVERLAP_MARGIN_MM,
            draggingDimKey,
            effectiveSvgOffsetByKey,
          )
        : [],
    [
      canEditDimensions,
      viewDimensions,
      visualSvgDeltaByKey,
      draggingDimKey,
      effectiveSvgOffsetByKey,
    ],
  );

  const sceneOverlaps = useMemo(
    () =>
      canEditDimensions
        ? findSceneDimensionOverlaps(
            scene,
            visualSvgDeltaByKey,
            TEXT_OVERLAP_MARGIN_MM,
            draggingDimKey,
            effectiveSvgOffsetByKey,
          )
        : [],
    [
      canEditDimensions,
      scene,
      visualSvgDeltaByKey,
      draggingDimKey,
      effectiveSvgOffsetByKey,
    ],
  );

  const collidingDimKeys = useMemo(() => {
    const keys = new Set<string>();
    for (const pair of activeViewOverlaps) {
      keys.add(pair.firstDimKey);
      keys.add(pair.secondDimKey);
    }
    return keys;
  }, [activeViewOverlaps]);

  // Precompute vertex & arc-center snap candidates for Measure Tool.
  const snapCandidates = useMemo<SnapCandidate[]>(() => {
    if (!view) return [];
    const seen = new Set<string>();
    const result: SnapCandidate[] = [];
    const add = (x: number, y: number, kind: "vertex" | "center") => {
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      const cellKey = `${kind}:${Math.round(x * 500)}:${Math.round(y * 500)}`;
      if (seen.has(cellKey)) return;
      seen.add(cellKey);
      result.push({ x, y, kind });
    };

    for (const primitive of view.primitives) {
      if (!layers[primitive.group]) continue;
      if (primitive.kind === "polyline" && primitive.group !== "dimensions") {
        const pts = primitive.points;
        if (pts.length > 0) {
          add(pts[0][0], pts[0][1], "vertex");
          add(pts[pts.length - 1][0], pts[pts.length - 1][1], "vertex");
          if (pts.length <= 10) {
            for (let i = 1; i < pts.length - 1; i += 1) {
              add(pts[i][0], pts[i][1], "vertex");
            }
          } else {
            const mid = pts[Math.floor(pts.length / 2)];
            add(mid[0], mid[1], "vertex");
          }
        }
        const center = primitiveCenter(primitive);
        if (center) {
          add(center.x, center.y, "center");
        }
      }
      if (primitive.defpoints?.length) {
        for (const dp of primitive.defpoints) {
          add(dp.x, dp.y, "vertex");
        }
      }
    }
    return result;
  }, [view, layers]);

  // Compute highlighted primitive keys from hover & external highlightRole/highlightGroup.
  const highlightState = useMemo(() => {
    const hoveredKey =
      hoveredPrimitive && !measureMode
        ? primitiveInspectKey(hoveredPrimitive)
        : null;
    const roleDimHandles = new Set<string>();
    const roleIds = new Set<string>();

    if (highlightRole && view) {
      for (const primitive of view.primitives) {
        if (rolesMatch(primitive.role, highlightRole)) {
          if (primitive.dim_handle) roleDimHandles.add(primitive.dim_handle);
          else roleIds.add(primitive.id);
        }
      }
    }

    const hasExternalRoleHighlight =
      roleDimHandles.size > 0 || roleIds.size > 0;
    const hasHighlight =
      Boolean(hoveredKey) ||
      hasExternalRoleHighlight ||
      Boolean(highlightGroup);

    const isHighlighted = (primitive: DrawingPrimitive): boolean => {
      if (hoveredKey && primitiveInspectKey(primitive) === hoveredKey) {
        return true;
      }
      if (
        primitive.dim_handle &&
        roleDimHandles.has(primitive.dim_handle)
      ) {
        return true;
      }
      if (roleIds.has(primitive.id)) return true;
      if (highlightGroup && primitive.group === highlightGroup) return true;
      return false;
    };

    const selectedInspectKey =
      selectedDim ? `dimkey:${selectedDim.dim_key}` : null;
    const highlightedDefpoints: DrawingPoint2D[] = [];
    if (view && (hoveredKey || hasExternalRoleHighlight)) {
      const seenDp = new Set<string>();
      for (const primitive of view.primitives) {
        if (!primitive.defpoints?.length) continue;
        if (!isHighlighted(primitive)) continue;
        // Selected dimensions render dedicated locked emerald green defpoints.
        if (
          selectedInspectKey &&
          primitiveInspectKey(primitive) === selectedInspectKey
        ) {
          continue;
        }
        for (const dp of primitive.defpoints) {
          if (!Number.isFinite(dp.x) || !Number.isFinite(dp.y)) continue;
          const k = `${Math.round(dp.x * 1000)}:${Math.round(dp.y * 1000)}`;
          if (!seenDp.has(k)) {
            seenDp.add(k);
            highlightedDefpoints.push(dp);
          }
        }
      }
    }

    return {
      hasHighlight,
      isHighlighted,
      highlightedDefpoints,
    };
  }, [hoveredPrimitive, measureMode, highlightRole, highlightGroup, view, selectedDim]);

  const zoomAt = useCallback(
    (factor: number, clientX?: number, clientY?: number) => {
      const previous = cameraRef.current;
      const nextZoom = Math.max(0.25, Math.min(12, previous.zoom * factor));
      let x = previous.x;
      let y = previous.y;
      if (clientX != null && clientY != null && svg.current) {
        const matrix = svg.current.getScreenCTM();
        if (matrix) {
          const point = new DOMPoint(clientX, clientY).matrixTransform(
            matrix.inverse(),
          );
          const centerX = box[0] + box[2] / 2 + previous.x;
          const centerY = box[1] + box[3] / 2 + previous.y;
          const width = box[2] / previous.zoom;
          const height = box[3] / previous.zoom;
          const fractionX = (point.x - (centerX - width / 2)) / width;
          const fractionY = (point.y - (centerY - height / 2)) / height;
          const nextWidth = box[2] / nextZoom;
          const nextHeight = box[3] / nextZoom;
          x =
            point.x + (0.5 - fractionX) * nextWidth - (box[0] + box[2] / 2);
          y =
            point.y + (0.5 - fractionY) * nextHeight - (box[1] + box[3] / 2);
        }
      }
      const next = { zoom: nextZoom, x, y };
      cameraRef.current = next;
      setCamera(next);
      setAnnouncement(`缩放 ${Math.round(next.zoom * 100)}%`);
    },
    [box],
  );

  const zoom = useCallback((factor: number) => zoomAt(factor), [zoomAt]);

  const panBy = useCallback(
    (fractionX: number, fractionY: number) => {
      const previous = cameraRef.current;
      const next: Camera = {
        ...previous,
        x: previous.x + (box[2] / previous.zoom) * fractionX,
        y: previous.y + (box[3] / previous.zoom) * fractionY,
      };
      cameraRef.current = next;
      setCamera(next);
    },
    [box],
  );

  const fit = useCallback(() => {
    const next = { zoom: 1, x: 0, y: 0 };
    cameraRef.current = next;
    setCamera(next);
    setLayers((previous) => ({ ...previous, dimensions: true }));
    setAnnouncement("已适应画布，显示全部尺寸");
  }, []);

  const fitCavity = useCallback(() => {
    // Fit the existing CAD points; no product dimensions are calculated here.
    const cavity =
      view?.primitives.filter(
        (primitive) =>
          primitive.group === "cavity" && primitive.kind === "polyline",
      ) ?? [];
    const curved = cavity.filter(
      (primitive) =>
        primitive.kind === "polyline" && primitive.points.length > 2,
    );
    const points = (curved.length ? curved : cavity)
      .flatMap((primitive) =>
        primitive.kind === "polyline" ? primitive.points : [],
      )
      .filter(finite);
    if (!points.length) {
      fit();
      return;
    }
    const xs = points.map((point) => point[0]);
    const ys = points.map((point) => point[1]);
    const left = Math.min(...xs);
    const right = Math.max(...xs);
    const top = Math.min(...ys);
    const bottom = Math.max(...ys);
    const padding = Math.max(right - left, bottom - top, 0.01) * 0.3;
    const next = {
      zoom: Math.max(
        0.25,
        Math.min(
          12,
          box[2] / (right - left + padding * 2),
          box[3] / (bottom - top + padding * 2),
        ),
      ),
      x: (left + right - box[2]) / 2 - box[0],
      y: (top + bottom - box[3]) / 2 - box[1],
    };
    cameraRef.current = next;
    setCamera(next);
    setLayers((previous) => ({ ...previous, dimensions: false }));
    setAnnouncement("已放大实际型腔与避空，尺寸层已隐藏，点击顶部提示可恢复");
  }, [box, fit, view]);

  const toggleMeasureMode = useCallback(() => {
    setMeasureMode((previous) => {
      const next = !previous;
      if (!next) {
        setMeasureStart(null);
        setMeasureEnd(null);
        setMeasureHover(null);
      } else {
        setHoveredPrimitive(null);
        setSelectedDimKey(null);
        setDraggingDimKey(null);
        setDimDragPreview(null);
        if (drag.current?.mode === "dim-drag") {
          drag.current = null;
        }
      }
      setAnnouncement(next ? "已开启两点测量工具" : "已关闭两点测量工具");
      return next;
    });
  }, []);

  const clearMeasurement = useCallback(() => {
    setMeasureStart(null);
    setMeasureEnd(null);
    setAnnouncement("已清除测量");
  }, []);

  const toggleCanvasTheme = useCallback(() => {
    setCanvasTheme((previous) => {
      const next: CanvasTheme = previous === "dark" ? "light" : "dark";
      writeStoredString("canvas-theme", next);
      setAnnouncement(next === "light" ? "已切换白底蓝图视图" : "已切换深色模型空间");
      return next;
    });
  }, []);

  const copyViewPng = useCallback(async () => {
    const svgNode = svg.current;
    const panelNode = panelRef.current;
    if (!svgNode || !panelNode || !view) return;

    try {
      const computed = getComputedStyle(panelNode);
      const tokenNames = [
        "--cad-bg",
        "--cad-bg-deep",
        "--cad-outline",
        "--cad-cavity",
        "--cad-dimensions",
        "--cad-center",
        "--cad-grid",
        "--cad-text",
        "--accent",
      ];
      const resolvedTokens = new Map<string, string>();
      for (const token of tokenNames) {
        const value = computed.getPropertyValue(token).trim();
        if (value) resolvedTokens.set(token, value);
      }
      const bgFill = resolvedTokens.get("--cad-bg") ?? "#0f1c26";

      const rect = svgNode.getBoundingClientRect();
      const baseWidth = Math.max(Math.round(rect.width), 800);
      const baseHeight = Math.max(Math.round(rect.height), 540);
      const scale = Math.min(2, window.devicePixelRatio || 2);
      const outWidth = Math.min(2400, Math.round(baseWidth * scale));
      const outHeight = Math.min(1800, Math.round(baseHeight * scale));

      const clone = svgNode.cloneNode(true) as SVGSVGElement;
      clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
      clone.setAttribute("width", String(outWidth));
      clone.setAttribute("height", String(outHeight));
      clone.style.fontFamily =
        getComputedStyle(svgNode).fontFamily || "monospace, sans-serif";
      clone
        .querySelectorAll(
          '[data-hit-target="true"], [data-draft-overlay="true"], [data-ui-overlay="true"]',
        )
        .forEach((node) => node.remove());
      clone
        .querySelectorAll(".is-dim-selected, .is-dim-colliding")
        .forEach((node) => {
          node.classList.remove("is-dim-selected", "is-dim-colliding");
          if (node.tagName.toLowerCase() === "text") {
            node.setAttribute("fill", "var(--cad-dimensions)");
          } else {
            node.querySelectorAll("polyline").forEach((poly) => {
              poly.setAttribute("stroke", "var(--cad-dimensions)");
            });
          }
        });

      const bgRect = document.createElementNS(
        "http://www.w3.org/2000/svg",
        "rect",
      );
      bgRect.setAttribute("x", String(visible[0]));
      bgRect.setAttribute("y", String(visible[1]));
      bgRect.setAttribute("width", String(visible[2]));
      bgRect.setAttribute("height", String(visible[3]));
      bgRect.setAttribute("fill", bgFill);
      clone.insertBefore(bgRect, clone.firstChild);

      const serialized = resolveSvgCssVars(
        new XMLSerializer().serializeToString(clone),
        resolvedTokens,
      );
      const image = await loadSvgImageFromDataUri(serialized);

      const canvas = document.createElement("canvas");
      canvas.width = outWidth;
      canvas.height = outHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("画布上下文不可用");
      ctx.fillStyle = bgFill;
      ctx.fillRect(0, 0, outWidth, outHeight);
      ctx.drawImage(image, 0, 0, outWidth, outHeight);

      const pngBlob = await new Promise<Blob>((resolve, reject) => {
        canvas.toBlob(
          (blob) =>
            blob ? resolve(blob) : reject(new Error("PNG 编码失败")),
          "image/png",
        );
      });

      const filename = `guide-${taskId ?? "preview"}-${view.id}.png`;
      const isTauriEnv =
        typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
      const delivery = await deliverPngExport({
        pngBlob,
        filename,
        getPngDataUrl: () => canvas.toDataURL("image/png"),
        nativeSave: isTauriEnv
          ? async (defaultPath, bytes) => {
              const target = await save({
                defaultPath,
                filters: [{ name: "PNG 图像", extensions: ["png"] }],
              });
              if (!target) return false;
              await writeFile(target, bytes);
              return true;
            }
          : undefined,
      });

      if (delivery === "cancelled") {
        return;
      }

      const msg =
        delivery === "clipboard"
          ? "已复制视图 PNG"
          : delivery === "saved"
            ? "已保存视图 PNG"
            : "已下载视图 PNG";
      setCopiedPng(true);
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
      copiedTimer.current = setTimeout(() => setCopiedPng(false), 1500);
      setAnnouncement(msg);
      onNotify?.(msg, "success");
    } catch {
      const msg = "导出视图 PNG 失败";
      setAnnouncement(msg);
      onNotify?.(msg, "error");
    }
  }, [onNotify, taskId, view, visible]);

  // Wheel zoom (non-passive so preventDefault suppresses scroll).
  useEffect(() => {
    const node = svg.current;
    if (!node) return;
    const wheel = (event: WheelEvent) => {
      event.preventDefault();
      const factor = Math.min(
        2,
        Math.max(
          0.5,
          Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015)),
        ),
      );
      zoomAt(factor, event.clientX, event.clientY);
    };
    node.addEventListener("wheel", wheel, { passive: false });
    return () => node.removeEventListener("wheel", wheel);
  }, [viewKey, zoomAt]);

  // Non-input canvas shortcuts: M (measure), F (fit cavity), 0 (fit all), 1-5 (views),
  // plus direct-manipulation dimension micro-nudge (Arrows, Delete/Backspace, Esc, Cmd/Ctrl+Z).
  useEffect(() => {
    if (!view || !scene) return;
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      if (isEditableEventTarget(event.target)) return;
      if (document.querySelector("dialog[open]")) return;
      if (document.querySelector(".task-detail-layer.is-visible")) return;
      if (panelRef.current?.closest("[hidden], .is-hidden")) return;

      // Cmd/Ctrl+Z: undo last dimension reposition when editable.
      if (
        canEditDimensions &&
        (event.metaKey || event.ctrlKey) &&
        !event.shiftKey &&
        !event.altKey &&
        event.key.toLowerCase() === "z"
      ) {
        if (canUndoDimensionOffsets && !dimensionLayoutSaving) {
          event.preventDefault();
          onUndoDimensionOffsets?.();
          setAnnouncement("已撤销上一步标注位置调整");
        }
        return;
      }

      if (event.metaKey || event.ctrlKey) {
        return;
      }

      if (event.key === "Escape") {
        if (measureMode) {
          event.preventDefault();
          if (measureStart || measureEnd) {
            clearMeasurement();
          } else {
            setMeasureMode(false);
            setMeasureHover(null);
            setAnnouncement("已关闭两点测量工具");
          }
          return;
        }
        if (
          selectedDimKey !== null ||
          draggingDimKey !== null ||
          dimDragPreview !== null ||
          Boolean(highlightRole) ||
          Boolean(highlightGroup) ||
          hoveredPrimitive !== null
        ) {
          event.preventDefault();
          if (drag.current?.mode === "dim-drag") {
            drag.current = null;
          }
          setSelectedDimKey(null);
          setDraggingDimKey(null);
          setDimDragPreview(null);
          setHoveredPrimitive(null);
          onSelectRole?.(null);
          setAnnouncement("已取消选中与高亮");
          return;
        }
        return;
      }

      // Keyboard micro-nudge & reset while a dimension is selected.
      if (canEditDimensions && selectedDim && !dimensionLayoutSaving) {
        if (
          event.key === "ArrowLeft" ||
          event.key === "ArrowRight" ||
          event.key === "ArrowUp" ||
          event.key === "ArrowDown"
        ) {
          event.preventDefault();
          const step = event.altKey
            ? DIM_NUDGE_FINE_MM
            : event.shiftKey
              ? DIM_NUDGE_COARSE_MM
              : DIM_NUDGE_NORMAL_MM;
          const stepDx =
            event.key === "ArrowLeft"
              ? -step
              : event.key === "ArrowRight"
                ? step
                : 0;
          const stepDy =
            event.key === "ArrowUp"
              ? step
              : event.key === "ArrowDown"
                ? -step
                : 0;
          const nextOffsets = nudgeDimensionOffset(
            dimensionOffsets,
            selectedDim,
            stepDx,
            stepDy,
          );
          onChangeDimensionOffsets?.(nextOffsets);
          const updated = getOffsetForDimKey(nextOffsets, selectedDim.dim_key);
          setAnnouncement(
            `已微调标注 ${selectedDim.display_text}：ΔX ${formatSignedDelta(updated.dx)} mm，ΔY ${formatSignedDelta(updated.dy)} mm`,
          );
          return;
        }
        if (
          (event.key === "Delete" || event.key === "Backspace") &&
          !event.altKey
        ) {
          event.preventDefault();
          const nextOffsets = removeDimensionOffset(
            dimensionOffsets,
            selectedDim.dim_key,
          );
          onChangeDimensionOffsets?.(nextOffsets);
          setAnnouncement(`已复位标注 ${selectedDim.display_text} 位置`);
          return;
        }
      }

      if (event.altKey) return;

      const lower = event.key.toLowerCase();
      if (lower === "m") {
        event.preventDefault();
        toggleMeasureMode();
        return;
      }
      if (lower === "f") {
        event.preventDefault();
        if (view.id.startsWith("section_")) fitCavity();
        else fit();
        return;
      }
      if (event.key === "0") {
        event.preventDefault();
        fit();
        return;
      }
      if (/^[1-5]$/.test(event.key)) {
        const targetView = scene.views[Number(event.key) - 1];
        if (targetView) {
          event.preventDefault();
          setViewId(targetView.id);
          setAnnouncement(`切换视图：${targetView.label}`);
        }
        return;
      }
    };
    window.addEventListener("keydown", onGlobalKeyDown);
    return () => window.removeEventListener("keydown", onGlobalKeyDown);
  }, [
    canEditDimensions,
    canUndoDimensionOffsets,
    clearMeasurement,
    dimDragPreview,
    dimensionLayoutSaving,
    dimensionOffsets,
    draggingDimKey,
    fit,
    fitCavity,
    highlightGroup,
    highlightRole,
    hoveredPrimitive,
    measureEnd,
    measureMode,
    measureStart,
    onChangeDimensionOffsets,
    onSelectRole,
    onUndoDimensionOffsets,
    scene,
    selectedDim,
    selectedDimKey,
    toggleMeasureMode,
    view,
  ]);

  const toggleLayer = (group: Group) => {
    setLayers((previous) => ({ ...previous, [group]: !previous[group] }));
  };

  const resolveMeasurePoint = useCallback(
    (svgX: number, svgY: number): MeasureHoverState => {
      const node = svg.current;
      const rect = node?.getBoundingClientRect();
      const pxToSvg =
        rect && rect.width > 0 ? visible[2] / rect.width : visible[2] / 800;
      const maxDist = Math.max(0.05, pxToSvg * SNAP_RADIUS_PX);
      const maxDistSq = maxDist * maxDist;

      let best: SnapCandidate | null = null;
      let bestDistSq = maxDistSq;
      for (const candidate of snapCandidates) {
        const dx = candidate.x - svgX;
        const dy = candidate.y - svgY;
        const distSq = dx * dx + dy * dy;
        if (distSq <= bestDistSq) {
          bestDistSq = distSq;
          best = candidate;
        }
      }
      if (best) {
        return {
          point: [best.x, best.y],
          snapped: true,
          snapKind: best.kind,
        };
      }
      return { point: [svgX, svgY], snapped: false };
    },
    [snapCandidates, visible],
  );

  // Active measurement geometry (either locked A->B or live A->hover).
  const activeMeasureTarget = measureEnd ?? measureHover?.point ?? null;
  const measurement = useMemo(() => {
    if (!measureStart || !activeMeasureTarget) return null;
    const dx = activeMeasureTarget[0] - measureStart[0];
    // Convert SVG Y-down to true CAD Y-up delta.
    const dy = -activeMeasureTarget[1] - -measureStart[1];
    const distance = Math.hypot(dx, dy);
    return {
      start: measureStart,
      end: activeMeasureTarget,
      dx,
      dy,
      distance,
      locked: Boolean(measureEnd),
    };
  }, [measureStart, activeMeasureTarget, measureEnd]);

  const inspectSummary = useMemo<{
    title: string;
    detail: string | null;
    auditOk: boolean | null;
    auditTitle: string | null;
    warning?: string | null;
  } | null>(() => {
    if (measureMode) return null;

    if (canEditDimensions && dimDragPreview) {
      const dim = viewDimensionMap.get(dimDragPreview.dimKey);
      if (dim) {
        const roleLabel = dim.role
          ? (ROLE_LABELS[dim.role] ?? dim.role)
          : null;
        const overlaps = getOverlapsForDimKey(activeViewOverlaps, dim.dim_key);
        const warning =
          overlaps.length > 0 ? `与 ${overlaps[0].otherText} 重叠` : null;
        const modeTags: string[] = [];
        if (
          dimDragPreview.parallelUnlocked &&
          (dim.dim_axis === "x" || dim.dim_axis === "y")
        ) {
          modeTags.push("Shift 滑文字");
        }
        if (dimDragPreview.fine) {
          modeTags.push("0.1mm");
        }
        const modeSuffix = modeTags.length ? ` (${modeTags.join(" · ")})` : "";
        const deltaText = `ΔX ${formatSignedDelta(dimDragPreview.dx)} · ΔY ${formatSignedDelta(dimDragPreview.dy)} mm${modeSuffix}`;
        return {
          title: roleLabel ?? dim.display_text,
          detail: roleLabel ? `${dim.display_text} · ${deltaText}` : deltaText,
          auditOk: dim.audit_ok,
          auditTitle:
            dim.point_error !== null
              ? `定义点偏差 ${dim.point_error.toFixed(4)} mm`
              : null,
          warning,
        };
      }
    }

    if (
      canEditDimensions &&
      hoveredPrimitive &&
      hoveredPrimitive.group === "dimensions" &&
      hoveredPrimitive.dim_key
    ) {
      const dim = viewDimensionMap.get(hoveredPrimitive.dim_key);
      if (dim) {
        const roleLabel = dim.role
          ? (ROLE_LABELS[dim.role] ?? dim.role)
          : null;
        const overlaps = getOverlapsForDimKey(activeViewOverlaps, dim.dim_key);
        const warning =
          overlaps.length > 0 ? `与 ${overlaps[0].otherText} 重叠` : null;
        const hint =
          dim.dim_key === selectedDimKey
            ? dim.dim_axis === "radial"
              ? "拖动折线引出位置"
              : "拖动调远近 · Shift 滑文字"
            : "点击选中微调";
        return {
          title: roleLabel ?? "尺寸",
          detail: [dim.display_text, warning ? null : hint]
            .filter(Boolean)
            .join(" · "),
          auditOk: dim.audit_ok,
          auditTitle:
            dim.point_error !== null
              ? `定义点偏差 ${dim.point_error.toFixed(4)} mm`
              : null,
          warning,
        };
      }
    }

    if (canEditDimensions && selectedDim) {
      const selectedOverlaps = getOverlapsForDimKey(
        activeViewOverlaps,
        selectedDim.dim_key,
      );
      if (selectedOverlaps.length > 0) {
        const roleLabel = selectedDim.role
          ? (ROLE_LABELS[selectedDim.role] ?? selectedDim.role)
          : null;
        return {
          title: roleLabel ?? selectedDim.display_text,
          detail: roleLabel ? selectedDim.display_text : null,
          auditOk: selectedDim.audit_ok,
          auditTitle:
            selectedDim.point_error !== null
              ? `定义点偏差 ${selectedDim.point_error.toFixed(4)} mm`
              : null,
          warning: `与 ${selectedOverlaps[0].otherText} 重叠`,
        };
      }
    }

    return hoveredPrimitive ? buildInspectSummary(hoveredPrimitive) : null;
  }, [
    activeViewOverlaps,
    canEditDimensions,
    dimDragPreview,
    hoveredPrimitive,
    measureMode,
    selectedDim,
    selectedDimKey,
    viewDimensionMap,
  ]);

  const markerUnit = Math.max(visible[2] / 160, 0.02);
  const visibleRef = useRef(visible);
  visibleRef.current = visible;
  const groups = GROUP_LABELS.map(([id]) => id);
  const sourceMeta = scene ? SOURCE_META[scene.source] : null;
  const measureStroke = canvasTheme === "light" ? "#b45309" : "#f59e0b";

  const draftingPhase = useMemo(
    () =>
      mapGenerationStageToDraftingPhase(
        generationStage,
        generationRunning,
        generationFailed,
      ),
    [generationStage, generationRunning, generationFailed],
  );
  const isDwgExporting = generationRunning && draftingPhase === "dwg_export";

  // Geometry bounds for Scheme A perimeter trace & corner registration brackets.
  const geomBounds = useMemo<[number, number, number, number]>(() => {
    const b = view?.bounds;
    if (b && finite(b) && b[2] > b[0] && b[3] > b[1]) {
      return [b[0], b[1], b[2] - b[0], b[3] - b[1]];
    }
    return [box[0], box[1], box[2], box[3]];
  }, [view, box]);

  const draftFrameGeometry = useMemo(() => {
    const [minX, minY, rawW, rawH] = geomBounds;
    const pad = Math.max(rawW, rawH) * 0.11;
    const fx0 = minX - pad * 0.45;
    const fy0 = minY - pad * 0.45;
    const fw = rawW + pad * 0.9;
    const fh = rawH + pad * 0.9;
    const frameD = `M ${fx0} ${fy0} H ${fx0 + fw} V ${fy0 + fh} H ${fx0} Z`;

    const tick = Math.min(rawW, rawH) * 0.085;
    const inset = pad * 0.25;
    const x0 = minX - inset;
    const y0 = minY - inset;
    const x1 = minX + rawW + inset;
    const y1 = minY + rawH + inset;
    const corners = [
      `M ${x0} ${y0 + tick} L ${x0} ${y0} L ${x0 + tick} ${y0}`,
      `M ${x1 - tick} ${y0} L ${x1} ${y0} L ${x1} ${y0 + tick}`,
      `M ${x1} ${y1 - tick} L ${x1} ${y1} L ${x1 - tick} ${y1}`,
      `M ${x0 + tick} ${y1} L ${x0} ${y1} L ${x0} ${y1 - tick}`,
    ];
    return { fx0, fy0, frameD, corners };
  }, [geomBounds]);

  // Real DXF defpoints deduplicated for Scheme A validation lock-in.
  const uniqueDefpoints = useMemo<DrawingPoint2D[]>(() => {
    if (!draftVisualsMounted || !view) return [];
    const seen = new Set<string>();
    const points: DrawingPoint2D[] = [];
    for (const primitive of view.primitives) {
      if (!primitive.defpoints?.length) continue;
      for (const dp of primitive.defpoints) {
        if (!Number.isFinite(dp.x) || !Number.isFinite(dp.y)) continue;
        const key = `${Math.round(dp.x * 1000)}:${Math.round(dp.y * 1000)}`;
        if (seen.has(key)) continue;
        seen.add(key);
        points.push({ x: dp.x, y: dp.y });
      }
    }
    return points;
  }, [draftVisualsMounted, view]);

  // Center polylines & dedicated SVG mask IDs so dash-dot centerlines draft cleanly.
  const centerMaskEntries = useMemo(() => {
    if (!draftVisualsMounted || !view) {
      return {
        items: [] as Array<{ id: string; maskId: string; pointsAttr: string }>,
        idMap: new Map<string, string>(),
      };
    }
    const items: Array<{ id: string; maskId: string; pointsAttr: string }> = [];
    const idMap = new Map<string, string>();
    let index = 0;
    for (const primitive of view.primitives) {
      if (
        primitive.group === "center" &&
        primitive.kind === "polyline" &&
        primitive.points.length >= 2 &&
        primitive.points.every(finite)
      ) {
        const maskId = `${gridId}-cmask-${index++}`;
        const pointsAttr = primitive.points.map((pt) => pt.join(",")).join(" ");
        items.push({ id: primitive.id, maskId, pointsAttr });
        idMap.set(primitive.id, maskId);
      }
    }
    return { items, idMap };
  }, [draftVisualsMounted, view, gridId]);

  // Honest wall-clock elapsed seconds during real DWG export stage (zero fake percentages).
  useEffect(() => {
    if (!isDwgExporting) {
      setDwgElapsedSec(0);
      return;
    }
    const startedAt = performance.now();
    setDwgElapsedSec(0);
    const timer = setInterval(() => {
      setDwgElapsedSec((performance.now() - startedAt) / 1000);
    }, 100);
    return () => clearInterval(timer);
  }, [isDwgExporting]);

  // Lifecycle transition: start drafting session / immediate U02-04 convergence / failure halt.
  useLayoutEffect(() => {
    const svgNode = svg.current;

    if (generationRunning) {
      if (!wasRunningRef.current) {
        convergeCtxRef.current?.kill();
        convergeCtxRef.current = null;
        draftCtxRef.current?.revert();
        draftCtxRef.current = null;
        stageOverlaysCtxsRef.current.forEach((ctx) => ctx.revert());
        stageOverlaysCtxsRef.current = [];
        dwgCtxRef.current?.revert();
        dwgCtxRef.current = null;
        clearInlineDraftStyles(svgNode);

        wasRunningRef.current = true;
        sessionDraftedRef.current = false;
        sessionViewIdRef.current = viewKey;
        sessionDefpointsLockedRef.current = false;
        sessionPromotionConfirmedRef.current = false;
        setDraftVisualsMounted(true);
      }
      return;
    }

    // Immediate halt when generation failed (whether running previously or already failed).
    if (generationFailed) {
      wasRunningRef.current = false;
      sessionDraftedRef.current = false;
      dwgCtxRef.current?.revert();
      dwgCtxRef.current = null;
      stageOverlaysCtxsRef.current.forEach((ctx) => ctx.kill());
      stageOverlaysCtxsRef.current = [];
      draftCtxRef.current?.kill();
      draftCtxRef.current = null;
      convergeCtxRef.current?.kill();
      convergeCtxRef.current = null;
      clearInlineDraftStyles(svgNode);
      setDraftVisualsMounted(false);
      return;
    }

    // Immediate Interruptible Convergence (U02-04): generationRunning flipped true -> false.
    if (wasRunningRef.current) {
      wasRunningRef.current = false;
      dwgCtxRef.current?.revert();
      dwgCtxRef.current = null;
      // Stop running drafting timelines IN PLACE (do not revert) so we converge from live progress!
      draftCtxRef.current?.kill();
      draftCtxRef.current = null;
      stageOverlaysCtxsRef.current.forEach((ctx) => ctx.kill());
      stageOverlaysCtxsRef.current = [];

      if (!svgNode) {
        setDraftVisualsMounted(false);
        return;
      }

      const dur = prefersReducedMotion()
        ? SCHEME_A_TIMINGS.reducedConvergeDuration
        : SCHEME_A_TIMINGS.convergeDuration;

      convergeCtxRef.current?.kill();
      convergeCtxRef.current = gsap.context(() => {
        const tl = gsap.timeline({
          onComplete: () => {
            clearInlineDraftStyles(svgNode);
            setDraftVisualsMounted(false);
          },
        });

        const strokes = Array.from(
          svgNode.querySelectorAll<SVGPolylineElement>(
            'polyline[data-cad-stroke="true"]',
          ),
        );
        const maskLines = Array.from(
          svgNode.querySelectorAll<SVGPolylineElement>(
            'polyline[data-center-mask-line="true"]',
          ),
        );
        const partialLines = [...strokes, ...maskLines].filter(
          (el) =>
            el.style.strokeDashoffset !== "" &&
            Math.abs(parseFloat(el.style.strokeDashoffset)) > 0.001,
        );
        if (partialLines.length) {
          tl.to(
            partialLines,
            { strokeDashoffset: 0, duration: dur, ease: "power2.out" },
            0,
          );
        }

        const fadedTexts = Array.from(
          svgNode.querySelectorAll<SVGTextElement>('text[data-cad-text="true"]'),
        ).filter((el) => el.style.opacity !== "");
        if (fadedTexts.length) {
          tl.to(fadedTexts, { opacity: 1, duration: dur, ease: "power2.out" }, 0);
        }

        const fadedGroups = Array.from(
          svgNode.querySelectorAll<SVGGElement>("g[data-cad-group]"),
        ).filter((el) => el.style.opacity !== "");
        if (fadedGroups.length) {
          tl.to(
            fadedGroups,
            { opacity: 1, duration: dur, ease: "power2.out" },
            0,
          );
        }

        const overlays = [
          penCursorRef.current,
          dwgOverlayRef.current,
          datumCornerRef.current,
          draftDefpointsRef.current,
        ].filter((el): el is SVGGElement => Boolean(el));
        if (overlays.length) {
          tl.to(overlays, { opacity: 0, duration: 0.08, ease: "power2.out" }, 0);
        }
        if (tl.duration() === 0) {
          clearInlineDraftStyles(svgNode);
          setDraftVisualsMounted(false);
        }
      }, svgNode);
    }
  }, [generationRunning, generationFailed, viewKey]);

  // Scheme A Blueprint Pen Draft timeline: runs ONCE per active generation session
  // (never replays on zoom, pan, layer toggle, or view switch).
  useLayoutEffect(() => {
    const svgNode = svg.current;
    if (!generationRunning || !draftVisualsMounted || !svgNode || !viewKey) {
      return;
    }

    // If user switches view tab mid-generation, settle cleanly instead of replaying pen draft.
    if (sessionDraftedRef.current) {
      if (sessionViewIdRef.current !== viewKey) {
        sessionViewIdRef.current = viewKey;
        draftCtxRef.current?.kill();
        draftCtxRef.current = null;
        clearInlineDraftStyles(svgNode);
        if (penCursorRef.current) {
          gsap.set(penCursorRef.current, { opacity: 0 });
        }
      }
      return;
    }

    sessionDraftedRef.current = true;
    sessionViewIdRef.current = viewKey;

    const rect = svgNode.getBoundingClientRect();
    const pxW = Math.max(rect.width || 800, 320);
    const pxH = Math.max(rect.height || 520, 260);
    const curVisible = visibleRef.current;
    const mmPerPx = Math.max(curVisible[2] / pxW, curVisible[3] / pxH);

    draftCtxRef.current?.revert();
    draftCtxRef.current = gsap.context(() => {
      if (prefersReducedMotion()) {
        const layerGroups = Array.from(
          svgNode.querySelectorAll<SVGGElement>("g[data-cad-group]"),
        );
        if (layerGroups.length) {
          gsap.fromTo(
            layerGroups,
            { opacity: 0.28 },
            {
              opacity: 1,
              duration: SCHEME_A_TIMINGS.reducedOpacityDuration,
              ease: "power2.out",
              clearProps: "opacity",
            },
          );
        }
        return;
      }

      const prepStrokes = (nodes: SVGPolylineElement[]) =>
        nodes.map((poly) => {
          const len = safeGeometryLength(poly);
          const baseWeight =
            parseFloat(poly.dataset.baseWeight ?? "1.15") || 1.15;
          gsap.set(poly, {
            vectorEffect: "none",
            strokeWidth: baseWeight * mmPerPx,
            strokeDasharray: `${len} ${len}`,
            strokeDashoffset: len,
          });
          return { poly, len };
        });

      const restoreStrokes = (items: Array<{ poly: SVGPolylineElement }>) => {
        if (!items.length) return;
        gsap.set(
          items.map((item) => item.poly),
          {
            clearProps:
              "strokeDasharray,strokeDashoffset,vectorEffect,strokeWidth",
          },
        );
      };

      const outlineLines = Array.from(
        svgNode.querySelectorAll<SVGPolylineElement>(
          'g[data-cad-group="outline"] polyline[data-cad-stroke="true"]',
        ),
      );
      const centerLines = Array.from(
        svgNode.querySelectorAll<SVGPolylineElement>(
          'g[data-cad-group="center"] polyline[data-cad-stroke="true"]',
        ),
      );
      const centerMaskLines = Array.from(
        svgNode.querySelectorAll<SVGPolylineElement>(
          'polyline[data-center-mask-line="true"]',
        ),
      );
      const cavityLines = Array.from(
        svgNode.querySelectorAll<SVGPolylineElement>(
          'g[data-cad-group="cavity"] polyline[data-cad-stroke="true"]',
        ),
      );
      const dimLines = Array.from(
        svgNode.querySelectorAll<SVGPolylineElement>(
          'g[data-cad-group="dimensions"] polyline[data-cad-stroke="true"]',
        ),
      );
      const dimTexts = Array.from(
        svgNode.querySelectorAll<SVGTextElement>(
          'g[data-cad-group="dimensions"] text[data-cad-text="true"]',
        ),
      );

      const outlineItems = prepStrokes(outlineLines);
      const cavityItems = prepStrokes(cavityLines);
      const dimItems = prepStrokes(dimLines);
      const centerMaskItems = centerMaskLines.map((maskLine) => {
        const len = safeGeometryLength(maskLine);
        gsap.set(maskLine, {
          strokeDasharray: `${len} ${len}`,
          strokeDashoffset: len,
        });
        return { poly: maskLine, len };
      });
      if (centerMaskItems.length) {
        centerLines.forEach((centerLine) => {
          const mid = centerLine.dataset.centerMaskId;
          if (mid) centerLine.setAttribute("mask", `url(#${mid})`);
        });
      }
      if (dimTexts.length) {
        gsap.set(dimTexts, { opacity: 0 });
      }

      const tl = gsap.timeline();

      // 1. Machine outline pen draft
      if (outlineItems.length) {
        tl.to(
          outlineItems.map((item) => item.poly),
          {
            strokeDashoffset: 0,
            duration: SCHEME_A_TIMINGS.outlineDuration,
            stagger: SCHEME_A_TIMINGS.outlineStagger,
            ease: "power2.out",
            onComplete: () => restoreStrokes(outlineItems),
          },
          0,
        );
      }

      // 2. Masked dash-dot centerlines (preserves crisp dash-dot pattern!)
      if (centerMaskItems.length) {
        tl.to(
          centerMaskItems.map((item) => item.poly),
          {
            strokeDashoffset: 0,
            duration: SCHEME_A_TIMINGS.centerDuration,
            stagger: SCHEME_A_TIMINGS.centerStagger,
            ease: "power2.inOut",
            onComplete: () => {
              centerLines.forEach((line) => line.removeAttribute("mask"));
              gsap.set(
                centerMaskItems.map((item) => item.poly),
                { clearProps: "strokeDasharray,strokeDashoffset" },
              );
            },
          },
          SCHEME_A_TIMINGS.centerDelay,
        );
      }

      // 3. 6-arc relief cavity + subtle drafting crosshair cursor
      if (cavityItems.length) {
        const lead = cavityItems.reduce(
          (best, cur) => (cur.len > best.len ? cur : best),
          cavityItems[0],
        );
        const penNode = penCursorRef.current;
        if (penNode && lead) {
          const proxy = { t: 0 };
          tl.call(
            () => {
              try {
                const startPt = lead.poly.getPointAtLength(0);
                penNode.setAttribute(
                  "transform",
                  `translate(${startPt.x} ${startPt.y})`,
                );
              } catch {
                // Ignore if path length unavailable in synthetic DOM.
              }
              gsap.set(penNode, { opacity: 0.9 });
            },
            undefined,
            SCHEME_A_TIMINGS.cavityDelay,
          );
          tl.to(
            proxy,
            {
              t: 1,
              duration: SCHEME_A_TIMINGS.penCursorDuration,
              ease: "power2.inOut",
              onUpdate: () => {
                try {
                  const pt = lead.poly.getPointAtLength(proxy.t * lead.len);
                  penNode.setAttribute("transform", `translate(${pt.x} ${pt.y})`);
                } catch {
                  // Ignore synthetic DOM errors.
                }
              },
            },
            SCHEME_A_TIMINGS.cavityDelay,
          );
          tl.to(
            penNode,
            {
              opacity: 0,
              duration: SCHEME_A_TIMINGS.penCursorFadeOut,
              ease: "power2.out",
            },
            SCHEME_A_TIMINGS.cavityDelay + SCHEME_A_TIMINGS.penCursorDuration,
          );
        }

        tl.to(
          cavityItems.map((item) => item.poly),
          {
            strokeDashoffset: 0,
            duration: SCHEME_A_TIMINGS.cavityDuration,
            stagger: SCHEME_A_TIMINGS.cavityStagger,
            ease: "power2.inOut",
            onComplete: () => restoreStrokes(cavityItems),
          },
          SCHEME_A_TIMINGS.cavityDelay,
        );
      }

      // 4. Bound dimensions stroke + text fade
      if (dimItems.length) {
        tl.to(
          dimItems.map((item) => item.poly),
          {
            strokeDashoffset: 0,
            duration: SCHEME_A_TIMINGS.dimensionsStrokeDuration,
            stagger: {
              amount: SCHEME_A_TIMINGS.dimensionsStrokeStaggerAmount,
              from: "start",
            },
            ease: "power2.out",
            onComplete: () => restoreStrokes(dimItems),
          },
          SCHEME_A_TIMINGS.dimensionsDelay,
        );
      }
      if (dimTexts.length) {
        tl.to(
          dimTexts,
          {
            opacity: 1,
            duration: SCHEME_A_TIMINGS.dimensionsTextDuration,
            stagger: { amount: SCHEME_A_TIMINGS.dimensionsTextStaggerAmount },
            ease: "power2.out",
            onComplete: () => {
              gsap.set(dimTexts, { clearProps: "opacity" });
            },
          },
          SCHEME_A_TIMINGS.dimensionsTextDelay,
        );
      }
    }, svgNode);
  }, [generationRunning, draftVisualsMounted, viewKey]);

  // Real backend stage overlays: validation defpoints lock-in & promotion corner confirmation.
  useEffect(() => {
    const svgNode = svg.current;
    if (!generationRunning || !draftVisualsMounted || !svgNode) return;

    const rank = getDraftingPhaseRank(draftingPhase);
    const needDefpoints =
      rank >= getDraftingPhaseRank("validation") &&
      rank < getDraftingPhaseRank("complete") &&
      !sessionDefpointsLockedRef.current;
    const needPromotion =
      rank >= getDraftingPhaseRank("promotion") &&
      rank < getDraftingPhaseRank("complete") &&
      !sessionPromotionConfirmedRef.current;

    if (!needDefpoints && !needPromotion) return;

    const nextCtx = gsap.context(() => {
      if (needDefpoints && draftDefpointsRef.current) {
        sessionDefpointsLockedRef.current = true;
        const dots = Array.from(
          draftDefpointsRef.current.querySelectorAll<SVGCircleElement>(
            ".cad-draft-defpoint-dot",
          ),
        );
        const rings = Array.from(
          draftDefpointsRef.current.querySelectorAll<SVGCircleElement>(
            ".cad-draft-defpoint-ring",
          ),
        );
        if (prefersReducedMotion()) {
          if (dots.length) {
            gsap.to(dots, {
              opacity: 0.72,
              duration: SCHEME_A_TIMINGS.reducedOpacityDuration,
              ease: "power2.out",
            });
          }
        } else {
          const tl = gsap.timeline();
          if (dots.length) {
            tl.fromTo(
              dots,
              { opacity: 0, scale: 0.35, transformOrigin: "center center" },
              {
                opacity: 0.82,
                scale: 1,
                duration: SCHEME_A_TIMINGS.defpointsDotDuration,
                stagger: {
                  amount: SCHEME_A_TIMINGS.defpointsDotStaggerAmount,
                  from: "edges",
                },
                ease: "power3.out",
              },
              0,
            );
          }
          if (rings.length) {
            tl.fromTo(
              rings,
              { opacity: 0.78, scale: 0.55, transformOrigin: "center center" },
              {
                opacity: 0,
                scale: 1.35,
                duration: SCHEME_A_TIMINGS.defpointsRingDuration,
                stagger: {
                  amount: SCHEME_A_TIMINGS.defpointsRingStaggerAmount,
                },
                ease: "power2.out",
              },
              0.03,
            );
          }
        }
      }

      if (needPromotion && datumCornerRef.current && !prefersReducedMotion()) {
        sessionPromotionConfirmedRef.current = true;
        const tl = gsap.timeline();
        tl.fromTo(
          datumCornerRef.current,
          { opacity: 0 },
          { opacity: 0.65, duration: 0.11, ease: "power2.out" },
        ).to(datumCornerRef.current, {
          opacity: 0,
          duration: 0.2,
          ease: "power2.in",
        });
      }
    }, svgNode);

    stageOverlaysCtxsRef.current.push(nextCtx);
  }, [generationRunning, draftVisualsMounted, draftingPhase]);

  // Real DWG export stage (~6.7s AutoCAD wait): calm blueprint perimeter coordinate trace.
  useEffect(() => {
    const svgNode = svg.current;
    const overlay = dwgOverlayRef.current;
    const framePath = dwgFramePathRef.current;
    const reticle = dwgReticleRef.current;

    if (
      !isDwgExporting ||
      !draftVisualsMounted ||
      !svgNode ||
      !overlay ||
      !framePath ||
      !reticle ||
      prefersReducedMotion()
    ) {
      dwgCtxRef.current?.revert();
      dwgCtxRef.current = null;
      if (overlay && svgNode) {
        dwgCtxRef.current = gsap.context(() => {
          gsap.to(overlay, {
            opacity: 0,
            duration: SCHEME_A_TIMINGS.dwgTraceFadeOut,
            ease: "power2.out",
            overwrite: "auto",
          });
        }, svgNode);
      }
      return;
    }

    dwgCtxRef.current?.revert();
    dwgCtxRef.current = gsap.context(() => {
      const totalLen = safeGeometryLength(framePath);
      const seg = totalLen * 0.22;
      framePath.style.strokeDasharray = `${seg} ${Math.max(0.01, totalLen - seg)}`;
      framePath.style.strokeDashoffset = String(totalLen);

      gsap.to(overlay, {
        opacity: 1,
        duration: SCHEME_A_TIMINGS.dwgTraceFadeIn,
        ease: "power2.out",
      });

      const { fx0, fy0 } = draftFrameGeometry;
      const proxy = { offset: totalLen, p: 0 };
      gsap.to(proxy, {
        offset: 0,
        p: 1,
        duration: SCHEME_A_TIMINGS.dwgTraceLoopDuration,
        repeat: -1,
        ease: "none",
        onUpdate: () => {
          framePath.style.strokeDashoffset = String(proxy.offset);
          try {
            const pt = framePath.getPointAtLength(proxy.p * totalLen);
            reticle.setAttribute(
              "transform",
              `translate(${pt.x - fx0} ${pt.y - fy0})`,
            );
          } catch {
            // Ignore synthetic DOM errors.
          }
        },
      });
    }, svgNode);

    return () => {
      dwgCtxRef.current?.revert();
      dwgCtxRef.current = null;
    };
  }, [isDwgExporting, draftVisualsMounted, draftFrameGeometry]);

  // Guaranteed cleanup of all GSAP contexts on unmount (zero RAF / memory leaks).
  useEffect(
    () => () => {
      draftCtxRef.current?.revert();
      stageOverlaysCtxsRef.current.forEach((ctx) => ctx.revert());
      stageOverlaysCtxsRef.current = [];
      dwgCtxRef.current?.revert();
      convergeCtxRef.current?.revert();
    },
    [],
  );

  const selectionStroke = canvasTheme === "light" ? "#d97706" : "#f59e0b";
  const warnStroke = canvasTheme === "light" ? "#dc2626" : "#fb923c";
  const lockStroke = canvasTheme === "light" ? "#16a34a" : "#22c55e";
  const editedCount = dimensionOffsets.length;
  const selectedDimOverlaps = selectedDim
    ? getOverlapsForDimKey(activeViewOverlaps, selectedDim.dim_key)
    : [];
  const showDimEditBar =
    canEditDimensions &&
    (selectedDim !== null ||
      editedCount > 0 ||
      hasUnsavedDimensionOffsets ||
      Boolean(dimensionLayoutError));
  const modKeyLabel =
    typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.userAgent)
      ? "⌘"
      : "Ctrl+";

  return (
    <section
      ref={panelRef}
      className={`cad-panel${generationRunning ? " is-drafting" : ""}${generationFailed ? " is-generation-failed" : ""}`}
      data-canvas-theme={canvasTheme}
      style={canvasTheme === "light" ? LIGHT_CANVAS_VARS : undefined}
      aria-label="实际导轨几何预览"
    >
      <div className="cad-toolbar">
        <div className="view-tabs" role="group" aria-label="图纸视图">
          {scene?.views.map((item, index) => (
            <button
              key={item.id}
              type="button"
              className="is-static"
              aria-pressed={view?.id === item.id}
              title={index < 5 ? `${item.label}（快捷键 ${index + 1}）` : item.label}
              onClick={() => setViewId(item.id)}
            >
              {item.label}
            </button>
          )) ?? <span>截面图</span>}
        </div>
        <div className="zoom-controls">
          {view?.id.startsWith("section_") && (
            <button
              type="button"
              className="cad-tool-button is-static"
              aria-label="放大型腔细节"
              title="放大型腔细节（F）"
              onClick={fitCavity}
            >
              <Focus size={16} aria-hidden="true" />
            </button>
          )}
          <button
            type="button"
            className="cad-tool-button is-static"
            aria-label="两点测量"
            aria-pressed={measureMode}
            title="两点测量（M，自动吸附顶点/圆心）"
            disabled={!view}
            onClick={toggleMeasureMode}
            style={
              measureMode
                ? {
                    borderColor: "var(--accent)",
                    color: "var(--accent)",
                  }
                : undefined
            }
          >
            <Ruler size={16} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="is-static"
            aria-label="缩小"
            title="缩小（-）"
            disabled={!view}
            onClick={() => zoom(1 / 1.25)}
          >
            <ZoomOut size={16} aria-hidden="true" />
          </button>
          <output aria-label="当前缩放">
            {Math.round(camera.zoom * 100)}%
          </output>
          <button
            type="button"
            className="is-static"
            aria-label="放大"
            title="放大（+）"
            disabled={!view}
            onClick={() => zoom(1.25)}
          >
            <ZoomIn size={16} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="fit-button is-static"
            disabled={!view}
            onClick={fit}
            title="适应画布（0 或双击画布）"
            aria-label="适应画布"
          >
            <Maximize2 size={15} aria-hidden="true" />
            <span>适应画布</span>
          </button>
          <button
            type="button"
            className="cad-tool-button is-static"
            aria-label={
              canvasTheme === "dark" ? "切换白底蓝图画布" : "切换深色画布"
            }
            title={
              canvasTheme === "dark" ? "切换白底蓝图画布" : "切换深色模型空间"
            }
            onClick={toggleCanvasTheme}
          >
            {canvasTheme === "dark" ? (
              <Sun size={16} aria-hidden="true" />
            ) : (
              <Moon size={16} aria-hidden="true" />
            )}
          </button>
          <button
            type="button"
            className="cad-tool-button is-static"
            aria-label="复制视图 PNG"
            title="复制当前视图 PNG"
            disabled={!view}
            onClick={() => void copyViewPng()}
          >
            {copiedPng ? (
              <Check size={16} aria-hidden="true" />
            ) : (
              <Camera size={16} aria-hidden="true" />
            )}
          </button>
        </div>
      </div>

      <div
        className={`cad-surface${measureMode ? " is-measuring" : ""}${isPanning ? " is-panning" : ""}${draggingDimKey ? " is-dim-dragging" : ""}`}
      >
        {scene && sourceMeta && (
          <div
            className="cad-source"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
            }}
          >
            <span
              className={`cad-source-dot ${generationFailed ? "is-failed" : sourceMeta.dotClass}`}
              aria-hidden="true"
              style={{
                width: "7px",
                height: "7px",
                borderRadius: "50%",
                backgroundColor: generationFailed
                  ? "#ef4444"
                  : sourceMeta.dotColor,
                flexShrink: 0,
              }}
            />
            <span>
              {generationFailed
                ? "校验阻断"
                : isDwgExporting
                  ? "DWG 导出中"
                  : generationRunning
                    ? "绘制校验中"
                    : sourceMeta.label}
            </span>
            {scene.source === "release_dxf" && taskId && (
              <span
                className="cad-source-task"
                style={{
                  fontFamily: "var(--font-mono)",
                  fontSize: "11px",
                  opacity: 0.78,
                }}
              >
                · {taskId}
              </span>
            )}
          </div>
        )}

        {view && !layers.dimensions && hasDimensionPrimitives && (
          <button
            type="button"
            className="cad-dim-notice is-static"
            onClick={() =>
              setLayers((previous) => ({ ...previous, dimensions: true }))
            }
            style={{
              position: "absolute",
              left: "50%",
              top: "12px",
              transform: "translateX(-50%)",
              zIndex: 2,
              padding: "4px 10px",
              borderRadius: "999px",
              border: "1px solid color-mix(in srgb, var(--cad-dimensions) 45%, transparent)",
              background: "color-mix(in srgb, var(--cad-bg-deep) 88%, transparent)",
              color: "var(--cad-text)",
              fontSize: "11px",
              cursor: "pointer",
            }}
          >
            尺寸层已隐藏 · 点击恢复
          </button>
        )}

        {inspectSummary && (
          <div
            className={`cad-inspect-hud${inspectSummary.warning ? " is-warning" : ""}`}
            aria-live="polite"
            style={{
              position: "absolute",
              right: "14px",
              top: "12px",
              zIndex: 2,
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
              maxWidth: "min(380px, calc(100% - 140px))",
              padding: "4px 9px",
              borderRadius: "4px",
              border: `1px solid ${
                inspectSummary.warning
                  ? warnStroke
                  : "color-mix(in srgb, var(--cad-grid) 90%, transparent)"
              }`,
              background: "color-mix(in srgb, var(--cad-bg-deep) 92%, transparent)",
              color: "var(--cad-text)",
              fontFamily: "var(--font-mono)",
              fontSize: "11px",
              fontVariantNumeric: "tabular-nums",
              pointerEvents: "none",
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
          >
            <strong>{inspectSummary.title}</strong>
            {inspectSummary.detail && (
              <span className="cad-inspect-badge" style={{ opacity: 0.82 }}>
                · {inspectSummary.detail}
              </span>
            )}
            {inspectSummary.warning && (
              <span
                className="cad-inspect-warning"
                style={{ color: warnStroke, fontWeight: 600 }}
              >
                · {inspectSummary.warning}
              </span>
            )}
            {inspectSummary.auditOk !== null && !inspectSummary.warning && (
              <span
                className={`cad-inspect-audit ${inspectSummary.auditOk ? "is-ok" : "is-fail"}`}
                title={inspectSummary.auditTitle ?? undefined}
                style={{
                  color: inspectSummary.auditOk ? "#22c55e" : "#ef4444",
                  fontWeight: 600,
                }}
              >
                {inspectSummary.auditOk ? "✓" : "✗"}
              </span>
            )}
          </div>
        )}

        {view && measureMode && (
          <div
            className="cad-measure-hud"
            role="status"
            style={{
              position: "absolute",
              left: "14px",
              bottom: "12px",
              zIndex: 2,
              display: "inline-flex",
              alignItems: "center",
              gap: "8px",
              padding: "5px 9px",
              borderRadius: "4px",
              border: `1px solid ${measureStroke}`,
              background: "color-mix(in srgb, var(--cad-bg-deep) 92%, transparent)",
              color: "var(--cad-text)",
              fontFamily: "var(--font-mono)",
              fontSize: "11px",
              fontVariantNumeric: "tabular-nums",
            }}
          >
            {measurement ? (
              <>
                <strong style={{ color: measureStroke }}>
                  L {formatCoord(measurement.distance)} mm
                </strong>
                <span>
                  ΔX {formatCoord(measurement.dx)} · ΔY{" "}
                  {formatCoord(measurement.dy)}
                </span>
                {measureHover?.snapped && !measurement.locked && (
                  <span style={{ opacity: 0.78 }}>
                    [{measureHover.snapKind === "center" ? "圆心" : "顶点"}]
                  </span>
                )}
                <button
                  type="button"
                  className="cad-measure-clear is-static"
                  aria-label="清除测量"
                  title="清除测量（Esc）"
                  onClick={clearMeasurement}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    justifyContent: "center",
                    width: "18px",
                    height: "18px",
                    padding: 0,
                    border: 0,
                    background: "transparent",
                    color: "var(--cad-text)",
                    cursor: "pointer",
                  }}
                >
                  <X size={12} aria-hidden="true" />
                </button>
              </>
            ) : (
              <span>
                {measureStart
                  ? "测量 · 点击终点（Esc 取消）"
                  : "测量 · 点击起点（自动吸附顶点/圆心）"}
              </span>
            )}
          </div>
        )}

        {view && isDwgExporting && !measureMode && (
          <div className="cad-dwg-strip" role="status" aria-live="polite">
            <span className="cad-dwg-strip-dot" aria-hidden="true" />
            <span>AutoCAD 2007 DWG 转换校验中</span>
            <span className="cad-dwg-strip-time">
              {dwgElapsedSec.toFixed(1)}s
            </span>
          </div>
        )}

        {showDimEditBar && (
          <div
            className={`cad-dim-edit-bar${sceneOverlaps.length > 0 ? " has-overlap" : ""}`}
            role="region"
            aria-label="标注位置微调"
          >
            {editedCount === 0 && !hasUnsavedDimensionOffsets && !dimensionLayoutError && selectedDim ? (
              <>
                <span className="cad-dim-edit-hint">
                  已选 <strong>{selectedDim.display_text}</strong> ·{" "}
                  {selectedDim.dim_axis === "radial"
                    ? "拖动折线引出位置（Alt 精细 · Esc 取消）"
                    : "拖动调远近（Shift 滑文字 · Alt 精细 · Esc 取消）"}
                </span>
                {selectedDimOverlaps.length > 0 && (
                  <span className="cad-dim-overlap-badge">
                    <AlertTriangle size={12} aria-hidden="true" />
                    与 {selectedDimOverlaps[0].otherText} 重叠
                  </span>
                )}
              </>
            ) : (
              <>
                <span className="cad-dim-edit-count">
                  {editedCount > 0 ? (
                    <>
                      已微调 <strong>{editedCount}</strong> 处
                    </>
                  ) : (
                    "已重置为默认布局"
                  )}
                </span>
                {sceneOverlaps.length > 0 && (
                  <span
                    className="cad-dim-overlap-badge"
                    title={sceneOverlaps
                      .map((item) => `${item.firstText} 与 ${item.secondText} 重叠`)
                      .join("；")}
                  >
                    <AlertTriangle size={12} aria-hidden="true" />
                    {selectedDimOverlaps.length > 0
                      ? `与 ${selectedDimOverlaps[0].otherText} 重叠`
                      : sceneOverlaps.length === 1
                        ? `${sceneOverlaps[0].firstText} 与 ${sceneOverlaps[0].secondText} 重叠`
                        : `${sceneOverlaps.length} 处标注文字重叠`}
                  </span>
                )}
                <div className="cad-dim-edit-actions">
                  <button
                    type="button"
                    className="cad-dim-edit-btn is-static"
                    disabled={!canUndoDimensionOffsets || dimensionLayoutSaving}
                    title={`撤销上一步（${modKeyLabel}Z）`}
                    onClick={() => onUndoDimensionOffsets?.()}
                  >
                    <Undo2 size={12} aria-hidden="true" />
                    <span>撤销</span>
                  </button>
                  <button
                    type="button"
                    className="cad-dim-edit-btn is-static"
                    disabled={
                      (editedCount === 0 && !hasUnsavedDimensionOffsets) ||
                      dimensionLayoutSaving
                    }
                    title="重置全部标注位置"
                    onClick={() => {
                      onResetDimensionOffsets?.();
                      setAnnouncement("已重置全部标注位置");
                    }}
                  >
                    <RotateCcw size={12} aria-hidden="true" />
                    <span>重置</span>
                  </button>
                </div>
                {dimensionEditMode === "preview" && (
                  <span
                    className={`cad-dim-edit-status${
                      dimensionLayoutError
                        ? " is-error"
                        : dimensionLayoutSyncing
                          ? " is-syncing"
                          : " is-synced"
                    }`}
                    title={dimensionLayoutError ?? undefined}
                  >
                    {dimensionLayoutSyncing ? (
                      <>
                        <Loader2 className="spin" size={12} aria-hidden="true" />
                        同步中…
                      </>
                    ) : dimensionLayoutError ? (
                      <>
                        <AlertTriangle size={12} aria-hidden="true" />
                        {dimensionLayoutError}
                      </>
                    ) : (
                      <>
                        <Check size={12} aria-hidden="true" />
                        已同步，生成时生效
                      </>
                    )}
                  </span>
                )}
                {dimensionEditMode === "release" && (
                  <>
                    {hasUnsavedDimensionOffsets ? (
                      <button
                        type="button"
                        className="cad-dim-save-btn is-static"
                        disabled={dimensionLayoutSaving}
                        onClick={() => onSaveDimensionOffsets?.()}
                      >
                        {dimensionLayoutSaving ? (
                          <>
                            <Loader2 className="spin" size={12} aria-hidden="true" />
                            <span>保存中…</span>
                          </>
                        ) : (
                          <>
                            <Save size={12} aria-hidden="true" />
                            <span>保存并更新图纸</span>
                          </>
                        )}
                      </button>
                    ) : (
                      <span className="cad-dim-edit-status is-synced">
                        <Check size={12} aria-hidden="true" />
                        已写入图纸
                      </span>
                    )}
                    {dimensionLayoutError && !dimensionLayoutSaving && (
                      <span
                        className="cad-dim-edit-status is-error"
                        title={dimensionLayoutError}
                      >
                        <AlertTriangle size={12} aria-hidden="true" />
                        {dimensionLayoutError}
                      </span>
                    )}
                  </>
                )}
              </>
            )}
          </div>
        )}

        {view && (
          <div className="cad-readout" aria-hidden="true">
            <output ref={coordinates}>—</output>
            <span>视野 {visible[2].toFixed(2)} mm</span>
          </div>
        )}

        {view ? (
          <svg
            ref={svg}
            viewBox={visible.join(" ")}
            preserveAspectRatio="xMidYMid meet"
            role="img"
            aria-label={`${view.label}，单位毫米，可拖动平移、方向键微调、滚轮缩放，按 M 测量，双击适应画布`}
            tabIndex={0}
            style={{
              cursor:
                isPanning || draggingDimKey
                  ? "grabbing"
                  : measureMode
                    ? "crosshair"
                    : "grab",
            }}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                return;
              }
              if (
                canEditDimensions &&
                selectedDimKey &&
                (event.key === "ArrowLeft" ||
                  event.key === "ArrowRight" ||
                  event.key === "ArrowUp" ||
                  event.key === "ArrowDown" ||
                  event.key === "Delete" ||
                  event.key === "Backspace")
              ) {
                return;
              }
              const stepFraction = event.shiftKey ? 0.04 : 0.12;
              if (event.key === "ArrowLeft") {
                event.preventDefault();
                panBy(-stepFraction, 0);
              } else if (event.key === "ArrowRight") {
                event.preventDefault();
                panBy(stepFraction, 0);
              } else if (event.key === "ArrowUp") {
                event.preventDefault();
                panBy(0, -stepFraction);
              } else if (event.key === "ArrowDown") {
                event.preventDefault();
                panBy(0, stepFraction);
              } else if (event.key === "+" || event.key === "=") {
                event.preventDefault();
                zoom(1.25);
              } else if (event.key === "-" || event.key === "_") {
                event.preventDefault();
                zoom(1 / 1.25);
              }
            }}
            onDoubleClick={(event) => {
              const hitDim =
                canEditDimensions &&
                Boolean(
                  (event.target as Element | null)?.closest("[data-dim-key]"),
                );
              if (!measureMode && !hitDim) fit();
            }}
            onPointerDown={(event) => {
              if (drag.current) return;
              if (event.button !== 0 && event.button !== 1) return;
              if (event.button === 1) event.preventDefault();

              const pressedDimKey =
                event.button === 0 &&
                canEditDimensions &&
                !dimensionLayoutSaving
                  ? ((event.target as Element | null)
                      ?.closest("[data-dim-key]")
                      ?.getAttribute("data-dim-key") ?? null)
                  : null;

              if (
                pressedDimKey &&
                pressedDimKey === selectedDimKey &&
                svg.current
              ) {
                const matrix = svg.current.getScreenCTM();
                if (matrix) {
                  const point = new DOMPoint(
                    event.clientX,
                    event.clientY,
                  ).matrixTransform(matrix.inverse());
                  const baseOffset = getOffsetForDimKey(
                    dimensionOffsets,
                    pressedDimKey,
                  );
                  const pressedDim = viewDimensionMap.get(pressedDimKey);
                  drag.current = {
                    mode: "dim-drag",
                    id: event.pointerId,
                    button: event.button,
                    startX: event.clientX,
                    startY: event.clientY,
                    moved: false,
                    dimKey: pressedDimKey,
                    dimAxis: pressedDim?.dim_axis ?? null,
                    startSvgX: point.x,
                    startSvgY: point.y,
                    baseCadDx: baseOffset.dx,
                    baseCadDy: baseOffset.dy,
                    lastCadDx: baseOffset.dx,
                    lastCadDy: baseOffset.dy,
                  };
                  return;
                }
              }

              drag.current = {
                mode: "pan",
                id: event.pointerId,
                button: event.button,
                startX: event.clientX,
                startY: event.clientY,
                lastX: event.clientX,
                lastY: event.clientY,
                moved: false,
                pressedDimKey,
              };
            }}
            onPointerMove={(event) => {
              const node = svg.current;
              if (!node) return;
              const matrix = node.getScreenCTM();
              if (!matrix) return;
              const inverse = matrix.inverse();
              const point = new DOMPoint(
                event.clientX,
                event.clientY,
              ).matrixTransform(inverse);

              // True CAD Y-up coordinate display (-point.y reverses svg_y_down).
              if (coordinates.current) {
                coordinates.current.value = `X ${formatCoord(point.x)}  Y ${formatCoord(-point.y)} mm`;
              }

              const d = drag.current;
              if (d && d.id === event.pointerId) {
                if (d.mode === "dim-drag") {
                  if (!d.moved) {
                    const distPx = Math.hypot(
                      event.clientX - d.startX,
                      event.clientY - d.startY,
                    );
                    if (distPx < DRAG_SLOP_PX) return;
                    d.moved = true;
                    setDraggingDimKey(d.dimKey);
                    try {
                      event.currentTarget.setPointerCapture(event.pointerId);
                    } catch {
                      // Pointer capture may fail in synthetic test events.
                    }
                  }
                  const rawSvgDx = point.x - d.startSvgX;
                  const rawSvgDy = point.y - d.startSvgY;
                  const rawCad = svgDeltaToCadDelta(rawSvgDx, rawSvgDy);
                  const step = event.altKey
                    ? DIM_OFFSET_SNAP_FINE_MM
                    : DIM_OFFSET_SNAP_NORMAL_MM;
                  const parallelUnlocked = event.shiftKey;
                  const constrained = computeConstrainedDragOffset({
                    axis: d.dimAxis,
                    base: { dx: d.baseCadDx, dy: d.baseCadDy },
                    rawDelta: rawCad,
                    stepMm: step,
                    shiftKey: parallelUnlocked,
                  });
                  d.lastCadDx = constrained.dx;
                  d.lastCadDy = constrained.dy;
                  const fine = event.altKey;
                  setDimDragPreview((prev) =>
                    prev &&
                    prev.dimKey === d.dimKey &&
                    prev.dx === constrained.dx &&
                    prev.dy === constrained.dy &&
                    prev.fine === fine &&
                    prev.parallelUnlocked === parallelUnlocked
                      ? prev
                      : {
                          dimKey: d.dimKey,
                          dx: constrained.dx,
                          dy: constrained.dy,
                          fine,
                          parallelUnlocked,
                        },
                  );
                  return;
                }

                if (!d.moved) {
                  const distPx = Math.hypot(
                    event.clientX - d.startX,
                    event.clientY - d.startY,
                  );
                  if (distPx < DRAG_SLOP_PX) {
                    if (measureMode) {
                      setMeasureHover(resolveMeasurePoint(point.x, point.y));
                    }
                    return;
                  }
                  d.moved = true;
                  setIsPanning(true);
                  setHoveredPrimitive(null);
                  try {
                    event.currentTarget.setPointerCapture(event.pointerId);
                  } catch {
                    // Pointer capture may fail in synthetic test events.
                  }
                }
                const before = new DOMPoint(d.lastX, d.lastY).matrixTransform(
                  inverse,
                );
                const previous = cameraRef.current;
                const next = {
                  ...previous,
                  x: previous.x + before.x - point.x,
                  y: previous.y + before.y - point.y,
                };
                cameraRef.current = next;
                setCamera(next);
                d.lastX = event.clientX;
                d.lastY = event.clientY;
                return;
              }

              if (measureMode) {
                setMeasureHover(resolveMeasurePoint(point.x, point.y));
              }
            }}
            onPointerLeave={() => {
              if (coordinates.current) coordinates.current.value = "—";
              if (!draggingDimKey) {
                setHoveredPrimitive(null);
              }
              if (measureMode && !measureEnd) {
                setMeasureHover(null);
              }
            }}
            onPointerUp={(event) => {
              const d = drag.current;
              if (!d || d.id !== event.pointerId) return;
              const wasMoved = d.moved;
              const button = d.button;
              lastDragMovedRef.current = wasMoved;
              drag.current = null;
              if (event.currentTarget.hasPointerCapture(event.pointerId)) {
                event.currentTarget.releasePointerCapture(event.pointerId);
              }

              if (d.mode === "dim-drag") {
                setDraggingDimKey(null);
                setDimDragPreview(null);
                const dim = viewDimensionMap.get(d.dimKey);
                if (wasMoved) {
                  const nextOffsets = upsertDimensionOffset(dimensionOffsets, {
                    dim_key: d.dimKey,
                    handle: dim?.handle,
                    role: dim?.role,
                    dx: d.lastCadDx,
                    dy: d.lastCadDy,
                  });
                  onChangeDimensionOffsets?.(nextOffsets);
                  setAnnouncement(
                    `已调整标注 ${dim?.display_text ?? ""}：ΔX ${formatSignedDelta(d.lastCadDx)} mm，ΔY ${formatSignedDelta(d.lastCadDy)} mm`,
                  );
                } else if (onSelectRole) {
                  onSelectRole(dim?.role ?? null);
                }
                return;
              }

              setIsPanning(false);
              if (!wasMoved && button === 0 && measureMode && svg.current) {
                const matrix = svg.current.getScreenCTM();
                if (matrix) {
                  const raw = new DOMPoint(
                    event.clientX,
                    event.clientY,
                  ).matrixTransform(matrix.inverse());
                  const resolved = resolveMeasurePoint(raw.x, raw.y);
                  if (!measureStart || (measureStart && measureEnd)) {
                    setMeasureStart(resolved.point);
                    setMeasureEnd(null);
                    setAnnouncement("已设定测量起点，请点击终点");
                  } else {
                    setMeasureEnd(resolved.point);
                    const dx = resolved.point[0] - measureStart[0];
                    const dy = -resolved.point[1] - -measureStart[1];
                    const dist = Math.hypot(dx, dy);
                    setAnnouncement(
                      `测量距离 ${formatCoord(dist)} mm，ΔX ${formatCoord(dx)}，ΔY ${formatCoord(dy)}`,
                    );
                  }
                }
                return;
              }

              if (!wasMoved && button === 0) {
                if (canEditDimensions && d.pressedDimKey) {
                  setSelectedDimKey(d.pressedDimKey);
                  const dim = viewDimensionMap.get(d.pressedDimKey);
                  onSelectRole?.(dim?.role ?? null);
                  setAnnouncement(
                    dim?.dim_axis === "radial"
                      ? resolveRadialStyle(dim) === "aligned_arc_extension"
                        ? `已选中标注 ${dim.display_text}，可沿圆弧方向拖动调整位置`
                        : `已选中标注 ${dim.display_text}，可拖动折线引出位置`
                      : `已选中标注 ${dim?.display_text ?? ""}，可拖动调远近，按住 Shift 可滑动文字`,
                  );
                } else if (
                  !d.pressedDimKey &&
                  (selectedDimKey !== null ||
                    Boolean(highlightRole) ||
                    Boolean(highlightGroup))
                ) {
                  setSelectedDimKey(null);
                  setHoveredPrimitive(null);
                  onSelectRole?.(null);
                  setAnnouncement("已取消选中与高亮");
                }
              }
            }}
            onPointerCancel={(event) => {
              if (drag.current?.id === event.pointerId) {
                drag.current = null;
                setIsPanning(false);
                setDraggingDimKey(null);
                setDimDragPreview(null);
                if (event.currentTarget.hasPointerCapture(event.pointerId)) {
                  event.currentTarget.releasePointerCapture(event.pointerId);
                }
              }
            }}
            onLostPointerCapture={() => {
              drag.current = null;
              setIsPanning(false);
              setDraggingDimKey(null);
              setDimDragPreview(null);
            }}
          >
            <defs>
              <pattern
                id={gridId}
                x={box[0]}
                y={box[1]}
                width={gridStep}
                height={gridStep}
                patternUnits="userSpaceOnUse"
              >
                <path
                  d={`M ${gridStep} 0 L 0 0 0 ${gridStep}`}
                  fill="none"
                  stroke="var(--cad-grid)"
                  strokeWidth="0.6"
                  vectorEffect="non-scaling-stroke"
                />
              </pattern>
              {draftVisualsMounted &&
                centerMaskEntries.items.map((entry) => (
                  <mask
                    key={entry.maskId}
                    id={entry.maskId}
                    maskUnits="userSpaceOnUse"
                    x={box[0] - box[2]}
                    y={box[1] - box[3]}
                    width={box[2] * 3}
                    height={box[3] * 3}
                  >
                    <polyline
                      data-center-mask-line="true"
                      points={entry.pointsAttr}
                      fill="none"
                      stroke="#ffffff"
                      strokeWidth={Math.max(box[2] * 0.03, 0.5)}
                      strokeLinecap="round"
                    />
                  </mask>
                ))}
            </defs>
            <rect
              x={visible[0]}
              y={visible[1]}
              width={visible[2]}
              height={visible[3]}
              fill={`url(#${gridId})`}
              pointerEvents="none"
            />
            {groups.map((group) => {
              if (!layers[group]) return null;
              const primitives = view.primitives.filter(
                (primitive) =>
                  primitive.group === group &&
                  !(
                    group === "dimensions" &&
                    camera.zoom < 0.45 &&
                    primitive.kind === "text"
                  ),
              );
              if (!primitives.length) return null;
              return (
                <g
                  key={group}
                  data-cad-group={group}
                  className="cad-layer-group"
                >
                  {primitives.map((primitive) => {
                    const highlighted = highlightState.isHighlighted(primitive);
                    const dimKey =
                      primitive.group === "dimensions"
                        ? primitive.dim_key
                        : undefined;
                    const isEditableDim = Boolean(canEditDimensions && dimKey);
                    const isSelectedDim = Boolean(
                      isEditableDim && dimKey === selectedDimKey,
                    );
                    const isCollidingDim = Boolean(
                      isEditableDim && dimKey && collidingDimKeys.has(dimKey),
                    );
                    const dimItem = dimKey
                      ? viewDimensionMap.get(dimKey)
                      : undefined;
                    const resolvedDimAxis =
                      dimItem?.dim_axis ?? primitive.dim_axis ?? null;
                    const visualDelta = dimKey
                      ? (visualSvgDeltaByKey.get(dimKey) ?? null)
                      : null;
                    const isDraggingThis = Boolean(
                      dimKey && draggingDimKey === dimKey,
                    );
                    const isDimmedByDoglegPreview = Boolean(
                      dimKey && radialPreviewByKey.has(dimKey),
                    );
                    const hasPerpLinearShift = Boolean(
                      visualDelta &&
                        ((resolvedDimAxis === "x" &&
                          Math.abs(visualDelta.svgDx) > 1e-4) ||
                          (resolvedDimAxis === "y" &&
                            Math.abs(visualDelta.svgDy) > 1e-4)),
                    );
                    const isStaleLinearExtension = Boolean(
                      dimItem &&
                        hasPerpLinearShift &&
                        isLinearExtensionLinePrimitive(
                          primitive,
                          resolvedDimAxis,
                          dimItem.defpoints,
                        ),
                    );
                    // Keep neighboring dimensions crisp & legible while repositioning a selected dimension.
                    const dimmed =
                      highlightState.hasHighlight &&
                      !highlighted &&
                      !isSelectedDim &&
                      !isCollidingDim &&
                      !(selectedDimKey && group === "dimensions") &&
                      group !== "center";
                    const canInteract =
                      !measureMode &&
                      !isPanning &&
                      !draggingDimKey &&
                      isInspectable(primitive);
                    return (
                      <Primitive
                        key={primitive.id}
                        primitive={primitive}
                        highlighted={highlighted}
                        selected={isSelectedDim}
                        colliding={isCollidingDim}
                        dimmed={dimmed}
                        interactive={canInteract}
                        editableDim={isEditableDim}
                        isDraggingThis={isDraggingThis}
                        visualDelta={visualDelta}
                        dimAxis={resolvedDimAxis}
                        isDimmedByDoglegPreview={isDimmedByDoglegPreview}
                        isStaleLinearExtension={isStaleLinearExtension}
                        canvasTheme={canvasTheme}
                        centerMaskId={
                          group === "center"
                            ? centerMaskEntries.idMap.get(primitive.id)
                            : undefined
                        }
                        onHoverStart={setHoveredPrimitive}
                        onHoverEnd={() => setHoveredPrimitive(null)}
                        onSelect={(selected) => {
                          if (lastDragMovedRef.current) return;
                          if (
                            canEditDimensions &&
                            selected.group === "dimensions" &&
                            selected.dim_key
                          ) {
                            return;
                          }
                          if (selected.role && onSelectRole) {
                            onSelectRole(selected.role);
                          }
                        }}
                      />
                    );
                  })}
                </g>
              );
            })}

            {canEditDimensions && !isPanning && viewDimensions.length > 0 && (
              <g className="cad-dim-hit-layer" data-hit-target="true">
                {[...viewDimensions]
                  .sort((a, b) =>
                    a.dim_key === selectedDimKey
                      ? 1
                      : b.dim_key === selectedDimKey
                        ? -1
                        : 0,
                  )
                  .map((dim) => {
                    const delta = visualSvgDeltaByKey.get(dim.dim_key);
                    const bounds = getEffectiveDimensionTextBounds(
                      dim,
                      delta,
                      draggingDimKey === dim.dim_key,
                      effectiveSvgOffsetByKey.get(dim.dim_key) ?? null,
                    );
                    if (!bounds) return null;
                    const pad = Math.max(markerUnit * 0.45, 0.35);
                    const isSelected = dim.dim_key === selectedDimKey;
                    const rep = representativePrimitiveByDimKey.get(dim.dim_key);
                    return (
                      <rect
                        key={`hit-${dim.dim_key}`}
                        data-hit-target="true"
                        data-dim-key={dim.dim_key}
                        x={bounds.min_x - pad}
                        y={bounds.min_y - pad}
                        width={Math.max(bounds.max_x - bounds.min_x + pad * 2, 0.5)}
                        height={Math.max(bounds.max_y - bounds.min_y + pad * 2, 0.5)}
                        fill="transparent"
                        style={{
                          cursor:
                            draggingDimKey === dim.dim_key
                              ? "grabbing"
                              : isSelected
                                ? "grab"
                                : "pointer",
                        }}
                        onPointerEnter={() => {
                          if (!draggingDimKey && rep) {
                            setHoveredPrimitive(rep);
                          }
                        }}
                        onPointerLeave={(event) => {
                          const nextKey = (event.relatedTarget as Element | null)
                            ?.closest?.("[data-dim-key]")
                            ?.getAttribute("data-dim-key");
                          if (nextKey === dim.dim_key) return;
                          if (!draggingDimKey) {
                            setHoveredPrimitive(null);
                          }
                        }}
                      />
                    );
                  })}
              </g>
            )}

            {canEditDimensions && (
              <g
                className="cad-dim-edit-overlays"
                data-ui-overlay="true"
                pointerEvents="none"
              >
                {viewDimensions.map((dim) => {
                  if (
                    (dim.dim_axis !== "x" && dim.dim_axis !== "y") ||
                    dim.defpoints.length < 2 ||
                    dim.dim_line_coord === null
                  ) {
                    return null;
                  }
                  const delta = visualSvgDeltaByKey.get(dim.dim_key) ?? null;
                  const isDraggingThis = draggingDimKey === dim.dim_key;
                  const hasPerpShift = Boolean(
                    delta &&
                      (dim.dim_axis === "x"
                        ? Math.abs(delta.svgDx) > 1e-4
                        : Math.abs(delta.svgDy) > 1e-4),
                  );
                  if (!isDraggingThis && !hasPerpShift) return null;
                  const guides = computeLinearExtensionPreview({
                    axis: dim.dim_axis,
                    defpoints: dim.defpoints,
                    dimLineCoord: dim.dim_line_coord,
                    svgDelta: delta ?? { svgDx: 0, svgDy: 0 },
                    overshoot: dim.extension_overshoot,
                    gap: dim.extension_gap,
                  });
                  if (!guides.length) return null;
                  const stroke = collidingDimKeys.has(dim.dim_key)
                    ? warnStroke
                    : dim.dim_key === selectedDimKey
                      ? selectionStroke
                      : "var(--cad-dimensions)";
                  return (
                    <g
                      key={`linear-ext-preview-${dim.dim_key}`}
                      className="cad-dim-ext-preview"
                      data-ui-overlay="true"
                    >
                      {guides.map((guide, idx) => (
                        <line
                          key={idx}
                          x1={guide.x1}
                          y1={guide.y1}
                          x2={guide.x2}
                          y2={guide.y2}
                          stroke={stroke}
                          strokeWidth="1.15"
                          strokeOpacity={0.82}
                          strokeDasharray="4 3"
                          strokeLinecap="round"
                          vectorEffect="non-scaling-stroke"
                        />
                      ))}
                    </g>
                  );
                })}

                {viewDimensions.map((dim) => {
                  if (dim.dim_axis !== "radial") return null;
                  const preview = radialPreviewByKey.get(dim.dim_key);
                  if (!preview) return null;
                  const isSelected = dim.dim_key === selectedDimKey;
                  const isColliding = collidingDimKeys.has(dim.dim_key);
                  const stroke = isColliding
                    ? warnStroke
                    : isSelected
                      ? selectionStroke
                      : "var(--cad-dimensions)";
                  if (preview.style === "aligned_arc_extension") {
                    const extArcAttr = preview.extensionArcPoints
                      ?.map((pt) => `${pt[0]},${pt[1]}`)
                      .join(" ");
                    return (
                      <g
                        key={`radial-aligned-preview-${dim.dim_key}`}
                        className="cad-dim-aligned-radial-preview"
                        data-ui-overlay="true"
                      >
                        {extArcAttr && (
                          <polyline
                            points={extArcAttr}
                            fill="none"
                            stroke={stroke}
                            strokeWidth="1.2"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            vectorEffect="non-scaling-stroke"
                          />
                        )}
                        <line
                          x1={preview.radialSegment[0].x}
                          y1={preview.radialSegment[0].y}
                          x2={preview.radialSegment[1].x}
                          y2={preview.radialSegment[1].y}
                          stroke={stroke}
                          strokeWidth="1.35"
                          strokeLinecap="round"
                          vectorEffect="non-scaling-stroke"
                        />
                        <polygon
                          points={`${preview.arrow.tip.x},${preview.arrow.tip.y} ${preview.arrow.base1.x},${preview.arrow.base1.y} ${preview.arrow.base2.x},${preview.arrow.base2.y}`}
                          fill={stroke}
                          stroke={stroke}
                          strokeWidth="0.45"
                          strokeLinejoin="round"
                          vectorEffect="non-scaling-stroke"
                        />
                        <text
                          x={preview.textAnchor.x}
                          y={preview.textAnchor.y}
                          fill={stroke}
                          stroke="var(--cad-bg)"
                          strokeWidth={preview.textHeight * 0.16}
                          strokeLinejoin="round"
                          paintOrder="stroke"
                          fontSize={preview.textHeight}
                          fontWeight={isSelected || isColliding ? 600 : undefined}
                          textAnchor="middle"
                          dominantBaseline="central"
                          transform={
                            preview.svgTextRotationDeg
                              ? `rotate(${preview.svgTextRotationDeg} ${preview.textAnchor.x} ${preview.textAnchor.y})`
                              : undefined
                          }
                        >
                          {dim.display_text}
                        </text>
                      </g>
                    );
                  }
                  return (
                    <g
                      key={`radial-dogleg-preview-${dim.dim_key}`}
                      className="cad-dim-dogleg-preview"
                      data-ui-overlay="true"
                    >
                      {preview.diameterBar && (
                        <line
                          x1={preview.diameterBar[0].x}
                          y1={preview.diameterBar[0].y}
                          x2={preview.diameterBar[1].x}
                          y2={preview.diameterBar[1].y}
                          stroke={stroke}
                          strokeWidth="1.35"
                          strokeLinecap="round"
                          vectorEffect="non-scaling-stroke"
                        />
                      )}
                      <line
                        x1={preview.leaderSegment[0].x}
                        y1={preview.leaderSegment[0].y}
                        x2={preview.leaderSegment[1].x}
                        y2={preview.leaderSegment[1].y}
                        stroke={stroke}
                        strokeWidth="1.35"
                        strokeLinecap="round"
                        vectorEffect="non-scaling-stroke"
                      />
                      <line
                        x1={preview.shelfSegment[0].x}
                        y1={preview.shelfSegment[0].y}
                        x2={preview.shelfSegment[1].x}
                        y2={preview.shelfSegment[1].y}
                        stroke={stroke}
                        strokeWidth="1.35"
                        strokeLinecap="round"
                        vectorEffect="non-scaling-stroke"
                      />
                      {preview.arrows.map((arrow, idx) => (
                        <polygon
                          key={idx}
                          points={`${arrow.tip.x},${arrow.tip.y} ${arrow.base1.x},${arrow.base1.y} ${arrow.base2.x},${arrow.base2.y}`}
                          fill={stroke}
                          stroke={stroke}
                          strokeWidth="0.45"
                          strokeLinejoin="round"
                          vectorEffect="non-scaling-stroke"
                        />
                      ))}
                      <text
                        x={preview.textAnchor.x}
                        y={preview.textAnchor.y}
                        fill={stroke}
                        stroke="var(--cad-bg)"
                        strokeWidth={preview.textHeight * 0.16}
                        strokeLinejoin="round"
                        paintOrder="stroke"
                        fontSize={preview.textHeight}
                        fontWeight={isSelected || isColliding ? 600 : undefined}
                        textAnchor="middle"
                        dominantBaseline="central"
                      >
                        {dim.display_text}
                      </text>
                    </g>
                  );
                })}

                {viewDimensions.map((dim) => {
                  if (!collidingDimKeys.has(dim.dim_key)) {
                    return null;
                  }
                  if (dim.dim_key === selectedDimKey) return null;
                  const delta = visualSvgDeltaByKey.get(dim.dim_key);
                  const bounds = getEffectiveDimensionTextBounds(
                    dim,
                    delta,
                    draggingDimKey === dim.dim_key,
                    effectiveSvgOffsetByKey.get(dim.dim_key) ?? null,
                  );
                  if (!bounds) return null;
                  const pad = Math.max(markerUnit * 0.42, 0.32);
                  return (
                    <rect
                      key={`overlap-${dim.dim_key}`}
                      className="cad-dim-overlap-box"
                      x={bounds.min_x - pad}
                      y={bounds.min_y - pad}
                      width={Math.max(bounds.max_x - bounds.min_x + pad * 2, 0.5)}
                      height={Math.max(bounds.max_y - bounds.min_y + pad * 2, 0.5)}
                      rx={markerUnit * 0.22}
                      fill={warnStroke}
                      fillOpacity={0.14}
                      stroke={warnStroke}
                      strokeWidth="1.4"
                      strokeDasharray="4 2"
                      vectorEffect="non-scaling-stroke"
                    />
                  );
                })}

                {selectedDim && (
                  <>
                    {(() => {
                      const delta = visualSvgDeltaByKey.get(selectedDim.dim_key);
                      const bounds = getEffectiveDimensionTextBounds(
                        selectedDim,
                        delta,
                        draggingDimKey === selectedDim.dim_key,
                        effectiveSvgOffsetByKey.get(selectedDim.dim_key) ?? null,
                      );
                      if (!bounds) return null;
                      const pad = Math.max(markerUnit * 0.5, 0.4);
                      const isColliding = collidingDimKeys.has(
                        selectedDim.dim_key,
                      );
                      const ringColor = isColliding ? warnStroke : selectionStroke;
                      return (
                        <rect
                          className="cad-dim-select-ring"
                          x={bounds.min_x - pad}
                          y={bounds.min_y - pad}
                          width={Math.max(
                            bounds.max_x - bounds.min_x + pad * 2,
                            0.5,
                          )}
                          height={Math.max(
                            bounds.max_y - bounds.min_y + pad * 2,
                            0.5,
                          )}
                          rx={markerUnit * 0.25}
                          fill={ringColor}
                          fillOpacity={
                            draggingDimKey === selectedDim.dim_key ? 0.17 : 0.1
                          }
                          stroke={ringColor}
                          strokeWidth={
                            draggingDimKey === selectedDim.dim_key ? 1.8 : 1.5
                          }
                          vectorEffect="non-scaling-stroke"
                        />
                      );
                    })()}
                    {selectedDim.defpoints.map((dp, idx) => (
                      <g
                        key={`locked-dp-${dp.x}-${dp.y}-${idx}`}
                        className="cad-dim-locked-defpoint"
                      >
                        <circle
                          cx={dp.x}
                          cy={dp.y}
                          r={markerUnit * 1.15}
                          fill="none"
                          stroke={lockStroke}
                          strokeWidth="1.2"
                          strokeOpacity={0.85}
                          vectorEffect="non-scaling-stroke"
                        />
                        <circle
                          cx={dp.x}
                          cy={dp.y}
                          r={markerUnit * 0.56}
                          fill={lockStroke}
                          stroke="var(--cad-bg)"
                          strokeWidth="1.2"
                          vectorEffect="non-scaling-stroke"
                        />
                      </g>
                    ))}
                  </>
                )}
              </g>
            )}

            {draftVisualsMounted && (
              <>
                <g
                  ref={datumCornerRef}
                  data-draft-overlay="true"
                  className="cad-datum-corners"
                  pointerEvents="none"
                  opacity={0}
                >
                  {draftFrameGeometry.corners.map((d, idx) => (
                    <path
                      key={idx}
                      d={d}
                      fill="none"
                      stroke="var(--cad-dimensions)"
                      strokeWidth="1.15"
                      vectorEffect="non-scaling-stroke"
                    />
                  ))}
                </g>

                {uniqueDefpoints.length > 0 && (
                  <g
                    ref={draftDefpointsRef}
                    data-draft-overlay="true"
                    className="cad-draft-defpoints"
                    pointerEvents="none"
                  >
                    {uniqueDefpoints.map((dp, idx) => (
                      <g key={`${dp.x}-${dp.y}-${idx}`}>
                        <circle
                          className="cad-draft-defpoint-ring"
                          cx={dp.x}
                          cy={dp.y}
                          r={markerUnit * 1.1}
                          fill="none"
                          stroke="#22c55e"
                          strokeWidth="1.1"
                          vectorEffect="non-scaling-stroke"
                          opacity={0}
                        />
                        <circle
                          className="cad-draft-defpoint-dot"
                          cx={dp.x}
                          cy={dp.y}
                          r={markerUnit * 0.52}
                          fill="#22c55e"
                          stroke="var(--cad-bg)"
                          strokeWidth="1.1"
                          vectorEffect="non-scaling-stroke"
                          opacity={0}
                        />
                      </g>
                    ))}
                  </g>
                )}

                <g
                  ref={dwgOverlayRef}
                  data-draft-overlay="true"
                  className="cad-dwg-trace"
                  pointerEvents="none"
                  opacity={0}
                >
                  <path
                    d={draftFrameGeometry.frameD}
                    fill="none"
                    stroke="var(--cad-grid)"
                    strokeWidth="0.85"
                    strokeDasharray="4 4"
                    vectorEffect="non-scaling-stroke"
                    opacity={0.7}
                  />
                  <path
                    ref={dwgFramePathRef}
                    d={draftFrameGeometry.frameD}
                    fill="none"
                    stroke="var(--cad-dimensions)"
                    strokeWidth={Math.max(visible[2] / 680, 0.04)}
                    opacity={0.78}
                  />
                  <g ref={dwgReticleRef} opacity={0.88}>
                    <circle
                      cx={draftFrameGeometry.fx0}
                      cy={draftFrameGeometry.fy0}
                      r={markerUnit * 0.62}
                      fill="var(--cad-bg)"
                      stroke="var(--cad-dimensions)"
                      strokeWidth="1.1"
                      vectorEffect="non-scaling-stroke"
                    />
                  </g>
                </g>

                <g
                  ref={penCursorRef}
                  data-draft-overlay="true"
                  className="cad-pen-cursor"
                  pointerEvents="none"
                  opacity={0}
                >
                  <line
                    x1={-markerUnit * 1.0}
                    y1={0}
                    x2={markerUnit * 1.0}
                    y2={0}
                    stroke="var(--cad-cavity)"
                    strokeWidth="0.95"
                    vectorEffect="non-scaling-stroke"
                  />
                  <line
                    x1={0}
                    y1={-markerUnit * 1.0}
                    x2={0}
                    y2={markerUnit * 1.0}
                    stroke="var(--cad-cavity)"
                    strokeWidth="0.95"
                    vectorEffect="non-scaling-stroke"
                  />
                  <circle
                    cx={0}
                    cy={0}
                    r={markerUnit * 0.4}
                    fill="var(--cad-cavity)"
                  />
                </g>
              </>
            )}

            {highlightState.highlightedDefpoints.length > 0 && (
              <g className="cad-defpoint-layer" pointerEvents="none">
                {highlightState.highlightedDefpoints.map((dp, idx) => (
                  <circle
                    key={`${dp.x}-${dp.y}-${idx}`}
                    className="cad-defpoint-marker"
                    cx={dp.x}
                    cy={dp.y}
                    r={markerUnit * 0.7}
                    fill="var(--accent, #3b82f6)"
                    stroke="var(--cad-bg)"
                    strokeWidth="1.2"
                    vectorEffect="non-scaling-stroke"
                  />
                ))}
              </g>
            )}

            {measureMode && (
              <g className="cad-measure-layer" pointerEvents="none">
                {measurement && (
                  <>
                    <polyline
                      className="cad-measure-guide"
                      points={`${measurement.start[0]},${measurement.start[1]} ${measurement.end[0]},${measurement.start[1]} ${measurement.end[0]},${measurement.end[1]}`}
                      fill="none"
                      stroke={measureStroke}
                      strokeOpacity="0.45"
                      strokeWidth="0.9"
                      strokeDasharray="3 3"
                      vectorEffect="non-scaling-stroke"
                    />
                    <line
                      className="cad-measure-line"
                      x1={measurement.start[0]}
                      y1={measurement.start[1]}
                      x2={measurement.end[0]}
                      y2={measurement.end[1]}
                      stroke={measureStroke}
                      strokeWidth="1.6"
                      strokeDasharray={measurement.locked ? undefined : "6 3"}
                      vectorEffect="non-scaling-stroke"
                    />
                    <circle
                      cx={measurement.end[0]}
                      cy={measurement.end[1]}
                      r={markerUnit * 0.65}
                      fill={measureStroke}
                      stroke="var(--cad-bg)"
                      strokeWidth="1"
                      vectorEffect="non-scaling-stroke"
                    />
                  </>
                )}
                {measureStart && (
                  <circle
                    cx={measureStart[0]}
                    cy={measureStart[1]}
                    r={markerUnit * 0.75}
                    fill={measureStroke}
                    stroke="var(--cad-bg)"
                    strokeWidth="1"
                    vectorEffect="non-scaling-stroke"
                  />
                )}
                {measureHover?.snapped && !measureEnd && (
                  <g className="cad-measure-snap">
                    {measureHover.snapKind === "center" ? (
                      <>
                        <circle
                          cx={measureHover.point[0]}
                          cy={measureHover.point[1]}
                          r={markerUnit * 1.1}
                          fill="none"
                          stroke={measureStroke}
                          strokeWidth="1.4"
                          vectorEffect="non-scaling-stroke"
                        />
                        <line
                          x1={measureHover.point[0] - markerUnit * 1.5}
                          y1={measureHover.point[1]}
                          x2={measureHover.point[0] + markerUnit * 1.5}
                          y2={measureHover.point[1]}
                          stroke={measureStroke}
                          strokeWidth="1"
                          vectorEffect="non-scaling-stroke"
                        />
                        <line
                          x1={measureHover.point[0]}
                          y1={measureHover.point[1] - markerUnit * 1.5}
                          x2={measureHover.point[0]}
                          y2={measureHover.point[1] + markerUnit * 1.5}
                          stroke={measureStroke}
                          strokeWidth="1"
                          vectorEffect="non-scaling-stroke"
                        />
                      </>
                    ) : (
                      <rect
                        x={measureHover.point[0] - markerUnit}
                        y={measureHover.point[1] - markerUnit}
                        width={markerUnit * 2}
                        height={markerUnit * 2}
                        fill="none"
                        stroke={measureStroke}
                        strokeWidth="1.4"
                        vectorEffect="non-scaling-stroke"
                      />
                    )}
                  </g>
                )}
              </g>
            )}
          </svg>
        ) : (
          <div className="cad-empty">
            <svg width="52" height="52" viewBox="0 0 52 52" aria-hidden="true">
              <path
                d="M7 12h38v28H7zM18 12v12q0 8 8 8t8-8V12M26 5v42"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
              />
            </svg>
            <h3>暂无预览</h3>
          </div>
        )}
      </div>

      <footer className="cad-legend">
        {GROUP_LABELS.map(([group, label]) => (
          <button
            key={group}
            type="button"
            className="legend-toggle is-static"
            aria-label={`${layers[group] ? "隐藏" : "显示"}${label}`}
            aria-pressed={layers[group]}
            onClick={() => toggleLayer(group)}
          >
            <i className={group} />
            {label}
          </button>
        ))}
      </footer>
      <span className="sr-only" role="status">
        {announcement}
      </span>
    </section>
  );
}
