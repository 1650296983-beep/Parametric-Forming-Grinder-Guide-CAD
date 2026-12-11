import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import {
  Camera,
  Check,
  Focus,
  Maximize2,
  Moon,
  Ruler,
  Sun,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { readStoredString, writeStoredString } from "./usePersistentState";
import type {
  DrawingPoint2D,
  DrawingPrimitive,
  DrawingPrimitiveGroup,
  DrawingScene,
} from "./types";

export type CanvasTheme = "dark" | "light";

export interface DrawingCanvasProps {
  scene: DrawingScene | null;
  taskId?: string | null;
  highlightRole?: string | null;
  highlightGroup?: DrawingPrimitiveGroup | null;
  onNotify?: (
    message: string,
    tone?: "success" | "info" | "warning" | "error",
  ) => void;
  onSelectRole?: (role: string | null) => void;
  defaultCanvasTheme?: CanvasTheme;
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
  const clean = Math.abs(value) < 0.0005 ? 0 : value;
  return clean.toFixed(2);
};

const viewFamily = (id: string): string => {
  if (id.startsWith("section_")) return "section";
  if (id.startsWith("side_")) return "side";
  return id;
};

const primitiveInspectKey = (primitive: DrawingPrimitive): string => {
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

function Primitive({
  primitive,
  highlighted,
  dimmed,
  interactive,
  onHoverStart,
  onHoverEnd,
  onSelect,
}: {
  primitive: DrawingPrimitive;
  highlighted: boolean;
  dimmed: boolean;
  interactive: boolean;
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
  const color = highlighted ? "var(--accent, #3b82f6)" : baseColor;
  const weights = STROKE_WEIGHTS[primitive.group];
  const strokeWidth = highlighted ? weights.active : weights.normal;
  const opacity = dimmed ? 0.32 : 1;
  const className = `cad-primitive${highlighted ? " is-highlighted" : ""}${dimmed ? " is-dimmed" : ""}`;

  const hoverProps = interactive
    ? {
        onPointerEnter: () => onHoverStart?.(primitive),
        onPointerLeave: () => onHoverEnd?.(),
        onClick: () => onSelect?.(primitive),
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
    return (
      <g className={className} opacity={opacity}>
        <polyline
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
            points={pointsAttr}
            fill="none"
            stroke="transparent"
            strokeWidth={10}
            vectorEffect="non-scaling-stroke"
            style={{ cursor: "pointer" }}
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

  return (
    <text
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
      fontWeight={highlighted ? 600 : undefined}
      textAnchor={primitive.anchor ?? "start"}
      dominantBaseline={primitive.baseline ?? "alphabetic"}
      transform={
        primitive.rotation
          ? `rotate(${primitive.rotation} ${primitive.position[0]} ${primitive.position[1]})`
          : undefined
      }
      style={interactive ? { cursor: "pointer" } : undefined}
      {...hoverProps}
    >
      {primitive.text}
    </text>
  );
}

export function DrawingCanvas({
  scene,
  taskId,
  highlightRole = null,
  highlightGroup = null,
  onNotify,
  onSelectRole,
  defaultCanvasTheme,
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

  const panelRef = useRef<HTMLElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const coordinates = useRef<HTMLOutputElement>(null);
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastDragMovedRef = useRef(false);
  const drag = useRef<{
    id: number;
    button: number;
    startX: number;
    startY: number;
    lastX: number;
    lastY: number;
    moved: boolean;
  } | null>(null);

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

  const box = useMemo(() => {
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
      // Same view refreshed (e.g. preview -> debug -> release or live tweak).
      const wRatio = prev.width > 0 ? nextWidth / prev.width : 1;
      const hRatio = prev.height > 0 ? nextHeight / prev.height : 1;
      if (wRatio < 0.35 || wRatio > 3 || hRatio < 0.35 || hRatio > 3) {
        const reset: Camera = { zoom: 1, x: 0, y: 0 };
        cameraRef.current = reset;
        setCamera(reset);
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

    const highlightedDefpoints: DrawingPoint2D[] = [];
    if (view && (hoveredKey || hasExternalRoleHighlight)) {
      const seenDp = new Set<string>();
      for (const primitive of view.primitives) {
        if (!primitive.defpoints?.length) continue;
        if (!isHighlighted(primitive)) continue;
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
  }, [hoveredPrimitive, measureMode, highlightRole, highlightGroup, view]);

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
        .querySelectorAll('[data-hit-target="true"]')
        .forEach((node) => node.remove());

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

      let serialized = new XMLSerializer().serializeToString(clone);
      serialized = serialized.replace(
        /var\((--[a-z0-9-]+)(?:\s*,\s*([^)]+))?\)/gi,
        (_match, name: string, fallback?: string) =>
          resolvedTokens.get(name) ?? fallback?.trim() ?? "#e8f1f8",
      );

      const svgBlob = new Blob([serialized], {
        type: "image/svg+xml;charset=utf-8",
      });
      const url = URL.createObjectURL(svgBlob);
      try {
        const image = await new Promise<HTMLImageElement>((resolve, reject) => {
          const img = new Image();
          img.onload = () => resolve(img);
          img.onerror = () => reject(new Error("SVG 渲染失败"));
          img.src = url;
        });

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

        let copiedToClipboard = false;
        if (
          typeof navigator !== "undefined" &&
          navigator.clipboard?.write &&
          typeof ClipboardItem !== "undefined"
        ) {
          try {
            await navigator.clipboard.write([
              new ClipboardItem({ "image/png": pngBlob }),
            ]);
            copiedToClipboard = true;
          } catch {
            copiedToClipboard = false;
          }
        }

        if (!copiedToClipboard) {
          const dlUrl = URL.createObjectURL(pngBlob);
          const anchor = document.createElement("a");
          anchor.href = dlUrl;
          anchor.download = `guide-${taskId ?? "preview"}-${view.id}.png`;
          document.body.appendChild(anchor);
          anchor.click();
          anchor.remove();
          setTimeout(() => URL.revokeObjectURL(dlUrl), 1000);
        }

        const msg = copiedToClipboard ? "已复制视图 PNG" : "已下载视图 PNG";
        setCopiedPng(true);
        if (copiedTimer.current) clearTimeout(copiedTimer.current);
        copiedTimer.current = setTimeout(() => setCopiedPng(false), 1500);
        setAnnouncement(msg);
        onNotify?.(msg, "success");
      } finally {
        URL.revokeObjectURL(url);
      }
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

  // Non-input canvas shortcuts: M (measure), F (fit cavity), 0 (fit all), 1-5 (views), Esc.
  useEffect(() => {
    if (!view || !scene) return;
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing || event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      if (isEditableEventTarget(event.target)) return;
      if (document.querySelector("dialog[open]")) return;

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
      if (event.key === "Escape" && measureMode) {
        event.preventDefault();
        if (measureStart || measureEnd) {
          clearMeasurement();
        } else {
          setMeasureMode(false);
          setMeasureHover(null);
          setAnnouncement("已关闭两点测量工具");
        }
      }
    };
    window.addEventListener("keydown", onGlobalKeyDown);
    return () => window.removeEventListener("keydown", onGlobalKeyDown);
  }, [
    clearMeasurement,
    fit,
    fitCavity,
    measureEnd,
    measureMode,
    measureStart,
    scene,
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

  const inspectSummary = useMemo(
    () =>
      hoveredPrimitive && !measureMode
        ? buildInspectSummary(hoveredPrimitive)
        : null,
    [hoveredPrimitive, measureMode],
  );

  const markerUnit = Math.max(visible[2] / 160, 0.02);
  const groups = GROUP_LABELS.map(([id]) => id);
  const sourceMeta = scene ? SOURCE_META[scene.source] : null;
  const measureStroke = canvasTheme === "light" ? "#b45309" : "#f59e0b";

  return (
    <section
      ref={panelRef}
      className="cad-panel"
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
        className={`cad-surface${measureMode ? " is-measuring" : ""}${isPanning ? " is-panning" : ""}`}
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
              className={`cad-source-dot ${sourceMeta.dotClass}`}
              aria-hidden="true"
              style={{
                width: "7px",
                height: "7px",
                borderRadius: "50%",
                backgroundColor: sourceMeta.dotColor,
                flexShrink: 0,
              }}
            />
            <span>{sourceMeta.label}</span>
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
            className="cad-inspect-hud"
            aria-live="polite"
            style={{
              position: "absolute",
              right: "14px",
              top: "12px",
              zIndex: 2,
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
              maxWidth: "min(340px, calc(100% - 140px))",
              padding: "4px 9px",
              borderRadius: "4px",
              border: "1px solid color-mix(in srgb, var(--cad-grid) 90%, transparent)",
              background: "color-mix(in srgb, var(--cad-bg-deep) 90%, transparent)",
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
              <span className="cad-inspect-badge" style={{ opacity: 0.8 }}>
                · {inspectSummary.detail}
              </span>
            )}
            {inspectSummary.auditOk !== null && (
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
              cursor: isPanning
                ? "grabbing"
                : measureMode
                  ? "crosshair"
                  : "grab",
            }}
            onKeyDown={(event) => {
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
              } else if (
                event.key === "Escape" &&
                !measureMode &&
                hoveredPrimitive
              ) {
                event.preventDefault();
                setHoveredPrimitive(null);
              }
            }}
            onDoubleClick={() => {
              if (!measureMode) fit();
            }}
            onPointerDown={(event) => {
              if (drag.current) return;
              if (event.button !== 0 && event.button !== 1) return;
              if (event.button === 1) event.preventDefault();
              drag.current = {
                id: event.pointerId,
                button: event.button,
                startX: event.clientX,
                startY: event.clientY,
                lastX: event.clientX,
                lastY: event.clientY,
                moved: false,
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
              setHoveredPrimitive(null);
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
              setIsPanning(false);
              if (event.currentTarget.hasPointerCapture(event.pointerId)) {
                event.currentTarget.releasePointerCapture(event.pointerId);
              }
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
              }
            }}
            onPointerCancel={(event) => {
              if (drag.current?.id === event.pointerId) {
                drag.current = null;
                setIsPanning(false);
                if (event.currentTarget.hasPointerCapture(event.pointerId)) {
                  event.currentTarget.releasePointerCapture(event.pointerId);
                }
              }
            }}
            onLostPointerCapture={() => {
              drag.current = null;
              setIsPanning(false);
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
                <g key={group} className="cad-layer-group">
                  {primitives.map((primitive) => {
                    const highlighted = highlightState.isHighlighted(primitive);
                    const dimmed =
                      highlightState.hasHighlight &&
                      !highlighted &&
                      group !== "center";
                    const canInteract =
                      !measureMode && !isPanning && isInspectable(primitive);
                    return (
                      <Primitive
                        key={primitive.id}
                        primitive={primitive}
                        highlighted={highlighted}
                        dimmed={dimmed}
                        interactive={canInteract}
                        onHoverStart={setHoveredPrimitive}
                        onHoverEnd={() => setHoveredPrimitive(null)}
                        onSelect={(selected) => {
                          if (lastDragMovedRef.current) return;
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
