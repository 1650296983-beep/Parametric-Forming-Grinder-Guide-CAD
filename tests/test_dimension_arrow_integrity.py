"""Regression and release-gate tests for DIMENSION `*D` block arrow integrity."""

from __future__ import annotations

from math import hypot
import ezdxf
import pytest

from src.dimension_arrow_audit import (
    audit_dimension_block_arrows,
    build_dimension_arrow_audit,
)
from src.dimension_layout import compute_dimension_keys
from src.dimension_roles import SECTION_R_FORM, SECTION_TOP_GAP, get_dimension_role
from src.dimension_writer import (
    canonicalize_linear_defpoints,
    render_linear_dimension,
)
from src.dual_guide_engine import DualGuideTemplateEngine
from src.dual_guide_input import build_dual_guide_profile_from_input
from src.dual_guide_release_audit import build_dimension_definition_point_audit_from_doc
from src.dxf_writer import build_dxf_document
from src.guide_design_input import build_single_guide_profile_from_input
from src.inspection import inspect_release_doc
from src.machine_config import load_machine_config
from src.validator import validate_dimension_arrows


SINGLE_MACHINES = (
    ("bed_618", "upper"),
    ("double_head_up_down", "upper"),
    ("double_head_up_up", "upper"),
    ("triple_single_down_up", "lower"),
    ("triple_single_up_up", "upper"),
)
DUAL_MACHINES = (
    ("triple_double_down_up_up", "lower"),
    ("triple_double_up_up_up", "upper"),
)
SPEC_CASES = (
    ("block_std", "bread_block", 8.0, 1.81),
    ("block_narrow", "bread_block", 5.0, 1.22),
    ("block_wide_thick", "bread_block", 14.0, 3.42),
    ("block_to_tile", "tile_block", 6.6, 2.35),
    ("same_r_tile", "same_r_tile", 6.6, 2.35),
)


def _build_profile(machine, first_wheel_side: str, kind: str, width: float, thickness: float):
    if machine.guide_sections == 1:
        data = {
            "machine_type": machine.machine_id,
            "guide_rail_type": machine.guide_type,
            "wheel_sequence": list(machine.wheel_positions),
            "first_wheel_side": first_wheel_side,
            "template_coordinate_system": machine.template_coordinate_system,
            "relief": "4-1",
        }
        if kind == "bread_block":
            data.update(
                finished_spec=f"R{max(9.6, thickness * 2.55):.2f}*{width}*14*{thickness}",
                finished_spec_order="radius_width_length_thickness",
                pre_grinding_spec=f"14*{width}(+0.01/-0.01)*{thickness + 0.05:g}(+0.01/-0.01)",
                product_shape_after="bread_shape",
                product_shape_before="rectangular_block",
            )
        elif kind == "tile_block":
            data.update(
                finished_spec=f"R23.57*R21.53*{width}*13.73*{thickness}",
                pre_grinding_spec=f"13.73*{width}(+0.01/-0.01)*{thickness + 0.05:g}(+0.01/-0.01)",
                product_shape_after="tile_shape",
                product_shape_before="rectangular_block",
            )
        else:
            data.update(
                finished_spec=f"R23.57*R21.53*{width}*13.73*{thickness}",
                pre_grinding_spec=f"R23.57*R23.57*{width}(+0.01/-0.01)*13.73*{thickness + 0.05:g}(+0.01/-0.01)",
                product_shape_after="tile_shape",
                product_shape_before="same_r_tile",
            )
        _, _, profile, _ = build_single_guide_profile_from_input(data, machine)
        return profile

    data = {"relief": "4-1"}
    if kind == "bread_block":
        data.update(
            finished_product_spec=f"R{max(9.6, thickness * 2.55):.2f}*{width}*14*{thickness}",
            pre_grinding_spec=f"14*{width}(+0.01/-0.01)*{thickness + 0.05:g}(+0.01/-0.01)",
            finished_product_shape="bread",
            pre_grinding_shape="block",
            guide_profile_source="pre_grinding_spec",
        )
    elif kind == "tile_block":
        data.update(
            finished_product_spec=f"R23.57*R21.53*{width}*13.73*{thickness}",
            pre_grinding_spec=f"13.73*{width}(+0.01/-0.01)*{thickness + 0.05:g}(+0.01/-0.01)",
            finished_product_shape="tile",
            pre_grinding_shape="block",
            guide_profile_source="finished_product_big_r_with_pre_grinding_block",
        )
    else:
        data.update(
            finished_product_spec=f"R23.57*R21.53*{width}*13.73*{thickness}",
            pre_grinding_spec=f"R23.57*R23.57*{width}(+0.01/-0.01)*13.73*{thickness + 0.05:g}(+0.01/-0.01)",
            finished_product_shape="tile",
            pre_grinding_shape="same_r_tile",
            guide_profile_source="pre_grinding_spec",
        )
    _, _, profile, _ = build_dual_guide_profile_from_input(data, machine)
    return profile


def _generate_release_doc(machine, profile, dimension_offsets=None):
    if machine.guide_sections == 2:
        return DualGuideTemplateEngine(machine).build_dxf_document(
            profile,
            output_mode="release",
            dimension_offsets=dimension_offsets,
        )
    return build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=dimension_offsets,
    )


def test_canonicalize_linear_defpoints_prevents_ezdxf_arrow_flip() -> None:
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    # Narrow vertical span with reversed defpoints (p1.y > p2.y)
    dim_narrow = msp.add_linear_dim(
        base=(15, 0),
        p1=(0, 3.0),
        p2=(0, 0.0),
        angle=90.0,
        override={"dimasz": 2.0, "dimgap": 1.0, "dimtxt": 2.0, "dimtofl": 1},
    )
    assert canonicalize_linear_defpoints(dim_narrow) is True
    assert float(dim_narrow.dimension.dxf.defpoint2.y) < float(dim_narrow.dimension.dxf.defpoint3.y)
    render_linear_dimension(dim_narrow)

    # Wide vertical span with reversed defpoints (p1.y > p2.y)
    dim_wide = msp.add_linear_dim(
        base=(30, 0),
        p1=(0, 27.0),
        p2=(0, 0.0),
        angle=90.0,
        override={"dimasz": 2.5, "dimgap": 1.5, "dimtxt": 3.5, "dimtofl": 1},
    )
    render_linear_dimension(dim_wide)
    assert float(dim_wide.dimension.dxf.defpoint2.y) < float(dim_wide.dimension.dxf.defpoint3.y)

    # Horizontal reversed defpoints (p1.x > p2.x)
    dim_horiz = msp.add_linear_dim(
        base=(0, -10),
        p1=(12.0, 0.0),
        p2=(0.0, 0.0),
        angle=0.0,
        override={"dimasz": 2.0, "dimgap": 1.0, "dimtxt": 2.0, "dimtofl": 1},
    )
    render_linear_dimension(dim_horiz)
    assert float(dim_horiz.dimension.dxf.defpoint2.x) < float(dim_horiz.dimension.dxf.defpoint3.x)

    audit = build_dimension_arrow_audit(doc)
    assert audit["release_allowed"] is True, audit["invalid_dimensions"]
    assert audit["checked_dimension_count"] == 3


def test_triple_single_up_up_top_gap_3mm_and_interactive_drags() -> None:
    machine = load_machine_config("triple_single_up_up")
    profile = _build_profile(machine, "upper", "bread_block", 8.0, 1.81)
    doc = _generate_release_doc(machine, profile)

    arrow_audit = build_dimension_arrow_audit(doc)
    assert arrow_audit["release_allowed"] is True, arrow_audit["invalid_dimensions"]

    top_gap_dim = next(
        d for d in doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) == SECTION_TOP_GAP
    )
    # Near-side binding: defpoint is on the left, so defpoint2/defpoint3 stay on left side
    # (never spanning 35 mm across the guide rail to outer_right).
    dp_x = float(top_gap_dim.dxf.defpoint.x)
    assert abs(float(top_gap_dim.dxf.defpoint2.x) - dp_x) < 15.0
    assert abs(float(top_gap_dim.dxf.defpoint3.x) - dp_x) < 15.0
    assert float(top_gap_dim.dxf.defpoint2.y) < float(top_gap_dim.dxf.defpoint3.y)
    assert audit_dimension_block_arrows(doc, top_gap_dim)["ok"] is True

    # Drag 3.00 right (+55 mm), plus 1.98, 27.00, 8.04±0.01, 4-Ø1.00, 2-R0.50, and R80.00.
    keys = compute_dimension_keys(doc)
    offsets = []
    for dim in doc.modelspace().query("DIMENSION"):
        key = keys.get(dim.dxf.handle)
        text = str(dim.dxf.get("text", "") or "")
        if text == "3.00":
            offsets.append({"dim_key": key, "dx": 55.0, "dy": 0.0})
        elif text == "1.98":
            offsets.append({"dim_key": key, "dx": 8.0, "dy": 4.0})
        elif "8.04" in text:
            offsets.append({"dim_key": key, "dx": 5.0, "dy": -6.0})
        elif text == "27.00":
            offsets.append({"dim_key": key, "dx": -8.0, "dy": 0.0})
        elif text.startswith("4-"):
            offsets.append({"dim_key": key, "dx": -5.0, "dy": 6.0})
        elif text.startswith("2-"):
            offsets.append({"dim_key": key, "dx": 5.0, "dy": 6.0})
        elif text == "R80.00":
            offsets.append({"dim_key": key, "dx": 4.0, "dy": 6.0})
    assert len(offsets) >= 7

    dragged_doc = _generate_release_doc(machine, profile, dimension_offsets=offsets)
    dragged_arrow_audit = build_dimension_arrow_audit(dragged_doc)
    assert dragged_arrow_audit["release_allowed"] is True, dragged_arrow_audit["invalid_dimensions"]

    dragged_defpoint_audit = build_dimension_definition_point_audit_from_doc(
        dragged_doc, profile, machine
    )
    assert dragged_defpoint_audit["release_allowed"] is True
    assert not dragged_defpoint_audit["dimension_text_overlaps"]

    dragged_insp = inspect_release_doc(profile, machine, dragged_doc)
    assert dragged_insp["release_allowed"] is True


def test_triple_single_down_up_r23_57_arrow_locked_to_defpoint4() -> None:
    machine = load_machine_config("triple_single_down_up")
    for kind in ("tile_block", "same_r_tile"):
        profile = _build_profile(machine, "lower", kind, 6.6, 2.35)
        doc = _generate_release_doc(machine, profile)
        r_dims = [
            d for d in doc.modelspace().query("DIMENSION")
            if get_dimension_role(d) == SECTION_R_FORM
        ]
        assert r_dims
        for r_dim in r_dims:
            entry = audit_dimension_block_arrows(doc, r_dim)
            assert entry["ok"] is True, entry["issues"]
            block = doc.blocks[r_dim.dxf.geometry]
            solids = [e for e in block if e.dxftype() == "SOLID"]
            assert len(solids) == 1
            tip = (float(solids[0].dxf.vtx0.x), float(solids[0].dxf.vtx0.y))
            p4 = (float(r_dim.dxf.defpoint4.x), float(r_dim.dxf.defpoint4.y))
            assert hypot(tip[0] - p4[0], tip[1] - p4[1]) <= 0.01


def test_double_head_up_up_and_triple_double_up_up_up_and_bed_618_regressions() -> None:
    # double_head_up_up: guide_thickness & top_gap arrows must be symmetric & opposite
    m_dhuu = load_machine_config("double_head_up_up")
    p_dhuu = _build_profile(m_dhuu, "upper", "bread_block", 5.0, 1.22)
    doc_dhuu = _generate_release_doc(m_dhuu, p_dhuu)
    assert build_dimension_arrow_audit(doc_dhuu)["release_allowed"] is True

    # triple_double_up_up_up same_r_tile: both sections' guide_thickness bound to arc sagitta
    m_tduuu = load_machine_config("triple_double_up_up_up")
    p_tduuu = _build_profile(m_tduuu, "upper", "same_r_tile", 6.6, 2.35)
    doc_tduuu = _generate_release_doc(m_tduuu, p_tduuu)
    assert build_dimension_arrow_audit(doc_tduuu)["release_allowed"] is True
    assert build_dimension_definition_point_audit_from_doc(doc_tduuu, p_tduuu, m_tduuu)["release_allowed"] is True

    # bed_618: slot_width stacked tolerance + inside arrows, relief diameter/radius, side view
    m_618 = load_machine_config("bed_618")
    p_618 = _build_profile(m_618, "upper", "bread_block", 8.0, 1.81)
    doc_618 = _generate_release_doc(m_618, p_618)
    assert build_dimension_arrow_audit(doc_618)["release_allowed"] is True
    slot_dim = next(
        d for d in doc_618.modelspace().query("DIMENSION")
        if "±0.01" in str(d.dxf.get("text", ""))
    )
    slot_block_texts = [
        e.text if e.dxftype() == "MTEXT" else e.dxf.text
        for e in doc_618.blocks[slot_dim.dxf.geometry]
        if e.dxftype() in {"MTEXT", "TEXT"}
    ]
    assert any(r"\S+0.01^ -0.01;" in t for t in slot_block_texts)


@pytest.mark.parametrize(
    ("machine_id", "first_wheel_side"),
    [*SINGLE_MACHINES, *DUAL_MACHINES],
)
def test_all_seven_machines_pass_arrow_and_defpoint_gates_across_five_specs(
    machine_id: str,
    first_wheel_side: str,
) -> None:
    machine = load_machine_config(machine_id)
    for case_name, kind, width, thickness in SPEC_CASES:
        profile = _build_profile(machine, first_wheel_side, kind, width, thickness)
        doc = _generate_release_doc(machine, profile)
        arrow_audit = build_dimension_arrow_audit(doc)
        assert arrow_audit["release_allowed"] is True, (
            machine_id,
            case_name,
            arrow_audit["invalid_dimensions"],
        )
        assert arrow_audit["invalid_dimension_count"] == 0
        defpoint_audit = build_dimension_definition_point_audit_from_doc(
            doc, profile, machine
        )
        assert defpoint_audit["release_allowed"] is True, (
            machine_id,
            case_name,
            defpoint_audit.get("dimension_arrow_audit"),
            defpoint_audit.get("dimension_text_overlaps"),
        )


def test_gate_blocks_corrupted_linear_stretched_and_collapsed_arrow() -> None:
    machine = load_machine_config("triple_single_up_up")
    profile = _build_profile(machine, "upper", "bread_block", 8.0, 1.81)
    doc = _generate_release_doc(machine, profile)
    top_gap = next(
        d for d in doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) == SECTION_TOP_GAP
    )
    block = doc.blocks[top_gap.dxf.geometry]
    # Corrupt one arrow by stretching it into a 5 mm SOLID & adding a zero-length line.
    for e in list(block):
        if e.dxftype() in {"INSERT", "SOLID"}:
            block.delete_entity(e)
            break
    dp_x = float(top_gap.dxf.defpoint.x)
    y_low = float(top_gap.dxf.defpoint2.y)
    block.add_solid([(dp_x, y_low, 0.0), (dp_x + 0.3, y_low + 5.0, 0.0), (dp_x - 0.3, y_low + 5.0, 0.0)])
    block.add_line((dp_x, y_low, 0.0), (dp_x, y_low, 0.0))

    assert validate_dimension_arrows(doc).ok is False
    assert build_dimension_arrow_audit(doc)["release_allowed"] is False
    assert inspect_release_doc(profile, machine, doc)["release_allowed"] is False
    assert build_dimension_definition_point_audit_from_doc(doc, profile, machine)["release_allowed"] is False


def test_gate_blocks_ezdxf_flipped_linear_arrows_on_wide_and_narrow_spans() -> None:
    # Wide span rendered WITHOUT canonicalize_linear_defpoints -> inverted outside arrows
    doc_wide = ezdxf.new("R2010")
    dim_w = doc_wide.modelspace().add_linear_dim(
        base=(20, 0),
        p1=(0, 27.0),
        p2=(0, 0.0),
        angle=90.0,
        override={"dimasz": 2.5, "dimgap": 1.5, "dimtxt": 3.5, "dimtofl": 1},
    )
    dim_w.render()  # Intentionally bypass canonicalization to reproduce Cause B
    audit_w = build_dimension_arrow_audit(doc_wide)
    assert audit_w["release_allowed"] is False
    assert any(
        "inverted_outside_arrows" in issue
        for item in audit_w["invalid_dimensions"]
        for issue in item["issues"]
    )

    # Narrow span rendered WITHOUT canonicalize_linear_defpoints -> crushed inside arrows
    doc_narrow = ezdxf.new("R2010")
    dim_n = doc_narrow.modelspace().add_linear_dim(
        base=(20, 0),
        p1=(0, 3.0),
        p2=(0, 0.0),
        angle=90.0,
        override={"dimasz": 2.0, "dimgap": 1.5, "dimtxt": 2.0, "dimtofl": 1},
    )
    dim_n.render()  # Intentionally bypass canonicalization to reproduce Cause B
    audit_n = build_dimension_arrow_audit(doc_narrow)
    assert audit_n["release_allowed"] is False
    assert any(
        "crushed_inside_arrows" in issue
        for item in audit_n["invalid_dimensions"]
        for issue in item["issues"]
    )


def test_gate_blocks_detached_radial_arrow_and_missing_extension_line() -> None:
    machine = load_machine_config("triple_single_down_up")
    profile = _build_profile(machine, "lower", "tile_block", 6.6, 2.35)
    doc = _generate_release_doc(machine, profile)
    r_dim = next(
        d for d in doc.modelspace().query("DIMENSION")
        if get_dimension_role(d) == SECTION_R_FORM
    )
    r_block = doc.blocks[r_dim.dxf.geometry]
    solid = next(e for e in r_block if e.dxftype() == "SOLID")
    # Shift arrow 15 mm away (simulating old R23.57 detached arrow bug)
    for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
        v = solid.dxf.get(attr)
        solid.dxf.set(attr, (v.x - 15.0, v.y, v.z))

    audit = build_dimension_arrow_audit(doc)
    assert audit["release_allowed"] is False
    assert any(
        "radial_arrow_detached" in issue
        for item in audit["invalid_dimensions"]
        for issue in item["issues"]
    )

    # Now test missing extension line on a clean linear dimension
    doc_ext = ezdxf.new("R2010")
    dim_ext = doc_ext.modelspace().add_linear_dim(
        base=(25, 0),
        p1=(0, 0.0),
        p2=(0, 20.0),
        angle=90.0,
        override={"dimasz": 2.5, "dimgap": 1.5, "dimtxt": 3.5, "dimtofl": 1},
    )
    render_linear_dimension(dim_ext)
    assert build_dimension_arrow_audit(doc_ext)["release_allowed"] is True
    blk = doc_ext.blocks[dim_ext.dimension.dxf.geometry]
    for e in list(blk):
        if e.dxftype() == "LINE" and abs(e.dxf.start.y - e.dxf.end.y) < 1e-4:
            blk.delete_entity(e)
            break
    ext_audit = build_dimension_arrow_audit(doc_ext)
    assert ext_audit["release_allowed"] is False
    assert any(
        "missing_extension_line" in issue
        for item in ext_audit["invalid_dimensions"]
        for issue in item["issues"]
    )
