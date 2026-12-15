from __future__ import annotations

import os
from math import atan2, cos, degrees, radians, sin, sqrt
from pathlib import Path
import tempfile
from typing import Any

os.environ.setdefault(
    "MPLCONFIGDIR",
    str(Path(tempfile.gettempdir()) / "cad_matplotlib_cache"),
)

import matplotlib

matplotlib.use("Agg")
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Arc

from .block_geometry import BlockGuideSection
from .geometry import Point, SectionProfile, TileSection, sample_profile
from .global_rules import CENTER_TRANSITION_RADIUS, format_dimension
from .machine_config import MachineConfig
from .side_view_config import SideViewLayoutConfig


def write_png_preview(
    profile: SectionProfile | TileSection,
    path: str | Path,
    side_layout: SideViewLayoutConfig | None = None,
    machine_name: str | None = None,
) -> Path:
    """Render a dimensioned guide-rail section for operator review.

    The preview intentionally contains no side projection.  Side-view geometry
    is an implementation detail of the DXF and made the former split preview
    too small to use as a release check.
    """
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Kept as an optional compatibility argument for callers outside this
    # project.  The intentionally section-only preview does not use it.
    del side_layout
    fig = build_section_preview_figure(profile, machine_name=machine_name)
    _save_figure_png(fig, output_path)
    return output_path


def write_block_png_preview(
    profile: BlockGuideSection,
    machine: MachineConfig,
    path: str | Path,
) -> Path:
    """Render the complete dimensioned block-guide section for review."""
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig = build_block_preview_figure(profile, machine)
    _save_figure_png(fig, output_path)
    return output_path


def build_section_preview_figure(
    profile: SectionProfile | TileSection,
    *,
    machine_name: str | None = None,
) -> Figure:
    """Build a thread-safe OO Matplotlib Figure for a tile or legacy section."""
    if isinstance(profile, TileSection):
        fig = Figure(figsize=(8.2, 8.0), dpi=180)
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        _draw_guide_control(ax, profile)
        title = _section_title(profile, machine_name)
    else:
        fig = Figure(figsize=(7.2, 6.8), dpi=180)
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        _draw_legacy_profile(ax, profile)
        title = "Guide rail section preview"

    _finalize_preview_axes(fig, ax, title)
    return fig


def build_block_preview_figure(
    profile: BlockGuideSection,
    machine: MachineConfig | None = None,
) -> Figure:
    """Build a thread-safe OO Matplotlib Figure for a rectangular block section."""
    fig = Figure(figsize=(8.2, 8.0), dpi=180)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    _draw_block_guide_control(ax, profile, machine=machine)
    title = (
        f"Guide rail section preview · {machine.machine_id}"
        if machine is not None
        else "Guide rail section preview"
    )
    _finalize_preview_axes(fig, ax, title)
    return fig


def _save_figure_png(fig: Figure, output_path: Path) -> None:
    canvas = fig.canvas if isinstance(fig.canvas, FigureCanvasAgg) else FigureCanvasAgg(fig)
    canvas.print_png(str(output_path))


def _finalize_preview_axes(fig: Figure, ax: Axes, title: str) -> None:
    ax.set_aspect("equal", adjustable="box")
    ax.set_axis_off()
    ax.set_title(title, fontsize=12, fontweight="bold", pad=16)
    ax.margins(x=0.18, y=0.20)
    fig.tight_layout()


def _resolve_block_slot_base_height(
    block_section: BlockGuideSection,
    machine: MachineConfig | None,
) -> float:
    """Resolve the true DXF cavity base height for a rectangular block section."""
    guide = block_section.guide_spec
    if (
        machine is not None
        and machine.side_layout.block_side_mode == "fixed_top_gap"
        and machine.side_layout.block_fixed_top_gap is not None
    ):
        return (
            guide.outer_height
            - machine.side_layout.block_fixed_top_gap
            - guide.guide_thickness
        )
    return guide.slot_base_height


def _section_title(profile: TileSection, machine_name: str | None) -> str:
    del profile
    title = "Guide rail section preview"
    if machine_name:
        return f"{title} · {machine_name}"
    return title


def _draw_legacy_profile(ax: Axes, profile: SectionProfile) -> None:
    """Retain a useful section-only preview for the legacy single-profile API."""
    points = sample_profile(profile, arc_samples=128)
    closed_points = points + [points[0]]
    ax.plot(
        [point.x for point in closed_points],
        [point.y for point in closed_points],
        color="#1f2937",
        linewidth=2.0,
    )
    _draw_centerline(ax, points)


def _draw_outer_frame(
    ax: Axes,
    half_outer: float,
    outer_height: float,
    x_center: float,
    opening_half: float,
    *,
    color: str = "#1f2937",
    linewidth: float = 1.5,
) -> None:
    """Draw the fixed guide outer frame with the top wire-entry opening cut out."""
    neck_left_x = x_center - opening_half
    neck_right_x = x_center + opening_half
    ax.plot([-half_outer, half_outer], [0.0, 0.0], color=color, linewidth=linewidth, gid="outer_bottom")
    ax.plot([-half_outer, -half_outer], [0.0, outer_height], color=color, linewidth=linewidth, gid="outer_left")
    ax.plot([half_outer, half_outer], [0.0, outer_height], color=color, linewidth=linewidth, gid="outer_right")
    ax.plot([-half_outer, neck_left_x], [outer_height, outer_height], color=color, linewidth=linewidth, gid="outer_top_left")
    ax.plot([neck_right_x, half_outer], [outer_height, outer_height], color=color, linewidth=linewidth, gid="outer_top_right")
    # Red dash-dot centerline matching SECTION_CENTER (AGENTS.md rule #1).
    ax.plot(
        [x_center, x_center],
        [-1.0, outer_height + 1.0],
        color="#dc2626",
        linewidth=0.9,
        linestyle="-.",
        gid="section_center",
    )


def _add_arc_patch(
    ax: Axes,
    center: tuple[float, float],
    radius: float,
    start_deg: float,
    end_deg: float,
    *,
    color: str,
    linewidth: float = 1.7,
    gid: str | None = None,
) -> Arc:
    patch = Arc(
        center,
        2.0 * radius,
        2.0 * radius,
        angle=0.0,
        theta1=start_deg % 360.0,
        theta2=end_deg % 360.0,
        color=color,
        linewidth=linewidth,
    )
    if gid is not None:
        patch.set_gid(gid)
    ax.add_patch(patch)
    return patch


def _draw_arc_curve(
    ax: Axes,
    center: Point,
    radius: float,
    start: Point,
    end: Point,
    *,
    clockwise: bool,
    color: str,
    linewidth: float = 1.7,
    gid: str | None = None,
    samples: int = 64,
) -> tuple[float, float]:
    """Plot an exact circular arc between two points and return its midpoint."""
    start_deg = _angle_deg(center, start)
    end_deg = _angle_deg(center, end)
    if clockwise:
        start_deg, end_deg = end_deg, start_deg
    sweep_deg = (end_deg - start_deg) % 360.0
    if sweep_deg <= 1e-9:
        sweep_deg = 360.0
    angles = [radians(start_deg + sweep_deg * i / samples) for i in range(samples + 1)]
    xs = [center.x + radius * cos(a) for a in angles]
    ys = [center.y + radius * sin(a) for a in angles]
    ax.plot(xs, ys, color=color, linewidth=linewidth, gid=gid)
    mid_angle = radians(start_deg + sweep_deg / 2.0)
    return (center.x + radius * cos(mid_angle), center.y + radius * sin(mid_angle))


def _draw_guide_control(ax: Axes, tile_section: TileSection) -> None:
    guide = tile_section.guide_spec
    half_outer = guide.outer_width / 2.0
    half_slot = guide.guide_slot_width / 2.0
    base_y = guide.slot_base_height
    x_center = guide.slot_center_offset
    left_x = x_center - half_slot
    right_x = x_center + half_slot
    r_form = tile_section.forming_spec.R_form
    r = guide.relief.relief_size / 2.0
    r_c = CENTER_TRANSITION_RADIUS
    opening_half = guide.center_opening / 2.0
    neck_left_x = x_center - opening_half
    neck_right_x = x_center + opening_half
    arc_base = sqrt(max(0.0, r_form**2 - half_slot**2))
    cavity_color = "#146c94"

    _draw_outer_frame(ax, half_outer, guide.outer_height, x_center, opening_half)
    ax.plot([-half_outer, half_outer], [base_y, base_y], color="#9ca3af", linewidth=0.8, linestyle="--", gid="slot_base_datum")

    r_targets: list[dict[str, Any]] = []
    thickness_reference_y = base_y
    thickness_reference_x = right_x

    if tile_section.process_type in {"block_to_tile", "block_to_bread"} and tile_section.arc_side == "lower":
        arc_center_side = tile_section.arc_center_side or "upper"
        arc_sagitta = r_form - arc_base
        thickness_reference_y = base_y + arc_sagitta if arc_center_side == "lower" else base_y
        thickness_reference_x = x_center if arc_center_side == "lower" else right_x
        top_y = thickness_reference_y + guide.guide_thickness
        lower_center = Point(
            x_center,
            base_y + arc_base if arc_center_side == "upper" else base_y - arc_base,
        )
        center_left_relief = Point(neck_left_x - r_c, top_y + r_c)
        center_right_relief = Point(neck_right_x + r_c, top_y + r_c)

        # Vertical neck & slot side lines + flat upper plane segments.
        ax.plot([neck_left_x, neck_left_x], [center_left_relief.y, guide.outer_height], color=cavity_color, linewidth=1.7)
        ax.plot([neck_right_x, neck_right_x], [center_right_relief.y, guide.outer_height], color=cavity_color, linewidth=1.7)
        ax.plot([left_x + r, center_left_relief.x], [top_y, top_y], color=cavity_color, linewidth=1.7)
        ax.plot([center_right_relief.x, right_x - r], [top_y, top_y], color=cavity_color, linewidth=1.7)
        ax.plot([left_x, left_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7)
        ax.plot([right_x, right_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7)

        # Upper 2 outer reliefs (flat top) + 2 center R0.50 transitions.
        _add_arc_patch(ax, (left_x, top_y), r, 0.0, 270.0, color=cavity_color, gid="relief_outer_ul")
        _add_arc_patch(ax, (right_x, top_y), r, 270.0, 180.0, color=cavity_color, gid="relief_outer_ur")
        _add_arc_patch(ax, center_left_relief.as_tuple(), r_c, 270.0, 0.0, color=cavity_color, gid="relief_center_l")
        _add_arc_patch(ax, center_right_relief.as_tuple(), r_c, 180.0, 270.0, color=cavity_color, gid="relief_center_r")

        # Lower 2 outer reliefs + lower main R_form arc.
        lower_left_tangent = Point(left_x, base_y + r)
        lower_right_tangent = Point(right_x, base_y + r)
        lower_left_int = _select_circle_intersection(lower_center, r_form, Point(left_x, base_y), r, "right")
        lower_right_int = _select_circle_intersection(lower_center, r_form, Point(right_x, base_y), r, "left")
        _add_arc_patch(
            ax,
            (left_x, base_y),
            r,
            _angle_deg(Point(left_x, base_y), lower_left_tangent),
            _angle_deg(Point(left_x, base_y), lower_left_int),
            color=cavity_color,
            gid="relief_outer_ll",
        )
        _add_arc_patch(
            ax,
            (right_x, base_y),
            r,
            _angle_deg(Point(right_x, base_y), lower_right_int),
            _angle_deg(Point(right_x, base_y), lower_right_tangent),
            color=cavity_color,
            gid="relief_outer_lr",
        )
        lower_mid = _draw_arc_curve(
            ax,
            lower_center,
            r_form,
            lower_right_int,
            lower_left_int,
            clockwise=(arc_center_side == "upper"),
            color=cavity_color,
            gid="main_arc_lower",
        )
        r_targets.append(
            {
                "side": "lower",
                "target": lower_mid,
                "label_end": (right_x + 4.0, base_y - 3.0),
                "ha": "left",
                "gid": "r_form_leader_lower",
            }
        )
    elif tile_section.process_type in {"block_to_tile", "block_to_bread"}:
        # Upper-facing flat-arc cavity: curved upper R_form, flat lower plane.
        top_y = base_y + guide.guide_thickness
        upper_center = Point(x_center, top_y - arc_base)
        upper_left_relief = Point(left_x, top_y)
        upper_right_relief = Point(right_x, top_y)
        upper_left_int = _select_circle_intersection(upper_center, r_form, upper_left_relief, r, "right")
        upper_right_int = _select_circle_intersection(upper_center, r_form, upper_right_relief, r, "left")
        center_left_relief = _center_opening_arc_relief_center(upper_center, r_form, neck_left_x, r_c, side="left")
        center_right_relief = _center_opening_arc_relief_center(upper_center, r_form, neck_right_x, r_c, side="right")
        center_left_tangent = _external_circle_tangent_point(upper_center, r_form, center_left_relief, r_c)
        center_right_tangent = _external_circle_tangent_point(upper_center, r_form, center_right_relief, r_c)

        ax.plot([neck_left_x, neck_left_x], [center_left_relief.y, guide.outer_height], color=cavity_color, linewidth=1.7)
        ax.plot([neck_right_x, neck_right_x], [center_right_relief.y, guide.outer_height], color=cavity_color, linewidth=1.7)
        ax.plot([left_x, left_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7)
        ax.plot([right_x, right_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7)
        ax.plot([left_x + r, right_x - r], [base_y, base_y], color=cavity_color, linewidth=1.7)

        # 4 outer reliefs (all >180 deg) + 2 center R0.50 reliefs.
        _add_arc_patch(ax, (left_x, base_y), r, 90.0, 0.0, color=cavity_color, gid="relief_outer_ll")
        _add_arc_patch(ax, (right_x, base_y), r, 180.0, 90.0, color=cavity_color, gid="relief_outer_lr")
        _add_arc_patch(
            ax,
            upper_left_relief.as_tuple(),
            r,
            _angle_deg(upper_left_relief, upper_left_int),
            _angle_deg(upper_left_relief, Point(left_x, top_y - r)),
            color=cavity_color,
            gid="relief_outer_ul",
        )
        _add_arc_patch(
            ax,
            upper_right_relief.as_tuple(),
            r,
            _angle_deg(upper_right_relief, Point(right_x, top_y - r)),
            _angle_deg(upper_right_relief, upper_right_int),
            color=cavity_color,
            gid="relief_outer_ur",
        )
        _add_arc_patch(
            ax,
            center_left_relief.as_tuple(),
            r_c,
            _angle_deg(center_left_relief, center_left_tangent),
            _angle_deg(center_left_relief, Point(neck_left_x, center_left_relief.y)),
            color=cavity_color,
            gid="relief_center_l",
        )
        _add_arc_patch(
            ax,
            center_right_relief.as_tuple(),
            r_c,
            _angle_deg(center_right_relief, Point(neck_right_x, center_right_relief.y)),
            _angle_deg(center_right_relief, center_right_tangent),
            color=cavity_color,
            gid="relief_center_r",
        )

        _draw_arc_curve(
            ax,
            upper_center,
            r_form,
            center_left_tangent,
            upper_left_int,
            clockwise=False,
            color=cavity_color,
            gid="main_arc_upper_left",
        )
        upper_right_mid = _draw_arc_curve(
            ax,
            upper_center,
            r_form,
            upper_right_int,
            center_right_tangent,
            clockwise=False,
            color=cavity_color,
            gid="main_arc_upper_right",
        )
        r_targets.append(
            {
                "side": "upper",
                "target": upper_right_mid,
                "label_end": (right_x + 3.8, top_y + 3.2),
                "ha": "left",
                "gid": "r_form_leader_upper",
            }
        )
    else:
        # Same-R tile cavity: both upper and lower surfaces are R_form arcs.
        top_y = base_y + guide.guide_thickness
        lower_center = Point(x_center, base_y - arc_base)
        upper_center = Point(x_center, top_y - arc_base)
        lower_left_relief = Point(left_x, base_y)
        lower_right_relief = Point(right_x, base_y)
        upper_left_relief = Point(left_x, top_y)
        upper_right_relief = Point(right_x, top_y)

        lower_left_int = _select_circle_intersection(lower_center, r_form, lower_left_relief, r, "right")
        lower_right_int = _select_circle_intersection(lower_center, r_form, lower_right_relief, r, "left")
        upper_left_int = _select_circle_intersection(upper_center, r_form, upper_left_relief, r, "right")
        upper_right_int = _select_circle_intersection(upper_center, r_form, upper_right_relief, r, "left")
        center_left_relief = _center_opening_arc_relief_center(upper_center, r_form, neck_left_x, r_c, side="left")
        center_right_relief = _center_opening_arc_relief_center(upper_center, r_form, neck_right_x, r_c, side="right")
        center_left_tangent = _external_circle_tangent_point(upper_center, r_form, center_left_relief, r_c)
        center_right_tangent = _external_circle_tangent_point(upper_center, r_form, center_right_relief, r_c)

        ax.plot([neck_left_x, neck_left_x], [center_left_relief.y, guide.outer_height], color=cavity_color, linewidth=1.7)
        ax.plot([neck_right_x, neck_right_x], [center_right_relief.y, guide.outer_height], color=cavity_color, linewidth=1.7)
        ax.plot([left_x, left_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7)
        ax.plot([right_x, right_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7)

        # 4 outer reliefs (all >180 deg) + 2 center R0.50 reliefs.
        _add_arc_patch(
            ax,
            upper_left_relief.as_tuple(),
            r,
            _angle_deg(upper_left_relief, upper_left_int),
            _angle_deg(upper_left_relief, Point(left_x, top_y - r)),
            color=cavity_color,
            gid="relief_outer_ul",
        )
        _add_arc_patch(
            ax,
            lower_left_relief.as_tuple(),
            r,
            _angle_deg(lower_left_relief, Point(left_x, base_y + r)),
            _angle_deg(lower_left_relief, lower_left_int),
            color=cavity_color,
            gid="relief_outer_ll",
        )
        _add_arc_patch(
            ax,
            lower_right_relief.as_tuple(),
            r,
            _angle_deg(lower_right_relief, lower_right_int),
            _angle_deg(lower_right_relief, Point(right_x, base_y + r)),
            color=cavity_color,
            gid="relief_outer_lr",
        )
        _add_arc_patch(
            ax,
            upper_right_relief.as_tuple(),
            r,
            _angle_deg(upper_right_relief, Point(right_x, top_y - r)),
            _angle_deg(upper_right_relief, upper_right_int),
            color=cavity_color,
            gid="relief_outer_ur",
        )
        _add_arc_patch(
            ax,
            center_left_relief.as_tuple(),
            r_c,
            _angle_deg(center_left_relief, center_left_tangent),
            _angle_deg(center_left_relief, Point(neck_left_x, center_left_relief.y)),
            color=cavity_color,
            gid="relief_center_l",
        )
        _add_arc_patch(
            ax,
            center_right_relief.as_tuple(),
            r_c,
            _angle_deg(center_right_relief, Point(neck_right_x, center_right_relief.y)),
            _angle_deg(center_right_relief, center_right_tangent),
            color=cavity_color,
            gid="relief_center_r",
        )

        lower_mid = _draw_arc_curve(
            ax,
            lower_center,
            r_form,
            lower_right_int,
            lower_left_int,
            clockwise=False,
            color=cavity_color,
            gid="main_arc_lower",
        )
        _draw_arc_curve(
            ax,
            upper_center,
            r_form,
            center_left_tangent,
            upper_left_int,
            clockwise=False,
            color=cavity_color,
            gid="main_arc_upper_left",
        )
        upper_right_mid = _draw_arc_curve(
            ax,
            upper_center,
            r_form,
            upper_right_int,
            center_right_tangent,
            clockwise=False,
            color=cavity_color,
            gid="main_arc_upper_right",
        )
        r_targets.append(
            {
                "side": "upper",
                "target": upper_right_mid,
                "label_end": (right_x + 3.8, top_y + 3.2),
                "ha": "left",
                "gid": "r_form_leader_upper",
            }
        )
        r_targets.append(
            {
                "side": "lower",
                "target": lower_mid,
                "label_end": (left_x - 5.2, base_y - 2.6),
                "ha": "right",
                "gid": "r_form_leader_lower",
            }
        )

    _draw_dimension_annotations(
        ax,
        tile_section,
        half_outer=half_outer,
        half_slot=half_slot,
        base_y=base_y,
        top_y=top_y,
        x_center=x_center,
        thickness_reference_x=thickness_reference_x,
        thickness_reference_y=thickness_reference_y,
        r_targets=r_targets,
    )


def _draw_block_guide_control(
    ax: Axes,
    block_section: BlockGuideSection,
    *,
    machine: MachineConfig | None = None,
) -> None:
    """Draw the block-preform guide with the exact 6-arc relief topology and height."""
    guide = block_section.guide_spec
    half_outer = guide.outer_width / 2.0
    half_slot = guide.guide_slot_width / 2.0
    base_y = _resolve_block_slot_base_height(block_section, machine)
    top_y = base_y + guide.guide_thickness
    x_center = guide.slot_center_offset
    left_x = x_center - half_slot
    right_x = x_center + half_slot
    r = guide.relief.relief_size / 2.0
    r_c = CENTER_TRANSITION_RADIUS
    opening_half = guide.center_opening / 2.0
    neck_left_x = x_center - opening_half
    neck_right_x = x_center + opening_half
    neck_bottom_y = top_y + r_c
    cavity_color = "#146c94"

    _draw_outer_frame(ax, half_outer, guide.outer_height, x_center, opening_half)

    # Exact rectangular 6-arc cavity lines matching src/dxf_writer.py:_add_block_slot_entities.
    ax.plot([neck_left_x, neck_left_x], [guide.outer_height, neck_bottom_y], color=cavity_color, linewidth=1.7)
    ax.plot([neck_right_x, neck_right_x], [guide.outer_height, neck_bottom_y], color=cavity_color, linewidth=1.7)
    ax.plot([left_x + r, right_x - r], [base_y, base_y], color=cavity_color, linewidth=1.7, gid="cavity_bottom")
    ax.plot([left_x, left_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7, gid="cavity_left")
    ax.plot([right_x, right_x], [base_y + r, top_y - r], color=cavity_color, linewidth=1.7, gid="cavity_right")
    ax.plot([left_x + r, neck_left_x - r_c], [top_y, top_y], color=cavity_color, linewidth=1.7, gid="cavity_top_left")
    ax.plot([neck_right_x + r_c, right_x - r], [top_y, top_y], color=cavity_color, linewidth=1.7, gid="cavity_top_right")

    # 4 outer relief arcs (270-degree complement arcs) + 2 center fixed R0.50 transitions.
    _add_arc_patch(ax, (left_x, top_y), r, 0.0, 270.0, color=cavity_color, gid="relief_outer_ul")
    _add_arc_patch(ax, (left_x, base_y), r, 90.0, 0.0, color=cavity_color, gid="relief_outer_ll")
    _add_arc_patch(ax, (right_x, base_y), r, 180.0, 90.0, color=cavity_color, gid="relief_outer_lr")
    _add_arc_patch(ax, (right_x, top_y), r, 270.0, 180.0, color=cavity_color, gid="relief_outer_ur")
    _add_arc_patch(ax, (neck_left_x - r_c, neck_bottom_y), r_c, 270.0, 0.0, color=cavity_color, gid="relief_center_l")
    _add_arc_patch(ax, (neck_right_x + r_c, neck_bottom_y), r_c, 180.0, 270.0, color=cavity_color, gid="relief_center_r")

    _draw_dimension_annotations(
        ax,
        block_section,
        half_outer=half_outer,
        half_slot=half_slot,
        base_y=base_y,
        top_y=top_y,
        x_center=x_center,
        thickness_reference_x=right_x,
        thickness_reference_y=base_y,
        r_targets=[],
    )


def _draw_dimension_annotations(
    ax: Axes,
    section: TileSection | BlockGuideSection,
    *,
    half_outer: float,
    half_slot: float,
    base_y: float,
    top_y: float,
    x_center: float,
    thickness_reference_x: float,
    thickness_reference_y: float,
    r_targets: list[dict[str, Any]],
) -> None:
    guide = section.guide_spec
    color = "#0b7f55"
    text_style = {"color": color, "fontsize": 9}
    left_x = x_center - half_slot
    right_x = x_center + half_slot

    slot_dim_y = min(base_y - 5.6, -4.5) if base_y < 6.0 else base_y - 5.6
    _plot_dimension_line(ax, (left_x, base_y), (left_x, slot_dim_y), color)
    _plot_dimension_line(ax, (right_x, base_y), (right_x, slot_dim_y), color)
    _plot_dimension_line(ax, (left_x, slot_dim_y), (right_x, slot_dim_y), color)
    ax.text(
        x_center,
        slot_dim_y - 0.5,
        guide.slot_width_dimension_text,
        ha="center",
        va="top",
        **text_style,
    )

    thickness_x = half_outer + 4.0
    _plot_dimension_line(ax, (thickness_reference_x, thickness_reference_y), (thickness_x, thickness_reference_y), color)
    _plot_dimension_line(ax, (right_x, top_y), (thickness_x, top_y), color)
    _plot_dimension_line(ax, (thickness_x, thickness_reference_y), (thickness_x, top_y), color)
    ax.text(
        thickness_x + 0.45,
        (thickness_reference_y + top_y) / 2.0,
        format_dimension(guide.guide_thickness),
        va="center",
        **text_style,
    )

    if isinstance(section, TileSection):
        r_label = f"R{format_dimension(section.forming_spec.R_form)}"
        for item in r_targets:
            tx, ty = item["target"]
            lx, ly = item["label_end"]
            ax.plot(
                [tx, lx],
                [ty, ly],
                color=color,
                linewidth=1.0,
                gid=item["gid"],
            )
            offset = 0.35 if item["ha"] == "left" else -0.35
            ax.text(
                lx + offset,
                ly,
                r_label,
                ha=item["ha"],
                va="center",
                **text_style,
            )

    r = guide.relief.relief_size / 2.0
    ax.plot(
        [left_x - r, left_x - 6.4],
        [top_y, top_y + 1.4],
        color=color,
        linewidth=1.0,
        gid="relief_leader",
    )
    ax.text(left_x - 6.8, top_y + 1.4, guide.relief.relief_label, ha="right", va="center", **text_style)

    opening_half = guide.center_opening / 2.0
    opening_dim_y = guide.outer_height + 3.0
    _plot_dimension_line(ax, (x_center - opening_half, guide.outer_height), (x_center - opening_half, opening_dim_y), color)
    _plot_dimension_line(ax, (x_center + opening_half, guide.outer_height), (x_center + opening_half, opening_dim_y), color)
    _plot_dimension_line(ax, (x_center - opening_half, opening_dim_y), (x_center + opening_half, opening_dim_y), color)
    ax.text(x_center, opening_dim_y + 0.45, format_dimension(guide.center_opening), ha="center", va="bottom", **text_style)

    outer_width_y = guide.outer_height + 7.2
    _plot_dimension_line(ax, (-half_outer, guide.outer_height), (-half_outer, outer_width_y), color)
    _plot_dimension_line(ax, (half_outer, guide.outer_height), (half_outer, outer_width_y), color)
    _plot_dimension_line(ax, (-half_outer, outer_width_y), (half_outer, outer_width_y), color)
    ax.text(x_center, outer_width_y + 0.45, format_dimension(guide.outer_width), ha="center", va="bottom", **text_style)

    outer_height_x = -half_outer - 5.2
    _plot_dimension_line(ax, (-half_outer, 0.0), (outer_height_x, 0.0), color)
    _plot_dimension_line(ax, (-half_outer, guide.outer_height), (outer_height_x, guide.outer_height), color)
    _plot_dimension_line(ax, (outer_height_x, 0.0), (outer_height_x, guide.outer_height), color)
    ax.text(outer_height_x - 0.45, guide.outer_height / 2.0, format_dimension(guide.outer_height), ha="right", va="center", **text_style)

    slot_base_x = half_outer + 7.4
    _plot_dimension_line(ax, (half_outer, 0.0), (slot_base_x, 0.0), color)
    _plot_dimension_line(ax, (right_x, base_y), (slot_base_x, base_y), color)
    _plot_dimension_line(ax, (slot_base_x, 0.0), (slot_base_x, base_y), color)
    ax.text(slot_base_x + 0.45, base_y / 2.0, format_dimension(base_y), va="center", gid="slot_base_text", **text_style)


def _plot_dimension_line(ax: Axes, start: tuple[float, float], end: tuple[float, float], color: str) -> None:
    ax.plot([start[0], end[0]], [start[1], end[1]], color=color, linewidth=0.9)


def _draw_centerline(ax: Axes, points: list[Point]) -> None:
    min_y = min(point.y for point in points)
    max_y = max(point.y for point in points)
    padding = max((max_y - min_y) * 0.08, 0.5)
    ax.plot(
        [0.0, 0.0],
        [min_y - padding, max_y + padding],
        color="#dc2626",
        linewidth=1.0,
        linestyle="-.",
    )


def _center_opening_arc_relief_center(
    upper_center: Point,
    radius: float,
    opening_x: float,
    relief_radius: float,
    *,
    side: str,
) -> Point:
    center_x = opening_x - relief_radius if side == "left" else opening_x + relief_radius
    dx = center_x - upper_center.x
    radicand = max(0.0, (radius + relief_radius) ** 2 - dx**2)
    return Point(center_x, upper_center.y + sqrt(radicand))


def _external_circle_tangent_point(
    main_center: Point,
    main_radius: float,
    relief_center: Point,
    relief_radius: float,
) -> Point:
    scale = main_radius / (main_radius + relief_radius)
    return Point(
        main_center.x + (relief_center.x - main_center.x) * scale,
        main_center.y + (relief_center.y - main_center.y) * scale,
    )


def _select_circle_intersection(
    center_a: Point,
    radius_a: float,
    center_b: Point,
    radius_b: float,
    side: str,
) -> Point:
    dx = center_b.x - center_a.x
    dy = center_b.y - center_a.y
    distance = sqrt(dx * dx + dy * dy)
    if distance <= 1e-12:
        return center_b
    a = (radius_a**2 - radius_b**2 + distance**2) / (2.0 * distance)
    h = sqrt(max(0.0, radius_a**2 - a**2))
    x2 = center_a.x + a * dx / distance
    y2 = center_a.y + a * dy / distance
    rx = -dy / distance
    ry = dx / distance
    candidates = (Point(x2 + h * rx, y2 + h * ry), Point(x2 - h * rx, y2 - h * ry))
    return min(candidates, key=lambda p: p.x) if side == "left" else max(candidates, key=lambda p: p.x)


def _angle_deg(center: Point, point: Point) -> float:
    return degrees(atan2(point.y - center.y, point.x - center.x)) % 360.0
