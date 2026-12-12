import test from "node:test";
import assert from "node:assert/strict";
import {
  DIM_OFFSET_MAX_MM,
  DIM_OFFSET_MIN_MM,
  DIM_OFFSET_SNAP_FINE_MM,
  DIM_OFFSET_SNAP_NORMAL_MM,
  TEXT_OVERLAP_MARGIN_MM,
  areOffsetsEqual,
  cadDeltaToSvgDelta,
  clampOffsetValue,
  commitDimensionEdit,
  computeAlignedRadialPreview,
  computeConstrainedDragOffset,
  computeDoglegLeaderPreview,
  computeEffectiveSvgOffsetMap,
  computeLinearExtensionPreview,
  computeViewDimensionAlignedRadialPreview,
  computeViewDimensionDoglegPreview,
  computeViewDimensionRadialPreview,
  computeVisualSvgDeltaMap,
  createDimensionEditHistory,
  extractViewDimensions,
  findSceneDimensionOverlaps,
  findViewDimensionOverlaps,
  getEffectiveDimensionTextBounds,
  getOffsetForDimKey,
  getOverlapsForDimKey,
  isAngleInsideCcwArc,
  isLinearExtensionLinePrimitive,
  normalizeDimensionOffsets,
  normalizeReadableDeg,
  nudgeDimensionOffset,
  reconcileDimensionEditHistory,
  removeDimensionOffset,
  resetDimensionEdit,
  resolveRadialStyle,
  shiftTextBounds,
  snapOffsetValue,
  svgDeltaToCadDelta,
  textBoundsOverlap,
  undoDimensionEdit,
  upsertDimensionOffset,
} from "../src/dimensionEdit.ts";
import {
  ApiHttpError,
  api,
  canonicalDesignPayload,
  resetApiBaseUrl,
} from "../src/api.ts";
import type {
  DesignInput,
  DrawingScene,
  DrawingView,
} from "../src/types.ts";

const baseDesign: DesignInput = {
  machine_type: "triple_single_down_up",
  guide_rail_type: "single_guide",
  wheel_sequence: ["下", "上"],
  first_wheel_side: "lower",
  template_coordinate_system: "section_xy_y_up",
  finished_spec: "R9.6*42.6*8.6*2.1",
  pre_grinding_spec: "42.6*8.6(±0.01)*2.1(±0.02)",
  product_shape_after: "bread_shape",
  product_shape_before: "rectangular_block",
  relief: "4-1",
  single_side_or_high_requirement: false,
  high_symmetry_requirement: false,
  large_tile_clearance: false,
  wheel_radius: 80,
};

test("SVG <-> CAD delta conversion flips Y axis cleanly", () => {
  // Moving UP on screen in SVG (svgDy < 0) is positive CAD Y (dy > 0).
  assert.deepEqual(svgDeltaToCadDelta(3.5, -2.5), { dx: 3.5, dy: 2.5 });
  assert.deepEqual(svgDeltaToCadDelta(-1.2, 4.0), { dx: -1.2, dy: -4 });
  assert.deepEqual(svgDeltaToCadDelta(0, -0), { dx: 0, dy: 0 });

  assert.deepEqual(cadDeltaToSvgDelta(3.5, 2.5), { svgDx: 3.5, svgDy: -2.5 });
  assert.deepEqual(cadDeltaToSvgDelta(-1.2, -4), { svgDx: -1.2, svgDy: 4 });
});

test("snapOffsetValue snaps to 0.5mm by default, 0.1mm in fine mode, and clamps to [-60, 60]", () => {
  assert.equal(snapOffsetValue(1.24, DIM_OFFSET_SNAP_NORMAL_MM), 1);
  assert.equal(snapOffsetValue(1.26, DIM_OFFSET_SNAP_NORMAL_MM), 1.5);
  assert.equal(snapOffsetValue(-2.74, DIM_OFFSET_SNAP_NORMAL_MM), -2.5);
  assert.equal(snapOffsetValue(-2.76, DIM_OFFSET_SNAP_NORMAL_MM), -3);

  assert.equal(snapOffsetValue(1.24, DIM_OFFSET_SNAP_FINE_MM), 1.2);
  assert.equal(snapOffsetValue(1.26, DIM_OFFSET_SNAP_FINE_MM), 1.3);
  assert.equal(snapOffsetValue(-0.04, DIM_OFFSET_SNAP_FINE_MM), 0);

  assert.equal(snapOffsetValue(85, DIM_OFFSET_SNAP_NORMAL_MM), DIM_OFFSET_MAX_MM);
  assert.equal(snapOffsetValue(-99, DIM_OFFSET_SNAP_FINE_MM), DIM_OFFSET_MIN_MM);
  assert.equal(clampOffsetValue(Number.NaN), 0);
});

test("offset normalization, upsert, nudge, and removal prune near-zero and sort deterministically", () => {
  const initial = normalizeDimensionOffsets([
    { dim_key: "b", dx: 2, dy: 0, role: "guide_thickness" },
    { dim_key: "a", dx: 0.00001, dy: -0.00001 },
    { dim_key: "c", dx: 75, dy: -90, handle: "H1" },
    { dim_key: "b", dx: 3.5, dy: -1.5, role: "guide_thickness" },
  ]);

  assert.deepEqual(initial, [
    { dim_key: "b", role: "guide_thickness", dx: 3.5, dy: -1.5 },
    { dim_key: "c", handle: "H1", dx: 60, dy: -60 },
  ]);

  // Nudging b back to (0, 0) removes it cleanly.
  let updated = nudgeDimensionOffset(
    initial,
    { dim_key: "b", role: "guide_thickness" },
    -3.5,
    1.5,
  );
  assert.equal(updated.length, 1);
  assert.equal(updated[0].dim_key, "c");
  assert.deepEqual(getOffsetForDimKey(updated, "b"), { dx: 0, dy: 0 });

  // Upserting a new dim and then removing it.
  updated = upsertDimensionOffset(updated, {
    dim_key: "slot",
    handle: "H9",
    role: "slot_width",
    dx: 1.5,
    dy: 2.0,
  });
  assert.equal(updated.length, 2);
  assert.deepEqual(getOffsetForDimKey(updated, "slot"), { dx: 1.5, dy: 2 });

  const afterRemove = removeDimensionOffset(updated, "slot");
  assert.equal(afterRemove.length, 1);
  assert.equal(afterRemove[0].dim_key, "c");
});

test("undo, reset, and reconcile history handle repeated edits and no-op commits", () => {
  let history = createDimensionEditHistory([]);
  assert.equal(history.past.length, 0);
  assert.deepEqual(history.present, []);

  // No-op commit leaves history identical.
  const same = commitDimensionEdit(history, []);
  assert.equal(same, history);

  // Move 1
  history = commitDimensionEdit(history, [{ dim_key: "d1", dx: 2, dy: 0 }]);
  assert.equal(history.past.length, 1);
  assert.deepEqual(history.present, [{ dim_key: "d1", dx: 2, dy: 0 }]);

  // Move 2
  history = commitDimensionEdit(history, [
    { dim_key: "d1", dx: 2, dy: 1.5 },
    { dim_key: "d2", dx: 0, dy: -3 },
  ]);
  assert.equal(history.past.length, 2);

  // Reset is itself undoable
  history = resetDimensionEdit(history);
  assert.deepEqual(history.present, []);
  assert.equal(history.past.length, 3);

  // Undo reset -> restores Move 2
  history = undoDimensionEdit(history);
  assert.equal(history.present.length, 2);
  assert.equal(history.past.length, 2);

  // Undo Move 2 -> restores Move 1
  history = undoDimensionEdit(history);
  assert.deepEqual(history.present, [{ dim_key: "d1", dx: 2, dy: 0 }]);

  // Reconcile after backend save clears undo stack and adopts persisted offsets
  const reconciled = reconcileDimensionEditHistory(history.present);
  assert.equal(reconciled.past.length, 0);
  assert.equal(areOffsetsEqual(reconciled.present, history.present), true);
});

test("computeVisualSvgDeltaMap subtracts already-rendered offsets to avoid double shifts", () => {
  const rendered = [{ dim_key: "slot", dx: 4, dy: 2 }];
  const draft = [{ dim_key: "slot", dx: 6, dy: 2 }];

  // Without active drag: visual delta is (6-4, 2-2) CAD = (+2, 0) SVG
  const mapIdle = computeVisualSvgDeltaMap(draft, rendered);
  assert.deepEqual(mapIdle.get("slot"), { svgDx: 2, svgDy: 0 });

  // When draft equals rendered: zero visual delta (omitted from map)
  const mapSynced = computeVisualSvgDeltaMap(rendered, rendered);
  assert.equal(mapSynced.size, 0);

  // When user clicks Reset (draft=[]) before backend re-renders: visual delta pulls back (-4, +2 SVG)
  const mapReset = computeVisualSvgDeltaMap([], rendered);
  assert.deepEqual(mapReset.get("slot"), { svgDx: -4, svgDy: 2 });

  // During active drag: live preview overrides draft cleanly
  const mapDrag = computeVisualSvgDeltaMap(draft, rendered, {
    dimKey: "slot",
    dx: 4,
    dy: 5,
  });
  assert.deepEqual(mapDrag.get("slot"), { svgDx: 0, svgDy: -3 });
});

test("textBoundsOverlap and findViewDimensionOverlaps match backend 1.2mm margin", () => {
  const boxA = { min_x: 0, min_y: 0, max_x: 10, max_y: 4 };
  // Gap of 1.0mm (< 1.2mm margin) -> overlaps
  const boxClose = { min_x: 11.0, min_y: 0, max_x: 20, max_y: 4 };
  assert.equal(textBoundsOverlap(boxA, boxClose, TEXT_OVERLAP_MARGIN_MM), true);

  // Gap of 1.5mm (>= 1.2mm margin) -> clear
  const boxClear = { min_x: 11.5, min_y: 0, max_x: 20, max_y: 4 };
  assert.equal(textBoundsOverlap(boxA, boxClear, TEXT_OVERLAP_MARGIN_MM), false);

  const view: DrawingView = {
    id: "section_1",
    label: "截面图",
    bounds: [-20, -30, 40, 20],
    primitives: [
      {
        id: "dim-1-line",
        group: "dimensions",
        color: "#62e0e8",
        kind: "polyline",
        points: [
          [0, 0],
          [10, 0],
        ],
        dim_key: "slot_width:y:8.04",
        dim_axis: "y",
        dim_handle: "A1",
        role: "slot_width",
        display_text: "8.04±0.01",
        text_bounds: boxA,
        defpoints: [
          { x: 0, y: 5 },
          { x: 10, y: 5 },
        ],
      },
      {
        id: "dim-1-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [5, 2],
        text: "8.04±0.01",
        height: 2.5,
        dim_key: "slot_width:y:8.04",
        dim_axis: "y",
        dim_handle: "A1",
        role: "slot_width",
        display_text: "8.04±0.01",
        text_bounds: boxA,
      },
      {
        id: "dim-2-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [15.5, 2],
        text: "4-Ø1.00",
        height: 2.5,
        dim_key: "relief:radial:1.00",
        dim_axis: "radial",
        dim_handle: "A2",
        role: "relief_diameter",
        display_text: "4-Ø1.00",
        text_bounds: boxClear,
        defpoints: [
          { x: 12, y: 6 },
          { x: 12.5, y: 6 },
        ],
      },
    ],
  };

  const dims = extractViewDimensions(view);
  assert.equal(dims.length, 2);
  assert.equal(dims[0].defpoints.length, 2);

  // Initially clear
  const initialOverlaps = findViewDimensionOverlaps(dims, new Map());
  assert.equal(initialOverlaps.length, 0);

  // Dragging dim-1 right by +1.0mm shrinks gap from 1.5mm -> 0.5mm (< 1.2mm) -> collision!
  const shiftedDelta = new Map([
    ["slot_width:y:8.04", { svgDx: 1.0, svgDy: 0 }],
  ]);
  const liveOverlaps = findViewDimensionOverlaps(dims, shiftedDelta);
  assert.equal(liveOverlaps.length, 1);
  assert.deepEqual(getOverlapsForDimKey(liveOverlaps, "slot_width:y:8.04"), [
    { otherDimKey: "relief:radial:1.00", otherText: "4-Ø1.00" },
  ]);

  // Verify scene-level overlap detection matches
  const scene: DrawingScene = {
    source: "parametric_preview",
    units: "mm",
    coordinate_system: "svg_y_down",
    views: [view],
  };
  assert.equal(findSceneDimensionOverlaps(scene, shiftedDelta).length, 1);

  // Verify shiftTextBounds arithmetic
  assert.deepEqual(shiftTextBounds(boxA, 2.5, -1.5), {
    min_x: 2.5,
    min_y: -1.5,
    max_x: 12.5,
    max_y: 2.5,
  });
});

test("canonicalDesignPayload omits empty dimension_offsets and sanitizes non-empty offsets", () => {
  const withoutOffsets = canonicalDesignPayload(baseDesign);
  assert.equal("dimension_offsets" in withoutOffsets, false);

  const withEmptyOffsets = canonicalDesignPayload({
    ...baseDesign,
    dimension_offsets: [],
  });
  assert.equal("dimension_offsets" in withEmptyOffsets, false);

  const withZeroOnly = canonicalDesignPayload({
    ...baseDesign,
    dimension_offsets: [{ dim_key: "slot", dx: 0, dy: 0 }],
  });
  assert.equal("dimension_offsets" in withZeroOnly, false);

  const withRealOffsets = canonicalDesignPayload({
    ...baseDesign,
    dimension_offsets: [
      { dim_key: "slot", role: "slot_width", dx: 2.5, dy: -1.5 },
    ],
  });
  assert.deepEqual(withRealOffsets.dimension_offsets, [
    { dim_key: "slot", role: "slot_width", dx: 2.5, dy: -1.5 },
  ]);
});

test("api.updateTaskDimensionLayout posts to dimension-layout endpoint and surfaces 422 errors", async () => {
  const originalFetch = globalThis.fetch;
  const requests: Array<{ url: string; method: string; body: string }> = [];
  resetApiBaseUrl();

  try {
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      requests.push({
        url: String(input),
        method: init?.method ?? "GET",
        body: typeof init?.body === "string" ? init.body : "",
      });
      if (requests.length === 1) {
        return new Response(
          JSON.stringify({
            ok: true,
            release_allowed: true,
            task_id: "task/99",
            scene: {
              source: "release_dxf",
              units: "mm",
              coordinate_system: "svg_y_down",
              views: [],
            },
            files: {
              release_dwg: {
                label: "AutoCAD 2007 DWG",
                name: "guide.dwg",
                url: "/api/tasks/task%2F99/files/guide.dwg",
                task_id: "task/99",
                relative_path: "guide.dwg",
                can_open: true,
              },
            },
            storage_compacted: true,
            dimension_offsets: [{ dim_key: "slot", dx: 2, dy: 1 }],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          detail: "标注文字存在重叠（8.04 与 4-Ø1.00），未覆盖正式图纸。",
        }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;

    const ok = await api.updateTaskDimensionLayout("task/99", [
      { dim_key: "slot", dx: 2, dy: 1 },
      { dim_key: "zero", dx: 0, dy: 0 },
    ]);
    assert.equal(ok.ok, true);
    assert.equal(ok.release_allowed, true);
    assert.equal(requests[0].url, "/api/tasks/task%2F99/dimension-layout");
    assert.equal(requests[0].method, "POST");
    assert.deepEqual(JSON.parse(requests[0].body), {
      dimension_offsets: [{ dim_key: "slot", dx: 2, dy: 1 }],
    });

    await assert.rejects(
      () =>
        api.updateTaskDimensionLayout("task/99", [
          { dim_key: "slot", dx: 10, dy: 0 },
        ]),
      (err: unknown) => {
        assert.ok(err instanceof ApiHttpError);
        assert.equal(err.status, 422);
        assert.match(err.message, /重叠/);
        return true;
      },
    );
  } finally {
    globalThis.fetch = originalFetch;
    resetApiBaseUrl();
  }
});

test("computeConstrainedDragOffset locks single axis by default for linear dims and unlocks parallel slide with Shift", () => {
  // Vertical linear dim ("x", e.g. 27.00): default drag moves ONLY dx, locking dy = 0.
  assert.deepEqual(
    computeConstrainedDragOffset({
      axis: "x",
      base: { dx: 0, dy: 0 },
      rawDelta: { dx: -4.2, dy: 6.8 },
      stepMm: DIM_OFFSET_SNAP_NORMAL_MM,
      shiftKey: false,
    }),
    { dx: -4, dy: 0 },
  );

  // Holding Shift on vertical linear dim unlocks parallel text sliding along dy.
  assert.deepEqual(
    computeConstrainedDragOffset({
      axis: "x",
      base: { dx: 0, dy: 0 },
      rawDelta: { dx: -4.2, dy: 6.8 },
      stepMm: DIM_OFFSET_SNAP_NORMAL_MM,
      shiftKey: true,
    }),
    { dx: -4, dy: 7 },
  );

  // Subsequent non-Shift drag on a previously Shift-slid vertical dim preserves its dy cleanly.
  assert.deepEqual(
    computeConstrainedDragOffset({
      axis: "x",
      base: { dx: -4, dy: 7 },
      rawDelta: { dx: -2.1, dy: -3.4 },
      stepMm: DIM_OFFSET_SNAP_NORMAL_MM,
      shiftKey: false,
    }),
    { dx: -6, dy: 7 },
  );

  // Horizontal linear dim ("y", e.g. 40.00 / 8.04±0.01): default drag moves ONLY dy, locking dx = 0.
  assert.deepEqual(
    computeConstrainedDragOffset({
      axis: "y",
      base: { dx: 0, dy: 0 },
      rawDelta: { dx: 5.7, dy: 3.3 },
      stepMm: DIM_OFFSET_SNAP_NORMAL_MM,
      shiftKey: false,
    }),
    { dx: 0, dy: 3.5 },
  );

  // Holding Shift + Alt fine snap on horizontal linear dim unlocks parallel dx at 0.1mm resolution.
  assert.deepEqual(
    computeConstrainedDragOffset({
      axis: "y",
      base: { dx: 0, dy: 0 },
      rawDelta: { dx: 5.74, dy: 3.36 },
      stepMm: DIM_OFFSET_SNAP_FINE_MM,
      shiftKey: true,
    }),
    { dx: 5.7, dy: 3.4 },
  );

  // Radial / diameter dims always allow free 2D positioning without Shift.
  assert.deepEqual(
    computeConstrainedDragOffset({
      axis: "radial",
      base: { dx: 0, dy: 0 },
      rawDelta: { dx: -6.2, dy: 4.8 },
      stepMm: DIM_OFFSET_SNAP_NORMAL_MM,
      shiftKey: false,
    }),
    { dx: -6, dy: 5 },
  );
});

test("linear extension-line detection and live dashed guide previews track locked defpoints accurately", () => {
  const view: DrawingView = {
    id: "section_1",
    label: "导轨截面",
    bounds: [0, -100, 100, 0],
    primitives: [
      {
        id: "ext-1",
        group: "dimensions",
        color: "#62e0e8",
        entity_type: "LINE",
        kind: "polyline",
        points: [
          [40, -62.85],
          [18, -62.85],
        ],
        dim_key: "dim:x:27.00",
        dim_axis: "x",
        display_text: "27.00",
        defpoints: [
          { x: 40, y: -62.85 },
          { x: 40, y: -35.85 },
        ],
      },
      {
        id: "ext-2",
        group: "dimensions",
        color: "#62e0e8",
        entity_type: "LINE",
        kind: "polyline",
        points: [
          [40, -35.85],
          [18, -35.85],
        ],
        dim_key: "dim:x:27.00",
        dim_axis: "x",
        defpoints: [
          { x: 40, y: -62.85 },
          { x: 40, y: -35.85 },
        ],
      },
      {
        id: "dim-line",
        group: "dimensions",
        color: "#62e0e8",
        entity_type: "LINE",
        kind: "polyline",
        points: [
          [20, -60.35],
          [20, -38.35],
        ],
        dim_key: "dim:x:27.00",
        dim_axis: "x",
      },
      {
        id: "dim-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [17, -49.35],
        text: "27.00",
        height: 3.5,
        rotation: -90,
        anchor: "middle",
        baseline: "central",
        dim_key: "dim:x:27.00",
        dim_axis: "x",
      },
    ],
  };

  const [dim] = extractViewDimensions(view);
  assert.equal(dim.dim_line_coord, 20);
  assert.equal(dim.extension_overshoot, 2);
  assert.equal(dim.extension_gap, 0);

  assert.equal(
    isLinearExtensionLinePrimitive(view.primitives[0], "x", dim.defpoints),
    true,
  );
  assert.equal(
    isLinearExtensionLinePrimitive(view.primitives[1], "x", dim.defpoints),
    true,
  );
  assert.equal(
    isLinearExtensionLinePrimitive(view.primitives[2], "x", dim.defpoints),
    false,
  );

  // Dragging 27.00 left by -8mm shifts target dimension line from x=20 to x=12, overshoot to x=10.
  const leftGuides = computeLinearExtensionPreview({
    axis: "x",
    defpoints: dim.defpoints,
    dimLineCoord: dim.dim_line_coord!,
    svgDelta: { svgDx: -8, svgDy: 0 },
    overshoot: dim.extension_overshoot,
    gap: dim.extension_gap,
  });
  assert.deepEqual(leftGuides, [
    { x1: 40, y1: -62.85, x2: 10, y2: -62.85 },
    { x1: 40, y1: -35.85, x2: 10, y2: -35.85 },
  ]);

  // Crossing to the right side of the part (svgDx = +30 -> targetX = 50) flips overshoot to +2 (x=52).
  const rightGuides = computeLinearExtensionPreview({
    axis: "x",
    defpoints: dim.defpoints,
    dimLineCoord: dim.dim_line_coord!,
    svgDelta: { svgDx: 30, svgDy: 0 },
    overshoot: dim.extension_overshoot,
    gap: dim.extension_gap,
  });
  assert.deepEqual(rightGuides, [
    { x1: 40, y1: -62.85, x2: 52, y2: -62.85 },
    { x1: 40, y1: -35.85, x2: 52, y2: -35.85 },
  ]);
});

test("computeDoglegLeaderPreview handles diameter (4-Ø1.00) with opposing arrows, radial ray, and left/right flip", () => {
  // Real relief circle geometry (Ø1.00, SVG Y-down)
  const opposite = { x: 3239.17, y: -51.4736 }; // defpoint (P1)
  const target = { x: 3238.2137, y: -51.7658 }; // defpoint4 (P2)
  const center = { x: 3238.6919, y: -51.6197 };

  // Drag upper-left along the outward diameter ray from P2
  const leftPreview = computeDoglegLeaderPreview({
    isDiameter: true,
    radialCenter: center,
    radialTarget: target,
    radialOpposite: opposite,
    targetTextCenter: { x: 3205, y: -62 },
    text: "4-Ø1.00",
    textHeight: 3.5,
  });

  assert.equal(leftPreview.side, -1);
  assert.equal(leftPreview.usedRadialRay, true);
  assert.ok(leftPreview.diameterBar);
  assert.equal(leftPreview.arrows.length, 2);
  // Arrow tips stay locked on P1 and P2 (< 0.001 mm)
  assert.ok(Math.hypot(leftPreview.arrows[0].tip.x - opposite.x, leftPreview.arrows[0].tip.y - opposite.y) < 1e-3);
  assert.ok(Math.hypot(leftPreview.arrows[1].tip.x - target.x, leftPreview.arrows[1].tip.y - target.y) < 1e-3);
  // Leader attaches exactly at P2 (radial_target)
  assert.ok(Math.hypot(leftPreview.attachPoint.x - target.x, leftPreview.attachPoint.y - target.y) < 1e-3);
  // Shelf is strictly horizontal and extends LEFT from elbow
  assert.equal(leftPreview.shelfSegment[0].y, leftPreview.shelfSegment[1].y);
  assert.ok(leftPreview.shelfEndPoint.x < leftPreview.elbowPoint.x);
  // Horizontal text sits directly ABOVE the shelf in SVG Y-down (textAnchor.y < shelf.y)
  assert.ok(leftPreview.textAnchor.y < leftPreview.elbowPoint.y);
  assert.ok(leftPreview.textBounds.max_y < leftPreview.elbowPoint.y);
  // Leader connects continuously from attachPoint -> elbowPoint -> shelfEndPoint
  assert.deepEqual(leftPreview.leaderSegment[0], leftPreview.attachPoint);
  assert.deepEqual(leftPreview.leaderSegment[1], leftPreview.elbowPoint);
  assert.deepEqual(leftPreview.shelfSegment[0], leftPreview.elbowPoint);

  // Drag lower-right across circle: attaches to opposite P1 and flips shelf RIGHT
  const rightPreview = computeDoglegLeaderPreview({
    isDiameter: true,
    radialCenter: center,
    radialTarget: target,
    radialOpposite: opposite,
    targetTextCenter: { x: 3285, y: -42 },
    text: "4-Ø1.00",
    textHeight: 3.5,
  });

  assert.equal(rightPreview.side, 1);
  assert.equal(rightPreview.usedRadialRay, true);
  assert.ok(Math.hypot(rightPreview.attachPoint.x - opposite.x, rightPreview.attachPoint.y - opposite.y) < 1e-3);
  assert.ok(rightPreview.shelfEndPoint.x > rightPreview.elbowPoint.x);
  assert.ok(rightPreview.textAnchor.y < rightPreview.elbowPoint.y);

  // Drag bottom-left (off-ray quadrant): cleanly falls back to straight leader + horizontal shelf
  const quadrantFallback = computeDoglegLeaderPreview({
    isDiameter: true,
    radialCenter: center,
    radialTarget: target,
    radialOpposite: opposite,
    targetTextCenter: { x: 3212, y: -40 },
    text: "4-Ø1.00",
    textHeight: 3.5,
  });

  assert.equal(quadrantFallback.usedRadialRay, false);
  assert.equal(quadrantFallback.side, -1);
  assert.equal(quadrantFallback.shelfSegment[0].y, quadrantFallback.shelfSegment[1].y);
  assert.ok(quadrantFallback.textAnchor.y < quadrantFallback.elbowPoint.y);
});

test("computeDoglegLeaderPreview handles small radius (2-R0.50) with locked target, colinear arrow, and left/right flip", () => {
  const center = { x: 100, y: -50 };
  const target = { x: 100.3536, y: -50.3536 }; // R = 0.5 mm <= 5 mm

  const rightPreview = computeDoglegLeaderPreview({
    isDiameter: false,
    radialCenter: center,
    radialTarget: target,
    targetTextCenter: { x: 118, y: -62 },
    text: "2-R0.50",
    textHeight: 3.5,
  });

  assert.equal(rightPreview.usedRadialRay, false);
  assert.equal(rightPreview.side, 1);
  assert.equal(rightPreview.diameterBar, null);
  assert.equal(rightPreview.arrows.length, 1);
  // Arrowhead tip & attachPoint stay strictly locked on radial_target
  assert.ok(Math.hypot(rightPreview.attachPoint.x - target.x, rightPreview.attachPoint.y - target.y) < 1e-3);
  assert.ok(Math.hypot(rightPreview.arrows[0].tip.x - target.x, rightPreview.arrows[0].tip.y - target.y) < 1e-3);
  // Arrow base midpoint is 100% colinear with attachPoint -> elbowPoint (zero kink!)
  const baseMidX = (rightPreview.arrows[0].base1.x + rightPreview.arrows[0].base2.x) / 2;
  const baseMidY = (rightPreview.arrows[0].base1.y + rightPreview.arrows[0].base2.y) / 2;
  const aDx = baseMidX - target.x;
  const aDy = baseMidY - target.y;
  const lDx = rightPreview.elbowPoint.x - target.x;
  const lDy = rightPreview.elbowPoint.y - target.y;
  const cross = Math.abs(aDx * lDy - aDy * lDx) / (Math.hypot(aDx, aDy) * Math.hypot(lDx, lDy));
  assert.ok(cross < 1e-3, `Expected colinear arrow and leader, got cross=${cross}`);
  assert.ok(rightPreview.shelfEndPoint.x > rightPreview.elbowPoint.x);
  assert.ok(rightPreview.textAnchor.y < rightPreview.elbowPoint.y);

  // Drag across arc to the left side -> shelf flips left cleanly and stays >= minLead away
  const leftPreview = computeDoglegLeaderPreview({
    isDiameter: false,
    radialCenter: center,
    radialTarget: target,
    targetTextCenter: { x: 82, y: -62 },
    text: "2-R0.50",
    textHeight: 3.5,
  });

  assert.equal(leftPreview.usedRadialRay, false);
  assert.equal(leftPreview.side, -1);
  assert.ok(Math.hypot(leftPreview.attachPoint.x - target.x, leftPreview.attachPoint.y - target.y) < 1e-3);
  assert.ok(leftPreview.elbowPoint.x <= target.x - 1.5);
  assert.ok(leftPreview.shelfEndPoint.x < leftPreview.elbowPoint.x);
  assert.ok(leftPreview.textAnchor.y < leftPreview.elbowPoint.y);
});

test("computeDoglegLeaderPreview handles large radius (R80.00) along true radial ray both inward and outward", () => {
  // Real R80.00 wheel arc geometry from side view (SVG Y-down)
  const center = { x: 3467.2102, y: 31.2452 };
  const target = { x: 3487.2667, y: -46.1999 }; // R = 80.00 mm

  // Inward drag toward concave wheel center (left shelf)
  const inwardLeft = computeDoglegLeaderPreview({
    isDiameter: false,
    radialCenter: center,
    radialTarget: target,
    targetTextCenter: { x: 3474, y: -25 },
    text: "R80.00",
    textHeight: 3.5,
  });

  assert.equal(inwardLeft.usedRadialRay, true);
  assert.equal(inwardLeft.side, -1);
  assert.ok(Math.hypot(inwardLeft.attachPoint.x - target.x, inwardLeft.attachPoint.y - target.y) < 1e-3);
  // Verify elbow lies on the true radial line connecting center -> target
  const rDx = target.x - center.x;
  const rDy = target.y - center.y;
  const eDx = inwardLeft.elbowPoint.x - target.x;
  const eDy = inwardLeft.elbowPoint.y - target.y;
  const radialError = Math.abs(rDx * eDy - rDy * eDx) / Math.hypot(rDx, rDy);
  assert.ok(radialError < 1e-2, `Elbow deviated ${radialError}mm from true radial ray`);
  assert.ok(inwardLeft.shelfEndPoint.x < inwardLeft.elbowPoint.x);
  assert.ok(inwardLeft.textAnchor.y < inwardLeft.elbowPoint.y);

  // Inward drag to the right of the radial elbow -> flips shelf right cleanly
  const inwardRight = computeDoglegLeaderPreview({
    isDiameter: false,
    radialCenter: center,
    radialTarget: target,
    targetTextCenter: { x: 3496, y: -25 },
    text: "R80.00",
    textHeight: 3.5,
  });

  assert.equal(inwardRight.usedRadialRay, true);
  assert.equal(inwardRight.side, 1);
  assert.ok(inwardRight.shelfEndPoint.x > inwardRight.elbowPoint.x);
  assert.ok(inwardRight.textAnchor.y < inwardRight.elbowPoint.y);

  // Outward drag away from wheel center -> follows outward radial ray cleanly
  const outward = computeDoglegLeaderPreview({
    isDiameter: false,
    radialCenter: center,
    radialTarget: target,
    targetTextCenter: { x: 3502, y: -66 },
    text: "R80.00",
    textHeight: 3.5,
  });

  assert.equal(outward.usedRadialRay, true);
  assert.equal(outward.side, 1);
  assert.ok(outward.elbowPoint.y < target.y); // Higher up (more negative SVG Y)
  assert.ok(outward.textAnchor.y < outward.elbowPoint.y);
});

test("live 1.2mm overlap detection evaluates against horizontal dogleg textBounds during radial drag", () => {
  // Rotated vertical R80.00 label originally has a narrow tall box, but dragging it
  // creates a wider horizontal dogleg text box that overlaps a nearby horizontal label.
  const view: DrawingView = {
    id: "side_1",
    label: "导轨侧视",
    bounds: [0, -100, 120, 40],
    primitives: [
      {
        id: "r80-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [50, -30],
        text: "R80.00",
        height: 3.5,
        rotation: -75,
        anchor: "middle",
        baseline: "central",
        dim_key: "dim:radial:80.00",
        dim_axis: "radial",
        display_text: "R80.00",
        is_diameter: false,
        radial_center: { x: 30, y: 47.45 },
        radial_target: { x: 50.06, y: -30 },
        text_height: 3.5,
        text_bounds: { min_x: 47.5, min_y: -38, max_x: 52.5, max_y: -22 },
        defpoints: [
          { x: 30, y: 47.45 },
          { x: 50.06, y: -30 },
        ],
      },
      {
        id: "nearby-linear",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [63, -20],
        text: "24.00",
        height: 3.5,
        anchor: "middle",
        baseline: "central",
        dim_key: "dim:y:24.00",
        dim_axis: "y",
        display_text: "24.00",
        text_bounds: { min_x: 57, min_y: -22, max_x: 69, max_y: -18 },
      },
    ],
  };

  const dims = extractViewDimensions(view);
  const r80 = dims.find((d) => d.dim_key === "dim:radial:80.00")!;
  assert.equal(r80.is_diameter, false);
  assert.deepEqual(r80.radial_center, { x: 30, y: 47.45 });
  assert.deepEqual(r80.radial_target, { x: 50.06, y: -30 });
  assert.equal(r80.text_height, 3.5);

  // Idle: narrow rotated box is far enough from [57, -22, 69, -18] -> 0 overlaps
  assert.equal(findViewDimensionOverlaps(dims, new Map()).length, 0);

  // Drag R80.00 down +10mm in SVG (CAD dy = -10) and right +2mm -> horizontal dogleg text
  // expands horizontally into [57, 69] and triggers the 1.2mm overlap warning!
  const dragDelta = new Map([["dim:radial:80.00", { svgDx: 2, svgDy: 10 }]]);
  const dogleg = computeViewDimensionDoglegPreview(r80, dragDelta.get("dim:radial:80.00"));
  assert.ok(dogleg);
  const effectiveBounds = getEffectiveDimensionTextBounds(
    r80,
    dragDelta.get("dim:radial:80.00"),
  );
  assert.deepEqual(effectiveBounds, dogleg.textBounds);
  // Horizontal box is wider than it is tall
  assert.ok(
    dogleg.textBounds.max_x - dogleg.textBounds.min_x >
      dogleg.textBounds.max_y - dogleg.textBounds.min_y,
  );

  const overlaps = findViewDimensionOverlaps(
    dims,
    dragDelta,
    TEXT_OVERLAP_MARGIN_MM,
    "dim:radial:80.00",
  );
  assert.equal(overlaps.length, 1);
  assert.deepEqual(getOverlapsForDimKey(overlaps, "dim:radial:80.00"), [
    { otherDimKey: "dim:y:24.00", otherText: "24.00" },
  ]);
});

test("normalizeReadableDeg maps all quadrants into GB/T 4458.4 (-90, +90] range", () => {
  assert.equal(normalizeReadableDeg(0), 0);
  assert.equal(normalizeReadableDeg(68), 68);
  assert.equal(normalizeReadableDeg(90), 90);
  assert.equal(normalizeReadableDeg(97.64), -82.36);
  assert.equal(normalizeReadableDeg(104.07), -75.93);
  assert.equal(normalizeReadableDeg(180), 0);
  assert.equal(normalizeReadableDeg(225), 45);
  assert.equal(normalizeReadableDeg(270), 90);
  assert.equal(normalizeReadableDeg(-90), 90);
  assert.equal(normalizeReadableDeg(315), -45);
  for (const deg of [-270, -180, -90, -45, 0, 45, 90, 90.5, 135, 180, 225, 270, 315, 360]) {
    const r = normalizeReadableDeg(deg);
    assert.ok(r > -90 && r <= 90, `Expected ${deg} -> ${r} in (-90, +90]`);
  }
});

test("computeAlignedRadialPreview (Image 3: inside physical arc) omits extension arc and aligns concave radial line", () => {
  // R80.00 wheel arc spanning 60..120 deg in CAD Y-up; center = (100, -50) CAD -> (100, 50) SVG
  const centerSvg = { x: 100, y: 50 };
  const R = 80;
  const initAngleRad = (76 * Math.PI) / 180;
  const targetSvg = {
    x: centerSvg.x + R * Math.cos(initAngleRad),
    y: centerSvg.y - R * Math.sin(initAngleRad),
  };
  // Drag inside the physical arc at theta = 104 deg, radius 55 mm from center (concave side)
  const dragAngleRad = (104 * Math.PI) / 180;
  const cursorSvg = {
    x: centerSvg.x + 55 * Math.cos(dragAngleRad),
    y: centerSvg.y - 55 * Math.sin(dragAngleRad),
  };

  const preview = computeAlignedRadialPreview({
    radialCenter: centerSvg,
    radialTarget: targetSvg,
    targetTextCenter: cursorSvg,
    text: "R80.00",
    arcSpan: { start_angle_deg: 60, end_angle_deg: 120 },
    textHeight: 3.5,
  });

  assert.equal(preview.style, "aligned_arc_extension");
  assert.equal(preview.isInsideArc, true);
  assert.equal(preview.extensionArcPoints, null);
  assert.equal(preview.extensionArcStartDeg, null);
  assert.equal(preview.extensionArcEndDeg, null);
  assert.ok(Math.abs(preview.angleDeg - 104) < 1e-2);

  // Arrow tip locked at dp4 on circle of radius R, pointing outward (+u)
  const dp4Dist = Math.hypot(
    preview.attachPoint.x - centerSvg.x,
    preview.attachPoint.y - centerSvg.y,
  );
  assert.ok(Math.abs(dp4Dist - R) < 1e-2);
  assert.ok(
    Math.hypot(
      preview.arrow.tip.x - preview.attachPoint.x,
      preview.arrow.tip.y - preview.attachPoint.y,
    ) < 1e-3,
  );
  // Arrow base lies inward (closer to center than tip)
  const baseMidX = (preview.arrow.base1.x + preview.arrow.base2.x) / 2;
  const baseMidY = (preview.arrow.base1.y + preview.arrow.base2.y) / 2;
  const baseDist = Math.hypot(baseMidX - centerSvg.x, baseMidY - centerSvg.y);
  assert.ok(baseDist < R - 1.5 && baseDist > R - 2.5);

  // Shortened concave radial line starts at arrow base and stays strictly between dp4 and center
  assert.ok(
    Math.hypot(
      preview.radialSegment[0].x - baseMidX,
      preview.radialSegment[0].y - baseMidY,
    ) < 1e-2,
  );
  const endDist = Math.hypot(
    preview.radialSegment[1].x - centerSvg.x,
    preview.radialSegment[1].y - centerSvg.y,
  );
  assert.ok(endDist > 0.5 && endDist < baseDist, `Expected 0 < endDist(${endDist}) < baseDist(${baseDist})`);

  // Aligned text rotation in (-90, +90] matching 104 - 180 = -76 deg CAD (+76 deg SVG)
  assert.ok(Math.abs(preview.textRotationDeg - -76) < 1e-2);
  assert.ok(Math.abs(preview.svgTextRotationDeg - 76) < 1e-2);
  assert.equal("shelfSegment" in preview, false);
});

test("computeAlignedRadialPreview (Image 2: outside physical arc) builds concentric extension arc on shorter path with dimexe/R overshoot", () => {
  // Real double_head_up_up R27.03 physical upper arc: 85.45..87.31 deg, center CAD (0, -283.172) -> SVG (0, 283.172)
  const centerSvg = { x: 0, y: 283.172 };
  const R = 27.03;
  const initRad = (86.4 * Math.PI) / 180;
  const targetSvg = {
    x: centerSvg.x + R * Math.cos(initRad),
    y: centerSvg.y - R * Math.sin(initRad),
  };

  // Drag right to theta = 68 deg (outside 85.45..87.31, nearer to start=85.45)
  const thetaRightRad = (68 * Math.PI) / 180;
  const cursorRightSvg = {
    x: centerSvg.x + 22 * Math.cos(thetaRightRad),
    y: centerSvg.y - 22 * Math.sin(thetaRightRad),
  };
  const rightPreview = computeAlignedRadialPreview({
    radialCenter: centerSvg,
    radialTarget: targetSvg,
    targetTextCenter: cursorRightSvg,
    text: "R27.03",
    arcSpan: { start_angle_deg: 85.45, end_angle_deg: 87.31 },
    textHeight: 2.5,
    dimExe: 2.0,
  });

  assert.equal(rightPreview.isInsideArc, false);
  assert.ok(rightPreview.extensionArcPoints && rightPreview.extensionArcPoints.length >= 9);
  // Matches AutoCAD 2024 native overshoot: 68 - (2.0 / 27.03) * 180/pi = 63.76 deg .. 85.45 deg
  const expectedOvershootDeg = (2.0 / R) * (180 / Math.PI);
  assert.ok(
    Math.abs((rightPreview.extensionArcStartDeg ?? 0) - (68 - expectedOvershootDeg)) < 0.05,
  );
  assert.ok(Math.abs((rightPreview.extensionArcEndDeg ?? 0) - 85.45) < 0.05);
  // Every sampled extension arc point lies on the concentric circle of radius R
  for (const [px, py] of rightPreview.extensionArcPoints) {
    const rErr = Math.abs(Math.hypot(px - centerSvg.x, py - centerSvg.y) - R);
    assert.ok(rErr < 1e-2, `Extension arc point drifted ${rErr} mm from R=${R}`);
  }
  // Aligned readable rotation = +68 deg CAD (-68 deg SVG)
  assert.ok(Math.abs(rightPreview.textRotationDeg - 68) < 1e-2);
  assert.ok(Math.abs(rightPreview.svgTextRotationDeg - -68) < 1e-2);
  // Shortened concave radial line stays strictly inside the circle (never crossing center)
  const rightLineEndDist = Math.hypot(
    rightPreview.radialSegment[1].x - centerSvg.x,
    rightPreview.radialSegment[1].y - centerSvg.y,
  );
  assert.ok(rightLineEndDist > 0.5 && rightLineEndDist < R - 2.0);

  // Drag left to theta = 105 deg (outside 85.45..87.31, nearer to end=87.31)
  const thetaLeftRad = (105 * Math.PI) / 180;
  const cursorLeftSvg = {
    x: centerSvg.x + 22 * Math.cos(thetaLeftRad),
    y: centerSvg.y - 22 * Math.sin(thetaLeftRad),
  };
  const leftPreview = computeAlignedRadialPreview({
    radialCenter: centerSvg,
    radialTarget: targetSvg,
    targetTextCenter: cursorLeftSvg,
    text: "R27.03",
    arcSpan: { start_angle_deg: 85.45, end_angle_deg: 87.31 },
    textHeight: 2.5,
    dimExe: 2.0,
  });
  assert.equal(leftPreview.isInsideArc, false);
  assert.ok(leftPreview.extensionArcPoints && leftPreview.extensionArcPoints.length >= 9);
  assert.ok(Math.abs((leftPreview.extensionArcStartDeg ?? 0) - 87.31) < 0.05);
  assert.ok(
    Math.abs((leftPreview.extensionArcEndDeg ?? 0) - (105 + expectedOvershootDeg)) < 0.05,
  );
  assert.ok(Math.abs(leftPreview.textRotationDeg - -75) < 1e-2);

  // Wrap-around across 0/360 deg: physical arc [350..20]
  assert.equal(isAngleInsideCcwArc(5, { start_angle_deg: 350, end_angle_deg: 20 }), true);
  assert.equal(isAngleInsideCcwArc(355, { start_angle_deg: 350, end_angle_deg: 20 }), true);
  assert.equal(isAngleInsideCcwArc(340, { start_angle_deg: 350, end_angle_deg: 20 }), false);
  assert.equal(isAngleInsideCcwArc(35, { start_angle_deg: 350, end_angle_deg: 20 }), false);
});

test("computeViewDimensionRadialPreview dispatches aligned_arc_extension vs dogleg cleanly", () => {
  const view: DrawingView = {
    id: "section_1",
    label: "导轨截面",
    bounds: [-40, -60, 40, 20],
    primitives: [
      {
        id: "rform-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [2, -25],
        text: "R27.03",
        height: 2.5,
        anchor: "middle",
        baseline: "central",
        dim_key: "r_form:radial:27.03",
        dim_axis: "radial",
        role: "R_form",
        display_text: "R27.03",
        is_diameter: false,
        radial_center: { x: 0, y: 2.03 },
        radial_target: { x: 1.7, y: -24.95 },
        arc_span: { start_angle_deg: 85.45, end_angle_deg: 87.31 },
        base_text_position: [2, -25],
        text_height: 2.5,
      },
      {
        id: "relief-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [14, -18],
        text: "4-Ø1.00",
        height: 2.5,
        anchor: "middle",
        baseline: "central",
        dim_key: "relief:radial:1.00",
        dim_axis: "radial",
        role: "relief_diameter",
        display_text: "4-Ø1.00",
        is_diameter: true,
        radial_style: "dogleg",
        radial_center: { x: 10, y: -15 },
        radial_target: { x: 10.5, y: -15 },
        radial_opposite: { x: 9.5, y: -15 },
        base_text_position: [14, -18],
        text_height: 2.5,
      },
    ],
  };

  const dims = extractViewDimensions(view);
  const rForm = dims.find((d) => d.dim_key === "r_form:radial:27.03")!;
  const relief = dims.find((d) => d.dim_key === "relief:radial:1.00")!;

  // Fallback heuristic selects aligned_arc_extension for R_form when arc_span is present
  assert.equal(resolveRadialStyle(rForm), "aligned_arc_extension");
  assert.equal(resolveRadialStyle(relief), "dogleg");

  const rFormPreview = computeViewDimensionRadialPreview(
    rForm,
    { svgDx: 8, svgDy: 3 },
    true,
    { svgDx: 8, svgDy: 3 },
  );
  assert.ok(rFormPreview && rFormPreview.style === "aligned_arc_extension");
  assert.equal(rFormPreview.isInsideArc, false);
  assert.ok(rFormPreview.extensionArcPoints && rFormPreview.extensionArcPoints.length >= 9);

  const reliefPreview = computeViewDimensionRadialPreview(
    relief,
    { svgDx: 4, svgDy: -2 },
    true,
    { svgDx: 4, svgDy: -2 },
  );
  assert.ok(reliefPreview && reliefPreview.style === "dogleg");
  assert.ok(reliefPreview.shelfSegment);
});

test("P1 #16: base_text_position prevents 2nd-drag jump and ratchet drift on both dogleg and aligned radial dims", () => {
  // 1. Dogleg 2nd-drag non-drift (reproduces bed_618 R15 clamp scenario):
  // Original un-offset base_text_position = (50, -30).
  // Drag #1 applied offset (-2, 0), backend clamped rendered text_position to (42.4, -30).
  // Drag #2 moves +8mm right -> effective offset = (+6, 0), visualDelta = (+8, 0).
  const baseView: DrawingView = {
    id: "section_1",
    label: "截面图",
    bounds: [0, -80, 100, 20],
    primitives: [
      {
        id: "r15-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [42.4, -30], // Already clamped rendered position from Drag #1!
        text: "R15.00",
        height: 2.5,
        anchor: "middle",
        baseline: "central",
        dim_key: "r15:radial",
        dim_axis: "radial",
        radial_style: "dogleg",
        radial_center: { x: 50, y: -15 },
        radial_target: { x: 50, y: -30 },
        base_text_position: [50, -30], // Un-offset original base
        text_height: 2.5,
      },
    ],
  };

  const [r15] = extractViewDimensions(baseView);
  assert.deepEqual(r15.base_text_position, { x: 50, y: -30 });
  assert.deepEqual(r15.text_position, { x: 42.4, y: -30 });

  const renderedOffsets = [{ dim_key: "r15:radial", dx: -2, dy: 0 }];
  const drag2Active = { dimKey: "r15:radial", dx: 6, dy: 0 };
  const visualDeltaMap = computeVisualSvgDeltaMap(
    renderedOffsets,
    renderedOffsets,
    drag2Active,
  );
  const effectiveMap = computeEffectiveSvgOffsetMap(renderedOffsets, drag2Active);

  // Preview during Drag #2 using base_text_position + effectiveOffset (+6, 0)
  const drag2Preview = computeViewDimensionDoglegPreview(
    r15,
    visualDeltaMap.get("r15:radial"),
    true,
    effectiveMap.get("r15:radial") ?? null,
  );
  // Backend computes directly from original un-offset base (50, -30) + (+6, 0)
  const backendReference = computeDoglegLeaderPreview({
    isDiameter: false,
    radialCenter: { x: 50, y: -15 },
    radialTarget: { x: 50, y: -30 },
    targetTextCenter: { x: 56, y: -30 },
    text: "R15.00",
    textHeight: 2.5,
  });
  assert.ok(drag2Preview);
  assert.deepEqual(drag2Preview.textAnchor, backendReference.textAnchor);
  assert.deepEqual(drag2Preview.shelfSegment, backendReference.shelfSegment);

  // Reset before backend sync (draft=[], rendered=[dx=-2]): effectiveOffset=null -> previews at base (50, -30)!
  const resetVisualMap = computeVisualSvgDeltaMap([], renderedOffsets);
  const resetEffectiveMap = computeEffectiveSvgOffsetMap([]);
  const resetPreview = computeViewDimensionDoglegPreview(
    r15,
    resetVisualMap.get("r15:radial"),
    false,
    resetEffectiveMap.get("r15:radial") ?? null,
  );
  const unoffsetReference = computeDoglegLeaderPreview({
    isDiameter: false,
    radialCenter: { x: 50, y: -15 },
    radialTarget: { x: 50, y: -30 },
    targetTextCenter: { x: 50, y: -30 },
    text: "R15.00",
    textHeight: 2.5,
  });
  assert.ok(resetPreview);
  assert.deepEqual(resetPreview.textAnchor, unoffsetReference.textAnchor);

  // 2. Aligned radial 2nd-drag non-ratchet:
  // Drag #1 placed cursor at 68 deg (offset from base), backend rendered text_position shifted
  // perpendicular to the radial line by dimgap + 0.5*h.
  const centerSvg = { x: 0, y: 283.172 };
  const basePosSvg: [number, number] = [1.5, 283.172 - 22];
  const drag1Cad = { dx: 6.741, dy: -1.602 }; // lands near 68 deg, r=22
  const drag1Svg = cadDeltaToSvgDelta(drag1Cad.dx, drag1Cad.dy);
  const drag1Out = computeAlignedRadialPreview({
    radialCenter: centerSvg,
    radialTarget: { x: 1.7, y: 283.172 - 26.976 },
    targetTextCenter: {
      x: basePosSvg[0] + drag1Svg.svgDx,
      y: basePosSvg[1] + drag1Svg.svgDy,
    },
    text: "R27.03",
    arcSpan: { start_angle_deg: 85.45, end_angle_deg: 87.31 },
    textHeight: 2.5,
  });
  // Simulated scene returned after Drag #1 sync: text_position is perpendicular-offset textAnchor!
  const syncedAlignedView: DrawingView = {
    id: "section_1",
    label: "截面图",
    bounds: [-40, 220, 40, 300],
    primitives: [
      {
        id: "r27-text",
        group: "dimensions",
        color: "#62e0e8",
        kind: "text",
        position: [drag1Out.textAnchor.x, drag1Out.textAnchor.y],
        text: "R27.03",
        height: 2.5,
        anchor: "middle",
        baseline: "central",
        dim_key: "r27:radial",
        dim_axis: "radial",
        radial_style: "aligned_arc_extension",
        radial_center: centerSvg,
        radial_target: drag1Out.attachPoint,
        arc_span: { start_angle_deg: 85.45, end_angle_deg: 87.31 },
        base_text_position: basePosSvg,
        text_height: 2.5,
      },
    ],
  };
  const [r27] = extractViewDimensions(syncedAlignedView);
  const drag2StartEffective = computeEffectiveSvgOffsetMap([
    { dim_key: "r27:radial", dx: drag1Cad.dx, dy: drag1Cad.dy },
  ]);
  const drag2StartPreview = computeViewDimensionAlignedRadialPreview(
    r27,
    undefined,
    true,
    drag2StartEffective.get("r27:radial") ?? null,
  );
  assert.ok(drag2StartPreview);
  // Angle and anchor match Drag #1 identically (< 1e-3) — ZERO +8 deg ratchet!
  assert.ok(Math.abs(drag2StartPreview.angleDeg - drag1Out.angleDeg) < 1e-3);
  assert.ok(
    Math.hypot(
      drag2StartPreview.textAnchor.x - drag1Out.textAnchor.x,
      drag2StartPreview.textAnchor.y - drag1Out.textAnchor.y,
    ) < 1e-3,
  );
});
