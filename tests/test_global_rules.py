from dataclasses import replace
import json
from pathlib import Path

import ezdxf
import pytest

from src.dual_guide_engine import DualGuideTemplateEngine
from src.dxf_writer import write_dxf
from src.global_rules import (
    BLOCK_THICKNESS_CLEARANCE,
    HIGH_REQUIREMENT_THICKNESS_CLEARANCE,
    ProcessOptions,
    WHEEL_NOTCH_OPENING_RATIO,
    wheel_notch_opening_limit,
)
from src.guide_design_input import build_single_guide_profile_from_input
from src.machine_config import MachineConfig, load_machine_config
from src.web_api import DesignInput, _build_profile_for_design


BASE_INPUT = {
    "finished_spec": "R9.6*8.6*42.6*2.1",
    "pre_grinding_spec": "42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
    "product_shape_after": "bread_shape",
    "product_shape_before": "rectangular_block",
    "relief": "4-0.6",
}


def _machine_input(machine: MachineConfig) -> dict:
    return {
        "machine_type": machine.machine_id,
        "guide_rail_type": machine.guide_type,
        "wheel_sequence": list(machine.wheel_positions),
        "first_wheel_side": "upper" if machine.wheel_positions[0] == "上" else "lower",
        "template_coordinate_system": machine.template_coordinate_system,
    }


def test_wheel_notch_opening_limit_is_sixty_percent_of_product_length() -> None:
    assert WHEEL_NOTCH_OPENING_RATIO == pytest.approx(0.6)
    assert wheel_notch_opening_limit(1.0) == pytest.approx(0.6)
    assert wheel_notch_opening_limit(9.1) == pytest.approx(5.46)
    with pytest.raises(ValueError, match="大于 0"):
        wheel_notch_opening_limit(0.0)


def test_explicit_process_options_control_clearances_globally() -> None:
    machine = load_machine_config("double_head_up_up")
    common = {**BASE_INPUT, **_machine_input(machine)}
    _, _, normal, _ = build_single_guide_profile_from_input(common, machine)
    _, _, high_requirement, _ = build_single_guide_profile_from_input(
        {**common, "single_side_or_high_requirement": True},
        machine,
    )
    _, _, high_symmetry, _ = build_single_guide_profile_from_input(
        {**common, "high_symmetry_requirement": True},
        machine,
    )
    _, _, large_tile, _ = build_single_guide_profile_from_input(
        {**common, "large_tile_clearance": True},
        machine,
    )

    assert normal.guide_spec.thickness_clearance_mid_value == pytest.approx(
        BLOCK_THICKNESS_CLEARANCE
    )
    assert high_requirement.guide_spec.thickness_clearance_mid_value == pytest.approx(
        HIGH_REQUIREMENT_THICKNESS_CLEARANCE
    )
    assert high_symmetry.guide_spec.tolerance_slot_clearance == pytest.approx(0.03)
    assert large_tile.guide_spec.tolerance_slot_clearance == pytest.approx(0.08)


def test_slot_clearance_options_are_mutually_exclusive() -> None:
    with pytest.raises(ValueError, match="不能同时选择"):
        ProcessOptions(
            high_symmetry_requirement=True,
            large_tile_clearance=True,
        )


@pytest.mark.parametrize(("radius", "label"), [(90.0, "R90.00"), (80.005, "R80.01")])
def test_custom_wheel_radius_updates_single_and_dual_outputs(tmp_path, radius, label) -> None:
    single_machine = replace(
        load_machine_config("double_head_up_down"),
        wheel_radius=radius,
    )
    single_input = {
        **BASE_INPUT,
        "machine_type": single_machine.machine_id,
        "guide_rail_type": single_machine.guide_type,
        "wheel_sequence": list(single_machine.wheel_positions),
        "first_wheel_side": "upper",
        "template_coordinate_system": single_machine.template_coordinate_system,
        "wheel_radius": radius,
    }
    _, _, single_profile, _ = build_single_guide_profile_from_input(
        single_input,
        single_machine,
    )
    single_path = tmp_path / "single_r90.dxf"
    write_dxf(
        single_profile,
        single_path,
        output_mode="release",
        machine_config_override=single_machine,
    )
    assert _wheel_arc_count(single_path, radius) == 2
    assert _wheel_radius_dimension_count(single_path, radius, label) == 2

    dual_machine = replace(
        load_machine_config("triple_double_up_up_up"),
        wheel_radius=radius,
    )
    design = DesignInput(
        machine_type=dual_machine.machine_id,
        guide_rail_type=dual_machine.guide_type,
        wheel_sequence=list(dual_machine.wheel_positions),
        first_wheel_side="upper",
        template_coordinate_system=dual_machine.template_coordinate_system,
        finished_spec=BASE_INPUT["finished_spec"],
        pre_grinding_spec=BASE_INPUT["pre_grinding_spec"],
        product_shape_after="bread_shape",
        product_shape_before="rectangular_block",
        relief=BASE_INPUT["relief"],
        wheel_radius=radius,
    )
    _, _, dual_profile, _ = _build_profile_for_design(
        design,
        dual_machine,
    )
    dual_path = tmp_path / "dual_r90.dxf"
    result = DualGuideTemplateEngine(dual_machine).write_dxf(
        dual_profile,
        dual_path,
        output_mode="release",
    )
    assert _wheel_arc_count(dual_path, radius) == 6
    assert _wheel_radius_dimension_count(dual_path, radius, label) == 6
    assert result["parametric_duplicate_audit"]["release_allowed"] is True


def _wheel_arc_count(path, radius: float) -> int:
    doc = ezdxf.readfile(path)
    return len(
        [
            arc
            for arc in doc.modelspace().query("ARC")
            if arc.dxf.layer == "SIDE_TEMPLATE"
            and float(arc.dxf.radius) == pytest.approx(radius)
        ]
    )


def _wheel_radius_dimension_count(path, radius: float, label: str) -> int:
    doc = ezdxf.readfile(path)
    return len(
        [
            dimension
            for dimension in doc.modelspace().query("DIMENSION")
            if dimension.dxf.text == label
            and float(dimension.get_measurement()) == pytest.approx(radius)
        ]
    )


def test_format_and_round_dimension_are_immune_to_midpoint_float_drift() -> None:
    from src.global_rules import format_dimension, round_dimension

    raw = 2.175 + 0.12  # IEEE-754: 2.29499999999999993
    subtracted = (47.849685 + raw) - 47.849685  # IEEE-754: 2.29500000000000171
    assert round_dimension(raw) == 2.30
    assert round_dimension(subtracted) == 2.30
    assert format_dimension(raw) == "2.30"
    assert format_dimension(subtracted) == "2.30"
    assert round_dimension(3.045 + 0.05) == 3.10
    assert format_dimension(1.005) == "1.01"
    assert format_dimension(-0.0000001) == "0.00"
    assert format_dimension(12.464999962280757) == "12.46"
    assert format_dimension(-12.464999962280757) == "-12.46"
    assert round_dimension(2.2949999) == 2.29


@pytest.mark.parametrize(("finished", "shape"), [
    ("R14.5*R12.4*5.65*12.0*2.1", "tile_shape"),
    ("R14.5*12.0*5.65*2.1", "bread_shape"),
])
def test_cli_and_json_use_finished_guide_thickness_for_fixed_top_gap(finished, shape):
    from src.generate_machine import _build_profile
    from src.spec_parser import parse_relief_spec

    machine = load_machine_config("triple_single_up_up")
    preform = "12.0*5.65(-0.01/-0.02)*2.18(+0.01/-0.02)"
    _, cli = _build_profile(
        finished, None, parse_relief_spec("4-1"), "width", 0.05,
        machine=machine, preform_spec=preform,
    )
    _, _, explicit, _ = build_single_guide_profile_from_input(
        {
            **_machine_input(machine),
            "finished_spec": finished,
            "pre_grinding_spec": preform,
            "product_shape_after": shape,
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
        machine,
    )
    for profile in (cli, explicit):
        guide = profile.guide_spec
        assert guide.guide_thickness == 2.30
        assert guide.slot_base_height == pytest.approx(21.70)
        assert guide.outer_height - guide.slot_base_height - guide.guide_thickness == pytest.approx(3.0)


def test_wheel_heights_round_once_from_real_geometry(tmp_path):
    machine = load_machine_config("triple_single_down_up")
    _, _, profile, _ = build_single_guide_profile_from_input(
        {
            **_machine_input(machine),
            "finished_spec": "R14.5*28.71*5.65*2.1",
            "pre_grinding_spec": "28.71*5.65(-0.01/-0.02)*2.18(+0.01/-0.01)",
            "product_shape_after": "bread_shape",
            "product_shape_before": "rectangular_block",
            "relief": "4-1",
        },
        machine,
    )
    path = tmp_path / "wheel_heights.dxf"
    write_dxf(profile, path, output_mode="release", machine_config_override=machine)
    heights = {
        dim.dxf.text: float(dim.get_measurement())
        for dim in ezdxf.readfile(path).modelspace().query('DIMENSION[layer=="SIDE_DIMENSION"]')
    }
    assert heights["12.46"] == pytest.approx(12.464999962280757, abs=1e-10)
    assert heights["13.16"] == pytest.approx(13.16499996228076, abs=1e-10)


@pytest.mark.parametrize(
    "machine_id",
    [
        "triple_single_down_up",
        "double_head_up_down",
        "triple_single_up_up",
        "triple_double_down_up_up",
        "triple_double_up_up_up",
    ],
)
def test_three_decimal_midpoint_guide_thickness_rounds_to_machine_precision_and_releases(
    machine_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from src import generate_machine
    from src.dual_guide_input import build_dual_guide_profile_from_input

    machine = load_machine_config(machine_id)
    payload = {
        **_machine_input(machine),
        "finished_spec": "R14.5*12.0*5.65*2.1",
        "pre_grinding_spec": "12.0*5.65(-0.01/-0.02)*2.18(+0.01/-0.02)",
        "product_shape_after": "bread_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
    }
    if machine.guide_sections == 1:
        input_json = tmp_path / f"{machine_id}_input.json"
        input_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        out_dir = tmp_path / "out"
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "generate_machine",
                "--machine-id",
                machine_id,
                "--input-json",
                str(input_json),
                "--output-dir",
                str(out_dir),
            ],
        )
        assert generate_machine.main() == 0

        machine_out = out_dir / machine_id
        report_path = next((machine_out / "reports").glob("*_report.json"))
        release_path = next(
            path
            for path in (machine_out / "dxf").glob("*.dxf")
            if "（调试）" not in path.stem
        )
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["release_allowed"] is True
        assert release_path.is_file()
        thickness_info = report["process_parameters"]["guide_thickness"]
        assert thickness_info["guide_thickness_raw"] == pytest.approx(2.295)
        assert thickness_info["result"] == pytest.approx(2.30)
        dim_check = next(
            item
            for item in report["inspection"]["checks"]
            if item["name"] == "guide_thickness_dimension"
        )
        assert dim_check["ok"] is True
        assert dim_check["details"]["expected"] == pytest.approx(2.30)
        assert dim_check["details"]["geometry_measured"] == pytest.approx(2.30)
        assert dim_check["details"]["label"] == "2.30"
    else:
        parsed_spec, _, profile, decision = build_dual_guide_profile_from_input(
            payload,
            machine,
        )
        result = DualGuideTemplateEngine(machine).write_debug_release_and_report(
            profile,
            parsed_spec,
            tmp_path / machine_id,
            input_rule=decision.as_dict(),
        )
        report = result["report"]
        release_path = Path(result["release_dxf"])
        assert report["release_allowed"] is True
        assert release_path.is_file()
        assert report["shared_parameters"]["guide_thickness"] == pytest.approx(2.30)
        assert report["shared_parameters"]["guide_thickness_raw"] == 2.295
        assert report["formulas"]["guide_thickness"] == "2.175 + 0.12 = 2.295 → 2.30"
        assert report["formulas"]["slot_width"] == "5.635 + 0.04 = 5.675 → 5.68"
        assert all(
            section["guide_thickness"] == pytest.approx(2.30)
            for section in report["sections"]
        )
    doc = ezdxf.readfile(release_path)
    thickness_dims = [
        dim
        for dim in doc.modelspace().query('DIMENSION[layer=="DIMENSION"]')
        if dim.dxf.text == "2.30"
    ]
    assert len(thickness_dims) >= machine.guide_sections
    for dim in thickness_dims:
        assert float(dim.get_measurement()) == pytest.approx(2.30, abs=1e-3)
