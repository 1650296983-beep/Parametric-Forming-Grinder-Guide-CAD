from __future__ import annotations

import io
from math import atan2, cos, degrees, hypot, radians, sin, sqrt
from pathlib import Path
import threading
from typing import Any

from .dimension_writer import (
    DIMENSION_LAYER,
    DIMENSION_TEXT_FALLBACK_LAYER,
    DIMENSION_TEXT_STYLE,
    SlotDimensionGeometry,
    TEMPLATE_DIMENSION_STYLE,
    TEMPLATE_DIMENSION_TEXT_HEIGHT,
    TEXT_NOTE_LAYER,
    add_center_offset_dimension,
    add_fixed_template_dimensions,
    add_bed_618_r_form_dimensions,
    add_guide_thickness_dimension,
    add_linear_dimension_with_text,
    add_radius_dimension_with_text,
    add_r_form_dimension,
    add_relief_dimension,
    add_section_template_dimensions,
    add_slot_width_dimension,
    detect_linear_outside_direction,
    rebuild_linear_dimension_block,
    render_linear_dimension,
)
from .dimension_layout import (
    apply_custom_dimension_offsets,
    rebuild_radial_dogleg_block,
    resolve_dimension_text_overlaps,
)
from .dimension_precision import normalize_dimension_display_precision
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
    SECTION_TOP_GAP,
    set_dimension_role,
)
from .section_dimension_spec import (
    DimensionSpecError,
    block_section_specs,
    emit_section_dimensions,
    flat_arc_section_specs,
    frame_from_anchor,
    index_section_dimensions,
)
from .block_geometry import (
    BlockGuideSection,
    validate_block_relief_geometry,
    validate_section_cavity_geometry,
)
from .geometry import Point
from .geometry import ArcSegment, LineSegment, SectionProfile, TileSection
from .machine_config import MachineConfig, load_machine_config
from .global_rules import CENTER_TRANSITION_RADIUS
from .side_view_config import DEFAULT_SIDE_VIEW_TEMPLATE
from .side_view_writer import (
    SIDE_CAVITY_LAYER,
    SIDE_CENTER_LAYER,
    SIDE_DEBUG_LAYER,
    SIDE_DERIVED_LAYER,
    SIDE_DERIVED_RELEASE_LAYER,
    SIDE_DIMENSION_LAYER,
    SIDE_TEMPLATE_LAYER,
    add_side_view_to_dxf,
)
from .side_view_validator import assert_side_view_consistency
from .template_paths import legacy_template_path


DEFAULT_TEMPLATE_PATHS = (
    legacy_template_path("standard_guide_template.dxf"),
    legacy_template_path("R17_45XR15_8X6_2X1_65_clean_template_latest.dxf"),
    legacy_template_path("R17_45XR15_8X6_2X1_65_clean_template.dxf"),
)
DEBUG_CONTROL_LAYER = "DEBUG_CONTROL"
DEBUG_POINTS_LAYER = "DEBUG_POINTS"
SECTION_CENTER_LAYER = "SECTION_CENTER"
PARAM_SLOT_COLOR = 7

_TEMPLATE_CACHE_LOCK = threading.Lock()
_READONLY_TEMPLATE_CACHE: dict[tuple[str, int, int], Any] = {}
_STRIPPED_TEMPLATE_TEXT_CACHE: dict[tuple[str, int, int], str | None] = {}
_ACIS_ENTITY_TYPES = frozenset({"REGION", "3DSOLID", "BODY", "SURFACE"})


def _template_cache_key(path: str | Path) -> tuple[Path, tuple[str, int, int]]:
    resolved = Path(path).resolve()
    stat = resolved.stat()
    return resolved, (str(resolved), stat.st_mtime_ns, stat.st_size)


def load_cached_template_readonly(path: str | Path) -> Any:
    """Return a cached read-only ezdxf.Document keyed by (resolved_path, mtime_ns, size).

    Callers MUST NOT mutate the returned document; only copy entities out of it.
    Archived template files on disk are never modified.
    """
    import ezdxf

    resolved, key = _template_cache_key(path)
    with _TEMPLATE_CACHE_LOCK:
        cached = _READONLY_TEMPLATE_CACHE.get(key)
    if cached is not None:
        return cached
    doc = ezdxf.readfile(resolved)
    with _TEMPLATE_CACHE_LOCK:
        _READONLY_TEMPLATE_CACHE[key] = doc
    return doc


def load_cached_template_writable(
    path: str | Path,
    *,
    strip_acdsdata: bool = False,
) -> Any:
    """Return a fresh writable ezdxf.Document for one generation job.

    When ``strip_acdsdata`` is True (non-release debug/preview documents only)
    and the template contains no ACIS entities (REGION/3DSOLID/BODY/SURFACE)
    that rely on ACDSDATA, the template is serialized once without ACDSDATA and
    cached in memory keyed by (resolved_path, mtime_ns, size), cutting debug
    DXF size 7-9x and save latency 3x while leaving release DXFs, ACIS entities,
    and archived templates untouched.
    """
    import ezdxf

    resolved, key = _template_cache_key(path)
    if not strip_acdsdata:
        return ezdxf.readfile(resolved)
    with _TEMPLATE_CACHE_LOCK:
        cache_hit = key in _STRIPPED_TEMPLATE_TEXT_CACHE
        stripped_text = _STRIPPED_TEMPLATE_TEXT_CACHE.get(key)
    if not cache_hit:
        temp_doc = ezdxf.readfile(resolved)
        msp = temp_doc.modelspace()
        has_acis = any(entity.dxftype() in _ACIS_ENTITY_TYPES for entity in msp)
        if not has_acis:
            referenced_blocks = {
                str(entity.dxf.name)
                for entity in msp.query("INSERT")
                if entity.dxf.hasattr("name")
            }
            for block_name in referenced_blocks:
                if block_name in temp_doc.blocks and any(
                    entity.dxftype() in _ACIS_ENTITY_TYPES
                    for entity in temp_doc.blocks[block_name]
                ):
                    has_acis = True
                    break
        if has_acis:
            with _TEMPLATE_CACHE_LOCK:
                _STRIPPED_TEMPLATE_TEXT_CACHE[key] = None
            return temp_doc
        if hasattr(temp_doc, "acdsdata") and hasattr(temp_doc.acdsdata, "entities"):
            temp_doc.acdsdata.entities.clear()
        buffer = io.StringIO()
        temp_doc.write(buffer)
        stripped_text = buffer.getvalue()
        with _TEMPLATE_CACHE_LOCK:
            _STRIPPED_TEMPLATE_TEXT_CACHE[key] = stripped_text
    if stripped_text is None:
        return ezdxf.readfile(resolved)
    return ezdxf.read(io.StringIO(stripped_text))


def build_dxf_document(
    profile: SectionProfile | TileSection | BlockGuideSection,
    output_mode: str = "debug",
    machine_id: str | None = None,
    machine_config_override: MachineConfig | None = None,
    dimension_offsets: Any = None,
) -> Any:
    """Build and return an in-memory ezdxf.Document without writing to disk."""
    try:
        import ezdxf
    except ImportError as exc:
        raise RuntimeError(
            "ezdxf is required for DXF output. Install dependencies with: "
            "python3 -m pip install -r requirements.txt"
        ) from exc

    _validate_output_mode(output_mode)

    machine_config = machine_config_override
    if machine_config is None and machine_id is not None:
        machine_config = load_machine_config(machine_id)
    if isinstance(profile, BlockGuideSection):
        if machine_config is None:
            raise ValueError("Block guide DXF generation requires machine_id.")
        return _build_block_template_based_dxf_doc(
            profile,
            ezdxf,
            machine_config,
            output_mode=output_mode,
            dimension_offsets=dimension_offsets,
        )

    template_path = machine_config.section_template_path if machine_config is not None else _resolve_template_path()
    if isinstance(profile, TileSection) and template_path is not None:
        if machine_config is not None and machine_config.section_style == "triple_single_down_up_flat_arc":
            return _build_triple_single_down_up_flat_arc_dxf_doc(
                profile,
                ezdxf,
                machine_config,
                output_mode=output_mode,
                dimension_offsets=dimension_offsets,
            )
        return _build_template_based_dxf_doc(
            profile,
            ezdxf,
            template_path,
            output_mode=output_mode,
            machine_config=machine_config,
            dimension_offsets=dimension_offsets,
        )

    doc = ezdxf.new("R12")
    _ensure_layer(doc, "FIXED_TEMPLATE", color=7)
    _ensure_layer(doc, "PARAM_SLOT", color=PARAM_SLOT_COLOR)
    _ensure_layer(doc, SECTION_CENTER_LAYER, color=1, linetype="CENTER")
    _ensure_layer(doc, DIMENSION_LAYER, color=3)
    _ensure_layer(doc, TEXT_NOTE_LAYER, color=4)
    if output_mode == "debug":
        _ensure_layer(doc, DIMENSION_TEXT_FALLBACK_LAYER, color=2)
        _ensure_layer(doc, DEBUG_CONTROL_LAYER, color=6)
        _ensure_layer(doc, DEBUG_POINTS_LAYER, color=5)
    _ensure_layer(doc, "REFERENCE_PROFILE", color=8)
    _ensure_dimension_text_style(doc)

    modelspace = doc.modelspace()
    if isinstance(profile, TileSection):
        _add_fixed_template_entities(modelspace, profile)
        slot_geometry = _add_param_slot_entities(modelspace, profile)
        _rebuild_section_top_boundary(modelspace, slot_geometry)
        if output_mode == "debug":
            _add_reference_profile_entities(modelspace, profile)
        if output_mode == "debug":
            _add_debug_entities(modelspace, slot_geometry)
        add_section_template_dimensions(doc, modelspace, profile, slot_geometry)
        add_side_view_to_dxf(doc, modelspace, profile, output_mode=output_mode)
        if output_mode == "debug":
            _assert_native_dimensions_present(modelspace, profile)
    else:
        _add_profile_entities(modelspace, profile, "REFERENCE_PROFILE")

    if output_mode == "release":
        _simplify_release_layers(doc)
        if isinstance(profile, TileSection):
            assert_side_view_consistency(doc, profile)
    normalize_dimension_display_precision(doc, modelspace)
    resolve_dimension_text_overlaps(doc)
    if dimension_offsets:
        apply_custom_dimension_offsets(doc, dimension_offsets)
    normalize_dimension_display_precision(doc, modelspace)
    return doc


def write_dxf(
    profile: SectionProfile | TileSection | BlockGuideSection,
    path: str | Path,
    output_mode: str = "debug",
    machine_id: str | None = None,
    machine_config_override: MachineConfig | None = None,
    dimension_offsets: Any = None,
) -> Path:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = build_dxf_document(
        profile,
        output_mode=output_mode,
        machine_id=machine_id,
        machine_config_override=machine_config_override,
        dimension_offsets=dimension_offsets,
    )
    doc.saveas(output_path)
    return output_path


def _resolve_template_path() -> Path | None:
    for path in DEFAULT_TEMPLATE_PATHS:
        if path.exists():
            return path
    return None


def _build_template_based_dxf_doc(
    tile_section: TileSection,
    ezdxf,
    template_path: Path,
    output_mode: str,
    machine_config: MachineConfig | None = None,
    dimension_offsets: Any = None,
) -> Any:
    del ezdxf
    doc = load_cached_template_writable(
        template_path,
        strip_acdsdata=output_mode != "release",
    )
    modelspace = doc.modelspace()

    _ensure_layer(doc, "FIXED_TEMPLATE", color=7)
    _ensure_layer(doc, "PARAM_SLOT", color=PARAM_SLOT_COLOR)
    _ensure_layer(doc, SECTION_CENTER_LAYER, color=1, linetype="CENTER")
    _ensure_layer(doc, DIMENSION_LAYER, color=3)
    _ensure_layer(doc, TEXT_NOTE_LAYER, color=4)
    if output_mode == "debug":
        _ensure_layer(doc, DIMENSION_TEXT_FALLBACK_LAYER, color=2)
        _ensure_layer(doc, DEBUG_CONTROL_LAYER, color=6)
        _ensure_layer(doc, DEBUG_POINTS_LAYER, color=5)
    _ensure_layer(doc, "REFERENCE_PROFILE", color=8)
    _ensure_dimension_text_style(doc)

    anchor = _extract_template_anchor(modelspace, tile_section)
    to_delete = []
    for entity in list(modelspace):
        if _is_template_param_entity(entity, anchor, tile_section):
            to_delete.append(entity)
        elif _is_section_center_entity(entity):
            entity.dxf.layer = SECTION_CENTER_LAYER
            entity.dxf.color = 256
            entity.dxf.linetype = "BYLAYER"
        else:
            entity.dxf.layer = "FIXED_TEMPLATE"
    for entity in to_delete:
        modelspace.delete_entity(entity)

    if tile_section.process_type == "block_to_tile":
        slot_geometry = _add_block_to_tile_flat_arc_slot_entities(
            modelspace,
            tile_section,
            anchor,
        )
    else:
        slot_geometry = _add_param_slot_entities(
            modelspace,
            tile_section,
            anchor=anchor,
        )
    _rebuild_section_top_boundary(modelspace, slot_geometry)
    if output_mode == "debug":
        _add_reference_profile_entities(modelspace, tile_section, anchor=anchor)
    if output_mode == "debug":
        _add_debug_entities(modelspace, slot_geometry)
    if machine_config is not None and machine_config.section_style == "bed_618_fixed_base":
        add_section_template_dimensions(
            doc,
            modelspace,
            tile_section,
            slot_geometry,
            template_path=template_path,
        )
        add_bed_618_r_form_dimensions(doc, modelspace, tile_section, slot_geometry, template_path=template_path)
    else:
        add_section_template_dimensions(doc, modelspace, tile_section, slot_geometry)
    if (
        machine_config is not None
        and machine_config.section_style == "triple_single_down_up_flat_arc"
        and tile_section.process_type == "block_to_tile"
        and tile_section.arc_side == "lower"
    ):
        _remove_unbound_flat_arc_slot_base_dimension(modelspace, slot_geometry)
    add_side_view_to_dxf(
        doc,
        modelspace,
        tile_section,
        output_mode=output_mode,
        template_path=(
            machine_config.side_template_path
            if machine_config is not None
            else DEFAULT_SIDE_VIEW_TEMPLATE
        ),
        layout=None if machine_config is None else machine_config.side_layout,
        side_style=_side_style_for_machine(machine_config),
        wheel_positions=(
            ("上", "下")
            if machine_config is None
            else machine_config.wheel_positions
        ),
        wheel_radius=(
            80.0 if machine_config is None else machine_config.wheel_radius
        ),
    )
    if output_mode == "debug":
        _assert_native_dimensions_present(modelspace, tile_section)

    if output_mode == "release":
        _simplify_release_layers(doc)
        assert_side_view_consistency(doc, tile_section, machine_config=machine_config)
    normalize_dimension_display_precision(doc, modelspace)
    resolve_dimension_text_overlaps(doc)
    if dimension_offsets:
        apply_custom_dimension_offsets(doc, dimension_offsets)
    normalize_dimension_display_precision(doc, modelspace)
    return doc


def _write_template_based_dxf(
    tile_section: TileSection,
    output_path: Path,
    ezdxf,
    template_path: Path,
    output_mode: str,
    machine_config: MachineConfig | None = None,
    dimension_offsets: Any = None,
) -> Path:
    doc = _build_template_based_dxf_doc(
        tile_section,
        ezdxf,
        template_path,
        output_mode=output_mode,
        machine_config=machine_config,
        dimension_offsets=dimension_offsets,
    )
    doc.saveas(output_path)
    return output_path


def _side_style_for_machine(machine_config: MachineConfig | None) -> str:
    if machine_config is None:
        return "standard"
    if machine_config.section_style == "bed_618_fixed_base":
        return "bed_618"
    if machine_config.machine_id == "double_head_up_down":
        return "double_head_up_down"
    return "standard"


def _build_triple_single_down_up_flat_arc_dxf_doc(
    tile_section: TileSection,
    ezdxf,
    machine_config: MachineConfig,
    output_mode: str,
    dimension_offsets: Any = None,
) -> Any:
    del ezdxf
    doc = load_cached_template_writable(
        machine_config.section_template_path,
        strip_acdsdata=output_mode != "release",
    )
    modelspace = doc.modelspace()

    _ensure_layer(doc, "FIXED_TEMPLATE", color=7)
    _ensure_layer(doc, "PARAM_SLOT", color=PARAM_SLOT_COLOR)
    _ensure_layer(doc, SECTION_CENTER_LAYER, color=1, linetype="CENTER")
    _ensure_layer(doc, DIMENSION_LAYER, color=3)
    _ensure_layer(doc, TEXT_NOTE_LAYER, color=4)
    if output_mode == "debug":
        _ensure_layer(doc, DIMENSION_TEXT_FALLBACK_LAYER, color=2)
        _ensure_layer(doc, DEBUG_CONTROL_LAYER, color=6)
        _ensure_layer(doc, DEBUG_POINTS_LAYER, color=5)
    _ensure_layer(doc, "REFERENCE_PROFILE", color=8)
    _ensure_dimension_text_style(doc)

    anchor = _extract_block_template_anchor(modelspace)
    to_delete = []
    for entity in list(modelspace):
        if _is_down_up_flat_arc_template_param_entity(entity, anchor):
            to_delete.append(entity)
        elif entity.dxftype() == "DIMENSION":
            entity.dxf.layer = DIMENSION_LAYER
        elif _is_section_center_entity(entity):
            entity.dxf.layer = SECTION_CENTER_LAYER
            entity.dxf.color = 256
            entity.dxf.linetype = "BYLAYER"
        else:
            entity.dxf.layer = "FIXED_TEMPLATE"
    for entity in to_delete:
        modelspace.delete_entity(entity)

    if tile_section.process_type == "block_to_tile":
        slot_geometry = _add_block_to_tile_flat_arc_slot_entities(
            modelspace,
            tile_section,
            anchor,
        )
    elif tile_section.process_type == "block_to_bread":
        slot_geometry = _add_down_up_bread_slot_entities(modelspace, tile_section, anchor)
    elif tile_section.process_type == "tile":
        slot_geometry = _add_param_slot_entities(modelspace, tile_section, anchor=anchor)
    else:
        slot_geometry = _add_down_up_flat_arc_slot_entities(modelspace, tile_section, anchor)
    _rebuild_section_top_boundary(modelspace, slot_geometry)
    _update_down_up_flat_arc_template_dimensions(
        doc,
        modelspace,
        tile_section,
        slot_geometry,
        anchor,
    )
    if output_mode == "debug":
        _add_debug_entities(modelspace, slot_geometry)
    add_side_view_to_dxf(
        doc,
        modelspace,
        tile_section,
        output_mode=output_mode,
        template_path=machine_config.side_template_path,
        layout=machine_config.side_layout,
        side_style="triple_single_down_up",
        wheel_positions=machine_config.wheel_positions,
        wheel_radius=machine_config.wheel_radius,
    )
    if output_mode == "release":
        _simplify_release_layers(doc)
        assert_side_view_consistency(
            doc,
            tile_section,
            machine_config=machine_config,
        )
    normalize_dimension_display_precision(doc, modelspace)
    resolve_dimension_text_overlaps(doc)
    if dimension_offsets:
        apply_custom_dimension_offsets(doc, dimension_offsets)
    normalize_dimension_display_precision(doc, modelspace)
    return doc


def _write_triple_single_down_up_flat_arc_dxf(
    tile_section: TileSection,
    output_path: Path,
    ezdxf,
    machine_config: MachineConfig,
    output_mode: str,
    dimension_offsets: Any = None,
) -> Path:
    doc = _build_triple_single_down_up_flat_arc_dxf_doc(
        tile_section,
        ezdxf,
        machine_config,
        output_mode=output_mode,
        dimension_offsets=dimension_offsets,
    )
    doc.saveas(output_path)
    return output_path


def _is_down_up_flat_arc_template_param_entity(entity, anchor: TemplateAnchor) -> bool:
    if entity.dxftype() == "DIMENSION" or _is_section_center_entity(entity):
        return False
    if entity.dxftype() == "ARC":
        center = entity.dxf.center
        return anchor.left - 2.0 <= center.x <= anchor.right + 2.0
    if entity.dxftype() == "LINE":
        start = entity.dxf.start
        end = entity.dxf.end
        if _line_is_outer_frame(start, end, anchor):
            return False
        return (
            anchor.left - 0.001 <= start.x <= anchor.right + 0.001
            and anchor.left - 0.001 <= end.x <= anchor.right + 0.001
            and anchor.bottom - 0.001 <= start.y <= anchor.top + 0.001
            and anchor.bottom - 0.001 <= end.y <= anchor.top + 0.001
        )
    return False


def _add_block_to_tile_flat_arc_slot_entities(
    modelspace,
    tile_section: TileSection,
    anchor: TemplateAnchor,
) -> SlotDimensionGeometry:
    """Build the shared six-relief topology for a block-to-tile section.

    A tile made from a block has one plane and one forming-R surface.  The
    R surface is selected by the first-wheel rule, while the six relief arcs
    remain the same named topology on every machine.  It must never be routed
    through the block-to-bread constructor merely because its R is upper.
    """
    if tile_section.arc_side == "lower":
        return _add_lower_facing_flat_arc_slot_entities(modelspace, tile_section, anchor)
    if tile_section.arc_side == "upper":
        return _add_upper_facing_flat_arc_slot_entities(modelspace, tile_section, anchor)
    raise ValueError(f"Unsupported block-to-tile arc side: {tile_section.arc_side!r}")


def _add_down_up_flat_arc_slot_entities(
    modelspace,
    tile_section: TileSection,
    anchor: TemplateAnchor,
) -> SlotDimensionGeometry:
    """Backward-compatible entry point for callers of the lower-R builder."""
    return _add_block_to_tile_flat_arc_slot_entities(modelspace, tile_section, anchor)


def _add_lower_facing_flat_arc_slot_entities(
    modelspace,
    tile_section: TileSection,
    anchor: TemplateAnchor,
) -> SlotDimensionGeometry:
    guide = tile_section.guide_spec
    radius = tile_section.forming_spec.R_form
    relief_radius = guide.relief.relief_size / 2.0
    center_transition_radius = CENTER_TRANSITION_RADIUS
    half_slot = guide.guide_slot_width / 2.0
    opening_half = guide.center_opening / 2.0
    center_x = anchor.slot_center_x
    base_y = anchor.bottom + guide.slot_base_height
    arc_center_side = tile_section.arc_center_side or "upper"
    if arc_center_side not in {"upper", "lower"}:
        raise ValueError(f"Unsupported flat-arc center side: {arc_center_side!r}")

    validate_section_cavity_geometry(
        tile_section,
        slot_base_height_override=base_y - anchor.bottom,
        outer_height_override=anchor.top - anchor.bottom,
        outer_width_override=anchor.right - anchor.left,
    )

    arc_base = sqrt(radius**2 - half_slot**2)
    arc_sagitta = radius - arc_base
    thickness_reference_y = (
        base_y + arc_sagitta if arc_center_side == "lower" else base_y
    )
    top_y = thickness_reference_y + guide.guide_thickness
    left_x = center_x - half_slot
    right_x = center_x + half_slot
    opening_left_x = center_x - opening_half
    opening_right_x = center_x + opening_half

    # The large-inner-R rule keeps the R surface below but moves its center
    # below the arc.  In that branch the narrowest cavity gap is at the arc
    # apex, not at its chord endpoints, so the opposing plane is offset by the
    # sagitta and the thickness dimension binds to the true apex.
    lower_center = Point(
        center_x,
        base_y + arc_base if arc_center_side == "upper" else base_y - arc_base,
    )
    center_left_relief = Point(
        opening_left_x - center_transition_radius,
        top_y + center_transition_radius,
    )
    center_right_relief = Point(
        opening_right_x + center_transition_radius,
        top_y + center_transition_radius,
    )
    center_left_vertical_tangent = Point(opening_left_x, center_left_relief.y)
    center_right_vertical_tangent = Point(opening_right_x, center_right_relief.y)

    _add_line(
        modelspace,
        center_left_vertical_tangent.as_tuple(),
        (opening_left_x, anchor.top),
        "PARAM_SLOT",
    )
    _add_line(
        modelspace,
        center_right_vertical_tangent.as_tuple(),
        (opening_right_x, anchor.top),
        "PARAM_SLOT",
    )
    _add_line(
        modelspace,
        (left_x + relief_radius, top_y),
        (center_left_relief.x, top_y),
        "PARAM_SLOT",
    )
    _add_line(
        modelspace,
        (center_right_relief.x, top_y),
        (right_x - relief_radius, top_y),
        "PARAM_SLOT",
    )
    _add_line(modelspace, (left_x, top_y - relief_radius), (left_x, base_y + relief_radius), "PARAM_SLOT")
    _add_line(modelspace, (right_x, base_y + relief_radius), (right_x, top_y - relief_radius), "PARAM_SLOT")

    modelspace.add_arc((left_x, top_y), relief_radius, 0.0, 270.0, dxfattribs={"layer": "PARAM_SLOT"})
    modelspace.add_arc((right_x, top_y), relief_radius, 270.0, 180.0, dxfattribs={"layer": "PARAM_SLOT"})
    _add_relief_arc(
        modelspace,
        center_left_relief,
        center_transition_radius,
        Point(center_left_relief.x, top_y),
        center_left_vertical_tangent,
    )
    _add_relief_arc(
        modelspace,
        center_right_relief,
        center_transition_radius,
        center_right_vertical_tangent,
        Point(center_right_relief.x, top_y),
    )

    lower_left_tangent = Point(left_x, base_y + relief_radius)
    lower_right_tangent = Point(right_x, base_y + relief_radius)
    lower_left_intersection = _select_circle_intersection(lower_center, radius, Point(left_x, base_y), relief_radius, "right")
    lower_right_intersection = _select_circle_intersection(lower_center, radius, Point(right_x, base_y), relief_radius, "left")
    _add_relief_arc(modelspace, Point(left_x, base_y), relief_radius, lower_left_tangent, lower_left_intersection)
    _add_relief_arc(modelspace, Point(right_x, base_y), relief_radius, lower_right_intersection, lower_right_tangent)
    _add_arc_by_points(
        modelspace,
        lower_center,
        radius,
        lower_right_intersection,
        lower_left_intersection,
        # DXF ARC is always counter-clockwise from start_angle to end_angle.
        # For a lower-facing R surface, this ordering must emit the short
        # bottom arc; the opposite ordering draws its almost-complete helper
        # circle instead of the production contour.
        clockwise=arc_center_side == "upper",
        layer="PARAM_SLOT",
    )

    return SlotDimensionGeometry(
        left_x=left_x,
        right_x=right_x,
        base_y=base_y,
        top_y=top_y,
        opening_left_x=opening_left_x,
        opening_right_x=opening_right_x,
        center_x=center_x,
        outer_left=anchor.left,
        outer_right=anchor.right,
        outer_bottom=anchor.bottom,
        outer_top=anchor.top,
        upper_radius_center=(center_x, top_y),
        lower_radius_center=lower_center.as_tuple(),
        relief_radius=relief_radius,
        center_transition_radius=center_transition_radius,
        center_transition_left_center=center_left_relief.as_tuple(),
        center_transition_right_center=center_right_relief.as_tuple(),
        thickness_reference_y=thickness_reference_y,
        thickness_reference_x=(center_x if arc_center_side == "lower" else right_x),
    )


def _add_upper_facing_flat_arc_slot_entities(
    modelspace,
    tile_section: TileSection,
    anchor: TemplateAnchor,
) -> SlotDimensionGeometry:
    guide = tile_section.guide_spec
    radius = tile_section.forming_spec.R_form
    relief_radius = guide.relief.relief_size / 2.0
    center_transition_radius = CENTER_TRANSITION_RADIUS
    half_slot = guide.guide_slot_width / 2.0
    opening_half = guide.center_opening / 2.0
    center_x = anchor.slot_center_x
    base_y = anchor.bottom + guide.slot_base_height
    top_y = base_y + guide.guide_thickness
    left_x = center_x - half_slot
    right_x = center_x + half_slot
    opening_left_x = center_x - opening_half
    opening_right_x = center_x + opening_half

    validate_section_cavity_geometry(
        tile_section,
        slot_base_height_override=base_y - anchor.bottom,
        outer_height_override=anchor.top - anchor.bottom,
        outer_width_override=anchor.right - anchor.left,
    )

    arc_base = sqrt(radius**2 - half_slot**2)
    upper_center = Point(center_x, top_y - arc_base)
    upper_left_relief = Point(left_x, top_y)
    upper_right_relief = Point(right_x, top_y)
    upper_left_intersection = _select_circle_intersection(
        upper_center, radius, upper_left_relief, relief_radius, "right"
    )
    upper_right_intersection = _select_circle_intersection(
        upper_center, radius, upper_right_relief, relief_radius, "left"
    )
    center_left_relief = _bread_center_opening_relief_center(
        upper_center,
        radius,
        opening_left_x,
        center_transition_radius,
        side="left",
    )
    center_right_relief = _bread_center_opening_relief_center(
        upper_center,
        radius,
        opening_right_x,
        center_transition_radius,
        side="right",
    )
    center_left_arc_tangent = _external_circle_tangent_point(
        upper_center, radius, center_left_relief, center_transition_radius
    )
    center_right_arc_tangent = _external_circle_tangent_point(
        upper_center, radius, center_right_relief, center_transition_radius
    )
    center_left_vertical_tangent = Point(opening_left_x, center_left_relief.y)
    center_right_vertical_tangent = Point(opening_right_x, center_right_relief.y)

    _add_line(
        modelspace,
        center_left_vertical_tangent.as_tuple(),
        (opening_left_x, anchor.top),
        "PARAM_SLOT",
    )
    _add_line(
        modelspace,
        center_right_vertical_tangent.as_tuple(),
        (opening_right_x, anchor.top),
        "PARAM_SLOT",
    )
    _add_line(
        modelspace,
        (left_x, base_y + relief_radius),
        (left_x, top_y - relief_radius),
        "PARAM_SLOT",
    )
    _add_line(
        modelspace,
        (right_x, base_y + relief_radius),
        (right_x, top_y - relief_radius),
        "PARAM_SLOT",
    )
    _add_line(
        modelspace,
        (left_x + relief_radius, base_y),
        (right_x - relief_radius, base_y),
        "PARAM_SLOT",
    )

    # All four 4-R reliefs retain the outer complement arc.  The endpoints
    # stay unchanged, so dimensions and tangent continuity remain valid.
    _add_outer_relief_arc(
        modelspace,
        Point(left_x, base_y),
        relief_radius,
        Point(left_x + relief_radius, base_y),
        Point(left_x, base_y + relief_radius),
    )
    _add_outer_relief_arc(
        modelspace,
        Point(right_x, base_y),
        relief_radius,
        Point(right_x, base_y + relief_radius),
        Point(right_x - relief_radius, base_y),
    )
    _add_outer_relief_arc(
        modelspace,
        upper_left_relief,
        relief_radius,
        Point(left_x, top_y - relief_radius),
        upper_left_intersection,
    )
    _add_outer_relief_arc(
        modelspace,
        upper_right_relief,
        relief_radius,
        upper_right_intersection,
        Point(right_x, top_y - relief_radius),
    )
    _add_relief_arc(
        modelspace,
        center_left_relief,
        center_transition_radius,
        center_left_arc_tangent,
        center_left_vertical_tangent,
    )
    _add_relief_arc(
        modelspace,
        center_right_relief,
        center_transition_radius,
        center_right_vertical_tangent,
        center_right_arc_tangent,
    )
    _add_arc_by_points(
        modelspace,
        upper_center,
        radius,
        center_left_arc_tangent,
        upper_left_intersection,
        clockwise=False,
        layer="PARAM_SLOT",
    )
    _add_arc_by_points(
        modelspace,
        upper_center,
        radius,
        upper_right_intersection,
        center_right_arc_tangent,
        clockwise=False,
        layer="PARAM_SLOT",
    )

    return SlotDimensionGeometry(
        left_x=left_x,
        right_x=right_x,
        base_y=base_y,
        top_y=top_y,
        opening_left_x=opening_left_x,
        opening_right_x=opening_right_x,
        center_x=center_x,
        outer_left=anchor.left,
        outer_right=anchor.right,
        outer_bottom=anchor.bottom,
        outer_top=anchor.top,
        upper_radius_center=upper_center.as_tuple(),
        lower_radius_center=(center_x, base_y),
        relief_radius=relief_radius,
        center_transition_radius=center_transition_radius,
        center_transition_left_center=center_left_relief.as_tuple(),
        center_transition_right_center=center_right_relief.as_tuple(),
    )


def _add_down_up_bread_slot_entities(
    modelspace,
    tile_section: TileSection,
    anchor: TemplateAnchor,
) -> SlotDimensionGeometry:
    """Build the upper-facing R topology used by the block-to-bread process.

    The geometric primitive is shared with an upper-facing block-to-tile
    section.  Keeping this process-specific entry point makes that shared
    dependency explicit; the block-to-tile dispatch and topology audit guard
    against accidentally treating it as a bread-only rule.
    """
    return _add_upper_facing_flat_arc_slot_entities(modelspace, tile_section, anchor)


def _update_down_up_flat_arc_template_dimensions(
    doc,
    modelspace,
    tile_section: TileSection,
    geometry: SlotDimensionGeometry,
    anchor: TemplateAnchor,
) -> None:
    dimensions = list(modelspace.query("DIMENSION"))
    for dimension in dimensions:
        dimension.dxf.layer = DIMENSION_LAYER

    index = index_section_dimensions(
        dimensions,
        frame_from_anchor(anchor),
    )
    include_slot_base = not (
        tile_section.process_type == "block_to_tile"
        and tile_section.arc_side == "lower"
    )
    want_two_r_form = tile_section.process_type == "tile"
    specs = flat_arc_section_specs(
        tile_section,
        geometry,
        index,
        include_slot_base=include_slot_base,
        r_form_slots=2 if want_two_r_form else 1,
    )
    emit_section_dimensions(
        doc,
        modelspace,
        index,
        specs,
        geometry,
        _apply_flat_arc_section_spec,
        drop_roles=() if include_slot_base else (SECTION_SLOT_BASE_HEIGHT,),
    )
    if want_two_r_form and len(index.entities(SECTION_R_FORM)) < 2:
        _add_second_down_up_flat_arc_r_dimension(
            doc,
            modelspace,
            tile_section.forming_spec.R_form,
            geometry,
        )


def _apply_flat_arc_section_spec(doc, dimension, spec, geometry) -> None:
    role = spec.role
    if role == SECTION_SLOT_WIDTH:
        _update_block_slot_width_dimension(doc, dimension, spec.text, geometry)
    elif role == SECTION_GUIDE_THICKNESS:
        _update_block_thickness_dimension(doc, dimension, spec.text, geometry)
    elif role == SECTION_CENTER_OPENING:
        _update_down_up_flat_arc_opening_dimension(doc, dimension, geometry)
    elif role == SECTION_RELIEF_DIAMETER:
        _update_flat_arc_relief_diameter_dimension(doc, dimension, geometry)
    elif role == SECTION_RELIEF_RADIUS:
        _update_block_relief_radius_dimension(doc, dimension, geometry)
    elif role == SECTION_SLOT_BASE_HEIGHT:
        _update_section_slot_base_dimension([dimension], geometry)
    elif role == SECTION_TOP_GAP:
        _update_block_top_gap_dimension(doc, dimension, geometry)
    elif role == SECTION_R_FORM:
        _update_down_up_flat_arc_r_dimension(
            doc,
            dimension,
            spec.measurement,
            geometry,
            upper_arc=spec.variant == "upper",
        )
    else:
        raise DimensionSpecError(f"Unsupported flat-arc section role: {role!r}")


def _find_down_up_flat_arc_opening_dimension(dimensions, geometry: SlotDimensionGeometry):
    for dimension in dimensions:
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        if abs(p2.y - p3.y) > 0.001:
            continue
        if abs(p2.y - geometry.outer_top) > 0.01:
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if 1.0 <= measurement <= 6.0:
            return dimension
    return None


def _update_down_up_flat_arc_opening_dimension(
    doc,
    dimension,
    geometry: SlotDimensionGeometry,
) -> None:
    outside_dir = detect_linear_outside_direction(doc, dimension) or "right"
    new_left = geometry.opening_left_x
    new_right = geometry.opening_right_x
    dimension.dxf.defpoint2 = (new_left, geometry.outer_top, dimension.dxf.defpoint2.z)
    dimension.dxf.defpoint3 = (new_right, geometry.outer_top, dimension.dxf.defpoint3.z)
    dimension.dxf.angle = 0.0
    label = _format_compact_decimal(geometry.center_opening)
    _set_dimension_actual_measurement(dimension, geometry.center_opening)
    rebuild_linear_dimension_block(
        doc,
        dimension,
        label=label,
        outside_direction=outside_dir,
    )
    set_dimension_role(dimension, SECTION_CENTER_OPENING)


def _slot_width_dimension_edge_xs(slot_width_dim: Any) -> tuple[float, ...]:
    """Return the historical slot-edge X coordinates of the template width dimension."""
    if slot_width_dim is None:
        return ()
    if not (
        slot_width_dim.dxf.hasattr("defpoint2")
        and slot_width_dim.dxf.hasattr("defpoint3")
    ):
        return ()
    return (
        float(slot_width_dim.dxf.defpoint2.x),
        float(slot_width_dim.dxf.defpoint3.x),
    )


def _is_vertical_linear_dimension(dimension: Any) -> bool:
    """A vertical linear dimension, including templates whose extension points are offset."""
    if dimension.dxf.hasattr("angle"):
        angle = float(dimension.dxf.angle % 180.0)
        return abs(angle - 90.0) <= 0.01
    if not (
        dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        return False
    return (
        abs(
            float(dimension.dxf.defpoint2.x)
            - float(dimension.dxf.defpoint3.x)
        )
        <= 0.001
    )


def _find_down_up_flat_arc_thickness_dimension(
    dimensions,
    geometry: SlotDimensionGeometry,
    slot_width_dim: Any = None,
):
    """Find the template's guide-thickness dimension by topology, not by a fixed offset.

    The archived thickness dimension is vertical and shares an X coordinate with
    one end of the slot-width dimension.  A fixed distance from the *new* slot
    edge fails as soon as the new slot width differs from the template's
    historical width by more than that distance, leaving a stale dimension in
    the release (for example a leftover ``2.10``).
    """
    edge_xs = _slot_width_dimension_edge_xs(slot_width_dim)
    candidates: list[tuple[float, Any]] = []
    for dimension in dimensions:
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        if not _is_vertical_linear_dimension(dimension):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if not (0.5 <= measurement <= 15.0):
            continue
        if abs(measurement - geometry.slot_base_height) <= 0.01:
            continue
        if edge_xs and any(
            abs(float(point.x) - edge_x) <= 0.001
            for point in (p2, p3)
            for edge_x in edge_xs
        ):
            return dimension
        candidates.append((abs(float(p2.x) - geometry.right_x), dimension))
    if candidates:
        return min(candidates, key=lambda item: item[0])[1]
    return None


def _find_down_up_flat_arc_r_dimension(dimensions):
    for dimension in dimensions:
        if not (dimension.dxf.hasattr("defpoint") and dimension.dxf.hasattr("defpoint4")):
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if measurement > 20.0:
            return dimension
    return None


def _remove_unbound_flat_arc_slot_base_dimension(modelspace, geometry: SlotDimensionGeometry) -> None:
    """Remove the template's 12 mm datum when a lower-facing arc replaces its point."""
    for dimension in list(modelspace.query("DIMENSION")):
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if abs(measurement - (geometry.base_y - geometry.outer_bottom)) > 0.01:
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        if (
            abs(float(p2.x) - geometry.center_x) <= 0.01
            and abs(float(p2.y) - geometry.base_y) <= 0.01
            and abs(float(p3.y) - geometry.outer_bottom) <= 0.01
        ):
            modelspace.delete_entity(dimension)


def _add_second_down_up_flat_arc_r_dimension(
    doc,
    modelspace,
    radius: float,
    geometry: SlotDimensionGeometry,
) -> None:
    """Emit the second R_form dimension for same_r_tile on single-carrier templates."""
    center = geometry.lower_radius_center
    target_xy = _snap_target_to_retained_param_arc(
        modelspace,
        center,
        radius,
        None,
    )
    if target_xy is None:
        target_dx = min(geometry.slot_width / 2.0 - geometry.relief_radius, radius * 0.95)
        target_y_offset = sqrt(max(0.0, radius * radius - target_dx * target_dx))
        target_xy = (
            geometry.center_x + target_dx,
            center[1] + target_y_offset,
        )
    angle = degrees(atan2(target_xy[1] - center[1], target_xy[0] - center[0])) % 360.0
    label = f"R{radius:.2f}"
    text_insert = (geometry.outer_right + 8.5, geometry.outer_bottom + 4.5)
    dim = modelspace.add_radius_dim(
        center=(center[0], center[1]),
        radius=radius,
        angle=angle,
        location=text_insert,
        text=label,
        dimstyle=TEMPLATE_DIMENSION_STYLE,
        override={"dimtxt": TEMPLATE_DIMENSION_TEXT_HEIGHT},
        dxfattribs={"layer": DIMENSION_LAYER},
    )
    dim.render()
    dimension = dim.dimension
    _update_down_up_flat_arc_r_dimension(
        doc,
        dimension,
        radius,
        geometry,
        upper_arc=False,
        leader_y_override=geometry.outer_bottom + 4.5,
    )
    set_dimension_role(dimension, SECTION_R_FORM)


def _snap_target_to_retained_param_arc(
    modelspace,
    center: tuple[float, float],
    radius: float,
    preferred_target: tuple[float, float] | None,
) -> tuple[float, float] | None:
    candidates = [
        arc
        for arc in modelspace.query('ARC[layer=="PARAM_SLOT"]')
        if abs(float(arc.dxf.radius) - radius) <= 0.01
        and abs(float(arc.dxf.center.x) - center[0]) <= 0.05
        and abs(float(arc.dxf.center.y) - center[1]) <= 0.05
    ]
    if not candidates:
        return None
    if preferred_target is not None:
        px, py = preferred_target
        for arc in candidates:
            c = arc.dxf.center
            r = float(arc.dxf.radius)
            if abs(((px - float(c.x)) ** 2 + (py - float(c.y)) ** 2) ** 0.5 - r) > 1e-4:
                continue
            ang = degrees(atan2(py - float(c.y), px - float(c.x))) % 360.0
            start = float(arc.dxf.start_angle) % 360.0
            sweep = (float(arc.dxf.end_angle) - start) % 360.0
            rel = (ang - start) % 360.0
            if rel <= sweep + 0.05 or rel >= 360.0 - 0.05:
                return preferred_target
    chosen = max(
        candidates,
        key=lambda arc: (float(arc.start_point.x) + float(arc.end_point.x)) / 2.0,
    )
    start = float(chosen.dxf.start_angle) % 360.0
    sweep = (float(chosen.dxf.end_angle) - start) % 360.0
    mid_rad = radians((start + sweep * 0.5) % 360.0)
    return (
        float(chosen.dxf.center.x) + float(chosen.dxf.radius) * cos(mid_rad),
        float(chosen.dxf.center.y) + float(chosen.dxf.radius) * sin(mid_rad),
    )


def _update_down_up_flat_arc_r_dimension(
    doc,
    dimension,
    radius: float,
    geometry: SlotDimensionGeometry,
    upper_arc: bool = False,
    *,
    leader_y_override: float | None = None,
) -> None:
    old_center = dimension.dxf.defpoint
    new_center = geometry.upper_radius_center if upper_arc else geometry.lower_radius_center
    target_dx = min(geometry.slot_width / 2.0 - geometry.relief_radius, radius * 0.95)
    target_y_offset = sqrt(max(0.0, radius * radius - target_dx * target_dx))
    target_points_upward = upper_arc or new_center[1] <= geometry.base_y
    default_target_xy = (
        geometry.center_x + target_dx,
        new_center[1] + (target_y_offset if target_points_upward else -target_y_offset),
    )
    snapped_xy = _snap_target_to_retained_param_arc(
        doc.modelspace(),
        new_center,
        radius,
        default_target_xy,
    )
    target_xy = default_target_xy if snapped_xy is None else snapped_xy
    target = (target_xy[0], target_xy[1], 0.0)
    leader_y = (
        leader_y_override
        if leader_y_override is not None
        else (geometry.top_y + 6.5 if upper_arc else geometry.outer_top - 4.0)
    )
    text_insert = (geometry.outer_right + 8.5, leader_y, 0.0)
    dimension.dxf.defpoint = (new_center[0], new_center[1], old_center.z)
    dimension.dxf.defpoint4 = target
    dimension.dxf.text_midpoint = text_insert
    label = f"R{radius:.2f}"
    dimension.dxf.text = label
    _set_dimension_actual_measurement(dimension, radius)
    rebuild_radial_dogleg_block(
        doc,
        dimension,
        target_text_xy=(text_insert[0], text_insert[1]),
        text_override=label,
    )


def _build_block_template_based_dxf_doc(
    block_section: BlockGuideSection,
    ezdxf,
    machine_config: MachineConfig,
    output_mode: str,
    dimension_offsets: Any = None,
) -> Any:
    del ezdxf
    doc = load_cached_template_writable(
        machine_config.section_template_path,
        strip_acdsdata=output_mode != "release",
    )
    modelspace = doc.modelspace()

    _ensure_layer(doc, "FIXED_TEMPLATE", color=7)
    _ensure_layer(doc, "PARAM_SLOT", color=PARAM_SLOT_COLOR)
    _ensure_layer(doc, SECTION_CENTER_LAYER, color=1, linetype="CENTER")
    _ensure_layer(doc, DIMENSION_LAYER, color=3)
    _ensure_layer(doc, TEXT_NOTE_LAYER, color=4)
    if output_mode == "debug":
        _ensure_layer(doc, DEBUG_CONTROL_LAYER, color=6)
        _ensure_layer(doc, DEBUG_POINTS_LAYER, color=5)
    _ensure_dimension_text_style(doc)

    anchor = _extract_block_template_anchor(modelspace)
    is_triple_down_up = machine_config.machine_id == "triple_single_down_up"
    is_dual_spec_rectangular = (
        block_section.process_type == "block_to_bread_rectangular"
    )
    use_reference_rectangular_rebuild = (
        is_triple_down_up or is_dual_spec_rectangular
    )
    slot_base_y = anchor.bottom + block_section.guide_spec.slot_base_height
    if machine_config.side_layout.block_side_mode == "fixed_top_gap":
        fixed_top_gap = machine_config.side_layout.block_fixed_top_gap
        if fixed_top_gap is None:
            raise ValueError("fixed_top_gap block side-view mode requires block_fixed_top_gap.")
        slot_base_y = anchor.top - fixed_top_gap - block_section.guide_spec.guide_thickness
    to_delete = []
    for entity in list(modelspace):
        if (
            _is_down_up_flat_arc_template_param_entity(entity, anchor)
            if use_reference_rectangular_rebuild
            else _is_block_template_param_entity(entity, anchor)
        ):
            to_delete.append(entity)
        elif entity.dxftype() == "DIMENSION":
            entity.dxf.layer = DIMENSION_LAYER
        elif _is_section_center_entity(entity):
            entity.dxf.layer = SECTION_CENTER_LAYER
            entity.dxf.color = 256
            entity.dxf.linetype = "BYLAYER"
        else:
            entity.dxf.layer = "FIXED_TEMPLATE"
    for entity in to_delete:
        modelspace.delete_entity(entity)

    slot_geometry = _add_block_slot_entities(modelspace, block_section, anchor, slot_base_y)
    _rebuild_section_top_boundary(modelspace, slot_geometry)
    if use_reference_rectangular_rebuild:
        _update_down_up_rectangular_template_dimensions(
            doc,
            modelspace,
            block_section,
            slot_geometry,
            anchor,
        )
    else:
        _update_block_template_dimensions(
            doc,
            modelspace,
            block_section,
            slot_geometry,
            anchor,
        )
    if output_mode == "debug":
        _add_debug_entities(modelspace, slot_geometry)
    add_side_view_to_dxf(
        doc,
        modelspace,
        block_section,  # type: ignore[arg-type]
        output_mode=output_mode,
        template_path=machine_config.side_template_path,
        layout=machine_config.side_layout,
        side_style=(
            "triple_single_down_up"
            if is_triple_down_up
            else _side_style_for_machine(machine_config)
        ),
        wheel_positions=machine_config.wheel_positions,
        wheel_radius=machine_config.wheel_radius,
    )
    if output_mode == "release":
        _simplify_release_layers(doc)
        assert_side_view_consistency(
            doc,
            block_section,
            machine_config=machine_config,
        )
    normalize_dimension_display_precision(doc, modelspace)
    resolve_dimension_text_overlaps(doc)
    if dimension_offsets:
        apply_custom_dimension_offsets(doc, dimension_offsets)
    normalize_dimension_display_precision(doc, modelspace)
    return doc


def _write_block_template_based_dxf(
    block_section: BlockGuideSection,
    output_path: Path,
    ezdxf,
    machine_config: MachineConfig,
    output_mode: str,
    dimension_offsets: Any = None,
) -> Path:
    doc = _build_block_template_based_dxf_doc(
        block_section,
        ezdxf,
        machine_config,
        output_mode=output_mode,
        dimension_offsets=dimension_offsets,
    )
    doc.saveas(output_path)
    return output_path


class TemplateAnchor:
    def __init__(
        self,
        left: float,
        right: float,
        bottom: float,
        top: float,
        slot_center_x: float,
        slot_base_height: float = 12.0,
    ) -> None:
        self.left = left
        self.right = right
        self.bottom = bottom
        self.top = top
        self.slot_center_x = slot_center_x
        self.slot_base_height = slot_base_height

    @property
    def slot_base_y(self) -> float:
        return self.bottom + self.slot_base_height


def _extract_block_template_anchor(modelspace) -> TemplateAnchor:
    horizontal_candidates = []
    vertical_candidates = []
    for entity in modelspace.query("LINE"):
        start = entity.dxf.start
        end = entity.dxf.end
        dx = abs(end.x - start.x)
        dy = abs(end.y - start.y)
        if _close(dy, 0.0) and 30.0 <= dx <= 40.0:
            horizontal_candidates.append(entity)
        if _close(dx, 0.0) and _close(dy, 27.0):
            vertical_candidates.append(entity)

    if not horizontal_candidates or len(vertical_candidates) < 2:
        raise ValueError("Could not identify block guide template frame in DXF.")

    bottom_line = min(horizontal_candidates, key=lambda entity: entity.dxf.start.y)
    left = min(bottom_line.dxf.start.x, bottom_line.dxf.end.x)
    right = max(bottom_line.dxf.start.x, bottom_line.dxf.end.x)
    bottom = bottom_line.dxf.start.y
    top = bottom + 27.0
    slot_center_x = (left + right) / 2.0
    return TemplateAnchor(left=left, right=right, bottom=bottom, top=top, slot_center_x=slot_center_x)


def _is_block_template_param_entity(entity, anchor: TemplateAnchor) -> bool:
    if entity.dxftype() == "DIMENSION" or _is_section_center_entity(entity):
        return False
    if entity.dxftype() == "ARC":
        center = entity.dxf.center
        return (
            anchor.left - 2.0 <= center.x <= anchor.right + 2.0
            and anchor.bottom - 50.0 <= center.y <= anchor.top + 20.0
            and entity.dxf.radius < 50.0
        )
    if entity.dxftype() == "LINE":
        start = entity.dxf.start
        end = entity.dxf.end
        if _line_is_outer_frame(start, end, anchor):
            return False
        return (
            anchor.left - 0.001 <= start.x <= anchor.right + 0.001
            and anchor.left - 0.001 <= end.x <= anchor.right + 0.001
            and anchor.bottom - 0.001 <= start.y <= anchor.top + 0.001
            and anchor.bottom - 0.001 <= end.y <= anchor.top + 0.001
        )
    return False


def _add_block_slot_entities(
    modelspace,
    block_section: BlockGuideSection,
    anchor: TemplateAnchor,
    slot_base_y: float,
) -> SlotDimensionGeometry:
    guide = block_section.guide_spec
    validate_section_cavity_geometry(
        block_section,
        slot_base_height_override=slot_base_y - anchor.bottom,
        outer_height_override=anchor.top - anchor.bottom,
        outer_width_override=anchor.right - anchor.left,
    )
    relief_radius = guide.relief.relief_size / 2.0
    center_transition_radius = CENTER_TRANSITION_RADIUS
    half_slot = guide.guide_slot_width / 2.0
    center_x = anchor.slot_center_x
    left_x = center_x - half_slot
    right_x = center_x + half_slot
    bottom_y = slot_base_y
    top_y = slot_base_y + guide.guide_thickness
    neck_width = guide.center_opening
    neck_left_x = center_x - neck_width / 2.0
    neck_right_x = center_x + neck_width / 2.0
    neck_bottom_y = top_y + center_transition_radius
    r = relief_radius

    _add_line(modelspace, (neck_left_x, anchor.top), (neck_left_x, neck_bottom_y), "PARAM_SLOT")
    _add_line(modelspace, (neck_right_x, anchor.top), (neck_right_x, neck_bottom_y), "PARAM_SLOT")
    _add_line(modelspace, (left_x + r, bottom_y), (right_x - r, bottom_y), "PARAM_SLOT")
    _add_line(modelspace, (right_x, bottom_y + r), (right_x, top_y - r), "PARAM_SLOT")
    _add_line(modelspace, (right_x - r, top_y), (neck_right_x + center_transition_radius, top_y), "PARAM_SLOT")
    _add_line(modelspace, (neck_left_x - center_transition_radius, top_y), (left_x + r, top_y), "PARAM_SLOT")
    _add_line(modelspace, (left_x, top_y - r), (left_x, bottom_y + r), "PARAM_SLOT")
    modelspace.add_arc((neck_right_x + center_transition_radius, neck_bottom_y), center_transition_radius, 180.0, 270.0, dxfattribs={"layer": "PARAM_SLOT"})
    modelspace.add_arc((neck_left_x - center_transition_radius, neck_bottom_y), center_transition_radius, 270.0, 0.0, dxfattribs={"layer": "PARAM_SLOT"})
    modelspace.add_arc((right_x, top_y), r, 270.0, 180.0, dxfattribs={"layer": "PARAM_SLOT"})
    modelspace.add_arc((right_x, bottom_y), r, 180.0, 90.0, dxfattribs={"layer": "PARAM_SLOT"})
    modelspace.add_arc((left_x, top_y), r, 0.0, 270.0, dxfattribs={"layer": "PARAM_SLOT"})
    modelspace.add_arc((left_x, bottom_y), r, 90.0, 0.0, dxfattribs={"layer": "PARAM_SLOT"})

    return SlotDimensionGeometry(
        left_x=left_x,
        right_x=right_x,
        base_y=bottom_y,
        top_y=top_y,
        opening_left_x=neck_left_x,
        opening_right_x=neck_right_x,
        center_x=center_x,
        outer_left=anchor.left,
        outer_right=anchor.right,
        outer_bottom=anchor.bottom,
        outer_top=anchor.top,
        upper_radius_center=(center_x, top_y),
        lower_radius_center=(center_x, bottom_y),
        relief_radius=relief_radius,
        center_transition_radius=center_transition_radius,
        center_transition_left_center=(
            neck_left_x - center_transition_radius,
            neck_bottom_y,
        ),
        center_transition_right_center=(
            neck_right_x + center_transition_radius,
            neck_bottom_y,
        ),
    )


def _add_block_slot_dimensions(
    modelspace,
    block_section: BlockGuideSection,
    geometry: SlotDimensionGeometry,
    include_debug: bool,
) -> None:
    guide = block_section.guide_spec
    add_linear_dimension_with_text(
        modelspace,
        (geometry.left_x, geometry.base_y),
        (geometry.right_x, geometry.base_y),
        (geometry.left_x, geometry.base_y - 13.2),
        (geometry.right_x, geometry.base_y - 13.2),
        guide.slot_width_dimension_text,
        (geometry.center_x - 2.4, geometry.base_y - 15.2),
        angle=0.0,
        include_fallback=include_debug,
        include_native=True,
    )
    add_linear_dimension_with_text(
        modelspace,
        (geometry.right_x, geometry.base_y),
        (geometry.right_x, geometry.top_y),
        (geometry.right_x + 12.0, geometry.base_y),
        (geometry.right_x + 12.0, geometry.top_y),
        f"{guide.guide_thickness:.2f}",
        (geometry.right_x + 13.6, (geometry.base_y + geometry.top_y) / 2.0 - 0.35),
        angle=90.0,
        text_rotation=90.0,
        include_fallback=include_debug,
        include_native=True,
    )
    _add_block_fixed_relief_dimensions(modelspace, block_section, geometry, include_debug=include_debug)


def _add_block_fixed_relief_dimensions(
    modelspace,
    block_section: BlockGuideSection,
    geometry: SlotDimensionGeometry,
    include_debug: bool,
) -> None:
    relief_radius = geometry.relief_radius
    relief_size = relief_radius * 2.0
    upper_left_center = (geometry.left_x + relief_radius, geometry.top_y - relief_radius)
    add_radius_dimension_with_text(
        modelspace,
        (upper_left_center[0] - relief_radius * 0.6, upper_left_center[1] + relief_radius * 0.6),
        (upper_left_center[0] - 2.0, upper_left_center[1] + 1.8),
        "2-<>",
        (upper_left_center[0] - 3.8, upper_left_center[1] + 2.0),
        center=upper_left_center,
        radius=relief_radius,
        angle=135.0,
        include_fallback=include_debug,
        include_native=True,
    )


def _update_block_template_dimensions(
    doc,
    modelspace,
    block_section: BlockGuideSection,
    geometry: SlotDimensionGeometry,
    anchor: TemplateAnchor,
) -> None:
    dimensions = list(modelspace.query("DIMENSION"))
    for dimension in dimensions:
        dimension.dxf.layer = DIMENSION_LAYER
    index = index_section_dimensions(
        dimensions,
        frame_from_anchor(anchor),
    )
    specs = block_section_specs(block_section, geometry, index)
    emit_section_dimensions(
        doc,
        modelspace,
        index,
        specs,
        geometry,
        _apply_block_section_spec,
    )


def _apply_block_section_spec(doc, dimension, spec, geometry) -> None:
    role = spec.role
    if role == SECTION_SLOT_WIDTH:
        _update_block_slot_width_dimension(doc, dimension, spec.text, geometry)
    elif role == SECTION_GUIDE_THICKNESS:
        _update_block_thickness_dimension(doc, dimension, spec.text, geometry)
    elif role == SECTION_CENTER_OPENING:
        _update_down_up_flat_arc_opening_dimension(doc, dimension, geometry)
    elif role == SECTION_RELIEF_DIAMETER:
        _update_flat_arc_relief_diameter_dimension(doc, dimension, geometry)
    elif role == SECTION_RELIEF_RADIUS:
        _update_block_relief_radius_dimension(doc, dimension, geometry)
    elif role == SECTION_SLOT_BASE_HEIGHT:
        _update_section_slot_base_dimension([dimension], geometry)
    elif role == SECTION_TOP_GAP:
        _update_block_top_gap_dimension(doc, dimension, geometry)
    else:
        raise DimensionSpecError(f"Unsupported block section role: {role!r}")


def _update_down_up_rectangular_template_dimensions(
    doc,
    modelspace,
    block_section: BlockGuideSection,
    geometry: SlotDimensionGeometry,
    anchor: TemplateAnchor,
) -> None:
    """Rebind the archived down/up dimensions to a rectangular groove."""
    dimensions = list(modelspace.query("DIMENSION"))
    for dimension in dimensions:
        dimension.dxf.layer = DIMENSION_LAYER
    index = index_section_dimensions(
        dimensions,
        frame_from_anchor(anchor),
    )
    specs = block_section_specs(block_section, geometry, index)
    emit_section_dimensions(
        doc,
        modelspace,
        index,
        specs,
        geometry,
        _apply_block_section_spec,
        drop_roles=(SECTION_R_FORM,),
    )


def _update_section_slot_base_dimension(dimensions, geometry: SlotDimensionGeometry) -> None:
    """Find the section's bottom-to-floor datum even when template text is empty."""
    for dimension in dimensions:
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        p2, p3 = dimension.dxf.defpoint2, dimension.dxf.defpoint3
        lower, upper = sorted((p2, p3), key=lambda point: point.y)
        if not (
            abs(lower.y - geometry.outer_bottom) <= 0.001
            and geometry.outer_bottom + 0.001 < upper.y < geometry.outer_top - 0.001
            and all(
                geometry.outer_left - 0.001 <= point.x <= geometry.outer_right + 0.001
                for point in (p2, p3)
            )
            and abs(float(dimension.get_measurement()) - (upper.y - lower.y)) <= 0.001
        ):
            continue
        # Retain an existing outer-frame projection datum. A template point
        # inside the section must follow the actual floor/relief tangent.
        floor_x = geometry.right_x - geometry.relief_radius
        for outer_x in (geometry.outer_left, geometry.outer_right):
            if abs(upper.x - outer_x) <= 0.001:
                floor_x = outer_x
        floor_point = (floor_x, geometry.base_y, upper.z)
        bottom_point = (geometry.outer_right, geometry.outer_bottom, lower.z)
        dimension.dxf.defpoint2 = bottom_point
        dimension.dxf.defpoint3 = floor_point
        _set_dimension_actual_measurement(dimension, geometry.slot_base_height)
        dimension.dxf.text = _format_compact_decimal(geometry.slot_base_height)
        render_linear_dimension(dimension)


def _dimension_near_geometry(
    dimension,
    geometry: SlotDimensionGeometry,
) -> bool:
    points = []
    for name in ("defpoint", "defpoint4", "text_midpoint"):
        if dimension.dxf.hasattr(name):
            point = dimension.dxf.get(name)
            points.append((float(point.x), float(point.y)))
    return any(
        geometry.outer_left - 30.0 <= x <= geometry.outer_right + 30.0
        and geometry.outer_bottom - 130.0 <= y <= geometry.outer_top + 40.0
        for x, y in points
    )


def _find_rectangular_thickness_dimension(
    dimensions,
    geometry: SlotDimensionGeometry,
    slot_width_dim: Any = None,
):
    edge_xs = _slot_width_dimension_edge_xs(slot_width_dim)
    candidates = []
    for dimension in dimensions:
        if not (
            dimension.dxf.hasattr("defpoint2")
            and dimension.dxf.hasattr("defpoint3")
        ):
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if not (0.5 <= measurement <= 5.0):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        if not _is_vertical_linear_dimension(dimension):
            continue
        if abs(measurement - geometry.slot_base_height) <= 0.01:
            continue
        if edge_xs and any(
            abs(float(point.x) - edge_x) <= 0.001
            for point in (p2, p3)
            for edge_x in edge_xs
        ):
            return dimension
        points = (p2, p3)
        distance = min(
            hypot(
                float(point.x) - geometry.right_x,
                float(point.y) - geometry.base_y,
            )
            for point in points
        )
        candidates.append((distance, dimension))
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[0])[1]


def _find_block_slot_width_dimension(dimensions, geometry: SlotDimensionGeometry):
    for dimension in dimensions:
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        if abs(p2.y - p3.y) > 0.001:
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if not (4.0 <= measurement <= 20.0):
            continue
        text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
        if "\\S+0" in text or "±" in text:
            return dimension
        if abs(p2.y - geometry.base_y) <= 1.0 and abs(measurement - geometry.slot_width) <= 5.0:
            return dimension
    return None


def _find_block_thickness_dimension(dimensions, geometry: SlotDimensionGeometry):
    """Find the slot thickness dimension by topology, not by a fixed 5 mm window.

    Several template dimensions are vertical and small (the guide thickness, a
    fixed outer step).  The round slot thickness dimension shares its upper
    extension point with the actual slot top; selecting by distance to the new
    slot edge changes the winner with the slot width and leaves the losing
    dimension stale in the release.
    """
    candidates: list[tuple[float, float, float, float, Any]] = []
    center_x = (geometry.left_x + geometry.right_x) / 2.0
    for dimension in dimensions:
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        if abs(p2.x - p3.x) > 0.001:
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if not (0.5 <= measurement <= 5.0):
            continue
        # The guide-thickness dimension spans downward from the slot top; a
        # fixed outer-step dimension also has an endpoint at the slot top but
        # extends upward from it, so compare the upper endpoint explicitly.
        top_error = abs(
            max(float(p2.y), float(p3.y)) - geometry.top_y
        )
        x = float(p2.x)
        outside_slot = not (
            geometry.left_x - 0.5 <= x <= geometry.right_x + 0.5
        )
        center_distance = abs(x - center_x)
        edge_distance = abs(x - geometry.right_x)
        candidates.append(
            (top_error, outside_slot, center_distance, edge_distance, dimension)
        )
    if not candidates:
        return None
    touching_slot_top = [
        candidate for candidate in candidates if candidate[0] <= 0.05
    ]
    inside_slot = [
        candidate for candidate in candidates if not candidate[1]
    ]
    pool = touching_slot_top or inside_slot or candidates
    return min(pool, key=lambda item: (item[1], item[2], item[3]))[4]


def _find_block_top_gap_dimension(dimensions, geometry: SlotDimensionGeometry):
    for dimension in dimensions:
        text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if not (1.0 <= measurement <= 10.0):
            continue
        if abs(p2.y - p3.y) <= 0.001:
            continue
        if text and text not in {"6.85", "5.75"}:
            continue
        touches_outer_top = abs(p2.y - geometry.outer_top) <= 0.001 or abs(p3.y - geometry.outer_top) <= 0.001
        if touches_outer_top:
            return dimension
    return None


def _find_dimension_by_text(dimensions, text: str):
    for dimension in dimensions:
        if dimension.dxf.hasattr("text") and dimension.dxf.text == text:
            return dimension
    return None


def _update_block_slot_width_dimension(
    doc,
    dimension,
    label: str,
    geometry: SlotDimensionGeometry,
    *,
    y_override: float | None = None,
    defpoint_y_override: float | None = None,
) -> None:
    outside_dir = detect_linear_outside_direction(doc, dimension) or "right"
    old_base = float(dimension.dxf.defpoint2.y)
    target_y = geometry.base_y if y_override is None else float(y_override)
    old_dp = dimension.dxf.defpoint
    if defpoint_y_override is not None:
        new_dp_y = float(defpoint_y_override)
    elif abs(float(old_dp.y) - old_base) <= 20.0:
        new_dp_y = target_y + (float(old_dp.y) - old_base)
    else:
        new_dp_y = float(old_dp.y)
    dimension.dxf.defpoint2 = (geometry.left_x, target_y, dimension.dxf.defpoint2.z)
    dimension.dxf.defpoint3 = (geometry.right_x, target_y, dimension.dxf.defpoint3.z)
    dimension.dxf.defpoint = (geometry.left_x, new_dp_y, old_dp.z)
    dimension.dxf.angle = 0.0
    _set_dimension_actual_measurement(dimension, geometry.slot_width)
    slot_text = label.replace("\u00b10.01", r"{\H0.7x;\S+0.01^ -0.01;} ")
    rebuild_linear_dimension_block(
        doc,
        dimension,
        label=label,
        block_text=slot_text,
        outside_direction=outside_dir,
    )


def _update_block_thickness_dimension(
    doc,
    dimension,
    label: str,
    geometry: SlotDimensionGeometry,
    *,
    point_1: tuple[float, float] | None = None,
    point_2: tuple[float, float] | None = None,
) -> None:
    outside_dir = detect_linear_outside_direction(doc, dimension)
    if point_1 is not None and point_2 is not None:
        p_low, p_high = sorted((point_1, point_2), key=lambda pt: pt[1])
    else:
        thickness_base_y = geometry.guide_thickness_base_y
        thickness_reference_x = geometry.guide_thickness_reference_x
        p_low = (thickness_reference_x, thickness_base_y)
        p_high = (thickness_reference_x, geometry.top_y)
    dimension.dxf.defpoint2 = (p_low[0], p_low[1], dimension.dxf.defpoint2.z)
    dimension.dxf.defpoint3 = (p_high[0], p_high[1], dimension.dxf.defpoint3.z)
    dimension.dxf.angle = 90.0
    _set_dimension_actual_measurement(dimension, geometry.guide_thickness)
    rebuild_linear_dimension_block(
        doc,
        dimension,
        label=label,
        outside_direction=outside_dir,
    )


def _block_text_anchor(doc, dimension) -> tuple[float, float] | None:
    if doc is not None and dimension.dxf.hasattr("geometry"):
        block = doc.blocks.get(dimension.dxf.geometry)
        if block is not None:
            for entity in block:
                if entity.dxftype() in {"MTEXT", "TEXT"} and entity.dxf.hasattr("insert"):
                    ins = entity.dxf.insert
                    return (float(ins.x), float(ins.y))
    if dimension.dxf.hasattr("text_midpoint"):
        tm = dimension.dxf.text_midpoint
        return (float(tm.x), float(tm.y))
    return None


def _update_block_relief_radius_dimension(doc, dimension, geometry: SlotDimensionGeometry) -> None:
    old_center = dimension.dxf.defpoint
    old_target = dimension.dxf.defpoint4
    old_text_xy = _block_text_anchor(doc, dimension)
    new_center = geometry.center_transition_right_center or (
        geometry.opening_right_x + geometry.center_transition_radius,
        geometry.top_y + geometry.center_transition_radius,
    )
    radius = geometry.center_transition_radius
    dimension.dxf.defpoint = (new_center[0], new_center[1], old_center.z)
    dimension.dxf.defpoint4 = (
        new_center[0],
        new_center[1] - radius,
        old_target.z,
    )
    dimension.dxf.text = "2-<>"
    _set_dimension_actual_measurement(dimension, radius)
    if old_text_xy is not None:
        target_text_xy = (
            new_center[0] + (old_text_xy[0] - float(old_center.x)),
            new_center[1] + (old_text_xy[1] - float(old_center.y)),
        )
    else:
        target_text_xy = (geometry.outer_right - 4.0, geometry.outer_top + 4.0)
    rebuild_radial_dogleg_block(
        doc,
        dimension,
        target_text_xy=target_text_xy,
        text_override=f"2-R{radius:.2f}",
    )


def _update_block_relief_size_dimension(
    doc,
    dimension,
    geometry: SlotDimensionGeometry,
    bind_as_diameter: bool = False,
) -> None:
    if bind_as_diameter:
        _update_flat_arc_relief_diameter_dimension(doc, dimension, geometry)
        return
    old_point = dimension.dxf.defpoint
    old_target = dimension.dxf.defpoint4
    old_text_xy = _block_text_anchor(doc, dimension)
    new_point = (geometry.left_x, geometry.top_y - geometry.relief_radius)
    dx = old_target.x - old_point.x
    dy = old_target.y - old_point.y
    dimension.dxf.defpoint = (new_point[0], new_point[1], old_point.z)
    dimension.dxf.defpoint4 = (new_point[0] + dx, new_point[1] + dy, old_target.z)
    dimension.dxf.text = "4-<>"
    _set_dimension_actual_measurement(dimension, geometry.relief_radius * 2.0)
    if old_text_xy is not None:
        target_text_xy = (
            new_point[0] + (old_text_xy[0] - float(old_point.x)),
            new_point[1] + (old_text_xy[1] - float(old_point.y)),
        )
    else:
        target_text_xy = (geometry.outer_left - 11.5, geometry.top_y + 4.5)
    rebuild_radial_dogleg_block(
        doc,
        dimension,
        target_text_xy=target_text_xy,
        text_override=f"4-\u2205{geometry.relief_radius * 2.0:.2f}",
    )


def _update_flat_arc_relief_diameter_dimension(
    doc,
    dimension,
    geometry: SlotDimensionGeometry,
) -> None:
    old_point = dimension.dxf.defpoint
    old_target = dimension.dxf.defpoint4
    new_center = (geometry.left_x, geometry.top_y)
    dx = float(old_target.x) - float(old_point.x)
    dy = float(old_target.y) - float(old_point.y)
    length = hypot(dx, dy)
    if length <= 1e-9:
        raise ValueError("Relief diameter dimension has coincident definition points.")
    ux = dx / length
    uy = dy / length
    radius = geometry.relief_radius
    dimension.dxf.defpoint = (
        new_center[0] - ux * radius,
        new_center[1] - uy * radius,
        old_point.z,
    )
    dimension.dxf.defpoint4 = (
        new_center[0] + ux * radius,
        new_center[1] + uy * radius,
        old_target.z,
    )
    dimension.dxf.text = "4-<>"
    _set_dimension_actual_measurement(dimension, radius * 2.0)
    text_insert = (geometry.outer_left - 11.5, geometry.top_y + 4.5)
    rebuild_radial_dogleg_block(
        doc,
        dimension,
        target_text_xy=text_insert,
        text_override=f"4-\u2205{radius * 2.0:.2f}",
    )


def _update_block_top_gap_dimension(doc, dimension, geometry: SlotDimensionGeometry) -> None:
    outside_dir = detect_linear_outside_direction(doc, dimension) or "up"
    top_gap = geometry.outer_top - geometry.top_y
    dp_x = float(dimension.dxf.defpoint.x)
    if dp_x < geometry.center_x:
        slot_x = geometry.left_x
        outer_top_x = geometry.outer_left if dp_x <= geometry.outer_left else geometry.left_x
    else:
        slot_x = geometry.right_x
        outer_top_x = geometry.outer_right if dp_x >= geometry.outer_right else geometry.right_x
    dimension.dxf.defpoint2 = (slot_x, geometry.top_y, dimension.dxf.defpoint2.z)
    dimension.dxf.defpoint3 = (outer_top_x, geometry.outer_top, dimension.dxf.defpoint3.z)
    dimension.dxf.angle = 90.0
    label = _format_compact_decimal(top_gap)
    _set_dimension_actual_measurement(dimension, top_gap)
    rebuild_linear_dimension_block(
        doc,
        dimension,
        label=label,
        outside_direction=outside_dir,
    )


def _set_dimension_block_text(doc, dimension, text: str) -> None:
    if not dimension.dxf.hasattr("geometry") or dimension.dxf.geometry not in doc.blocks:
        return
    for entity in doc.blocks[dimension.dxf.geometry]:
        if entity.dxftype() == "TEXT":
            entity.dxf.text = text
        elif entity.dxftype() == "MTEXT":
            entity.text = text


def _set_dimension_actual_measurement(dimension, value: float) -> None:
    dimension.dxf.actual_measurement = value


def _format_compact_decimal(value: float) -> str:
    return f"{value:.2f}"


def _extract_template_anchor(modelspace, tile_section: TileSection) -> TemplateAnchor:
    guide = tile_section.guide_spec
    width = guide.outer_width
    height = guide.outer_height
    horizontal_candidates = []
    vertical_candidates = []
    for entity in modelspace.query("LINE"):
        start = entity.dxf.start
        end = entity.dxf.end
        dx = abs(end.x - start.x)
        dy = abs(end.y - start.y)
        if _close(dy, 0.0) and _close(dx, width):
            horizontal_candidates.append(entity)
        if _close(dx, 0.0) and _close(dy, height):
            vertical_candidates.append(entity)

    if not horizontal_candidates or len(vertical_candidates) < 2:
        raise ValueError("Could not identify fixed 33 x 27 guide template frame in DXF.")

    bottom_line = min(horizontal_candidates, key=lambda entity: entity.dxf.start.y)
    left = min(bottom_line.dxf.start.x, bottom_line.dxf.end.x)
    right = max(bottom_line.dxf.start.x, bottom_line.dxf.end.x)
    bottom = bottom_line.dxf.start.y
    top = bottom + height
    slot_center_x = (left + right) / 2.0
    return TemplateAnchor(
        left=left,
        right=right,
        bottom=bottom,
        top=top,
        slot_center_x=slot_center_x,
        slot_base_height=guide.slot_base_height,
    )


def _is_template_param_entity(entity, anchor: TemplateAnchor, tile_section: TileSection) -> bool:
    if _is_section_center_entity(entity):
        return False
    if entity.dxftype() == "ARC":
        center = entity.dxf.center
        radius = entity.dxf.radius
        if _arc_is_inside_slot_work_area(center, radius, anchor):
            return True
    if entity.dxftype() == "LINE":
        start = entity.dxf.start
        end = entity.dxf.end
        if _line_is_inside_slot_work_area(start, end, anchor):
            if _line_is_outer_frame(start, end, anchor):
                return False
            if _line_is_top_fixed_segment(start, end, anchor):
                return False
            return True
    if entity.dxftype() == "DIMENSION":
        return True
    return False


def _arc_is_inside_slot_work_area(center, radius: float, anchor: TemplateAnchor) -> bool:
    min_x = anchor.left - 2.0
    max_x = anchor.right + 2.0
    min_y = anchor.bottom - 50.0
    max_y = anchor.top + 20.0
    param_radius = radius <= 5.0 or 5.0 <= radius < 80.0
    return min_x <= center.x <= max_x and min_y <= center.y <= max_y and param_radius


def _line_is_inside_slot_work_area(start, end, anchor: TemplateAnchor) -> bool:
    min_x = anchor.left - 0.001
    max_x = anchor.right + 0.001
    min_y = anchor.bottom - 0.001
    max_y = anchor.top + 0.5
    return (
        min_x <= start.x <= max_x
        and min_x <= end.x <= max_x
        and min_y <= start.y <= max_y
        and min_y <= end.y <= max_y
    )


def _line_is_outer_frame(start, end, anchor: TemplateAnchor) -> bool:
    xs = sorted((start.x, end.x))
    ys = sorted((start.y, end.y))
    return (
        (_close(start.y, end.y) and (_close(start.y, anchor.bottom) or _close(start.y, anchor.top)))
        or (_close(start.x, end.x) and (_close(start.x, anchor.left) or _close(start.x, anchor.right)))
        or (_close(xs[0], anchor.left) and _close(xs[1], anchor.right))
        or (_close(ys[0], anchor.bottom) and _close(ys[1], anchor.top))
    )


def _line_is_top_fixed_segment(start, end, anchor: TemplateAnchor) -> bool:
    return _close(start.y, anchor.top) and _close(end.y, anchor.top)


def _is_section_center_entity(entity) -> bool:
    if entity.dxftype() != "LINE":
        return False
    layer = entity.dxf.layer
    linetype = getattr(entity.dxf, "linetype", "")
    return "中心" in layer or layer.upper() in {"CENTER", "CENTERLINE"} or linetype.upper() == "CENTER"


def _add_fixed_template_entities(modelspace, tile_section: TileSection) -> None:
    guide = tile_section.guide_spec
    half_outer = guide.outer_width / 2.0
    base_y = guide.slot_base_height

    _add_line(modelspace, (-half_outer, 0.0), (half_outer, 0.0), "FIXED_TEMPLATE")
    _add_line(modelspace, (half_outer, 0.0), (half_outer, guide.outer_height), "FIXED_TEMPLATE")
    _add_line(modelspace, (half_outer, guide.outer_height), (-half_outer, guide.outer_height), "FIXED_TEMPLATE")
    _add_line(modelspace, (-half_outer, guide.outer_height), (-half_outer, 0.0), "FIXED_TEMPLATE")
    _add_line(modelspace, (-half_outer, base_y), (half_outer, base_y), "FIXED_TEMPLATE")
    _add_line(
        modelspace,
        (guide.slot_center_offset, 0.0),
        (guide.slot_center_offset, guide.outer_height),
        SECTION_CENTER_LAYER,
    )
    _add_line(
        modelspace,
        (-half_outer, guide.outer_height / 2.0),
        (half_outer, guide.outer_height / 2.0),
        SECTION_CENTER_LAYER,
    )


def _add_param_slot_entities(
    modelspace,
    tile_section: TileSection,
    anchor: TemplateAnchor | None = None,
) -> SlotDimensionGeometry:
    guide = tile_section.guide_spec
    R_form = tile_section.forming_spec.R_form
    relief_radius = guide.relief.relief_size / 2.0
    center_transition_radius = CENTER_TRANSITION_RADIUS
    half_slot = guide.guide_slot_width / 2.0
    base_y = guide.slot_base_height if anchor is None else anchor.slot_base_y
    outer_bottom = 0.0 if anchor is None else anchor.bottom
    outer_top = guide.outer_height if anchor is None else anchor.top
    validate_section_cavity_geometry(
        tile_section,
        slot_base_height_override=base_y - outer_bottom,
        outer_height_override=outer_top - outer_bottom,
        outer_width_override=(
            None if anchor is None else anchor.right - anchor.left
        ),
    )
    top_y = base_y + guide.guide_thickness
    x_center = guide.slot_center_offset if anchor is None else anchor.slot_center_x
    opening_half = guide.center_opening / 2.0
    base = sqrt(R_form**2 - half_slot**2)
    lower_center = Point(x_center, base_y - base)
    upper_center = Point(x_center, top_y - base)
    lower_left_relief = Point(x_center - half_slot, base_y)
    lower_right_relief = Point(x_center + half_slot, base_y)
    upper_left_relief = Point(x_center - half_slot, top_y)
    upper_right_relief = Point(x_center + half_slot, top_y)

    lower_left_intersection = _select_circle_intersection(lower_center, R_form, lower_left_relief, relief_radius, "right")
    lower_right_intersection = _select_circle_intersection(lower_center, R_form, lower_right_relief, relief_radius, "left")
    upper_left_intersection = _select_circle_intersection(upper_center, R_form, upper_left_relief, relief_radius, "right")
    upper_right_intersection = _select_circle_intersection(upper_center, R_form, upper_right_relief, relief_radius, "left")
    opening_left_x = x_center - opening_half
    opening_right_x = x_center + opening_half
    center_left_relief = _bread_center_opening_relief_center(
        upper_center,
        R_form,
        opening_left_x,
        center_transition_radius,
        side="left",
    )
    center_right_relief = _bread_center_opening_relief_center(
        upper_center,
        R_form,
        opening_right_x,
        center_transition_radius,
        side="right",
    )
    center_left_arc_tangent = _external_circle_tangent_point(
        upper_center,
        R_form,
        center_left_relief,
        center_transition_radius,
    )
    center_right_arc_tangent = _external_circle_tangent_point(
        upper_center,
        R_form,
        center_right_relief,
        center_transition_radius,
    )
    center_left_vertical_tangent = Point(opening_left_x, center_left_relief.y)
    center_right_vertical_tangent = Point(opening_right_x, center_right_relief.y)

    _add_arc_by_points(modelspace, lower_center, R_form, lower_right_intersection, lower_left_intersection, clockwise=False, layer="PARAM_SLOT")
    _add_arc_by_points(modelspace, upper_center, R_form, center_left_arc_tangent, upper_left_intersection, clockwise=False, layer="PARAM_SLOT")
    _add_arc_by_points(modelspace, upper_center, R_form, upper_right_intersection, center_right_arc_tangent, clockwise=False, layer="PARAM_SLOT")

    _add_relief_arc(modelspace, upper_left_relief, relief_radius, upper_left_intersection, Point(upper_left_relief.x, upper_left_relief.y - relief_radius))
    _add_relief_arc(modelspace, lower_left_relief, relief_radius, Point(lower_left_relief.x, lower_left_relief.y + relief_radius), lower_left_intersection)
    _add_relief_arc(modelspace, lower_right_relief, relief_radius, lower_right_intersection, Point(lower_right_relief.x, lower_right_relief.y + relief_radius))
    _add_relief_arc(modelspace, upper_right_relief, relief_radius, Point(upper_right_relief.x, upper_right_relief.y - relief_radius), upper_right_intersection)
    _add_relief_arc(
        modelspace,
        center_left_relief,
        center_transition_radius,
        center_left_arc_tangent,
        center_left_vertical_tangent,
    )
    _add_relief_arc(
        modelspace,
        center_right_relief,
        center_transition_radius,
        center_right_vertical_tangent,
        center_right_arc_tangent,
    )

    _add_line(modelspace, (lower_left_relief.x, lower_left_relief.y + relief_radius), (upper_left_relief.x, upper_left_relief.y - relief_radius), "PARAM_SLOT")
    _add_line(modelspace, (lower_right_relief.x, lower_right_relief.y + relief_radius), (upper_right_relief.x, upper_right_relief.y - relief_radius), "PARAM_SLOT")
    if anchor is not None:
        _add_top_opening_connector_lines(
            modelspace,
            center_left_vertical_tangent,
            center_right_vertical_tangent,
            anchor,
        )
    return SlotDimensionGeometry(
        left_x=lower_left_relief.x,
        right_x=lower_right_relief.x,
        base_y=base_y,
        top_y=top_y,
        opening_left_x=opening_left_x,
        opening_right_x=opening_right_x,
        center_x=x_center,
        outer_left=(-tile_section.guide_spec.outer_width / 2.0 if anchor is None else anchor.left),
        outer_right=(tile_section.guide_spec.outer_width / 2.0 if anchor is None else anchor.right),
        outer_bottom=(0.0 if anchor is None else anchor.bottom),
        outer_top=(tile_section.guide_spec.outer_height if anchor is None else anchor.top),
        upper_radius_center=upper_center.as_tuple(),
        lower_radius_center=lower_center.as_tuple(),
        relief_radius=relief_radius,
        center_transition_radius=center_transition_radius,
        center_transition_left_center=center_left_relief.as_tuple(),
        center_transition_right_center=center_right_relief.as_tuple(),
    )


def _add_top_opening_connector_lines(modelspace, opening_left: Point, opening_right: Point, anchor: TemplateAnchor) -> None:
    _add_line(modelspace, opening_left.as_tuple(), (opening_left.x, anchor.top), "PARAM_SLOT")
    _add_line(modelspace, opening_right.as_tuple(), (opening_right.x, anchor.top), "PARAM_SLOT")


def _rebuild_section_top_boundary(
    modelspace: Any,
    geometry: SlotDimensionGeometry,
) -> None:
    """Join the fixed guide top to the final cavity mouth without stale gaps."""
    for entity in list(modelspace.query("LINE")):
        if entity.dxf.layer != "FIXED_TEMPLATE":
            continue
        start = entity.dxf.start
        end = entity.dxf.end
        if not (
            _close(start.y, geometry.outer_top)
            and _close(end.y, geometry.outer_top)
        ):
            continue
        min_x = min(float(start.x), float(end.x))
        max_x = max(float(start.x), float(end.x))
        if (
            min_x >= geometry.outer_left - 0.001
            and max_x <= geometry.outer_right + 0.001
        ):
            modelspace.delete_entity(entity)

    _add_line(
        modelspace,
        (geometry.outer_left, geometry.outer_top),
        (geometry.opening_left_x, geometry.outer_top),
        "FIXED_TEMPLATE",
    )
    _add_line(
        modelspace,
        (geometry.opening_right_x, geometry.outer_top),
        (geometry.outer_right, geometry.outer_top),
        "FIXED_TEMPLATE",
    )


def _add_reference_profile_entities(modelspace, tile_section: TileSection, anchor: TemplateAnchor | None = None) -> None:
    guide = tile_section.guide_spec
    dx = guide.slot_center_offset if anchor is None else anchor.slot_center_x
    dy = guide.slot_base_height if anchor is None else anchor.slot_base_y
    _add_profile_entities(modelspace, tile_section.forming_profile, "REFERENCE_PROFILE", dx=dx, dy=dy)


def _add_debug_entities(modelspace, geometry: SlotDimensionGeometry) -> None:
    lower_center = geometry.lower_radius_center
    upper_center = geometry.upper_radius_center
    slot_points = (
        (geometry.left_x, geometry.base_y),
        (geometry.right_x, geometry.base_y),
        (geometry.left_x, geometry.top_y),
        (geometry.right_x, geometry.top_y),
        (geometry.opening_left_x, geometry.outer_top),
        (geometry.opening_right_x, geometry.outer_top),
        lower_center,
        upper_center,
    )
    for point in slot_points:
        modelspace.add_point(point, dxfattribs={"layer": DEBUG_POINTS_LAYER})

    _add_line(modelspace, lower_center, upper_center, DEBUG_CONTROL_LAYER)
    _add_line(modelspace, lower_center, (geometry.left_x, geometry.base_y), DEBUG_CONTROL_LAYER)
    _add_line(modelspace, lower_center, (geometry.right_x, geometry.base_y), DEBUG_CONTROL_LAYER)
    _add_line(modelspace, upper_center, (geometry.left_x, geometry.top_y), DEBUG_CONTROL_LAYER)
    _add_line(modelspace, upper_center, (geometry.right_x, geometry.top_y), DEBUG_CONTROL_LAYER)


def _add_param_dimension_entities(
    modelspace,
    tile_section: TileSection,
    anchor: TemplateAnchor | None = None,
    slot_geometry: SlotDimensionGeometry | None = None,
    include_fallback: bool = True,
    include_native: bool = True,
) -> None:
    if slot_geometry is None:
        raise ValueError("slot_geometry is required for dimension generation.")
    add_slot_width_dimension(
        modelspace,
        tile_section,
        slot_geometry,
        include_fallback=include_fallback,
        include_native=include_native,
    )
    add_guide_thickness_dimension(
        modelspace,
        tile_section,
        slot_geometry,
        include_fallback=include_fallback,
        include_native=include_native,
    )
    add_r_form_dimension(
        modelspace,
        tile_section,
        slot_geometry,
        include_fallback=include_fallback,
        include_native=include_native,
    )
    add_relief_dimension(
        modelspace,
        tile_section,
        slot_geometry,
        include_fallback=include_fallback,
        include_native=include_native,
    )
    add_center_offset_dimension(
        modelspace,
        tile_section,
        slot_geometry,
        include_fallback=include_fallback,
        include_native=include_native,
    )
    add_fixed_template_dimensions(
        modelspace,
        tile_section,
        slot_geometry,
        include_fallback=include_fallback,
        include_native=include_native,
    )


def _add_profile_entities(modelspace, profile: SectionProfile, layer: str, dx: float = 0.0, dy: float = 0.0) -> None:
    for segment in profile.segments:
        if isinstance(segment, LineSegment):
            modelspace.add_line(
                _offset_tuple(segment.start, dx, dy),
                _offset_tuple(segment.end, dx, dy),
                dxfattribs={"layer": layer},
            )
        elif isinstance(segment, ArcSegment):
            start_angle, end_angle = _dxf_arc_angles(segment)
            modelspace.add_arc(
                center=_offset_tuple(segment.center, dx, dy),
                radius=segment.radius,
                start_angle=start_angle,
                end_angle=end_angle,
                dxfattribs={"layer": layer},
            )


def _add_arc_by_points(
    modelspace,
    center: Point,
    radius: float,
    start: Point,
    end: Point,
    clockwise: bool,
    layer: str,
) -> None:
    arc = ArcSegment("slot_arc", start=start, end=end, center=center, radius=radius, clockwise=clockwise)
    start_angle, end_angle = _dxf_arc_angles(arc)
    modelspace.add_arc(
        center=center.as_tuple(),
        radius=radius,
        start_angle=start_angle,
        end_angle=end_angle,
        dxfattribs={"layer": layer},
    )


def _add_relief_arc(modelspace, center: Point, radius: float, start: Point, end: Point) -> None:
    modelspace.add_arc(
        center=center.as_tuple(),
        radius=radius,
        start_angle=_angle_deg(center, start),
        end_angle=_angle_deg(center, end),
        dxfattribs={"layer": "PARAM_SLOT"},
    )


def _add_outer_relief_arc(
    modelspace,
    center: Point,
    radius: float,
    inner_start: Point,
    inner_end: Point,
) -> None:
    """Emit the complement of the inner relief arc.

    DXF ARC entities are always counter-clockwise.  Reversing the two tangent
    points preserves their geometry while selecting the outer segment, which
    prevents a 4-R relief from cutting back through the product cavity.
    """
    _add_relief_arc(modelspace, center, radius, inner_end, inner_start)


def _add_line(modelspace, start: tuple[float, float], end: tuple[float, float], layer: str) -> None:
    modelspace.add_line(start, end, dxfattribs={"layer": layer})


def _add_text(modelspace, text: str, insert: tuple[float, float], layer: str, height: float = 1.0) -> None:
    modelspace.add_text(text, dxfattribs={"layer": layer, "height": height, "insert": insert})


def _offset_tuple(point: Point, dx: float, dy: float) -> tuple[float, float]:
    return (point.x + dx, point.y + dy)


def _dxf_arc_angles(segment: ArcSegment) -> tuple[float, float]:
    if segment.clockwise:
        return (segment.end_angle_deg, segment.start_angle_deg)
    return (segment.start_angle_deg, segment.end_angle_deg)


def _point_on_upper_slot_arc(center: Point, radius: float, x: float) -> Point:
    return Point(x, center.y + sqrt(radius**2 - (x - center.x) ** 2))


def _bread_center_opening_relief_center(
    upper_center: Point,
    radius: float,
    opening_x: float,
    relief_radius: float,
    side: str,
) -> Point:
    center_x = (
        opening_x - relief_radius
        if side == "left"
        else opening_x + relief_radius
    )
    dx = center_x - upper_center.x
    center_y = upper_center.y + sqrt((radius + relief_radius) ** 2 - dx**2)
    return Point(center_x, center_y)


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
    if distance == 0:
        raise ValueError("Cannot intersect concentric circles.")
    a = (radius_a**2 - radius_b**2 + distance**2) / (2 * distance)
    h_sq = radius_a**2 - a**2
    if h_sq < -1e-9:
        raise ValueError("Slot relief circle does not intersect R_form arc.")
    h = sqrt(max(0.0, h_sq))
    x2 = center_a.x + a * dx / distance
    y2 = center_a.y + a * dy / distance
    rx = -dy / distance
    ry = dx / distance
    candidates = (
        Point(x2 + h * rx, y2 + h * ry),
        Point(x2 - h * rx, y2 - h * ry),
    )
    if side == "left":
        return min(candidates, key=lambda point: point.x)
    if side == "right":
        return max(candidates, key=lambda point: point.x)
    raise ValueError(f"Unknown intersection side: {side}")


def _angle_deg(center: Point, point: Point) -> float:
    return degrees(atan2(point.y - center.y, point.x - center.x)) % 360.0


def _ensure_layer(doc, name: str, color: int, linetype: str = "Continuous") -> None:
    _ensure_linetype(doc, linetype)
    if name not in doc.layers:
        doc.layers.add(name, color=color, linetype=linetype)
    else:
        layer = doc.layers.get(name)
        layer.dxf.color = color
        layer.dxf.linetype = linetype


def _ensure_linetype(doc, name: str) -> None:
    if name in doc.linetypes:
        return
    if name == "CENTER":
        doc.linetypes.add("CENTER", pattern=[2.0, 1.25, -0.25, 0.25, -0.25], description="Center ____ _ ____ _")
    elif name == "DASHED":
        doc.linetypes.add("DASHED", pattern=[0.75, 0.5, -0.25], description="Dashed __ __ __")


def _simplify_release_layers(doc) -> None:
    keep_layers = {"0", "FIXED_TEMPLATE", "PARAM_SLOT", SECTION_CENTER_LAYER, DIMENSION_LAYER}
    keep_layers.update({
        SIDE_TEMPLATE_LAYER,
        SIDE_DERIVED_LAYER,
        SIDE_DERIVED_RELEASE_LAYER,
        SIDE_CAVITY_LAYER,
        SIDE_DIMENSION_LAYER,
        SIDE_CENTER_LAYER,
    })
    _ensure_layer(doc, "FIXED_TEMPLATE", color=7)
    _ensure_layer(doc, "PARAM_SLOT", color=PARAM_SLOT_COLOR)
    _ensure_layer(doc, SECTION_CENTER_LAYER, color=1, linetype="CENTER")
    _ensure_layer(doc, DIMENSION_LAYER, color=3)

    for entity in _iter_all_entities(doc):
        layer = entity.dxf.layer
        if layer in {
            "PARAM_SLOT",
            SECTION_CENTER_LAYER,
            DIMENSION_LAYER,
            SIDE_TEMPLATE_LAYER,
            SIDE_DERIVED_LAYER,
            SIDE_DERIVED_RELEASE_LAYER,
            SIDE_CAVITY_LAYER,
            SIDE_DIMENSION_LAYER,
            SIDE_CENTER_LAYER,
        }:
            continue
        entity.dxf.layer = "FIXED_TEMPLATE"

    used_layers = {entity.dxf.layer for entity in _iter_all_entities(doc)}
    for layer in list(doc.layers):
        name = layer.dxf.name
        if name == SIDE_CAVITY_LAYER and name not in used_layers:
            doc.layers.remove(name)
            continue
        if name in keep_layers:
            continue
        if name not in used_layers:
            doc.layers.remove(name)


def _iter_all_entities(doc):
    for layout in doc.layouts:
        yield from layout
    for block in doc.blocks:
        yield from block


def _hide_layer(doc, name: str) -> None:
    if name in doc.layers:
        doc.layers.get(name).off()


def _ensure_dimension_text_style(doc) -> None:
    if DIMENSION_TEXT_STYLE not in doc.styles:
        doc.styles.add(DIMENSION_TEXT_STYLE, font="Arial.ttf")


def _assert_native_dimensions_present(modelspace, tile_section: TileSection) -> None:
    dimension_texts = [
        entity.dxf.text
        for entity in modelspace
        if entity.dxf.layer == DIMENSION_LAYER and entity.dxftype() == "DIMENSION"
    ]
    guide = tile_section.guide_spec
    r_text = f"R{tile_section.forming_spec.R_form:.2f}"
    expected = [
        guide.slot_width_dimension_text,
        f"{guide.guide_thickness:.2f}",
        f"{guide.center_opening:.2f}",
        f"{guide.outer_width:.2f}",
        f"{guide.outer_height:.2f}",
        f"{guide.slot_base_height:.2f}",
    ]
    expected_r_dimension_count = _expected_r_form_dimension_count(tile_section)
    if expected_r_dimension_count:
        expected.append(r_text)
    missing = [text for text in expected if text not in dimension_texts]
    actual_r_dimension_count = dimension_texts.count(r_text)
    if actual_r_dimension_count < expected_r_dimension_count:
        missing.append(
            f"R_form dimensions {actual_r_dimension_count}/{expected_r_dimension_count} ({r_text})"
        )
    if missing:
        raise RuntimeError("Native DIMENSION generation failed; missing: " + ", ".join(missing))


def _expected_r_form_dimension_count(tile_section: TileSection) -> int:
    """Return the R_form callout count required by the rebuilt cavity topology."""
    return sum(
        1
        for segment in tile_section.forming_profile.segments
        if isinstance(segment, ArcSegment)
        and abs(segment.radius - tile_section.forming_spec.R_form) <= 1e-9
    )


def _validate_output_mode(output_mode: str) -> None:
    if output_mode not in {"debug", "release"}:
        raise ValueError("output_mode must be 'debug' or 'release'.")


def _close(left: float, right: float, tolerance: float = 0.001) -> bool:
    return abs(left - right) <= tolerance
