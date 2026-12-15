import type {
  DimensionAxis,
  DimensionOffsetOverride,
  DimensionTextBounds,
  DrawingPoint2D,
  DrawingPrimitive,
  DrawingScene,
  DrawingView,
  RadialArcSpan,
  RadialDimensionStyle,
  RadialLayout,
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
  is_diameter: boolean;
  radial_center: DrawingPoint2D | null;
  radial_target: DrawingPoint2D | null;
  radial_opposite: DrawingPoint2D | null;
  radial_style: RadialDimensionStyle | null;
  radial_layout?: RadialLayout;
  arc_span: RadialArcSpan | null;
  base_text_position: DrawingPoint2D | null;
  radius: number | null;
  text_height: number | null;
  text_position: DrawingPoint2D | null;
  dim_line_coord: number | null;
  extension_overshoot: number;
  extension_gap: number;
}

export interface ConstrainedDragOffsetInput {
  axis: DimensionAxis | null;
  base: CadDelta;
  rawDelta: CadDelta;
  stepMm?: number;
  shiftKey?: boolean;
}

export interface LinearExtensionLineGuide {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface DoglegLeaderPreviewInput {
  isDiameter: boolean;
  radialCenter: DrawingPoint2D;
  radialTarget: DrawingPoint2D;
  radialOpposite?: DrawingPoint2D | null;
  targetTextCenter: DrawingPoint2D;
  text: string;
  textHeight?: number | null;
  arrowLength?: number | null;
  arrowHalfWidth?: number | null;
}

export interface DoglegArrowPolygon {
  tip: DrawingPoint2D;
  base1: DrawingPoint2D;
  base2: DrawingPoint2D;
}

export interface DoglegLeaderPreview {
  attachPoint: DrawingPoint2D;
  elbowPoint: DrawingPoint2D;
  shelfEndPoint: DrawingPoint2D;
  textAnchor: DrawingPoint2D;
  textHeight: number;
  textBounds: DimensionTextBounds;
  side: 1 | -1;
  usedRadialRay: boolean;
  diameterBar: [DrawingPoint2D, DrawingPoint2D] | null;
  leaderSegment: [DrawingPoint2D, DrawingPoint2D];
  shelfSegment: [DrawingPoint2D, DrawingPoint2D];
  arrows: DoglegArrowPolygon[];
}

export interface AlignedRadialPreviewInput {
  radialCenter: DrawingPoint2D;
  radialTarget: DrawingPoint2D;
  targetTextCenter: DrawingPoint2D;
  text: string;
  arcSpan?: RadialArcSpan | null;
  radius?: number | null;
  textHeight?: number | null;
  arrowLength?: number | null;
  arrowHalfWidth?: number | null;
  dimExe?: number | null;
  dimGap?: number | null;
}

export interface AlignedRadialPreview {
  style: "aligned_arc_extension";
  center: DrawingPoint2D;
  radius: number;
  angleDeg: number;
  attachPoint: DrawingPoint2D;
  radialSegment: [DrawingPoint2D, DrawingPoint2D];
  extensionArcPoints: [number, number][] | null;
  extensionArcStartDeg: number | null;
  extensionArcEndDeg: number | null;
  isInsideArc: boolean;
  arrow: DoglegArrowPolygon;
  textAnchor: DrawingPoint2D;
  textHeight: number;
  textRotationDeg: number;
  svgTextRotationDeg: number;
  textBounds: DimensionTextBounds;
}

export type RadialPreview =
  | ({ style: "dogleg" } & DoglegLeaderPreview)
  | AlignedRadialPreview;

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

/**
 * Constrain a CAD drag offset according to QCAD / FreeCAD TechDraw rules:
 * - Vertical linear dim ("x"): default locks dy to base.dy (0 when centered), moving only dx;
 *   holding Shift unlocks parallel text sliding along dy.
 * - Horizontal linear dim ("y"): default locks dx to base.dx (0 when centered), moving only dy;
 *   holding Shift unlocks parallel text sliding along dx.
 * - Radial / diameter dim ("radial"): free 2D positioning.
 */
export function computeConstrainedDragOffset({
  axis,
  base,
  rawDelta,
  stepMm = DIM_OFFSET_SNAP_NORMAL_MM,
  shiftKey = false,
}: ConstrainedDragOffsetInput): CadDelta {
  if (axis === "x") {
    return {
      dx: snapOffsetValue(base.dx + rawDelta.dx, stepMm),
      dy: shiftKey
        ? snapOffsetValue(base.dy + rawDelta.dy, stepMm)
        : clampOffsetValue(base.dy),
    };
  }
  if (axis === "y") {
    return {
      dx: shiftKey
        ? snapOffsetValue(base.dx + rawDelta.dx, stepMm)
        : clampOffsetValue(base.dx),
      dy: snapOffsetValue(base.dy + rawDelta.dy, stepMm),
    };
  }
  return {
    dx: snapOffsetValue(base.dx + rawDelta.dx, stepMm),
    dy: snapOffsetValue(base.dy + rawDelta.dy, stepMm),
  };
}

function isFinitePoint(
  point: DrawingPoint2D | null | undefined,
): point is DrawingPoint2D {
  return Boolean(
    point && Number.isFinite(point.x) && Number.isFinite(point.y),
  );
}

function svgPointToCad(point: DrawingPoint2D): DrawingPoint2D {
  return { x: point.x, y: -point.y };
}

function cadPointToSvg(point: DrawingPoint2D): DrawingPoint2D {
  return { x: cleanFloat(point.x), y: cleanFloat(-point.y) };
}

function makeCadArrowPolygon(
  tip: DrawingPoint2D,
  baseDir: DrawingPoint2D,
  arrowLen: number,
  halfWidth: number,
): DoglegArrowPolygon {
  const len = Math.hypot(baseDir.x, baseDir.y);
  const ux = len > 1e-9 ? baseDir.x / len : 1;
  const uy = len > 1e-9 ? baseDir.y / len : 0;
  const bx = tip.x + ux * arrowLen;
  const by = tip.y + uy * arrowLen;
  const px = -uy * halfWidth;
  const py = ux * halfWidth;
  return {
    tip: cadPointToSvg(tip),
    base1: cadPointToSvg({ x: bx + px, y: by + py }),
    base2: cadPointToSvg({ x: bx - px, y: by - py }),
  };
}

/**
 * Compute 1:1 WYSIWYG GB/T 4458.4 / FreeCAD TechDraw dogleg leader geometry
 * for radial and diameter dimensions in SVG Y-down coordinates.
 *
 * Matches backend `_translate_radial_dimension_text` math identically (run in
 * CAD Y-up and converted back to SVG Y-down) so release + backend sync has
 * zero visual jump.
 */
export function computeDoglegLeaderPreview(
  input: DoglegLeaderPreviewInput,
): DoglegLeaderPreview {
  const h =
    typeof input.textHeight === "number" &&
    Number.isFinite(input.textHeight) &&
    input.textHeight > 0.1
      ? input.textHeight
      : 2.5;
  const arrowLen =
    typeof input.arrowLength === "number" &&
    Number.isFinite(input.arrowLength) &&
    input.arrowLength > 0.1
      ? input.arrowLength
      : Math.max(1.2, Math.min(3.5, h * (2.5 / 3.5)));
  const arrowHalfW =
    typeof input.arrowHalfWidth === "number" &&
    Number.isFinite(input.arrowHalfWidth) &&
    input.arrowHalfWidth > 0.05
      ? input.arrowHalfWidth
      : arrowLen * (0.42 / 2.5);

  const cleanText = input.text.trim();
  const textWidth = Math.max(Math.max(cleanText.length, 1) * h * 0.68, h * 2.5);
  const shelfPad = Math.max(0.8, h * 0.35);
  const shelfLen = textWidth + 2 * shelfPad;
  const textGap = Math.max(0.55, h * 0.25);
  const minLead = Math.max(arrowLen * 0.8, 1.5);

  const T = svgPointToCad(input.targetTextCenter);
  const targetCad = svgPointToCad(input.radialTarget);
  const centerInCad = svgPointToCad(input.radialCenter);

  let attachCad: DrawingPoint2D;
  let uOut: DrawingPoint2D;
  let radius: number;
  let diameterBar: [DrawingPoint2D, DrawingPoint2D] | null = null;
  let diamP1: DrawingPoint2D | null = null;
  let diamP2: DrawingPoint2D | null = null;
  let diamU: DrawingPoint2D = { x: 1, y: 0 };
  let diamLen = 0;

  if (input.isDiameter) {
    diamP2 = targetCad;
    diamP1 = isFinitePoint(input.radialOpposite)
      ? svgPointToCad(input.radialOpposite)
      : {
          x: 2 * centerInCad.x - diamP2.x,
          y: 2 * centerInCad.y - diamP2.y,
        };
    const centerCad = {
      x: (diamP1.x + diamP2.x) / 2,
      y: (diamP1.y + diamP2.y) / 2,
    };
    diamLen = Math.hypot(diamP2.x - diamP1.x, diamP2.y - diamP1.y);
    radius = diamLen / 2;
    diamU =
      diamLen > 1e-6
        ? { x: (diamP2.x - diamP1.x) / diamLen, y: (diamP2.y - diamP1.y) / diamLen }
        : { x: 1, y: 0 };
    const dot =
      (T.x - centerCad.x) * diamU.x + (T.y - centerCad.y) * diamU.y;
    if (dot >= 0) {
      attachCad = diamP2;
      uOut = diamU;
    } else {
      attachCad = diamP1;
      uOut = { x: -diamU.x, y: -diamU.y };
    }
    diameterBar = [cadPointToSvg(diamP1), cadPointToSvg(diamP2)];
  } else {
    attachCad = targetCad;
    radius = Math.hypot(
      attachCad.x - centerInCad.x,
      attachCad.y - centerInCad.y,
    );
    uOut =
      radius > 1e-6
        ? {
            x: (attachCad.x - centerInCad.x) / radius,
            y: (attachCad.y - centerInCad.y) / radius,
          }
        : { x: 1, y: 0 };
  }

  const ey = T.y - textGap - 0.5 * h;

  let usedRadialRay = false;
  let side: 1 | -1 = T.x >= attachCad.x ? 1 : -1;
  let elbowCad: DrawingPoint2D | null = null;

  if (input.isDiameter || radius > 5.0) {
    const ray = input.isDiameter
      ? uOut
      : (T.x - attachCad.x) * uOut.x + (T.y - attachCad.y) * uOut.y >= 0
        ? uOut
        : { x: -uOut.x, y: -uOut.y };
    if (Math.abs(ray.y) >= 0.22) {
      const tHit = (ey - attachCad.y) / ray.y;
      if (tHit > minLead && tHit <= 45.0) {
        const candidateE: DrawingPoint2D = {
          x: attachCad.x + tHit * ray.x,
          y: ey,
        };
        // Avoid acute hairpin doglegs when radial ray already leans strongly left/right.
        if (Math.abs(ray.x) > 0.5) {
          const raySide: 1 | -1 = ray.x >= 0 ? 1 : -1;
          if (raySide * (T.x - candidateE.x) >= 0) {
            usedRadialRay = true;
            side = raySide;
            elbowCad = candidateE;
          }
        } else {
          usedRadialRay = true;
          side = T.x >= candidateE.x ? 1 : -1;
          elbowCad = candidateE;
        }
      }
    }
  }

  if (!usedRadialRay || !elbowCad) {
    usedRadialRay = false;
    side = T.x >= attachCad.x ? 1 : -1;
    const rawEx = T.x - side * (shelfLen * 0.5);
    const ex =
      side === 1
        ? Math.max(rawEx, attachCad.x + minLead)
        : Math.min(rawEx, attachCad.x - minLead);
    elbowCad = { x: ex, y: ey };
  }

  let shelfEndX: number;
  let textCenterX: number;
  if (usedRadialRay) {
    const reach = Math.max(
      shelfLen,
      side * (T.x - elbowCad.x) + textWidth * 0.5 + shelfPad,
    );
    shelfEndX = elbowCad.x + side * reach;
    const inset = textWidth * 0.5 + shelfPad;
    const minTextX = Math.min(elbowCad.x, shelfEndX) + inset;
    const maxTextX = Math.max(elbowCad.x, shelfEndX) - inset;
    textCenterX = Math.max(minTextX, Math.min(maxTextX, T.x));
  } else {
    shelfEndX = elbowCad.x + side * shelfLen;
    textCenterX = (elbowCad.x + shelfEndX) / 2;
  }

  const textCenterY = ey + textGap + 0.5 * h;
  const shelfEndCad: DrawingPoint2D = { x: shelfEndX, y: ey };
  const textAnchorCad: DrawingPoint2D = { x: textCenterX, y: textCenterY };

  const arrows: DoglegArrowPolygon[] = [];
  if (input.isDiameter && diamP1 && diamP2) {
    const externalArrows = diamLen < 2.2 * arrowLen;
    if (externalArrows) {
      arrows.push(
        makeCadArrowPolygon(
          diamP1,
          { x: -diamU.x, y: -diamU.y },
          arrowLen,
          arrowHalfW,
        ),
        makeCadArrowPolygon(diamP2, diamU, arrowLen, arrowHalfW),
      );
    } else {
      arrows.push(
        makeCadArrowPolygon(diamP1, diamU, arrowLen, arrowHalfW),
        makeCadArrowPolygon(
          diamP2,
          { x: -diamU.x, y: -diamU.y },
          arrowLen,
          arrowHalfW,
        ),
      );
    }
  } else {
    const dirX = elbowCad.x - attachCad.x;
    const dirY = elbowCad.y - attachCad.y;
    const dirLen = Math.hypot(dirX, dirY);
    const arrowDir =
      dirLen > 1e-6 ? { x: dirX / dirLen, y: dirY / dirLen } : uOut;
    arrows.push(makeCadArrowPolygon(attachCad, arrowDir, arrowLen, arrowHalfW));
  }

  const attachSvg = cadPointToSvg(attachCad);
  const elbowSvg = cadPointToSvg(elbowCad);
  const shelfEndSvg = cadPointToSvg(shelfEndCad);
  const textAnchorSvg = cadPointToSvg(textAnchorCad);

  const textBounds: DimensionTextBounds = {
    min_x: cleanFloat(textCenterX - textWidth / 2),
    min_y: cleanFloat(-(textCenterY + h / 2)),
    max_x: cleanFloat(textCenterX + textWidth / 2),
    max_y: cleanFloat(-(textCenterY - h / 2)),
  };

  return {
    attachPoint: attachSvg,
    elbowPoint: elbowSvg,
    shelfEndPoint: shelfEndSvg,
    textAnchor: textAnchorSvg,
    textHeight: cleanFloat(h),
    textBounds,
    side,
    usedRadialRay,
    diameterBar,
    leaderSegment: [attachSvg, elbowSvg],
    shelfSegment: [elbowSvg, shelfEndSvg],
    arrows,
  };
}

function normalizeAngle360(deg: number): number {
  if (!Number.isFinite(deg)) return 0;
  const mod = deg % 360;
  return mod < 0 ? mod + 360 : mod;
}

/**
 * Normalize a CAD CCW angle (degrees) into GB/T 4458.4 readable range (-90, +90],
 * so text always reads left-to-right or bottom-to-top.
 */
export function normalizeReadableDeg(angleDeg: number): number {
  if (!Number.isFinite(angleDeg)) return 0;
  let angle = normalizeAngle360(angleDeg);
  if (angle > 180) angle -= 360;
  if (angle > 90 + 1e-6) angle -= 180;
  else if (angle <= -90 + 1e-6) angle += 180;
  return cleanFloat(angle);
}

export function isValidArcSpan(
  span: RadialArcSpan | null | undefined,
): span is RadialArcSpan {
  return Boolean(
    span &&
      Number.isFinite(span.start_angle_deg) &&
      Number.isFinite(span.end_angle_deg),
  );
}

/**
 * Return whether CAD CCW angleDeg lies inside the physical CCW arc [start, end].
 */
export function isAngleInsideCcwArc(
  angleDeg: number,
  arcSpan: RadialArcSpan,
): boolean {
  const rawSpan = arcSpan.end_angle_deg - arcSpan.start_angle_deg;
  if (Math.abs(rawSpan) >= 360 - 1e-6) return true;
  const start = normalizeAngle360(arcSpan.start_angle_deg);
  const end = normalizeAngle360(arcSpan.end_angle_deg);
  const sweep = normalizeAngle360(end - start);
  const offset = normalizeAngle360(angleDeg - start);
  return offset <= sweep + 1e-6 || offset >= 360 - 1e-6;
}

export function resolveRadialStyle(
  dim: Pick<
    ViewDimensionItem,
    "is_diameter" | "radial_style" | "role" | "arc_span"
  >,
): RadialDimensionStyle {
  if (dim.is_diameter) return "dogleg";
  if (
    dim.radial_style === "aligned_arc_extension" ||
    dim.radial_style === "dogleg"
  ) {
    return dim.radial_style;
  }
  const normalizedRole = (dim.role ?? "").trim().toLowerCase();
  if (
    isValidArcSpan(dim.arc_span) &&
    (normalizedRole === "r_form" ||
      normalizedRole === "wheel_radius" ||
      normalizedRole === "wheel_r80")
  ) {
    return "aligned_arc_extension";
  }
  return "dogleg";
}

/**
 * Compute GB/T 4458.4 + ISO 129-1 aligned-radial preview with optional concentric
 * extension arc (matching AutoCAD ACAD_DSTYLE_DIMRADIAL_EXTENSION):
 * - Shortened concave radial line starting at arrow base (dp4 - dimasz*u), bounded
 *   strictly between dp4 and center (never crossing through center).
 * - Outward-pointing SOLID arrowhead locked at dp4 on the concentric circle.
 * - Concentric extension ARC polyline bridging the shorter angular path from the
 *   nearer physical arc endpoint to theta + overshoot (dimexe / R) whenever theta
 *   lies outside the physical CCW arc span.
 * - Aligned MTEXT rotated to (-90, +90] on the readable "above" side by
 *   dimgap + 0.5*textHeight — zero horizontal dogleg shelf.
 */
export function computeAlignedRadialPreview(
  input: AlignedRadialPreviewInput,
): AlignedRadialPreview {
  const h =
    typeof input.textHeight === "number" &&
    Number.isFinite(input.textHeight) &&
    input.textHeight > 0.1
      ? input.textHeight
      : 2.5;
  const requestedArrowLen =
    typeof input.arrowLength === "number" &&
    Number.isFinite(input.arrowLength) &&
    input.arrowLength > 0.1
      ? input.arrowLength
      : 2.0;
  const dimExe =
    typeof input.dimExe === "number" &&
    Number.isFinite(input.dimExe) &&
    input.dimExe >= 0
      ? input.dimExe
      : 2.0;
  const dimGap =
    typeof input.dimGap === "number" &&
    Number.isFinite(input.dimGap) &&
    input.dimGap >= 0
      ? input.dimGap
      : Math.max(0.55, Math.min(1.5, h * (1.5 / 3.5)));

  const centerCad = svgPointToCad(input.radialCenter);
  const initialTargetCad = svgPointToCad(input.radialTarget);
  const cursorCad = svgPointToCad(input.targetTextCenter);

  const inferredRadius = Math.hypot(
    initialTargetCad.x - centerCad.x,
    initialTargetCad.y - centerCad.y,
  );
  const radius =
    typeof input.radius === "number" &&
    Number.isFinite(input.radius) &&
    input.radius > 1e-6
      ? input.radius
      : inferredRadius > 1e-6
        ? inferredRadius
        : 1.0;

  const arrowLen = Math.min(requestedArrowLen, Math.max(0.4, radius * 0.45));
  const arrowHalfW =
    typeof input.arrowHalfWidth === "number" &&
    Number.isFinite(input.arrowHalfWidth) &&
    input.arrowHalfWidth > 0.05
      ? input.arrowHalfWidth
      : arrowLen * (0.42 / 2.5);

  const vx = cursorCad.x - centerCad.x;
  const vy = cursorCad.y - centerCad.y;
  const distP = Math.hypot(vx, vy);
  let thetaRad: number;
  if (distP > 1e-6) {
    thetaRad = Math.atan2(vy, vx);
  } else if (inferredRadius > 1e-6) {
    thetaRad = Math.atan2(
      initialTargetCad.y - centerCad.y,
      initialTargetCad.x - centerCad.x,
    );
  } else {
    thetaRad = Math.PI / 2;
  }

  const thetaDeg = cleanFloat(normalizeAngle360((thetaRad * 180) / Math.PI));
  const u: DrawingPoint2D = {
    x: Math.cos(thetaRad),
    y: Math.sin(thetaRad),
  };
  const dp4Cad: DrawingPoint2D = {
    x: centerCad.x + radius * u.x,
    y: centerCad.y + radius * u.y,
  };

  let isInsideArc = true;
  let extensionArcPoints: [number, number][] | null = null;
  let extensionArcStartDeg: number | null = null;
  let extensionArcEndDeg: number | null = null;

  if (isValidArcSpan(input.arcSpan)) {
    isInsideArc = isAngleInsideCcwArc(thetaDeg, input.arcSpan);
    if (!isInsideArc) {
      const start = normalizeAngle360(input.arcSpan.start_angle_deg);
      const end = normalizeAngle360(input.arcSpan.end_angle_deg);
      const arcSweep = normalizeAngle360(end - start);
      const gapSweep = Math.max(0, 360 - arcSweep);
      const cwFromStart = normalizeAngle360(start - thetaDeg);
      const ccwFromEnd = normalizeAngle360(thetaDeg - end);
      const rawOvershootDeg =
        radius > 1e-6 ? (dimExe / radius) * (180 / Math.PI) : 0;

      let sampleStartDeg: number;
      let sampleSweepDeg: number;
      if (cwFromStart <= ccwFromEnd) {
        const overshootDeg = Math.min(
          rawOvershootDeg,
          25,
          Math.max(0, gapSweep - cwFromStart - 0.5),
        );
        sampleStartDeg = thetaDeg - overshootDeg;
        sampleSweepDeg = cwFromStart + overshootDeg;
        extensionArcStartDeg = cleanFloat(normalizeAngle360(sampleStartDeg));
        extensionArcEndDeg = cleanFloat(start);
      } else {
        const overshootDeg = Math.min(
          rawOvershootDeg,
          25,
          Math.max(0, gapSweep - ccwFromEnd - 0.5),
        );
        sampleStartDeg = end;
        sampleSweepDeg = ccwFromEnd + overshootDeg;
        extensionArcStartDeg = cleanFloat(end);
        extensionArcEndDeg = cleanFloat(
          normalizeAngle360(thetaDeg + overshootDeg),
        );
      }

      const segments = Math.max(
        8,
        Math.min(96, Math.ceil(Math.abs(sampleSweepDeg) / 2.5)),
      );
      const arcPts: [number, number][] = [];
      for (let i = 0; i <= segments; i += 1) {
        const angleRad =
          ((sampleStartDeg + (sampleSweepDeg * i) / segments) * Math.PI) / 180;
        const ptSvg = cadPointToSvg({
          x: centerCad.x + radius * Math.cos(angleRad),
          y: centerCad.y + radius * Math.sin(angleRad),
        });
        arcPts.push([ptSvg.x, ptSvg.y]);
      }
      extensionArcPoints = arcPts;
    }
  }

  const cleanText = input.text.trim();
  const textWidth = Math.max(Math.max(cleanText.length, 1) * h * 0.65, h * 2.2);
  const textPad = Math.max(0.6, h * 0.25);
  const tailPad = Math.max(0.8, h * 0.3);

  const sStart = arrowLen;
  const centerMargin = Math.min(1.5, radius * 0.1);
  const sMaxLine = Math.min(
    radius * 0.95,
    Math.max(sStart + 0.25, radius - centerMargin),
  );
  const sTextMin = sStart + textPad + textWidth * 0.5;
  const sTextMax = sMaxLine - textWidth * 0.5 - tailPad;
  const sCursor = radius - distP;

  let sText: number;
  let sEnd: number;
  if (sTextMin <= sTextMax) {
    sText = Math.max(sTextMin, Math.min(sTextMax, sCursor));
    sEnd = Math.min(
      sMaxLine,
      Math.max(sStart + 0.5, sText + textWidth * 0.5 + tailPad),
    );
  } else {
    sEnd = sMaxLine;
    sText = (sStart + sEnd) / 2;
  }

  const lineStartCad: DrawingPoint2D = {
    x: dp4Cad.x - sStart * u.x,
    y: dp4Cad.y - sStart * u.y,
  };
  const lineEndCad: DrawingPoint2D = {
    x: dp4Cad.x - sEnd * u.x,
    y: dp4Cad.y - sEnd * u.y,
  };

  // SOLID arrowhead pointing outward (+u) with tip locked at dp4, base inward (-u).
  const arrow = makeCadArrowPolygon(
    dp4Cad,
    { x: -u.x, y: -u.y },
    arrowLen,
    arrowHalfW,
  );

  // Aligned MTEXT rotated into (-90, +90], offset to readable "above" side.
  const textRotationDeg = normalizeReadableDeg(thetaDeg);
  const svgTextRotationDeg = cleanFloat(-textRotationDeg);
  const rotRad = (textRotationDeg * Math.PI) / 180;
  const nAboveCad: DrawingPoint2D = {
    x: -Math.sin(rotRad),
    y: Math.cos(rotRad),
  };
  const perpOffset = dimGap + 0.5 * h;
  const textOnLineCad: DrawingPoint2D = {
    x: dp4Cad.x - sText * u.x,
    y: dp4Cad.y - sText * u.y,
  };
  const textAnchorCad: DrawingPoint2D = {
    x: textOnLineCad.x + nAboveCad.x * perpOffset,
    y: textOnLineCad.y + nAboveCad.y * perpOffset,
  };

  const centerSvg = cadPointToSvg(centerCad);
  const attachSvg = cadPointToSvg(dp4Cad);
  const lineStartSvg = cadPointToSvg(lineStartCad);
  const lineEndSvg = cadPointToSvg(lineEndCad);
  const textAnchorSvg = cadPointToSvg(textAnchorCad);

  const halfW = textWidth / 2;
  const halfH = h / 2;
  const absCos = Math.abs(Math.cos(rotRad));
  const absSin = Math.abs(Math.sin(rotRad));
  const boundHalfX = halfW * absCos + halfH * absSin;
  const boundHalfY = halfW * absSin + halfH * absCos;
  const textBounds: DimensionTextBounds = {
    min_x: cleanFloat(textAnchorSvg.x - boundHalfX),
    min_y: cleanFloat(textAnchorSvg.y - boundHalfY),
    max_x: cleanFloat(textAnchorSvg.x + boundHalfX),
    max_y: cleanFloat(textAnchorSvg.y + boundHalfY),
  };

  return {
    style: "aligned_arc_extension",
    center: centerSvg,
    radius: cleanFloat(radius),
    angleDeg: thetaDeg,
    attachPoint: attachSvg,
    radialSegment: [lineStartSvg, lineEndSvg],
    extensionArcPoints,
    extensionArcStartDeg,
    extensionArcEndDeg,
    isInsideArc,
    arrow,
    textAnchor: textAnchorSvg,
    textHeight: cleanFloat(h),
    textRotationDeg,
    svgTextRotationDeg,
    textBounds,
  };
}

/**
 * Detect whether a polyline primitive is one of the two static extension lines
 * of a linear dimension so it can be dimmed cleanly during perpendicular drag
 * while live dashed extension-line previews stretch from locked defpoints.
 */
export function isLinearExtensionLinePrimitive(
  primitive: DrawingPrimitive,
  dimAxis: DimensionAxis | null,
  defpoints: readonly DrawingPoint2D[],
): boolean {
  if (
    primitive.kind !== "polyline" ||
    primitive.entity_type === "SOLID" ||
    primitive.points.length !== 2 ||
    (dimAxis !== "x" && dimAxis !== "y") ||
    defpoints.length < 2
  ) {
    return false;
  }
  const [p0, p1] = primitive.points;
  const dx = Math.abs(p1[0] - p0[0]);
  const dy = Math.abs(p1[1] - p0[1]);
  if (dimAxis === "x") {
    if (dy > 0.08 || dx <= 0.2) return false;
    const midY = (p0[1] + p1[1]) / 2;
    return defpoints.some((dp) => Math.abs(dp.y - midY) <= 0.15);
  }
  if (dx > 0.08 || dy <= 0.2) return false;
  const midX = (p0[0] + p1[0]) / 2;
  return defpoints.some((dp) => Math.abs(dp.x - midX) <= 0.15);
}

/**
 * Compute subtle dashed live extension-line guide previews from a linear
 * dimension's locked green defpoints to the dragged dimension line position.
 */
export function computeLinearExtensionPreview(params: {
  axis: "x" | "y";
  defpoints: readonly DrawingPoint2D[];
  dimLineCoord: number;
  svgDelta: SvgDelta;
  overshoot?: number;
  gap?: number;
}): LinearExtensionLineGuide[] {
  const { axis, defpoints, dimLineCoord, svgDelta } = params;
  if (defpoints.length < 2 || !Number.isFinite(dimLineCoord)) return [];
  const overshoot =
    typeof params.overshoot === "number" && Number.isFinite(params.overshoot)
      ? Math.max(0, Math.min(4, params.overshoot))
      : 1.5;
  const gap =
    typeof params.gap === "number" && Number.isFinite(params.gap)
      ? Math.max(0, Math.min(3, params.gap))
      : 0.3;

  const guides: LinearExtensionLineGuide[] = [];
  if (axis === "x") {
    const targetX = dimLineCoord + svgDelta.svgDx;
    for (const dp of defpoints.slice(0, 2)) {
      const span = targetX - dp.x;
      const dir = Math.abs(span) > 1e-4 ? Math.sign(span) : 0;
      const startX =
        dir !== 0 && Math.abs(span) > gap * 1.5 ? dp.x + dir * gap : dp.x;
      const endX = targetX + dir * overshoot;
      guides.push({
        x1: cleanFloat(startX),
        y1: cleanFloat(dp.y),
        x2: cleanFloat(endX),
        y2: cleanFloat(dp.y),
      });
    }
    return guides;
  }

  const targetY = dimLineCoord + svgDelta.svgDy;
  for (const dp of defpoints.slice(0, 2)) {
    const span = targetY - dp.y;
    const dir = Math.abs(span) > 1e-4 ? Math.sign(span) : 0;
    const startY =
      dir !== 0 && Math.abs(span) > gap * 1.5 ? dp.y + dir * gap : dp.y;
    const endY = targetY + dir * overshoot;
    guides.push({
      x1: cleanFloat(dp.x),
      y1: cleanFloat(startY),
      x2: cleanFloat(dp.x),
      y2: cleanFloat(endY),
    });
  }
  return guides;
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

function inferIsDiameter(
  explicit: boolean | null,
  displayText: string,
  role: string | null,
  radialOpposite: DrawingPoint2D | null,
): boolean {
  if (explicit !== null) return explicit;
  if (radialOpposite) return true;
  if (role === "relief_diameter") return true;
  return /[Ø∅Φφ]|%%c/i.test(displayText);
}

function parseBaseTextPosition(
  raw: [number, number] | DrawingPoint2D | null | undefined,
): DrawingPoint2D | null {
  if (!raw) return null;
  if (Array.isArray(raw)) {
    if (
      raw.length >= 2 &&
      Number.isFinite(raw[0]) &&
      Number.isFinite(raw[1])
    ) {
      return { x: raw[0], y: raw[1] };
    }
    return null;
  }
  if (isFinitePoint(raw)) {
    return { x: raw.x, y: raw.y };
  }
  return null;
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
      explicit_is_diameter: boolean | null;
      radial_center: DrawingPoint2D | null;
      radial_target: DrawingPoint2D | null;
      radial_opposite: DrawingPoint2D | null;
      radial_style: RadialDimensionStyle | null;
      radial_layout?: RadialLayout;
      arc_span: RadialArcSpan | null;
      base_text_position: DrawingPoint2D | null;
      radius: number | null;
      text_height: number | null;
      fallback_text_height: number | null;
      text_position: DrawingPoint2D | null;
      line_segments: Array<[number, number, number, number]>;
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
        explicit_is_diameter:
          typeof primitive.is_diameter === "boolean"
            ? primitive.is_diameter
            : null,
        radial_center: isFinitePoint(primitive.radial_center)
          ? { x: primitive.radial_center.x, y: primitive.radial_center.y }
          : null,
        radial_target: isFinitePoint(primitive.radial_target)
          ? { x: primitive.radial_target.x, y: primitive.radial_target.y }
          : null,
        radial_opposite: isFinitePoint(primitive.radial_opposite)
          ? { x: primitive.radial_opposite.x, y: primitive.radial_opposite.y }
          : null,
        radial_style:
          primitive.radial_style === "aligned_arc_extension" ||
          primitive.radial_style === "dogleg"
            ? primitive.radial_style
            : null,
        arc_span: isValidArcSpan(primitive.arc_span)
          ? {
              start_angle_deg: primitive.arc_span.start_angle_deg,
              end_angle_deg: primitive.arc_span.end_angle_deg,
            }
          : null,
        base_text_position: parseBaseTextPosition(primitive.base_text_position),
        radial_layout: primitive.radial_layout,
        radius:
          typeof primitive.radius === "number" &&
          Number.isFinite(primitive.radius) &&
          primitive.radius > 0
            ? primitive.radius
            : null,
        text_height:
          typeof primitive.text_height === "number" &&
          Number.isFinite(primitive.text_height) &&
          primitive.text_height > 0
            ? primitive.text_height
            : null,
        fallback_text_height: null,
        text_position: null,
        line_segments: [],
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
    if (
      entry.explicit_is_diameter === null &&
      typeof primitive.is_diameter === "boolean"
    ) {
      entry.explicit_is_diameter = primitive.is_diameter;
    }
    if (!entry.radial_center && isFinitePoint(primitive.radial_center)) {
      entry.radial_center = {
        x: primitive.radial_center.x,
        y: primitive.radial_center.y,
      };
    }
    if (!entry.radial_target && isFinitePoint(primitive.radial_target)) {
      entry.radial_target = {
        x: primitive.radial_target.x,
        y: primitive.radial_target.y,
      };
    }
    if (!entry.radial_opposite && isFinitePoint(primitive.radial_opposite)) {
      entry.radial_opposite = {
        x: primitive.radial_opposite.x,
        y: primitive.radial_opposite.y,
      };
    }
    if (
      !entry.radial_style &&
      (primitive.radial_style === "aligned_arc_extension" ||
        primitive.radial_style === "dogleg")
    ) {
      entry.radial_style = primitive.radial_style;
    }
    if (!entry.arc_span && isValidArcSpan(primitive.arc_span)) {
      entry.arc_span = {
        start_angle_deg: primitive.arc_span.start_angle_deg,
        end_angle_deg: primitive.arc_span.end_angle_deg,
      };
    }
    if (!entry.base_text_position) {
      const parsedBase = parseBaseTextPosition(primitive.base_text_position);
      if (parsedBase) {
        entry.base_text_position = parsedBase;
      }
    }
    if (
      entry.radius === null &&
      typeof primitive.radius === "number" &&
      Number.isFinite(primitive.radius) &&
      primitive.radius > 0
    ) {
      entry.radius = primitive.radius;
    }
    if (
      entry.text_height === null &&
      typeof primitive.text_height === "number" &&
      Number.isFinite(primitive.text_height) &&
      primitive.text_height > 0
    ) {
      entry.text_height = primitive.text_height;
    }
    if (primitive.kind === "text") {
      if (!entry.display_text && primitive.text.trim()) {
        entry.display_text = primitive.text.trim();
      }
      if (!entry.fallback_bounds) {
        entry.fallback_bounds = estimateBoundsFromTextPrimitive(primitive);
      }
      if (
        entry.fallback_text_height === null &&
        Number.isFinite(primitive.height) &&
        primitive.height > 0
      ) {
        entry.fallback_text_height = primitive.height;
      }
      if (
        !entry.text_position &&
        primitive.anchor === "middle" &&
        primitive.baseline === "central" &&
        Number.isFinite(primitive.position[0]) &&
        Number.isFinite(primitive.position[1])
      ) {
        entry.text_position = {
          x: primitive.position[0],
          y: primitive.position[1],
        };
      }
    } else if (
      primitive.kind === "polyline" &&
      primitive.entity_type !== "SOLID" &&
      primitive.points.length === 2
    ) {
      const [p0, p1] = primitive.points;
      if (
        Number.isFinite(p0[0]) &&
        Number.isFinite(p0[1]) &&
        Number.isFinite(p1[0]) &&
        Number.isFinite(p1[1])
      ) {
        entry.line_segments.push([p0[0], p0[1], p1[0], p1[1]]);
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

  return Array.from(items.values()).map((entry) => {
    const displayText =
      entry.display_text ||
      (entry.measurement !== null ? entry.measurement.toFixed(2) : entry.dim_key);
    const resolvedBounds = entry.text_bounds ?? entry.fallback_bounds;
    const isDiameter =
      entry.dim_axis === "radial"
        ? inferIsDiameter(
            entry.explicit_is_diameter,
            displayText,
            entry.role,
            entry.radial_opposite,
          )
        : false;

    let radialCenter = entry.radial_center;
    let radialTarget = entry.radial_target;
    let radialOpposite = entry.radial_opposite;
    if (entry.dim_axis === "radial" && entry.defpoints.length >= 2) {
      const dp0 = entry.defpoints[0];
      const dp1 = entry.defpoints[1];
      if (isDiameter) {
        if (!radialOpposite) radialOpposite = dp0;
        if (!radialTarget) radialTarget = dp1;
        if (!radialCenter) {
          radialCenter = {
            x: cleanFloat((radialOpposite.x + radialTarget.x) / 2),
            y: cleanFloat((radialOpposite.y + radialTarget.y) / 2),
          };
        }
      } else {
        if (!radialCenter) radialCenter = dp0;
        if (!radialTarget) radialTarget = dp1;
      }
    } else if (entry.dim_axis === "radial" && entry.defpoints.length === 1) {
      if (!radialTarget) radialTarget = entry.defpoints[0];
    }

    let dimLineCoord: number | null = null;
    let extensionOvershoot = 1.5;
    let extensionGap = 0.3;
    if (entry.dim_axis === "x" || entry.dim_axis === "y") {
      let bestSpan = -1;
      for (const [x0, y0, x1, y1] of entry.line_segments) {
        const dx = Math.abs(x1 - x0);
        const dy = Math.abs(y1 - y0);
        if (entry.dim_axis === "x" && dx <= 0.08 && dy > 0.1 && dy > bestSpan) {
          bestSpan = dy;
          dimLineCoord = cleanFloat((x0 + x1) / 2);
        } else if (
          entry.dim_axis === "y" &&
          dy <= 0.08 &&
          dx > 0.1 &&
          dx > bestSpan
        ) {
          bestSpan = dx;
          dimLineCoord = cleanFloat((y0 + y1) / 2);
        }
      }
      if (dimLineCoord !== null && entry.defpoints.length >= 2) {
        const overshoots: number[] = [];
        const gaps: number[] = [];
        for (const [x0, y0, x1, y1] of entry.line_segments) {
          const dx = Math.abs(x1 - x0);
          const dy = Math.abs(y1 - y0);
          if (entry.dim_axis === "x" && dy <= 0.08 && dx > 0.2) {
            const midY = (y0 + y1) / 2;
            const matchedDp = entry.defpoints.find(
              (dp) => Math.abs(dp.y - midY) <= 0.15,
            );
            if (!matchedDp) continue;
            const d0 = Math.abs(x0 - matchedDp.x);
            const d1 = Math.abs(x1 - matchedDp.x);
            const inner = d0 <= d1 ? x0 : x1;
            const outer = d0 <= d1 ? x1 : x0;
            const dir = Math.sign(dimLineCoord - matchedDp.x);
            if (dir !== 0) {
              gaps.push(Math.abs(inner - matchedDp.x));
              overshoots.push(Math.max(0, (outer - dimLineCoord) * dir));
            }
          } else if (entry.dim_axis === "y" && dx <= 0.08 && dy > 0.2) {
            const midX = (x0 + x1) / 2;
            const matchedDp = entry.defpoints.find(
              (dp) => Math.abs(dp.x - midX) <= 0.15,
            );
            if (!matchedDp) continue;
            const d0 = Math.abs(y0 - matchedDp.y);
            const d1 = Math.abs(y1 - matchedDp.y);
            const inner = d0 <= d1 ? y0 : y1;
            const outer = d0 <= d1 ? y1 : y0;
            const dir = Math.sign(dimLineCoord - matchedDp.y);
            if (dir !== 0) {
              gaps.push(Math.abs(inner - matchedDp.y));
              overshoots.push(Math.max(0, (outer - dimLineCoord) * dir));
            }
          }
        }
        if (overshoots.length > 0) {
          extensionOvershoot = cleanFloat(
            Math.max(
              0,
              Math.min(
                4,
                overshoots.reduce((sum, v) => sum + v, 0) / overshoots.length,
              ),
            ),
          );
        }
        if (gaps.length > 0) {
          extensionGap = cleanFloat(
            Math.max(
              0,
              Math.min(
                3,
                gaps.reduce((sum, v) => sum + v, 0) / gaps.length,
              ),
            ),
          );
        }
      } else if (dimLineCoord === null && isValidTextBounds(resolvedBounds)) {
        dimLineCoord =
          entry.dim_axis === "x"
            ? cleanFloat((resolvedBounds.min_x + resolvedBounds.max_x) / 2)
            : cleanFloat((resolvedBounds.min_y + resolvedBounds.max_y) / 2);
      }
    }

    return {
      dim_key: entry.dim_key,
      handle: entry.handle,
      role: entry.role,
      dim_axis: entry.dim_axis,
      display_text: displayText,
      measurement: entry.measurement,
      layer: entry.layer,
      text_bounds: resolvedBounds,
      defpoints: entry.defpoints,
      audit_ok: entry.audit_ok,
      point_error: entry.point_error,
      is_diameter: isDiameter,
      radial_center: radialCenter,
      radial_target: radialTarget,
      radial_opposite: radialOpposite,
      radial_style: entry.radial_style,
      radial_layout: entry.radial_layout,
      arc_span: entry.arc_span,
      base_text_position: entry.base_text_position,
      radius: entry.radius,
      text_height: entry.text_height ?? entry.fallback_text_height,
      text_position:
        entry.text_position ??
        (isValidTextBounds(resolvedBounds)
          ? {
              x: cleanFloat((resolvedBounds.min_x + resolvedBounds.max_x) / 2),
              y: cleanFloat((resolvedBounds.min_y + resolvedBounds.max_y) / 2),
            }
          : null),
      dim_line_coord: dimLineCoord,
      extension_overshoot: extensionOvershoot,
      extension_gap: extensionGap,
    };
  });
}

/**
 * Resolve the target cursor/text point for a radial dimension drag preview.
 * Aligned text sits above the radial line. Start at its original projected
 * position since the preview adds that perpendicular gap after rotation.
 * Doglegs and older scenes continue to use the original text center.
 */
export function resolveRadialTargetTextCenter(
  dim: Pick<
    ViewDimensionItem,
    "radial_layout" | "base_text_position" | "text_position" | "text_bounds"
  >,
  visualDelta: SvgDelta | null | undefined,
  effectiveSvgOffset?: SvgDelta | null,
): DrawingPoint2D | null {
  const origin = dim.radial_layout?.origin ?? dim.base_text_position;
  if (isFinitePoint(origin)) {
    const applied =
      effectiveSvgOffset !== undefined
        ? (effectiveSvgOffset ?? { svgDx: 0, svgDy: 0 })
        : (visualDelta ?? { svgDx: 0, svgDy: 0 });
    return {
      x: cleanFloat(origin.x + applied.svgDx),
      y: cleanFloat(origin.y + applied.svgDy),
    };
  }
  const baseCenter = isFinitePoint(dim.text_position)
    ? dim.text_position
    : isValidTextBounds(dim.text_bounds)
      ? {
          x: (dim.text_bounds.min_x + dim.text_bounds.max_x) / 2,
          y: (dim.text_bounds.min_y + dim.text_bounds.max_y) / 2,
        }
      : null;
  if (!baseCenter) return null;
  return {
    x: cleanFloat(baseCenter.x + (visualDelta?.svgDx ?? 0)),
    y: cleanFloat(baseCenter.y + (visualDelta?.svgDy ?? 0)),
  };
}

/**
 * Compute live dogleg leader preview for a radial/diameter ViewDimensionItem
 * when it has a visual SVG delta (or is actively being dragged).
 */
export function computeViewDimensionDoglegPreview(
  dim: ViewDimensionItem,
  visualDelta: SvgDelta | null | undefined,
  forcePreview = false,
  effectiveSvgOffset?: SvgDelta | null,
): DoglegLeaderPreview | null {
  if (dim.dim_axis !== "radial") return null;
  if (!forcePreview && !visualDelta) return null;
  if (!isFinitePoint(dim.radial_center) || !isFinitePoint(dim.radial_target)) {
    return null;
  }
  const targetTextCenter = resolveRadialTargetTextCenter(
    dim,
    visualDelta,
    effectiveSvgOffset,
  );
  if (!targetTextCenter) return null;

  return computeDoglegLeaderPreview({
    isDiameter: dim.is_diameter,
    radialCenter: dim.radial_center,
    radialTarget: dim.radial_target,
    radialOpposite: dim.radial_opposite,
    targetTextCenter,
    text: dim.display_text,
    textHeight: dim.text_height,
  });
}

/**
 * Compute live GB/ISO aligned-radial + concentric arc extension preview for a
 * radial ViewDimensionItem when dragged or offset.
 */
export function computeViewDimensionAlignedRadialPreview(
  dim: ViewDimensionItem,
  visualDelta: SvgDelta | null | undefined,
  forcePreview = false,
  effectiveSvgOffset?: SvgDelta | null,
): AlignedRadialPreview | null {
  if (dim.dim_axis !== "radial" || dim.is_diameter) return null;
  if (!forcePreview && !visualDelta) return null;
  if (!isFinitePoint(dim.radial_center) || !isFinitePoint(dim.radial_target)) {
    return null;
  }
  const targetTextCenter = resolveRadialTargetTextCenter(
    dim,
    visualDelta,
    effectiveSvgOffset,
  );
  if (!targetTextCenter) return null;

  return computeAlignedRadialPreview({
    radialCenter: dim.radial_center,
    radialTarget: dim.radial_target,
    targetTextCenter,
    text: dim.display_text,
    arcSpan: dim.arc_span,
    radius: dim.radius,
    textHeight: dim.text_height,
    arrowLength: dim.radial_layout?.arrow_length,
    dimGap: dim.radial_layout?.dim_gap,
    dimExe: dim.radial_layout?.dim_exe,
  });
}

/**
 * Unified radial preview dispatcher: selects GB/ISO aligned-radial (+ optional
 * concentric extension arc) vs classic horizontal dogleg leader by metadata.
 */
export function computeViewDimensionRadialPreview(
  dim: ViewDimensionItem,
  visualDelta: SvgDelta | null | undefined,
  forcePreview = false,
  effectiveSvgOffset?: SvgDelta | null,
): RadialPreview | null {
  if (dim.dim_axis !== "radial") return null;
  if (!forcePreview && !visualDelta) return null;
  const style = resolveRadialStyle(dim);
  if (style === "aligned_arc_extension") {
    return computeViewDimensionAlignedRadialPreview(
      dim,
      visualDelta,
      forcePreview,
      effectiveSvgOffset,
    );
  }
  const dogleg = computeViewDimensionDoglegPreview(
    dim,
    visualDelta,
    forcePreview,
    effectiveSvgOffset,
  );
  return dogleg ? { style: "dogleg", ...dogleg } : null;
}

/**
 * Compute the effective SVG text bounding box for a dimension, accounting for
 * the live aligned-radial or dogleg text box when a radial/diameter dim is dragged.
 */
export function getEffectiveDimensionTextBounds(
  dim: ViewDimensionItem,
  visualDelta: SvgDelta | null | undefined,
  forceRadialPreview = false,
  effectiveSvgOffset?: SvgDelta | null,
): DimensionTextBounds | null {
  if (dim.dim_axis === "radial") {
    const radial = computeViewDimensionRadialPreview(
      dim,
      visualDelta,
      forceRadialPreview,
      effectiveSvgOffset,
    );
    if (radial) return radial.textBounds;
  }
  if (!isValidTextBounds(dim.text_bounds)) return null;
  return visualDelta
    ? shiftTextBounds(dim.text_bounds, visualDelta.svgDx, visualDelta.svgDy)
    : dim.text_bounds;
}

/**
 * Compute per-dimension cumulative SVG offset (effectiveDraft from un-offset base).
 * Used together with `base_text_position` to prevent 2nd-drag jump on clamped dims.
 */
export function computeEffectiveSvgOffsetMap(
  draftOffsets: readonly DimensionOffsetOverride[],
  activeDrag?: { dimKey: string; dx: number; dy: number } | null,
): Map<string, SvgDelta> {
  const result = new Map<string, SvgDelta>();
  for (const item of draftOffsets) {
    if (!item || typeof item.dim_key !== "string") continue;
    const key = item.dim_key.trim();
    if (!key) continue;
    const dx = clampOffsetValue(item.dx);
    const dy = clampOffsetValue(item.dy);
    if (!isNearZeroOffset(dx, dy)) {
      result.set(key, cadDeltaToSvgDelta(dx, dy));
    }
  }
  if (activeDrag) {
    const dx = clampOffsetValue(activeDrag.dx);
    const dy = clampOffsetValue(activeDrag.dy);
    if (isNearZeroOffset(dx, dy)) {
      result.delete(activeDrag.dimKey);
    } else {
      result.set(activeDrag.dimKey, cadDeltaToSvgDelta(dx, dy));
    }
  }
  return result;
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
  activeDraggingDimKey?: string | null,
  effectiveSvgOffsetByKey?: ReadonlyMap<string, SvgDelta>,
): DimensionOverlap[] {
  const positioned: Array<{
    dim_key: string;
    display_text: string;
    bounds: DimensionTextBounds;
  }> = [];

  for (const dim of dimensions) {
    const delta = visualSvgDeltaByKey.get(dim.dim_key);
    const effectiveOffset = effectiveSvgOffsetByKey
      ? (effectiveSvgOffsetByKey.get(dim.dim_key) ?? null)
      : undefined;
    const bounds = getEffectiveDimensionTextBounds(
      dim,
      delta,
      activeDraggingDimKey === dim.dim_key,
      effectiveOffset,
    );
    if (!bounds) continue;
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
  activeDraggingDimKey?: string | null,
  effectiveSvgOffsetByKey?: ReadonlyMap<string, SvgDelta>,
): DimensionOverlap[] {
  if (!scene) return [];
  const all: DimensionOverlap[] = [];
  for (const view of scene.views) {
    const dims = extractViewDimensions(view);
    all.push(
      ...findViewDimensionOverlaps(
        dims,
        visualSvgDeltaByKey,
        margin,
        activeDraggingDimKey,
        effectiveSvgOffsetByKey,
      ),
    );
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
