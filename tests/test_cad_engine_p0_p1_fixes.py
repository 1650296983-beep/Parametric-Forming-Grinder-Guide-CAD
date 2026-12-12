from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path

import ezdxf
import pytest

from src.block_geometry import (
    BlockReliefGeometryError,
    build_block_guide_section,
    validate_section_cavity_geometry,
)
from src.dimension_layout import (
    find_dimension_text_overlaps,
    resolve_dimension_text_overlaps,
)
from src.dual_guide_engine import (
    DualGuideTemplateEngine,
    _audit_dual_main_arc_sweeps,
)
from src.dual_guide_input import build_dual_guide_profile_from_input
from src.dual_guide_release_audit import (
    build_dimension_definition_point_audit,
    build_dimension_definition_point_audit_from_doc,
)
from src.dxf_writer import build_dxf_document, write_dxf
from src.generate_machine import _build_profile
from src.geometry import build_block_to_tile_section, build_tile_section
from src.groove_profile import determine_groove_profile
from src.guide_design_input import build_single_guide_profile_from_input
from src.inspection import inspect_release_doc, inspect_release_dxf
from src.machine_config import load_machine_config
from src.side_view_validator import write_side_view_report
from src.spec_parser import (
    ProductPreFormTolerance,
    ReliefSpec,
    parse_block_spec,
    parse_company_tile_spec,
    parse_relief_spec,
)
from src.validation_report import (
    build_audit_summary,
    build_validation_report_payload,
    validation_failure_message,
)


def _single_input(
    machine_id: str,
    first_wheel_side: str,
    *,
    finished_spec: str,
    pre_grinding_spec: str,
    before: str,
    after: str,
    relief: str = "4-1",
) -> dict[str, object]:
    machine = load_machine_config(machine_id)
    return {
        "machine_type": machine.machine_id,
        "guide_rail_type": machine.guide_type,
        "wheel_sequence": list(machine.wheel_positions),
        "first_wheel_side": first_wheel_side,
        "template_coordinate_system": machine.template_coordinate_system,
        "finished_spec": finished_spec,
        "pre_grinding_spec": pre_grinding_spec,
        "product_shape_before": before,
        "product_shape_after": after,
        "relief": relief,
    }


@pytest.mark.parametrize("wheel_radius", (60.0, 100.0))
def test_bed_618_custom_wheel_radius_outer_connectors_closed(tmp_path, wheel_radius):
    machine = replace(load_machine_config("bed_618"), wheel_radius=wheel_radius)
    _, _, profile, _ = build_single_guide_profile_from_input(
        _single_input(
            "bed_618",
            "upper",
            finished_spec="R17.45*R15.8*6.20(-0.02/-0.04)*15.5*1.65",
            pre_grinding_spec="R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            before="same_r_tile",
            after="tile",
        ),
        machine,
    )
    release_dxf = tmp_path / f"bed_618_r{wheel_radius:g}.dxf"
    write_dxf(
        profile,
        release_dxf,
        output_mode="release",
        machine_id="bed_618",
        machine_config_override=machine,
    )

    inspection = inspect_release_dxf(profile, machine, release_dxf)
    checks = {c["name"]: c for c in inspection["checks"]}
    assert checks["side_wheel_arc_outer_connectivity"]["ok"] is True
    assert checks["side_wheel_arc_outer_connectivity"]["details"]["max_endpoint_gap"] <= 0.001
    assert inspection["release_allowed"] is True

    dim_audit = build_dimension_definition_point_audit(release_dxf, profile, machine)
    assert dim_audit["release_allowed"] is True


def test_side_view_validator_respects_custom_wheel_radius(tmp_path):
    machine = replace(load_machine_config("double_head_up_down"), wheel_radius=60.0)
    spec = parse_company_tile_spec("R17.45*R15.8*6.20(-0.02/-0.04)*15.5*1.65")
    profile = build_tile_section(spec)
    dxf_path = tmp_path / "r60.dxf"
    report_path = tmp_path / "side_report.txt"
    write_dxf(
        profile,
        dxf_path,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
    )
    write_side_view_report(
        profile,
        report_path,
        dxf_path=dxf_path,
        output_mode="release",
        wheel_radius=60.0,
    )
    text = report_path.read_text(encoding="utf-8")
    assert "R80_unchanged: PASS" in text
    assert "R80_arc_count_matches_template: PASS" in text


@pytest.mark.parametrize("wheel_radius", (100.0, 110.0))
def test_triple_double_up_up_up_large_wheel_radius_no_cross_section_collision(
    tmp_path,
    wheel_radius,
):
    machine = replace(
        load_machine_config("triple_double_up_up_up"),
        wheel_radius=wheel_radius,
    )
    _, pre_spec, profile, decision = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R40.75*30*22*3.3",
            "pre_grinding_spec": "30*22(-0.10/-0.12)*3.35(+0.01/-0.01)",
            "finished_product_shape": "bread",
            "pre_grinding_shape": "block",
            "guide_profile_source": "pre_grinding_spec_rectangular_envelope",
            "relief": "4-1",
        },
        machine,
    )
    engine = DualGuideTemplateEngine(machine)
    result = engine.write_debug_release_and_report(
        profile,
        pre_spec,
        tmp_path / f"r{wheel_radius:g}",
        input_rule={**decision.as_dict(), "input_rule_valid": True},
    )
    assert result["report"]["release_allowed"] is True
    assert result["report"]["wheel_notch_geometry_audit"]["release_allowed"] is True


def test_narrow_block_to_tile_with_small_relief_rejected():
    with pytest.raises(BlockReliefGeometryError, match="中心固定 R0.50"):
        build_block_to_tile_section(
            parse_company_tile_spec("R15.9*R14.25*2.2*12.4*1.65", require_chord_tolerance=False),
            parse_block_spec("12.4*2.18(-0.02/-0.04)*1.96(+0.01/-0.01)"),
            relief=parse_relief_spec("4-0.6"),
            center_opening=2.0,
            arc_side="lower",
        )


def test_block_to_tile_slot_width_exceeds_2r_raises_clean_error_not_math_domain():
    with pytest.raises(BlockReliefGeometryError, match="2 \\* R_form"):
        build_block_to_tile_section(
            parse_company_tile_spec("R3.0*R2.5*4.8*12.4*1.65", require_chord_tolerance=False),
            parse_block_spec("12.4*5.97(+0.01/-0.01)*1.96(+0.01/-0.01)"),
            relief=parse_relief_spec("4-1"),
            center_opening=2.0,
            arc_side="lower",
        )


def test_thin_and_narrow_same_r_tile_rejected_before_dxf():
    with pytest.raises(BlockReliefGeometryError, match="导轨厚度 0.88 mm"):
        build_tile_section(
            parse_company_tile_spec("R17.45*R17.45*6.20(-0.02/-0.04)*15.5*0.70")
        )

    with pytest.raises(BlockReliefGeometryError, match="槽宽 1.92 mm"):
        build_tile_section(
            parse_company_tile_spec("R3.5*R3.5*1.89(-0.00/-0.02)*14*1.9"),
            relief=parse_relief_spec("4-0.6"),
        )


def test_bed_618_tall_cavity_protrusion_rejected_across_topologies():
    machine = load_machine_config("bed_618")
    with pytest.raises(BlockReliefGeometryError, match="导轨外框高度 27.00 mm"):
        build_block_guide_section(
            parse_block_spec("15*6(-0.01/-0.02)*5.65(+0.01/-0.01)"),
            slot_reference="width",
            slot_base_height=machine.section_slot_base_height,
        )

    with pytest.raises(BlockReliefGeometryError, match="导轨外框高度 27.00 mm"):
        build_tile_section(
            parse_company_tile_spec("R17.45*R17.45*6.20(-0.02/-0.04)*15.5*5.65"),
            slot_base_height=machine.section_slot_base_height,
        )

    with pytest.raises(BlockReliefGeometryError, match="导轨外框高度 27.00 mm"):
        build_block_to_tile_section(
            parse_company_tile_spec("R17.45*R15.8*6.20*15.5*5.65", require_chord_tolerance=False),
            parse_block_spec("15.5*6.20(-0.02/-0.04)*5.65(+0.01/-0.01)"),
            slot_base_height=machine.section_slot_base_height,
            arc_side="upper",
        )


def test_dual_guide_narrow_same_r_tile_guide_thickness_inside_slot(tmp_path):
    machine = load_machine_config("triple_double_down_up_up")
    _, pre_spec, profile, decision = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R10*R10*2.60(-0.02/-0.04)*15*2.0",
            "pre_grinding_spec": "R10*R10*2.60(-0.02/-0.04)*15*2.0",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "same_r_tile",
            "guide_profile_source": "pre_grinding_spec",
            "relief": "4-0.6",
        },
        machine,
    )
    engine = DualGuideTemplateEngine(machine)
    result = engine.write_debug_release_and_report(
        profile,
        pre_spec,
        tmp_path / "dual_narrow",
        input_rule={**decision.as_dict(), "input_rule_valid": True},
    )
    assert result["report"]["release_allowed"] is True
    audit = result["report"]["dimension_definition_point_audit"]
    thickness_dims = [
        d for d in audit["dimensions"] if d["dimension_role"] == "guide_thickness"
    ]
    assert len(thickness_dims) == 2
    for dim in thickness_dims:
        assert dim["bound_to_geometry"] is True
        assert dim["binding_mode"] == "entity_point"
        assert dim["point_error"] <= 0.001


def test_old_parametric_geometry_absent_blocks_stale_entity_at_real_frame():
    machine = load_machine_config("triple_single_down_up")
    _, _, profile, _ = build_single_guide_profile_from_input(
        _single_input(
            "triple_single_down_up",
            "lower",
            finished_spec="R15.9*R14.25*5.6*12.4*1.65",
            pre_grinding_spec="12.4*5.6(-0.035/-0.055)*1.96(+0.01/-0.01)",
            before="block",
            after="tile",
        ),
        machine,
    )
    doc = build_dxf_document(profile, output_mode="release", machine_id=machine.machine_id)
    healthy = inspect_release_doc(profile, machine, doc)
    assert healthy["release_allowed"] is True

    # Tamper: inject stale relief arc + line at real section coordinates on FIXED_TEMPLATE.
    msp = doc.modelspace()
    msp.add_arc((3241.35, 48.0), 0.5, 0.0, 180.0, dxfattribs={"layer": "FIXED_TEMPLATE"})
    msp.add_line((3240.0, 48.0), (3242.0, 48.0), dxfattribs={"layer": "FIXED_TEMPLATE"})

    tampered = inspect_release_doc(profile, machine, doc)
    checks = {c["name"]: c for c in tampered["checks"]}
    assert checks["old_parametric_geometry_absent"]["ok"] is False
    assert checks["old_parametric_geometry_absent"]["details"]["residue_count"] >= 2
    assert tampered["release_allowed"] is False


def test_same_r_tile_main_arc_sweep_tamper_blocked_single_and_dual():
    # Single-guide same_r_tile
    m_single = load_machine_config("double_head_up_down")
    _, _, prof_s, _ = build_single_guide_profile_from_input(
        _single_input(
            "double_head_up_down",
            "upper",
            finished_spec="R17.45*R15.8*6.20(-0.02/-0.04)*15.5*1.65",
            pre_grinding_spec="R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            before="same_r_tile",
            after="tile",
        ),
        m_single,
    )
    doc_s = build_dxf_document(prof_s, output_mode="release", machine_id=m_single.machine_id)
    main_arc = next(
        arc
        for arc in doc_s.modelspace().query('ARC[layer=="PARAM_SLOT"]')
        if abs(float(arc.dxf.radius) - prof_s.forming_spec.R_form) <= 0.001
    )
    main_arc.dxf.start_angle, main_arc.dxf.end_angle = (
        main_arc.dxf.end_angle,
        main_arc.dxf.start_angle,
    )
    tampered_s = inspect_release_doc(prof_s, m_single, doc_s)
    checks_s = {c["name"]: c for c in tampered_s["checks"]}
    assert checks_s["block_to_tile_main_arc_sweeps"]["ok"] is False
    assert tampered_s["release_allowed"] is False

    # Dual-guide same_r_tile
    m_dual = load_machine_config("triple_double_down_up_up")
    _, _, prof_d, _ = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            "pre_grinding_spec": "R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "same_r_tile",
            "guide_profile_source": "pre_grinding_spec",
        },
        m_dual,
    )
    doc_d = DualGuideTemplateEngine(m_dual).build_dxf_document(prof_d, output_mode="release")
    assert _audit_dual_main_arc_sweeps(doc_d.modelspace(), prof_d, expected_sections=2)["release_allowed"] is True
    main_arc_d = next(
        arc
        for arc in doc_d.modelspace().query('ARC[layer=="PARAM_SLOT"]')
        if abs(float(arc.dxf.radius) - prof_d.forming_spec.R_form) <= 0.001
    )
    main_arc_d.dxf.start_angle, main_arc_d.dxf.end_angle = (
        main_arc_d.dxf.end_angle,
        main_arc_d.dxf.start_angle,
    )
    assert _audit_dual_main_arc_sweeps(doc_d.modelspace(), prof_d, expected_sections=2)["release_allowed"] is False


def test_detached_bed_618_wheel_arc_outer_connector_blocked():
    machine = load_machine_config("bed_618")
    _, _, profile, _ = build_single_guide_profile_from_input(
        _single_input(
            "bed_618",
            "upper",
            finished_spec="R17.45*R15.8*6.20(-0.02/-0.04)*15.5*1.65",
            pre_grinding_spec="R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            before="same_r_tile",
            after="tile",
        ),
        machine,
    )
    doc = build_dxf_document(profile, output_mode="release", machine_id=machine.machine_id)
    arc = next(
        a
        for a in doc.modelspace().query('ARC[layer=="SIDE_TEMPLATE"]')
        if abs(float(a.dxf.radius) - 80.0) <= 0.001
    )
    # Tamper: detach a top connector line endpoint by 2 mm.
    for line in doc.modelspace().query('LINE[layer=="SIDE_TEMPLATE"]'):
        if line.dxf.end.distance(arc.start_point) <= 0.01:
            line.dxf.end = (line.dxf.end.x - 2.0, line.dxf.end.y, line.dxf.end.z)
            break
        if line.dxf.start.distance(arc.start_point) <= 0.01:
            line.dxf.start = (line.dxf.start.x - 2.0, line.dxf.start.y, line.dxf.start.z)
            break
    tampered = inspect_release_doc(profile, machine, doc)
    checks = {c["name"]: c for c in tampered["checks"]}
    assert checks["side_wheel_arc_outer_connectivity"]["ok"] is False
    assert tampered["release_allowed"] is False


def test_lower_wheel_notch_safety_checks_block_guide_section_and_missing_datums_no_crash():
    machine = load_machine_config("triple_single_down_up")
    _, _, profile, _ = build_single_guide_profile_from_input(
        _single_input(
            "triple_single_down_up",
            "lower",
            finished_spec="R40.75*30*22*3.3",
            pre_grinding_spec="30*22(-0.10/-0.12)*3.35(+0.01/-0.01)",
            before="block",
            after="bread",
        ),
        machine,
    )
    doc = build_dxf_document(profile, output_mode="release", machine_id=machine.machine_id)
    healthy = inspect_release_doc(profile, machine, doc)
    checks = {c["name"]: c for c in healthy["checks"]}
    assert "lower_wheel_notch_safety" in checks
    assert checks["lower_wheel_notch_safety"]["ok"] is True

    # Delete all PARAM_SLOT lines: must return failed InspectionCheck, NOT uncaught ValueError.
    for entity in list(doc.modelspace().query('LINE[layer=="PARAM_SLOT"]')):
        doc.modelspace().delete_entity(entity)
    broken = inspect_release_doc(profile, machine, doc)
    broken_checks = {c["name"]: c for c in broken["checks"]}
    assert broken_checks["required_dimension_roles"]["ok"] is False
    assert broken["release_allowed"] is False


@pytest.mark.parametrize("machine_id", ("triple_double_down_up_up", "triple_double_up_up_up"))
def test_dual_guide_r_form_counts_and_leader_tamper_gate(machine_id):
    machine = load_machine_config(machine_id)
    engine = DualGuideTemplateEngine(machine)

    # 1) block_to_tile -> exact 2 R_form dims
    _, _, prof_tile, _ = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R15.9*R14.25*5.6*12.4*1.65",
            "pre_grinding_spec": "12.4*5.6(-0.035/-0.055)*1.96(+0.01/-0.01)",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "block",
            "guide_profile_source": "finished_product_big_r_with_pre_grinding_block",
        },
        machine,
    )
    doc_tile = engine.build_dxf_document(prof_tile, output_mode="release")
    aud_tile = build_dimension_definition_point_audit_from_doc(doc_tile, prof_tile, machine)
    assert aud_tile["release_allowed"] is True
    assert aud_tile["required_roles"]["R_form"]["actual_count"] == 2
    assert aud_tile["required_roles"]["R_form"]["minimum_count"] == 2

    # Tamper: delete one R_form dim -> fails release
    r_dim = next(
        d
        for d in doc_tile.modelspace().query("DIMENSION")
        if (d.dxf.text or "").startswith("R15.90")
    )
    doc_tile.modelspace().delete_entity(r_dim)
    aud_missing = build_dimension_definition_point_audit_from_doc(doc_tile, prof_tile, machine)
    assert aud_missing["required_roles"]["R_form"]["status"] == "FAIL"
    assert aud_missing["release_allowed"] is False

    # 2) same_r_tile -> exact 4 R_form dims
    _, _, prof_samer, _ = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            "pre_grinding_spec": "R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "same_r_tile",
            "guide_profile_source": "pre_grinding_spec",
        },
        machine,
    )
    doc_samer = engine.build_dxf_document(prof_samer, output_mode="release")
    aud_samer = build_dimension_definition_point_audit_from_doc(doc_samer, prof_samer, machine)
    assert aud_samer["release_allowed"] is True
    assert aud_samer["required_roles"]["R_form"]["actual_count"] == 4
    assert aud_samer["required_roles"]["R_form"]["minimum_count"] == 4
    for entry in aud_samer["dimensions"]:
        if entry["dimension_role"] == "R_form":
            assert entry["annotation_block_bound"] is True


def test_rounded_slot_virtual_datum_rejects_out_of_slot_guide_thickness():
    machine = load_machine_config("triple_double_down_up_up")
    _, _, profile, _ = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R10*R10*2.60(-0.02/-0.04)*15*2.0",
            "pre_grinding_spec": "R10*R10*2.60(-0.02/-0.04)*15*2.0",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "same_r_tile",
            "guide_profile_source": "pre_grinding_spec",
            "relief": "4-0.6",
        },
        machine,
    )
    doc = DualGuideTemplateEngine(machine).build_dxf_document(profile, output_mode="release")
    thickness_dim = next(
        d
        for d in doc.modelspace().query("DIMENSION")
        if d.dxf.text == f"{profile.guide_spec.guide_thickness:.2f}"
    )
    # Tamper: shift guide_thickness defpoints 0.25 mm outside the right slot wall (into solid steel)
    half_slot = profile.guide_spec.guide_slot_width / 2.0
    p2 = thickness_dim.dxf.defpoint2
    p3 = thickness_dim.dxf.defpoint3
    out_x = 3242.768 + half_slot + 0.15
    thickness_dim.dxf.defpoint2 = (out_x, p2.y, p2.z)
    thickness_dim.dxf.defpoint3 = (out_x, p3.y, p3.z)

    audit = build_dimension_definition_point_audit_from_doc(doc, profile, machine)
    assert audit["release_allowed"] is False


def test_spec_parser_symmetric_tolerance_and_rejections():
    tile_sym = parse_company_tile_spec("R17.45*R15.8*6.20(±0.02)*15.5*1.65(+-0.01)")
    assert tile_sym.chord_width_tolerance_upper == pytest.approx(0.02)
    assert tile_sym.chord_width_tolerance_lower == pytest.approx(-0.02)
    assert tile_sym.thickness_tolerance_upper == pytest.approx(0.01)
    assert tile_sym.thickness_tolerance_lower == pytest.approx(-0.01)

    block_sym = parse_block_spec("12.4（±0.05）*5.6(+/-0.015)*1.96(±0.01)")
    assert block_sym.length_tolerance_upper == pytest.approx(0.05)
    assert block_sym.length_tolerance_lower == pytest.approx(-0.05)
    assert block_sym.width_tolerance_upper == pytest.approx(0.015)
    assert block_sym.width_tolerance_lower == pytest.approx(-0.015)
    assert block_sym.thickness_tolerance_upper == pytest.approx(0.01)
    assert block_sym.thickness_tolerance_lower == pytest.approx(-0.01)

    with pytest.raises(ValueError, match="不能小于下公差"):
        parse_company_tile_spec("R17.45*R15.8*6.20(-0.04/-0.02)*15.5*1.65")
    with pytest.raises(ValueError, match="不能小于下公差"):
        parse_block_spec("12.4*5.6(-0.05/-0.02)*1.96(+0.01/-0.01)")
    with pytest.raises(ValueError, match="不能小于下公差"):
        ProductPreFormTolerance(upper=-0.04, lower=-0.02)
    with pytest.raises(ValueError, match="必须大于 0"):
        parse_block_spec("12.4*1.0(+0.0/-1.5)*1.96(+0.01/-0.01)")
    with pytest.raises(ValueError, match="必须为 4"):
        parse_relief_spec("2-1")
    with pytest.raises(ValueError, match="必须为 4"):
        ReliefSpec(relief_count=6, relief_size=1.0)


def test_groove_profile_upper_arc_large_inner_radius_uses_standard_datum():
    upper_decision = determine_groove_profile(
        product_shape_before="rectangular_block",
        product_shape_after="tile_shape",
        finished_radius_count=2,
        machine_type="double_head_up_up",
        guide_rail_type="single_guide",
        wheel_sequence=("上", "上"),
        template_rules={},
        finished_radii=(9.25, 32.95),
        first_wheel_side="upper",
    )
    assert upper_decision.arc_side == "upper"
    assert upper_decision.arc_center_side == "lower"
    assert (
        upper_decision.dimension_source["guide_thickness_reference"]
        == "standard_cavity_base_datum"
    )

    lower_decision = determine_groove_profile(
        product_shape_before="rectangular_block",
        product_shape_after="tile_shape",
        finished_radius_count=2,
        machine_type="triple_single_down_up",
        guide_rail_type="single_guide",
        wheel_sequence=("下", "上"),
        template_rules={},
        finished_radii=(9.25, 32.95),
        first_wheel_side="lower",
    )
    assert lower_decision.arc_side == "lower"
    assert lower_decision.arc_center_side == "lower"
    assert (
        lower_decision.dimension_source["guide_thickness_reference"]
        == "narrowest_gap_between_arc_apex_and_opposing_plane"
    )


def test_dual_guide_input_canonical_aliases_and_bread_order_disambiguation():
    machine = load_machine_config("triple_double_up_up_up")
    finished, pre, profile, decision = build_dual_guide_profile_from_input(
        {
            "finished_spec": "R16.7*19*40*2.5",
            "pre_grinding_spec": "40*19(±0.01)*2.55(±0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "machine_type": "triple_double_up_up_up",
            "first_wheel_side": "upper",
            "relief": "4-1",
        },
        machine,
    )
    assert finished.length == pytest.approx(40.0)
    assert finished.chord_width == pytest.approx(19.0)
    assert decision.finished_spec_order == "radius_width_length_thickness"
    assert profile.guide_spec.guide_slot_width == pytest.approx(19.04)

    with pytest.raises(ValueError, match="first_wheel_side"):
        build_dual_guide_profile_from_input(
            {
                "finished_spec": "R16.7*19*40*2.5",
                "pre_grinding_spec": "40*19(±0.01)*2.55(±0.01)",
                "product_shape_after": "bread_shape",
                "product_shape_before": "rectangular_block",
                "first_wheel_side": "lower",
            },
            machine,
        )


def test_generate_machine_cli_preform_spec_large_inner_r_and_opening_cap():
    m_down_up = load_machine_config("triple_single_down_up")
    _, prof_flip = _build_profile(
        "R9.25*R32.95*6.8*33*2.5",
        tolerance=None,
        relief=parse_relief_spec("4-1"),
        slot_reference="width",
        block_slot_clearance=0.05,
        machine=m_down_up,
        preform_spec="33*6.8(-0.02/-0.04)*2.7(+0.01/-0.01)",
    )
    assert prof_flip.arc_side == "lower"
    assert prof_flip.arc_center_side == "lower"

    m_up_down = load_machine_config("double_head_up_down")
    _, prof_block = _build_profile(
        "15*8(-0.02/-0.04)*2.0",
        tolerance=None,
        relief=parse_relief_spec("4-1"),
        slot_reference="width",
        block_slot_clearance=0.05,
        machine=m_up_down,
        block_outer_width=m_up_down.block_outer_width,
    )
    assert prof_block.guide_spec.center_offset == pytest.approx(1.5)
    assert prof_block.guide_spec.center_opening == pytest.approx(1.5)


def test_build_audit_summary_and_failure_message_single_and_dual(tmp_path):
    # Single-guide passed report
    m_s = load_machine_config("triple_single_down_up")
    spec_s, _, prof_s, dec_s = build_single_guide_profile_from_input(
        _single_input(
            "triple_single_down_up",
            "lower",
            finished_spec="R15.9*R14.25*5.6*12.4*1.65",
            pre_grinding_spec="12.4*5.6(-0.035/-0.055)*1.96(+0.01/-0.01)",
            before="block",
            after="tile",
        ),
        m_s,
    )
    doc_s = build_dxf_document(prof_s, output_mode="release", machine_id=m_s.machine_id)
    dim_aud_s = build_dimension_definition_point_audit_from_doc(doc_s, prof_s, m_s)
    rep_s = build_validation_report_payload(
        prof_s,
        spec_s,
        m_s,
        debug_dxf=tmp_path / "d.dxf",
        release_dxf=tmp_path / "r.dxf",
        preview_png=tmp_path / "p.png",
        input_rule=dec_s.as_dict(),
        dimension_definition_point_audit=dim_aud_s,
        release_doc=doc_s,
    )
    summary_s = build_audit_summary(rep_s)
    assert set(summary_s.keys()) == {
        "release_allowed",
        "contour_closed",
        "layers_clean",
        "dimensions_bound",
        "dimension_total",
        "dimension_failed",
        "max_point_error_mm",
        "failure_reasons",
    }
    assert summary_s["release_allowed"] is True
    assert summary_s["contour_closed"] is True
    assert summary_s["layers_clean"] is True
    assert summary_s["dimensions_bound"] is True
    assert summary_s["dimension_total"] > 0
    assert summary_s["dimension_failed"] == 0
    assert summary_s["failure_reasons"] == []

    # Dual-guide passed + simulated failed report
    m_d = load_machine_config("triple_double_down_up_up")
    _, pre_d, prof_d, dec_d = build_dual_guide_profile_from_input(
        {
            "finished_product_spec": "R15.9*R14.25*5.6*12.4*1.65",
            "pre_grinding_spec": "12.4*5.6(-0.035/-0.055)*1.96(+0.01/-0.01)",
            "finished_product_shape": "tile",
            "pre_grinding_shape": "block",
            "guide_profile_source": "finished_product_big_r_with_pre_grinding_block",
        },
        m_d,
    )
    res_d = DualGuideTemplateEngine(m_d).write_debug_release_and_report(
        prof_d,
        pre_d,
        tmp_path / "dual_ok",
        input_rule={**dec_d.as_dict(), "input_rule_valid": True},
    )
    summary_d = build_audit_summary(res_d["report"])
    assert summary_d["release_allowed"] is True
    assert summary_d["contour_closed"] is True
    assert summary_d["layers_clean"] is True
    assert summary_d["dimensions_bound"] is True
    assert summary_d["failure_reasons"] == []

    failed_dual = dict(res_d["report"])
    failed_dual["release_allowed"] = False
    failed_dual["section_contour_closure_audit"] = {
        "release_allowed": False,
        "actual_section_count": 1,
        "expected_section_count": 2,
    }
    msg = validation_failure_message(failed_dual)
    assert "完整 DXF 校验未通过" in msg
    assert "截面型腔轮廓未严格闭合" in msg


def test_in_memory_build_dxf_document_matches_disk_audit(tmp_path):
    machine = load_machine_config("double_head_up_down")
    _, _, profile, _ = build_single_guide_profile_from_input(
        _single_input(
            "double_head_up_down",
            "upper",
            finished_spec="R17.45*R15.8*6.20(-0.02/-0.04)*15.5*1.65",
            pre_grinding_spec="R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65",
            before="same_r_tile",
            after="tile",
        ),
        machine,
    )
    doc = build_dxf_document(profile, output_mode="release", machine_id=machine.machine_id)
    dxf_path = tmp_path / "disk.dxf"
    doc.saveas(dxf_path)

    mem_insp = inspect_release_doc(profile, machine, doc, dxf_path=dxf_path)
    disk_insp = inspect_release_dxf(profile, machine, dxf_path)
    assert mem_insp == disk_insp

    mem_aud = build_dimension_definition_point_audit_from_doc(doc, profile, machine, dxf_path=dxf_path)
    disk_aud = build_dimension_definition_point_audit(dxf_path, profile, machine)
    assert mem_aud == disk_aud


def test_radial_dimension_layout_moves_leader_with_text():
    from src.dimension_writer import sync_aligned_radius_block

    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    d1 = msp.add_radius_dim(center=(0, 0), radius=10, angle=30, location=(14, 8), text="4-R0.50")
    d1.render()
    d2 = msp.add_radius_dim(center=(0, 1), radius=10, angle=30, location=(14, 8.5), text="2-R0.50")
    d2.render()
    # Sync both into our production external-leader + SOLID arrow geometry.
    for dim_ov, target, leader_end, text_mid in (
        (d1, (8.66, 5.0), (16.0, 8.0), (14.0, 8.0)),
        (d2, (8.66, 6.0), (16.0, 8.5), (14.0, 8.5)),
    ):
        dim_ov.dimension.dxf.defpoint4 = (target[0], target[1], 0.0)
        blk = doc.blocks[dim_ov.dimension.dxf.geometry]
        blk.add_solid([target, (target[0] + 1.0, target[1] + 0.2), (target[0] + 1.0, target[1] - 0.2)])
        sync_aligned_radius_block(dim_ov.dimension, target, leader_end, text_mid, 22.0)

    orig_defpoints = {
        dim.dxf.handle: (tuple(dim.dxf.defpoint), tuple(dim.dxf.defpoint4))
        for dim in msp.query("DIMENSION")
    }
    assert find_dimension_text_overlaps(doc)
    res = resolve_dimension_text_overlaps(doc)
    assert res["release_allowed"] is True
    assert res["moves"]
    for move in res["moves"]:
        dim = msp.query(f'DIMENSION[handle=="{move["handle"]}"]')[0]
        # defpoint & defpoint4 stay pinned to the arc
        assert tuple(dim.dxf.defpoint) == orig_defpoints[dim.dxf.handle][0]
        assert tuple(dim.dxf.defpoint4) == orig_defpoints[dim.dxf.handle][1]
        # GB/T 4458.4 dogleg: 1 SOLID arrow pinned at defpoint4 + slanted leader + horizontal shelf under text
        text_y = float(dim.dxf.text_midpoint.y)
        target_x, target_y = float(dim.dxf.defpoint4.x), float(dim.dxf.defpoint4.y)
        block_lines = list(doc.blocks[dim.dxf.geometry].query("LINE"))
        assert len(block_lines) == 2
        solids = list(doc.blocks[dim.dxf.geometry].query("SOLID"))
        assert len(solids) == 1
        assert math.hypot(float(solids[0].dxf.vtx0.x) - target_x, float(solids[0].dxf.vtx0.y) - target_y) <= 0.01
        horiz_shelves = [
            ln for ln in block_lines
            if abs(float(ln.dxf.start.y) - float(ln.dxf.end.y)) <= 1e-4
        ]
        assert len(horiz_shelves) == 1
        assert float(horiz_shelves[0].dxf.start.y) < text_y
        assert abs(text_y - float(horiz_shelves[0].dxf.start.y)) <= 3.5
