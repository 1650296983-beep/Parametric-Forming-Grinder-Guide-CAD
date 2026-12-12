from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import ezdxf
import pytest

from src.block_geometry import BlockReliefGeometryError
from src.dimension_roles import (
    SECTION_CENTER_OPENING,
    SECTION_GUIDE_THICKNESS,
    SECTION_R_FORM,
    WHEEL_RADIUS,
    get_dimension_role,
)
from src.dual_guide_engine import (
    DualGuideTemplateEngine,
    SIDE_CAVITY_LAYER,
    SIDE_TEMPLATE_LAYER,
)
from src.dual_guide_input import build_dual_guide_profile_from_input
from src.dual_guide_release_audit import build_dimension_definition_point_audit_from_doc
from src.dxf_writer import build_dxf_document
from src.guide_design_input import build_single_guide_profile_from_input
from src.inspection import inspect_release_doc
from src.machine_config import load_machine_config
from src.release_entity_audit import build_modelspace_parametric_duplicate_audit
from src.section_contour_audit import build_modelspace_section_contour_closure_audit
from src.side_view import build_side_view_geometry
from src.side_view_config import SideViewTemplateConfig
from src.side_view_validator import cavity_projection_matches_pre_grinding_shape
from src.side_view_writer import SIDE_DERIVED_LAYER


ALL_MACHINES = (
    "bed_618",
    "double_head_up_down",
    "double_head_up_up",
    "triple_single_down_up",
    "triple_single_up_up",
    "triple_double_down_up_up",
    "triple_double_up_up_up",
)

SINGLE_MACHINES_WITH_SIDE_TEMPLATE_FILTER = (
    "double_head_up_down",
    "double_head_up_up",
    "triple_single_down_up",
    "triple_single_up_up",
)


def _first_wheel_side(machine_id: str) -> str:
    machine = load_machine_config(machine_id)
    return "lower" if machine.wheel_positions[0] == "下" else "upper"


def _build_any_machine_profile(
    machine_id: str,
    payload: dict[str, object],
    *,
    wheel_radius: float | None = None,
):
    machine = load_machine_config(machine_id)
    if wheel_radius is not None:
        machine = replace(machine, wheel_radius=float(wheel_radius))
    data = dict(payload)
    data.setdefault("machine_type", machine_id)
    data.setdefault("guide_rail_type", machine.guide_type)
    data.setdefault("wheel_sequence", list(machine.wheel_positions))
    data.setdefault("first_wheel_side", _first_wheel_side(machine_id))
    data.setdefault("template_coordinate_system", machine.template_coordinate_system)
    if machine.guide_sections == 2:
        finished, pre, profile, decision = build_dual_guide_profile_from_input(
            data, machine
        )
        return machine, finished, pre, profile, decision
    finished, pre, profile, decision = build_single_guide_profile_from_input(
        data, machine
    )
    return machine, finished, pre, profile, decision


# ---------------------------------------------------------------------------
# P0 #1: Horizontal outer_width pre-validation + section_contour_audit X gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("machine_id", ALL_MACHINES)
def test_p0_1_horizontal_outer_width_rejected_all_7_machines(machine_id: str) -> None:
    payload = {
        "finished_spec": "R40*45*42.0*3.10",
        "pre_grinding_spec": "45*42.0(-0.02/-0.04)*3.20(+0.01/-0.01)",
        "product_shape_after": "bread_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
    }
    with pytest.raises(BlockReliefGeometryError, match="外框宽度"):
        _build_any_machine_profile(machine_id, payload)


def test_p0_1_narrower_outer_width_rejected_on_double_head_up_down() -> None:
    # double_head_up_down has outer_width = 33.0 mm; 34 mm slot + 1 mm relief = 35 mm > 33 mm
    payload = {
        "finished_spec": "R40*45*34.0*3.10",
        "pre_grinding_spec": "45*34.0(-0.02/-0.04)*3.20(+0.01/-0.01)",
        "product_shape_after": "bread_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
    }
    with pytest.raises(BlockReliefGeometryError, match="外框宽度"):
        _build_any_machine_profile("double_head_up_down", payload)


def test_p0_1_section_contour_audit_rejects_param_slot_exceeding_outer_frame_x() -> None:
    machine, _, _, profile, _ = _build_any_machine_profile(
        "double_head_up_down",
        {
            "finished_spec": "R20*18*8.00*2.00",
            "pre_grinding_spec": "18*8.00(-0.02/-0.04)*2.20(+0.01/-0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
    )
    doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
    msp = doc.modelspace()
    baseline = build_modelspace_section_contour_closure_audit(msp, expected_sections=1)
    assert baseline["release_allowed"] is True
    assert baseline["sections"][0]["within_outer_frame_x"] is True

    # Mutate every PARAM_SLOT entity by shifting X +25 mm outside the 33 mm outer frame
    for entity in msp.query('*[layer=="PARAM_SLOT"]'):
        if entity.dxftype() == "LINE":
            entity.dxf.start = (entity.dxf.start.x + 25.0, entity.dxf.start.y, 0.0)
            entity.dxf.end = (entity.dxf.end.x + 25.0, entity.dxf.end.y, 0.0)
        elif entity.dxftype() == "ARC":
            entity.dxf.center = (entity.dxf.center.x + 25.0, entity.dxf.center.y, 0.0)

    mutated = build_modelspace_section_contour_closure_audit(msp, expected_sections=1)
    assert mutated["release_allowed"] is False
    assert mutated["sections"][0]["within_outer_frame_x"] is False


# ---------------------------------------------------------------------------
# P0 #2: Dual-guide preform_thickness_mid == center_opening (2.00 mm)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("machine_id", ("triple_double_down_up_up", "triple_double_up_up_up"))
def test_p0_2_dual_guide_thickness_equals_center_opening_preserves_opening_dims(
    machine_id: str,
    tmp_path: Path,
) -> None:
    machine, _, pre, profile, decision = _build_any_machine_profile(
        machine_id,
        {
            "finished_spec": "R20*18*8.00*1.90",
            "pre_grinding_spec": "18*8.00(-0.02/-0.04)*2.00(+0.01/-0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
    )
    assert profile.guide_spec.center_opening == pytest.approx(2.00)
    assert profile.block_spec.thickness_mid == pytest.approx(2.00)

    engine = DualGuideTemplateEngine(machine)
    result = engine.write_debug_release_and_report(
        profile,
        pre,
        tmp_path,
        input_rule=decision.as_dict(),
    )
    assert result["report"]["release_allowed"] is True
    assert result["release_dxf"].exists()

    release_doc = ezdxf.readfile(result["release_dxf"])
    opening_dims = [
        d
        for d in release_doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) == SECTION_CENTER_OPENING
    ]
    assert len(opening_dims) == 2

    debug_doc = ezdxf.readfile(result["debug_dxf"])
    debug_opening_dims = [
        d
        for d in debug_doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) == SECTION_CENTER_OPENING
    ]
    assert len(debug_opening_dims) == 2
    assert all("参考" not in str(d.dxf.get("text", "")) for d in debug_opening_dims)


# ---------------------------------------------------------------------------
# P0 #3: triple_double_up_up_up + same_r_tile height alignment & sagitta guard
# ---------------------------------------------------------------------------


def test_p0_3_triple_double_up_up_up_same_r_tile_section_side_aligned(
    tmp_path: Path,
) -> None:
    machine, _, pre, profile, decision = _build_any_machine_profile(
        "triple_double_up_up_up",
        {
            "finished_spec": "R20*R18.5*8.00*18*2.20",
            "pre_grinding_spec": "R20*R20*8.00(-0.02/-0.04)*18*2.40(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "same_r_tile",
            "relief": "4-1",
        },
    )
    engine = DualGuideTemplateEngine(machine)
    result = engine.write_debug_release_and_report(
        profile,
        pre,
        tmp_path,
        input_rule=decision.as_dict(),
    )
    report = result["report"]
    assert report["release_allowed"] is True
    height_audit = report["section_side_height_audit"]
    assert height_audit["release_allowed"] is True
    for view in height_audit["views"]:
        assert view["ok"] is True
        assert abs(view["section_base_rel"] - view["side_base_rel"]) <= 0.001
        assert abs(view["section_top_edge_rel"] - view["side_top_edge_rel"]) <= 0.001

    # Tampering SIDE_CAVITY lines vertically by +1.0 mm must fail the height audit.
    release_doc = ezdxf.readfile(result["release_dxf"])
    for line in release_doc.modelspace().query(f'LINE[layer=="{SIDE_CAVITY_LAYER}"]'):
        line.dxf.start = (line.dxf.start.x, line.dxf.start.y + 1.0, 0.0)
        line.dxf.end = (line.dxf.end.x, line.dxf.end.y + 1.0, 0.0)
    tampered = engine.audit_release_document(
        release_doc,
        profile,
        input_rule=decision.as_dict(),
    )
    assert tampered["section_side_height_audit"]["release_allowed"] is False
    assert tampered["release_allowed"] is False


def test_p0_3_triple_double_up_up_up_same_r_tile_large_sagitta_rejected() -> None:
    # R12 with 16.0 chord has sagitta > 3.0 mm, exceeding 3.0 mm fixed_top_gap on 27 mm frame
    with pytest.raises(BlockReliefGeometryError, match="外框高度"):
        _build_any_machine_profile(
            "triple_double_up_up_up",
            {
                "finished_spec": "R12*R10.5*16.0*24*2.00",
                "pre_grinding_spec": "R12*R12*16.0(-0.02/-0.04)*24*2.20(+0.01/-0.01)",
                "product_shape_after": "tile_shape",
                "product_shape_before": "same_r_tile",
                "relief": "4-1",
            },
        )


# ---------------------------------------------------------------------------
# P0 #4: block_to_tile (R_inner - R_outer > 10 mm) side-view arc_sagitta lift
# ---------------------------------------------------------------------------


def test_p0_4_block_to_tile_large_inner_r_includes_sagitta_single_and_dual(
    tmp_path: Path,
) -> None:
    payload = {
        "finished_spec": "R10*R22*16.0*25*2.5",
        "pre_grinding_spec": "25*16.0(-0.02/-0.04)*2.7(+0.01/-0.01)",
        "product_shape_after": "tile_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
    }

    # Single-guide: triple_single_down_up
    m_s, _, _, p_s, _ = _build_any_machine_profile("triple_single_down_up", payload)
    assert p_s.arc_side == "lower"
    assert p_s.arc_center_side == "lower"
    doc_s = build_dxf_document(p_s, output_mode="release", machine_config_override=m_s)
    insp_s = inspect_release_doc(p_s, m_s, doc_s)
    assert insp_s["release_allowed"] is True
    height_check = next(
        c for c in insp_s["checks"] if c["name"] == "section_side_cavity_height_consistency"
    )
    assert height_check["ok"] is True
    assert height_check["details"]["side_top_edge_rel"] > 12.0 + p_s.guide_spec.guide_thickness + 1.0
    assert abs(
        height_check["details"]["side_top_edge_rel"]
        - height_check["details"]["section_top_edge_rel"]
    ) <= 0.001
    audit_s = build_dimension_definition_point_audit_from_doc(doc_s, p_s, m_s)
    assert audit_s["release_allowed"] is True

    # Dual-guide: triple_double_down_up_up
    m_d, _, pre_d, p_d, dec_d = _build_any_machine_profile(
        "triple_double_down_up_up", payload
    )
    assert p_d.arc_side == "lower"
    assert p_d.arc_center_side == "lower"
    res_d = DualGuideTemplateEngine(m_d).write_debug_release_and_report(
        p_d,
        pre_d,
        tmp_path / "dual_p0_4",
        input_rule=dec_d.as_dict(),
    )
    rep_d = res_d["report"]
    assert rep_d["release_allowed"] is True
    assert rep_d["section_side_height_audit"]["release_allowed"] is True
    for view in rep_d["section_side_height_audit"]["views"]:
        assert view["ok"] is True
        assert view["side_top_edge_rel"] > 12.0 + p_d.guide_spec.guide_thickness + 1.0
        assert abs(view["side_top_edge_rel"] - view["section_top_edge_rel"]) <= 0.001


# ---------------------------------------------------------------------------
# P0 #5: Wheel identity by layer + view region + XDATA (R_form == wheel_radius)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("r_outer", "r_inner", "wheel_radius"),
    [
        (80.0, 78.0, 80.0),
        (60.0, 58.0, 60.0),
    ],
)
@pytest.mark.parametrize(
    "machine_id",
    ("triple_single_down_up", "triple_double_down_up_up", "triple_double_up_up_up"),
)
def test_p0_5_r_form_equals_wheel_radius_passes(
    machine_id: str,
    r_outer: float,
    r_inner: float,
    wheel_radius: float,
    tmp_path: Path,
) -> None:
    payload = {
        "finished_spec": f"R{r_outer:g}*R{r_inner:g}*8.00*18*1.80",
        "pre_grinding_spec": "18*8.00(-0.02/-0.04)*2.00(+0.01/-0.01)",
        "product_shape_after": "tile_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
    }
    machine, _, pre, profile, decision = _build_any_machine_profile(
        machine_id,
        payload,
        wheel_radius=wheel_radius,
    )
    if machine.guide_sections == 2:
        res = DualGuideTemplateEngine(machine).write_debug_release_and_report(
            profile,
            pre,
            tmp_path / f"{machine_id}_R{int(wheel_radius)}",
            input_rule=decision.as_dict(),
        )
        assert res["report"]["release_allowed"] is True
        doc = ezdxf.readfile(res["release_dxf"])
        r_form_dims = [
            d for d in doc.modelspace().query("DIMENSION")
            if get_dimension_role(d) == SECTION_R_FORM
        ]
        wheel_dims = [
            d for d in doc.modelspace().query("DIMENSION")
            if get_dimension_role(d) == WHEEL_RADIUS
        ]
        assert len(r_form_dims) == 2
        assert len(wheel_dims) >= 3
    else:
        doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
        insp = inspect_release_doc(profile, machine, doc)
        assert insp["release_allowed"] is True
        audit = build_dimension_definition_point_audit_from_doc(doc, profile, machine)
        assert audit["release_allowed"] is True
        wheel_dims = [
            d for d in doc.modelspace().query("DIMENSION")
            if get_dimension_role(d) == WHEEL_RADIUS
        ]
        assert len(wheel_dims) == 2


# ---------------------------------------------------------------------------
# P0 #6: Dual-guide shared audits + report-before-raise; single-guide gates
# ---------------------------------------------------------------------------


def test_p0_6_dual_guide_audit_catches_injected_defects(tmp_path: Path) -> None:
    machine, _, pre, profile, decision = _build_any_machine_profile(
        "triple_double_down_up_up",
        {
            "finished_spec": "R23.57*R21.53*6.56*13.73*2.04",
            "pre_grinding_spec": "13.73*6.60(-0.02/-0.04)*2.40(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
    )
    engine = DualGuideTemplateEngine(machine)
    res = engine.write_debug_release_and_report(
        profile,
        pre,
        tmp_path / "base",
        input_rule=decision.as_dict(),
    )
    assert res["report"]["release_allowed"] is True
    assert res["report"]["checks"]["dxf_audit"] is True
    assert res["report"]["checks"]["release_layers_clean"] is True
    assert res["report"]["checks"]["formula_text_absent"] is True
    assert res["report"]["checks"]["old_parametric_geometry_absent"] is True
    assert res["report"]["checks"]["dual_spec_validation"] is True

    # (a) Forbidden DEBUG_POINTS layer
    doc_a = ezdxf.readfile(res["release_dxf"])
    doc_a.modelspace().add_point((0.0, 0.0), dxfattribs={"layer": "DEBUG_POINTS"})
    aud_a = engine.audit_release_document(doc_a, profile, input_rule=decision.as_dict())
    assert aud_a["release_layers_audit"]["release_allowed"] is False
    assert aud_a["release_allowed"] is False

    # (b) Formula text leak
    doc_b = ezdxf.readfile(res["release_dxf"])
    doc_b.modelspace().add_text("12.0+0.50=12.50", dxfattribs={"layer": "FIXED_TEMPLATE"})
    aud_b = engine.audit_release_document(doc_b, profile, input_rule=decision.as_dict())
    assert aud_b["formula_text_audit"]["release_allowed"] is False
    assert aud_b["release_allowed"] is False

    # (c) Old R23.57 ARC residue on FIXED_TEMPLATE inside section_1
    doc_c = ezdxf.readfile(res["release_dxf"])
    sec1 = engine.build_template().guide_section_1.anchor
    doc_c.modelspace().add_arc(
        center=(sec1.slot_center_x, sec1.bottom + 12.0),
        radius=23.57,
        start_angle=250.0,
        end_angle=290.0,
        dxfattribs={"layer": "FIXED_TEMPLATE"},
    )
    aud_c = engine.audit_release_document(doc_c, profile, input_rule=decision.as_dict())
    assert aud_c["old_parametric_geometry_audit"]["release_allowed"] is False
    assert aud_c["release_allowed"] is False

    # (d) Forged extra SIDE_CAVITY line at wrong Y
    doc_d = ezdxf.readfile(res["release_dxf"])
    x0, x1, y0, _ = engine.build_template().guide_section_1.side_bounds
    doc_d.modelspace().add_line(
        (x0, y0 + 19.5),
        (x1, y0 + 19.5),
        dxfattribs={"layer": SIDE_CAVITY_LAYER},
    )
    aud_d = engine.audit_release_document(doc_d, profile, input_rule=decision.as_dict())
    assert any(not v["matches_pre_grinding_shape"] for v in aud_d["cavity_projection_audit"])
    assert aud_d["release_allowed"] is False


def test_p0_6_dual_guide_failure_writes_report_and_blocks_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine, _, pre, profile, decision = _build_any_machine_profile(
        "triple_double_down_up_up",
        {
            "finished_spec": "R23.57*R21.53*6.56*13.73*2.04",
            "pre_grinding_spec": "13.73*6.60(-0.02/-0.04)*2.40(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
    )
    engine = DualGuideTemplateEngine(machine)
    orig_audit = engine.audit_release_document

    def failing_audit(doc, prof, **kwargs):
        result = orig_audit(doc, prof, **kwargs)
        result["formula_text_audit"] = {"formula_texts": ["injected"], "release_allowed": False}
        result["release_allowed"] = False
        return result

    monkeypatch.setattr(engine, "audit_release_document", failing_audit)
    out_dir = tmp_path / "fail_dual"
    with pytest.raises(ValueError):
        engine.write_debug_release_and_report(
            profile,
            pre,
            out_dir,
            input_rule=decision.as_dict(),
        )
    report_path = out_dir / "report.json"
    assert report_path.exists()
    import json

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["release_allowed"] is False
    assert report["checks"]["formula_text_absent"] is False
    assert not (out_dir / "release.dxf").exists()
    assert not (out_dir / "release.candidate.dxf").exists()


@pytest.mark.parametrize(
    ("machine_id", "payload"),
    [
        (
            "triple_single_down_up",
            {
                "finished_spec": "R23.57*R21.53*6.56*13.73*2.04",
                "pre_grinding_spec": "13.73*6.60(-0.02/-0.04)*2.40(+0.01/-0.01)",
                "product_shape_after": "tile_shape",
                "product_shape_before": "rectangular_block",
                "relief": "4-1",
            },
        ),
        (
            "triple_single_down_up",
            {
                "finished_spec": "R20*18*8.00*2.00",
                "pre_grinding_spec": "18*8.00(-0.02/-0.04)*2.20(+0.01/-0.01)",
                "product_shape_after": "bread_shape",
                "product_shape_before": "rectangular_block",
                "relief": "4-1",
            },
        ),
        (
            "double_head_up_down",
            {
                "finished_spec": "R20*18*8.00*2.00",
                "pre_grinding_spec": "18*8.00(-0.02/-0.04)*2.20(+0.01/-0.01)",
                "product_shape_after": "bread_shape",
                "product_shape_before": "rectangular_block",
                "relief": "4-1",
            },
        ),
    ],
)
def test_p0_6_single_guide_catches_missing_or_extra_side_projection_lines(
    machine_id: str,
    payload: dict[str, object],
) -> None:
    machine, _, _, profile, _ = _build_any_machine_profile(machine_id, payload)
    doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
    assert inspect_release_doc(profile, machine, doc)["release_allowed"] is True

    # Injecting an extra forged SIDE_DERIVED line at an unrelated Y must fail inspection
    l = machine.side_layout
    forged = doc.modelspace().add_line(
        (l.left_x, l.lower_y + 19.321),
        (l.right_x, l.lower_y + 19.321),
        dxfattribs={"layer": SIDE_DERIVED_LAYER},
    )
    insp_extra = inspect_release_doc(profile, machine, doc)
    assert insp_extra["release_allowed"] is False
    proj_check = next(
        c for c in insp_extra["checks"] if c["name"] == "side_cavity_projection_from_pre_grinding_shape"
    )
    assert proj_check["ok"] is False

    # Removing the forged line and deleting one real SIDE_DERIVED level must also fail
    doc.modelspace().delete_entity(forged)
    derived_lines = list(doc.modelspace().query(f'LINE[layer=="{SIDE_DERIVED_LAYER}"]'))
    target_y = float(derived_lines[0].dxf.start.y)
    for line in derived_lines:
        if abs(float(line.dxf.start.y) - target_y) <= 0.001:
            doc.modelspace().delete_entity(line)
    insp_missing = inspect_release_doc(profile, machine, doc)
    assert insp_missing["release_allowed"] is False
    proj_check_m = next(
        c for c in insp_missing["checks"] if c["name"] == "side_cavity_projection_from_pre_grinding_shape"
    )
    assert proj_check_m["ok"] is False


# ---------------------------------------------------------------------------
# P1 #11: Single-guide SIDE_TEMPLATE boundary filter & cross-layer dup audit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("machine_id", SINGLE_MACHINES_WITH_SIDE_TEMPLATE_FILTER)
def test_p1_11_single_guide_no_duplicate_side_template_entities(
    machine_id: str,
) -> None:
    machine, _, _, profile, _ = _build_any_machine_profile(
        machine_id,
        {
            "finished_spec": "R20*18*8.00*2.00",
            "pre_grinding_spec": "18*8.00(-0.02/-0.04)*2.20(+0.01/-0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
    )
    doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
    msp = doc.modelspace()

    # Zero INSERT (PCCAD_TEMPLATE) duplicated onto SIDE_TEMPLATE
    assert not list(msp.query(f'INSERT[layer=="{SIDE_TEMPLATE_LAYER}"]'))
    # Zero cross-layer FIXED_TEMPLATE vs SIDE_TEMPLATE duplicates
    dup_audit = build_modelspace_parametric_duplicate_audit(msp)
    assert dup_audit["release_allowed"] is True
    # Legitimate GD&T LWPOLYLINE callout box is preserved on SIDE_TEMPLATE
    assert len(list(msp.query(f'LWPOLYLINE[layer=="{SIDE_TEMPLATE_LAYER}"]'))) >= 9
    # Zero junk MTEXT copied onto SIDE_TEMPLATE (S:1.92 / S:4.35 / M / empty)
    side_texts = [
        (e.dxf.text if e.dxftype() == "TEXT" else e.plain_text()).strip()
        for e in msp
        if e.dxftype() in {"TEXT", "MTEXT"} and e.dxf.layer == SIDE_TEMPLATE_LAYER
    ]
    assert "" not in side_texts
    assert not any(t.startswith("S:") or t == "M" for t in side_texts)


# ---------------------------------------------------------------------------
# P1 #12: double_head_up_down full-cavity DASHED sweep across all process types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {
            "finished_spec": "R20*R18.5*6.20*15.5*0.85",
            "pre_grinding_spec": "15.5*6.20(-0.02/-0.04)*0.95(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-0.6",
        },
        {
            "finished_spec": "R14*R12.8*6.20*15.5*1.10",
            "pre_grinding_spec": "R14*R14*6.20(-0.02/-0.04)*15.5*1.20(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "same_r_tile",
            "relief": "4-0.6",
        },
    ],
)
def test_p1_12_double_head_up_down_thin_part_no_leaked_dashed_lines(
    payload: dict[str, object],
) -> None:
    machine, _, _, profile, _ = _build_any_machine_profile("double_head_up_down", payload)
    doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
    msp = doc.modelspace()
    l = machine.side_layout
    leaked = [
        line
        for line in msp.query(f'LINE[layer=="{SIDE_TEMPLATE_LAYER}"]')
        if str(line.dxf.linetype).upper() == "DASHED"
        and abs(float(line.dxf.start.y) - float(line.dxf.end.y)) <= 0.001
        and l.lower_y + 0.5 < float(line.dxf.start.y) < l.upper_y - 0.5
    ]
    assert leaked == []
    assert inspect_release_doc(profile, machine, doc)["release_allowed"] is True

    # Injecting a stale DASHED line inside the cavity on SIDE_TEMPLATE must fail validation
    msp.add_line(
        (l.left_x, l.lower_y + 13.9),
        (l.right_x, l.lower_y + 13.9),
        dxfattribs={"layer": SIDE_TEMPLATE_LAYER, "linetype": "DASHED"},
    )
    side = build_side_view_geometry(
        profile,
        template=SideViewTemplateConfig(wheel_radius=machine.wheel_radius),
        layout=machine.side_layout,
    )
    assert cavity_projection_matches_pre_grinding_shape(doc, profile, side) is False


# ---------------------------------------------------------------------------
# P1 #13: triple_single_down_up + same_r_tile emits 2 R_form dimensions
# ---------------------------------------------------------------------------


def test_p1_13_triple_single_down_up_same_r_tile_emits_two_r_form_dims() -> None:
    machine, _, _, profile, _ = _build_any_machine_profile(
        "triple_single_down_up",
        {
            "finished_spec": "R20*R18.5*8.00*18*2.20",
            "pre_grinding_spec": "R20*R20*8.00(-0.02/-0.04)*18*2.40(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "same_r_tile",
            "relief": "4-1",
        },
    )
    doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
    insp = inspect_release_doc(profile, machine, doc)
    assert insp["release_allowed"] is True
    r_check = next(c for c in insp["checks"] if c["name"] == "R_form_dimension")
    assert r_check["ok"] is True
    assert r_check["details"]["expected_count"] == 2
    assert r_check["details"]["dimension_count"] == 2
    audit = build_dimension_definition_point_audit_from_doc(doc, profile, machine)
    assert audit["release_allowed"] is True
    r_entries = [e for e in audit["dimensions"] if e["dimension_role"] == "R_form"]
    assert len(r_entries) == 2
    assert all(e["bound_to_geometry"] and e["point_error"] <= 0.001 for e in r_entries)

    # Deleting one R_form dimension must cause inspection to fail
    r_dims = [
        d
        for d in doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) == SECTION_R_FORM
    ]
    assert len(r_dims) == 2
    doc.modelspace().delete_entity(r_dims[1])
    insp_after = inspect_release_doc(profile, machine, doc)
    assert insp_after["release_allowed"] is False


# ---------------------------------------------------------------------------
# P1 #14: 4 process-boundary fixes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "machine_id",
    (
        "bed_618",
        "double_head_up_down",
        "double_head_up_up",
        "triple_single_down_up",
        "triple_single_up_up",
    ),
)
def test_p1_14_narrow_slot_r_form_inner_clamp_single_guide(machine_id: str) -> None:
    machine, _, _, profile, _ = _build_any_machine_profile(
        machine_id,
        {
            "finished_spec": "R15*R13.5*2.50*14*1.40",
            "pre_grinding_spec": "R15*R15*2.50(-0.02/-0.04)*14*1.50(+0.01/-0.01)",
            "product_shape_after": "tile_shape",
            "product_shape_before": "same_r_tile",
            "relief": "4-0.6",
        },
    )
    doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
    insp = inspect_release_doc(profile, machine, doc)
    assert insp["release_allowed"] is True
    audit = build_dimension_definition_point_audit_from_doc(doc, profile, machine)
    assert audit["all_dimensions_bound_to_geometry"] is True
    assert audit["all_required_roles_pass"] is True
    r_entries = [e for e in audit["dimensions"] if e["dimension_role"] == "R_form"]
    assert len(r_entries) == 2
    assert all(e["bound_to_geometry"] and e["point_error"] <= 0.001 for e in r_entries)
    if machine_id != "bed_618":
        assert audit["release_allowed"] is True


@pytest.mark.parametrize("machine_id", ("triple_single_down_up", "triple_double_down_up_up"))
def test_p1_14_block_to_bread_requires_width_tolerance_and_length_match(
    machine_id: str,
) -> None:
    # Missing width tolerance must raise ValueError (never TypeError or release_allowed=True)
    with pytest.raises(ValueError, match="公差"):
        _build_any_machine_profile(
            machine_id,
            {
                "finished_spec": "R30*30*22*3.20",
                "pre_grinding_spec": "30*22*3.35",
                "product_shape_after": "bread_shape",
                "product_shape_before": "rectangular_block",
                "relief": "4-1",
            },
        )
    # 15 mm length mismatch between preform and finished spec must raise ValueError
    # even when finished_spec_order is explicitly provided
    with pytest.raises(ValueError, match="长度"):
        _build_any_machine_profile(
            machine_id,
            {
                "finished_spec": "R20*15*8.00*2.20",
                "pre_grinding_spec": "30*8.00(-0.02/-0.04)*2.40(+0.01/-0.01)",
                "finished_spec_order": "radius_length_width_thickness",
                "product_shape_after": "bread_shape",
                "product_shape_before": "rectangular_block",
                "relief": "4-1",
            },
        )


@pytest.mark.parametrize("machine_id", ("triple_single_up_up", "triple_double_up_up_up"))
def test_p1_14_fixed_top_gap_thick_bread_dynamic_slot_base(
    machine_id: str,
    tmp_path: Path,
) -> None:
    machine, _, pre, profile, decision = _build_any_machine_profile(
        machine_id,
        {
            "finished_spec": "R25*30*10.0*14.8",
            "pre_grinding_spec": "30*10.0(-0.02/-0.04)*15.0(+0.01/-0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
    )
    # Expected slot_base = 27.0 - 3.0 - 15.12 = 8.88 mm
    assert profile.guide_spec.slot_base_height == pytest.approx(8.88)
    if machine.guide_sections == 2:
        res = DualGuideTemplateEngine(machine).write_debug_release_and_report(
            profile,
            pre,
            tmp_path / "thick_dual",
            input_rule=decision.as_dict(),
        )
        assert res["report"]["release_allowed"] is True
    else:
        doc = build_dxf_document(profile, output_mode="release", machine_config_override=machine)
        assert inspect_release_doc(profile, machine, doc)["release_allowed"] is True
        assert build_dimension_definition_point_audit_from_doc(doc, profile, machine)[
            "release_allowed"
        ] is True


def test_p1_14_dual_guide_slot_base_2_preserves_thickness_dims(tmp_path: Path) -> None:
    # guide_thickness = 21.88 + 0.12 = 22.00 -> slot_base = 27.0 - 3.0 - 22.00 = 2.00
    machine, _, pre, profile, decision = _build_any_machine_profile(
        "triple_double_up_up_up",
        {
            "finished_spec": "R30*35*10.0*21.70",
            "pre_grinding_spec": "35*10.0(-0.02/-0.04)*21.88(+0.01/-0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
    )
    assert profile.guide_spec.guide_thickness == pytest.approx(22.00)
    assert profile.guide_spec.slot_base_height == pytest.approx(2.00)
    res = DualGuideTemplateEngine(machine).write_debug_release_and_report(
        profile,
        pre,
        tmp_path / "slot_base_2",
        input_rule=decision.as_dict(),
    )
    assert res["report"]["release_allowed"] is True
    doc = ezdxf.readfile(res["release_dxf"])
    thick_dims = [
        d
        for d in doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) == SECTION_GUIDE_THICKNESS
    ]
    assert len(thick_dims) == 2
