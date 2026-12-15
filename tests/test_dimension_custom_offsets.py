from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from math import hypot
from pathlib import Path
import subprocess
import sys

import ezdxf
import pytest

from desktop import runtime_paths
import src.web_api as web_api
from src.auth import LOCAL_ADMIN
from src.dimension_layout import (
    MAX_CUSTOM_OFFSET,
    apply_custom_dimension_offsets,
    compute_dimension_keys,
    dimension_axis,
    dimension_text_bounds_cad,
    find_dimension_text_overlaps,
    normalize_dimension_offsets,
)
from src.drawing_scene import preview_scene, scene_from_document, scene_from_dxf
from src.dual_guide_engine import DualGuideTemplateEngine
from src.dual_guide_input import build_dual_guide_profile_from_input
from src.dual_guide_release_audit import build_dimension_definition_point_audit_from_doc
from src.dwg_converter import (
    AUTOCAD_2007_DWG_VERSION,
    DwgConversionResult,
    convert_release_dxf_to_autocad_2007_dwg_with_audit,
    dwg_version,
    find_autocad_core_console,
)
from src.dxf_writer import build_dxf_document
from src.guide_design_input import build_single_guide_profile_from_input
from src.inspection import inspect_release_doc
from src.machine_config import load_machine_config
from src.web_task_repository import WebTaskRepository


def _call_asgi(
    method: str,
    path: str,
    *,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    response_messages: list[dict] = []
    request_consumed = False
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in (headers or {}).items()
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive() -> dict:
        nonlocal request_consumed
        if not request_consumed:
            request_consumed = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        response_messages.append(message)

    asyncio.run(web_api.app(scope, receive, send))
    start = next(
        message for message in response_messages if message["type"] == "http.response.start"
    )
    response_body = b"".join(
        message.get("body", b"")
        for message in response_messages
        if message["type"] == "http.response.body"
    )
    response_headers = {
        key.decode().lower(): value.decode() for key, value in start["headers"]
    }
    return start["status"], response_headers, response_body


def _assert_no_none_values(obj: object) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            assert value is not None, f"Unexpected None for key {key!r}"
            _assert_no_none_values(value)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_none_values(item)


def _single_tile_design() -> dict[str, object]:
    return {
        "machine_type": "triple_single_down_up",
        "guide_rail_type": "single_guide",
        "wheel_sequence": ["下", "上"],
        "first_wheel_side": "lower",
        "template_coordinate_system": "section_xy_y_up",
        "finished_spec": "R27.03*R23.53*5.24*40*3.5",
        "pre_grinding_spec": "40*5.28(+0.01/-0.01)*3.65(+0.01/-0.01)",
        "product_shape_after": "tile_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
        "single_side_or_high_requirement": False,
        "high_symmetry_requirement": False,
        "large_tile_clearance": False,
        "wheel_radius": 80.0,
    }


def _dual_tile_design() -> dict[str, object]:
    return {
        "machine_type": "triple_double_down_up_up",
        "guide_rail_type": "double_guide",
        "wheel_sequence": ["下", "上", "上"],
        "first_wheel_side": "lower",
        "template_coordinate_system": "section_xy_y_up",
        "finished_spec": "R30*R28*17.4*23.5*3.95",
        "pre_grinding_spec": "23.5*17.4(+0/-0.02)*3.95(+0.02/-0.02)",
        "product_shape_after": "tile_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
        "single_side_or_high_requirement": False,
        "high_symmetry_requirement": False,
        "large_tile_clearance": False,
        "wheel_radius": 80.0,
    }


def _scene_dim_index(scene: dict) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for view in scene["views"]:
        for prim in view["primitives"]:
            dim_key = prim.get("dim_key")
            if dim_key and dim_key not in index:
                index[dim_key] = prim
    return index


def _snapshot_locked_defpoints(doc) -> dict[str, dict[str, object]]:
    snap: dict[str, dict[str, object]] = {}
    keys = compute_dimension_keys(doc)
    for dim in doc.modelspace().query("DIMENSION"):
        handle = str(dim.dxf.handle)
        if handle not in keys:
            continue
        dt = int(dim.dxf.dimtype) & 15
        entry: dict[str, object] = {
            "measurement": float(dim.get_measurement()),
            "text": str(dim.dxf.get("text", "")),
        }
        if dt in {0, 1}:
            entry["p2"] = tuple(float(c) for c in dim.dxf.defpoint2)
            entry["p3"] = tuple(float(c) for c in dim.dxf.defpoint3)
        elif dt in {3, 4}:
            entry["p1"] = tuple(float(c) for c in dim.dxf.defpoint)
            entry["p4"] = tuple(float(c) for c in dim.dxf.defpoint4)
            entry["aligned_radial"] = dt == 4 and (
                float(dim.get_measurement()) > 5.0
                and not str(dim.dxf.get("text", "")).startswith(("2-", "4-"))
            )
        snap[keys[handle]] = entry
    return snap


def _assert_locked_defpoints_unchanged(before: dict, doc) -> None:
    after = _snapshot_locked_defpoints(doc)
    assert set(before) == set(after)
    for key, expected in before.items():
        actual = after[key]
        assert actual["measurement"] == pytest.approx(expected["measurement"], abs=1e-6)
        assert actual["text"] == expected["text"]
        if expected.get("aligned_radial"):
            # Aligned large-R radials lock (center, radius) while defpoint4 glides along the concentric circle.
            assert actual["p1"] == pytest.approx(expected["p1"], abs=1e-6)
            p1, p4 = actual["p1"], actual["p4"]
            assert hypot(p4[0] - p1[0], p4[1] - p1[1]) == pytest.approx(expected["measurement"], abs=1e-4)
            continue
        for pt_name in ("p1", "p2", "p3", "p4"):
            if pt_name in expected:
                assert actual[pt_name] == pytest.approx(expected[pt_name], abs=1e-6)


def test_normalize_dimension_offsets_clamps_filters_and_deduplicates() -> None:
    normalized = normalize_dimension_offsets(
        [
            {"dim_key": "k1", "handle": "A1", "role": "slot_width", "dx": 95.0, "dy": -120.0},
            {"dim_key": "k2", "handle": None, "role": None, "dx": 1e-5, "dy": -5e-5},
            {"dim_key": "k3", "handle": "B1", "role": None, "dx": 3.5, "dy": -2.0},
            {"dim_key": "k3", "handle": "B1", "role": None, "dx": 4.25, "dy": 1.5},
            {"dim_key": "k4", "handle": None, "role": None, "dx": float("nan"), "dy": 2.0},
            {"dim_key": "k5", "handle": None, "role": None, "dx": 5.0, "dy": 0.0},
            {"dim_key": "k5", "handle": None, "role": None, "dx": 0.0, "dy": 0.0},
        ]
    )
    assert normalized == [
        {
            "dim_key": "k1",
            "handle": "A1",
            "role": "slot_width",
            "dx": MAX_CUSTOM_OFFSET,
            "dy": -MAX_CUSTOM_OFFSET,
        },
        {
            "dim_key": "k3",
            "handle": "B1",
            "role": None,
            "dx": 4.25,
            "dy": 1.5,
        },
    ]


@pytest.mark.parametrize(
    ("machine_id", "design_payload"),
    [
        ("triple_single_down_up", _single_tile_design()),
        ("triple_double_down_up_up", _dual_tile_design()),
    ],
)
def test_dim_keys_stable_across_step2_preview_and_step3_release(
    machine_id: str,
    design_payload: dict[str, object],
) -> None:
    machine = load_machine_config(machine_id)
    design_obj = web_api.DesignInput(**design_payload)
    _, _, profile, _ = web_api._build_profile_for_design(design_obj, machine)

    step2_scene = preview_scene(profile, machine)
    _assert_no_none_values(step2_scene)

    if machine.guide_sections == 2:
        release_doc = DualGuideTemplateEngine(machine).build_dxf_document(
            profile, output_mode="release"
        )
    else:
        release_doc = build_dxf_document(
            profile,
            output_mode="release",
            machine_id=machine.machine_id,
            machine_config_override=machine,
        )
    audit = build_dimension_definition_point_audit_from_doc(release_doc, profile, machine)
    audit_by_handle = {
        entry["dimension_handle"]: entry
        for entry in audit["dimensions"]
        if entry.get("dimension_handle")
    }
    step3_scene = scene_from_document(
        release_doc,
        machine,
        source="release_dxf",
        audit_by_handle=audit_by_handle,
    )
    _assert_no_none_values(step3_scene)

    step2_dims = _scene_dim_index(step2_scene)
    step3_dims = _scene_dim_index(step3_scene)
    assert step2_dims
    assert set(step2_dims) == set(step3_dims)

    for dim_key, prim in step3_dims.items():
        assert prim["dim_axis"] in {"x", "y", "radial"}
        tb = prim["text_bounds"]
        assert set(tb) == {"min_x", "min_y", "max_x", "max_y"}
        assert tb["min_x"] <= tb["max_x"]
        assert tb["min_y"] <= tb["max_y"]
        assert step2_dims[dim_key]["dim_axis"] == prim["dim_axis"]


def _solid_arrow_tip_and_base(entity) -> tuple[tuple[float, float], tuple[float, float], float, float]:
    pts = [
        (float(entity.dxf.vtx0.x), float(entity.dxf.vtx0.y)),
        (float(entity.dxf.vtx1.x), float(entity.dxf.vtx1.y)),
        (float(entity.dxf.vtx2.x), float(entity.dxf.vtx2.y)),
    ]
    edges = [
        (hypot(pts[1][0] - pts[2][0], pts[1][1] - pts[2][1]), 0, 1, 2),
        (hypot(pts[0][0] - pts[2][0], pts[0][1] - pts[2][1]), 1, 0, 2),
        (hypot(pts[0][0] - pts[1][0], pts[0][1] - pts[1][1]), 2, 0, 1),
    ]
    base_w, tip_idx, b1_idx, b2_idx = min(edges, key=lambda item: item[0])
    tip = pts[tip_idx]
    b1, b2 = pts[b1_idx], pts[b2_idx]
    base_mid = ((b1[0] + b2[0]) / 2.0, (b1[1] + b2[1]) / 2.0)
    arrow_len = hypot(base_mid[0] - tip[0], base_mid[1] - tip[1])
    return tip, base_mid, arrow_len, base_w / 2.0


def _assert_valid_radial_dogleg_block(
    doc,
    dim,
    *,
    expect_radial_ray: bool | None = None,
) -> dict[str, object]:
    """Assert GB/T 4458.4 / QCAD dogleg integrity on a relocated radial/diameter block."""
    dt = int(dim.dxf.dimtype) & 15
    assert dt in {3, 4}
    is_diameter = dt == 3
    bname = dim.dxf.get("geometry")
    assert bname and bname in doc.blocks
    block = doc.blocks[bname]

    lines = [e for e in block if e.dxftype() == "LINE"]
    solids = [e for e in block if e.dxftype() == "SOLID"]
    texts = [e for e in block if e.dxftype() in {"MTEXT", "TEXT"}]
    points = [e for e in block if e.dxftype() == "POINT"]

    assert len(texts) == 1
    txt_ent = texts[0]
    rot = txt_ent.get_rotation() if txt_ent.dxftype() == "MTEXT" else float(txt_ent.dxf.get("rotation", 0.0))
    assert rot == pytest.approx(0.0, abs=1e-4)
    bounds = dimension_text_bounds_cad(doc, dim)
    assert bounds is not None
    text_cx = (bounds[0] + bounds[2]) / 2.0
    text_cy = (bounds[1] + bounds[3]) / 2.0
    text_w = bounds[2] - bounds[0]

    p_def = (float(dim.dxf.defpoint.x), float(dim.dxf.defpoint.y))
    p_def4 = (float(dim.dxf.defpoint4.x), float(dim.dxf.defpoint4.y))

    # Locked POINT markers must exist at both defpoint and defpoint4.
    pt_coords = [(float(p.dxf.location.x), float(p.dxf.location.y)) for p in points]
    assert any(hypot(px - p_def[0], py - p_def[1]) < 1e-3 for px, py in pt_coords)
    assert any(hypot(px - p_def4[0], py - p_def4[1]) < 1e-3 for px, py in pt_coords)

    # Identify the horizontal landing shelf directly under the horizontal text.
    horiz_shelves = [
        ln
        for ln in lines
        if abs(float(ln.dxf.start.y) - float(ln.dxf.end.y)) < 1e-4
        and abs(float(ln.dxf.end.x) - float(ln.dxf.start.x)) > 1.0
    ]
    assert len(horiz_shelves) == 1, f"Expected 1 horizontal shelf, found {len(horiz_shelves)}"
    shelf = horiz_shelves[0]
    shelf_y = float(shelf.dxf.start.y)
    s_p0 = (float(shelf.dxf.start.x), shelf_y)
    s_p1 = (float(shelf.dxf.end.x), shelf_y)
    shelf_min_x, shelf_max_x = sorted((s_p0[0], s_p1[0]))
    assert shelf_max_x - shelf_min_x >= text_w - 0.1
    assert shelf_min_x - 1e-3 <= text_cx <= shelf_max_x + 1e-3
    assert text_cy > shelf_y + 0.3

    # Locate the leader connecting the circle/arrow to one endpoint of the shelf (the elbow E).
    non_shelf_lines = [ln for ln in lines if ln is not shelf]
    elbow = None
    leader = None
    leader_attach = None
    for ln in non_shelf_lines:
        a = (float(ln.dxf.start.x), float(ln.dxf.start.y))
        b = (float(ln.dxf.end.x), float(ln.dxf.end.y))
        for cand_elbow in (s_p0, s_p1):
            if hypot(a[0] - cand_elbow[0], a[1] - cand_elbow[1]) < 1e-3:
                leader = ln
                elbow = cand_elbow
                leader_attach = b
                break
            if hypot(b[0] - cand_elbow[0], b[1] - cand_elbow[1]) < 1e-3:
                leader = ln
                elbow = cand_elbow
                leader_attach = a
                break
        if leader is not None:
            break
    assert leader is not None and elbow is not None and leader_attach is not None

    if is_diameter:
        assert len(solids) == 2
        arrow_geoms = [_solid_arrow_tip_and_base(s) for s in solids]
        # Both P1 and P2 must have an arrowhead tip touching them (< 0.001 mm).
        assert any(hypot(tip[0] - p_def[0], tip[1] - p_def[1]) < 1e-3 for tip, _, _, _ in arrow_geoms)
        assert any(hypot(tip[0] - p_def4[0], tip[1] - p_def4[1]) < 1e-3 for tip, _, _, _ in arrow_geoms)
        # Leader must connect continuously to either an arrow base or P1/P2.
        anchors = [p_def, p_def4] + [base for _, base, _, _ in arrow_geoms]
        assert any(hypot(leader_attach[0] - ax, leader_attach[1] - ay) < 1e-3 for ax, ay in anchors)
        # Internal diameter bar must exist across P1-P2 (or between inward arrow bases).
        diam = hypot(p_def4[0] - p_def[0], p_def4[1] - p_def[1])
        if diam < 2.2 * arrow_geoms[0][2]:
            assert any(
                (
                    hypot(float(ln.dxf.start.x) - p_def[0], float(ln.dxf.start.y) - p_def[1]) < 1e-3
                    and hypot(float(ln.dxf.end.x) - p_def4[0], float(ln.dxf.end.y) - p_def4[1]) < 1e-3
                )
                or (
                    hypot(float(ln.dxf.start.x) - p_def4[0], float(ln.dxf.start.y) - p_def4[1]) < 1e-3
                    and hypot(float(ln.dxf.end.x) - p_def[0], float(ln.dxf.end.y) - p_def[1]) < 1e-3
                )
                for ln in non_shelf_lines
            )
    else:
        assert len(solids) == 1
        tip, base_mid, arrow_len, _ = _solid_arrow_tip_and_base(solids[0])
        assert hypot(tip[0] - p_def4[0], tip[1] - p_def4[1]) < 1e-3
        # Continuous connection: leader starts at arrow base (or tip if very short).
        assert (
            hypot(leader_attach[0] - base_mid[0], leader_attach[1] - base_mid[1]) < 1e-3
            or hypot(leader_attach[0] - tip[0], leader_attach[1] - tip[1]) < 1e-3
        )
        # Arrow and leader must be collinear (zero kink!).
        adx, ady = base_mid[0] - tip[0], base_mid[1] - tip[1]
        ldx, ldy = elbow[0] - tip[0], elbow[1] - tip[1]
        al, ll = hypot(adx, ady), hypot(ldx, ldy)
        assert al > 1e-6 and ll > 1e-6
        cross_err = abs((adx * ldy - ady * ldx) / (al * ll))
        assert cross_err < 1e-3
        if expect_radial_ray:
            rdx, rdy = p_def4[0] - p_def[0], p_def4[1] - p_def[1]
            rl = hypot(rdx, rdy)
            radial_cross = abs((rdx * ldy - rdy * ldx) / (rl * ll))
            assert radial_cross < 1e-3

    return {"elbow": elbow, "shelf_y": shelf_y, "text_center": (text_cx, text_cy)}


def _assert_valid_aligned_radial_block(doc, dim) -> None:
    """Assert GB/T 4458.4 + ISO 129-1 aligned concave radial *D block integrity (zero dogleg)."""
    assert int(dim.dxf.dimtype) == 164
    bname = dim.dxf.get("geometry")
    assert bname and bname in doc.blocks
    block = doc.blocks[bname]
    lines = [e for e in block if e.dxftype() == "LINE"]
    solids = [e for e in block if e.dxftype() == "SOLID"]
    texts = [e for e in block if e.dxftype() in {"MTEXT", "TEXT"}]
    points = [e for e in block if e.dxftype() == "POINT"]
    assert len(lines) == 1, f"Expected 1 concave radial LINE (no dogleg), found {len(lines)}"
    assert len(solids) == 1
    assert len(texts) == 1
    assert len(points) == 2

    p_def = (float(dim.dxf.defpoint.x), float(dim.dxf.defpoint.y))
    p_def4 = (float(dim.dxf.defpoint4.x), float(dim.dxf.defpoint4.y))
    radius = hypot(p_def4[0] - p_def[0], p_def4[1] - p_def[1])
    tip, base_mid, arrow_len, _ = _solid_arrow_tip_and_base(solids[0])
    assert hypot(tip[0] - p_def4[0], tip[1] - p_def4[1]) < 1e-3
    # Line starts at arrow base and runs inward strictly short of center.
    ln = lines[0]
    s_pt = (float(ln.dxf.start.x), float(ln.dxf.start.y))
    e_pt = (float(ln.dxf.end.x), float(ln.dxf.end.y))
    assert hypot(s_pt[0] - base_mid[0], s_pt[1] - base_mid[1]) < 1e-3
    assert hypot(e_pt[0] - p_def[0], e_pt[1] - p_def[1]) < radius - arrow_len
    assert hypot(e_pt[0] - p_def[0], e_pt[1] - p_def[1]) > 0.2
    rot = texts[0].get_rotation() if texts[0].dxftype() == "MTEXT" else float(texts[0].dxf.get("rotation", 0.0))
    assert -90.0 < rot <= 90.0 + 1e-4


def test_single_guide_linear_radial_and_diameter_offsets_preserve_cad_compliance() -> None:
    machine = load_machine_config("triple_single_down_up")
    _, _, profile, _ = build_single_guide_profile_from_input(_single_tile_design(), machine)
    baseline_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
    )
    keys = compute_dimension_keys(baseline_doc)
    before_defpoints = _snapshot_locked_defpoints(baseline_doc)

    # Pick linear horizontal, linear vertical, diameter (4-Ø1.00), radius (R27.03), and R80.00.
    offsets: list[dict[str, object]] = []
    expected_shifts: dict[str, tuple[float, float]] = {}
    before_bounds: dict[str, tuple[float, float, float, float]] = {}
    picked_r80 = False
    for dim in baseline_doc.modelspace().query("DIMENSION"):
        h = str(dim.dxf.handle)
        k = keys[h]
        txt = str(dim.dxf.get("text", ""))
        b = dimension_text_bounds_cad(baseline_doc, dim)
        assert b is not None
        before_bounds[k] = b
        if txt == "5.32±0.01":
            assert dimension_axis(dim) == "y"
            offsets.append({"dim_key": k, "handle": h, "role": "slot_width", "dx": 4.0, "dy": -3.0})
            expected_shifts[k] = (4.0, -3.0)
        elif txt == "3.77":
            assert dimension_axis(dim) == "x"
            offsets.append({"dim_key": k, "handle": h, "role": "guide_thickness", "dx": 5.0, "dy": -4.0})
            expected_shifts[k] = (5.0, -4.0)
        elif txt == "4-<>":
            assert dimension_axis(dim) == "radial"
            offsets.append({"dim_key": k, "handle": h, "role": "relief_diameter", "dx": -4.0, "dy": 12.0})
            expected_shifts[k] = (-4.0, 12.0)
        elif txt == "R27.03":
            assert dimension_axis(dim) == "radial"
            offsets.append({"dim_key": k, "handle": h, "role": "R_form", "dx": 6.0, "dy": 4.0})
            expected_shifts[k] = (6.0, 4.0)
        elif txt == "R80.00" and not picked_r80:
            assert dimension_axis(dim) == "radial"
            offsets.append({"dim_key": k, "handle": h, "role": None, "dx": -10.0, "dy": -3.0})
            expected_shifts[k] = (-10.0, -3.0)
            picked_r80 = True
    assert len(offsets) == 5

    # Rebuild cleanly through build_dxf_document(..., dimension_offsets=offsets).
    shifted_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=offsets,
    )
    _assert_locked_defpoints_unchanged(before_defpoints, shifted_doc)
    shifted_keys = compute_dimension_keys(shifted_doc)
    assert set(shifted_keys.values()) == set(keys.values())

    by_key = {shifted_keys[str(d.dxf.handle)]: d for d in shifted_doc.modelspace().query("DIMENSION") if str(d.dxf.handle) in shifted_keys}
    for k, (exp_dx, exp_dy) in expected_shifts.items():
        b0 = before_bounds[k]
        b1 = dimension_text_bounds_cad(shifted_doc, by_key[k])
        assert b1 is not None
        actual_dx = (b1[0] + b1[2] - b0[0] - b0[2]) / 2.0
        actual_dy = (b1[1] + b1[3] - b0[1] - b0[3]) / 2.0
        dim_obj = by_key[k]
        txt = str(dim_obj.dxf.get("text", ""))
        if dimension_axis(dim_obj) == "radial" and txt in {"R27.03", "R80.00"}:
            _assert_valid_aligned_radial_block(shifted_doc, dim_obj)
            # Text moves cleanly along the dragged radial direction (concave projection).
            assert hypot(actual_dx, actual_dy) > 0.5
        else:
            assert actual_dx == pytest.approx(exp_dx, abs=0.01)
            assert actual_dy == pytest.approx(exp_dy, abs=0.01)
            if dimension_axis(dim_obj) == "radial":
                _assert_valid_radial_dogleg_block(
                    shifted_doc,
                    dim_obj,
                    expect_radial_ray=False,
                )

    audit = build_dimension_definition_point_audit_from_doc(shifted_doc, profile, machine)
    assert audit["release_allowed"] is True
    assert audit["dimension_text_overlaps"] == []
    assert audit["text_measurement_mismatches"] == []
    assert all(entry["point_error"] <= 0.01 for entry in audit["dimensions"])

    inspection = inspect_release_doc(profile, machine, shifted_doc)
    assert inspection["release_allowed"] is True


def test_linear_27_perpendicular_and_shift_parallel_drag_preserve_qcad_geometry() -> None:
    machine = load_machine_config("triple_single_down_up")
    _, _, profile, _ = build_single_guide_profile_from_input(_single_tile_design(), machine)
    base_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
    )
    keys = compute_dimension_keys(base_doc)
    base_27 = next(d for d in base_doc.modelspace().query("DIMENSION") if str(d.dxf.get("text", "")) == "27.00")
    key_27 = keys[str(base_27.dxf.handle)]
    orig_defpoint_x = float(base_27.dxf.defpoint.x)
    orig_p2 = (float(base_27.dxf.defpoint2.x), float(base_27.dxf.defpoint2.y))
    orig_p3 = (float(base_27.dxf.defpoint3.x), float(base_27.dxf.defpoint3.y))
    ext_min_y, ext_max_y = sorted((orig_p2[1], orig_p3[1]))
    base_block = base_doc.blocks[base_27.dxf.geometry]
    base_solids = [_solid_arrow_tip_and_base(e) for e in base_block if e.dxftype() == "SOLID"]
    assert len(base_solids) == 2
    base_bounds = dimension_text_bounds_cad(base_doc, base_27)
    assert base_bounds is not None

    # 1. Pure perpendicular drag (dx = -6.0, dy = 0.0): zero style change, zero spurious tail, 0.0000 mm error.
    perp_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=[{"dim_key": key_27, "dx": -6.0, "dy": 0.0}],
    )
    perp_27 = next(d for d in perp_doc.modelspace().query("DIMENSION") if str(d.dxf.get("text", "")) == "27.00")
    assert (int(perp_27.dxf.dimtype) & 128) == 0
    assert float(perp_27.dxf.defpoint.x) == pytest.approx(orig_defpoint_x - 6.0, abs=1e-6)
    assert (float(perp_27.dxf.defpoint2.x), float(perp_27.dxf.defpoint2.y)) == pytest.approx(orig_p2, abs=1e-6)
    assert (float(perp_27.dxf.defpoint3.x), float(perp_27.dxf.defpoint3.y)) == pytest.approx(orig_p3, abs=1e-6)

    perp_block = perp_doc.blocks[perp_27.dxf.geometry]
    perp_solids = [_solid_arrow_tip_and_base(e) for e in perp_block if e.dxftype() == "SOLID"]
    assert len(perp_solids) == len(base_solids) == 2
    for (_, _, b_len, b_hw), (_, _, p_len, p_hw) in zip(base_solids, perp_solids):
        assert p_len == pytest.approx(b_len, abs=1e-6)
        assert p_hw == pytest.approx(b_hw, abs=1e-6)

    new_dim_x = orig_defpoint_x - 6.0
    ext_lines = []
    dim_lines = []
    for e in perp_block:
        if e.dxftype() != "LINE":
            continue
        sy, ey = float(e.dxf.start.y), float(e.dxf.end.y)
        sx, ex = float(e.dxf.start.x), float(e.dxf.end.x)
        if abs(sy - ey) < 1e-3:
            ext_lines.append((sx, ex, sy))
        elif abs(sx - new_dim_x) < 1e-3 and abs(ex - new_dim_x) < 1e-3:
            dim_lines.append(sorted((sy, ey)))
    assert len(ext_lines) == 2
    for sx, ex, _ in ext_lines:
        assert max(sx, ex) == pytest.approx(orig_p2[0], abs=1e-6)
        assert min(sx, ex) == pytest.approx(new_dim_x - 2.0, abs=1e-6)
    # Exactly one inner dimension line, ZERO top/bottom tails added!
    assert len(dim_lines) == 1
    assert dim_lines[0][0] >= ext_min_y - 1e-3 and dim_lines[0][1] <= ext_max_y + 1e-3

    perp_bounds = dimension_text_bounds_cad(perp_doc, perp_27)
    assert perp_bounds is not None
    assert (perp_bounds[0] + perp_bounds[2] - base_bounds[0] - base_bounds[2]) / 2.0 == pytest.approx(-6.0, abs=0.01)
    assert (perp_bounds[1] + perp_bounds[3] - base_bounds[1] - base_bounds[3]) / 2.0 == pytest.approx(0.0, abs=0.01)

    perp_audit = build_dimension_definition_point_audit_from_doc(perp_doc, profile, machine)
    assert perp_audit["release_allowed"] is True
    entry_27 = next(e for e in perp_audit["dimensions"] if e["dimension_handle"] == str(perp_27.dxf.handle))
    assert entry_27["point_error"] == 0.0

    # 2. Shift-style parallel dy staying INSIDE [ext_min, ext_max]: text moves smoothly, STILL zero tail!
    inside_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=[{"dim_key": key_27, "dx": -6.0, "dy": -4.0}],
    )
    inside_27 = next(d for d in inside_doc.modelspace().query("DIMENSION") if str(d.dxf.get("text", "")) == "27.00")
    inside_bounds = dimension_text_bounds_cad(inside_doc, inside_27)
    assert inside_bounds is not None
    assert (inside_bounds[0] + inside_bounds[2] - base_bounds[0] - base_bounds[2]) / 2.0 == pytest.approx(-6.0, abs=0.01)
    assert (inside_bounds[1] + inside_bounds[3] - base_bounds[1] - base_bounds[3]) / 2.0 == pytest.approx(-4.0, abs=0.01)
    inside_dim_lines = [
        sorted((float(e.dxf.start.y), float(e.dxf.end.y)))
        for e in inside_doc.blocks[inside_27.dxf.geometry]
        if e.dxftype() == "LINE"
        and abs(float(e.dxf.start.x) - new_dim_x) < 1e-3
        and abs(float(e.dxf.end.x) - new_dim_x) < 1e-3
    ]
    assert len(inside_dim_lines) == 1
    assert inside_dim_lines[0][0] >= ext_min_y - 1e-3 and inside_dim_lines[0][1] <= ext_max_y + 1e-3

    # 3. Shift-style parallel dy leaving [ext_min, ext_max] downward: tail appears ONLY on the bottom!
    outside_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=[{"dim_key": key_27, "dx": -6.0, "dy": -20.0}],
    )
    outside_27 = next(d for d in outside_doc.modelspace().query("DIMENSION") if str(d.dxf.get("text", "")) == "27.00")
    outside_bounds = dimension_text_bounds_cad(outside_doc, outside_27)
    assert outside_bounds is not None
    assert (outside_bounds[1] + outside_bounds[3] - base_bounds[1] - base_bounds[3]) / 2.0 == pytest.approx(-20.0, abs=0.01)
    outside_dim_lines = [
        sorted((float(e.dxf.start.y), float(e.dxf.end.y)))
        for e in outside_doc.blocks[outside_27.dxf.geometry]
        if e.dxftype() == "LINE"
        and abs(float(e.dxf.start.x) - new_dim_x) < 1e-3
        and abs(float(e.dxf.end.x) - new_dim_x) < 1e-3
    ]
    assert any(seg[0] < outside_bounds[1] and seg[1] == pytest.approx(ext_min_y, abs=1e-3) for seg in outside_dim_lines)
    assert not any(seg[1] > ext_max_y + 1e-3 for seg in outside_dim_lines)
    assert build_dimension_definition_point_audit_from_doc(outside_doc, profile, machine)["release_allowed"] is True

    # 4. Crossing opposite side of defpoints flips extension gap & overshoot cleanly.
    synth = ezdxf.new("R2010")
    msp = synth.modelspace()
    dim_ov = msp.add_linear_dim(
        base=(20.0, -6.0),
        p1=(0.0, 0.0),
        p2=(40.0, 0.0),
        angle=0.0,
        override={"dimexo": 0.3, "dimexe": 0.8},
    )
    dim_ov.render()
    sdim = dim_ov.dimension
    skeys = compute_dimension_keys(synth)
    apply_custom_dimension_offsets(synth, [{"dim_key": skeys[str(sdim.dxf.handle)], "dx": 0.0, "dy": 16.0}])
    assert float(sdim.dxf.defpoint.y) == pytest.approx(10.0, abs=1e-6)
    assert (float(sdim.dxf.defpoint2.x), float(sdim.dxf.defpoint2.y)) == pytest.approx((0.0, 0.0), abs=1e-6)
    assert (float(sdim.dxf.defpoint3.x), float(sdim.dxf.defpoint3.y)) == pytest.approx((40.0, 0.0), abs=1e-6)
    flipped_exts = [
        sorted((float(e.dxf.start.y), float(e.dxf.end.y)))
        for e in synth.blocks[sdim.dxf.geometry]
        if e.dxftype() == "LINE" and abs(float(e.dxf.start.x) - float(e.dxf.end.x)) < 1e-3
    ]
    assert len(flipped_exts) == 2
    for low_y, high_y in flipped_exts:
        assert low_y == pytest.approx(0.3, abs=1e-3)
        assert high_y == pytest.approx(10.8, abs=1e-3)


@pytest.mark.parametrize(
    ("label", "dx", "dy"),
    [
        ("bottom_left", -5.0, -24.0),
        ("top_right", 58.0, 14.0),
    ],
)
def test_diameter_4_phi_1_dogleg_rebuild_both_quadrants(label: str, dx: float, dy: float) -> None:
    machine = load_machine_config("triple_single_down_up")
    _, _, profile, _ = build_single_guide_profile_from_input(_single_tile_design(), machine)
    base_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
    )
    keys = compute_dimension_keys(base_doc)
    before = _snapshot_locked_defpoints(base_doc)
    diam_base = next(d for d in base_doc.modelspace().query("DIMENSION") if str(d.dxf.get("text", "")) == "4-<>")
    diam_key = keys[str(diam_base.dxf.handle)]

    moved_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=[{"dim_key": diam_key, "dx": dx, "dy": dy}],
    )
    _assert_locked_defpoints_unchanged(before, moved_doc)
    diam_moved = next(d for d in moved_doc.modelspace().query("DIMENSION") if str(d.dxf.get("text", "")) == "4-<>")
    _assert_valid_radial_dogleg_block(moved_doc, diam_moved)

    audit = build_dimension_definition_point_audit_from_doc(moved_doc, profile, machine)
    assert audit["release_allowed"] is True, f"{label}: {audit}"
    entry = next(e for e in audit["dimensions"] if e["dimension_handle"] == str(diam_moved.dxf.handle))
    assert entry["point_error"] <= 0.01


def test_drawing_scene_exposes_radial_and_diameter_metadata_in_svg_coords() -> None:
    single = load_machine_config("triple_single_down_up")
    _, _, s_profile, _ = build_single_guide_profile_from_input(_single_tile_design(), single)
    s_doc = build_dxf_document(
        s_profile, output_mode="release", machine_id=single.machine_id, machine_config_override=single
    )
    s_scene = scene_from_document(s_doc, single, source="release_dxf")
    _assert_no_none_values(s_scene)
    s_dims = _scene_dim_index(s_scene)

    diam_prim = next(p for p in s_dims.values() if p.get("display_text") == "4-∅1.00")
    assert diam_prim["dim_axis"] == "radial"
    assert diam_prim["is_diameter"] is True
    assert set(diam_prim["radial_center"]) == {"x", "y"}
    assert set(diam_prim["radial_target"]) == {"x", "y"}
    assert set(diam_prim["radial_opposite"]) == {"x", "y"}
    assert diam_prim["text_height"] == pytest.approx(3.5, abs=1e-4)
    assert diam_prim["radial_center"]["x"] == pytest.approx(
        (diam_prim["radial_target"]["x"] + diam_prim["radial_opposite"]["x"]) / 2.0, abs=1e-3
    )
    assert diam_prim["radial_center"]["y"] == pytest.approx(
        (diam_prim["radial_target"]["y"] + diam_prim["radial_opposite"]["y"]) / 2.0, abs=1e-3
    )
    assert hypot(
        diam_prim["radial_target"]["x"] - diam_prim["radial_opposite"]["x"],
        diam_prim["radial_target"]["y"] - diam_prim["radial_opposite"]["y"],
    ) == pytest.approx(1.0, abs=1e-3)

    r80_prim = next(p for p in s_dims.values() if p.get("display_text") == "R80.00")
    assert r80_prim["dim_axis"] == "radial"
    assert r80_prim["is_diameter"] is False
    assert "radial_opposite" not in r80_prim
    assert r80_prim["text_height"] > 0.0
    assert hypot(
        r80_prim["radial_target"]["x"] - r80_prim["radial_center"]["x"],
        r80_prim["radial_target"]["y"] - r80_prim["radial_center"]["y"],
    ) == pytest.approx(80.0, abs=1e-2)

    linear_prim = next(p for p in s_dims.values() if p.get("display_text") == "27.00")
    assert linear_prim["dim_axis"] == "x"
    assert "is_diameter" not in linear_prim
    assert "radial_center" not in linear_prim
    assert "radial_target" not in linear_prim
    assert "radial_opposite" not in linear_prim


def test_bed_618_2_r050_and_dual_guide_r30_r80_offsets_pass_full_audit() -> None:
    # 1. bed_618 rectangular: verify 2-R0.50 (AutoCAD SOLID base-anchored leader) + 4-Ø1.00.
    bed = load_machine_config("bed_618")
    _, _, bed_profile, _ = build_single_guide_profile_from_input(
        {
            "machine_type": "bed_618",
            "guide_rail_type": bed.guide_type,
            "wheel_sequence": list(bed.wheel_positions),
            "first_wheel_side": "upper",
            "template_coordinate_system": bed.template_coordinate_system,
            "finished_spec": "R9.6*8.6*42.6*2.1",
            "pre_grinding_spec": "42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
        bed,
    )
    bed_base = build_dxf_document(
        bed_profile, output_mode="release", machine_id=bed.machine_id, machine_config_override=bed
    )
    bed_keys = compute_dimension_keys(bed_base)
    bed_before = _snapshot_locked_defpoints(bed_base)
    bed_offsets = []
    bed_bounds = {}
    for d in bed_base.modelspace().query("DIMENSION"):
        h = str(d.dxf.handle)
        k = bed_keys[h]
        txt = str(d.dxf.get("text", ""))
        if txt == "2-<>":
            bed_bounds[k] = dimension_text_bounds_cad(bed_base, d)
            bed_offsets.append({"dim_key": k, "handle": h, "role": "relief_radius", "dx": 5.0, "dy": 4.0})
        elif txt == "4-<>":
            bed_bounds[k] = dimension_text_bounds_cad(bed_base, d)
            bed_offsets.append({"dim_key": k, "handle": h, "role": "relief_diameter", "dx": -3.0, "dy": 4.0})
    assert len(bed_offsets) == 2

    bed_shifted = build_dxf_document(
        bed_profile,
        output_mode="release",
        machine_id=bed.machine_id,
        machine_config_override=bed,
        dimension_offsets=bed_offsets,
    )
    _assert_locked_defpoints_unchanged(bed_before, bed_shifted)
    bed_shifted_keys = compute_dimension_keys(bed_shifted)
    bed_by_key = {bed_shifted_keys[str(d.dxf.handle)]: d for d in bed_shifted.modelspace().query("DIMENSION") if str(d.dxf.handle) in bed_shifted_keys}
    for off in bed_offsets:
        _assert_valid_radial_dogleg_block(bed_shifted, bed_by_key[off["dim_key"]])
    bed_audit = build_dimension_definition_point_audit_from_doc(bed_shifted, bed_profile, bed)
    assert bed_audit["release_allowed"] is True
    assert all(e["point_error"] <= 0.01 for e in bed_audit["dimensions"])
    assert inspect_release_doc(bed_profile, bed, bed_shifted)["release_allowed"] is True

    # 2. Dual guide triple_double_down_up_up: R30.00, 4-R0.50, R80.00, section_center_opening, guide_thickness.
    dual = load_machine_config("triple_double_down_up_up")
    _, _, dual_profile, _ = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R30*R28*17.4*23.5*3.95",
            "pre_grinding_spec": "23.5*17.4(+0/-0.02)*3.95(+0.02/-0.02)",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "block",
            "relief": "4-1",
        },
        dual,
    )
    engine = DualGuideTemplateEngine(dual)
    dual_base = engine.build_dxf_document(dual_profile, output_mode="release")
    dual_keys = compute_dimension_keys(dual_base)
    dual_before = _snapshot_locked_defpoints(dual_base)

    dual_offsets = []
    seen_texts: set[str] = set()
    for d in dual_base.modelspace().query("DIMENSION"):
        h = str(d.dxf.handle)
        k = dual_keys[h]
        txt = str(d.dxf.get("text", ""))
        if txt in seen_texts:
            continue
        if txt == "R30.00":
            dual_offsets.append({"dim_key": k, "handle": h, "role": "R_form", "dx": -4.0, "dy": -5.0})
            seen_texts.add(txt)
        elif txt == "4-R0.50":
            dual_offsets.append({"dim_key": k, "handle": h, "role": None, "dx": 5.0, "dy": 4.0})
            seen_texts.add(txt)
        elif txt == "R80.00":
            dual_offsets.append({"dim_key": k, "handle": h, "role": None, "dx": -4.0, "dy": 3.0})
            seen_texts.add(txt)
        elif txt == "2.00":
            dual_offsets.append({"dim_key": k, "handle": h, "role": "section_center_opening", "dx": -14.0, "dy": 4.0})
            seen_texts.add(txt)
        elif txt == "4.07":
            dual_offsets.append({"dim_key": k, "handle": h, "role": None, "dx": 4.0, "dy": 3.0})
            seen_texts.add(txt)
    assert len(dual_offsets) == 5

    dual_shifted = engine.build_dxf_document(
        dual_profile,
        output_mode="release",
        dimension_offsets=dual_offsets,
    )
    _assert_locked_defpoints_unchanged(dual_before, dual_shifted)
    dual_shifted_keys = compute_dimension_keys(dual_shifted)
    dual_by_key = {dual_shifted_keys[str(d.dxf.handle)]: d for d in dual_shifted.modelspace().query("DIMENSION") if str(d.dxf.handle) in dual_shifted_keys}
    moved_dual_radial_handles = set()
    for off in dual_offsets:
        dim_obj = dual_by_key[off["dim_key"]]
        if dimension_axis(dim_obj) == "radial":
            moved_dual_radial_handles.add(str(dim_obj.dxf.handle))
            txt_obj = str(dim_obj.dxf.get("text", ""))
            if txt_obj in {"R30.00", "R80.00"}:
                _assert_valid_aligned_radial_block(dual_shifted, dim_obj)
            else:
                _assert_valid_radial_dogleg_block(
                    dual_shifted,
                    dim_obj,
                    expect_radial_ray=False,
                )
    dual_audit = build_dimension_definition_point_audit_from_doc(dual_shifted, dual_profile, dual)
    assert dual_audit["release_allowed"] is True
    assert dual_audit["dimension_text_overlaps"] == []
    assert all(e["point_error"] <= 0.01 for e in dual_audit["dimensions"])
    for entry in dual_audit["dimensions"]:
        if entry["dimension_handle"] in moved_dual_radial_handles and entry["dimension_role"] in {"R_form", "relief"}:
            assert entry["annotation_block_bound"] is True


def test_step2_validate_and_cli_dimension_offsets_json(tmp_path: Path) -> None:
    design = web_api.DesignInput(**_single_tile_design())
    base_val = web_api.validate_design(design, include_scene=True)
    base_dims = _scene_dim_index(base_val["scene"])
    slot_prim = next(p for p in base_dims.values() if p.get("role") == "slot_width")
    slot_key = slot_prim["dim_key"]
    b0 = slot_prim["text_bounds"]

    # Step 2 preview with custom offset: CAD (+5, -4) -> SVG (+5, +4).
    moved_design = web_api.DesignInput(
        **_single_tile_design(),
        dimension_offsets=[
            web_api.DimensionOffsetInput(
                dim_key=slot_key,
                handle=slot_prim["dim_handle"],
                role="slot_width",
                dx=5.0,
                dy=-4.0,
            )
        ],
    )
    moved_val = web_api.validate_design(moved_design, include_scene=True)
    moved_prim = _scene_dim_index(moved_val["scene"])[slot_key]
    b1 = moved_prim["text_bounds"]
    assert (b1["min_x"] + b1["max_x"] - b0["min_x"] - b0["max_x"]) / 2.0 == pytest.approx(5.0, abs=0.02)
    assert (b1["min_y"] + b1["max_y"] - b0["min_y"] - b0["max_y"]) / 2.0 == pytest.approx(4.0, abs=0.02)

    # CLI --dimension-offsets-json flag works end-to-end.
    input_json = tmp_path / "input.json"
    input_json.write_text(json.dumps(_single_tile_design(), ensure_ascii=False), encoding="utf-8")
    offsets_json = tmp_path / "offsets.json"
    offsets_json.write_text(
        json.dumps([{"dim_key": slot_key, "handle": None, "role": "slot_width", "dx": 5.0, "dy": -4.0}]),
        encoding="utf-8",
    )
    out_dir = tmp_path / "cli_out"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.generate_machine",
            "--machine-id",
            "triple_single_down_up",
            "--input-json",
            str(input_json),
            "--dimension-offsets-json",
            str(offsets_json),
            "--output-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    release_dxf = next(
        p for p in (out_dir / "triple_single_down_up" / "dxf").glob("*.dxf") if "调试" not in p.name
    )
    cli_scene = scene_from_dxf(release_dxf, load_machine_config("triple_single_down_up"))
    cli_b = _scene_dim_index(cli_scene)[slot_key]["text_bounds"]
    assert (cli_b["min_x"] + cli_b["max_x"] - b0["min_x"] - b0["max_x"]) / 2.0 == pytest.approx(5.0, abs=0.02)
    assert (cli_b["min_y"] + cli_b["max_y"] - b0["min_y"] - b0["max_y"]) / 2.0 == pytest.approx(4.0, abs=0.02)


def _setup_job_env(tmp_path: Path, monkeypatch, *, storage_mode: str = "full", fake_dwg: bool = False):
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(web_api, "get_storage_mode", lambda *a, **kw: storage_mode)
    monkeypatch.setattr(runtime_paths, "get_storage_mode", lambda *a, **kw: storage_mode)
    worker = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(web_api, "_GENERATION_WORKER", worker)

    if fake_dwg:
        monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: True)

        def _fake_convert(source_dxf: Path, destination_dwg: Path | None = None, *, release_allowed: bool, **kwargs):
            assert release_allowed is True
            dest = (destination_dwg or source_dxf.with_suffix(".dwg")).resolve()
            # Embed source DXF size/hash so tests can prove DWG was truly regenerated.
            src_bytes = source_dxf.read_bytes()
            dest.write_bytes(b"AC1021" + src_bytes[:4096])
            return DwgConversionResult(
                path=dest,
                source_modelspace_entity_count=100,
                dwg_modelspace_entity_count=100,
                release_dxf_version="AC1032",
                conversion_dxf_version="AC1032",
                release_modelspace_entity_count=100,
                autocad_version="2024",
                core_console_path="/mock/AcCoreConsole",
            )

        monkeypatch.setattr(
            web_api,
            "convert_release_dxf_to_autocad_2007_dwg_with_audit",
            _fake_convert,
        )
    else:
        monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: False)
    return worker


@pytest.mark.parametrize("machine_id,design_dict", [
    ("triple_single_down_up", _single_tile_design()),
    ("triple_double_down_up_up", _dual_tile_design()),
])
def test_dimension_layout_endpoint_full_mode_update_collision_422_and_reset(
    tmp_path: Path,
    monkeypatch,
    machine_id: str,
    design_dict: dict[str, object],
) -> None:
    worker = _setup_job_env(tmp_path, monkeypatch, storage_mode="full", fake_dwg=False)
    try:
        job_resp = web_api.create_generation_job(
            web_api.GenerationRequest(design=web_api.DesignInput(**design_dict)),
            LOCAL_ADMIN,
        )
        task_id = job_resp["task_id"]
        worker.submit(lambda: None).result(timeout=60)
        progress = web_api.get_generation_progress(task_id, LOCAL_ADMIN)
        assert progress["status"] == "passed"
        base_scene = progress["scene"]
        base_dims = _scene_dim_index(base_scene)

        # Choose one clean dimension to move safely.
        target_prim = next(
            p for p in base_dims.values() if p.get("display_text", "").startswith(("5.32", "17.43"))
        )
        target_key = target_prim["dim_key"]
        b0 = target_prim["text_bounds"]

        # 1. Valid update via HTTP route (also verifies CSRF allows local Origin).
        payload = json.dumps(
            {
                "dimension_offsets": [
                    {
                        "dim_key": target_key,
                        "handle": target_prim["dim_handle"],
                        "role": target_prim.get("role"),
                        "dx": 5.0,
                        "dy": -4.0,
                    }
                ]
            }
        ).encode("utf-8")
        status, _, raw_body = _call_asgi(
            "POST",
            f"/api/tasks/{task_id}/dimension-layout",
            body=payload,
            headers={
                "content-type": "application/json",
                "origin": "http://127.0.0.1:5173",
            },
        )
        assert status == 200, raw_body.decode("utf-8", errors="replace")
        body = json.loads(raw_body.decode("utf-8"))
        assert body["ok"] is True
        assert body["release_allowed"] is True
        assert body["task_id"] == task_id
        assert body["storage_compacted"] is False
        assert body["audit_summary"]["release_allowed"] is True
        assert body["audit_summary"]["max_point_error_mm"] <= 0.01
        assert len(body["dimension_offsets"]) == 1
        assert body["dimension_offsets"][0]["dx"] == 5.0
        assert body["dimension_offsets"][0]["dy"] == -4.0

        b1 = _scene_dim_index(body["scene"])[target_key]["text_bounds"]
        assert (b1["min_x"] + b1["max_x"] - b0["min_x"] - b0["max_x"]) / 2.0 == pytest.approx(5.0, abs=0.02)
        assert (b1["min_y"] + b1["max_y"] - b0["min_y"] - b0["max_y"]) / 2.0 == pytest.approx(4.0, abs=0.02)

        # input.json & generation_progress.json must reflect the update.
        task_dir = tmp_path / task_id
        saved_input = json.loads((task_dir / "input.json").read_text(encoding="utf-8"))
        assert saved_input["dimension_offsets"] == body["dimension_offsets"]
        updated_progress = web_api.get_generation_progress(task_id, LOCAL_ADMIN)
        assert updated_progress["scene"] == body["scene"]
        assert updated_progress["result"]["dimension_offsets"] == body["dimension_offsets"]

        # 2. Intentional overlap collision must return HTTP 422 in Chinese AND leave EVERY disk file untouched!
        snapshot_before_fail = {
            path.relative_to(task_dir).as_posix(): path.read_bytes()
            for path in sorted(task_dir.rglob("*"))
            if path.is_file()
        }
        # Pick two dimensions in section_1 and drag the first directly onto the second's text center.
        sec1 = next(v for v in body["scene"]["views"] if v["id"] == "section_1")
        sec_dims = list(_scene_dim_index({"views": [sec1]}).values())
        first_dim, second_dim = sec_dims[0], sec_dims[1]
        c1x = (first_dim["text_bounds"]["min_x"] + first_dim["text_bounds"]["max_x"]) / 2.0
        c1y = (first_dim["text_bounds"]["min_y"] + first_dim["text_bounds"]["max_y"]) / 2.0
        c2x = (second_dim["text_bounds"]["min_x"] + second_dim["text_bounds"]["max_x"]) / 2.0
        c2y = (second_dim["text_bounds"]["min_y"] + second_dim["text_bounds"]["max_y"]) / 2.0
        # SVG delta -> CAD delta (dx = svgDx, dy = -svgDy).
        collide_dx = round(c2x - c1x, 2)
        collide_dy = round(-(c2y - c1y), 2)
        collide_payload = json.dumps(
            {
                "dimension_offsets": [
                    {
                        "dim_key": first_dim["dim_key"],
                        "handle": first_dim["dim_handle"],
                        "role": first_dim.get("role"),
                        "dx": collide_dx,
                        "dy": collide_dy,
                    }
                ]
            }
        ).encode("utf-8")
        fail_status, _, fail_raw = _call_asgi(
            "POST",
            f"/api/tasks/{task_id}/dimension-layout",
            body=collide_payload,
            headers={"content-type": "application/json"},
        )
        assert fail_status == 422, fail_raw.decode("utf-8", errors="replace")
        fail_body = json.loads(fail_raw.decode("utf-8"))
        assert "尺寸文字重叠" in fail_body["detail"]

        snapshot_after_fail = {
            path.relative_to(task_dir).as_posix(): path.read_bytes()
            for path in sorted(task_dir.rglob("*"))
            if path.is_file()
        }
        assert snapshot_after_fail == snapshot_before_fail

        # 3. Resetting offsets to [] restores baseline position cleanly.
        reset_status, _, reset_raw = _call_asgi(
            "POST",
            f"/api/tasks/{task_id}/dimension-layout",
            body=json.dumps({"dimension_offsets": []}).encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        assert reset_status == 200
        reset_body = json.loads(reset_raw.decode("utf-8"))
        assert reset_body["dimension_offsets"] == []
        b_reset = _scene_dim_index(reset_body["scene"])[target_key]["text_bounds"]
        assert b_reset == pytest.approx(b0, abs=0.02)

        # 4. Cross-origin CSRF must be blocked (403).
        csrf_status, _, _ = _call_asgi(
            "POST",
            f"/api/tasks/{task_id}/dimension-layout",
            body=json.dumps({"dimension_offsets": []}).encode("utf-8"),
            headers={
                "content-type": "application/json",
                "origin": "https://evil.example",
            },
        )
        assert csrf_status == 403
    finally:
        worker.shutdown(wait=True)


def test_dimension_layout_endpoint_works_in_compact_mode_after_dxf_compacted_away(
    tmp_path: Path,
    monkeypatch,
) -> None:
    worker = _setup_job_env(tmp_path, monkeypatch, storage_mode="compact", fake_dwg=True)
    try:
        job_resp = web_api.create_generation_job(
            web_api.GenerationRequest(design=web_api.DesignInput(**_single_tile_design())),
            LOCAL_ADMIN,
        )
        task_id = job_resp["task_id"]
        worker.submit(lambda: None).result(timeout=60)
        progress = web_api.get_generation_progress(task_id, LOCAL_ADMIN)
        assert progress["status"] == "passed"
        assert progress["result"]["storage_compacted"] is True
        assert "release_dwg" in progress["result"]["files"]
        assert "release_dxf" not in progress["result"]["files"]

        task_dir = tmp_path / task_id
        # Prove NO .dxf files remain on disk before calling dimension-layout!
        assert list(task_dir.rglob("*.dxf")) == []
        dwg_files = list(task_dir.rglob("*.dwg"))
        assert len(dwg_files) == 1
        old_dwg_bytes = dwg_files[0].read_bytes()

        base_dims = _scene_dim_index(progress["scene"])
        slot_prim = next(p for p in base_dims.values() if p.get("role") == "slot_width")
        slot_key = slot_prim["dim_key"]
        b0 = slot_prim["text_bounds"]

        # Re-layout directly from input.json despite release.dxf having been compacted away!
        status, _, raw_body = _call_asgi(
            "POST",
            f"/api/tasks/{task_id}/dimension-layout",
            body=json.dumps(
                {
                    "dimension_offsets": [
                        {
                            "dim_key": slot_key,
                            "handle": slot_prim["dim_handle"],
                            "role": "slot_width",
                            "dx": 6.0,
                            "dy": -5.0,
                        }
                    ]
                }
            ).encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        assert status == 200, raw_body.decode("utf-8", errors="replace")
        body = json.loads(raw_body.decode("utf-8"))
        assert body["ok"] is True
        assert body["release_allowed"] is True
        assert body["storage_compacted"] is True
        assert "release_dwg" in body["files"]
        assert "release_dxf" not in body["files"]
        assert "debug_dxf" not in body["files"]
        assert body["dwg_export"]["generated"] is True

        # Re-compaction must have cleaned up temporary DXFs again while replacing DWG!
        assert list(task_dir.rglob("*.dxf")) == []
        new_dwg_files = list(task_dir.rglob("*.dwg"))
        assert len(new_dwg_files) == 1
        assert new_dwg_files[0].stat().st_size > 0
        # Scene must show exact shifted text_bounds and audit_ok=True.
        moved_prim = _scene_dim_index(body["scene"])[slot_key]
        assert moved_prim["audit_ok"] is True
        b1 = moved_prim["text_bounds"]
        assert (b1["min_x"] + b1["max_x"] - b0["min_x"] - b0["max_x"]) / 2.0 == pytest.approx(6.0, abs=0.02)
        assert (b1["min_y"] + b1["max_y"] - b0["min_y"] - b0["max_y"]) / 2.0 == pytest.approx(5.0, abs=0.02)

        # Progress and task detail stay synchronized after compaction.
        refreshed_progress = web_api.get_generation_progress(task_id, LOCAL_ADMIN)
        assert refreshed_progress["result"]["storage_compacted"] is True
        assert refreshed_progress["scene"] == body["scene"]
        task_detail = web_api.get_task(task_id, LOCAL_ADMIN)
        assert task_detail["storage_compacted"] is True
        assert task_detail["input"]["dimension_offsets"] == body["dimension_offsets"]
        assert old_dwg_bytes.startswith(b"AC1021")
    finally:
        worker.shutdown(wait=True)


def test_half_step_radius_key_survives_two_layout_saves(tmp_path: Path, monkeypatch) -> None:
    design = {**_single_tile_design(), "finished_spec": "R27.035*R23.53*5.24*40*3.5"}
    with _setup_job_env(tmp_path, monkeypatch) as worker:
        job = web_api.create_generation_job(
            web_api.GenerationRequest(design=web_api.DesignInput(**design)), LOCAL_ADMIN,
        )
        task_id = job["task_id"]
        worker.submit(lambda: None).result(timeout=60)
        progress = web_api.get_generation_progress(task_id, LOCAL_ADMIN)
        assert progress["status"] == "passed"
        dims = _scene_dim_index(progress["scene"])
        key = next(k for k in dims if k.startswith("R_form:radial:"))
        assert key.split(":")[2] == "27.04"
        original_layout = dims[key]["radial_layout"]
        for dx in (1.0, 3.0):
            offset = {"dim_key": key, "dx": dx, "dy": 0.0}
            status, _, raw = _call_asgi(
                "POST",
                f"/api/tasks/{task_id}/dimension-layout",
                body=json.dumps({"dimension_offsets": [offset]}).encode(),
                headers={"content-type": "application/json"},
            )
            assert status == 200, raw
            body = json.loads(raw)
            updated = _scene_dim_index(body["scene"])
            assert updated[key]["radial_layout"] == original_layout
            assert updated[key]["text_bounds"] != dims[key]["text_bounds"]
            assert body["dimension_offsets"][0]["dim_key"] == key
            dims = updated


def test_dimension_layout_endpoint_404_and_409_guards(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    status_404, _, _ = _call_asgi(
        "POST",
        "/api/tasks/deadbeef1234/dimension-layout",
        body=json.dumps({"dimension_offsets": []}).encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    assert status_404 == 404

    # Create a running task fixture -> must reject with HTTP 409.
    task_id = "aabbccddeeff"
    task_dir = tmp_path / task_id
    task_dir.mkdir(parents=True)
    (task_dir / "input.json").write_text(
        json.dumps(_single_tile_design(), ensure_ascii=False), encoding="utf-8"
    )
    WebTaskRepository(tmp_path).initialize(task_dir, task_id=task_id, created_by="local-admin")
    status_409, _, raw_409 = _call_asgi(
        "POST",
        f"/api/tasks/{task_id}/dimension-layout",
        body=json.dumps({"dimension_offsets": []}).encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    assert status_409 == 409
    assert "生成中" in json.loads(raw_409.decode("utf-8"))["detail"]


def test_step2_offsets_flow_through_job_and_step3_re_layout_without_drift(
    tmp_path: Path,
    monkeypatch,
) -> None:
    worker = _setup_job_env(tmp_path, monkeypatch, storage_mode="full", fake_dwg=False)
    try:
        base_val = web_api.validate_design(
            web_api.DesignInput(**_single_tile_design()), include_scene=True
        )
        slot_prim = next(
            p for p in _scene_dim_index(base_val["scene"]).values() if p.get("role") == "slot_width"
        )
        slot_key = slot_prim["dim_key"]
        b0 = slot_prim["text_bounds"]

        # Step 2 -> Step 3 generation carrying initial dimension_offsets.
        initial_offsets = [
            web_api.DimensionOffsetInput(
                dim_key=slot_key,
                handle=slot_prim["dim_handle"],
                role="slot_width",
                dx=5.0,
                dy=-4.0,
            )
        ]
        job_resp = web_api.create_generation_job(
            web_api.GenerationRequest(
                design=web_api.DesignInput(
                    **_single_tile_design(),
                    dimension_offsets=initial_offsets,
                )
            ),
            LOCAL_ADMIN,
        )
        task_id = job_resp["task_id"]
        worker.submit(lambda: None).result(timeout=60)
        progress = web_api.get_generation_progress(task_id, LOCAL_ADMIN)
        assert progress["status"] == "passed"
        assert progress["result"]["dimension_offsets"] == [
            {
                "dim_key": slot_key,
                "handle": slot_prim["dim_handle"],
                "role": "slot_width",
                "dx": 5.0,
                "dy": -4.0,
            }
        ]
        b1 = _scene_dim_index(progress["scene"])[slot_key]["text_bounds"]
        assert (b1["min_x"] + b1["max_x"] - b0["min_x"] - b0["max_x"]) / 2.0 == pytest.approx(5.0, abs=0.02)
        assert (b1["min_y"] + b1["max_y"] - b0["min_y"] - b0["max_y"]) / 2.0 == pytest.approx(4.0, abs=0.02)

        # Step 3 further adjustment to total (8, -2): must be absolute from baseline (NO double-offset drift!).
        status, _, raw_body = _call_asgi(
            "POST",
            f"/api/tasks/{task_id}/dimension-layout",
            body=json.dumps(
                {
                    "dimension_offsets": [
                        {
                            "dim_key": slot_key,
                            "handle": slot_prim["dim_handle"],
                            "role": "slot_width",
                            "dx": 8.0,
                            "dy": -2.0,
                        }
                    ]
                }
            ).encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        assert status == 200, raw_body.decode("utf-8", errors="replace")
        body = json.loads(raw_body.decode("utf-8"))
        b2 = _scene_dim_index(body["scene"])[slot_key]["text_bounds"]
        assert (b2["min_x"] + b2["max_x"] - b0["min_x"] - b0["max_x"]) / 2.0 == pytest.approx(8.0, abs=0.02)
        assert (b2["min_y"] + b2["max_y"] - b0["min_y"] - b0["max_y"]) / 2.0 == pytest.approx(2.0, abs=0.02)
    finally:
        worker.shutdown(wait=True)


def test_real_autocad_2024_dwg_conversion_and_reopen_audit_on_offset_dxf(
    tmp_path: Path,
) -> None:
    core_console = find_autocad_core_console()
    if core_console is None:
        pytest.skip("AutoCAD Core Console is not installed on this host.")

    # 1. Single-guide offset DXF -> AutoCAD 2007 DWG + reopen audit
    machine = load_machine_config("triple_single_down_up")
    _, _, profile, _ = build_single_guide_profile_from_input(_single_tile_design(), machine)
    base_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
    )
    keys = compute_dimension_keys(base_doc)
    offsets = []
    picked_r80 = False
    for dim in base_doc.modelspace().query("DIMENSION"):
        h = str(dim.dxf.handle)
        k = keys[h]
        txt = str(dim.dxf.get("text", ""))
        if txt == "27.00":
            offsets.append({"dim_key": k, "handle": h, "role": "fixed_section_height", "dx": -6.0, "dy": 0.0})
        elif txt == "5.32±0.01":
            offsets.append({"dim_key": k, "handle": h, "role": "slot_width", "dx": 4.0, "dy": -3.0})
        elif txt == "3.77":
            offsets.append({"dim_key": k, "handle": h, "role": "guide_thickness", "dx": 5.0, "dy": -4.0})
        elif txt == "4-<>":
            offsets.append({"dim_key": k, "handle": h, "role": "relief_diameter", "dx": -4.0, "dy": 12.0})
        elif txt == "R27.03":
            offsets.append({"dim_key": k, "handle": h, "role": "R_form", "dx": 6.0, "dy": 4.0})
        elif txt == "R80.00" and not picked_r80:
            offsets.append({"dim_key": k, "handle": h, "role": None, "dx": -10.0, "dy": -3.0})
            picked_r80 = True

    offset_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=offsets,
    )
    audit = build_dimension_definition_point_audit_from_doc(offset_doc, profile, machine)
    assert audit["release_allowed"] is True
    assert inspect_release_doc(profile, machine, offset_doc)["release_allowed"] is True

    dxf_path = tmp_path / "offset_release.dxf"
    offset_doc.saveas(dxf_path)
    result = convert_release_dxf_to_autocad_2007_dwg_with_audit(
        dxf_path,
        release_allowed=True,
        executable=core_console,
    )
    assert result.path.is_file()
    assert result.path.stat().st_size > 0
    assert dwg_version(result.path) == AUTOCAD_2007_DWG_VERSION
    assert result.source_modelspace_entity_count == result.dwg_modelspace_entity_count
    assert result.dwg_modelspace_entity_count > 0

    # 2. Dual-guide offset DXF -> AutoCAD 2007 DWG + reopen audit
    dual_machine = load_machine_config("triple_double_down_up_up")
    _, _, dual_profile, _ = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R30*R28*17.4*23.5*3.95",
            "pre_grinding_spec": "23.5*17.4(+0/-0.02)*3.95(+0.02/-0.02)",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "block",
            "relief": "4-1",
        },
        dual_machine,
    )
    engine = DualGuideTemplateEngine(dual_machine)
    dual_base = engine.build_dxf_document(dual_profile, output_mode="release")
    dual_keys = compute_dimension_keys(dual_base)
    dual_offsets = []
    seen: set[str] = set()
    for dim in dual_base.modelspace().query("DIMENSION"):
        h = str(dim.dxf.handle)
        k = dual_keys[h]
        txt = str(dim.dxf.get("text", ""))
        if txt in seen:
            continue
        if txt == "R30.00":
            dual_offsets.append({"dim_key": k, "handle": h, "role": "R_form", "dx": -4.0, "dy": -5.0})
            seen.add(txt)
        elif txt == "4-R0.50":
            dual_offsets.append({"dim_key": k, "handle": h, "role": None, "dx": 5.0, "dy": 4.0})
            seen.add(txt)
        elif txt == "R80.00":
            dual_offsets.append({"dim_key": k, "handle": h, "role": None, "dx": -4.0, "dy": 3.0})
            seen.add(txt)
        elif txt == "2.00":
            dual_offsets.append({"dim_key": k, "handle": h, "role": "section_center_opening", "dx": -14.0, "dy": 4.0})
            seen.add(txt)
    dual_offset_doc = engine.build_dxf_document(
        dual_profile, output_mode="release", dimension_offsets=dual_offsets
    )
    dual_audit = build_dimension_definition_point_audit_from_doc(
        dual_offset_doc, dual_profile, dual_machine
    )
    assert dual_audit["release_allowed"] is True
    dual_dxf = tmp_path / "dual_offset_release.dxf"
    dual_offset_doc.saveas(dual_dxf)
    dual_res = convert_release_dxf_to_autocad_2007_dwg_with_audit(
        dual_dxf,
        release_allowed=True,
        executable=core_console,
    )
    assert dual_res.path.is_file()
    assert dwg_version(dual_res.path) == AUTOCAD_2007_DWG_VERSION
    assert dual_res.source_modelspace_entity_count == dual_res.dwg_modelspace_entity_count
    assert dual_res.dwg_modelspace_entity_count > 0
