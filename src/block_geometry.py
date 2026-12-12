from __future__ import annotations

from dataclasses import dataclass
from math import sqrt
from typing import Any

from .spec_parser import (
    BlockSpec,
    FinishedSpec,
    GuideSpec,
    ProductPreFormTolerance,
    ReliefSpec,
)
from .global_rules import BLOCK_THICKNESS_CLEARANCE, CENTER_TRANSITION_RADIUS


@dataclass(frozen=True)
class BlockGuideSection:
    block_spec: BlockSpec
    guide_spec: GuideSpec
    slot_reference: str
    slot_reference_value: float
    slot_clearance: float | None
    finished_spec: FinishedSpec | None = None
    process_type: str = "block"

    @property
    def spec(self) -> BlockSpec:
        return self.block_spec

    @property
    def preform_block_spec(self) -> BlockSpec:
        return self.block_spec

    @property
    def process_length(self) -> float:
        return self.block_spec.length

    @property
    def process_thickness(self) -> float:
        return self.block_spec.thickness_mid


class BlockReliefGeometryError(ValueError):
    """The explicit rectangular groove/relief combination cannot be generated."""


def _circle_intersection_x(
    center_a: tuple[float, float],
    radius_a: float,
    center_b: tuple[float, float],
    radius_b: float,
    side: str,
) -> float:
    dx = center_b[0] - center_a[0]
    dy = center_b[1] - center_a[1]
    distance = sqrt(dx * dx + dy * dy)
    if distance <= 1e-12:
        raise BlockReliefGeometryError("避空圆与主圆弧圆心重合，无法生成有效型腔交点。")
    a = (radius_a**2 - radius_b**2 + distance**2) / (2.0 * distance)
    h_sq = radius_a**2 - a**2
    if h_sq < -1e-9:
        raise BlockReliefGeometryError(
            f"侧部避空圆（R{radius_b:.2f}）与主圆弧（R{radius_a:.2f}）无交点，无法生成闭合槽口。"
        )
    h = sqrt(max(0.0, h_sq))
    x2 = center_a[0] + a * dx / distance
    rx = -dy / distance
    candidates = (x2 + h * rx, x2 - h * rx)
    return min(candidates) if side == "left" else max(candidates)


def validate_block_relief_geometry(
    guide: GuideSpec,
    *,
    slot_base_height_override: float | None = None,
    outer_height_override: float | None = None,
    outer_width_override: float | None = None,
) -> None:
    """Reject relief overlap or vertical/horizontal overflow before constructing DXF entities."""
    diameter = guide.relief.relief_size
    relief_radius = diameter / 2.0
    if guide.guide_thickness <= diameter:
        raise BlockReliefGeometryError(
            f"导轨厚度 {guide.guide_thickness:.2f} mm 无法容纳当前避空："
            f"{guide.relief.relief_count} 处直径 {diameter:.2f} mm（R{relief_radius:.2f}）。"
            f"当前几何要求导轨厚度大于 {diameter:.2f} mm。请由工艺确认适用的避空方案。"
        )
    minimum_width = guide.center_opening + max(
        2.0 * diameter,
        2.0 * CENTER_TRANSITION_RADIUS + diameter,
    )
    if guide.guide_slot_width <= minimum_width:
        raise BlockReliefGeometryError(
            f"槽宽 {guide.guide_slot_width:.2f} mm 无法容纳当前避空："
            f"中心开口 {guide.center_opening:.2f} mm，"
            f"中心固定 R{CENTER_TRANSITION_RADIUS:.2f}，"
            f"{guide.relief.relief_count} 处直径 {diameter:.2f} mm（R{relief_radius:.2f}），"
            f"当前几何要求槽宽大于 {minimum_width:.2f} mm。"
            "请核对规格，或由工艺确认适用的窄槽避空方案；程序不会自动改变尺寸。"
        )
    outer_width = (
        guide.outer_width
        if outer_width_override is None
        else float(outer_width_override)
    )
    if guide.guide_slot_width + diameter >= outer_width - 1e-6:
        raise BlockReliefGeometryError(
            f"槽宽 {guide.guide_slot_width:.2f} mm 与两侧避空（直径 {diameter:.2f} mm，单侧半径 R{relief_radius:.2f}）"
            f"总宽 {guide.guide_slot_width + diameter:.2f} mm 超出或触及导轨外框宽度 {outer_width:.2f} mm，"
            "无法在导轨内生成闭合槽口。请核对规格或机台外框宽度。"
        )
    slot_base = (
        guide.slot_base_height
        if slot_base_height_override is None
        else float(slot_base_height_override)
    )
    outer_height = (
        guide.outer_height
        if outer_height_override is None
        else float(outer_height_override)
    )
    top_y = slot_base + guide.guide_thickness
    neck_bottom_y = top_y + CENTER_TRANSITION_RADIUS
    max_cavity_y = max(neck_bottom_y, top_y + relief_radius)
    if max_cavity_y >= outer_height - 1e-6:
        raise BlockReliefGeometryError(
            f"型腔顶部高度 {max_cavity_y:.2f} mm（槽底 {slot_base:.2f} mm + 导轨厚度 "
            f"{guide.guide_thickness:.2f} mm + 上部过渡 {max(CENTER_TRANSITION_RADIUS, relief_radius):.2f} mm）"
            f"超出或触及导轨外框高度 {outer_height:.2f} mm，无法生成闭合上口。"
        )
    if slot_base - relief_radius <= 1e-6:
        raise BlockReliefGeometryError(
            f"槽底高度 {slot_base:.2f} mm 过低，避空半径 R{relief_radius:.2f} 超出或触及导轨底面。"
        )


def validate_section_cavity_geometry(
    section: Any,
    machine: Any | None = None,
    *,
    slot_base_height_override: float | None = None,
    outer_height_override: float | None = None,
    outer_width_override: float | None = None,
) -> None:
    """Unified pre-validation for rectangular, block-to-tile, and same-R tile cavities."""
    guide: GuideSpec = section.guide_spec
    outer_height = (
        guide.outer_height
        if outer_height_override is None
        else float(outer_height_override)
    )
    if outer_width_override is not None:
        outer_width = float(outer_width_override)
    elif machine is not None:
        outer_width = min(
            float(guide.outer_width),
            float(getattr(machine, "section_outer_width", guide.outer_width)),
        )
    else:
        outer_width = float(guide.outer_width)
    if slot_base_height_override is not None:
        slot_base = float(slot_base_height_override)
    elif (
        machine is not None
        and getattr(getattr(machine, "side_layout", None), "block_side_mode", None)
        == "fixed_top_gap"
        and getattr(getattr(machine, "side_layout", None), "block_fixed_top_gap", None)
        is not None
        and (
            isinstance(section, BlockGuideSection)
            or getattr(machine, "guide_sections", 1) == 2
        )
    ):
        slot_base = (
            outer_height
            - float(machine.side_layout.block_fixed_top_gap)
            - guide.guide_thickness
        )
    else:
        slot_base = guide.slot_base_height

    # Enforce shared thickness, relief-vs-opening width clearance, outer width, and baseline bounds.
    diameter = guide.relief.relief_size
    relief_radius = diameter / 2.0
    if guide.guide_thickness <= diameter:
        raise BlockReliefGeometryError(
            f"导轨厚度 {guide.guide_thickness:.2f} mm 无法容纳当前避空："
            f"{guide.relief.relief_count} 处直径 {diameter:.2f} mm（R{relief_radius:.2f}）。"
            f"当前几何要求导轨厚度大于 {diameter:.2f} mm。请由工艺确认适用的避空方案。"
        )
    minimum_width = guide.center_opening + max(
        2.0 * diameter,
        2.0 * CENTER_TRANSITION_RADIUS + diameter,
    )
    if guide.guide_slot_width <= minimum_width:
        raise BlockReliefGeometryError(
            f"槽宽 {guide.guide_slot_width:.2f} mm 无法容纳当前避空："
            f"中心开口 {guide.center_opening:.2f} mm，"
            f"中心固定 R{CENTER_TRANSITION_RADIUS:.2f}，"
            f"{guide.relief.relief_count} 处直径 {diameter:.2f} mm（R{relief_radius:.2f}），"
            f"当前几何要求槽宽大于 {minimum_width:.2f} mm。"
            "请核对规格，或由工艺确认适用的窄槽避空方案；程序不会自动改变尺寸。"
        )
    if guide.guide_slot_width + diameter >= outer_width - 1e-6:
        raise BlockReliefGeometryError(
            f"槽宽 {guide.guide_slot_width:.2f} mm 与两侧避空（直径 {diameter:.2f} mm，单侧半径 R{relief_radius:.2f}）"
            f"总宽 {guide.guide_slot_width + diameter:.2f} mm 超出或触及导轨外框宽度 {outer_width:.2f} mm，"
            "无法在导轨内生成闭合槽口。请核对规格或机台外框宽度。"
        )
    if slot_base - relief_radius <= 1e-6:
        raise BlockReliefGeometryError(
            f"槽底高度 {slot_base:.2f} mm 过低，避空半径 R{relief_radius:.2f} 超出或触及导轨底面。"
        )

    if isinstance(section, BlockGuideSection):
        top_y = slot_base + guide.guide_thickness
        neck_bottom_y = top_y + CENTER_TRANSITION_RADIUS
        max_cavity_y = max(neck_bottom_y, top_y + relief_radius)
        if max_cavity_y >= outer_height - 1e-6:
            raise BlockReliefGeometryError(
                f"型腔顶部高度 {max_cavity_y:.2f} mm（槽底 {slot_base:.2f} mm + 导轨厚度 "
                f"{guide.guide_thickness:.2f} mm + 上部过渡 {max(CENTER_TRANSITION_RADIUS, relief_radius):.2f} mm）"
                f"超出或触及导轨外框高度 {outer_height:.2f} mm，无法生成闭合上口。"
            )
        return

    # Curved topologies: block_to_tile, block_to_bread, and same_r_tile ("tile").
    forming_spec = getattr(section, "forming_spec", None)
    if forming_spec is None:
        return
    radius = float(forming_spec.R_form)
    half_slot = guide.guide_slot_width / 2.0
    opening_half = guide.center_opening / 2.0
    if half_slot >= radius:
        raise BlockReliefGeometryError(
            f"槽宽 {guide.guide_slot_width:.2f} mm 必须小于 2 * R_form（{2.0 * radius:.2f} mm），"
            "无法构造主圆弧型腔。"
        )
    if relief_radius >= radius:
        raise BlockReliefGeometryError(
            f"避空半径 R{relief_radius:.2f} 不能大于或等于主圆弧半径 R{radius:.2f}。"
        )

    arc_base = sqrt(radius**2 - half_slot**2)
    arc_sagitta = radius - arc_base
    process_type = getattr(section, "process_type", "tile")
    arc_side = getattr(section, "arc_side", None)
    arc_center_side = getattr(section, "arc_center_side", None) or "upper"

    if process_type == "block_to_tile" and arc_side == "lower":
        lower_center_y = (
            slot_base + arc_base
            if arc_center_side == "upper"
            else slot_base - arc_base
        )
        lower_left_x = _circle_intersection_x(
            (0.0, lower_center_y), radius, (-half_slot, slot_base), relief_radius, "right"
        )
        lower_right_x = _circle_intersection_x(
            (0.0, lower_center_y), radius, (half_slot, slot_base), relief_radius, "left"
        )
        if lower_left_x >= lower_right_x - 1e-6:
            raise BlockReliefGeometryError(
                f"槽宽 {guide.guide_slot_width:.2f} mm 与主圆弧 R{radius:.2f}、避空 R{relief_radius:.2f} "
                "相交后下弧有效跨度不足，无法生成有效主圆弧。"
            )
        thickness_ref_y = (
            slot_base + arc_sagitta if arc_center_side == "lower" else slot_base
        )
        top_y = thickness_ref_y + guide.guide_thickness
        neck_bottom_y = top_y + CENTER_TRANSITION_RADIUS
        max_cavity_y = max(neck_bottom_y, top_y + relief_radius)
        if max_cavity_y >= outer_height - 1e-6:
            raise BlockReliefGeometryError(
                f"型腔顶部高度 {max_cavity_y:.2f} mm 超出或触及导轨外框高度 {outer_height:.2f} mm，"
                "无法生成闭合上口。"
            )
        if arc_center_side == "upper" and slot_base - arc_sagitta <= 1e-6:
            raise BlockReliefGeometryError(
                f"下弧最低点 {slot_base - arc_sagitta:.2f} mm 超出或触及导轨底面。"
            )
        return

    # Upper-facing flat-arc (block_to_tile upper / block_to_bread) or same_r_tile ("tile").
    top_y = slot_base + guide.guide_thickness
    upper_center_y = top_y - arc_base
    upper_left_x = _circle_intersection_x(
        (0.0, upper_center_y), radius, (-half_slot, top_y), relief_radius, "right"
    )
    upper_right_x = _circle_intersection_x(
        (0.0, upper_center_y), radius, (half_slot, top_y), relief_radius, "left"
    )
    center_relief_dx = opening_half + CENTER_TRANSITION_RADIUS
    combined_radius = radius + CENTER_TRANSITION_RADIUS
    if center_relief_dx >= combined_radius - 1e-6:
        raise BlockReliefGeometryError(
            f"中心开口 {guide.center_opening:.2f} mm 与中心固定 R{CENTER_TRANSITION_RADIUS:.2f} "
            f"超出主圆弧 R{radius:.2f} 的有效相切范围。"
        )
    center_relief_y = upper_center_y + sqrt(combined_radius**2 - center_relief_dx**2)
    scale = radius / combined_radius
    center_left_tangent_x = -center_relief_dx * scale
    center_right_tangent_x = center_relief_dx * scale
    if (
        center_left_tangent_x <= upper_left_x + 1e-6
        or center_right_tangent_x >= upper_right_x - 1e-6
    ):
        raise BlockReliefGeometryError(
            f"槽宽 {guide.guide_slot_width:.2f} mm、主圆弧 R{radius:.2f} 与避空 R{relief_radius:.2f}、"
            f"中心开口 {guide.center_opening:.2f} mm（固定 R{CENTER_TRANSITION_RADIUS:.2f}）"
            "在上弧切点处发生重叠，无法生成有效短弧。请核对规格或避空方案；程序不会自动改变尺寸。"
        )
    if process_type == "tile":
        lower_center_y = slot_base - arc_base
        lower_left_x = _circle_intersection_x(
            (0.0, lower_center_y), radius, (-half_slot, slot_base), relief_radius, "right"
        )
        lower_right_x = _circle_intersection_x(
            (0.0, lower_center_y), radius, (half_slot, slot_base), relief_radius, "left"
        )
        if lower_left_x >= lower_right_x - 1e-6:
            raise BlockReliefGeometryError(
                f"槽宽 {guide.guide_slot_width:.2f} mm 与主圆弧 R{radius:.2f}、避空 R{relief_radius:.2f} "
                "相交后下弧有效跨度不足，无法生成有效主圆弧。"
            )
    max_cavity_y = max(center_relief_y, top_y + relief_radius, top_y + arc_sagitta)
    if max_cavity_y >= outer_height - 1e-6:
        raise BlockReliefGeometryError(
            f"型腔顶部高度 {max_cavity_y:.2f} mm 超出或触及导轨外框高度 {outer_height:.2f} mm，"
            "无法生成闭合上口。"
        )


def build_block_guide_section(
    spec: BlockSpec,
    relief: ReliefSpec | None = None,
    machining_allowance: float = 0.18,
    guide_extra_clearance: float = 0.07,
    thickness_clearance_mid: float | None = None,
    slot_width_tolerance: float = 0.01,
    slot_reference: str = "length",
    slot_clearance: float | None = 0.05,
    outer_width: float = 35.0,
    slot_base_height: float = 12.0,
    center_opening: float = 2.0,
    finished_spec: FinishedSpec | None = None,
    process_type: str = "block",
) -> BlockGuideSection:
    if slot_reference not in {"length", "width"}:
        raise ValueError("slot_reference must be 'length' or 'width'.")
    if (
        process_type == "block_to_bread_rectangular"
        and slot_reference == "width"
        and not spec.has_width_tolerance
    ):
        raise ValueError(
            "方块成型磨前宽度必须包含上下公差，例如 22(-0.02/-0.04)。"
        )
    slot_reference_value = getattr(spec, slot_reference)
    preform_tolerance = ProductPreFormTolerance(upper=0.0, lower=0.0)
    if slot_reference == "length" and spec.has_length_tolerance:
        preform_tolerance = ProductPreFormTolerance(
            upper=spec.length_tolerance_upper,
            lower=spec.length_tolerance_lower,
        )
    elif slot_reference == "width" and spec.has_width_tolerance:
        preform_tolerance = ProductPreFormTolerance(
            upper=spec.width_tolerance_upper,
            lower=spec.width_tolerance_lower,
        )
    guide_spec = GuideSpec(
        # QG thickness clearance is based on the actual preform thickness
        # midpoint, so asymmetric incoming tolerances must affect the groove.
        finished_thickness=spec.thickness_mid,
        chord_width=slot_reference_value,
        machining_allowance=machining_allowance,
        guide_extra_clearance=guide_extra_clearance,
        thickness_clearance_mid=(
            BLOCK_THICKNESS_CLEARANCE
            if thickness_clearance_mid is None
            else thickness_clearance_mid
        ),
        slot_width_tolerance=slot_width_tolerance,
        preform_tolerance=preform_tolerance,
        relief=relief,
        outer_width=outer_width,
        slot_base_height=slot_base_height,
        center_offset=center_opening,
        tolerance_slot_clearance=slot_clearance,
        use_tolerance_based_slot_width=True,
    )
    validate_block_relief_geometry(guide_spec)
    return BlockGuideSection(
        block_spec=spec,
        guide_spec=guide_spec,
        slot_reference=slot_reference,
        slot_reference_value=slot_reference_value,
        slot_clearance=slot_clearance,
        finished_spec=finished_spec,
        process_type=process_type,
    )
