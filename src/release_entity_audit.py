from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
from typing import Any

from .global_rules import DUPLICATE_ENTITY_TOLERANCE


PARAMETRIC_RELEASE_LAYERS = {
    "PARAM_SLOT",
    "SECTION_CENTER",
    "SIDE_CAVITY",
    "SIDE_DERIVED",
    "SIDE_DERIVED_RELEASE",
    "SIDE_CENTER",
}


def release_geometry_digest(doc: Any) -> str:
    """Identify machined profiles and projections independently of dimension layout."""
    keys = []
    for entity in doc.modelspace():
        layer = entity.dxf.layer
        if layer not in PARAMETRIC_RELEASE_LAYERS and layer not in {"FIXED_TEMPLATE", "SIDE_TEMPLATE"}:
            continue
        if entity.dxftype() == "LWPOLYLINE":
            points = tuple(
                tuple(round(float(x) * 1_000_000) for x in vertex)
                for vertex in entity.get_points("xyseb")
            )
            keys.append((layer, "LWPOLYLINE", entity.closed, points))
        else:
            key = _entity_key(entity, scale=1_000_000)
            if key is not None:
                keys.append(key)
    return hashlib.sha256(json.dumps(sorted(keys), separators=(",", ":")).encode()).hexdigest()


def build_parametric_duplicate_audit(
    dxf_path: str | Path,
) -> dict[str, Any]:
    import ezdxf

    doc = ezdxf.readfile(dxf_path)
    return build_modelspace_parametric_duplicate_audit(doc.modelspace())


def build_modelspace_parametric_duplicate_audit(
    modelspace: Any,
) -> dict[str, Any]:
    groups: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    cross_layer_groups: dict[tuple[Any, ...], dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    audited_count = 0
    for entity in modelspace:
        layer = str(entity.dxf.layer)
        if layer in PARAMETRIC_RELEASE_LAYERS:
            key = _entity_key(entity)
            if key is None:
                continue
            audited_count += 1
            groups[key].append(str(entity.dxf.handle))
        elif layer in {"FIXED_TEMPLATE", "SIDE_TEMPLATE"}:
            geom_key = _template_cross_layer_key(entity)
            if geom_key is None:
                continue
            cross_layer_groups[geom_key][layer].append(str(entity.dxf.handle))

    duplicates = [
        {"entity_key": list(key), "handles": handles}
        for key, handles in groups.items()
        if len(handles) > 1
    ]
    for geom_key, by_layer in cross_layer_groups.items():
        if "FIXED_TEMPLATE" in by_layer and "SIDE_TEMPLATE" in by_layer:
            duplicates.append(
                {
                    "entity_key": ["CROSS_LAYER_TEMPLATE_DUPLICATE", *geom_key],
                    "handles": [*by_layer["FIXED_TEMPLATE"], *by_layer["SIDE_TEMPLATE"]],
                }
            )
    return {
        "audited_entity_count": audited_count,
        "duplicate_groups": duplicates,
        "release_allowed": not duplicates,
    }


def _template_cross_layer_key(entity: Any) -> tuple[Any, ...] | None:
    scale = 1.0 / DUPLICATE_ENTITY_TOLERANCE

    def q(value: float) -> int:
        return round(float(value) * scale)

    entity_type = entity.dxftype()
    if entity_type == "INSERT":
        return (
            entity_type,
            str(entity.dxf.name),
            q(entity.dxf.insert.x),
            q(entity.dxf.insert.y),
        )
    base = _entity_key(entity)
    if base is None:
        return None
    return base[1:]


def _entity_key(
    entity: Any, *, scale: float = 1.0 / DUPLICATE_ENTITY_TOLERANCE
) -> tuple[Any, ...] | None:

    def q(value: float) -> int:
        return round(float(value) * scale)

    entity_type = entity.dxftype()
    layer = str(entity.dxf.layer)
    if entity_type == "LINE":
        start = (q(entity.dxf.start.x), q(entity.dxf.start.y))
        end = (q(entity.dxf.end.x), q(entity.dxf.end.y))
        return (layer, entity_type, *sorted((start, end)))
    if entity_type == "ARC":
        return (
            layer,
            entity_type,
            q(entity.dxf.center.x),
            q(entity.dxf.center.y),
            q(entity.dxf.radius),
            q(float(entity.dxf.start_angle) % 360.0),
            q(float(entity.dxf.end_angle) % 360.0),
        )
    if entity_type == "CIRCLE":
        return (
            layer,
            entity_type,
            q(entity.dxf.center.x),
            q(entity.dxf.center.y),
            q(entity.dxf.radius),
        )
    return None
