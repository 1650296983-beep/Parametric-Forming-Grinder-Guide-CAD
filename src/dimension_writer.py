from __future__ import annotations

from dataclasses import dataclass
from math import acos, asin, atan2, cos, degrees, hypot, isfinite, radians, sin, sqrt
from pathlib import Path
from typing import Any

from ezdxf.math import Vec3
from ezdxf.tools.text import plain_text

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
DIMRADIAL_EXTENSION_APPID = "ACAD_DSTYLE_DIMRADIAL_EXTENSION"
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
        format_dimension(geometry.guide_thickness),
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
    r_text = f"R{format_dimension(tile_section.forming_spec.R_form)}"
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
    deferred_r_form: list[tuple[Any, bool]] = []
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
        if role == SECTION_R_FORM:
            r_layout = getattr(copied, "_cad_custom_dimension_layout", None) or {}
            deferred_r_form.append((copied, bool(r_layout.get("is_lower", False))))
            continue
        try:
            if (int(copied.dxf.get("dimtype", 0)) & 15) in {0, 1}:
                render_linear_dimension(copied)
            else:
                copied.render()
        except Exception:
            pass
        _sync_custom_dimension_block_layout(copied)
        _sync_dimension_block_text(copied)

    # Build R_form dimensions last (while preserving modelspace entity order) so
    # obstacle-aware angle selection sees every other rendered section dimension.
    is_dual_r_form = len(deferred_r_form) >= 2
    for copied, is_lower in deferred_r_form:
        center = geometry.lower_radius_center if is_lower else geometry.upper_radius_center
        radius = float(tile_section.forming_spec.R_form)
        label = f"R{format_dimension(radius)}"
        prefer_side = "left" if (is_dual_r_form and not is_lower) else "right"
        angle_deg, arc_span = select_r_form_aligned_radial_placement(
            doc,
            modelspace,
            geometry,
            center=center,
            radius=radius,
            is_lower=is_lower,
            label=label,
            dimension=copied,
            prefer_side=prefer_side,
            keep_side_of_center=is_dual_r_form,
            exclude_dimension=copied,
        )
        build_aligned_radial_block(
            doc,
            copied,
            center=center,
            radius=radius,
            angle_deg=angle_deg,
            physical_arc_span=arc_span,
            text_override=label,
        )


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
    is_dual_r_form = len(sides) >= 2
    for is_lower in sides:
        copied = copy_template_dimension_without_associations(source)
        copied.dxf.layer = DIMENSION_LAYER
        center = geometry.lower_radius_center if is_lower else geometry.upper_radius_center
        radius = float(tile_section.forming_spec.R_form)
        label = f"R{format_dimension(radius)}"
        copied.dxf.defpoint = (center[0], center[1], 0.0)
        copied.dxf.defpoint4 = (center[0], center[1] + radius, 0.0)
        copied.dxf.text = label
        copied.dxf.actual_measurement = radius
        try:
            modelspace.add_entity(copied)
        except Exception:
            continue
        set_dimension_role(copied, SECTION_R_FORM)
        prefer_side = "left" if (is_dual_r_form and not is_lower) else "right"
        angle_deg, arc_span = select_r_form_aligned_radial_placement(
            doc,
            modelspace,
            geometry,
            center=center,
            radius=radius,
            is_lower=is_lower,
            label=label,
            dimension=copied,
            prefer_side=prefer_side,
            keep_side_of_center=is_dual_r_form,
            exclude_dimension=copied,
        )
        build_aligned_radial_block(
            doc,
            copied,
            center=center,
            radius=radius,
            angle_deg=angle_deg,
            physical_arc_span=arc_span,
            text_override=label,
        )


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
        _set_dimension_text(entity, format_dimension(geometry.guide_thickness))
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
        radius = float(tile_section.forming_spec.R_form)
        target, leader_end, text_midpoint, text_rotation = _r_form_dimension_layout(
            geometry,
            radius,
            is_lower=is_lower,
            prefer_left=prefer_upper_r_form_left,
        )
        _set_radius_definition_to_target(entity, center, target)
        entity._cad_custom_dimension_layout = {
            "kind": "aligned_radial",
            "is_lower": is_lower,
            "center": center,
            "radius": radius,
        }
        if entity.dxf.hasattr("text_midpoint"):
            entity.dxf.text_midpoint = (text_midpoint[0], text_midpoint[1], 0.0)
        _set_dimension_text(entity, f"R{format_dimension(radius)}")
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


def normalize_readable_deg(angle_deg: float) -> float:
    """Normalize a CAD CCW angle (degrees) into GB/T 4458.4 readable range (-90, +90]."""
    if not isfinite(angle_deg):
        return 0.0
    angle = float(angle_deg) % 360.0
    if angle > 180.0:
        angle -= 360.0
    if angle > 90.0 + 1e-6:
        angle -= 180.0
    elif angle <= -90.0 + 1e-6:
        angle += 180.0
    return 0.0 if abs(angle) < 1e-9 else angle


def is_angle_inside_ccw_arc(
    angle_deg: float,
    start_deg: float,
    end_deg: float,
    *,
    tol_deg: float = 1e-6,
) -> bool:
    """Return whether CAD CCW ``angle_deg`` lies inside CCW arc ``[start_deg, end_deg]``."""
    raw_span = float(end_deg) - float(start_deg)
    if abs(raw_span) >= 360.0 - 1e-6:
        return True
    start = float(start_deg) % 360.0
    end = float(end_deg) % 360.0
    sweep = (end - start) % 360.0
    offset = (float(angle_deg) - start) % 360.0
    return offset <= sweep + tol_deg or offset >= 360.0 - tol_deg


def sync_radial_extension_xdata(
    doc: Any,
    dimension: Any,
    physical_arc_span: tuple[float, float] | None,
) -> None:
    """Sync AutoCAD native ``ACAD_DSTYLE_DIMRADIAL_EXTENSION`` XDATA to the rebuilt physical arc."""
    try:
        if dimension.has_xdata(DIMRADIAL_EXTENSION_APPID):
            dimension.discard_xdata(DIMRADIAL_EXTENSION_APPID)
    except Exception:
        pass
    if physical_arc_span is None:
        return
    start_deg, end_deg = physical_arc_span
    if not (isfinite(start_deg) and isfinite(end_deg)):
        return
    if doc is not None and DIMRADIAL_EXTENSION_APPID not in doc.appids:
        doc.appids.add(DIMRADIAL_EXTENSION_APPID)
    start_rad = radians(float(start_deg) % 360.0)
    end_rad = radians(float(end_deg) % 360.0)
    dimension.set_xdata(
        DIMRADIAL_EXTENSION_APPID,
        [
            (1070, 387),
            (1070, 1),
            (1070, 388),
            (1040, start_rad),
            (1070, 390),
            (1040, end_rad),
        ],
    )


def read_radial_extension_xdata(dimension: Any) -> tuple[float, float] | None:
    """Read ``(start_angle_deg, end_angle_deg)`` in CCW degrees ``[0, 360)`` from native XDATA."""
    try:
        tags = list(dimension.get_xdata(DIMRADIAL_EXTENSION_APPID))
    except Exception:
        return None
    if not tags:
        return None
    enabled: bool | None = None
    start_rad: float | None = None
    end_rad: float | None = None
    idx = 0
    while idx < len(tags):
        tag = tags[idx]
        if tag.code == 1001:
            idx += 1
            continue
        if tag.code == 1070 and idx + 1 < len(tags):
            key = int(tag.value)
            val = tags[idx + 1].value
            if key == 387:
                enabled = bool(int(val))
            elif key == 388:
                start_rad = float(val)
            elif key == 390:
                end_rad = float(val)
            idx += 2
            continue
        idx += 1
    if enabled is False or start_rad is None or end_rad is None:
        return None
    if not (isfinite(start_rad) and isfinite(end_rad)):
        return None
    return (degrees(start_rad) % 360.0, degrees(end_rad) % 360.0)


def find_matching_physical_arcs(
    modelspace: Any,
    center: tuple[float, float],
    radius: float,
    *,
    allowed_layers: set[str] | None = None,
    center_tol: float = 0.05,
    radius_tol: float = 0.02,
) -> list[Any]:
    """Find rebuilt modelspace ``ARC`` entities concentric with ``(center, radius)``."""
    cx, cy = float(center[0]), float(center[1])
    matches: list[Any] = []
    for entity in modelspace.query("ARC"):
        if allowed_layers is not None and entity.dxf.layer not in allowed_layers:
            continue
        r = float(entity.dxf.radius)
        if abs(r - radius) > radius_tol:
            continue
        c = entity.dxf.center
        if hypot(float(c.x) - cx, float(c.y) - cy) <= center_tol:
            matches.append(entity)
    return matches


def _angular_distance_to_arc_deg(angle_deg: float, start_deg: float, end_deg: float) -> float:
    if is_angle_inside_ccw_arc(angle_deg, start_deg, end_deg):
        return 0.0
    start = float(start_deg) % 360.0
    end = float(end_deg) % 360.0
    ang = float(angle_deg) % 360.0
    cw_from_start = (start - ang) % 360.0
    ccw_from_end = (ang - end) % 360.0
    return min(cw_from_start, ccw_from_end)


def select_nearest_physical_arc(arcs: list[Any], angle_deg: float) -> Any | None:
    """Pick the physical arc containing ``angle_deg``, or with the shortest bridge to it."""
    if not arcs:
        return None
    return min(
        arcs,
        key=lambda arc: _angular_distance_to_arc_deg(
            angle_deg,
            float(arc.dxf.start_angle),
            float(arc.dxf.end_angle),
        ),
    )


def _ensure_th_gbdim_dimstyle(doc: Any) -> None:
    if doc is None or TEMPLATE_DIMENSION_STYLE in doc.dimstyles:
        return
    try:
        doc.dimstyles.add(
            TEMPLATE_DIMENSION_STYLE,
            dxfattribs={
                "dimtih": 0,
                "dimtoh": 0,
                "dimtad": 1,
                "dimtofl": 1,
                "dimatfit": 3,
                "dimtmove": 0,
                "dimasz": 2.5,
                "dimgap": 1.5,
                "dimtxt": 3.5,
                "dimcen": 0.0,
                "dimdec": 2,
                "dimexe": 2.0,
                "dimexo": 0.0,
                "dimupt": 1,
            },
        )
    except Exception:
        pass


def radial_style_metrics(
    doc: Any,
    dimension: Any | None,
    *,
    radius: float | None = None,
    text_height: float | None = None,
    arrow_len: float | None = None,
    dim_exe: float | None = None,
    dim_gap: float | None = None,
) -> dict[str, Any]:
    h = float(text_height) if text_height is not None and float(text_height) > 0.1 else 0.0
    asz = float(arrow_len) if arrow_len is not None and float(arrow_len) > 0.1 else 0.0
    exe = float(dim_exe) if dim_exe is not None and float(dim_exe) >= 0.0 else None
    gap = float(dim_gap) if dim_gap is not None and float(dim_gap) >= 0.0 else None

    text_style = ""
    text_color: Any = 256
    text_layer = str(dimension.dxf.get("layer", DIMENSION_LAYER) or DIMENSION_LAYER) if dimension is not None else DIMENSION_LAYER
    line_attribs: dict[str, Any] = {}
    arrow_attribs: dict[str, Any] = {}
    point_layer = ""

    if dimension is not None:
        try:
            ov = dimension.override()
            dimscale = float(ov.get("dimscale", 1.0) or 1.0)
            if dimscale <= 0.0:
                dimscale = 1.0
            if h <= 1e-6:
                raw_txt = float(ov.get("dimtxt", 0.0) or 0.0) * dimscale
                if raw_txt > 0.1:
                    h = raw_txt
            if asz <= 1e-6:
                raw_asz = float(ov.get("dimasz", 0.0) or 0.0) * dimscale
                if raw_asz > 0.1:
                    asz = raw_asz
            if exe is None:
                raw_exe = float(ov.get("dimexe", 2.0) or 0.0) * dimscale
                if raw_exe >= 0.0:
                    exe = raw_exe
            if gap is None:
                raw_gap = abs(float(ov.get("dimgap", 0.0) or 0.0)) * dimscale
                if raw_gap > 1e-6:
                    gap = raw_gap
        except Exception:
            pass

        bname = dimension.dxf.get("geometry", "") if dimension.dxf.hasattr("geometry") else ""
        block = doc.blocks.get(bname) if (doc is not None and bname) else None
        if block is not None:
            for ent in block:
                kind = ent.dxftype()
                if kind in {"MTEXT", "TEXT"}:
                    if not text_style:
                        text_style = str(ent.dxf.get("style", "") or "")
                    if text_color == 256 and ent.dxf.hasattr("color"):
                        text_color = ent.dxf.get("color")
                    if ent.dxf.hasattr("layer"):
                        text_layer = str(ent.dxf.get("layer") or text_layer)
                    if h <= 1e-6:
                        raw_h = ent.dxf.get("char_height" if kind == "MTEXT" else "height", 0.0)
                        try:
                            if float(raw_h or 0.0) > 0.1:
                                h = float(raw_h)
                        except (TypeError, ValueError):
                            pass
                elif kind == "LINE" and not line_attribs:
                    line_attribs = {
                        key: ent.dxf.get(key)
                        for key in ("layer", "color", "linetype", "lineweight")
                        if ent.dxf.hasattr(key)
                    }
                elif kind in {"SOLID", "INSERT"} and not arrow_attribs:
                    arrow_attribs = {
                        key: ent.dxf.get(key)
                        for key in ("layer", "color", "linetype", "lineweight")
                        if ent.dxf.hasattr(key)
                    }
                elif kind == "POINT" and not point_layer and ent.dxf.hasattr("layer"):
                    point_layer = str(ent.dxf.get("layer") or "")

    if h <= 0.1:
        h = 2.5
    if asz <= 0.1:
        asz = max(1.0, min(2.5, h * (2.5 / 3.5)))
    if exe is None:
        exe = 2.0
    if gap is None:
        gap = max(0.55, min(1.5, h * (1.5 / 3.5)))

    scaled_for_small_radius = False
    if (
        radius is not None
        and text_height is None
        and arrow_len is None
    ):
        r_val = float(radius)
        if r_val < 10.0 and h > 1.05:
            # Very small section radii (e.g. R6..R9) need compact dual-section scale
            # so aligned concave text fits cleanly inside the radius without colliding.
            h = 1.0
            asz = 0.8
            gap = 0.35
            exe = min(exe, 0.8)
            scaled_for_small_radius = True
        elif r_val < 20.0 and h > 1.8:
            # Small-R section radii (e.g. R10..R18 on triple_single_down_up) cannot fit
            # 3.5 mm side-view text inside the concave radius; adopt standard section scale.
            h = 1.5
            asz = 1.0
            gap = 0.5
            exe = min(exe, 1.0)
            scaled_for_small_radius = True
    if not line_attribs:
        line_attribs = dict(arrow_attribs) if arrow_attribs else {"layer": text_layer, "color": 256}
    if not arrow_attribs:
        arrow_attribs = dict(line_attribs)
    if not point_layer:
        point_layer = str(line_attribs.get("layer") or text_layer)

    return {
        "text_height": h,
        "arrow_len": asz,
        "dim_exe": exe,
        "dim_gap": gap,
        "scaled_for_small_radius": scaled_for_small_radius,
        "text_style": text_style,
        "text_color": text_color,
        "text_layer": text_layer,
        "line_attribs": line_attribs,
        "arrow_attribs": arrow_attribs,
        "point_layer": point_layer,
    }


def compute_aligned_radial_geometry(
    *,
    center: tuple[float, float],
    radius: float,
    angle_deg: float,
    text: str,
    physical_arc_span: tuple[float, float] | None = None,
    target_cursor_xy: tuple[float, float] | None = None,
    s_text_override: float | None = None,
    text_height: float = 2.5,
    arrow_len: float = 2.0,
    dim_exe: float = 2.0,
    dim_gap: float | None = None,
    measured_text_width: float | None = None,
) -> dict[str, Any]:
    """Compute GB/T 4458.4 + ISO 129-1 aligned concave radial + concentric arc extension geometry.

    Matches ``frontend/src/dimensionEdit.ts::computeAlignedRadialPreview`` 1:1 so
    interactive drag previews and saved DXF/DWG geometry agree with zero jump.
    """
    cx, cy = float(center[0]), float(center[1])
    r = max(float(radius), 1e-6)
    h = float(text_height) if text_height > 0.1 else 2.5
    resolved_arrow_len = min(float(arrow_len), max(0.4, r * 0.45))
    arrow_half_w = resolved_arrow_len * (0.42 / 2.5)
    resolved_exe = max(0.0, float(dim_exe))
    resolved_gap = (
        max(0.0, float(dim_gap))
        if dim_gap is not None and isfinite(float(dim_gap))
        else max(0.55, min(1.5, h * (1.5 / 3.5)))
    )

    theta_deg = float(angle_deg) % 360.0
    theta_rad = radians(theta_deg)
    ux, uy = cos(theta_rad), sin(theta_rad)
    dp4 = (cx + r * ux, cy + r * uy)

    is_inside_arc = True
    extension_arc: tuple[float, float] | None = None
    if physical_arc_span is not None:
        phys_start, phys_end = float(physical_arc_span[0]) % 360.0, float(physical_arc_span[1]) % 360.0
        arc_tol_deg = degrees(0.002 / max(r, 1.0))
        is_inside_arc = is_angle_inside_ccw_arc(theta_deg, phys_start, phys_end, tol_deg=arc_tol_deg)
        if not is_inside_arc:
            arc_sweep = (phys_end - phys_start) % 360.0
            gap_sweep = max(0.0, 360.0 - arc_sweep)
            cw_from_start = (phys_start - theta_deg) % 360.0
            ccw_from_end = (theta_deg - phys_end) % 360.0
            raw_overshoot_deg = degrees(resolved_exe / r)
            if cw_from_start <= ccw_from_end:
                overshoot_deg = min(raw_overshoot_deg, 25.0, max(0.0, gap_sweep - cw_from_start - 0.5))
                extension_arc = ((theta_deg - overshoot_deg) % 360.0, phys_start)
            else:
                overshoot_deg = min(raw_overshoot_deg, 25.0, max(0.0, gap_sweep - ccw_from_end - 0.5))
                extension_arc = (phys_end, (theta_deg + overshoot_deg) % 360.0)

    clean_text = plain_text(text).strip() if text else ""
    approx_text_width = max(max(len(clean_text), 1) * h * 0.65, h * 2.2)
    render_text_width = (
        max(approx_text_width, float(measured_text_width))
        if measured_text_width is not None and isfinite(measured_text_width) and measured_text_width > 0.0
        else approx_text_width
    )
    text_pad = max(0.6, h * 0.25)
    tail_pad = max(0.8, h * 0.3)

    s_start = resolved_arrow_len
    center_margin = min(1.5, r * 0.1)
    s_max_line = min(r * 0.95, max(s_start + 0.25, r - center_margin))
    s_text_min = s_start + text_pad + approx_text_width * 0.5
    s_text_max = s_max_line - approx_text_width * 0.5 - tail_pad

    if target_cursor_xy is not None:
        dist_p = hypot(float(target_cursor_xy[0]) - cx, float(target_cursor_xy[1]) - cy)
        s_cursor = r - dist_p
    elif s_text_override is not None:
        s_cursor = float(s_text_override)
    else:
        s_cursor = s_text_min + max(0.8, h * 0.35)

    if s_text_min <= s_text_max:
        s_text = max(s_text_min, min(s_text_max, s_cursor))
        s_end = min(s_max_line, max(s_start + 0.5, s_text + render_text_width * 0.5 + tail_pad))
    else:
        s_end = s_max_line
        s_text = (s_start + s_end) / 2.0

    line_start = (dp4[0] - s_start * ux, dp4[1] - s_start * uy)
    line_end = (dp4[0] - s_end * ux, dp4[1] - s_end * uy)

    text_rotation_deg = normalize_readable_deg(theta_deg)
    rot_rad = radians(text_rotation_deg)
    n_above = (-sin(rot_rad), cos(rot_rad))
    perp_offset = resolved_gap + 0.5 * h
    text_on_line = (dp4[0] - s_text * ux, dp4[1] - s_text * uy)
    text_anchor = (
        text_on_line[0] + n_above[0] * perp_offset,
        text_on_line[1] + n_above[1] * perp_offset,
    )

    half_w = render_text_width * 0.5
    half_h = h * 0.5
    abs_cos = abs(cos(rot_rad))
    abs_sin = abs(sin(rot_rad))
    bound_hx = half_w * abs_cos + half_h * abs_sin
    bound_hy = half_w * abs_sin + half_h * abs_cos
    text_bounds = (
        text_anchor[0] - bound_hx,
        text_anchor[1] - bound_hy,
        text_anchor[0] + bound_hx,
        text_anchor[1] + bound_hy,
    )

    return {
        "center": (cx, cy),
        "radius": r,
        "angle_deg": theta_deg,
        "u_rad": (ux, uy),
        "dp4": dp4,
        "is_inside_arc": is_inside_arc,
        "extension_arc": extension_arc,
        "line_start": line_start,
        "line_end": line_end,
        "arrow_len": resolved_arrow_len,
        "arrow_half_w": arrow_half_w,
        "s_text": s_text,
        "s_end": s_end,
        "text_on_line": text_on_line,
        "text_anchor": text_anchor,
        "text_rotation_deg": text_rotation_deg,
        "text_height": h,
        "text_bounds": text_bounds,
    }


def build_aligned_radial_block(
    doc: Any,
    dimension: Any,
    *,
    center: tuple[float, float],
    radius: float,
    angle_deg: float,
    physical_arc_span: tuple[float, float] | None = None,
    text_override: str | None = None,
    target_cursor_xy: tuple[float, float] | None = None,
    s_text_override: float | None = None,
    arrow_len: float | None = None,
    dim_exe: float | None = None,
    dim_gap: float | None = None,
    text_height: float | None = None,
) -> dict[str, Any]:
    """Build a GB/T 4458.4 + ISO 129-1 aligned concave radial ``*D`` block.

    Sets ``dimtype=164``, ``dimstyle="TH_GBDIM"``, ``dimtih=0``, ``dimtoh=0``,
    ``dimtad=1``, ``dimupt=1``, ``dimcen=0``, syncs AutoCAD native
    ``ACAD_DSTYLE_DIMRADIAL_EXTENSION`` XDATA to ``physical_arc_span``, and emits:
      - optional concentric extension ``ARC(center, radius)`` when ``angle_deg``
        lies outside ``physical_arc_span``;
      - ONE shortened concave straight radial ``LINE`` starting at arrow base
        ``dp4 - dimasz * u_rad`` (bounded strictly short of ``center``, zero dogleg);
      - ONE outward-pointing ``SOLID`` arrowhead with tip locked at ``dp4``;
      - aligned ``MTEXT`` (``rot in (-90, +90]``, ``attachment_point=5``) with
        ``dimension.dxf.text_midpoint`` synced;
      - 2 ``POINT`` markers at ``defpoint`` and ``defpoint4``.
    """
    metrics = radial_style_metrics(
        doc,
        dimension,
        radius=float(radius),
        text_height=text_height,
        arrow_len=arrow_len,
        dim_exe=dim_exe,
        dim_gap=dim_gap,
    )

    label = (
        str(text_override).strip()
        if text_override is not None and str(text_override).strip()
        else str(dimension.dxf.get("text", "") or "").strip()
    )
    if not label or "<>" in label:
        formatted = f"R{format_dimension(float(radius))}"
        label = label.replace("<>", formatted) if "<>" in label else formatted

    # Measure STIX width so the shortened radial line covers the rendered text cleanly.
    measured_w: float | None = None
    try:
        probe_block_name = dimension.dxf.get("geometry", "") if dimension.dxf.hasattr("geometry") else ""
        if probe_block_name and probe_block_name in doc.blocks:
            for ent in doc.blocks[probe_block_name]:
                if ent.dxftype() == "MTEXT":
                    probe = ent.copy()
                    probe.text = label
                    probe.dxf.char_height = metrics["text_height"]
                    probe.dxf.rotation = 0.0
                    if probe.dxf.hasattr("text_direction"):
                        probe.dxf.discard("text_direction")
                    ext = annotation_text_extents(probe)
                    if ext.has_data and float(ext.size.x) > 1e-4:
                        measured_w = float(ext.size.x)
                    break
    except Exception:
        measured_w = None

    geom = compute_aligned_radial_geometry(
        center=center,
        radius=radius,
        angle_deg=angle_deg,
        text=label,
        physical_arc_span=physical_arc_span,
        target_cursor_xy=target_cursor_xy,
        s_text_override=s_text_override,
        text_height=metrics["text_height"],
        arrow_len=metrics["arrow_len"],
        dim_exe=metrics["dim_exe"],
        dim_gap=metrics["dim_gap"],
        measured_text_width=measured_w,
    )

    cx, cy = geom["center"]
    dp4 = geom["dp4"]
    ux, uy = geom["u_rad"]
    line_start = geom["line_start"]
    line_end = geom["line_end"]
    text_anchor = geom["text_anchor"]
    text_rot = geom["text_rotation_deg"]
    z = float(dimension.dxf.defpoint.z) if dimension.dxf.hasattr("defpoint") else 0.0

    # Ensure TH_GBDIM style and required GB/ISO aligned-radial DSTYLE overrides.
    _ensure_th_gbdim_dimstyle(doc)
    if doc is not None and TEMPLATE_DIMENSION_STYLE in doc.dimstyles:
        dimension.dxf.dimstyle = TEMPLATE_DIMENSION_STYLE
    dimension.dxf.dimtype = 164  # 4 (radius) | 32 (unique block) | 128 (user text pos)
    dimension.dxf.defpoint = Vec3(cx, cy, z)
    dimension.dxf.defpoint4 = Vec3(dp4[0], dp4[1], z)
    dimension.dxf.text = label
    dimension.dxf.actual_measurement = float(radius)
    dimension.dxf.text_midpoint = Vec3(text_anchor[0], text_anchor[1], z)

    try:
        ov = dimension.override()
        ov["dimtih"] = 0
        ov["dimtoh"] = 0
        ov["dimtad"] = 1
        ov["dimupt"] = 1
        ov["dimcen"] = 0.0
        if metrics.get("scaled_for_small_radius"):
            ov["dimtxt"] = metrics["text_height"]
            ov["dimasz"] = metrics["arrow_len"]
            ov["dimgap"] = metrics["dim_gap"]
            ov["dimexe"] = metrics["dim_exe"]
        ov.commit()
    except Exception:
        pass

    # Always sync native ACAD_DSTYLE_DIMRADIAL_EXTENSION to actual physical arc (drops stale XDATA).
    sync_radial_extension_xdata(doc, dimension, physical_arc_span)

    bname = dimension.dxf.get("geometry", "") if dimension.dxf.hasattr("geometry") else ""
    if not bname or bname not in doc.blocks:
        block = doc.blocks.new_anonymous_block(type_char="D")
        dimension.dxf.geometry = block.name
    else:
        block = doc.blocks[bname]

    for ent in list(block):
        block.delete_entity(ent)

    line_attribs = dict(metrics["line_attribs"])
    arrow_attribs = dict(metrics["arrow_attribs"])
    point_layer = metrics["point_layer"]

    # 1. Optional concentric extension ARC when dp4 is outside physical arc span.
    ext_arc = geom["extension_arc"]
    if ext_arc is not None:
        block.add_arc(
            (cx, cy, z),
            float(radius),
            ext_arc[0],
            ext_arc[1],
            dxfattribs=line_attribs,
        )

    # 2. ONE shortened concave radial LINE starting at arrow base (zero dogleg).
    block.add_line(
        (line_start[0], line_start[1], z),
        (line_end[0], line_end[1], z),
        dxfattribs=line_attribs,
    )

    # 3. Outward-pointing SOLID arrowhead with tip locked at dp4, base inward (-u).
    a_len = geom["arrow_len"]
    a_hw = geom["arrow_half_w"]
    base_x = dp4[0] - ux * a_len
    base_y = dp4[1] - uy * a_len
    px = uy * a_hw
    py = -ux * a_hw
    block.add_solid(
        [
            (dp4[0], dp4[1], z),
            (base_x + px, base_y + py, z),
            (base_x - px, base_y - py, z),
            (base_x - px, base_y - py, z),
        ],
        dxfattribs=arrow_attribs,
    )

    # 4. Aligned MTEXT in (-90, +90], attachment_point=5.
    mtext_attribs: dict[str, Any] = {
        "layer": metrics["text_layer"],
        "color": metrics["text_color"],
        "char_height": metrics["text_height"],
        "attachment_point": 5,
        "rotation": text_rot,
        "insert": (text_anchor[0], text_anchor[1], z),
    }
    if metrics["text_style"] and doc is not None and metrics["text_style"] in doc.styles:
        mtext_attribs["style"] = metrics["text_style"]
    block.add_mtext(label, dxfattribs=mtext_attribs)

    # 5. Two POINT markers at defpoint (center) and defpoint4 (dp4).
    block.add_point((cx, cy, z), dxfattribs={"layer": point_layer})
    block.add_point((dp4[0], dp4[1], z), dxfattribs={"layer": point_layer})

    return geom


def _collect_nearby_dimension_boxes(
    doc: Any,
    modelspace: Any,
    ref_x: float,
    ref_y: float,
    *,
    radius_limit: float = 120.0,
    exclude_dimension: Any | None = None,
) -> list[tuple[float, float, float, float]]:
    boxes: list[tuple[float, float, float, float]] = []
    for dim in modelspace.query("DIMENSION"):
        if exclude_dimension is not None and dim is exclude_dimension:
            continue
        bname = dim.dxf.get("geometry", "") if dim.dxf.hasattr("geometry") else ""
        if not bname or bname not in doc.blocks:
            continue
        dim_boxes = []
        for ent in doc.blocks[bname]:
            if ent.dxftype() not in {"MTEXT", "TEXT"}:
                continue
            txt = str(ent.text or "") if ent.dxftype() == "MTEXT" else str(ent.dxf.text or "")
            if not txt.strip():
                continue
            ext = annotation_text_extents(ent)
            if ext.has_data:
                dim_boxes.append(
                    (
                        float(ext.extmin.x),
                        float(ext.extmin.y),
                        float(ext.extmax.x),
                        float(ext.extmax.y),
                    )
                )
        if not dim_boxes:
            continue
        box = (
            min(b[0] for b in dim_boxes),
            min(b[1] for b in dim_boxes),
            max(b[2] for b in dim_boxes),
            max(b[3] for b in dim_boxes),
        )
        bx = (box[0] + box[2]) * 0.5
        by = (box[1] + box[3]) * 0.5
        if hypot(bx - ref_x, by - ref_y) <= radius_limit:
            boxes.append(box)
    return boxes


def _boxes_overlap(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
    margin: float,
) -> bool:
    return (
        first[0] < second[2] + margin
        and second[0] < first[2] + margin
        and first[1] < second[3] + margin
        and second[1] < first[3] + margin
    )


def select_r_form_aligned_radial_placement(
    doc: Any,
    modelspace: Any,
    geometry: SlotDimensionGeometry,
    *,
    center: tuple[float, float],
    radius: float,
    is_lower: bool,
    label: str,
    dimension: Any | None = None,
    prefer_side: str = "right",
    keep_side_of_center: bool = False,
    exclude_dimension: Any | None = None,
) -> tuple[float, tuple[float, float] | None]:
    """Choose a clean, non-overlapping GB/ISO aligned-radial angle for ``R_form``.

    Automatically curves a concentric extension ``ARC`` into clean blank guide
    rail space when the physical arc is narrow/crowded (Image 2), or lands
    directly on a wide physical arc when clear.  Always keeps ``dp4`` safely
    inside ``_dimension_attaches_in`` section view bounds.
    """
    del is_lower
    cx, cy = float(center[0]), float(center[1])
    r = float(radius)
    metrics = radial_style_metrics(doc, dimension, radius=r)
    arcs = find_matching_physical_arcs(
        modelspace,
        (cx, cy),
        r,
        allowed_layers={"PARAM_SLOT"},
    )
    center_below = cy < (geometry.base_y + geometry.top_y) * 0.5
    base_angle = 90.0 if center_below else 270.0

    # View attachment bounds (stay well inside drawing_scene._dimension_attaches_in:
    # outer_left - 17 .. outer_right + 17, outer_bottom - 15 .. outer_top + 17).
    attach_left = geometry.outer_left - 11.0
    attach_right = geometry.outer_right + 11.0
    attach_bottom = geometry.outer_bottom - 9.0
    attach_top = geometry.outer_top + 11.0

    rail_left = geometry.outer_left + 1.0
    rail_right = geometry.outer_right - 1.0
    rail_bottom = geometry.outer_bottom + 1.0
    rail_top = geometry.outer_top - 1.0

    slot_box = (
        geometry.left_x - geometry.relief_radius - 0.3,
        geometry.base_y - geometry.relief_radius - 0.3,
        geometry.right_x + geometry.relief_radius + 0.3,
        geometry.outer_top + 0.3,
    )

    obstacles = _collect_nearby_dimension_boxes(
        doc,
        modelspace,
        geometry.center_x,
        (geometry.outer_bottom + geometry.outer_top) * 0.5,
        radius_limit=100.0,
        exclude_dimension=exclude_dimension,
    )

    # Generate candidate angles:
    # 1) Inside wide physical arc(s) (if sweep >= 18 deg and off vertical axis)
    # 2) Concentric extension angles fanning cleanly into blank rail body on preferred side, then opposite side.
    candidates: list[tuple[float, float]] = []  # (angle_deg, preference_bonus)
    seen_angles: set[int] = set()

    def _add_candidate(ang: float, bonus: float) -> None:
        a = float(ang) % 360.0
        bucket = int(round(a * 4.0))
        if bucket in seen_angles:
            return
        px = cx + r * cos(radians(a))
        py = cy + r * sin(radians(a))
        if not (attach_left <= px <= attach_right and attach_bottom <= py <= attach_top):
            return
        seen_angles.add(bucket)
        candidates.append((a, bonus))

    side_order = (1.0, -1.0) if prefer_side == "right" else (-1.0, 1.0)

    # Candidate group A: inside wide physical arc (only when physical arc sweep >= 18 deg).
    for arc in arcs:
        start_a = float(arc.dxf.start_angle) % 360.0
        sweep = (float(arc.dxf.end_angle) - start_a) % 360.0
        if sweep >= 18.0:
            for frac in (0.28, 0.72, 0.36, 0.64, 0.20, 0.80):
                cand_a = (start_a + sweep * frac) % 360.0
                if abs(((cand_a - base_angle + 180.0) % 360.0) - 180.0) < 5.0:
                    continue
                side_sign = 1.0 if cos(radians(cand_a)) >= 0.0 else -1.0
                side_bonus = 0.0 if side_sign == side_order[0] else 2.0
                _add_candidate(cand_a, -1.5 + side_bonus)

    # Candidate group B: concentric extension angles chosen by clean horizontal offsets
    # inside the guide rail body (and slightly outside as fallback for wide slots / large R).
    half_rail = (geometry.outer_right - geometry.outer_left) * 0.5
    dx_targets = [
        11.2, 9.8, 12.6, 8.4, 14.0, 7.0, 15.2, 5.6,
        half_rail - 1.5, half_rail + 2.0, half_rail + 5.0, half_rail + 8.0,
    ]
    for side_idx, sign in enumerate(side_order):
        side_penalty = 0.0 if side_idx == 0 else 8.0
        for step_idx, dx_mag in enumerate(dx_targets):
            if dx_mag <= 0.5 or dx_mag >= r * 0.96:
                continue
            delta_deg = degrees(asin(dx_mag / r))
            if center_below:
                # Right of 90 deg is smaller angle (90 - delta); left is larger (90 + delta).
                cand_a = (90.0 - sign * delta_deg) % 360.0
            else:
                # Right of 270 deg is larger angle (270 + delta); left is smaller (270 - delta).
                cand_a = (270.0 + sign * delta_deg) % 360.0
            _add_candidate(cand_a, side_penalty + step_idx * 0.35)

        # Angular sweep fallback covering full circle for small R (e.g. R6..R18 same_r_tile).
        for step_idx, delta_deg in enumerate(
            (16.0, 22.0, 28.0, 34.0, 40.0, 48.0, 56.0, 62.0, 68.0, 74.0, 82.0, 90.0, 95.0, 110.0, 125.0, 140.0, 155.0, 168.0, 10.0)
        ):
            if center_below:
                cand_a = (90.0 - sign * delta_deg) % 360.0
            else:
                cand_a = (270.0 + sign * delta_deg) % 360.0
            extra_pen = 20.0 if delta_deg > 85.0 else 0.0
            _add_candidate(cand_a, side_penalty + 4.0 + extra_pen + step_idx * 0.4)

    if not candidates:
        # Ultimate fallback: midpoint of first physical arc or base_angle +/- 12 deg.
        if arcs:
            arc = arcs[0]
            start_a = float(arc.dxf.start_angle) % 360.0
            sweep = (float(arc.dxf.end_angle) - start_a) % 360.0
            return (start_a + sweep * 0.5) % 360.0, (start_a, float(arc.dxf.end_angle) % 360.0)
        return (base_angle - 12.0) % 360.0, None

    best_score = float("inf")
    best_angle = candidates[0][0]
    best_span: tuple[float, float] | None = None
    margin = 1.6

    for cand_a, base_bonus in candidates:
        matched_arc = select_nearest_physical_arc(arcs, cand_a)
        span = (
            (float(matched_arc.dxf.start_angle) % 360.0, float(matched_arc.dxf.end_angle) % 360.0)
            if matched_arc is not None
            else None
        )
        geom = compute_aligned_radial_geometry(
            center=(cx, cy),
            radius=r,
            angle_deg=cand_a,
            text=label,
            physical_arc_span=span,
            text_height=metrics["text_height"],
            arrow_len=metrics["arrow_len"],
            dim_exe=metrics["dim_exe"],
            dim_gap=metrics["dim_gap"],
            measured_text_width=len(label) * metrics["text_height"] * 0.74,
        )
        dp4 = geom["dp4"]
        tb = geom["text_bounds"]
        line_end = geom["line_end"]

        score = base_bonus
        # Hard penalty for colliding with any other dimension's text box.
        dim_overlap_count = sum(1 for obs in obstacles if _boxes_overlap(tb, obs, margin))
        if dim_overlap_count:
            score += 10000.0 * dim_overlap_count
        # Soft penalty for tight clearance (< 2.5 mm) to another dimension.
        tight_count = sum(
            1
            for obs in obstacles
            if not _boxes_overlap(tb, obs, margin) and _boxes_overlap(tb, obs, 2.6)
        )
        score += 12.0 * tight_count

        # For dual R_form (same_r_tile), keep each label on its own side of center_x
        # so the first placed R_form does not encroach on the second R_form's half.
        if keep_side_of_center:
            if prefer_side == "left":
                if dp4[0] > geometry.center_x:
                    score += 1000.0
                if tb[2] > geometry.center_x:
                    score += 600.0 + (tb[2] - geometry.center_x) * 100.0
                elif tb[2] > geometry.center_x - 0.9:
                    score += (tb[2] - (geometry.center_x - 0.9)) * 80.0
            elif prefer_side == "right":
                if dp4[0] < geometry.center_x:
                    score += 1000.0
                if tb[0] < geometry.center_x:
                    score += 600.0 + (geometry.center_x - tb[0]) * 100.0
                elif tb[0] < geometry.center_x + 0.9:
                    score += ((geometry.center_x + 0.9) - tb[0]) * 80.0

        # Prefer dp4 cleanly inside the guide rail body (matching Image 2).
        if not (rail_left <= dp4[0] <= rail_right and rail_bottom <= dp4[1] <= rail_top):
            score += 45.0
        # Prefer text and radial line staying cleanly inside the blank rail body
        # and clear of the cavity slot & outer frame walls.
        if _boxes_overlap(tb, slot_box, 0.4):
            score += 25.0
        if tb[0] < geometry.outer_left + 0.3 or tb[2] > geometry.outer_right - 0.3:
            score += 18.0
        if tb[1] < geometry.outer_bottom + 0.3 or tb[3] > geometry.outer_top - 0.3:
            score += 18.0
        if not (geometry.outer_left <= line_end[0] <= geometry.outer_right and geometry.outer_bottom <= line_end[1] <= geometry.outer_top):
            score += 10.0

        # Avoid excessively long extension arcs (> 55 deg) when shorter clean arcs exist.
        if matched_arc is not None:
            ang_dist = _angular_distance_to_arc_deg(cand_a, span[0], span[1])
            if ang_dist > 45.0:
                score += (ang_dist - 45.0) * 0.5

        if score < best_score:
            best_score = score
            best_angle = cand_a
            best_span = span

    return best_angle, best_span


def select_wheel_radius_aligned_angle(
    doc: Any,
    modelspace: Any,
    arc: Any,
    *,
    radius: float,
    label: str,
    dimension: Any | None = None,
    prefer_right: bool = True,
    exclude_dimension: Any | None = None,
) -> float:
    """Select an off-vertical point on the physical wheel ``ARC`` for GB/ISO ``R80`` (Image 3)."""
    start_a = float(arc.dxf.start_angle) % 360.0
    end_a = float(arc.dxf.end_angle) % 360.0
    sweep = (end_a - start_a) % 360.0
    cx, cy = float(arc.dxf.center.x), float(arc.dxf.center.y)
    span = (start_a, end_a)
    metrics = radial_style_metrics(doc, dimension)

    mid_a = (start_a + sweep * 0.5) % 360.0
    ref_x = cx + radius * cos(radians(mid_a))
    ref_y = cy + radius * sin(radians(mid_a))
    obstacles = _collect_nearby_dimension_boxes(
        doc,
        modelspace,
        ref_x,
        ref_y,
        radius_limit=140.0,
        exclude_dimension=exclude_dimension,
    )

    # Order fractions so prefer_right tests the side with dp4.x > cx first.
    is_upper_wheel = sin(radians(mid_a)) < 0.0  # arc near 270 deg (upper wheel)
    if is_upper_wheel:
        # For ~237..303 deg: higher fraction = right (dp4.x > cx), lower fraction = left.
        fracs = (
            (0.74, 0.26, 0.68, 0.32, 0.80, 0.20, 0.62, 0.38, 0.85, 0.15)
            if prefer_right
            else (0.26, 0.74, 0.32, 0.68, 0.20, 0.80, 0.38, 0.62, 0.15, 0.85)
        )
    else:
        # For ~57..123 deg (lower wheel): lower fraction = right (dp4.x > cx), higher = left.
        fracs = (
            (0.26, 0.74, 0.32, 0.68, 0.20, 0.80, 0.38, 0.62, 0.15, 0.85)
            if prefer_right
            else (0.74, 0.26, 0.68, 0.32, 0.80, 0.20, 0.62, 0.38, 0.85, 0.15)
        )

    best_score = float("inf")
    best_angle = (start_a + sweep * fracs[0]) % 360.0
    margin = 1.6
    for idx, frac in enumerate(fracs):
        cand_a = (start_a + sweep * frac) % 360.0
        geom = compute_aligned_radial_geometry(
            center=(cx, cy),
            radius=radius,
            angle_deg=cand_a,
            text=label,
            physical_arc_span=span,
            text_height=metrics["text_height"],
            arrow_len=metrics["arrow_len"],
            dim_exe=metrics["dim_exe"],
            dim_gap=metrics["dim_gap"],
            measured_text_width=len(label) * metrics["text_height"] * 0.74,
        )
        tb = geom["text_bounds"]
        overlap_count = sum(1 for obs in obstacles if _boxes_overlap(tb, obs, margin))
        tight_count = sum(
            1
            for obs in obstacles
            if not _boxes_overlap(tb, obs, margin) and _boxes_overlap(tb, obs, 2.5)
        )
        score = overlap_count * 10000.0 + tight_count * 10.0 + idx * 0.5
        if score < best_score:
            best_score = score
            best_angle = cand_a
    return best_angle
