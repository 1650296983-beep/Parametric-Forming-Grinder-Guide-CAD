from dataclasses import replace
from math import sqrt

import ezdxf
import pytest

from src.block_geometry import build_block_guide_section
from src.global_rules import HIGH_REQUIREMENT_THICKNESS_CLEARANCE, wheel_notch_opening_limit
from src.dxf_writer import write_dxf
from src.side_view import build_side_view_geometry
from src.machine_config import load_machine_config
from src.guide_design_input import build_single_guide_profile_from_input
from src.spec_parser import parse_block_spec


def test_double_head_up_up_block_spec_uses_selected_slot_reference(tmp_path):
    machine = load_machine_config("double_head_up_up")
    spec = replace(
        parse_block_spec("8.94*3*2"),
        length_tolerance_upper=0.02,
        length_tolerance_lower=0.02,
    )
    profile = build_block_guide_section(
        spec,
        slot_reference="length",
        slot_clearance=0.05,
        thickness_clearance_mid=HIGH_REQUIREMENT_THICKNESS_CLEARANCE,
    )
    side = build_side_view_geometry(profile, layout=machine.side_layout)
    release_path = tmp_path / "block_release.dxf"

    write_dxf(profile, release_path, output_mode="release", machine_id="double_head_up_up")
    doc = ezdxf.readfile(release_path)
    measurements = _dimension_measurements_by_text(doc)

    assert profile.guide_spec.guide_slot_width == pytest.approx(9.01)
    assert profile.guide_spec.guide_thickness == pytest.approx(2.09)
    assert machine.section_slot_base_height == pytest.approx(12.0)
    assert side.derived.side_projected_slot_height == pytest.approx(12.0)
    expected_opening = wheel_notch_opening_limit(spec.length)
    expected_cut_in = 80.0 - sqrt(80.0**2 - (expected_opening / 2.0) ** 2)
    assert side.derived.guide_thickness == pytest.approx(
        profile.guide_spec.guide_thickness
    )
    assert side.derived.side_clearance_height == pytest.approx(
        profile.guide_spec.outer_height
        - 12.0
        - profile.guide_spec.guide_thickness
        + expected_cut_in
    )
    assert measurements["9.01±0.01"][0] == pytest.approx(9.01)
    assert measurements["2.09"][0] == pytest.approx(2.09)
    assert measurements["2-<>"][0] == pytest.approx(0.5)
    assert measurements["4-<>"][0] == pytest.approx(1.0)
    clearance_label = f"{side.derived.side_clearance_height:.2f}"
    assert measurements[clearance_label] == pytest.approx(
        [side.derived.side_clearance_height] * 2
    )
    assert measurements["12.00"][0] == pytest.approx(12.0)
    section_base_dim = next(
        dim for dim in doc.modelspace().query("DIMENSION")
        if dim.dxf.layer == "DIMENSION" and dim.dxf.text == "12.00"
    )
    assert section_base_dim.dxf.defpoint3.y - section_base_dim.dxf.defpoint2.y == pytest.approx(12.0)
    assert section_base_dim.dxf.defpoint3.y == pytest.approx(
        min(line.dxf.start.y for line in doc.modelspace().query("LINE")
            if line.dxf.layer == "PARAM_SLOT" and line.dxf.start.y == pytest.approx(line.dxf.end.y))
    )
    assert _section_dimension_block_text(doc, "9.01±0.01").startswith("9.01{\\H0.7x;\\S+0.01^ -0.01;}")

    r80_centers = [
        entity.dxf.center
        for entity in doc.modelspace()
        if entity.dxf.layer == "SIDE_TEMPLATE"
        and entity.dxftype() == "ARC"
        and entity.dxf.radius == pytest.approx(80.0)
    ]
    assert len(r80_centers) == 2
    assert r80_centers[0].y == pytest.approx(r80_centers[1].y)
    assert r80_centers[0].y - 80.0 == pytest.approx(
        machine.side_layout.upper_y - side.derived.side_clearance_height
    )
    _assert_r80_top_gaps_match_arcs(doc, machine.side_layout.upper_y)
    _assert_section_has_standard_2mm_neck(doc)
    assert not any("DEBUG" in entity.dxf.layer for entity in doc.modelspace())


@pytest.mark.parametrize("reference,raw", [
    ("length", "9.1*4*3"),
    ("length", "9.1*4(+0.01/-0.01)*3"),
    ("width", "9.1(+0.01/-0.01)*4*3"),
])
def test_block_slot_rejects_missing_reference_tolerance(reference, raw):
    with pytest.raises(ValueError, match="上下公差"):
        build_block_guide_section(parse_block_spec(raw), slot_reference=reference)


def test_block_slot_accepts_explicit_zero_tolerance():
    spec = parse_block_spec("9.1(+0/0)*4*3")
    profile = build_block_guide_section(spec, slot_reference="length", slot_clearance=0.05)
    assert profile.guide_spec.guide_slot_width == pytest.approx(9.15)


def test_block_side_view_rejects_missing_machine_recipe():
    machine = load_machine_config("double_head_up_up")
    profile = build_block_guide_section(
        parse_block_spec("9.1(+0.01/-0.01)*4*3"),
        slot_reference="length",
        slot_clearance=0.05,
    )

    with pytest.raises(ValueError, match="Block side-view configuration is required"):
        build_side_view_geometry(
            profile,
            layout=replace(machine.side_layout, block_side_mode=None),
        )


def test_block_slot_width_uses_explicit_tolerance_average():
    spec = parse_block_spec("9.1*4(-0.02/-0.05)*3")
    profile = build_block_guide_section(spec, slot_reference="width", slot_clearance=0.05)

    assert profile.guide_spec.guide_slot_width == pytest.approx(4.02)


def test_block_guide_thickness_uses_asymmetric_preform_thickness_midpoint():
    spec = parse_block_spec("41*7(+0.01/-0.01)*1.7(+0.02/+0)")
    profile = build_block_guide_section(
        spec,
        slot_reference="width",
        slot_clearance=None,
        thickness_clearance_mid=0.12,
    )

    assert spec.thickness_mid == pytest.approx(1.71)
    assert profile.guide_spec.guide_thickness == pytest.approx(1.83)


def test_block_slot_width_uses_length_tolerance_for_length_reference():
    spec = parse_block_spec("9.02(-0.02/-0.05)*6*1.2")
    profile = build_block_guide_section(spec, slot_reference="length", slot_clearance=0.05)

    assert profile.guide_spec.preform_tolerance.upper == pytest.approx(-0.02)
    assert profile.guide_spec.preform_tolerance.lower == pytest.approx(-0.05)
    assert profile.guide_spec.guide_slot_width == pytest.approx(9.04)


def test_double_head_up_up_side_r80_closes_for_variable_thickness(tmp_path):
    machine = load_machine_config("double_head_up_up")
    spec = parse_block_spec("9.1(+0.01/-0.01)*4*3")
    profile = build_block_guide_section(
        spec,
        slot_reference="length",
        slot_clearance=0.05,
        thickness_clearance_mid=HIGH_REQUIREMENT_THICKNESS_CLEARANCE,
    )
    side = build_side_view_geometry(profile, layout=machine.side_layout)
    release_path = tmp_path / "block_9p1_release.dxf"

    write_dxf(profile, release_path, output_mode="release", machine_id="double_head_up_up")
    doc = ezdxf.readfile(release_path)

    expected_opening = wheel_notch_opening_limit(spec.length)
    expected_cut_in = 80.0 - sqrt(80.0**2 - (expected_opening / 2.0) ** 2)
    assert side.derived.side_clearance_height == pytest.approx(
        profile.guide_spec.outer_height
        - 12.0
        - profile.guide_spec.guide_thickness
        + expected_cut_in
    )
    _assert_r80_top_gaps_match_arcs(doc, machine.side_layout.upper_y)
    cavity_top_y = (
        machine.side_layout.lower_y
        + side.derived.side_projected_slot_height
        + profile.guide_spec.guide_thickness
    )
    cavity_top_lines = [
        entity
        for entity in doc.modelspace()
        if entity.dxf.layer == "SIDE_DERIVED"
        and entity.dxftype() == "LINE"
        and entity.dxf.start.y == pytest.approx(cavity_top_y, abs=0.001)
        and entity.dxf.end.y == pytest.approx(cavity_top_y, abs=0.001)
    ]
    assert len(cavity_top_lines) == 3


def test_double_head_up_up_same_r_tile_uses_12mm_base(tmp_path):
    machine = load_machine_config("double_head_up_up")
    _, _, profile, _ = build_single_guide_profile_from_input(
        {
            "machine_type": machine.machine_id,
            "guide_rail_type": machine.guide_type,
            "wheel_sequence": list(machine.wheel_positions),
            "first_wheel_side": "upper",
            "template_coordinate_system": machine.template_coordinate_system,
            "finished_spec": "R24*R21.8*8.5*15.4*2.2",
            "pre_grinding_spec": "R24*R24*8.53(+0.01/-0.01)*15.4*2.48",
            "product_shape_after": "tile_shape",
            "product_shape_before": "same_r_tile",
        },
        machine,
    )
    release = tmp_path / "same_r_tile.dxf"
    write_dxf(profile, release, output_mode="release", machine_id=machine.machine_id)
    dimensions = list(ezdxf.readfile(release).modelspace().query("DIMENSION"))
    base = next(dim for dim in dimensions if dim.dxf.layer == "DIMENSION" and dim.dxf.text == "12.00")

    assert profile.guide_spec.slot_base_height == pytest.approx(12.0)
    assert base.get_measurement() == pytest.approx(12.0)
    assert abs(base.dxf.defpoint3.y - base.dxf.defpoint2.y) == pytest.approx(12.0)
    assert not any(dim.dxf.text == "18.00" for dim in dimensions)


def _dimension_measurements_by_text(doc) -> dict[str, list[float]]:
    measurements = {}
    for dimension in doc.modelspace():
        if dimension.dxftype() == "DIMENSION" and dimension.dxf.text:
            measurements.setdefault(dimension.dxf.text, []).append(dimension.get_measurement())
    return measurements


def _section_dimension_block_text(doc, dxf_text: str) -> str:
    for dimension in doc.modelspace():
        if dimension.dxftype() != "DIMENSION" or dimension.dxf.text != dxf_text:
            continue
        if not dimension.dxf.hasattr("geometry") or dimension.dxf.geometry not in doc.blocks:
            return ""
        for entity in doc.blocks[dimension.dxf.geometry]:
            if entity.dxftype() == "TEXT":
                return entity.dxf.text
            if entity.dxftype() == "MTEXT":
                return entity.text
    return ""


def _assert_r80_top_gaps_match_arcs(doc, upper_y: float) -> None:
    arcs = [
        entity
        for entity in doc.modelspace()
        if entity.dxf.layer == "SIDE_TEMPLATE"
        and entity.dxftype() == "ARC"
        and entity.dxf.radius == pytest.approx(80.0)
    ]
    top_line_xs = []
    for entity in doc.modelspace():
        if entity.dxf.layer != "SIDE_TEMPLATE" or entity.dxftype() != "LINE":
            continue
        if entity.dxf.start.y == pytest.approx(upper_y, abs=0.001) and entity.dxf.end.y == pytest.approx(
            upper_y, abs=0.001
        ):
            top_line_xs.extend([entity.dxf.start.x, entity.dxf.end.x])

    for arc in arcs:
        radius = arc.dxf.radius
        dy = upper_y - arc.dxf.center.y
        half_chord = (radius * radius - dy * dy) ** 0.5
        assert any(x == pytest.approx(arc.dxf.center.x - half_chord, abs=0.001) for x in top_line_xs)
        assert any(x == pytest.approx(arc.dxf.center.x + half_chord, abs=0.001) for x in top_line_xs)


def _assert_section_has_standard_2mm_neck(doc) -> None:
    neck_lines = []
    for entity in doc.modelspace():
        if entity.dxf.layer != "PARAM_SLOT" or entity.dxftype() != "LINE":
            continue
        if abs(entity.dxf.start.x - entity.dxf.end.x) <= 0.001 and entity.dxf.start.y > entity.dxf.end.y:
            neck_lines.append(entity)
    top_neck_lines = [
        line
        for line in neck_lines
        if line.dxf.start.y == pytest.approx(-245.0417181848652, abs=0.001)
    ]
    assert len(top_neck_lines) == 2
    xs = sorted(line.dxf.start.x for line in top_neck_lines)
    assert xs[1] - xs[0] == pytest.approx(2.0)
    section_arcs = [
        entity
        for entity in doc.modelspace()
        if entity.dxf.layer == "PARAM_SLOT"
        and entity.dxftype() == "ARC"
        and entity.dxf.radius == pytest.approx(0.5)
        and 3220 <= entity.dxf.center.x <= 3255
        and -272 <= entity.dxf.center.y <= -245
    ]
    assert len(section_arcs) == 6
