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
  computeVisualSvgDeltaMap,
  createDimensionEditHistory,
  extractViewDimensions,
  findSceneDimensionOverlaps,
  findViewDimensionOverlaps,
  getOffsetForDimKey,
  getOverlapsForDimKey,
  normalizeDimensionOffsets,
  nudgeDimensionOffset,
  reconcileDimensionEditHistory,
  removeDimensionOffset,
  resetDimensionEdit,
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
