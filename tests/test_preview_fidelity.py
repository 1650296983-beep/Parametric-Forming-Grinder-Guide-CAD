from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from math import cos, hypot, radians, sin, sqrt
from pathlib import Path
import struct

import ezdxf
import pytest
from matplotlib.patches import Arc

from src.block_geometry import build_block_guide_section
from src.dxf_writer import write_dxf
from src.geometry import (
    build_block_to_tile_section,
    build_tile_section,
)
from src.machine_config import load_machine_config
from src.preview import (
    _resolve_block_slot_base_height,
    build_block_preview_figure,
    build_section_preview_figure,
    write_block_png_preview,
    write_png_preview,
)
from src.spec_parser import (
    ProductPreFormTolerance,
    parse_block_spec,
    parse_company_tile_spec,
    parse_relief_spec,
)


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _assert_valid_png(path: Path) -> tuple[int, int]:
    assert path.exists(), f"Missing PNG: {path}"
    data = path.read_bytes()
    assert len(data) > 5_000, f"PNG suspiciously small ({len(data)} bytes): {path}"
    assert data[:8] == PNG_MAGIC
    assert data[12:16] == b"IHDR"
    width, height = struct.unpack(">II", data[16:24])
    assert width > 200 and height > 200
    return width, height


def _find_line_by_gid(ax, gid: str):
    matches = [line for line in ax.lines if line.get_gid() == gid]
    return matches[0] if matches else None


def _find_arcs_by_gid(ax) -> dict[str, Arc]:
    return {
        patch.get_gid(): patch
        for patch in ax.patches
        if isinstance(patch, Arc) and patch.get_gid() is not None
    }


def _ccw_sweep_deg(arc: Arc) -> float:
    sweep = (float(arc.theta2) - float(arc.theta1)) % 360.0
    return 360.0 if sweep <= 1e-9 else sweep


def _arc_midpoint(arc: Arc) -> tuple[float, float]:
    sweep = _ccw_sweep_deg(arc)
    mid_rad = radians((float(arc.theta1) + sweep / 2.0) % 360.0)
    cx, cy = arc.center
    radius = arc.width / 2.0
    return (cx + radius * cos(mid_rad), cy + radius * sin(mid_rad))


def test_preview_uses_no_global_pyplot_and_renders_thread_safely(tmp_path: Path) -> None:
    """Verify matplotlib.pyplot is completely eliminated and concurrent renders succeed."""
    source = Path("src/preview.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "pyplot" not in alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert "pyplot" not in module
            for alias in node.names:
                assert alias.name != "pyplot"
        elif isinstance(node, ast.Attribute):
            assert node.attr != "pyplot"

    finished = parse_company_tile_spec("R23.57*R21.53*6.56(-0.02/-0.04)*13.73*2.04")
    preform = parse_block_spec("13.73(+0.01/-0.01)*6.6(-0.02/-0.04)*2.4(+0.01/-0.01)")
    same_r_section = build_tile_section(
        finished,
        preform_tolerance=ProductPreFormTolerance(upper=0.01, lower=-0.01),
    )
    lower_flat_arc = build_block_to_tile_section(finished, preform, arc_side="lower")
    upper_flat_arc = build_block_to_tile_section(finished, preform, arc_side="upper")
    block_section = build_block_guide_section(preform)

    m_down_up = load_machine_config("triple_single_down_up")
    m_up_up = load_machine_config("triple_single_up_up")
    m_618 = load_machine_config("bed_618")
    m_dual_up = load_machine_config("triple_double_up_up_up")

    jobs = [
        lambda idx=0: write_png_preview(same_r_section, tmp_path / f"t_{idx}.png", machine_name="double_head_up_up"),
        lambda idx=1: write_png_preview(lower_flat_arc, tmp_path / f"t_{idx}.png", machine_name="triple_single_down_up"),
        lambda idx=2: write_png_preview(upper_flat_arc, tmp_path / f"t_{idx}.png", machine_name="triple_single_up_up"),
        lambda idx=3: write_png_preview(same_r_section.forming_profile, tmp_path / f"t_{idx}.png"),
        lambda idx=4: write_block_png_preview(block_section, m_down_up, tmp_path / f"t_{idx}.png"),
        lambda idx=5: write_block_png_preview(block_section, m_up_up, tmp_path / f"t_{idx}.png"),
        lambda idx=6: write_block_png_preview(block_section, m_618, tmp_path / f"t_{idx}.png"),
        lambda idx=7: write_block_png_preview(block_section, m_dual_up, tmp_path / f"t_{idx}.png"),
    ]

    with ThreadPoolExecutor(max_workers=8) as pool:
        outputs = list(pool.map(lambda fn: fn(), jobs))

    assert len(outputs) == 8
    for png_path in outputs:
        _assert_valid_png(png_path)


def test_r_form_leader_points_to_actual_curved_surface_all_modes() -> None:
    """Fidelity Fix 1: R_form leader must always bind to the curved R arc, never a flat plane."""
    finished = parse_company_tile_spec("R23.57*R21.53*6.56(-0.02/-0.04)*13.73*2.04")
    preform = parse_block_spec("13.73(+0.01/-0.01)*6.6(-0.02/-0.04)*2.4(+0.01/-0.01)")

    # 1. block_to_tile with arc_side="lower" (standard arc_center_side="upper").
    lower_sec = build_block_to_tile_section(finished, preform, arc_side="lower")
    fig_lower = build_section_preview_figure(lower_sec, machine_name="triple_single_down_up")
    ax_lower = fig_lower.axes[0]
    lower_leader = _find_line_by_gid(ax_lower, "r_form_leader_lower")
    assert lower_leader is not None
    assert _find_line_by_gid(ax_lower, "r_form_leader_upper") is None
    tx, ty = float(lower_leader.get_xdata()[0]), float(lower_leader.get_ydata()[0])
    r_form = lower_sec.forming_spec.R_form
    half_slot = lower_sec.guide_spec.guide_slot_width / 2.0
    base_y = lower_sec.guide_spec.slot_base_height
    top_y = base_y + lower_sec.guide_spec.guide_thickness
    arc_base = sqrt(r_form**2 - half_slot**2)
    lower_center_y = base_y + arc_base
    assert hypot(tx - lower_sec.guide_spec.slot_center_offset, ty - lower_center_y) == pytest.approx(
        r_form, abs=1e-6
    )
    assert ty < base_y  # curved lower surface dips below chord baseline, far from flat top_y
    assert abs(ty - top_y) > 2.0

    # 2. block_to_tile with arc_side="lower" and large-inner-R flip (arc_center_side="lower").
    large_inner_finished = parse_company_tile_spec("R21.53*R23.57*6.56(-0.02/-0.04)*13.73*2.04")
    flipped_sec = build_block_to_tile_section(
        large_inner_finished,
        preform,
        arc_side="lower",
        arc_center_side="lower",
    )
    fig_flipped = build_section_preview_figure(flipped_sec, machine_name="triple_single_down_up")
    ax_flipped = fig_flipped.axes[0]
    flipped_leader = _find_line_by_gid(ax_flipped, "r_form_leader_lower")
    assert flipped_leader is not None
    assert _find_line_by_gid(ax_flipped, "r_form_leader_upper") is None
    ftx, fty = float(flipped_leader.get_xdata()[0]), float(flipped_leader.get_ydata()[0])
    flipped_r = flipped_sec.forming_spec.R_form
    flipped_arc_base = sqrt(flipped_r**2 - (flipped_sec.guide_spec.guide_slot_width / 2.0) ** 2)
    flipped_center_y = flipped_sec.guide_spec.slot_base_height - flipped_arc_base
    flipped_top_y = (
        flipped_sec.guide_spec.slot_base_height
        + (flipped_r - flipped_arc_base)
        + flipped_sec.guide_spec.guide_thickness
    )
    assert hypot(ftx - flipped_sec.guide_spec.slot_center_offset, fty - flipped_center_y) == pytest.approx(
        flipped_r, abs=1e-6
    )
    assert abs(fty - flipped_top_y) > 2.0

    # 3. block_to_tile with arc_side="upper" (flat bottom, curved upper R).
    upper_sec = build_block_to_tile_section(finished, preform, arc_side="upper")
    fig_upper = build_section_preview_figure(upper_sec, machine_name="triple_single_up_up")
    ax_upper = fig_upper.axes[0]
    upper_leader = _find_line_by_gid(ax_upper, "r_form_leader_upper")
    assert upper_leader is not None
    assert _find_line_by_gid(ax_upper, "r_form_leader_lower") is None
    utx, uty = float(upper_leader.get_xdata()[0]), float(upper_leader.get_ydata()[0])
    u_base_y = upper_sec.guide_spec.slot_base_height
    u_top_y = u_base_y + upper_sec.guide_spec.guide_thickness
    upper_center_y = u_top_y - arc_base
    assert hypot(utx - upper_sec.guide_spec.slot_center_offset, uty - upper_center_y) == pytest.approx(
        r_form, abs=1e-6
    )
    assert abs(uty - u_base_y) > 2.0

    # 4. same_r_tile: both upper and lower R_form leaders bind to curved arcs.
    same_r_sec = build_tile_section(
        finished,
        preform_tolerance=ProductPreFormTolerance(upper=0.01, lower=-0.01),
    )
    fig_same_r = build_section_preview_figure(same_r_sec, machine_name="double_head_up_up")
    ax_same_r = fig_same_r.axes[0]
    sr_upper = _find_line_by_gid(ax_same_r, "r_form_leader_upper")
    sr_lower = _find_line_by_gid(ax_same_r, "r_form_leader_lower")
    assert sr_upper is not None and sr_lower is not None

    # 5. BlockGuideSection: rectangular cavity has zero R_form leaders.
    block_sec = build_block_guide_section(preform)
    fig_block = build_block_preview_figure(block_sec, load_machine_config("triple_single_down_up"))
    ax_block = fig_block.axes[0]
    assert _find_line_by_gid(ax_block, "r_form_leader_upper") is None
    assert _find_line_by_gid(ax_block, "r_form_leader_lower") is None


@pytest.mark.parametrize("relief_text", ["4-1", "4-0.6"])
@pytest.mark.parametrize(
    "cavity_mode",
    ["rectangular_block", "block_to_tile_lower", "block_to_tile_upper", "same_r_tile"],
)
def test_six_arc_relief_topology_across_all_cavity_types(
    cavity_mode: str,
    relief_text: str,
) -> None:
    """Fidelity Fix 2: all preview sections render the exact 4-outer + 2-R0.50 topology."""
    relief = parse_relief_spec(relief_text)
    finished = parse_company_tile_spec("R23.57*R21.53*6.56(-0.02/-0.04)*13.73*2.04")
    preform = parse_block_spec("13.73(+0.01/-0.01)*6.6(-0.02/-0.04)*2.4(+0.01/-0.01)")

    if cavity_mode == "rectangular_block":
        section = build_block_guide_section(preform, relief=relief)
        fig = build_block_preview_figure(section, load_machine_config("triple_single_down_up"))
    elif cavity_mode == "block_to_tile_lower":
        section = build_block_to_tile_section(finished, preform, arc_side="lower", relief=relief)
        fig = build_section_preview_figure(section, machine_name="triple_single_down_up")
    elif cavity_mode == "block_to_tile_upper":
        section = build_block_to_tile_section(finished, preform, arc_side="upper", relief=relief)
        fig = build_section_preview_figure(section, machine_name="triple_single_up_up")
    else:
        section = build_tile_section(
            finished,
            preform_tolerance=ProductPreFormTolerance(upper=0.01, lower=-0.01),
            relief=relief,
        )
        fig = build_section_preview_figure(section, machine_name="double_head_up_up")

    ax = fig.axes[0]
    arcs = _find_arcs_by_gid(ax)
    expected_outer = {"relief_outer_ul", "relief_outer_ll", "relief_outer_lr", "relief_outer_ur"}
    expected_center = {"relief_center_l", "relief_center_r"}
    assert set(arcs) == expected_outer | expected_center

    guide = section.guide_spec
    expected_outer_r = relief.relief_size / 2.0
    x_center = guide.slot_center_offset
    half_slot = guide.guide_slot_width / 2.0
    opening_half = guide.center_opening / 2.0

    # All 4 outer reliefs must have configured radius, CCW sweep > 180°, and bulge outward.
    for gid in expected_outer:
        arc = arcs[gid]
        assert arc.width / 2.0 == pytest.approx(expected_outer_r, abs=1e-9)
        assert arc.height / 2.0 == pytest.approx(expected_outer_r, abs=1e-9)
        sweep = _ccw_sweep_deg(arc)
        assert 200.0 < sweep < 330.0, f"{gid} sweep {sweep} is not an outer complement relief"
        mx, _ = _arc_midpoint(arc)
        if gid.endswith("l"):
            assert mx < x_center - half_slot
        else:
            assert mx > x_center + half_slot

    # Both center transitions stay fixed at R0.50 centered beside the real center opening.
    for gid, expected_cx in (
        ("relief_center_l", x_center - opening_half - 0.5),
        ("relief_center_r", x_center + opening_half + 0.5),
    ):
        arc = arcs[gid]
        assert arc.width / 2.0 == pytest.approx(0.5, abs=1e-9)
        assert arc.center[0] == pytest.approx(expected_cx, abs=1e-9)
        sweep = _ccw_sweep_deg(arc)
        assert 70.0 <= sweep <= 125.0

    # Centerline complies with AGENTS.md rule #1 (red dash-dot).
    center_line = _find_line_by_gid(ax, "section_center")
    assert center_line is not None
    assert center_line.get_linestyle() == "-."
    assert center_line.get_color() == "#dc2626"


@pytest.mark.parametrize("machine_id", ["triple_single_up_up", "triple_double_up_up_up"])
def test_fixed_top_gap_block_preview_matches_real_dxf_base_height(
    machine_id: str,
    tmp_path: Path,
) -> None:
    """Fidelity Fix 3: fixed_top_gap block previews use outer_height - top_gap - thickness."""
    machine = load_machine_config(machine_id)
    preform = parse_block_spec("13.73(+0.01/-0.01)*6.6(-0.02/-0.04)*2.4(+0.01/-0.01)")
    # Intentionally leave slot_base_height at default 12.0 to verify fixed_top_gap override.
    block_section = build_block_guide_section(
        preform,
        outer_width=machine.block_outer_width,
        center_opening=machine.section_center_opening,
    )
    assert block_section.guide_spec.slot_base_height == 12.0

    expected_base_y = (
        block_section.guide_spec.outer_height
        - machine.side_layout.block_fixed_top_gap
        - block_section.guide_spec.guide_thickness
    )
    assert expected_base_y != pytest.approx(12.0, abs=0.5)
    assert _resolve_block_slot_base_height(block_section, machine) == pytest.approx(
        expected_base_y, abs=1e-9
    )

    fig = build_block_preview_figure(block_section, machine)
    ax = fig.axes[0]
    bottom_line = _find_line_by_gid(ax, "cavity_bottom")
    top_left_line = _find_line_by_gid(ax, "cavity_top_left")
    assert bottom_line is not None and top_left_line is not None
    assert float(bottom_line.get_ydata()[0]) == pytest.approx(expected_base_y, abs=1e-9)
    assert float(top_left_line.get_ydata()[0]) == pytest.approx(
        block_section.guide_spec.outer_height - machine.side_layout.block_fixed_top_gap,
        abs=1e-9,
    )

    slot_base_texts = [t for t in ax.texts if t.get_gid() == "slot_base_text"]
    assert len(slot_base_texts) == 1
    assert slot_base_texts[0].get_text() == f"{expected_base_y:.2f}"

    # Verify the rendered PNG output is valid too.
    png_path = write_block_png_preview(block_section, machine, tmp_path / f"{machine_id}.png")
    _assert_valid_png(png_path)

    # For single-guide fixed_top_gap, cross-check against the real written DXF floor height.
    if machine.guide_sections == 1:
        dxf_path = tmp_path / f"{machine_id}.dxf"
        write_dxf(block_section, dxf_path, output_mode="release", machine_id=machine_id)
        doc = ezdxf.readfile(dxf_path)
        msp = doc.modelspace()
        fixed_bottom_ys = [
            float(e.dxf.start.y)
            for e in msp.query("LINE")
            if (
                e.dxf.layer == "FIXED_TEMPLATE"
                and abs(e.dxf.start.y - e.dxf.end.y) < 1e-4
                and abs(abs(e.dxf.end.x - e.dxf.start.x) - machine.block_outer_width) < 0.05
            )
        ]
        assert fixed_bottom_ys
        outer_bottom_y = min(fixed_bottom_ys)
        slot_horiz_ys = [
            float(e.dxf.start.y)
            for e in msp.query("LINE")
            if e.dxf.layer == "PARAM_SLOT" and abs(e.dxf.start.y - e.dxf.end.y) < 1e-4
        ]
        dxf_base_height = min(slot_horiz_ys) - outer_bottom_y
        assert dxf_base_height == pytest.approx(expected_base_y, abs=1e-4)


@pytest.mark.parametrize(
    ("machine_id", "expected_base_y"),
    [
        ("triple_single_down_up", 12.0),
        ("bed_618", 20.9),
    ],
)
def test_fixed_base_block_preview_uses_machine_slot_base_height(
    machine_id: str,
    expected_base_y: float,
) -> None:
    """Fixed-base machines retain their configured slot_base_height in block previews."""
    machine = load_machine_config(machine_id)
    preform = parse_block_spec("13.73(+0.01/-0.01)*6.6(-0.02/-0.04)*2.4(+0.01/-0.01)")
    block_section = build_block_guide_section(
        preform,
        outer_width=machine.block_outer_width,
        slot_base_height=machine.section_slot_base_height,
        center_opening=machine.section_center_opening,
    )
    fig = build_block_preview_figure(block_section, machine)
    ax = fig.axes[0]
    bottom_line = _find_line_by_gid(ax, "cavity_bottom")
    assert bottom_line is not None
    assert float(bottom_line.get_ydata()[0]) == pytest.approx(expected_base_y, abs=1e-9)
