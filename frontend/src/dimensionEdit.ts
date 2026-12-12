import type {
  DimensionAxis,
  DimensionOffsetOverride,
  DimensionTextBounds,
  DrawingPoint2D,
  DrawingPrimitive,
  DrawingScene,
  DrawingView,
} from "./types";

export const DIM_OFFSET_MIN_MM = -60;
export const DIM_OFFSET_MAX_MM = 60;
export const DIM_OFFSET_SNAP_NORMAL_MM = 0.5;
export const DIM_OFFSET_SNAP_FINE_MM = 0.1;
export const DIM_NUDGE_NORMAL_MM = 0.5;
export const DIM_NUDGE_FINE_MM = 0.1;
export const DIM_NUDGE_COARSE_MM = 2.0;
export const DIM_OFFSET_EPSILON_MM = 1e-4;
export const TEXT_OVERLAP_MARGIN_MM = 1.2;

export interface CadDelta {
  dx: number;
  dy: number;
}

export interface SvgDelta {
  svgDx: number;
  svgDy: number;
}

export interface DimensionTargetMeta {
  dim_key: string;
  handle?: string | null;
  role?: string | null;
}

export interface DimensionEditHistory {
  past: DimensionOffsetOverride[][];
  present: DimensionOffsetOverride[];
}

export interface ViewDimensionItem {
  dim_key: string;
  handle: string | null;
  role: string | null;
  dim_axis: DimensionAxis | null;
  display_text: string;
  measurement: number | null;
  layer: string | null;
  text_bounds: DimensionTextBounds | null;
  defpoints: DrawingPoint2D[];
  audit_ok: boolean | null;
  point_error: number | null;
}

export interface DimensionOverlap {
  firstDimKey: string;
  firstText: string;
  secondDimKey: string;
  secondText: string;
}

function cleanFloat(value: number): number {
  if (!Number.isFinite(value)) return 0;
  const rounded = Math.round(value * 10000) / 10000;
  return Math.abs(rounded) < 1e-9 ? 0 : rounded;
}

export function clampOffsetValue(value: number): number {
  if (!Number.isFinite(value)) return 0;
  const clamped = Math.max(
    DIM_OFFSET_MIN_MM,
    Math.min(DIM_OFFSET_MAX_MM, value),
  );
  return cleanFloat(clamped);
}

export function snapOffsetValue(
  value: number,
  stepMm = DIM_OFFSET_SNAP_NORMAL_MM,
): number {
  if (!Number.isFinite(value)) return 0;
  const safeStep = Number.isFinite(stepMm) && stepMm > 0 ? stepMm : 0.5;
  const snapped = Math.round(value / safeStep) * safeStep;
  return clampOffsetValue(snapped);
}

export function isNearZeroOffset(dx: number, dy: number): boolean {
  return (
    Math.abs(dx) < DIM_OFFSET_EPSILON_MM &&
    Math.abs(dy) < DIM_OFFSET_EPSILON_MM
  );
}

/**
 * Convert SVG Y-down delta into CAD Y-up delta (mm).
 */
export function svgDeltaToCadDelta(svgDx: number, svgDy: number): CadDelta {
  return {
    dx: cleanFloat(svgDx),
    dy: cleanFloat(-svgDy),
  };
}

/**
 * Convert CAD Y-up delta into SVG Y-down delta (mm).
 */
export function cadDeltaToSvgDelta(cadDx: number, cadDy: number): SvgDelta {
  return {
    svgDx: cleanFloat(cadDx),
    svgDy: cleanFloat(-cadDy),
  };
}

export function normalizeDimensionOffsets(
  offsets?: readonly DimensionOffsetOverride[] | null,
): DimensionOffsetOverride[] {
  if (!offsets || offsets.length === 0) return [];
  const byKey = new Map<string, DimensionOffsetOverride>();
  for (const item of offsets) {
    if (!item || typeof item.dim_key !== "string") continue;
    const key = item.dim_key.trim();
    if (!key) continue;
    const dx = clampOffsetValue(item.dx);
    const dy = clampOffsetValue(item.dy);
    if (isNearZeroOffset(dx, dy)) {
      byKey.delete(key);
      continue;
    }
    const normalized: DimensionOffsetOverride = {
      dim_key: key,
      dx,
      dy,
    };
    if (typeof item.handle === "string" && item.handle.trim()) {
      normalized.handle = item.handle.trim();
    }
    if (item.role !== undefined && item.role !== null && String(item.role).trim()) {
      normalized.role = String(item.role).trim();
    }
    byKey.set(key, normalized);
  }
  return Array.from(byKey.values()).sort((a, b) =>
    a.dim_key.localeCompare(b.dim_key),
  );
}

export function getOffsetForDimKey(
  offsets: readonly DimensionOffsetOverride[],
  dimKey: string,
): CadDelta {
  const found = offsets.find((item) => item.dim_key === dimKey);
  if (!found) return { dx: 0, dy: 0 };
  return {
    dx: clampOffsetValue(found.dx),
    dy: clampOffsetValue(found.dy),
  };
}

export function upsertDimensionOffset(
  offsets: readonly DimensionOffsetOverride[],
  next: DimensionOffsetOverride,
): DimensionOffsetOverride[] {
  const key = next.dim_key.trim();
  if (!key) return normalizeDimensionOffsets(offsets);
  const filtered = offsets.filter((item) => item.dim_key !== key);
  const dx = clampOffsetValue(next.dx);
  const dy = clampOffsetValue(next.dy);
  if (isNearZeroOffset(dx, dy)) {
    return normalizeDimensionOffsets(filtered);
  }
  return normalizeDimensionOffsets([
    ...filtered,
    {
      dim_key: key,
      handle: next.handle,
      role: next.role,
      dx,
      dy,
    },
  ]);
}

export function removeDimensionOffset(
  offsets: readonly DimensionOffsetOverride[],
  dimKey: string,
): DimensionOffsetOverride[] {
  return normalizeDimensionOffsets(
    offsets.filter((item) => item.dim_key !== dimKey),
  );
}

export function nudgeDimensionOffset(
  offsets: readonly DimensionOffsetOverride[],
  target: DimensionTargetMeta,
  cadStepDx: number,
  cadStepDy: number,
): DimensionOffsetOverride[] {
  const existing = offsets.find((item) => item.dim_key === target.dim_key);
  const nextDx = clampOffsetValue((existing?.dx ?? 0) + cadStepDx);
  const nextDy = clampOffsetValue((existing?.dy ?? 0) + cadStepDy);
  return upsertDimensionOffset(offsets, {
    dim_key: target.dim_key,
    handle: target.handle ?? existing?.handle,
    role: target.role ?? existing?.role,
    dx: nextDx,
    dy: nextDy,
  });
}

export function areOffsetsEqual(
  first?: readonly DimensionOffsetOverride[] | null,
  second?: readonly DimensionOffsetOverride[] | null,
): boolean {
  const a = normalizeDimensionOffsets(first);
  const b = normalizeDimensionOffsets(second);
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (
      a[i].dim_key !== b[i].dim_key ||
      Math.abs(a[i].dx - b[i].dx) >= DIM_OFFSET_EPSILON_MM ||
      Math.abs(a[i].dy - b[i].dy) >= DIM_OFFSET_EPSILON_MM
    ) {
      return false;
    }
  }
  return true;
}

export function createDimensionEditHistory(
  initial?: readonly DimensionOffsetOverride[] | null,
): DimensionEditHistory {
  return {
    past: [],
    present: normalizeDimensionOffsets(initial),
  };
}

export function commitDimensionEdit(
  history: DimensionEditHistory,
  next: readonly DimensionOffsetOverride[],
  maxEntries = 50,
): DimensionEditHistory {
  const normalized = normalizeDimensionOffsets(next);
  if (areOffsetsEqual(history.present, normalized)) {
    return history;
  }
  const nextPast = [...history.past, history.present];
  const trimmedPast =
    nextPast.length > maxEntries
      ? nextPast.slice(nextPast.length - maxEntries)
      : nextPast;
  return {
    past: trimmedPast,
    present: normalized,
  };
}

export function undoDimensionEdit(
  history: DimensionEditHistory,
): DimensionEditHistory {
  if (history.past.length === 0) return history;
  const previous = history.past[history.past.length - 1];
  return {
    past: history.past.slice(0, -1),
    present: previous,
  };
}

export function resetDimensionEdit(
  history: DimensionEditHistory,
): DimensionEditHistory {
  return commitDimensionEdit(history, []);
}

export function reconcileDimensionEditHistory(
  nextSaved?: readonly DimensionOffsetOverride[] | null,
): DimensionEditHistory {
  return createDimensionEditHistory(nextSaved);
}

export function isValidTextBounds(
  bounds: DimensionTextBounds | null | undefined,
): bounds is DimensionTextBounds {
  return Boolean(
    bounds &&
      Number.isFinite(bounds.min_x) &&
      Number.isFinite(bounds.min_y) &&
      Number.isFinite(bounds.max_x) &&
      Number.isFinite(bounds.max_y) &&
      bounds.max_x >= bounds.min_x &&
      bounds.max_y >= bounds.min_y,
  );
}

export function shiftTextBounds(
  bounds: DimensionTextBounds,
  svgDx: number,
  svgDy: number,
): DimensionTextBounds {
  return {
    min_x: cleanFloat(bounds.min_x + svgDx),
    min_y: cleanFloat(bounds.min_y + svgDy),
    max_x: cleanFloat(bounds.max_x + svgDx),
    max_y: cleanFloat(bounds.max_y + svgDy),
  };
}

export function textBoundsOverlap(
  first: DimensionTextBounds,
  second: DimensionTextBounds,
  margin = TEXT_OVERLAP_MARGIN_MM,
): boolean {
  return (
    first.min_x < second.max_x + margin &&
    second.min_x < first.max_x + margin &&
    first.min_y < second.max_y + margin &&
    second.min_y < first.max_y + margin
  );
}

function estimateBoundsFromTextPrimitive(
  primitive: Extract<DrawingPrimitive, { kind: "text" }>,
): DimensionTextBounds | null {
  const [x, y] = primitive.position;
  const height = primitive.height;
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(height) || height <= 0) {
    return null;
  }
  const textLen = Math.max(primitive.text.trim().length, 1);
  const width = textLen * height * 0.62;
  const anchor = primitive.anchor ?? "start";
  const baseline = primitive.baseline ?? "alphabetic";

  let left = x;
  if (anchor === "middle") left = x - width / 2;
  else if (anchor === "end") left = x - width;
  const right = left + width;

  let top = y - height;
  if (baseline === "central") top = y - height / 2;
  else if (baseline === "hanging") top = y;
  const bottom = top + height;

  const rotDeg = primitive.rotation ?? 0;
  if (!rotDeg || Math.abs(rotDeg) < 0.5) {
    return {
      min_x: cleanFloat(left),
      min_y: cleanFloat(top),
      max_x: cleanFloat(right),
      max_y: cleanFloat(bottom),
    };
  }
  const rad = (rotDeg * Math.PI) / 180;
  const cos = Math.cos(rad);
  const sin = Math.sin(rad);
  const corners: Array<[number, number]> = [
    [left, top],
    [right, top],
    [right, bottom],
    [left, bottom],
  ];
  const rotated = corners.map(([cx, cy]) => {
    const dx = cx - x;
    const dy = cy - y;
    return [x + dx * cos - dy * sin, y + dx * sin + dy * cos] as const;
  });
  return {
    min_x: cleanFloat(Math.min(...rotated.map((p) => p[0]))),
    min_y: cleanFloat(Math.min(...rotated.map((p) => p[1]))),
    max_x: cleanFloat(Math.max(...rotated.map((p) => p[0]))),
    max_y: cleanFloat(Math.max(...rotated.map((p) => p[1]))),
  };
}

export function extractViewDimensions(
  view: DrawingView | null | undefined,
): ViewDimensionItem[] {
  if (!view) return [];
  const items = new Map<
    string,
    {
      dim_key: string;
      handle: string | null;
      role: string | null;
      dim_axis: DimensionAxis | null;
      display_text: string;
      measurement: number | null;
      layer: string | null;
      text_bounds: DimensionTextBounds | null;
      fallback_bounds: DimensionTextBounds | null;
      defpoints: DrawingPoint2D[];
      seenDp: Set<string>;
      audit_ok: boolean | null;
      point_error: number | null;
    }
  >();

  for (const primitive of view.primitives) {
    if (primitive.group !== "dimensions" || !primitive.dim_key) continue;
    const key = primitive.dim_key;
    let entry = items.get(key);
    if (!entry) {
      entry = {
        dim_key: key,
        handle: primitive.dim_handle ?? primitive.handle ?? null,
        role: primitive.role ?? null,
        dim_axis: primitive.dim_axis ?? null,
        display_text: "",
        measurement:
          typeof primitive.measurement === "number" &&
          Number.isFinite(primitive.measurement)
            ? primitive.measurement
            : null,
        layer: primitive.layer ?? null,
        text_bounds: null,
        fallback_bounds: null,
        defpoints: [],
        seenDp: new Set(),
        audit_ok:
          typeof primitive.audit_ok === "boolean" ? primitive.audit_ok : null,
        point_error:
          typeof primitive.point_error === "number" &&
          Number.isFinite(primitive.point_error)
            ? primitive.point_error
            : null,
      };
      items.set(key, entry);
    }

    if (!entry.handle && (primitive.dim_handle || primitive.handle)) {
      entry.handle = primitive.dim_handle ?? primitive.handle ?? null;
    }
    if (!entry.role && primitive.role) {
      entry.role = primitive.role;
    }
    if (!entry.dim_axis && primitive.dim_axis) {
      entry.dim_axis = primitive.dim_axis;
    }
    if (!entry.display_text && primitive.display_text?.trim()) {
      entry.display_text = primitive.display_text.trim();
    }
    if (primitive.kind === "text") {
      if (!entry.display_text && primitive.text.trim()) {
        entry.display_text = primitive.text.trim();
      }
      if (!entry.fallback_bounds) {
        entry.fallback_bounds = estimateBoundsFromTextPrimitive(primitive);
      }
    }
    if (!entry.text_bounds && isValidTextBounds(primitive.text_bounds)) {
      entry.text_bounds = primitive.text_bounds;
    }
    if (primitive.defpoints?.length) {
      for (const dp of primitive.defpoints) {
        if (!Number.isFinite(dp.x) || !Number.isFinite(dp.y)) continue;
        const dpKey = `${Math.round(dp.x * 1000)}:${Math.round(dp.y * 1000)}`;
        if (!entry.seenDp.has(dpKey)) {
          entry.seenDp.add(dpKey);
          entry.defpoints.push({ x: dp.x, y: dp.y });
        }
      }
    }
  }

  return Array.from(items.values()).map((entry) => ({
    dim_key: entry.dim_key,
    handle: entry.handle,
    role: entry.role,
    dim_axis: entry.dim_axis,
    display_text:
      entry.display_text ||
      (entry.measurement !== null ? entry.measurement.toFixed(2) : entry.dim_key),
    measurement: entry.measurement,
    layer: entry.layer,
    text_bounds: entry.text_bounds ?? entry.fallback_bounds,
    defpoints: entry.defpoints,
    audit_ok: entry.audit_ok,
    point_error: entry.point_error,
  }));
}

/**
 * Compute per-dimension visual SVG delta (effectiveDraft - rendered) for live preview.
 */
export function computeVisualSvgDeltaMap(
  draftOffsets: readonly DimensionOffsetOverride[],
  renderedOffsets: readonly DimensionOffsetOverride[],
  activeDrag?: { dimKey: string; dx: number; dy: number } | null,
): Map<string, SvgDelta> {
  const keys = new Set<string>();
  for (const item of draftOffsets) keys.add(item.dim_key);
  for (const item of renderedOffsets) keys.add(item.dim_key);
  if (activeDrag) keys.add(activeDrag.dimKey);

  const result = new Map<string, SvgDelta>();
  for (const dimKey of keys) {
    const effective =
      activeDrag && activeDrag.dimKey === dimKey
        ? { dx: activeDrag.dx, dy: activeDrag.dy }
        : getOffsetForDimKey(draftOffsets, dimKey);
    const rendered = getOffsetForDimKey(renderedOffsets, dimKey);
    const cadDx = cleanFloat(effective.dx - rendered.dx);
    const cadDy = cleanFloat(effective.dy - rendered.dy);
    if (!isNearZeroOffset(cadDx, cadDy)) {
      result.set(dimKey, cadDeltaToSvgDelta(cadDx, cadDy));
    }
  }
  return result;
}

export function findViewDimensionOverlaps(
  dimensions: readonly ViewDimensionItem[],
  visualSvgDeltaByKey: ReadonlyMap<string, SvgDelta>,
  margin = TEXT_OVERLAP_MARGIN_MM,
): DimensionOverlap[] {
  const positioned: Array<{
    dim_key: string;
    display_text: string;
    bounds: DimensionTextBounds;
  }> = [];

  for (const dim of dimensions) {
    if (!isValidTextBounds(dim.text_bounds)) continue;
    const delta = visualSvgDeltaByKey.get(dim.dim_key);
    const bounds = delta
      ? shiftTextBounds(dim.text_bounds, delta.svgDx, delta.svgDy)
      : dim.text_bounds;
    positioned.push({
      dim_key: dim.dim_key,
      display_text: dim.display_text,
      bounds,
    });
  }

  const overlaps: DimensionOverlap[] = [];
  for (let i = 0; i < positioned.length; i += 1) {
    for (let j = i + 1; j < positioned.length; j += 1) {
      if (textBoundsOverlap(positioned[i].bounds, positioned[j].bounds, margin)) {
        overlaps.push({
          firstDimKey: positioned[i].dim_key,
          firstText: positioned[i].display_text,
          secondDimKey: positioned[j].dim_key,
          secondText: positioned[j].display_text,
        });
      }
    }
  }
  return overlaps;
}

export function findSceneDimensionOverlaps(
  scene: DrawingScene | null | undefined,
  visualSvgDeltaByKey: ReadonlyMap<string, SvgDelta>,
  margin = TEXT_OVERLAP_MARGIN_MM,
): DimensionOverlap[] {
  if (!scene) return [];
  const all: DimensionOverlap[] = [];
  for (const view of scene.views) {
    const dims = extractViewDimensions(view);
    all.push(...findViewDimensionOverlaps(dims, visualSvgDeltaByKey, margin));
  }
  return all;
}

export function getOverlapsForDimKey(
  overlaps: readonly DimensionOverlap[],
  dimKey: string,
): Array<{ otherDimKey: string; otherText: string }> {
  const result: Array<{ otherDimKey: string; otherText: string }> = [];
  for (const pair of overlaps) {
    if (pair.firstDimKey === dimKey) {
      result.push({
        otherDimKey: pair.secondDimKey,
        otherText: pair.secondText,
      });
    } else if (pair.secondDimKey === dimKey) {
      result.push({
        otherDimKey: pair.firstDimKey,
        otherText: pair.firstText,
      });
    }
  }
  return result;
}
