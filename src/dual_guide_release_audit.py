from __future__ import annotations

import json
import re
from math import atan2, cos, degrees, hypot, radians, sin, sqrt
from pathlib import Path
from typing import Any

from .block_geometry import BlockGuideSection
from .dimension_arrow_audit import build_dimension_arrow_audit
from .dimension_layout import find_dimension_text_overlaps
from .cavity_projection import derive_cavity_projection_profile
from .dimension_roles import (
    SECTION_RELIEF_DIAMETER,
    SECTION_RELIEF_RADIUS,
    SECTION_SLOT_BASE_HEIGHT,
    get_dimension_role,
)
from .geometry import TileSection
from .global_rules import (
    DIMENSION_POINT_BINDING_TOLERANCE,
    WHEEL_CUT_IN_RATIO,
    format_dimension,
    wheel_notch_opening_limit,
)
from .machine_config import MachineConfig
from .side_view_writer import SIDE_CAVITY_LAYER, SIDE_DERIVED_RELEASE_LAYER


POINT_TOLERANCE = DIMENSION_POINT_BINDING_TOLERANCE
FORMAL_GEOMETRY_LAYERS = {
    "FIXED_TEMPLATE",
    "PARAM_SLOT",
    "SIDE_TEMPLATE",
    SIDE_CAVITY_LAYER,
    SIDE_DERIVED_RELEASE_LAYER,
    "SIDE_CENTER",
}


def write_dimension_definition_point_audit(
    dxf_path: str | Path,
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
    output_path: str | Path,
    *,
    doc: Any | None = None,
) -> dict[str, Any]:
    payload = build_dimension_definition_point_audit(
        dxf_path,
        profile,
        machine,
        doc=doc,
    )
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return payload


def build_dimension_definition_point_audit(
    dxf_path: str | Path,
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
    *,
    doc: Any | None = None,
) -> dict[str, Any]:
    if doc is None:
        import ezdxf

        doc = ezdxf.readfile(dxf_path)
    return build_dimension_definition_point_audit_from_doc(
        doc,
        profile,
        machine,
        dxf_path=str(dxf_path),
    )


def build_dimension_definition_point_audit_from_doc(
    doc: Any,
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
    *,
    dxf_path: str | Path = "",
) -> dict[str, Any]:
    modelspace = doc.modelspace()
    geometry = [
        entity
        for entity in modelspace
        if entity.dxftype() in {"LINE", "ARC", "CIRCLE"}
        and entity.dxf.layer in FORMAL_GEOMETRY_LAYERS
    ]
    slot_envelopes = _extract_slot_envelopes(geometry, profile)
    entries = []
    for dimension in modelspace.query("DIMENSION"):
        measurement = _measurement(dimension)
        display_text = _dimension_display_text(doc, dimension)
        role = _dimension_role(
            dimension,
            display_text,
            measurement,
            profile,
            machine,
        )
        if dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr(
            "defpoint3"
        ):
            point_1 = dimension.dxf.defpoint2
            point_2 = dimension.dxf.defpoint3
            nearest_1 = _nearest_geometry_point(point_1, geometry)
            nearest_2 = _nearest_geometry_point(point_2, geometry)
            point_error = max(nearest_1["distance"], nearest_2["distance"])
            expected_1 = nearest_1["point"]
            expected_2 = nearest_2["point"]
            defpoint2 = _point_payload(point_1)
            defpoint3 = _point_payload(point_2)
            binding_mode = "entity_point"
            if _narrowest_gap_virtual_datum_is_valid(
                point_1,
                point_2,
                nearest_1,
                nearest_2,
                measurement,
                role,
                profile,
            ):
                point_error = 0.0
                expected_1 = defpoint2
                expected_2 = defpoint3
                binding_mode = "narrowest_arc_apex_to_plane_envelope"
            elif _fixed_slot_base_datum_is_valid(
                point_1,
                point_2,
                nearest_1,
                nearest_2,
                measurement,
                role,
                profile,
                machine,
            ):
                # The machine's fixed slot-base height is a linear datum from the
                # guide bottom to the nominal cavity chord.  On an arc cavity the
                # nominal chord point is the apex minus the sagitta, so it can sit
                # a few tenths off the retained arc while still being the correct
                # datum for the fixed 12 mm machine dimension.
                point_error = 0.0
                expected_1 = defpoint2
                expected_2 = defpoint3
                binding_mode = "fixed_machine_slot_base_datum"
            elif point_error > POINT_TOLERANCE:
                if _rounded_slot_virtual_datum_is_valid(
                    point_1,
                    point_2,
                    nearest_1,
                    nearest_2,
                    measurement,
                    role,
                    profile,
                    slot_envelopes=slot_envelopes,
                ):
                    # Rounded reliefs remove the sharp envelope corner. The dimension
                    # remains bound to the exact intersection of the two tangent
                    # extensions that define slot width/thickness.
                    point_error = 0.0
                    expected_1 = defpoint2
                    expected_2 = defpoint3
                    binding_mode = "rounded_slot_tangent_envelope"
                elif (
                    role not in {"slot_width", "guide_thickness"}
                    and _rounded_corner_virtual_datum_is_valid(
                        nearest_1,
                        nearest_2,
                        profile,
                    )
                ):
                    point_error = 0.0
                    expected_1 = defpoint2
                    expected_2 = defpoint3
                    binding_mode = "rounded_corner_tangent_envelope"
        elif dimension.dxf.hasattr("defpoint") and dimension.dxf.hasattr(
            "defpoint4"
        ):
            center = dimension.dxf.defpoint
            target = dimension.dxf.defpoint4
            target_measurement = measurement
            is_diameter_annotation = (
                (int(dimension.dxf.dimtype) & 15) == 3
                and ("∅" in display_text or "DIA" in display_text.upper())
            )
            if is_diameter_annotation:
                endpoint_1 = center
                endpoint_2 = target
                center, _ = _diameter_center_and_endpoint(endpoint_1, endpoint_2)
                if measurement is not None:
                    target_measurement = measurement / 2.0
                matches = [
                    _nearest_radius_geometry(
                        center,
                        endpoint,
                        target_measurement,
                        geometry,
                    )
                    for endpoint in (endpoint_1, endpoint_2)
                ]
                radius_match = min(matches, key=lambda item: item["distance"])
                target = endpoint_1 if radius_match is matches[0] else endpoint_2
            else:
                preferred_layers = (
                    {"PARAM_SLOT"}
                    if role == "R_form"
                    else ({"SIDE_TEMPLATE"} if role == "wheel_radius" else None)
                )
                block_arcs = _dimension_block_arcs(doc, dimension)
                radius_match = _nearest_radius_geometry(
                    center,
                    target,
                    target_measurement,
                    geometry,
                    allowed_layers=preferred_layers,
                    block_arcs=block_arcs,
                )
            point_error = radius_match["distance"]
            expected_1 = radius_match["center"]
            expected_2 = radius_match["target"]
            defpoint2 = _point_payload(center)
            defpoint3 = _point_payload(target)
            binding_mode = str(
                radius_match.get("binding_mode") or "radius_or_diameter_entity"
            )
        else:
            point_error = float("inf")
            expected_1 = None
            expected_2 = None
            defpoint2 = None
            defpoint3 = None
            binding_mode = "unresolved"

        annotation_block_bound = None
        if (
            machine.guide_sections == 2
            and role in {"relief", "R_form"}
            and dimension.dxf.hasattr("defpoint4")
        ):
            annotation_block_bound = _dimension_block_references_point(
                doc,
                dimension,
                dimension.dxf.defpoint4,
            )
            if not annotation_block_bound:
                point_error = max(point_error, POINT_TOLERANCE + 1.0)

        entries.append(
            {
                "dimension_handle": dimension.dxf.handle,
                "dimension_role": role,
                "measurement": _round_optional(measurement),
                "display_text": display_text,
                "defpoint2": defpoint2,
                "defpoint3": defpoint3,
                "expected_geometry_point_1": expected_1,
                "expected_geometry_point_2": expected_2,
                "point_error": (
                    None
                    if point_error == float("inf")
                    else round(point_error, 6)
                ),
                "binding_mode": binding_mode,
                "annotation_block_bound": annotation_block_bound,
                "bound_to_geometry": point_error <= POINT_TOLERANCE,
            }
        )

    role_audit = _required_role_audit(entries, profile, machine)
    all_bound = bool(entries) and all(
        entry["bound_to_geometry"] for entry in entries
    )
    text_mismatches = _dimension_text_measurement_mismatches(entries)
    orphan_dimensions = _orphan_parametric_dimensions(entries, profile)
    text_overlaps = find_dimension_text_overlaps(doc)
    dimension_arrow_audit = build_dimension_arrow_audit(doc)
    return {
        "dxf_path": str(dxf_path),
        "point_tolerance": POINT_TOLERANCE,
        "dimension_count": len(entries),
        "dimensions": entries,
        "required_roles": role_audit,
        "all_dimensions_bound_to_geometry": all_bound,
        "all_required_roles_pass": all(
            item["status"] == "PASS" for item in role_audit.values()
        ),
        "text_measurement_mismatches": text_mismatches,
        "orphan_parametric_dimensions": orphan_dimensions,
        "dimension_text_overlaps": text_overlaps,
        "dimension_arrow_audit": dimension_arrow_audit,
        "release_allowed": all_bound
        and all(item["status"] == "PASS" for item in role_audit.values())
        and not text_mismatches
        and not orphan_dimensions
        and not text_overlaps
        and bool(dimension_arrow_audit["release_allowed"]),
    }


def build_release_line_type_audit(
    dxf_path: str | Path,
    *,
    doc: Any | None = None,
) -> dict[str, Any]:
    if doc is None:
        import ezdxf

        doc = ezdxf.readfile(dxf_path)
    return build_release_line_type_audit_from_doc(doc)


def build_release_line_type_audit_from_doc(doc: Any) -> dict[str, Any]:
    modelspace = doc.modelspace()
    cavity_lines = [
        entity
        for entity in modelspace.query("LINE")
        if entity.dxf.layer == SIDE_CAVITY_LAYER
    ]
    derived_release_lines = [
        entity
        for entity in modelspace.query("LINE")
        if entity.dxf.layer == SIDE_DERIVED_RELEASE_LAYER
    ]
    parametric_entities = [
        entity
        for entity in modelspace
        if entity.dxf.layer == "PARAM_SLOT"
        and entity.dxftype() in {"LINE", "ARC"}
    ]
    section_center_entities = [
        entity
        for entity in modelspace
        if entity.dxf.layer == "SECTION_CENTER"
        and entity.dxftype() in {"LINE", "ARC"}
    ]
    invalid_parametric_entities = [
        {
            "handle": entity.dxf.handle,
            "effective_color": _effective_color(doc, entity),
        }
        for entity in parametric_entities
        if _effective_color(doc, entity) != 7
    ]
    invalid_section_center_entities = [
        {
            "handle": entity.dxf.handle,
            "effective_linetype": _effective_linetype(doc, entity),
            "effective_color": _effective_color(doc, entity),
        }
        for entity in section_center_entities
        if _effective_linetype(doc, entity).upper() != "CENTER"
        or _effective_color(doc, entity) != 1
    ]
    invalid_cavity_lines = [
        {
            "handle": entity.dxf.handle,
            "linetype": entity.dxf.linetype,
            "effective_linetype": _effective_linetype(doc, entity),
            "effective_color": _effective_color(doc, entity),
        }
        for entity in cavity_lines
        if _effective_linetype(doc, entity).upper() != "DASHED"
        or _effective_color(doc, entity) != 3
    ]
    invalid_release_lines = [
        {
            "handle": entity.dxf.handle,
            "linetype": entity.dxf.linetype,
            "effective_linetype": _effective_linetype(doc, entity),
        }
        for entity in derived_release_lines
        if _effective_linetype(doc, entity).upper() != "CONTINUOUS"
    ]
    legacy_formal_lines = [
        entity.dxf.handle
        for entity in modelspace.query("LINE")
        if entity.dxf.layer == "SIDE_DERIVED"
    ]
    dashed_formal_lines = [
        {
            "handle": entity.dxf.handle,
            "layer": entity.dxf.layer,
            "linetype": _effective_linetype(doc, entity),
        }
        for entity in modelspace.query("LINE")
        if entity.dxf.layer in {SIDE_DERIVED_RELEASE_LAYER, "SIDE_TEMPLATE"}
        and _effective_linetype(doc, entity).upper() == "DASHED"
    ]
    duplicate_cavity_lines = _duplicate_line_handles(cavity_lines)
    release_allowed = (
        bool(cavity_lines)
        and not invalid_cavity_lines
        and not duplicate_cavity_lines
        and not invalid_release_lines
        and not legacy_formal_lines
        and not dashed_formal_lines
        and bool(parametric_entities)
        and not invalid_parametric_entities
        and bool(section_center_entities)
        and not invalid_section_center_entities
    )
    return {
        "release_layer": SIDE_CAVITY_LAYER,
        "release_line_count": len(cavity_lines),
        "cavity_line_count": len(cavity_lines),
        "invalid_cavity_lines": invalid_cavity_lines,
        "duplicate_cavity_lines": duplicate_cavity_lines,
        "derived_release_line_count": len(derived_release_lines),
        "invalid_release_lines": invalid_release_lines,
        "legacy_SIDE_DERIVED_lines": legacy_formal_lines,
        "dashed_formal_lines": dashed_formal_lines,
        "parametric_entity_count": len(parametric_entities),
        "invalid_parametric_entities": invalid_parametric_entities,
        "section_center_entity_count": len(section_center_entities),
        "invalid_section_center_entities": invalid_section_center_entities,
        "release_allowed": release_allowed,
    }


def _duplicate_line_handles(lines: list[Any]) -> list[list[str]]:
    handles_by_geometry: dict[
        tuple[tuple[float, float], tuple[float, float]], list[str]
    ] = {}
    for line in lines:
        start = (
            round(float(line.dxf.start.x), 6),
            round(float(line.dxf.start.y), 6),
        )
        end = (
            round(float(line.dxf.end.x), 6),
            round(float(line.dxf.end.y), 6),
        )
        key = tuple(sorted((start, end)))
        handles_by_geometry.setdefault(key, []).append(str(line.dxf.handle))
    return [
        handles
        for handles in handles_by_geometry.values()
        if len(handles) > 1
    ]


_AUDIT_ROLE_ALIASES = {
    SECTION_RELIEF_DIAMETER: "relief",
    SECTION_RELIEF_RADIUS: "relief",
}


def _dimension_is_in_side_view(dimension: Any, machine: MachineConfig) -> bool:
    if dimension.dxf.layer == "SIDE_DIMENSION":
        return True
    if machine.guide_sections == 2:
        for attr in ("defpoint4", "defpoint2", "defpoint3", "defpoint"):
            if dimension.dxf.hasattr(attr):
                point = dimension.dxf.get(attr)
                return float(point.x) >= 3310.0
    return False


def _dimension_role(
    dimension: Any,
    display_text: str,
    measurement: float | None,
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
) -> str:
    explicit_role = get_dimension_role(dimension)
    if explicit_role is not None:
        if (
            explicit_role == SECTION_SLOT_BASE_HEIGHT
            and measurement is not None
            and _close(measurement, 12.0)
            and _close(measurement, machine.section_slot_base_height)
        ):
            return "fixed_slot_base_12"
        return _AUDIT_ROLE_ALIASES.get(explicit_role, explicit_role)
    normalized = display_text.replace(" ", "")
    guide = profile.guide_spec
    r_form = profile.forming_spec.R_form if isinstance(profile, TileSection) else None
    in_side_view = _dimension_is_in_side_view(dimension, machine)
    if (
        ("±0.01" in normalized or "\\S+0.01^-0.01;" in normalized)
        and _close(measurement, guide.guide_slot_width)
    ):
        return "slot_width"
    if (
        not in_side_view
        and r_form is not None
        and dimension.dxf.hasattr("defpoint4")
        and normalized.startswith(f"R{format_dimension(r_form)}")
    ):
        return "R_form"
    if in_side_view and dimension.dxf.hasattr("defpoint4") and _close(measurement, machine.wheel_radius):
        return "wheel_radius"
    if not in_side_view and _close(measurement, guide.guide_thickness) and normalized == format_dimension(guide.guide_thickness):
        return "guide_thickness"
    if _close(measurement, _lower_wheel_crown_depth(profile, machine)):
        return "lower_wheel_crown_depth"
    if machine.machine_id == "triple_double_down_up_up" and _close(measurement, _upper_wheel_crown_depth(profile, machine)):
        return "upper_wheel_related"
    opening = min(
        _natural_opening(
            profile.process_thickness
            if isinstance(profile, TileSection)
            else profile.block_spec.thickness_mid,
            machine.wheel_radius,
        ),
        wheel_notch_opening_limit(
            profile.process_length
            if isinstance(profile, TileSection)
            else profile.block_spec.length
        ),
    )
    if _close(measurement, opening):
        return "lower_cavity_notch_opening"
    if _close(measurement, machine.guide_length):
        return "fixed_guide_length_590"
    for value in (99.0, 90.0, 180.0, 131.0):
        if _close(measurement, value):
            return f"fixed_span_{value:g}"
    if in_side_view and _close(measurement, machine.wheel_radius):
        return "wheel_radius"
    if _close(measurement, 40.0):
        return "fixed_section_width_40"
    if _close(measurement, 27.0):
        return "fixed_section_height_27"
    if _close(measurement, 12.0):
        return "fixed_slot_base_12"
    if normalized.startswith(("4-", "2-")):
        return "relief"
    return "other_release_dimension"


def _required_role_audit(
    entries: list[dict[str, Any]],
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
) -> dict[str, Any]:
    requirements = {
        "slot_width": (
            profile.guide_spec.guide_slot_width,
            machine.guide_sections,
        ),
        "guide_thickness": (
            profile.guide_spec.guide_thickness,
            machine.guide_sections,
        ),
    }
    if machine.guide_sections == 2:
        requirements.update(
            {
                "section_center_opening": (
                    profile.guide_spec.center_opening,
                    machine.guide_sections,
                ),
                "relief": (
                    profile.guide_spec.relief.relief_size / 2.0,
                    machine.guide_sections,
                ),
            }
        )
    if machine.machine_id == "triple_double_down_up_up":
        requirements.update({
        "lower_wheel_crown_depth": (
            _lower_wheel_crown_depth(profile, machine),
            2,
        ),
        "upper_wheel_related": (_upper_wheel_crown_depth(profile, machine), 4),
        "lower_cavity_notch_opening": (
            min(
                _natural_opening(
                    profile.process_thickness
                    if isinstance(profile, TileSection)
                    else profile.block_spec.thickness_mid,
                    machine.wheel_radius,
                ),
                wheel_notch_opening_limit(
                    profile.process_length
                    if isinstance(profile, TileSection)
                    else profile.block_spec.length
                ),
            ),
            1,
        ),
        "fixed_guide_length_590": (machine.guide_length, 1),
        "fixed_span_99": (99.0, 2),
        "fixed_span_90": (90.0, 4),
        "fixed_span_180": (180.0, 2),
        "fixed_span_131": (131.0, 2),
        })
    exact_count_roles: set[str] = set()
    if isinstance(profile, TileSection) and machine.guide_sections == 2:
        per_section_r_count = (
            1
            if profile.process_type in {"block_to_tile", "block_to_bread"}
            else 2
        )
        requirements["R_form"] = (
            profile.forming_spec.R_form,
            per_section_r_count * machine.guide_sections,
        )
        exact_count_roles.add("R_form")
    payload = {}
    for role, (expected, minimum_count) in requirements.items():
        matched = [entry for entry in entries if entry["dimension_role"] == role]
        values_ok = all(
            entry["measurement"] is not None
            and abs(entry["measurement"] - expected) <= POINT_TOLERANCE
            for entry in matched
        )
        bound = all(entry["bound_to_geometry"] for entry in matched)
        count_ok = (
            len(matched) == minimum_count
            if role in exact_count_roles
            else len(matched) >= minimum_count
        )
        status = (
            "PASS"
            if count_ok and values_ok and bound
            else "FAIL"
        )
        payload[role] = {
            "expected_measurement": round(expected, 6),
            "minimum_count": minimum_count,
            "actual_count": len(matched),
            "all_bound_to_geometry": bound,
            "status": status,
        }
    return payload


def _dimension_block_references_point(doc: Any, dimension: Any, point: Any) -> bool:
    """Confirm that a rendered annotation still reaches its geometric target."""
    if not dimension.dxf.hasattr("geometry"):
        return False
    block_name = dimension.dxf.geometry
    if block_name not in doc.blocks:
        return False
    target = (float(point.x), float(point.y))
    for entity in doc.blocks[block_name]:
        for attribute in (
            "start",
            "end",
            "center",
            "insert",
            "location",
            "vtx0",
            "vtx1",
            "vtx2",
            "vtx3",
        ):
            if not entity.dxf.hasattr(attribute):
                continue
            candidate = entity.dxf.get(attribute)
            if hypot(float(candidate.x) - target[0], float(candidate.y) - target[1]) <= POINT_TOLERANCE:
                return True
    return False


def _diameter_center_and_endpoint(
    endpoint_1: Any,
    endpoint_2: Any,
) -> tuple[Any, Any]:
    from ezdxf.math import Vec3

    center = Vec3(
        (float(endpoint_1.x) + float(endpoint_2.x)) / 2.0,
        (float(endpoint_1.y) + float(endpoint_2.y)) / 2.0,
        (float(endpoint_1.z) + float(endpoint_2.z)) / 2.0,
    )
    return center, endpoint_2


def _nearest_geometry_point(point: Any, geometry: list[Any]) -> dict[str, Any]:
    best = {
        "distance": float("inf"),
        "point": None,
    }
    px = float(point.x)
    py = float(point.y)
    for entity in geometry:
        if entity.dxftype() == "LINE":
            nearest = _nearest_point_on_line(px, py, entity)
        else:
            nearest = _nearest_point_on_circle_or_arc(px, py, entity)
        distance = hypot(px - nearest[0], py - nearest[1])
        if distance < best["distance"]:
            best = {
                "distance": distance,
                "point": [round(nearest[0], 6), round(nearest[1], 6), 0.0],
            }
    return best


def _dimension_block_arcs(doc: Any, dimension: Any) -> list[Any]:
    if doc is None or not dimension.dxf.hasattr("geometry"):
        return []
    block_name = dimension.dxf.geometry
    if not block_name or block_name not in doc.blocks:
        return []
    return [ent for ent in doc.blocks[block_name] if ent.dxftype() == "ARC"]


def _circular_angle_diff_deg(first_deg: float, second_deg: float) -> float:
    diff = abs((float(first_deg) - float(second_deg)) % 360.0)
    return min(diff, 360.0 - diff)


def _angle_on_arc_with_tolerance(
    angle_deg: float,
    start_deg: float,
    end_deg: float,
    tol_deg: float,
) -> bool:
    start = float(start_deg) % 360.0
    end = float(end_deg) % 360.0
    sweep = (end - start) % 360.0
    if sweep <= 1e-9:
        return False
    rel = (float(angle_deg) - start) % 360.0
    return rel <= sweep + tol_deg or rel >= 360.0 - tol_deg


def _concentric_extension_arc_error(
    center: Any,
    target: Any,
    physical_arc: Any,
    block_arcs: list[Any],
) -> tuple[float, list[float]] | None:
    """Verify concentric extension ``ARC`` binding strictly per GB/ISO + AutoCAD rules.

    Accepted ONLY when:
      1. ``center`` matches ``physical_arc.center`` within ``0.01 mm`` AND
         ``|dist(dp4, center) - R| <= 0.01 mm``; AND
      2. ``*D`` contains a concentric ``ARC`` (center within ``0.01 mm``,
         radius within ``0.01 mm``) whose angular span connects one endpoint
         of ``physical_arc`` to ``dp4``'s angle within ``0.02 mm`` arc-length
         tolerance (allowing ``dimexe`` overshoot beyond ``dp4``).
    """
    if physical_arc.dxftype() != "ARC" or not block_arcs:
        return None
    candidate_center = physical_arc.dxf.center
    cx, cy = float(candidate_center.x), float(candidate_center.y)
    radius = float(physical_arc.dxf.radius)
    if radius <= 1e-6:
        return None
    center_error = hypot(float(center.x) - cx, float(center.y) - cy)
    if center_error > POINT_TOLERANCE:
        return None
    tx, ty = float(target.x), float(target.y)
    radial_error = abs(hypot(tx - cx, ty - cy) - radius)
    if radial_error > POINT_TOLERANCE:
        return None

    phys_start = float(physical_arc.dxf.start_angle) % 360.0
    phys_end = float(physical_arc.dxf.end_angle) % 360.0
    dp4_angle = degrees(atan2(ty - cy, tx - cx)) % 360.0
    ang_tol_deg = degrees(0.02 / max(radius, 1e-6))
    max_overshoot_mm = 10.0

    best_err: float | None = None
    for ext_arc in block_arcs:
        ext_center = ext_arc.dxf.center
        ext_center_err = hypot(float(ext_center.x) - cx, float(ext_center.y) - cy)
        ext_radius_err = abs(float(ext_arc.dxf.radius) - radius)
        if ext_center_err > POINT_TOLERANCE or ext_radius_err > POINT_TOLERANCE:
            continue
        ext_start = float(ext_arc.dxf.start_angle) % 360.0
        ext_end = float(ext_arc.dxf.end_angle) % 360.0
        ext_sweep = (ext_end - ext_start) % 360.0
        if ext_sweep <= 1e-6 or ext_sweep >= 360.0 - 1e-6:
            continue
        if not _angle_on_arc_with_tolerance(dp4_angle, ext_start, ext_end, ang_tol_deg):
            continue

        # Case A: extension bridges clockwise from phys_start (ext_end == phys_start).
        bridges_from_start = False
        if _circular_angle_diff_deg(ext_end, phys_start) <= ang_tol_deg:
            overshoot_deg = (dp4_angle - ext_start) % 360.0
            if overshoot_deg > 360.0 - ang_tol_deg:
                overshoot_deg = 0.0
            if radians(overshoot_deg) * radius <= max_overshoot_mm + 0.02:
                bridges_from_start = True

        # Case B: extension bridges counter-clockwise from phys_end (ext_start == phys_end).
        bridges_from_end = False
        if _circular_angle_diff_deg(ext_start, phys_end) <= ang_tol_deg:
            overshoot_deg = (ext_end - dp4_angle) % 360.0
            if overshoot_deg > 360.0 - ang_tol_deg:
                overshoot_deg = 0.0
            if radians(overshoot_deg) * radius <= max_overshoot_mm + 0.02:
                bridges_from_end = True

        if not (bridges_from_start or bridges_from_end):
            continue
        err = max(center_error, radial_error, ext_center_err, ext_radius_err)
        if best_err is None or err < best_err:
            best_err = err

    if best_err is None:
        return None
    expected_pt = [
        round(cx + radius * cos(radians(dp4_angle)), 6),
        round(cy + radius * sin(radians(dp4_angle)), 6),
        0.0,
    ]
    return best_err, expected_pt


def _nearest_radius_geometry(
    center: Any,
    target: Any,
    measurement: float | None,
    geometry: list[Any],
    *,
    allowed_layers: set[str] | None = None,
    block_arcs: list[Any] | None = None,
) -> dict[str, Any]:
    best: dict[str, Any] = {
        "distance": float("inf"),
        "center": None,
        "target": None,
        "binding_mode": "radius_or_diameter_entity",
    }
    for entity in geometry:
        if entity.dxftype() not in {"ARC", "CIRCLE"}:
            continue
        if allowed_layers is not None and entity.dxf.layer not in allowed_layers:
            continue
        radius = float(entity.dxf.radius)
        if measurement is None or abs(radius - measurement) > POINT_TOLERANCE:
            continue
        candidate_center = entity.dxf.center
        nearest_target = _nearest_point_on_circle_or_arc(
            float(target.x),
            float(target.y),
            entity,
        )
        center_error = hypot(
            float(center.x) - float(candidate_center.x),
            float(center.y) - float(candidate_center.y),
        )
        target_error = hypot(
            float(target.x) - nearest_target[0],
            float(target.y) - nearest_target[1],
        )
        error = max(center_error, target_error)
        mode = "radius_or_diameter_entity"
        resolved_target = [
            round(nearest_target[0], 6),
            round(nearest_target[1], 6),
            0.0,
        ]
        if error > POINT_TOLERANCE and block_arcs:
            ext_match = _concentric_extension_arc_error(
                center,
                target,
                entity,
                block_arcs,
            )
            if ext_match is not None and ext_match[0] < error:
                error = ext_match[0]
                resolved_target = ext_match[1]
                mode = "concentric_arc_extension"
        if error < best["distance"]:
            best = {
                "distance": error,
                "center": _point_payload(candidate_center),
                "target": resolved_target,
                "binding_mode": mode,
            }
    return best


_DIMENSION_TEXT_NUMBER = re.compile(
    r"^(?:\d+-)?(?:%%[cC]|[Rr∅ØΦφ])?\s*([-+]?\d+(?:\.\d+)?)"
)


def _dimension_text_value(display_text: str) -> float | None:
    """Read the numeric value shown by a dimension, ignoring count/R prefixes."""
    text = display_text.replace(" ", "")
    if not text or text == "<>":
        return None
    match = _DIMENSION_TEXT_NUMBER.match(text)
    if match is None:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _dimension_text_measurement_mismatches(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reject dimensions whose visible value disagrees with native geometry.

    The definition-point audit alone only proves that the dimension extension
    points sit on geometry.  A rotated dimension can keep correct points while
    its native group 42 measurement (and therefore some viewers' displayed
    value) disagrees with the overridden text.  Compare the visible text with
    the native measurement here.
    """
    mismatches = []
    for entry in entries:
        measurement = entry.get("measurement")
        display_text = entry.get("display_text") or ""
        if measurement is None:
            continue
        display_value = _dimension_text_value(display_text)
        if display_value is None:
            continue
        if abs(abs(display_value) - abs(measurement)) <= 0.011:
            continue
        mismatches.append(
            {
                "dimension_handle": entry.get("dimension_handle"),
                "dimension_role": entry.get("dimension_role"),
                "display_text": display_text,
                "display_measurement": display_value,
                "native_measurement": measurement,
            }
        )
    return mismatches


def _orphan_parametric_dimensions(
    entries: list[dict[str, Any]],
    profile: TileSection | BlockGuideSection,
) -> list[dict[str, Any]]:
    """Find unclassified dimensions sitting inside a section slot.

    Fixed frame/step dimensions live outside the slot width in X, while a stale
    slot dimension stays inside the rebuilt slot.  Requiring an explicit role
    for every in-slot linear dimension prevents historical values from being
    carried into a release even when their definition points happen to touch
    current geometry.
    """
    guide_thickness = profile.guide_spec.guide_thickness
    thickness_dimensions = [
        entry
        for entry in entries
        if entry.get("dimension_role") == "guide_thickness"
        and entry.get("defpoint2") is not None
        and entry.get("defpoint3") is not None
    ]
    boxes: list[tuple[float, float, float, float]] = []
    for entry in entries:
        if entry.get("dimension_role") != "slot_width":
            continue
        point_2 = entry.get("defpoint2")
        point_3 = entry.get("defpoint3")
        if point_2 is None or point_3 is None:
            continue
        left, right = sorted((point_2[0], point_3[0]))
        midpoint_y = (point_2[1] + point_3[1]) / 2.0
        nearby = [
            dimension
            for dimension in thickness_dimensions
            if abs(
                (
                    dimension["defpoint2"][1]
                    + dimension["defpoint3"][1]
                )
                / 2.0
                - midpoint_y
            )
            <= 30.0
        ]
        if nearby:
            dimension = min(
                nearby,
                key=lambda item: abs(
                    (
                        item["defpoint2"][1]
                        + item["defpoint3"][1]
                    )
                    / 2.0
                    - midpoint_y
                ),
            )
            bottom = min(
                dimension["defpoint2"][1],
                dimension["defpoint3"][1],
            )
            top = max(
                dimension["defpoint2"][1],
                dimension["defpoint3"][1],
            )
        else:
            bottom = midpoint_y - guide_thickness / 2.0
            top = midpoint_y + guide_thickness / 2.0
        boxes.append((left - 1.0, right + 1.0, bottom - 0.5, top + 0.5))
    if not boxes:
        return []

    def inside(point: list[float], box: tuple[float, float, float, float]) -> bool:
        return (
            box[0] <= point[0] <= box[1]
            and box[2] <= point[1] <= box[3]
        )

    orphans = []
    for entry in entries:
        if entry.get("dimension_role") != "other_release_dimension":
            continue
        point_2 = entry.get("defpoint2")
        point_3 = entry.get("defpoint3")
        if point_2 is None or point_3 is None:
            continue
        if any(
            inside(point_2, box) and inside(point_3, box)
            for box in boxes
        ):
            orphans.append(
                {
                    "dimension_handle": entry.get("dimension_handle"),
                    "display_text": entry.get("display_text"),
                    "measurement": entry.get("measurement"),
                    "defpoint2": point_2,
                    "defpoint3": point_3,
                }
            )
    return orphans


def _extract_slot_envelopes(
    geometry: list[Any],
    profile: TileSection | BlockGuideSection,
) -> list[tuple[float, float, float, float]]:
    """Derive each section's (left_x, right_x, base_y, top_y) from PARAM_SLOT reliefs."""
    relief_radius = profile.guide_spec.relief.relief_size / 2.0
    slot_width = profile.guide_spec.guide_slot_width
    relief_arcs = [
        entity
        for entity in geometry
        if entity.dxftype() == "ARC"
        and entity.dxf.layer == "PARAM_SLOT"
        and abs(float(entity.dxf.radius) - relief_radius) <= 0.01
    ]
    if not relief_arcs:
        return []
    # Cluster arcs by section Y band (sections in dual-guide are separated by > 40 mm).
    clusters: list[list[Any]] = []
    for arc in sorted(relief_arcs, key=lambda item: float(item.dxf.center.y)):
        cy = float(arc.dxf.center.y)
        if clusters and abs(cy - float(clusters[-1][0].dxf.center.y)) <= max(
            profile.guide_spec.outer_height, 30.0
        ):
            clusters[-1].append(arc)
        else:
            clusters.append([arc])
    envelopes: list[tuple[float, float, float, float]] = []
    for cluster in clusters:
        xs = [float(arc.dxf.center.x) for arc in cluster]
        left_x = min(xs)
        right_x = max(xs)
        if abs((right_x - left_x) - slot_width) > 0.05:
            continue
        side_arcs = [
            arc
            for arc in cluster
            if abs(float(arc.dxf.center.x) - left_x) <= POINT_TOLERANCE
            or abs(float(arc.dxf.center.x) - right_x) <= POINT_TOLERANCE
        ]
        if len(side_arcs) < 2:
            continue
        ys = [float(arc.dxf.center.y) for arc in side_arcs]
        envelopes.append((left_x, right_x, min(ys), max(ys)))
    return envelopes


def _rounded_slot_virtual_datum_is_valid(
    point_1: Any,
    point_2: Any,
    nearest_1: dict[str, Any],
    nearest_2: dict[str, Any],
    measurement: float | None,
    role: str,
    profile: TileSection | BlockGuideSection,
    *,
    slot_envelopes: list[tuple[float, float, float, float]] | None = None,
) -> bool:
    if role not in {"slot_width", "guide_thickness"}:
        return False
    if measurement is None:
        return False
    expected = (
        profile.guide_spec.guide_slot_width
        if role == "slot_width"
        else profile.guide_spec.guide_thickness
    )
    if abs(measurement - expected) > POINT_TOLERANCE:
        return False
    relief_radius = profile.guide_spec.relief.relief_size / 2.0
    distances = (nearest_1["distance"], nearest_2["distance"])
    if any(distance > relief_radius + POINT_TOLERANCE for distance in distances):
        return False
    x1, y1 = float(point_1.x), float(point_1.y)
    x2, y2 = float(point_2.x), float(point_2.y)
    dx = abs(x2 - x1)
    dy = abs(y2 - y1)
    if role == "slot_width":
        if not (dy <= POINT_TOLERANCE and abs(dx - expected) <= POINT_TOLERANCE):
            return False
        if slot_envelopes:
            p_left, p_right = sorted((x1, x2))
            py = (y1 + y2) / 2.0
            return any(
                abs(p_left - left_x) <= POINT_TOLERANCE
                and abs(p_right - right_x) <= POINT_TOLERANCE
                and base_y - POINT_TOLERANCE <= py <= top_y + POINT_TOLERANCE
                for left_x, right_x, base_y, top_y in slot_envelopes
            )
        return True
    if not (dx <= POINT_TOLERANCE and abs(dy - expected) <= POINT_TOLERANCE):
        return False
    if slot_envelopes:
        px = (x1 + x2) / 2.0
        p_low, p_high = sorted((y1, y2))
        return any(
            left_x - POINT_TOLERANCE <= px <= right_x + POINT_TOLERANCE
            and (
                (
                    (abs(px - left_x) <= POINT_TOLERANCE or abs(px - right_x) <= POINT_TOLERANCE)
                    and abs(p_low - base_y) <= POINT_TOLERANCE
                    and abs(p_high - top_y) <= POINT_TOLERANCE
                )
                or (
                    isinstance(profile, BlockGuideSection)
                    and abs(p_low - base_y) <= POINT_TOLERANCE
                    and abs(p_high - top_y) <= POINT_TOLERANCE
                )
            )
            for left_x, right_x, base_y, top_y in slot_envelopes
        )
    return True


def _narrowest_gap_virtual_datum_is_valid(
    point_1: Any,
    point_2: Any,
    nearest_1: dict[str, Any],
    nearest_2: dict[str, Any],
    measurement: float | None,
    role: str,
    profile: TileSection | BlockGuideSection,
) -> bool:
    """Allow the real arc apex to the opposing plane's centerline envelope.

    The center opening interrupts the plane at x=0, but that plane remains the
    approved functional envelope used to define the cavity's minimum gap.
    """
    if not (
        role == "guide_thickness"
        and isinstance(profile, TileSection)
        and profile.process_type == "block_to_tile"
        and profile.arc_side == "lower"
        and profile.arc_center_side == "lower"
        and measurement is not None
    ):
        return False
    expected = profile.guide_spec.guide_thickness
    dx = abs(float(point_2.x) - float(point_1.x))
    dy = abs(float(point_2.y) - float(point_1.y))
    if dx > POINT_TOLERANCE or abs(dy - expected) > POINT_TOLERANCE:
        return False
    distances = (nearest_1["distance"], nearest_2["distance"])
    if not any(distance <= POINT_TOLERANCE for distance in distances):
        return False
    plane_envelope_allowance = (
        profile.guide_spec.center_opening / 2.0
        + profile.guide_spec.relief.relief_size / 2.0
    )
    return max(distances) <= plane_envelope_allowance + POINT_TOLERANCE


def _fixed_slot_base_datum_is_valid(
    point_1: Any,
    point_2: Any,
    nearest_1: dict[str, Any],
    nearest_2: dict[str, Any],
    measurement: float | None,
    role: str,
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
) -> bool:
    """Validate the fixed slot-base datum against the nominal cavity chord.

    ``fixed_slot_base_12`` is deliberately a machine datum, not a point on the
    cut contour: the dimension runs from the guide bottom to the nominal chord
    of the cavity base, while a rounded/arc base has its apex one sagitta above
    that chord.  One endpoint must lie on formal geometry, the other may sit on
    the chord no farther from the retained arc than that sagitta.
    """
    if role != "fixed_slot_base_12" or measurement is None:
        return False
    if abs(measurement - machine.section_slot_base_height) > POINT_TOLERANCE:
        return False
    distances = (nearest_1["distance"], nearest_2["distance"])
    if not any(distance <= POINT_TOLERANCE for distance in distances):
        return False
    if abs(abs(float(point_2.y) - float(point_1.y)) - measurement) > POINT_TOLERANCE:
        return False
    if not isinstance(profile, TileSection):
        return False
    radius = profile.forming_spec.R_form
    half_slot = profile.guide_spec.guide_slot_width / 2.0
    if radius <= half_slot:
        return False
    sagitta = radius - sqrt(radius * radius - half_slot * half_slot)
    return max(distances) <= sagitta + POINT_TOLERANCE


def _rounded_corner_virtual_datum_is_valid(
    nearest_1: dict[str, Any],
    nearest_2: dict[str, Any],
    profile: TileSection | BlockGuideSection,
) -> bool:
    relief_radius = profile.guide_spec.relief.relief_size / 2.0
    distances = (nearest_1["distance"], nearest_2["distance"])
    if any(distance > relief_radius + POINT_TOLERANCE for distance in distances):
        return False
    # At least one definition point must already touch formal geometry.  The
    # other may use the exact tangent-envelope corner removed by the relief.
    return any(distance <= POINT_TOLERANCE for distance in distances)


def _nearest_point_on_line(px: float, py: float, entity: Any) -> tuple[float, float]:
    start = entity.dxf.start
    end = entity.dxf.end
    dx = float(end.x) - float(start.x)
    dy = float(end.y) - float(start.y)
    denominator = dx * dx + dy * dy
    if denominator <= 1e-12:
        return float(start.x), float(start.y)
    t = (
        (px - float(start.x)) * dx
        + (py - float(start.y)) * dy
    ) / denominator
    t = max(0.0, min(1.0, t))
    return float(start.x) + t * dx, float(start.y) + t * dy


def _nearest_point_on_circle_or_arc(
    px: float,
    py: float,
    entity: Any,
) -> tuple[float, float]:
    center = entity.dxf.center
    radius = float(entity.dxf.radius)
    angle = degrees(atan2(py - float(center.y), px - float(center.x))) % 360.0
    if entity.dxftype() == "CIRCLE" or _angle_on_arc(
        angle,
        float(entity.dxf.start_angle),
        float(entity.dxf.end_angle),
    ):
        return (
            float(center.x) + radius * cos(radians(angle)),
            float(center.y) + radius * sin(radians(angle)),
        )
    endpoints = []
    for endpoint_angle in (
        float(entity.dxf.start_angle),
        float(entity.dxf.end_angle),
    ):
        endpoints.append(
            (
                float(center.x) + radius * cos(radians(endpoint_angle)),
                float(center.y) + radius * sin(radians(endpoint_angle)),
            )
        )
    return min(endpoints, key=lambda item: hypot(px - item[0], py - item[1]))


def _angle_on_arc(angle: float, start: float, end: float) -> bool:
    return (angle - start) % 360.0 <= (end - start) % 360.0 + 1e-9


def _dimension_display_text(doc: Any, dimension: Any) -> str:
    if dimension.dxf.hasattr("geometry") and dimension.dxf.geometry in doc.blocks:
        for entity in doc.blocks[dimension.dxf.geometry]:
            if entity.dxftype() == "TEXT" and entity.dxf.text:
                return entity.dxf.text
            if entity.dxftype() == "MTEXT" and entity.text:
                return entity.text
    return dimension.dxf.text if dimension.dxf.hasattr("text") else ""


def _effective_linetype(doc: Any, entity: Any) -> str:
    linetype = entity.dxf.linetype
    if linetype.upper() == "BYLAYER":
        return doc.layers.get(entity.dxf.layer).dxf.linetype
    return linetype


def _effective_color(doc: Any, entity: Any) -> int:
    color = int(entity.dxf.color)
    if color == 256:
        return int(doc.layers.get(entity.dxf.layer).dxf.color)
    return color


def _measurement(dimension: Any) -> float | None:
    try:
        return float(dimension.get_measurement())
    except Exception:
        return None


def _point_payload(point: Any) -> list[float]:
    return [
        round(float(point.x), 6),
        round(float(point.y), 6),
        round(float(point.z), 6),
    ]


def _round_optional(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def _natural_opening(thickness: float, radius: float) -> float:
    depth = thickness * WHEEL_CUT_IN_RATIO
    return 2.0 * sqrt(max(0.0, radius * radius - (radius - depth) ** 2))


def _lower_wheel_crown_depth(
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
) -> float:
    thickness = (
        profile.process_thickness
        if isinstance(profile, TileSection)
        else profile.block_spec.thickness_mid
    )
    product_length = (
        profile.process_length
        if isinstance(profile, TileSection)
        else profile.block_spec.length
    )
    radius = machine.wheel_radius
    opening = min(
        _natural_opening(thickness, radius),
        wheel_notch_opening_limit(product_length),
    )
    effective_depth = radius - sqrt(
        max(0.0, radius * radius - (opening / 2.0) ** 2)
    )
    return machine.section_slot_base_height + effective_depth


def _upper_wheel_crown_depth(
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
) -> float:
    projection = derive_cavity_projection_profile(profile, profile.guide_spec.guide_thickness)
    effective_depth = _lower_wheel_crown_depth(profile, machine) - machine.section_slot_base_height
    return (
        profile.guide_spec.outer_height
        - machine.section_slot_base_height
        - max(projection.offsets)
        + effective_depth
    )


def _close(
    value: float | None,
    expected: float,
    tolerance: float = POINT_TOLERANCE,
) -> bool:
    return value is not None and abs(value - expected) <= tolerance
