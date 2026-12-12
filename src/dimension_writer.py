from __future__ import annotations

from dataclasses import dataclass
from math import acos, asin, atan2, cos, degrees, hypot, radians, sin
from pathlib import Path

from .annotation_metrics import annotation_text_extents
from .geometry import TileSection
from .dimension_roles import (
    SECTION_CENTER_OPENING,
    SECTION_FIXED_HEIGHT,
    SECTION_FIXED_WIDTH,
    SECTION_GUIDE_THICKNESS,
    SECTION_R_FORM,
    SECTION_RELIEF_DIAMETER,
    SECTION_RELIEF_RADIUS,
    SECTION_SLOT_BASE_HEIGHT,
    SECTION_SLOT_WIDTH,
    set_dimension_role,
)
from .global_rules import CENTER_TRANSITION_RADIUS, format_dimension
from .template_paths import LEGACY_TEMPLATE_ROOT, legacy_template_path


SECTION_DIMENSION_TEMPLATE_PATH = legacy_template_path("section_dimension_template.dxf")
DIMENSION_LAYER = "DIMENSION"
DIMENSION_TEXT_FALLBACK_LAYER = "DIMENSION_TEXT_FALLBACK"
TEXT_NOTE_LAYER = "TEXT_NOTE"
DIMENSION_TEXT_STYLE = "CAD_DIM_TEXT"
TEXT_HEIGHT = 1.4
TEMPLATE_DIMENSION_STYLE = "TH_GBDIM"
TEMPLATE_DIMENSION_TEXT_HEIGHT = 3.5
DIMENSION_OVERRIDES = {
    "dimtxt": TEXT_HEIGHT,
    "dimclrt": 3,
    "dimclrd": 3,
    "dimclre": 3,
    "dimasz": 1.0,
    "dimexe": 0.8,
    "dimexo": 0.3,
}


@dataclass(frozen=True)
class SlotDimensionGeometry:
    left_x: float
    right_x: float
    base_y: float
    top_y: float
    opening_left_x: float
    opening_right_x: float
    center_x: float
    outer_left: float
    outer_right: float
    outer_bottom: float
    outer_top: float
    upper_radius_center: tuple[float, float]
    lower_radius_center: tuple[float, float]
    relief_radius: float
    center_transition_radius: float = CENTER_TRANSITION_RADIUS
    center_transition_left_center: tuple[float, float] | None = None
    center_transition_right_center: tuple[float, float] | None = None
    thickness_reference_y: float | None = None
    thickness_reference_x: float | None = None

    @property
    def slot_width(self) -> float:
        return self.right_x - self.left_x

    @property
    def guide_thickness(self) -> float:
        return self.top_y - self.guide_thickness_base_y

    @property
    def guide_thickness_base_y(self) -> float:
        return self.base_y if self.thickness_reference_y is None else self.thickness_reference_y

    @property
    def guide_thickness_reference_x(self) -> float:
        return self.right_x if self.thickness_reference_x is None else self.thickness_reference_x

    @property
    def center_opening(self) -> float:
        return self.opening_right_x - self.opening_left_x

    @property
    def outer_width(self) -> float:
        return self.outer_right - self.outer_left

    @property
    def outer_height(self) -> float:
        return self.outer_top - self.outer_bottom

    @property
    def slot_base_height(self) -> float:
        return self.base_y - self.outer_bottom


def add_text_label(
    modelspace,
    text: str,
    insert: tuple[float, float],
    layer: str = DIMENSION_TEXT_FALLBACK_LAYER,
    height: float = TEXT_HEIGHT,
    rotation: float = 0.0,
) -> None:
    """Add one visible fallback text label for CAD viewers."""
    if layer not in (DIMENSION_LAYER, DIMENSION_TEXT_FALLBACK_LAYER, TEXT_NOTE_LAYER):
        raise ValueError("dimension text must be placed on DIMENSION, DIMENSION_TEXT_FALLBACK, or TEXT_NOTE layer.")

    dxfattribs = {
        "layer": layer,
        "height": height,
        "insert": insert,
        "style": _dimension_text_style(modelspace),
        "rotation": rotation,
    }
    text_entity = modelspace.add_text(text, dxfattribs=dxfattribs)
    text_entity.set_placement(insert)


def add_linear_dimension_with_text(
    modelspace,
    start: tuple[float, float],
    end: tuple[float, float],
    dimension_line_start: tuple[float, float],
    dimension_line_end: tuple[float, float],
    text: str,
    text_insert: tuple[float, float],
    angle: float = 0.0,
    text_rotation: float | None = None,
    layer: str = DIMENSION_LAYER,
    fallback_layer: str = DIMENSION_TEXT_FALLBACK_LAYER,
    include_fallback: bool = True,
    include_native: bool = True,
    role: str | None = None,
    dimstyle: str = "Standard",
    dimension_text_height: float = TEXT_HEIGHT,
):
    native_dimension = None
    if include_native:
        native_dimension = _add_native_linear_dimension(
            modelspace,
            start,
            end,
            dimension_line_start,
            text,
            text_insert,
            angle=angle,
            text_rotation=text_rotation,
            layer=layer,
            dimstyle=dimstyle,
            dimension_text_height=dimension_text_height,
        )
        if role is not None:
            set_dimension_role(native_dimension, role)
    if include_fallback:
        _add_line(modelspace, start, dimension_line_start, layer=fallback_layer)
        _add_line(modelspace, end, dimension_line_end, layer=fallback_layer)
        _add_line(modelspace, dimension_line_start, dimension_line_end, layer=fallback_layer)
        add_text_label(
            modelspace,
            text,
            text_insert,
            layer=fallback_layer,
            rotation=0.0 if text_rotation is None else text_rotation,
        )
    if not include_native and not include_fallback:
        add_text_label(
            modelspace,
            text,
            text_insert,
            layer=layer,
            rotation=0.0 if text_rotation is None else text_rotation,
        )
    return native_dimension


def add_radius_dimension_with_text(
    modelspace,
    leader_start: tuple[float, float],
    leader_end: tuple[float, float],
    text: str,
    text_insert: tuple[float, float],
    center: tuple[float, float] | None = None,
    radius: float | None = None,
    angle: float | None = None,
    layer: str = DIMENSION_LAYER,
    fallback_layer: str = DIMENSION_TEXT_FALLBACK_LAYER,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    if include_native and center is not None and radius is not None and angle is not None:
        _add_native_radius_dimension(
            modelspace,
            center=center,
            radius=radius,
            angle=angle,
            text=text,
            location=text_insert,
            layer=layer,
        )
    if include_fallback:
        _add_line(modelspace, leader_start, leader_end, layer=fallback_layer)
        add_text_label(modelspace, text, text_insert, layer=fallback_layer)
    if not include_native and not include_fallback:
        add_text_label(modelspace, text, text_insert, layer=layer)


def add_slot_width_dimension(
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    y = geometry.base_y - 19.2
    native_dimension = add_linear_dimension_with_text(
        modelspace,
        (geometry.left_x, geometry.base_y),
        (geometry.right_x, geometry.base_y),
        (geometry.left_x, y + 1.0),
        (geometry.right_x, y + 1.0),
        tile_section.guide_spec.slot_width_dimension_text,
        (geometry.center_x - 2.4, y - 1.0),
        angle=0.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )
    if native_dimension is not None:
        apply_linear_outside_extension(native_dimension, "right")


def add_guide_thickness_dimension(
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    x = geometry.right_x + 27.45
    thickness_base_y = geometry.guide_thickness_base_y
    thickness_reference_x = geometry.guide_thickness_reference_x
    add_linear_dimension_with_text(
        modelspace,
        (thickness_reference_x, thickness_base_y),
        (thickness_reference_x, geometry.top_y),
        (x - 1.0, thickness_base_y),
        (x - 1.0, geometry.top_y),
        f"{geometry.guide_thickness:.2f}",
        (x + 0.4, (thickness_base_y + geometry.top_y) / 2.0 - 0.35),
        angle=90.0,
        text_rotation=90.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def add_r_form_dimension(
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    r_text = f"R{tile_section.forming_spec.R_form:.2f}"
    add_radius_dimension_with_text(
        modelspace,
        (geometry.center_x + 1.4, geometry.top_y + 0.2),
        (geometry.right_x + 4.0, geometry.top_y + 4.0),
        r_text,
        (geometry.right_x + 4.3, geometry.top_y + 4.0),
        center=geometry.upper_radius_center,
        radius=tile_section.forming_spec.R_form,
        angle=32.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )
    add_radius_dimension_with_text(
        modelspace,
        (geometry.center_x - 1.4, geometry.base_y + 0.2),
        (geometry.left_x - 7.0, geometry.base_y - 3.0),
        r_text,
        (geometry.left_x - 11.5, geometry.base_y - 3.7),
        center=geometry.lower_radius_center,
        radius=tile_section.forming_spec.R_form,
        angle=145.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def add_radius_dimension(modelspace, tile_section: TileSection, geometry: SlotDimensionGeometry) -> None:
    add_r_form_dimension(modelspace, tile_section, geometry)


def add_relief_note(modelspace, tile_section: TileSection, geometry: SlotDimensionGeometry) -> None:
    _add_line(
        modelspace,
        (geometry.left_x, geometry.top_y - geometry.relief_radius),
        (geometry.left_x - 8.4, geometry.top_y + 1.2),
        layer=TEXT_NOTE_LAYER,
    )
    add_text_label(
        modelspace,
        tile_section.guide_spec.relief.relief_label,
        (geometry.left_x - 10.8, geometry.top_y + 1.0),
        layer=TEXT_NOTE_LAYER,
    )


def add_relief_dimension(
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    add_radius_dimension_with_text(
        modelspace,
        (geometry.left_x, geometry.top_y - geometry.relief_radius),
        (geometry.left_x - 8.4, geometry.top_y + 1.2),
        tile_section.guide_spec.relief.relief_label,
        (geometry.left_x - 10.8, geometry.top_y + 1.0),
        center=(geometry.left_x, geometry.top_y),
        radius=geometry.relief_radius,
        angle=180.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def add_center_offset_dimension(
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    y = geometry.outer_top + 4.9
    add_linear_dimension_with_text(
        modelspace,
        (geometry.opening_left_x, geometry.outer_top),
        (geometry.opening_right_x, geometry.outer_top),
        (geometry.opening_left_x, y - 0.6),
        (geometry.opening_right_x, y - 0.6),
        format_dimension(geometry.center_opening),
        (geometry.center_x - 0.55, y + 0.4),
        angle=0.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def add_fixed_template_dimensions(
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    _add_outer_width_dimension(modelspace, geometry, include_fallback=include_fallback, include_native=include_native)
    _add_outer_height_dimension(modelspace, geometry, include_fallback=include_fallback, include_native=include_native)
    _add_slot_base_dimension(modelspace, geometry, include_fallback=include_fallback, include_native=include_native)


def add_section_template_dimensions(
    doc,
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    template_path: str | Path = SECTION_DIMENSION_TEMPLATE_PATH,
    skip_secondary_relief_dimension: bool = False,
) -> None:
    try:
        import ezdxf
    except ImportError as exc:
        raise RuntimeError("ezdxf is required for native section dimensions.") from exc

    path = Path(template_path)
    if not path.exists():
        raise FileNotFoundError(f"Section dimension template not found: {path}")
    from .dxf_writer import load_cached_template_readonly

    source_doc = load_cached_template_readonly(path)
    source_dimensions = list(source_doc.modelspace().query("DIMENSION"))
    from .section_dimension_spec import infer_section_frame
    source_frame = infer_section_frame(source_dimensions)

    flat_arc_radius_dimensions = [
        entity
        for entity in source_dimensions
        if entity.dimtype == 4
        and (_safe_measurement(entity) or 0.0) > 5.0
    ]
    selected_flat_arc_radius = None
    if tile_section.process_type == "block_to_tile" and flat_arc_radius_dimensions:
        selected_flat_arc_radius = (
            min(
                flat_arc_radius_dimensions,
                key=lambda entity: float(entity.dxf.defpoint.y),
            )
            if tile_section.arc_side == "lower"
            else max(
                flat_arc_radius_dimensions,
                key=lambda entity: float(entity.dxf.defpoint.y),
            )
        )
    has_secondary_relief = (
        not skip_secondary_relief_dimension
        and any(_dimension_text(entity).startswith("2-") for entity in source_dimensions)
    )
    for entity in source_doc.modelspace():
        if entity.dxftype() != "DIMENSION":
            continue
        if (
            selected_flat_arc_radius is not None
            and entity in flat_arc_radius_dimensions
            and entity is not selected_flat_arc_radius
        ):
            continue
        if skip_secondary_relief_dimension and _dimension_text(entity).startswith("2-"):
            continue
        copied = copy_template_dimension_without_associations(entity)
        if source_frame is not None and copied.dimtype in {0, 1}:
            dx = geometry.outer_left - source_frame.left
            dy = geometry.outer_bottom - source_frame.bottom
            for name in ("defpoint", "text_midpoint"):
                if copied.dxf.hasattr(name):
                    point = copied.dxf.get(name)
                    copied.dxf.set(name, (point.x + dx, point.y + dy, point.z))

        copied.dxf.layer = DIMENSION_LAYER
        role = _update_section_dimension(
            copied,
            tile_section,
            geometry,
            prefer_upper_r_form_left=has_secondary_relief,
        )
        _sync_actual_measurement(copied)
        try:
            modelspace.add_entity(copied)
        except Exception:
            continue
        if role is not None:
            set_dimension_role(copied, role)
        try:
            if (int(copied.dxf.get("dimtype", 0)) & 15) in {0, 1}:
                render_linear_dimension(copied)
            else:
                copied.render()
        except Exception:
            pass
        _sync_custom_dimension_block_layout(copied)
        _sync_dimension_block_text(copied)


def _safe_measurement(entity) -> float | None:
    try:
        return float(entity.get_measurement())
    except Exception:
        return None


def add_bed_618_r_form_dimensions(
    doc,
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    template_path: str | Path,
) -> None:
    try:
        import ezdxf
    except ImportError as exc:
        raise RuntimeError("ezdxf is required for native section dimensions.") from exc

    from .dxf_writer import load_cached_template_readonly

    source_doc = load_cached_template_readonly(template_path)
    source_radius_dimensions = [
        entity
        for entity in source_doc.modelspace().query("DIMENSION")
        if entity.dimtype == 4 and _dimension_text(entity).startswith("2-")
    ]
    if not source_radius_dimensions:
        return
    source = source_radius_dimensions[0]
    sides = (
        (tile_section.arc_side == "lower",)
        if tile_section.process_type == "block_to_tile"
        else (True, False)
    )
    for is_lower in sides:
        copied = copy_template_dimension_without_associations(source)
        copied.dxf.layer = DIMENSION_LAYER
        center = geometry.lower_radius_center if is_lower else geometry.upper_radius_center
        target, leader_end, text_midpoint, text_rotation = _r_form_dimension_layout(
            geometry,
            tile_section.forming_spec.R_form,
            is_lower=is_lower,
            prefer_left=True,
        )
        _set_radius_definition_to_target(copied, center, target)
        copied._cad_custom_dimension_layout = {
            "kind": "radius",
            "target": target,
            "leader_end": leader_end,
            "text_midpoint": text_midpoint,
            "text_rotation": text_rotation,
        }
        copied.dxf.text = f"R{tile_section.forming_spec.R_form:.2f}"
        copied.dxf.text_midpoint = (text_midpoint[0], text_midpoint[1], 0.0)
        copied.dxf.actual_measurement = tile_section.forming_spec.R_form
        try:
            modelspace.add_entity(copied)
        except Exception:
            continue
        set_dimension_role(copied, SECTION_R_FORM)
        try:
            copied.render()
        except Exception:
            pass
        _sync_custom_dimension_block_layout(copied)
        _sync_dimension_block_text(copied)


def copy_template_dimension_without_associations(entity):
    """Copy a template DIMENSION without stale AutoCAD association objects.

    Template dimensions are used for their drawing style and annotation layout,
    but their DIMASSOC data points to geometry that is replaced during this
    generation.  Carrying that relationship into the new document is both
    invalid and unsupported by ezdxf, so the copied dimension is deliberately
    detached before its definition points are rebuilt.
    """
    from ezdxf.entities.copy import CopySettings, CopyStrategy

    try:
        strategy = CopyStrategy(CopySettings(copy_extension_dict=False))
        return entity.copy(copy_strategy=strategy)
    except Exception as exc:
        raise RuntimeError("Failed to copy template DIMENSION without DIMASSOC.") from exc


def add_template_dimensions(modelspace, tile_section: TileSection, geometry: SlotDimensionGeometry) -> None:
    add_fixed_template_dimensions(modelspace, tile_section, geometry)


def _add_outer_width_dimension(
    modelspace,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    y = geometry.outer_top + 19.2
    add_linear_dimension_with_text(
        modelspace,
        (geometry.outer_left, geometry.outer_top),
        (geometry.outer_right, geometry.outer_top),
        (geometry.outer_left, y - 0.7),
        (geometry.outer_right, y - 0.7),
        format_dimension(geometry.outer_width),
        (geometry.center_x - 0.8, y + 0.4),
        angle=0.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def _add_outer_height_dimension(
    modelspace,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    x = geometry.outer_left - 21.0
    add_linear_dimension_with_text(
        modelspace,
        (geometry.outer_left, geometry.outer_bottom),
        (geometry.outer_left, geometry.outer_top),
        (x + 0.8, geometry.outer_bottom),
        (x + 0.8, geometry.outer_top),
        format_dimension(geometry.outer_height),
        (x - 2.5, (geometry.outer_bottom + geometry.outer_top) / 2.0),
        angle=90.0,
        text_rotation=90.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def _add_slot_base_dimension(
    modelspace,
    geometry: SlotDimensionGeometry,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    x = geometry.outer_right + 6.6
    add_linear_dimension_with_text(
        modelspace,
        (geometry.right_x, geometry.base_y),
        (geometry.outer_right, geometry.outer_bottom),
        (x - 0.9, geometry.base_y),
        (x - 0.9, geometry.outer_bottom),
        format_dimension(geometry.slot_base_height),
        (x + 0.4, (geometry.outer_bottom + geometry.base_y) / 2.0),
        angle=90.0,
        text_rotation=90.0,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def _add_line(modelspace, start: tuple[float, float], end: tuple[float, float], layer: str = DIMENSION_LAYER) -> None:
    modelspace.add_line(start, end, dxfattribs={"layer": layer})


def _update_section_dimension(
    entity,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    *,
    prefer_upper_r_form_left: bool = False,
) -> str | None:
    """Rebind one archived template dimension and return the role it now plays."""
    measurement = float(entity.get_measurement())
    text = entity.dxf.text
    if abs(measurement - geometry.outer_height) < 0.05:
        _set_linear_definition(entity, (geometry.outer_left, geometry.outer_top), (geometry.outer_left, geometry.outer_bottom))
        _set_dimension_text(entity, format_dimension(geometry.outer_height))
        return SECTION_FIXED_HEIGHT
    elif abs(measurement - geometry.outer_width) < 0.05 or (
        _is_horizontal_linear_dimension(entity) and 25.0 <= measurement <= 45.0
    ):
        _set_linear_definition(entity, (geometry.outer_left, geometry.outer_top), (geometry.outer_right, geometry.outer_top))
        _set_dimension_text(entity, format_dimension(geometry.outer_width))
        return SECTION_FIXED_WIDTH
    elif abs(measurement - geometry.slot_base_height) < 0.05 or (
        _is_verticalish_linear_dimension(entity)
        and 5.0 <= measurement <= 25.0
    ):
        _set_linear_definition(entity, (geometry.outer_right, geometry.base_y), (geometry.outer_right, geometry.outer_bottom))
        _set_dimension_text(entity, format_dimension(geometry.slot_base_height))
        return SECTION_SLOT_BASE_HEIGHT
    elif _is_horizontal_linear_dimension(entity) and (
        abs(measurement - geometry.center_opening) < 0.05
        or 1.0 <= measurement <= 4.0
    ):
        _set_linear_definition(entity, (geometry.opening_left_x, geometry.outer_top), (geometry.opening_right_x, geometry.outer_top))
        _set_dimension_text(entity, format_dimension(geometry.center_opening))
        return SECTION_CENTER_OPENING
    elif _is_slot_width_dimension(entity, measurement, text, geometry):
        _set_linear_definition(entity, (geometry.left_x, geometry.base_y), (geometry.right_x, geometry.base_y))
        _set_dimension_text(
            entity,
            tile_section.guide_spec.slot_width_dimension_text,
        )
        entity._cad_custom_dimension_layout = {
            "kind": "linear_outside",
            "direction": "right",
        }
        return SECTION_SLOT_WIDTH
    elif _is_guide_thickness_dimension(entity, measurement, geometry):
        _set_linear_definition(
            entity,
            (geometry.guide_thickness_reference_x, geometry.top_y),
            (geometry.guide_thickness_reference_x, geometry.guide_thickness_base_y),
        )
        _set_dimension_text(entity, f"{geometry.guide_thickness:.2f}")
        return SECTION_GUIDE_THICKNESS
    elif text.startswith("4-") or text.startswith("2-") or measurement < 1.0:
        old_center = entity.dxf.defpoint if entity.dxf.hasattr("defpoint") else None
        old_text_midpoint = entity.dxf.text_midpoint if entity.dxf.hasattr("text_midpoint") else None
        is_center_transition = text.startswith("2-")
        if is_center_transition:
            new_center = _relief_dimension_center(
                entity,
                geometry,
                center_transition=True,
            )
            _set_relief_radius_definition(
                entity,
                new_center,
                geometry,
                center_transition=True,
            )
            if old_center is not None and old_text_midpoint is not None and entity.dxf.hasattr("text_midpoint"):
                text_midpoint = (
                    new_center[0] + (old_text_midpoint.x - old_center.x),
                    new_center[1] + (old_text_midpoint.y - old_center.y),
                    0.0,
                )
                entity.dxf.text_midpoint = text_midpoint
                entity._cad_custom_dimension_layout = {
                    "kind": "relief_text",
                    "text_midpoint": (text_midpoint[0], text_midpoint[1]),
                }
            _set_dimension_text(
                entity,
                f"2-R{format_dimension(geometry.center_transition_radius)}",
            )
            return SECTION_RELIEF_RADIUS
        new_center = (geometry.right_x, geometry.top_y)
        relief_angle_deg = 40.0
        ux = cos(radians(relief_angle_deg))
        uy = sin(radians(relief_angle_deg))
        target = (
            new_center[0] + ux * geometry.relief_radius,
            new_center[1] + uy * geometry.relief_radius,
        )
        # Switch archived 4-R diameter dimension to radius base type so group 10/15
        # bind center -> arc point with R_relief measurement and single leader.
        entity.dxf.dimtype = (int(entity.dxf.dimtype) & ~0x0F) | 4
        _set_radius_definition_to_target(
            entity,
            new_center,
            target,
        )
        leader_end = (target[0] + ux * 8.5, target[1] + uy * 8.5)
        text_midpoint = (
            target[0] + ux * 5.5 - uy * 0.9,
            target[1] + uy * 5.5 + ux * 0.9,
        )
        if entity.dxf.hasattr("text_midpoint"):
            entity.dxf.text_midpoint = (text_midpoint[0], text_midpoint[1], 0.0)
        entity._cad_custom_dimension_layout = {
            "kind": "radius",
            "target": target,
            "leader_end": leader_end,
            "text_midpoint": text_midpoint,
            "text_rotation": relief_angle_deg,
        }
        _set_dimension_text(entity, tile_section.guide_spec.relief.relief_label)
        return SECTION_RELIEF_DIAMETER
    elif abs(measurement - 17.45) < 0.05 or (
        (int(entity.dxf.dimtype) & 15) == 4 and measurement > 5.0
    ):
        is_lower = (
            tile_section.arc_side == "lower"
            if tile_section.process_type == "block_to_tile"
            else entity.dxf.defpoint.y < 31.7
        )
        center = geometry.lower_radius_center if is_lower else geometry.upper_radius_center
        target, leader_end, text_midpoint, text_rotation = _r_form_dimension_layout(
            geometry,
            tile_section.forming_spec.R_form,
            is_lower=is_lower,
            prefer_left=prefer_upper_r_form_left,
        )
        _set_radius_definition_to_target(entity, center, target)
        entity._cad_custom_dimension_layout = {
            "kind": "radius",
            "target": target,
            "leader_end": leader_end,
            "text_midpoint": text_midpoint,
            "text_rotation": text_rotation,
        }
        if entity.dxf.hasattr("text_midpoint"):
            entity.dxf.text_midpoint = (text_midpoint[0], text_midpoint[1], 0.0)
        _set_dimension_text(entity, f"R{tile_section.forming_spec.R_form:.2f}")
        return SECTION_R_FORM
    return None


def _sync_actual_measurement(entity) -> None:
    try:
        entity.dxf.actual_measurement = float(entity.get_measurement())
    except Exception:
        pass


def _dimension_text(entity) -> str:
    return entity.dxf.text if entity.dxf.hasattr("text") else ""


def _format_compact_decimal(value: float) -> str:
    return format_dimension(value)


def _is_horizontal_linear_dimension(entity) -> bool:
    if not (entity.dxf.hasattr("defpoint2") and entity.dxf.hasattr("defpoint3")):
        return False
    return abs(entity.dxf.defpoint2.y - entity.dxf.defpoint3.y) <= 0.001


def _is_verticalish_linear_dimension(entity) -> bool:
    if not (entity.dxf.hasattr("defpoint2") and entity.dxf.hasattr("defpoint3")):
        return False
    return abs(entity.dxf.defpoint2.y - entity.dxf.defpoint3.y) > 0.001


def _is_slot_width_dimension(
    entity,
    measurement: float,
    text: str,
    geometry: SlotDimensionGeometry,
) -> bool:
    if not _is_horizontal_linear_dimension(entity):
        return False
    if "±" in text or "<>" in text:
        return True
    if not (3.0 <= measurement <= 20.0):
        return False
    return abs(entity.dxf.defpoint2.y - geometry.base_y) <= 2.0


def _is_guide_thickness_dimension(
    entity,
    measurement: float,
    geometry: SlotDimensionGeometry,
) -> bool:
    if not _is_verticalish_linear_dimension(entity):
        return False
    # The center opening is a horizontal datum; a vertical dimension in this
    # range is the guide-thickness dimension even when its historical value is
    # numerically close to the (possibly narrow) actual opening.
    return 0.5 <= measurement <= 5.0


def _set_linear_definition(entity, first: tuple[float, float], second: tuple[float, float]) -> None:
    if entity.dxf.hasattr("defpoint2"):
        entity.dxf.defpoint2 = (first[0], first[1], 0.0)
    if entity.dxf.hasattr("defpoint3"):
        entity.dxf.defpoint3 = (second[0], second[1], 0.0)


def _set_radius_definition(entity, center: tuple[float, float], radius: float) -> None:
    if not entity.dxf.hasattr("defpoint4"):
        return
    old_center = entity.dxf.defpoint
    old_point = entity.dxf.defpoint4
    angle = atan2(old_point.y - old_center.y, old_point.x - old_center.x)
    entity.dxf.defpoint = (center[0], center[1], 0.0)
    entity.dxf.defpoint4 = (
        center[0] + radius * cos(angle),
        center[1] + radius * sin(angle),
        0.0,
    )


def _set_relief_radius_definition(
    entity,
    center: tuple[float, float],
    geometry: SlotDimensionGeometry,
    *,
    center_transition: bool = False,
) -> None:
    if not entity.dxf.hasattr("defpoint4"):
        return
    radius = (
        geometry.center_transition_radius
        if center_transition
        else geometry.relief_radius
    )
    if center_transition:
        direction = 1.0 if center[0] < geometry.center_x else -1.0
        entity.dxf.defpoint = (center[0], center[1], 0.0)
        entity.dxf.defpoint4 = (
            center[0] + direction * radius,
            center[1],
            0.0,
        )
        return
    if (int(entity.dxf.dimtype) & 15) == 3:
        old_p1 = entity.dxf.defpoint
        old_p2 = entity.dxf.defpoint4
        dx = float(old_p2.x) - float(old_p1.x)
        dy = float(old_p2.y) - float(old_p1.y)
        length = (dx * dx + dy * dy) ** 0.5
        if length > 1e-9:
            ux, uy = dx / length, dy / length
        else:
            ux, uy = 0.70710678, 0.70710678
        entity.dxf.defpoint = (
            center[0] - ux * radius,
            center[1] - uy * radius,
            0.0,
        )
        entity.dxf.defpoint4 = (
            center[0] + ux * radius,
            center[1] + uy * radius,
            0.0,
        )
        return
    slot_mid_y = (geometry.base_y + geometry.top_y) / 2.0
    direction = -1.0 if center[1] >= slot_mid_y else 1.0
    entity.dxf.defpoint = (center[0], center[1], 0.0)
    entity.dxf.defpoint4 = (
        center[0],
        center[1] + direction * radius,
        0.0,
    )


def _set_radius_definition_to_target(
    entity,
    center: tuple[float, float],
    target: tuple[float, float],
) -> None:
    if not entity.dxf.hasattr("defpoint4"):
        return
    entity.dxf.defpoint = (center[0], center[1], 0.0)
    entity.dxf.defpoint4 = (target[0], target[1], 0.0)


def _r_form_dimension_max_dx(
    geometry: SlotDimensionGeometry,
    radius: float,
    requested_dx: float,
) -> float | None:
    """Largest horizontal offset that keeps the leader target on the retained main arc.

    The side relief arcs trim ``alpha`` radians off each end of the nominal main arc,
    so the usable half span is ``asin(half_slot / R) - alpha``.  A fixed fraction of
    the half slot (the previous layout) overshoots that span for narrow, small-R
    slots and leaves the radius dimension target outside the real geometry.
    """
    half_slot = geometry.slot_width / 2.0
    relief_radius = geometry.relief_radius
    if radius <= 0.0 or relief_radius <= 0.0 or not (0.0 < half_slot < radius):
        return None
    relief_cosine = 1.0 - (relief_radius * relief_radius) / (2.0 * radius * radius)
    alpha = acos(min(1.0, max(-1.0, relief_cosine)))
    beta_limit = asin(half_slot / radius) - alpha
    beta_requested = asin(min(1.0, abs(requested_dx) / radius))
    # Historical layouts place the leader just inside the trimmed endpoint;
    # leave them untouched.  Only clamp when the requested target actually
    # overshoots the retained arc, then keep a small angular margin.
    if beta_requested <= beta_limit + radians(0.01):
        return None
    margin = radians(0.2)
    if beta_limit <= margin:
        return None
    return radius * sin(beta_limit - margin)


def _r_form_dimension_outer_limit_dx(
    geometry: SlotDimensionGeometry,
    radius: float,
) -> float | None:
    half_slot = geometry.slot_width / 2.0
    relief_radius = geometry.relief_radius
    if radius <= 0.0 or relief_radius <= 0.0 or not (0.0 < half_slot < radius):
        return None
    relief_cosine = 1.0 - (relief_radius * relief_radius) / (2.0 * radius * radius)
    alpha = acos(min(1.0, max(-1.0, relief_cosine)))
    beta_limit = asin(half_slot / radius) - alpha
    if beta_limit <= 0.0:
        return None
    return radius * sin(beta_limit)


def _r_form_dimension_layout(
    geometry: SlotDimensionGeometry,
    radius: float,
    is_lower: bool,
    prefer_left: bool = False,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], float]:
    half_slot = geometry.slot_width / 2.0
    half_opening = geometry.center_opening / 2.0
    if is_lower:
        center = geometry.lower_radius_center
        dx = min(max(half_slot * 0.78, 0.1), max(half_slot - geometry.relief_radius * 0.25, 0.1))
    else:
        center = geometry.upper_radius_center
        dx = min(max((half_slot + half_opening) / 2.0, 0.1), max(half_slot - geometry.relief_radius * 0.25, 0.1))
    max_dx = _r_form_dimension_max_dx(geometry, radius, dx)
    if max_dx is not None:
        dx = max_dx
    if not is_lower and radius > 0.0:
        center_r = geometry.center_transition_radius
        min_retained_dx = (half_opening + center_r) * radius / (radius + center_r)
        outer_retained_dx = _r_form_dimension_outer_limit_dx(geometry, radius)
        if outer_retained_dx is not None and min_retained_dx < outer_retained_dx - 1e-6:
            if dx <= min_retained_dx + 1e-4 or dx >= outer_retained_dx - 1e-4:
                dx = (min_retained_dx + outer_retained_dx) / 2.0
    y = center[1] + (radius * radius - dx * dx) ** 0.5
    if not is_lower:
        if prefer_left:
            target = (center[0] - dx, y)
            angle_deg = 126.0
            text_rotation = -54.0
        else:
            target = (center[0] + dx, y)
            angle_deg = 58.0
            text_rotation = 58.0
        ux = cos(radians(angle_deg))
        uy = sin(radians(angle_deg))
        # Extend upper R_form leaders cleanly past outer_top so the label never
        # sits on the top frame line or the wire-entry walls.
        rise_past_top = max(6.5 * uy, (geometry.outer_top - target[1]) + 5.2)
        text_dist = rise_past_top / max(uy, 1e-6)
        leader_len = text_dist + 3.0
    else:
        target = (center[0] + dx, y)
        angle_deg = -65.0
        text_rotation = angle_deg
        ux = cos(radians(angle_deg))
        uy = sin(radians(angle_deg))
        leader_len = 7.5
        text_dist = 4.8
    leader_end = (target[0] + ux * leader_len, target[1] + uy * leader_len)
    rot_rad = radians(text_rotation)
    text_midpoint = (
        target[0] + ux * text_dist - sin(rot_rad) * 0.9,
        target[1] + uy * text_dist + cos(rot_rad) * 0.9,
    )
    return target, leader_end, text_midpoint, text_rotation


def _radius_dimension_center(entity, geometry: SlotDimensionGeometry) -> tuple[float, float]:
    if entity.dxf.defpoint.y < 31.7:
        return geometry.lower_radius_center
    return geometry.upper_radius_center


def _relief_dimension_center(
    entity,
    geometry: SlotDimensionGeometry,
    *,
    center_transition: bool = False,
) -> tuple[float, float]:
    source = entity.dxf.defpoint
    if center_transition:
        if source.x < geometry.center_x:
            if geometry.center_transition_left_center is not None:
                return geometry.center_transition_left_center
            return (
                geometry.opening_left_x - geometry.center_transition_radius,
                geometry.top_y + geometry.center_transition_radius,
            )
        if geometry.center_transition_right_center is not None:
            return geometry.center_transition_right_center
        return (
            geometry.opening_right_x + geometry.center_transition_radius,
            geometry.top_y + geometry.center_transition_radius,
        )
    if source.x < (geometry.left_x + geometry.right_x) / 2.0:
        x = geometry.left_x
    else:
        x = geometry.right_x
    if source.y > (geometry.base_y + geometry.top_y) / 2.0:
        y = geometry.top_y
    else:
        y = geometry.base_y
    return (x, y)


def _set_dimension_text(entity, text: str) -> None:
    entity.dxf.text = text


def canonicalize_linear_defpoints(target) -> bool:
    """Ensure ``(defpoint3 - defpoint2) · (cos(angle), sin(angle)) >= 0``.

    Upstream ``ezdxf`` 1.4.4 ``LinearDimension.add_arrows()`` computes arrow
    angles from ``dimension.dxf.angle`` while ``add_arrow_extension_lines()``
    uses the normalized vector ``dim_line_end - dim_line_start``.  Whenever
    those two vectors are antiparallel, ``ezdxf`` flips both arrowheads
    (crushing them inside on small spans or pointing them outside on large
    spans).  Swapping ``defpoint2`` and ``defpoint3`` is 100% AutoCAD/DXF
    equivalent and guarantees aligned arrow and extension-line geometry.
    """
    dimension = getattr(target, "dimension", target)
    if dimension is None or not hasattr(dimension, "dxf"):
        return False
    dimtype = int(dimension.dxf.get("dimtype", 0)) & 15
    if dimtype != 0:
        return False
    if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
        return False
    angle_deg = float(dimension.dxf.get("angle", 0.0) or 0.0)
    theta = radians(angle_deg)
    p2 = dimension.dxf.defpoint2
    p3 = dimension.dxf.defpoint3
    proj = (float(p3.x) - float(p2.x)) * cos(theta) + (float(p3.y) - float(p2.y)) * sin(theta)
    if proj < -1e-9:
        dimension.dxf.defpoint2 = (float(p3.x), float(p3.y), float(p3.z))
        dimension.dxf.defpoint3 = (float(p2.x), float(p2.y), float(p2.z))
        return True
    return False


def _cleanup_orphaned_dimension_block(doc, old_block_name: str, new_block_name: str) -> None:
    """Remove an orphaned `*D` block after re-rendering so stale template text never lingers."""
    if not doc or not old_block_name or old_block_name == new_block_name:
        return
    if old_block_name not in doc.blocks:
        return
    try:
        still_referenced = any(
            entity.dxf.hasattr("geometry") and entity.dxf.geometry == old_block_name
            for entity in doc.modelspace().query("DIMENSION")
        )
    except Exception:
        still_referenced = True
    if still_referenced:
        return
    try:
        doc.blocks.delete_block(old_block_name, safe=False)
    except Exception:
        # Fallback: clear text entities so stale template strings cannot leak.
        for block_entity in doc.blocks[old_block_name]:
            if block_entity.dxftype() == "TEXT":
                block_entity.dxf.text = ""
            elif block_entity.dxftype() == "MTEXT":
                block_entity.text = ""


def render_linear_dimension(target, *, clear_user_location: bool = False):
    """Canonically order linear definition points and render the ``*D`` block."""
    dimension = getattr(target, "dimension", target)
    canonicalize_linear_defpoints(dimension)
    old_block_name = ""
    doc = None
    if dimension is not None and hasattr(dimension, "dxf"):
        doc = getattr(dimension, "doc", None)
        if dimension.dxf.hasattr("geometry"):
            old_block_name = str(dimension.dxf.geometry or "")
        if clear_user_location and dimension.dxf.hasattr("dimtype"):
            dimension.dxf.dimtype = int(dimension.dxf.dimtype) & ~128
    result = target.render()
    if dimension is not None and hasattr(dimension, "dxf"):
        new_block_name = (
            str(dimension.dxf.geometry or "") if dimension.dxf.hasattr("geometry") else ""
        )
        _cleanup_orphaned_dimension_block(doc, old_block_name, new_block_name)
    return result


def detect_linear_outside_direction(doc, dimension) -> str | None:
    """Detect whether an existing linear dimension places its text outside its span."""
    if dimension is None or not (
        dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")
    ):
        return None
    angle = float(dimension.dxf.get("angle", 0.0) or 0.0) % 180.0
    is_vertical = 45.0 < angle < 135.0
    p2 = dimension.dxf.defpoint2
    p3 = dimension.dxf.defpoint3
    low, high = (
        sorted((float(p2.y), float(p3.y)))
        if is_vertical
        else sorted((float(p2.x), float(p3.x)))
    )

    text_xy: tuple[float, float] | None = None
    if doc is not None and dimension.dxf.hasattr("geometry"):
        block = doc.blocks.get(dimension.dxf.geometry)
        if block is not None:
            for entity in block:
                if entity.dxftype() in {"MTEXT", "TEXT"} and entity.dxf.hasattr("insert"):
                    ins = entity.dxf.insert
                    text_xy = (float(ins.x), float(ins.y))
                    break
    if text_xy is None and dimension.dxf.hasattr("text_midpoint"):
        tm = dimension.dxf.text_midpoint
        text_xy = (float(tm.x), float(tm.y))
    if text_xy is None:
        return None

    coord = text_xy[1] if is_vertical else text_xy[0]
    if coord > high + 0.1:
        return "up" if is_vertical else "right"
    if coord < low - 0.1:
        return "down" if is_vertical else "left"
    return None


def _dimension_arrow_size(dimension, default: float = 1.5) -> float:
    """Read effective ``dimasz * dimscale`` from a DIMENSION's style/overrides."""
    try:
        ov = dimension.override()
        dimscale = float(ov.get("dimscale", 1.0) or 1.0)
        if dimscale <= 0.0:
            dimscale = 1.0
        dimasz = float(ov.get("dimasz", default) or default) * dimscale
        if dimasz > 1e-6:
            return dimasz
    except Exception:
        pass
    return default


def rebuild_linear_dimension_block(
    doc,
    dimension,
    *,
    label: str,
    block_text: str | None = None,
    outside_direction: str | None = None,
    gap_from_boundary: float = 2.0,
    tail_padding: float = 1.5,
) -> None:
    """Rebuild a linear DIMENSION's ``*D`` block cleanly without vertex warping."""
    dimension.dxf.text = label
    canonicalize_linear_defpoints(dimension)
    effective_block_text = block_text if block_text is not None else label
    if outside_direction is not None:
        apply_linear_outside_extension(
            dimension,
            outside_direction,
            gap_from_boundary=gap_from_boundary,
            tail_padding=tail_padding,
            block_text=effective_block_text,
        )
        return
    render_linear_dimension(dimension, clear_user_location=True)
    _sync_dimension_block_text(dimension, block_text=effective_block_text)


def _sync_dimension_block_text(entity, *, block_text: str | None = None) -> None:
    text = block_text if block_text is not None else (entity.dxf.text if entity.dxf.hasattr("text") else "")
    if not text or not entity.dxf.hasattr("geometry"):
        return
    doc = getattr(entity, "doc", None)
    if doc is None or entity.dxf.geometry not in doc.blocks:
        return
    for block_entity in doc.blocks[entity.dxf.geometry]:
        if block_entity.dxftype() == "TEXT":
            block_entity.dxf.text = text
        elif block_entity.dxftype() == "MTEXT":
            block_entity.text = text


def _sync_custom_dimension_block_layout(entity) -> None:
    layout = getattr(entity, "_cad_custom_dimension_layout", None)
    if not layout:
        return
    if layout.get("kind") == "linear_outside":
        apply_linear_outside_extension(
            entity,
            str(layout["direction"]),
            gap_from_boundary=float(layout.get("gap_from_boundary", 2.0)),
            tail_padding=float(layout.get("tail_padding", 1.5)),
            block_text=layout.get("block_text"),
        )
        return
    doc = getattr(entity, "doc", None)
    if doc is None or not entity.dxf.hasattr("geometry") or entity.dxf.geometry not in doc.blocks:
        return
    if layout.get("kind") == "relief_text":
        text_midpoint = layout["text_midpoint"]
        entity.dxf.text_midpoint = (text_midpoint[0], text_midpoint[1], 0.0)
        for block_entity in doc.blocks[entity.dxf.geometry]:
            if block_entity.dxftype() == "MTEXT":
                block_entity.dxf.insert = (text_midpoint[0], text_midpoint[1], 0.0)
            elif block_entity.dxftype() == "TEXT":
                block_entity.dxf.insert = (text_midpoint[0], text_midpoint[1], 0.0)
        return
    if layout.get("kind") != "radius":
        return
    sync_aligned_radius_block(
        entity,
        layout["target"],
        layout.get("leader_end") or layout["text_midpoint"],
        layout["text_midpoint"],
        float(layout.get("text_rotation", 0.0)),
    )


def apply_linear_outside_extension(
    dimension,
    direction: str,
    *,
    gap_from_boundary: float = 2.0,
    tail_padding: float = 1.5,
    block_text: str | None = None,
) -> None:
    """Place linear dimension text outside the extension lines on an extended dim line."""
    if direction not in {"right", "left", "up", "down"}:
        raise ValueError(f"Unsupported linear outside direction: {direction!r}")
    if dimension is None or not (
        dimension.dxf.hasattr("defpoint")
        and dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        return
    doc = getattr(dimension, "doc", None)
    if doc is None:
        return

    canonicalize_linear_defpoints(dimension)
    saved_text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
    effective_block_text = block_text if block_text is not None else saved_text

    ov = dimension.override()
    dimscale = float(ov.get("dimscale", 1.0) or 1.0)
    if dimscale <= 0.0:
        dimscale = 1.0
    dimtxt = float(ov.get("dimtxt", 2.5) or 2.5) * dimscale
    dimasz = float(ov.get("dimasz", 2.5) or 2.5) * dimscale
    dimgap = abs(float(ov.get("dimgap", 0.625) or 0.625)) * dimscale

    p2 = dimension.dxf.defpoint2
    p3 = dimension.dxf.defpoint3
    defpt = dimension.dxf.defpoint
    is_horizontal = direction in {"right", "left"}
    if is_horizontal:
        span = abs(float(p3.x) - float(p2.x))
        dim_coord = float(defpt.y)
        boundary = (
            max(float(p2.x), float(p3.x))
            if direction == "right"
            else min(float(p2.x), float(p3.x))
        )
        sign = 1.0 if direction == "right" else -1.0
        text_rotation = 0.0
    else:
        span = abs(float(p3.y) - float(p2.y))
        dim_coord = float(defpt.x)
        boundary = (
            max(float(p2.y), float(p3.y))
            if direction == "up"
            else min(float(p2.y), float(p3.y))
        )
        sign = 1.0 if direction == "up" else -1.0
        text_rotation = 90.0

    arrows_outside = span < (2.0 * dimasz + dimgap)
    arrow_clearance = dimasz if arrows_outside else 0.0

    plain_fallback = saved_text or _format_compact_decimal(float(dimension.get_measurement()))
    approx_text_span = max(len(plain_fallback) * dimtxt * 0.72, dimtxt * 2.5)
    approx_start = boundary + sign * (arrow_clearance + gap_from_boundary)
    if is_horizontal:
        approx_pos = (
            approx_start + sign * (approx_text_span / 2.0),
            dim_coord + dimgap + dimtxt / 2.0,
        )
    else:
        approx_pos = (
            dim_coord - (dimgap + dimtxt / 2.0),
            approx_start + sign * (approx_text_span / 2.0),
        )

    ov["dimtih"] = 0
    ov["dimtoh"] = 0
    ov.set_location(approx_pos, leader=False)
    try:
        render_linear_dimension(ov)
    except Exception:
        return

    if saved_text:
        dimension.dxf.text = saved_text
    if effective_block_text:
        _sync_dimension_block_text(dimension, block_text=effective_block_text)

    block = doc.blocks.get(dimension.dxf.geometry)
    if block is None:
        return

    text_entities = [e for e in block if e.dxftype() in {"MTEXT", "TEXT"}]
    text_span = None
    if text_entities:
        primary = text_entities[0]
        if primary.dxftype() == "MTEXT" and primary.dxf.hasattr("text_direction"):
            primary.dxf.discard("text_direction")
        primary.dxf.rotation = text_rotation
        extent = annotation_text_extents(primary)
        if extent.has_data:
            text_span = (
                float(extent.size.x)
                if is_horizontal
                else float(extent.size.y)
            )
    if text_span is None or text_span <= 0.0:
        text_span = approx_text_span

    text_start = boundary + sign * (arrow_clearance + gap_from_boundary)
    tail_end = boundary + sign * (
        arrow_clearance + gap_from_boundary + text_span + tail_padding
    )
    if is_horizontal:
        text_pos = (
            text_start + sign * (text_span / 2.0),
            dim_coord + dimgap + dimtxt / 2.0,
        )
    else:
        text_pos = (
            dim_coord - (dimgap + dimtxt / 2.0),
            text_start + sign * (text_span / 2.0),
        )

    dimension.dxf.text_midpoint = (text_pos[0], text_pos[1], float(defpt.z))

    line_attribs: dict[str, object] = {}
    for entity in list(block):
        if entity.dxftype() in {"MTEXT", "TEXT"}:
            if entity.dxftype() == "MTEXT" and entity.dxf.hasattr("text_direction"):
                entity.dxf.discard("text_direction")
            entity.dxf.insert = (text_pos[0], text_pos[1], float(defpt.z))
            entity.dxf.rotation = text_rotation
        elif entity.dxftype() == "LINE":
            start = entity.dxf.start
            end = entity.dxf.end
            if is_horizontal:
                on_dim_line = (
                    abs(float(start.y) - dim_coord) <= 1e-4
                    and abs(float(end.y) - dim_coord) <= 1e-4
                )
                on_tail_side = (
                    (float(start.x) - boundary) * sign > -1e-4
                    and (float(end.x) - boundary) * sign > -1e-4
                )
            else:
                on_dim_line = (
                    abs(float(start.x) - dim_coord) <= 1e-4
                    and abs(float(end.x) - dim_coord) <= 1e-4
                )
                on_tail_side = (
                    (float(start.y) - boundary) * sign > -1e-4
                    and (float(end.y) - boundary) * sign > -1e-4
                )
            if on_dim_line and not line_attribs:
                line_attribs = {
                    key: entity.dxf.get(key)
                    for key in ("layer", "color", "linetype", "lineweight")
                    if entity.dxf.hasattr(key)
                }
            if on_dim_line and on_tail_side:
                block.delete_entity(entity)

    tail_start_coord = boundary + sign * arrow_clearance
    if is_horizontal:
        p_start = (tail_start_coord, dim_coord, 0.0)
        p_end = (tail_end, dim_coord, 0.0)
    else:
        p_start = (dim_coord, tail_start_coord, 0.0)
        p_end = (dim_coord, tail_end, 0.0)
    block.add_line(p_start, p_end, dxfattribs=line_attribs)
    dimension._cad_custom_dimension_layout = {
        "kind": "linear_outside",
        "direction": direction,
        "gap_from_boundary": gap_from_boundary,
        "tail_padding": tail_padding,
        "block_text": effective_block_text if effective_block_text else None,
    }


def sync_aligned_radius_block(
    entity,
    target: tuple[float, float],
    leader_end: tuple[float, float],
    text_midpoint: tuple[float, float],
    text_rotation: float = 0.0,
    arrow_len: float | None = None,
) -> None:
    doc = getattr(entity, "doc", None)
    if doc is None or not entity.dxf.hasattr("geometry") or entity.dxf.geometry not in doc.blocks:
        return
    resolved_arrow_len = (
        float(arrow_len)
        if arrow_len is not None and float(arrow_len) > 1e-6
        else _dimension_arrow_size(entity, default=1.0)
    )
    entity.dxf.text_midpoint = (text_midpoint[0], text_midpoint[1], 0.0)
    block = doc.blocks[entity.dxf.geometry]
    lines = []
    solids = []
    inserts = []
    points = []
    arrow_attribs: dict[str, object] = {}
    for block_entity in list(block):
        kind = block_entity.dxftype()
        if kind == "MTEXT":
            if block_entity.dxf.hasattr("text_direction"):
                block_entity.dxf.discard("text_direction")
            block_entity.dxf.insert = (text_midpoint[0], text_midpoint[1], 0.0)
            block_entity.dxf.rotation = text_rotation
        elif kind == "TEXT":
            block_entity.dxf.insert = (text_midpoint[0], text_midpoint[1], 0.0)
            block_entity.dxf.rotation = text_rotation
        elif kind == "LINE":
            lines.append(block_entity)
        elif kind == "SOLID":
            solids.append(block_entity)
            if not arrow_attribs:
                arrow_attribs = {
                    key: block_entity.dxf.get(key)
                    for key in ("layer", "color", "linetype", "lineweight")
                    if block_entity.dxf.hasattr(key)
                }
        elif kind == "INSERT":
            inserts.append(block_entity)
            if not arrow_attribs:
                arrow_attribs = {
                    key: block_entity.dxf.get(key)
                    for key in ("layer", "color", "linetype", "lineweight")
                    if block_entity.dxf.hasattr(key)
                }
        elif kind == "POINT":
            points.append(block_entity)

    if lines:
        if not arrow_attribs:
            arrow_attribs = {
                key: lines[0].dxf.get(key)
                for key in ("layer", "color", "linetype", "lineweight")
                if lines[0].dxf.hasattr(key)
            }
        lines[0].dxf.start = (target[0], target[1], 0.0)
        lines[0].dxf.end = (leader_end[0], leader_end[1], 0.0)
        for extra_line in lines[1:]:
            block.delete_entity(extra_line)
    else:
        block.add_line(
            (target[0], target[1], 0.0),
            (leader_end[0], leader_end[1], 0.0),
            dxfattribs=arrow_attribs,
        )

    dx = float(leader_end[0]) - float(target[0])
    dy = float(leader_end[1]) - float(target[1])
    length = hypot(dx, dy)
    # Remove any misaligned INSERT arrows (from ezdxf render) and extra SOLIDs,
    # then pin one exact triangular SOLID arrowhead to ``target`` aligned with
    # the leader ray.
    for ins in inserts:
        block.delete_entity(ins)
    for extra_solid in solids[1:]:
        block.delete_entity(extra_solid)

    if length > 1e-9:
        ux = dx / length
        uy = dy / length
        arrow_half_w = resolved_arrow_len / 6.0
        base_x = float(target[0]) + ux * resolved_arrow_len
        base_y = float(target[1]) + uy * resolved_arrow_len
        px = -uy * arrow_half_w
        py = ux * arrow_half_w
        if solids:
            solid = solids[0]
            solid.dxf.vtx0 = (target[0], target[1], 0.0)
            solid.dxf.vtx1 = (base_x + px, base_y + py, 0.0)
            solid.dxf.vtx2 = (base_x - px, base_y - py, 0.0)
            solid.dxf.vtx3 = (base_x - px, base_y - py, 0.0)
        else:
            block.add_solid(
                [
                    (target[0], target[1], 0.0),
                    (base_x + px, base_y + py, 0.0),
                    (base_x - px, base_y - py, 0.0),
                    (base_x - px, base_y - py, 0.0),
                ],
                dxfattribs=arrow_attribs,
            )

    if entity.dxf.hasattr("defpoint") and entity.dxf.hasattr("defpoint4"):
        p_def = entity.dxf.defpoint
        p_def4 = entity.dxf.defpoint4
        if len(points) >= 2:
            points[0].dxf.location = (float(p_def.x), float(p_def.y), float(p_def.z))
            points[1].dxf.location = (float(p_def4.x), float(p_def4.y), float(p_def4.z))


def _add_native_linear_dimension(
    modelspace,
    start: tuple[float, float],
    end: tuple[float, float],
    dimension_line_start: tuple[float, float],
    text: str,
    text_insert: tuple[float, float],
    angle: float,
    text_rotation: float | None,
    layer: str,
    dimstyle: str,
    dimension_text_height: float,
):
    override = dict(DIMENSION_OVERRIDES)
    override["dimtxt"] = dimension_text_height
    if text_rotation is not None:
        override["dimtih"] = 0
        override["dimtoh"] = 0
    dimension = modelspace.add_linear_dim(
        base=dimension_line_start,
        p1=start,
        p2=end,
        location=text_insert,
        text=text,
        angle=angle,
        text_rotation=text_rotation,
        dimstyle=dimstyle,
        override=override,
        dxfattribs={"layer": layer},
    )
    render_linear_dimension(dimension)
    dimension.dimension.dxf.actual_measurement = _projected_distance(start, end, angle)
    return dimension.dimension


def _add_native_radius_dimension(
    modelspace,
    center: tuple[float, float],
    radius: float,
    angle: float,
    text: str,
    location: tuple[float, float],
    layer: str,
) -> None:
    dimension = modelspace.add_radius_dim(
        center=center,
        radius=radius,
        angle=angle,
        location=location,
        text=text,
        override=DIMENSION_OVERRIDES,
        dxfattribs={"layer": layer},
    )
    dimension.render()
    dimension.dimension.dxf.actual_measurement = radius


def _dimension_text_style(modelspace) -> str:
    doc = getattr(modelspace, "doc", None)
    if doc is not None and DIMENSION_TEXT_STYLE in doc.styles:
        return DIMENSION_TEXT_STYLE
    return "Standard"


def _projected_distance(start: tuple[float, float], end: tuple[float, float], angle: float) -> float:
    theta = radians(angle)
    return abs((end[0] - start[0]) * cos(theta) + (end[1] - start[1]) * sin(theta))
