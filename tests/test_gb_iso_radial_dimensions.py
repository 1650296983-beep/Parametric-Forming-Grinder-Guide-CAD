"""Comprehensive tests for Wave 2: GB/T 4458.4 + ISO 129-1 aligned concave radial
dimensions, AutoCAD native ``ACAD_DSTYLE_DIMRADIAL_EXTENSION``, concentric arc
extensions, P1 #16 ``base_text_position`` drag invariance, and strict audit gates.
"""

from __future__ import annotations

from math import atan2, cos, degrees, hypot, radians, sin
from pathlib import Path
import subprocess

import ezdxf
import pytest

from src.dimension_arrow_audit import build_dimension_arrow_audit
from src.dimension_layout import (
    apply_custom_dimension_offsets,
    compute_dimension_keys,
    dimension_text_bounds_cad,
    get_dimension_base_text_cad,
)
from src.dimension_roles import SECTION_R_FORM, WHEEL_RADIUS, get_dimension_role
from src.dimension_writer import (
    DIMRADIAL_EXTENSION_APPID,
    build_aligned_radial_block,
    find_matching_physical_arcs,
    is_angle_inside_ccw_arc,
    read_radial_extension_xdata,
)
from src.drawing_scene import preview_scene, scene_from_document, scene_from_dxf
from src.dual_guide_engine import DualGuideTemplateEngine
from src.dual_guide_release_audit import build_dimension_definition_point_audit_from_doc
from src.dwg_converter import (
    AUTOCAD_2007_DWG_VERSION,
    dwg_version,
    find_autocad_core_console,
)
from src.dxf_writer import build_dxf_document
from src.guide_design_input import build_single_guide_profile_from_input
from src.inspection import inspect_release_doc
from src.machine_config import load_machine_config
from tests.test_dimension_arrow_integrity import (
    DUAL_MACHINES,
    SINGLE_MACHINES,
    SPEC_CASES,
    _build_profile,
    _generate_release_doc,
)


def _double_head_up_up_user_case():
    machine = load_machine_config("double_head_up_up")
    _, _, profile, _ = build_single_guide_profile_from_input(
        {
            "machine_type": "double_head_up_up",
            "guide_rail_type": machine.guide_type,
            "wheel_sequence": list(machine.wheel_positions),
            "first_wheel_side": "upper",
            "template_coordinate_system": machine.template_coordinate_system,
            "finished_spec": "R27.03*R23.53*5.24*40*3.5",
            "pre_grinding_spec": "40(+0.01/-0.01)*5.24(+0.01/-0.01)*3.65(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
        machine,
    )
    return machine, profile


def _assert_no_none_values(obj: object) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            assert value is not None, f"Unexpected None value for key {key!r}"
            _assert_no_none_values(value)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_none_values(item)


def _scene_dim_index(scene: dict) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for view in scene["views"]:
        for prim in view["primitives"]:
            dk = prim.get("dim_key")
            if dk and dk not in index:
                index[dk] = prim
    return index


def _assert_aligned_radial_entity(
    doc,
    dim,
    *,
    expect_extension_arc: bool | None = None,
) -> dict[str, object]:
    assert int(dim.dxf.dimtype) == 164
    assert dim.dxf.dimstyle == "TH_GBDIM"
    ov = dim.override()
    assert int(ov.get("dimtih", 1)) == 0
    assert int(ov.get("dimtoh", 1)) == 0
    assert int(ov.get("dimtad", 0)) == 1
    assert int(ov.get("dimupt", 0)) == 1
    assert float(ov.get("dimcen", 1.0)) == pytest.approx(0.0, abs=1e-6)

    ext_span = read_radial_extension_xdata(dim)
    assert ext_span is not None, "Missing ACAD_DSTYLE_DIMRADIAL_EXTENSION XDATA"

    block = doc.blocks[dim.dxf.geometry]
    lines = [e for e in block if e.dxftype() == "LINE"]
    arcs = [e for e in block if e.dxftype() == "ARC"]
    solids = [e for e in block if e.dxftype() == "SOLID"]
    mtexts = [e for e in block if e.dxftype() == "MTEXT"]
    points = [e for e in block if e.dxftype() == "POINT"]

    # Exactly ONE shortened concave radial LINE (ZERO horizontal dogleg shelf!).
    assert len(lines) == 1
    assert len(solids) == 1
    assert len(mtexts) == 1
    assert len(points) == 2

    if expect_extension_arc is True:
        assert len(arcs) == 1
    elif expect_extension_arc is False:
        assert len(arcs) == 0

    c = (float(dim.dxf.defpoint.x), float(dim.dxf.defpoint.y))
    dp4 = (float(dim.dxf.defpoint4.x), float(dim.dxf.defpoint4.y))
    radius = hypot(dp4[0] - c[0], dp4[1] - c[1])
    u_rad = ((dp4[0] - c[0]) / radius, (dp4[1] - c[1]) / radius)

    # SOLID arrowhead tip locked at dp4, pointing outward (+u_rad).
    solid = solids[0]
    tip = (float(solid.dxf.vtx0.x), float(solid.dxf.vtx0.y))
    b1 = (float(solid.dxf.vtx1.x), float(solid.dxf.vtx1.y))
    b2 = (float(solid.dxf.vtx2.x), float(solid.dxf.vtx2.y))
    base_mid = ((b1[0] + b2[0]) / 2.0, (b1[1] + b2[1]) / 2.0)
    arrow_len = hypot(base_mid[0] - tip[0], base_mid[1] - tip[1])
    base_w = hypot(b2[0] - b1[0], b2[1] - b1[1])
    assert hypot(tip[0] - dp4[0], tip[1] - dp4[1]) < 1e-3
    assert 2.5 <= arrow_len / base_w <= 3.5
    # Outward pointing vector (tip - base_mid) aligned with +u_rad.
    dir_dot = ((tip[0] - base_mid[0]) * u_rad[0] + (tip[1] - base_mid[1]) * u_rad[1]) / arrow_len
    assert dir_dot > 0.999

    # Shortened concave LINE starts at arrow base and stays strictly short of center.
    ln = lines[0]
    ls = (float(ln.dxf.start.x), float(ln.dxf.start.y))
    le = (float(ln.dxf.end.x), float(ln.dxf.end.y))
    assert hypot(ls[0] - base_mid[0], ls[1] - base_mid[1]) < 1e-3
    dist_end_to_center = hypot(le[0] - c[0], le[1] - c[1])
    assert 0.2 < dist_end_to_center < radius - arrow_len
    # LINE runs strictly inward along -u_rad.
    ln_len = hypot(le[0] - ls[0], le[1] - ls[1])
    ln_dot = ((le[0] - ls[0]) * (-u_rad[0]) + (le[1] - ls[1]) * (-u_rad[1])) / ln_len
    assert ln_dot > 0.999

    # Aligned MTEXT in (-90, +90], attachment_point == 5, text_midpoint synced.
    mt = mtexts[0]
    rot = mt.get_rotation()
    assert -90.0 < rot <= 90.0 + 1e-4
    assert int(mt.dxf.attachment_point) == 5
    tm = dim.dxf.text_midpoint
    assert hypot(float(mt.dxf.insert.x) - float(tm.x), float(mt.dxf.insert.y) - float(tm.y)) < 1e-3

    # 2 POINT entities at defpoint and defpoint4.
    pt_coords = [(float(p.dxf.location.x), float(p.dxf.location.y)) for p in points]
    assert any(hypot(px - c[0], py - c[1]) < 1e-3 for px, py in pt_coords)
    assert any(hypot(px - dp4[0], py - dp4[1]) < 1e-3 for px, py in pt_coords)

    return {
        "center": c,
        "dp4": dp4,
        "radius": radius,
        "ext_span": ext_span,
        "extension_arcs": arcs,
        "rotation": rot,
    }


def test_double_head_up_up_r27_03_concentric_extension_and_r80_aligned_radial() -> None:
    machine, profile = _double_head_up_up_user_case()
    doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
    )

    r_form_dims = [
        d for d in doc.modelspace().query("DIMENSION") if get_dimension_role(d) == SECTION_R_FORM
    ]
    r80_dims = [
        d for d in doc.modelspace().query("DIMENSION") if get_dimension_role(d) == WHEEL_RADIUS
    ]
    assert len(r_form_dims) == 1
    assert len(r80_dims) == 2

    # Image 2: R27.03 uses concentric ARC extension + concave radial LINE + SOLID + aligned MTEXT.
    r27 = r_form_dims[0]
    info_r27 = _assert_aligned_radial_entity(doc, r27, expect_extension_arc=True)
    assert info_r27["radius"] == pytest.approx(27.03, abs=1e-4)
    # Synced ACAD_DSTYLE_DIMRADIAL_EXTENSION matches actual rebuilt PARAM_SLOT physical arc.
    phys_arcs = find_matching_physical_arcs(
        doc.modelspace(), info_r27["center"], 27.03, allowed_layers={"PARAM_SLOT"}
    )
    assert len(phys_arcs) == 2  # split upper arc by center opening
    ext_span = info_r27["ext_span"]
    assert any(
        abs((float(a.dxf.start_angle) % 360.0) - ext_span[0]) < 0.01
        and abs((float(a.dxf.end_angle) % 360.0) - ext_span[1]) < 0.01
        for a in phys_arcs
    )
    # Extension ARC connects physical endpoint smoothly to dp4 + dimexe overshoot.
    ext_arc = info_r27["extension_arcs"][0]
    assert float(ext_arc.dxf.radius) == pytest.approx(27.03, abs=1e-4)
    assert hypot(
        float(ext_arc.dxf.center.x) - info_r27["center"][0],
        float(ext_arc.dxf.center.y) - info_r27["center"][1],
    ) < 1e-4

    # Image 3: R80.00 sits directly on physical wheel arc off-vertical with ZERO dogleg.
    for r80 in r80_dims:
        info_r80 = _assert_aligned_radial_entity(doc, r80, expect_extension_arc=False)
        assert info_r80["radius"] == pytest.approx(80.0, abs=1e-4)
        # Off-vertical (~74 deg or ~-74 deg, NOT vertical 90/-90 crown!).
        assert abs(info_r80["rotation"]) < 85.0
        assert abs(info_r80["rotation"]) > 55.0

    # Scene metadata contract verification.
    scene = scene_from_document(doc, machine, source="release_dxf")
    _assert_no_none_values(scene)
    dim_idx = _scene_dim_index(scene)
    r27_prim = next(p for p in dim_idx.values() if p.get("role") == SECTION_R_FORM)
    assert r27_prim["radial_style"] == "aligned_arc_extension"
    assert set(r27_prim["arc_span"]) == {"start_angle_deg", "end_angle_deg"}
    assert len(r27_prim["base_text_position"]) == 2
    assert r27_prim["radius"] == pytest.approx(27.03, abs=1e-4)

    relief_prim = next(p for p in dim_idx.values() if p.get("role") == "relief_diameter")
    assert relief_prim["radial_style"] == "dogleg"
    assert "arc_span" not in relief_prim
    assert len(relief_prim["base_text_position"]) == 2

    # Full release gates pass cleanly.
    audit = build_dimension_definition_point_audit_from_doc(doc, profile, machine)
    assert audit["release_allowed"] is True
    assert audit["dimension_text_overlaps"] == []
    r27_entry = next(e for e in audit["dimensions"] if e["dimension_handle"] == str(r27.dxf.handle))
    assert r27_entry["binding_mode"] == "concentric_arc_extension"
    assert r27_entry["bound_to_geometry"] is True
    assert r27_entry["point_error"] <= 0.01
    assert build_dimension_arrow_audit(doc)["release_allowed"] is True
    assert inspect_release_doc(profile, machine, doc)["release_allowed"] is True


def test_dragging_r27_03_and_r80_preserves_style_dim_key_and_passes_audits() -> None:
    machine, profile = _double_head_up_up_user_case()
    base_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
    )
    base_keys = compute_dimension_keys(base_doc)
    r27_base = next(d for d in base_doc.modelspace().query("DIMENSION") if get_dimension_role(d) == SECTION_R_FORM)
    r80_base = next(d for d in base_doc.modelspace().query("DIMENSION") if get_dimension_role(d) == WHEEL_RADIUS)
    r27_key = base_keys[str(r27_base.dxf.handle)]
    r80_key = base_keys[str(r80_base.dxf.handle)]

    # Drag R27.03 to the left rail body (switches to left physical arc extension!)
    # and drag R80.00 smoothly along the upper wheel arc.
    offsets = [
        {"dim_key": r27_key, "handle": str(r27_base.dxf.handle), "role": SECTION_R_FORM, "dx": -18.0, "dy": 0.0},
        {"dim_key": r80_key, "handle": str(r80_base.dxf.handle), "role": WHEEL_RADIUS, "dx": 28.0, "dy": 0.0},
    ]
    dragged_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=offsets,
    )
    dragged_keys = compute_dimension_keys(dragged_doc)
    # dim_key MUST remain 100% invariant after radial angle drags!
    assert set(dragged_keys.values()) == set(base_keys.values())

    by_key = {
        dragged_keys[str(d.dxf.handle)]: d
        for d in dragged_doc.modelspace().query("DIMENSION")
        if str(d.dxf.handle) in dragged_keys
    }
    r27_dragged = by_key[r27_key]
    r80_dragged = by_key[r80_key]

    # R27.03 moved to the left side and automatically bridged to the LEFT physical arc.
    info_r27 = _assert_aligned_radial_entity(dragged_doc, r27_dragged, expect_extension_arc=True)
    assert info_r27["dp4"][0] < info_r27["center"][0]
    assert info_r27["ext_span"][0] > 90.0  # left upper arc ~92.69..94.55

    # R80.00 stayed aligned-radial (ZERO dogleg!).
    _assert_aligned_radial_entity(dragged_doc, r80_dragged)

    # Even extreme +/-60 mm drags stay clamped inside view envelope so scene keeps both dims.
    extreme_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=[
            {"dim_key": r27_key, "dx": 60.0, "dy": -60.0},
            {"dim_key": r80_key, "dx": -60.0, "dy": 60.0},
        ],
    )
    extreme_scene = scene_from_document(extreme_doc, machine, source="release_dxf")
    extreme_dim_keys = set(_scene_dim_index(extreme_scene))
    assert r27_key in extreme_dim_keys
    assert r80_key in extreme_dim_keys
    assert build_dimension_arrow_audit(extreme_doc)["release_allowed"] is True
    assert build_dimension_definition_point_audit_from_doc(extreme_doc, profile, machine)["all_dimensions_bound_to_geometry"] is True

    # Normal drag passes EVERY release gate!
    audit = build_dimension_definition_point_audit_from_doc(dragged_doc, profile, machine)
    assert audit["release_allowed"] is True
    assert audit["dimension_text_overlaps"] == []
    assert build_dimension_arrow_audit(dragged_doc)["release_allowed"] is True
    assert inspect_release_doc(profile, machine, dragged_doc)["release_allowed"] is True


@pytest.mark.parametrize("machine_id,side", SINGLE_MACHINES + DUAL_MACHINES)
def test_first_fine_drag_uses_radial_line_not_offset_text_center(machine_id, side) -> None:
    machine = load_machine_config(machine_id)
    profile = _build_profile(machine, side, "tile_block", 6.6, 2.35)
    doc = _generate_release_doc(machine, profile)
    keys = compute_dimension_keys(doc)
    radial = {
        keys[d.dxf.handle]: d
        for d in doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) in {SECTION_R_FORM, WHEEL_RADIUS}
    }
    assert {get_dimension_role(d) for d in radial.values()} == {SECTION_R_FORM, WHEEL_RADIUS}
    before = {k: (d.dxf.text_midpoint, d.dxf.defpoint4) for k, d in radial.items()}
    offsets = [{"dim_key": k, "dx": 0.1, "dy": 0.0} for k in radial]
    assert len(apply_custom_dimension_offsets(doc, offsets)) == len(radial)
    for key, dim in radial.items():
        text, tip = before[key]
        # The text gap rotates with the radius, so the resulting translation
        # need not be exactly horizontal. The old double gap moved the tip 6 mm.
        assert (dim.dxf.text_midpoint - text).x == pytest.approx(0.1, abs=0.025)
        assert abs((dim.dxf.text_midpoint - text).y) < 0.025
        assert (dim.dxf.defpoint4 - tip).magnitude < 0.2
    assert compute_dimension_keys(doc) == keys
    assert build_dimension_definition_point_audit_from_doc(doc, profile, machine)["release_allowed"]


def test_p1_16_second_drag_has_zero_jump_on_dogleg_and_aligned_radial(tmp_path: Path) -> None:
    # 1. Dogleg (bed_618 4-Ø1.00 + 2-R0.50): persist base_text_position through DXF save/load.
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
    bed_base_doc = build_dxf_document(
        bed_profile, output_mode="release", machine_id=bed.machine_id, machine_config_override=bed
    )
    bed_base_scene = scene_from_document(bed_base_doc, bed, source="release_dxf")
    bed_base_dims = _scene_dim_index(bed_base_scene)
    phi_prim = next(p for p in bed_base_dims.values() if p.get("role") == "relief_diameter")
    phi_key = phi_prim["dim_key"]
    orig_base_svg = phi_prim["base_text_position"]
    assert orig_base_svg is not None

    # 1st drag (intentionally triggers min_lead clamping near the hole).
    first_drag_doc = build_dxf_document(
        bed_profile,
        output_mode="release",
        machine_id=bed.machine_id,
        machine_config_override=bed,
        dimension_offsets=[{"dim_key": phi_key, "dx": 2.0, "dy": 4.0}],
    )
    dxf_path = tmp_path / "bed_drag1.dxf"
    first_drag_doc.saveas(dxf_path)
    drag1_scene = scene_from_dxf(dxf_path, bed, source="release_dxf")
    _assert_no_none_values(drag1_scene)
    drag1_phi = _scene_dim_index(drag1_scene)[phi_key]
    # base_text_position MUST stay pinned to un-offset original baseline after save/reload!
    assert drag1_phi["base_text_position"] == pytest.approx(orig_base_svg, abs=1e-3)

    # 2nd drag applied on top of 1st-drag doc vs rebuilt fresh from baseline MUST be identical!
    fresh_drag2_doc = build_dxf_document(
        bed_profile,
        output_mode="release",
        machine_id=bed.machine_id,
        machine_config_override=bed,
        dimension_offsets=[{"dim_key": phi_key, "dx": -5.0, "dy": 8.0}],
    )
    apply_custom_dimension_offsets(
        first_drag_doc, [{"dim_key": phi_key, "dx": -5.0, "dy": 8.0}]
    )
    k_fresh = compute_dimension_keys(fresh_drag2_doc)
    k_reapplied = compute_dimension_keys(first_drag_doc)
    dim_fresh = next(d for d in fresh_drag2_doc.modelspace().query("DIMENSION") if k_fresh.get(str(d.dxf.handle)) == phi_key)
    dim_reapplied = next(d for d in first_drag_doc.modelspace().query("DIMENSION") if k_reapplied.get(str(d.dxf.handle)) == phi_key)
    assert dimension_text_bounds_cad(fresh_drag2_doc, dim_fresh) == pytest.approx(
        dimension_text_bounds_cad(first_drag_doc, dim_reapplied), abs=1e-4
    )

    # 2. Aligned radial (double_head_up_up R27.03 + R80.00): ZERO 2nd-drag jump or ratchet!
    m_uu, p_uu = _double_head_up_up_user_case()
    uu_base_doc = build_dxf_document(
        p_uu, output_mode="release", machine_id=m_uu.machine_id, machine_config_override=m_uu
    )
    uu_base_dims = _scene_dim_index(scene_from_document(uu_base_doc, m_uu, source="release_dxf"))
    r27_prim = next(p for p in uu_base_dims.values() if p.get("role") == SECTION_R_FORM)
    r80_prim = next(p for p in uu_base_dims.values() if p.get("role") == WHEEL_RADIUS)
    r27_key, r80_key = r27_prim["dim_key"], r80_prim["dim_key"]

    uu_drag1 = build_dxf_document(
        p_uu,
        output_mode="release",
        machine_id=m_uu.machine_id,
        machine_config_override=m_uu,
        dimension_offsets=[
            {"dim_key": r27_key, "dx": -16.0, "dy": 1.0},
            {"dim_key": r80_key, "dx": 22.0, "dy": 2.0},
        ],
    )
    uu_dxf = tmp_path / "uu_drag1.dxf"
    uu_drag1.saveas(uu_dxf)
    uu_drag1_dims = _scene_dim_index(scene_from_dxf(uu_dxf, m_uu, source="release_dxf"))
    assert uu_drag1_dims[r27_key]["base_text_position"] == pytest.approx(
        r27_prim["base_text_position"], abs=1e-3
    )
    assert uu_drag1_dims[r80_key]["base_text_position"] == pytest.approx(
        r80_prim["base_text_position"], abs=1e-3
    )
    for key in (r27_key, r80_key):
        assert uu_drag1_dims[key]["radial_layout"] == uu_base_dims[key]["radial_layout"]
    uu_drag1 = ezdxf.readfile(uu_dxf)

    drag2_offsets = [
        {"dim_key": r27_key, "dx": -20.0, "dy": 2.0},
        {"dim_key": r80_key, "dx": 28.0, "dy": -1.0},
    ]
    uu_fresh2 = build_dxf_document(
        p_uu,
        output_mode="release",
        machine_id=m_uu.machine_id,
        machine_config_override=m_uu,
        dimension_offsets=drag2_offsets,
    )
    apply_custom_dimension_offsets(uu_drag1, drag2_offsets)
    kf = compute_dimension_keys(uu_fresh2)
    kr = compute_dimension_keys(uu_drag1)
    for k in (r27_key, r80_key):
        df = next(d for d in uu_fresh2.modelspace().query("DIMENSION") if kf.get(str(d.dxf.handle)) == k)
        dr = next(d for d in uu_drag1.modelspace().query("DIMENSION") if kr.get(str(d.dxf.handle)) == k)
        assert get_dimension_base_text_cad(dr) is not None
        assert tuple(float(v) for v in dr.dxf.defpoint4) == pytest.approx(
            tuple(float(v) for v in df.dxf.defpoint4), abs=1e-4
        )
        assert dimension_text_bounds_cad(uu_drag1, dr) == pytest.approx(
            dimension_text_bounds_cad(uu_fresh2, df), abs=1e-4
        )


def test_negative_audit_rejects_off_circle_dp4_or_missing_or_tampered_extension_arc() -> None:
    machine, profile = _double_head_up_up_user_case()

    # Case 1: Delete concentric extension ARC in *D -> MUST FAIL audit!
    doc_no_arc = build_dxf_document(
        profile, output_mode="release", machine_id=machine.machine_id, machine_config_override=machine
    )
    r27 = next(d for d in doc_no_arc.modelspace().query("DIMENSION") if get_dimension_role(d) == SECTION_R_FORM)
    blk = doc_no_arc.blocks[r27.dxf.geometry]
    for e in list(blk):
        if e.dxftype() == "ARC":
            blk.delete_entity(e)
    aud_no_arc = build_dimension_definition_point_audit_from_doc(doc_no_arc, profile, machine)
    assert aud_no_arc["release_allowed"] is False
    r27_entry = next(e for e in aud_no_arc["dimensions"] if e["dimension_handle"] == str(r27.dxf.handle))
    assert r27_entry["bound_to_geometry"] is False

    # Case 2: Move defpoint4 off the circle by +0.5 mm radially -> MUST FAIL audit!
    doc_off_circle = build_dxf_document(
        profile, output_mode="release", machine_id=machine.machine_id, machine_config_override=machine
    )
    r27_off = next(d for d in doc_off_circle.modelspace().query("DIMENSION") if get_dimension_role(d) == SECTION_R_FORM)
    c, p4 = r27_off.dxf.defpoint, r27_off.dxf.defpoint4
    ang = atan2(float(p4.y) - float(c.y), float(p4.x) - float(c.x))
    r27_off.dxf.defpoint4 = (float(p4.x) + 0.5 * cos(ang), float(p4.y) + 0.5 * sin(ang), 0.0)
    aud_off = build_dimension_definition_point_audit_from_doc(doc_off_circle, profile, machine)
    assert aud_off["release_allowed"] is False
    r27_off_entry = next(e for e in aud_off["dimensions"] if e["dimension_handle"] == str(r27_off.dxf.handle))
    assert r27_off_entry["bound_to_geometry"] is False

    # Case 3: Detach extension ARC from physical arc endpoint by 3 deg -> MUST FAIL audit!
    doc_detached = build_dxf_document(
        profile, output_mode="release", machine_id=machine.machine_id, machine_config_override=machine
    )
    r27_det = next(d for d in doc_detached.modelspace().query("DIMENSION") if get_dimension_role(d) == SECTION_R_FORM)
    ext_arc = next(e for e in doc_detached.blocks[r27_det.dxf.geometry] if e.dxftype() == "ARC")
    ext_arc.dxf.end_angle = float(ext_arc.dxf.end_angle) - 3.0
    aud_det = build_dimension_definition_point_audit_from_doc(doc_detached, profile, machine)
    assert aud_det["release_allowed"] is False
    r27_det_entry = next(e for e in aud_det["dimensions"] if e["dimension_handle"] == str(r27_det.dxf.handle))
    assert r27_det_entry["bound_to_geometry"] is False


@pytest.mark.parametrize(
    ("machine_id", "first_wheel_side"),
    [*SINGLE_MACHINES, *DUAL_MACHINES],
)
def test_all_seven_machines_five_specs_aligned_radial_and_key_stability(
    machine_id: str,
    first_wheel_side: str,
) -> None:
    machine = load_machine_config(machine_id)
    for case_name, kind, width, thickness in SPEC_CASES:
        profile = _build_profile(machine, first_wheel_side, kind, width, thickness)
        doc = _generate_release_doc(machine, profile)

        # 0 arrow defects, 0 defpoint failures, 0 text overlaps.
        arrow_audit = build_dimension_arrow_audit(doc)
        assert arrow_audit["release_allowed"] is True, (machine_id, case_name, arrow_audit["invalid_dimensions"])
        defpoint_audit = build_dimension_definition_point_audit_from_doc(doc, profile, machine)
        assert defpoint_audit["release_allowed"] is True, (
            machine_id,
            case_name,
            defpoint_audit["dimension_text_overlaps"],
        )

        # 0 dim_key collisions & 0 Step-2 <-> Step-3 drift.
        keys = compute_dimension_keys(doc)
        assert len(keys) == len(set(keys.values())), (machine_id, case_name)
        s2_keys = set(_scene_dim_index(preview_scene(profile, machine)))
        s3_keys = set(_scene_dim_index(scene_from_document(doc, machine, source="release_dxf")))
        assert s2_keys == s3_keys, (machine_id, case_name, s2_keys ^ s3_keys)

        # Every R_form & wheel_radius uses aligned concave radial style (ZERO dogleg!).
        for dim in doc.modelspace().query("DIMENSION"):
            role = get_dimension_role(dim)
            if role in {SECTION_R_FORM, WHEEL_RADIUS}:
                _assert_aligned_radial_entity(doc, dim)


def _assert_autocad_zero_audit_errors(proc: subprocess.CompletedProcess[str]) -> None:
    """AutoCAD 2024 Core Console writes localized AUDIT summary to stdout or stderr."""
    assert proc.returncode == 0, proc.stderr or proc.stdout
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert (
        "Total errors found 0 fixed 0" in combined
        or "共发现 0 个错误，已修复 0 个" in combined
    ), combined
    assert (
        "Erased 0 objects" in combined
        or "已删除 0 个对象" in combined
    ), combined


def test_real_autocad_2024_audit_and_dwg_roundtrip_before_and_after_drag(tmp_path: Path) -> None:
    console = find_autocad_core_console()
    if console is None:
        pytest.skip("AutoCAD Core Console is not installed on this host.")

    machine, profile = _double_head_up_up_user_case()
    base_doc = build_dxf_document(
        profile, output_mode="release", machine_id=machine.machine_id, machine_config_override=machine
    )
    keys = compute_dimension_keys(base_doc)
    r27_h = next(str(d.dxf.handle) for d in base_doc.modelspace().query("DIMENSION") if get_dimension_role(d) == SECTION_R_FORM)
    r80_h = next(str(d.dxf.handle) for d in base_doc.modelspace().query("DIMENSION") if get_dimension_role(d) == WHEEL_RADIUS)
    dragged_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=[
            {"dim_key": keys[r27_h], "dx": -18.0, "dy": 0.0},
            {"dim_key": keys[r80_h], "dx": 28.0, "dy": 0.0},
        ],
    )

    for tag, doc in (("before_drag", base_doc), ("after_drag", dragged_doc)):
        in_dxf = tmp_path / f"{tag}.dxf"
        out_dwg = tmp_path / f"{tag}.dwg"
        roundtrip_dxf = tmp_path / f"{tag}_roundtrip.dxf"
        doc.saveas(in_dxf)

        scr1 = tmp_path / f"s1_{tag}.scr"
        scr1.write_text(f'_.AUDIT _Y\n_.SAVEAS 2007 "{out_dwg}"\n_.QUIT _Y\n', encoding="utf-8")
        r1 = subprocess.run([str(console), "/i", str(in_dxf), "/s", str(scr1)], capture_output=True, text=True, timeout=45)
        _assert_autocad_zero_audit_errors(r1)
        assert out_dwg.is_file() and dwg_version(out_dwg) == AUTOCAD_2007_DWG_VERSION

        scr2 = tmp_path / f"s2_{tag}.scr"
        scr2.write_text(f'_.AUDIT _Y\n_.DXFOUT "{roundtrip_dxf}" _V 2013 16\n_.QUIT _Y\n', encoding="utf-8")
        r2 = subprocess.run([str(console), "/i", str(out_dwg), "/s", str(scr2)], capture_output=True, text=True, timeout=45)
        _assert_autocad_zero_audit_errors(r2)

        rt_doc = ezdxf.readfile(roundtrip_dxf)
        rt_r27 = next(
            d
            for d in rt_doc.modelspace().query("DIMENSION")
            if (int(d.dxf.dimtype) & 15) == 4 and abs(float(d.get_measurement()) - 27.03) < 0.05
        )
        rt_blk = rt_doc.blocks[rt_r27.dxf.geometry]
        rt_arcs = [e for e in rt_blk if e.dxftype() == "ARC"]
        rt_lines = [e for e in rt_blk if e.dxftype() == "LINE"]
        rt_mtexts = [e for e in rt_blk if e.dxftype() == "MTEXT"]
        # AutoCAD preserves concentric extension ARC, single concave LINE, and aligned MTEXT!
        assert len(rt_arcs) == 1
        assert float(rt_arcs[0].dxf.radius) == pytest.approx(27.03, abs=0.01)
        assert len(rt_lines) == 1
        assert len(rt_mtexts) == 1
        assert -90.0 < rt_mtexts[0].get_rotation() <= 90.0 + 1e-3

        rt_r80s = [
            d
            for d in rt_doc.modelspace().query("DIMENSION")
            if (int(d.dxf.dimtype) & 15) == 4 and abs(float(d.get_measurement()) - 80.0) < 0.05
        ]
        assert len(rt_r80s) == 2
        for rt_r80 in rt_r80s:
            b80 = rt_doc.blocks[rt_r80.dxf.geometry]
            assert len([e for e in b80 if e.dxftype() == "LINE"]) == 1
            m80 = [e for e in b80 if e.dxftype() == "MTEXT"]
            assert len(m80) == 1
            assert -90.0 < m80[0].get_rotation() <= 90.0 + 1e-3
