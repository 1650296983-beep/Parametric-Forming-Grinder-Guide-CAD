"""Small SVG-compatible adapter of the actual CAD writers' entities.

No product geometry is calculated here. Arcs and bulges are flattened by ezdxf
at 0.002 mm chord tolerance; source entities keep stable IDs across stage views.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from math import atan2, degrees, hypot, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import ezdxf
from ezdxf import path as dxf_path
from ezdxf.tools.text import plain_text

from .dimension_layout import (
    aligned_radial_drag_origin_cad,
    compute_dimension_keys,
    dimension_axis,
    dimension_text_bounds_cad,
    dimension_text_center_cad,
    get_dimension_base_text_cad,
    radial_dimension_style,
)
from .dimension_roles import SECTION_R_FORM, WHEEL_RADIUS, get_dimension_role
from .dimension_writer import (
    find_matching_physical_arcs,
    radial_style_metrics,
    read_radial_extension_xdata,
    select_nearest_physical_arc,
)

COLORS = {
    1: '#ef6464',
    2: '#e7d57b',
    3: '#5ad38e',
    4: '#64cce0',
    5: '#849dea',
    6: '#d18ce0',
    7: '#e3e9ef',
    8: '#a3adb8',
}
EXCLUDED = ('DEBUG', 'REFERENCE', 'CONTROL', 'FORMULA')
METADATA_PRECISION = 4
DEFAULT_SECTION_OUTER_WIDTH = 40.0
DEFAULT_SECTION_OUTER_HEIGHT = 27.0


def _round_meta(value: float) -> float:
    return round(float(value), METADATA_PRECISION)


def _group(layer: str, kind: str) -> str:
    if 'CENTER' in layer:
        return 'center'
    if kind in {'DIMENSION', 'TEXT', 'MTEXT'} or 'DIM' in layer:
        return 'dimensions'
    if layer == 'PARAM_SLOT' or 'CAVITY' in layer or layer.startswith('SIDE_DERIVED'):
        return 'cavity'
    return 'outline'


def _safe_handle(entity: Any) -> str | None:
    try:
        raw = entity.dxf.get('handle', None)
    except Exception:
        return None
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text == '0':
        return None
    return text


def _lookup_audit_entry(
    audit_by_handle: Mapping[str, Mapping[str, Any]] | None,
    handle: str | None,
) -> Mapping[str, Any] | None:
    if not audit_by_handle or not handle:
        return None
    entry = audit_by_handle.get(handle)
    if entry is not None:
        return entry
    upper = handle.upper()
    if upper in audit_by_handle:
        return audit_by_handle[upper]
    lower = handle.lower()
    if lower in audit_by_handle:
        return audit_by_handle[lower]
    return None


def _dimension_measurement(entity: Any) -> float | None:
    try:
        value = float(entity.get_measurement())
        if isfinite(value):
            return _round_meta(value)
    except Exception:
        pass
    try:
        if entity.dxf.hasattr('actual_measurement'):
            value = float(entity.dxf.actual_measurement)
            if isfinite(value):
                return _round_meta(value)
    except Exception:
        pass
    return None


def _dimension_defpoints_svg(entity: Any) -> list[dict[str, float]]:
    """Return dimension definition points in SVG Y-down coordinates."""
    dimtype = int(entity.dxf.get('dimtype', 0)) & 15
    if dimtype in {3, 4}:
        names: tuple[str, ...] = ('defpoint', 'defpoint4')
    elif dimtype in {0, 1}:
        names = ('defpoint2', 'defpoint3')
    else:
        names = ('defpoint2', 'defpoint3', 'defpoint4', 'defpoint5')
    points: list[dict[str, float]] = []
    for name in names:
        value = entity.dxf.get(name)
        if value is not None and isfinite(value.x) and isfinite(value.y):
            points.append({'x': _round_meta(value.x), 'y': _round_meta(-value.y)})
    return points


def _build_dimension_metadata(
    entity: Any,
    layer: str,
    dim_handle: str,
    values: list[dict[str, Any]],
    audit_by_handle: Mapping[str, Mapping[str, Any]] | None,
    *,
    doc: Any | None = None,
    dim_keys: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        'layer': layer,
        'handle': dim_handle,
        'dim_handle': dim_handle,
    }
    if dim_keys is not None:
        dim_key = dim_keys.get(dim_handle)
        if dim_key:
            meta['dim_key'] = dim_key
    axis = dimension_axis(entity)
    if axis in {'x', 'y', 'radial'}:
        meta['dim_axis'] = axis
    resolved_doc = doc if doc is not None else getattr(entity, 'doc', None)
    if resolved_doc is not None:
        cad_bounds = dimension_text_bounds_cad(resolved_doc, entity)
        if cad_bounds is not None and all(isfinite(v) for v in cad_bounds):
            cad_min_x, cad_min_y, cad_max_x, cad_max_y = cad_bounds
            meta['text_bounds'] = {
                'min_x': _round_meta(cad_min_x),
                'min_y': _round_meta(-cad_max_y),
                'max_x': _round_meta(cad_max_x),
                'max_y': _round_meta(-cad_min_y),
            }
    audit_entry = _lookup_audit_entry(audit_by_handle, dim_handle)
    role = get_dimension_role(entity)
    if not role and audit_entry is not None:
        raw_role = audit_entry.get('role') or audit_entry.get('dimension_role')
        if raw_role:
            role = str(raw_role)
    if role:
        meta['role'] = role
    measurement = _dimension_measurement(entity)
    if measurement is not None:
        meta['measurement'] = measurement

    explicit_label = str(entity.dxf.get('text', '') or '').strip()
    display_text: str | None = None
    if explicit_label and '<>' not in explicit_label:
        cleaned = plain_text(explicit_label).strip()
        if cleaned:
            display_text = cleaned
    if display_text is None:
        for value in values:
            if value.get('kind') == 'text':
                candidate = plain_text(str(value.get('text', ''))).strip()
                if candidate:
                    display_text = candidate
                    break
    if display_text is not None:
        meta['display_text'] = display_text

    defpoints = _dimension_defpoints_svg(entity)
    if defpoints:
        meta['defpoints'] = defpoints

    if axis == 'radial':
        dimtype = int(entity.dxf.get('dimtype', 0)) & 15
        is_diameter = dimtype == 3
        meta['is_diameter'] = is_diameter
        meta['radial_style'] = radial_dimension_style(entity)
        p_def = entity.dxf.get('defpoint')
        p_def4 = entity.dxf.get('defpoint4')
        has_def = p_def is not None and isfinite(p_def.x) and isfinite(p_def.y)
        has_def4 = p_def4 is not None and isfinite(p_def4.x) and isfinite(p_def4.y)
        if has_def4:
            meta['radial_target'] = {
                'x': _round_meta(p_def4.x),
                'y': _round_meta(-p_def4.y),
            }
        radius_val: float | None = None
        if is_diameter:
            if has_def:
                meta['radial_opposite'] = {
                    'x': _round_meta(p_def.x),
                    'y': _round_meta(-p_def.y),
                }
                if has_def4:
                    meta['radial_center'] = {
                        'x': _round_meta((float(p_def.x) + float(p_def4.x)) / 2.0),
                        'y': _round_meta(-((float(p_def.y) + float(p_def4.y)) / 2.0)),
                    }
                    radius_val = hypot(float(p_def4.x) - float(p_def.x), float(p_def4.y) - float(p_def.y)) / 2.0
        elif has_def:
            meta['radial_center'] = {
                'x': _round_meta(p_def.x),
                'y': _round_meta(-p_def.y),
            }
            if has_def4:
                radius_val = hypot(float(p_def4.x) - float(p_def.x), float(p_def4.y) - float(p_def.y))
        if radius_val is not None and isfinite(radius_val) and radius_val > 0.0:
            meta['radius'] = _round_meta(radius_val)

        if not is_diameter and meta['radial_style'] == 'aligned_arc_extension':
            arc_span = read_radial_extension_xdata(entity)
            if (
                arc_span is None
                and resolved_doc is not None
                and has_def
                and has_def4
                and radius_val is not None
                and radius_val > 1e-6
            ):
                role_lc = (role or '').strip().lower()
                if role_lc == SECTION_R_FORM.lower():
                    allowed_layers: set[str] | None = {'PARAM_SLOT'}
                elif role_lc in {WHEEL_RADIUS.lower(), 'wheel_r80'} or layer.upper() == 'SIDE_DIMENSION':
                    allowed_layers = {'SIDE_TEMPLATE'}
                else:
                    allowed_layers = {'PARAM_SLOT', 'SIDE_TEMPLATE'}
                matched_arcs = find_matching_physical_arcs(
                    resolved_doc.modelspace(),
                    (float(p_def.x), float(p_def.y)),
                    radius_val,
                    allowed_layers=allowed_layers,
                )
                dp4_angle = degrees(atan2(float(p_def4.y) - float(p_def.y), float(p_def4.x) - float(p_def.x))) % 360.0
                nearest_arc = select_nearest_physical_arc(matched_arcs, dp4_angle)
                if nearest_arc is not None:
                    arc_span = (
                        float(nearest_arc.dxf.start_angle) % 360.0,
                        float(nearest_arc.dxf.end_angle) % 360.0,
                    )
            if arc_span is not None and isfinite(arc_span[0]) and isfinite(arc_span[1]):
                meta['arc_span'] = {
                    'start_angle_deg': _round_meta(arc_span[0] % 360.0),
                    'end_angle_deg': _round_meta(arc_span[1] % 360.0),
                }

        base_cad = get_dimension_base_text_cad(entity)
        if base_cad is None and resolved_doc is not None:
            base_cad = dimension_text_center_cad(resolved_doc, entity)
        if base_cad is not None and isfinite(base_cad[0]) and isfinite(base_cad[1]):
            meta['base_text_position'] = [
                _round_meta(base_cad[0]),
                _round_meta(-base_cad[1]),
            ]
            if meta['radial_style'] == 'aligned_arc_extension' and has_def and has_def4:
                ox, oy = aligned_radial_drag_origin_cad(entity, base_cad)
                metrics = radial_style_metrics(resolved_doc, entity, radius=radius_val)
                meta['radial_layout'] = {
                    'origin': {'x': _round_meta(ox), 'y': _round_meta(-oy)},
                    'arrow_length': _round_meta(metrics['arrow_len']),
                    'dim_gap': _round_meta(metrics['dim_gap']),
                    'dim_exe': _round_meta(metrics['dim_exe']),
                }

        text_height: float | None = None
        for value in values:
            if value.get('kind') == 'text':
                raw_h = value.get('height')
                try:
                    h_val = float(raw_h)
                    if isfinite(h_val) and h_val > 0.0:
                        text_height = h_val
                        break
                except (TypeError, ValueError):
                    pass
        if text_height is None and resolved_doc is not None:
            geom_name = entity.dxf.get('geometry')
            if geom_name and geom_name in resolved_doc.blocks:
                for blk_ent in resolved_doc.blocks[geom_name]:
                    bk = blk_ent.dxftype()
                    if bk in {'MTEXT', 'TEXT'}:
                        raw_h = blk_ent.dxf.get('char_height' if bk == 'MTEXT' else 'height')
                        try:
                            h_val = float(raw_h)
                            if isfinite(h_val) and h_val > 0.0:
                                text_height = h_val
                                break
                        except (TypeError, ValueError):
                            pass
        if text_height is not None:
            meta['text_height'] = _round_meta(text_height)

    if audit_entry is not None:
        audit_ok = audit_entry.get('audit_ok')
        if audit_ok is None and 'bound_to_geometry' in audit_entry:
            audit_ok = audit_entry.get('bound_to_geometry')
        if audit_ok is not None:
            meta['audit_ok'] = bool(audit_ok)
        raw_error = audit_entry.get('point_error')
        if raw_error is not None:
            try:
                error_val = float(raw_error)
                if isfinite(error_val):
                    meta['point_error'] = _round_meta(error_val)
            except (TypeError, ValueError):
                pass
    return meta


def _entities(
    entity: Any,
    group: str | None = None,
    identity: str = '',
    *,
    parent_layer: str | None = None,
    parent_handle: str | None = None,
    audit_by_handle: Mapping[str, Mapping[str, Any]] | None = None,
    doc: Any | None = None,
    dim_keys: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    kind = entity.dxftype()
    raw_layer = str(entity.dxf.get('layer', '0'))
    if any(item in raw_layer.upper() for item in EXCLUDED):
        return []
    effective_layer = parent_layer if (parent_layer is not None and raw_layer == '0') else raw_layer
    group = group or _group(effective_layer, kind)
    entity_handle = _safe_handle(entity)
    resolved_handle = entity_handle or parent_handle
    identity = identity or entity_handle or 'entity'

    if kind in {'DIMENSION', 'INSERT'}:
        try:
            values = [
                item
                for index, child in enumerate(entity.virtual_entities())
                for item in _entities(
                    child,
                    group,
                    f'{identity}-{index}',
                    parent_layer=effective_layer,
                    parent_handle=resolved_handle,
                    audit_by_handle=audit_by_handle,
                    doc=doc,
                    dim_keys=dim_keys,
                )
            ]
            if kind == 'DIMENSION':
                explicit_label = str(entity.dxf.get('text', '') or '').strip()
                if explicit_label and '<>' not in explicit_label:
                    cleaned_explicit = plain_text(explicit_label)
                    for value in values:
                        if value['kind'] == 'text':
                            value['text'] = cleaned_explicit
                            break
                dim_handle = entity_handle or identity
                dim_meta = _build_dimension_metadata(
                    entity,
                    effective_layer,
                    dim_handle,
                    values,
                    audit_by_handle,
                    doc=doc,
                    dim_keys=dim_keys,
                )
                for value in values:
                    value.update(dim_meta)
            return values
        except (AttributeError, TypeError, ValueError):
            return []

    color_index = entity.dxf.get('color', 256)
    if color_index in {0, 256}:
        try:
            color_index = entity.doc.layers.get(raw_layer).dxf.color
        except (AttributeError, ezdxf.DXFTableEntryError):
            color_index = 7
    color = COLORS.get(abs(color_index), COLORS[7])
    base: dict[str, Any] = {
        'id': identity,
        'group': group,
        'color': color,
        'layer': effective_layer,
        'entity_type': kind,
    }
    if resolved_handle is not None:
        base['handle'] = resolved_handle

    if kind in {'TEXT', 'MTEXT'}:
        insert = entity.dxf.insert
        text = entity.plain_text() if hasattr(entity, 'plain_text') else entity.dxf.text
        anchor = 'start'
        baseline = 'alphabetic'
        if kind == 'MTEXT':
            attach = int(entity.dxf.get('attachment_point', 1))
            if attach in {2, 5, 8}:
                anchor = 'middle'
            elif attach in {3, 6, 9}:
                anchor = 'end'
            if attach in {4, 5, 6}:
                baseline = 'central'
            elif attach in {1, 2, 3}:
                baseline = 'hanging'
        else:
            halign = int(entity.dxf.get('halign', 0))
            valign = int(entity.dxf.get('valign', 0))
            if halign in {1, 4}:
                anchor = 'middle'
            elif halign == 2:
                anchor = 'end'
            if valign == 2:
                baseline = 'central'
            elif valign == 3:
                baseline = 'hanging'
            if (halign or valign) and entity.dxf.hasattr('align_point'):
                align_point = entity.dxf.align_point
                if any(abs(v) > 1e-6 for v in (align_point.x, align_point.y)):
                    insert = align_point
        rotation = (
            entity.get_rotation()
            if kind == 'MTEXT' and hasattr(entity, 'get_rotation')
            else float(entity.dxf.get('rotation', 0))
        )
        return [
            {
                **base,
                'kind': 'text',
                'position': [insert.x, -insert.y],
                'text': text,
                'height': float(entity.dxf.get('char_height' if kind == 'MTEXT' else 'height', 1)),
                'rotation': -float(rotation),
                'anchor': anchor,
                'baseline': baseline,
            }
        ]

    if kind not in {'LINE', 'ARC', 'CIRCLE', 'LWPOLYLINE', 'POLYLINE', 'SPLINE', 'ELLIPSE', 'SOLID'}:
        return []
    try:
        vertices = (
            entity.flattening(sagitta=0.002)
            if kind in {'ARC', 'CIRCLE'}
            else dxf_path.make_path(entity).flattening(distance=0.002)
        )
        points = [[point.x, -point.y] for point in vertices]
    except (TypeError, ValueError, AttributeError, NotImplementedError):
        return []
    if len(points) < 2 or not all(isfinite(v) for point in points for v in point):
        return []
    linetype = entity.dxf.get('linetype', 'BYLAYER')
    if linetype == 'BYLAYER':
        try:
            linetype = entity.doc.layers.get(raw_layer).dxf.linetype
        except (AttributeError, ezdxf.DXFTableEntryError):
            pass
    primitive: dict[str, Any] = {
        **base,
        'kind': 'polyline',
        'points': points,
        'dash': linetype.upper() not in {'CONTINUOUS', 'BYLAYER', 'BYBLOCK'},
    }
    if kind in {'ARC', 'CIRCLE'}:
        try:
            radius = float(entity.dxf.radius)
            center = entity.dxf.center
            if isfinite(radius) and radius > 0.0 and isfinite(center.x) and isfinite(center.y):
                primitive['radius'] = _round_meta(radius)
                primitive['center'] = {
                    'x': _round_meta(center.x),
                    'y': _round_meta(-center.y),
                }
        except (AttributeError, TypeError, ValueError):
            pass
    return [primitive]


def _bounds(primitives: list[dict[str, Any]]) -> list[float]:
    points = [
        point
        for item in primitives
        for point in (item['points'] if item['kind'] == 'polyline' else [item['position']])
    ]
    if not points:
        return [0, 0, 1, 1]
    xs, ys = zip(*points)
    return [
        min(xs),
        min(ys),
        max(xs) if max(xs) > min(xs) else min(xs) + 1,
        max(ys) if max(ys) > min(ys) else min(ys) + 1,
    ]


def _dimension_geometry_points(entity: Any) -> list[tuple[float, float]]:
    """Use attachment geometry, never leader/text extents, to choose a view.

    Radius/diameter defpoint is the circle centre and may lie in another view;
    defpoint4 is the actual arrow endpoint on the measured circular surface.
    """
    dimtype = int(entity.dxf.get('dimtype', 0)) & 15
    names = ('defpoint4',) if dimtype in {3, 4} else ('defpoint2', 'defpoint3', 'defpoint4', 'defpoint5')
    points = []
    for name in names:
        value = entity.dxf.get(name)
        if value is not None and isfinite(value.x) and isfinite(value.y):
            points.append((value.x, value.y))
    return points


def _dimension_attaches_in(entity: Any, region: tuple[float, float, float, float]) -> bool:
    left, right, bottom, top = region
    points = _dimension_geometry_points(entity)
    return bool(points) and all(left - 5 <= x <= right + 5 and bottom - 5 <= y <= top + 5 for x, y in points)


def _cluster_by_y(
    entries: list[tuple[Any, list[dict[str, Any]]]],
    gap_threshold: float = 35.0,
) -> list[list[dict[str, Any]]]:
    """Group primitives into Y-separated view clusters (sorted top-to-bottom in DXF)."""
    boxes: list[tuple[float, float, list[dict[str, Any]]]] = []
    for _, values in entries:
        b = _bounds(values)
        dxf_bottom, dxf_top = -b[3], -b[1]
        boxes.append((dxf_top, dxf_bottom, values))
    if not boxes:
        return []
    boxes.sort(key=lambda item: item[0], reverse=True)
    clusters: list[tuple[float, list[dict[str, Any]]]] = []
    for dxf_top, dxf_bottom, values in boxes:
        if not clusters or (clusters[-1][0] - dxf_top) > gap_threshold:
            clusters.append((dxf_bottom, list(values)))
        else:
            prev_bottom, prev_values = clusters[-1]
            prev_values.extend(values)
            clusters[-1] = (min(prev_bottom, dxf_bottom), prev_values)
    return [values for _, values in clusters]


def _resolve_machine(machine: Any, machine_type: str | None) -> Any:
    if machine is not None:
        return machine
    if machine_type:
        from .machine_config import load_machine_config

        return load_machine_config(machine_type)
    return None


def _build_dual_regions_from_items(
    items: list[tuple[Any, list[dict[str, Any]]]],
) -> list[tuple[str, str, tuple[float, float, float, float], bool]]:
    regions: list[tuple[str, str, tuple[float, float, float, float], bool]] = []
    cavity_entries = [(e, v) for e, v in items if e.dxf.get('layer', '') == 'PARAM_SLOT']
    section_clusters = _cluster_by_y(cavity_entries)
    for index, cluster in enumerate(section_clusters[:2], 1):
        b = _bounds(cluster)
        center_x = (b[0] + b[2]) / 2.0
        dxf_top = -b[1]
        dxf_bottom = min(-b[3], dxf_top - DEFAULT_SECTION_OUTER_HEIGHT)
        half_w = DEFAULT_SECTION_OUTER_WIDTH / 2.0
        regions.append(
            (
                f'section_{index}',
                f'第 {index} 节截面',
                (center_x - half_w - 12.0, center_x + half_w + 12.0, dxf_bottom - 10.0, dxf_top + 12.0),
                False,
            )
        )
    side_entries = [
        (e, v)
        for e, v in items
        if e.dxf.get('layer', '') in {'SIDE_TEMPLATE', 'SIDE_CAVITY', 'SIDE_DERIVED', 'SIDE_DERIVED_RELEASE'}
    ]
    side_clusters = _cluster_by_y(side_entries)
    for index, cluster in enumerate(side_clusters, 1):
        b = _bounds(cluster)
        dxf_bounds = (b[0], b[2], -b[3], -b[1])
        if len(side_clusters) >= 3 and index == len(side_clusters):
            regions.append(('assembly', '总装侧视', dxf_bounds, True))
        else:
            regions.append((f'side_{index}', f'第 {index} 节侧视', dxf_bounds, True))
    return regions


def scene_from_dxf(
    filename: str | Path,
    machine: Any = None,
    *,
    source: str = 'dxf',
    machine_type: str | None = None,
    section_count: int | None = None,
    audit_by_handle: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    doc = ezdxf.readfile(filename)
    return scene_from_document(
        doc,
        machine,
        source=source,
        machine_type=machine_type,
        section_count=section_count,
        audit_by_handle=audit_by_handle,
    )


def scene_from_document(
    doc: Any,
    machine: Any = None,
    *,
    source: str = 'document',
    machine_type: str | None = None,
    section_count: int | None = None,
    audit_by_handle: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    resolved_machine = _resolve_machine(machine, machine_type)
    dim_keys = compute_dimension_keys(doc)
    items = [
        (entity, _entities(entity, audit_by_handle=audit_by_handle, doc=doc, dim_keys=dim_keys))
        for entity in doc.modelspace()
    ]
    items = [(entity, values) for entity, values in items if values]
    views: list[dict[str, Any]] = []

    if section_count is not None:
        guide_sections = int(section_count)
    elif resolved_machine is not None:
        guide_sections = int(resolved_machine.guide_sections)
    else:
        cavity_entries = [(e, v) for e, v in items if e.dxf.get('layer', '') == 'PARAM_SLOT']
        guide_sections = 2 if len(_cluster_by_y(cavity_entries)) >= 2 else 1

    if guide_sections == 2:
        if resolved_machine is not None and resolved_machine.guide_sections == 2:
            from .dual_guide_engine import DualGuideTemplateEngine

            template = DualGuideTemplateEngine(resolved_machine).build_template()
            regions: list[tuple[str, str, tuple[float, float, float, float], bool]] = []
            for index, section in enumerate((template.guide_section_1, template.guide_section_2), 1):
                anchor = section.anchor
                regions.append(
                    (
                        f'section_{index}',
                        f'第 {index} 节截面',
                        (anchor.left - 12, anchor.right + 12, anchor.bottom - 10, anchor.top + 12),
                        False,
                    )
                )
                regions.append((f'side_{index}', f'第 {index} 节侧视', section.side_bounds, True))
            regions.append(('assembly', '总装侧视', template.assembly_side_bounds, True))
        else:
            regions = _build_dual_regions_from_items(items)

        assigned_dim_handles: set[str] = set()
        for identity, label, (left, right, bottom, top), side in regions:
            padding = 15 if side else 0
            selected: list[dict[str, Any]] = []
            for entity, values in items:
                layer = entity.dxf.get('layer', '')
                if side and not (layer.startswith('SIDE') or entity.dxftype() == 'DIMENSION'):
                    continue
                if not side and layer.startswith('SIDE'):
                    continue
                if entity.dxftype() == 'DIMENSION':
                    handle = _safe_handle(entity)
                    if handle and handle in assigned_dim_handles:
                        continue
                    if _dimension_attaches_in(entity, (left, right, bottom, top)):
                        selected.extend(values)
                        if handle:
                            assigned_dim_handles.add(handle)
                    continue
                bounds = _bounds(values)
                if (
                    bounds[0] >= left - padding
                    and bounds[2] <= right + padding
                    and bounds[1] >= -top - padding
                    and bounds[3] <= -bottom + padding
                ):
                    selected.extend(values)
            if selected:
                views.append({'id': identity, 'label': label, 'bounds': _bounds(selected), 'primitives': selected})
    else:
        cavity = [
            value
            for entity, values in items
            if entity.dxf.get('layer', '') == 'PARAM_SLOT'
            for value in values
        ]
        section_outer_width = (
            float(resolved_machine.section_outer_width)
            if resolved_machine is not None
            else DEFAULT_SECTION_OUTER_WIDTH
        )
        fixed = [
            value
            for entity, values in items
            if entity.dxf.get('layer', '') == 'FIXED_TEMPLATE'
            for value in values
        ]
        has_structured_section = bool(cavity or fixed)
        if cavity:
            cavity_bounds = _bounds(cavity)
            center_x = (cavity_bounds[0] + cavity_bounds[2]) / 2.0
            dxf_top = -cavity_bounds[1]
            dxf_bottom = min(-cavity_bounds[3], dxf_top - DEFAULT_SECTION_OUTER_HEIGHT)
        elif fixed:
            fixed_bounds = _bounds(fixed)
            center_x = (fixed_bounds[0] + fixed_bounds[2]) / 2.0
            dxf_top = -fixed_bounds[1]
            dxf_bottom = -fixed_bounds[3]
        else:
            raw_arcs = [
                value
                for entity, values in items
                if entity.dxftype() == 'ARC'
                and not entity.dxf.get('layer', '').startswith('SIDE')
                for value in values
            ]
            if raw_arcs:
                arc_bounds = _bounds(raw_arcs)
                arc_cx = (arc_bounds[0] + arc_bounds[2]) / 2.0
                arc_cy = (arc_bounds[1] + arc_bounds[3]) / 2.0
                nearby = [
                    value
                    for entity, values in items
                    if not entity.dxf.get('layer', '').startswith('SIDE')
                    and entity.dxftype() in {'LINE', 'ARC', 'LWPOLYLINE', 'POLYLINE'}
                    for value in values
                    if (
                        _bounds([value])[0] >= arc_cx - section_outer_width
                        and _bounds([value])[2] <= arc_cx + section_outer_width
                        and _bounds([value])[1] >= arc_cy - DEFAULT_SECTION_OUTER_HEIGHT * 1.5
                        and _bounds([value])[3] <= arc_cy + DEFAULT_SECTION_OUTER_HEIGHT * 1.5
                    )
                ]
                raw_bounds = _bounds(nearby or raw_arcs)
                center_x = (raw_bounds[0] + raw_bounds[2]) / 2.0
                dxf_top = -raw_bounds[1]
                dxf_bottom = min(-raw_bounds[3], dxf_top - DEFAULT_SECTION_OUTER_HEIGHT)
            else:
                raw_section_geom = [
                    value
                    for entity, values in items
                    if not entity.dxf.get('layer', '').startswith('SIDE')
                    and entity.dxftype() not in {'DIMENSION', 'TEXT', 'MTEXT'}
                    for value in values
                ]
                if raw_section_geom:
                    raw_bounds = _bounds(raw_section_geom)
                    center_x = (raw_bounds[0] + raw_bounds[2]) / 2.0
                    dxf_top = -raw_bounds[1]
                    dxf_bottom = -raw_bounds[3]
                else:
                    center_x = 0.0
                    dxf_top = DEFAULT_SECTION_OUTER_HEIGHT
                    dxf_bottom = 0.0

        section_dxf_region = (
            center_x - section_outer_width / 2.0 - 12.0,
            center_x + section_outer_width / 2.0 + 12.0,
            dxf_bottom - 10.0,
            dxf_top + 12.0,
        )
        section_svg_region = (
            center_x - section_outer_width / 2.0 - 22.0,
            -dxf_top - 22.0,
            center_x + section_outer_width / 2.0 + 22.0,
            -dxf_bottom + 22.0,
        )

        if resolved_machine is not None:
            layout = resolved_machine.side_layout
            side_dxf_region = (
                layout.left_x - 15.0,
                layout.right_x + 15.0,
                layout.lower_y - 15.0,
                layout.upper_y + 15.0,
            )
            side_svg_region = (
                layout.left_x - 35.0,
                -layout.upper_y - 35.0,
                layout.right_x + 35.0,
                -layout.lower_y + 35.0,
            )
        else:
            side_geom = [
                value
                for entity, values in items
                if entity.dxf.get('layer', '') in {'SIDE_TEMPLATE', 'SIDE_DERIVED', 'SIDE_CAVITY'}
                for value in values
            ]
            if side_geom:
                sb = _bounds(side_geom)
                side_dxf_region = (sb[0] - 15.0, sb[2] + 15.0, -sb[3] - 15.0, -sb[1] + 15.0)
                side_svg_region = (sb[0] - 35.0, sb[1] - 35.0, sb[2] + 35.0, sb[3] + 35.0)
            else:
                side_dxf_region = (1e9, 1e9, 1e9, 1e9)
                side_svg_region = (1e9, 1e9, 1e9, 1e9)

        assigned_dim_handles = set()
        for identity, label, side, svg_region, dxf_region in (
            ('section_1', '导轨截面', False, section_svg_region, section_dxf_region),
            ('side_1', '导轨侧视', True, side_svg_region, side_dxf_region),
        ):
            selected = []
            for entity, values in items:
                layer = entity.dxf.get('layer', '')
                is_dim = entity.dxftype() == 'DIMENSION'
                if side:
                    if not (layer.startswith('SIDE') or is_dim):
                        continue
                else:
                    if layer.startswith('SIDE'):
                        continue
                    if has_structured_section and layer not in {'FIXED_TEMPLATE', 'PARAM_SLOT', 'SECTION_CENTER', 'DIMENSION'}:
                        continue
                if is_dim:
                    handle = _safe_handle(entity)
                    if handle and handle in assigned_dim_handles:
                        continue
                    if _dimension_attaches_in(entity, dxf_region):
                        selected.extend(values)
                        if handle:
                            assigned_dim_handles.add(handle)
                    continue
                bounds = _bounds(values)
                if (
                    bounds[0] >= svg_region[0]
                    and bounds[1] >= svg_region[1]
                    and bounds[2] <= svg_region[2]
                    and bounds[3] <= svg_region[3]
                ):
                    selected.extend(values)
            if selected:
                views.append({'id': identity, 'label': label, 'bounds': _bounds(selected), 'primitives': selected})

    return {'source': source, 'units': 'mm', 'coordinate_system': 'svg_y_down', 'views': views}


def preview_scene(
    profile: Any,
    machine: Any,
    *,
    audit_by_handle: Mapping[str, Mapping[str, Any]] | None = None,
    dimension_offsets: Any = None,
) -> dict[str, Any]:
    """Disposable actual writer output, never a retained formal artifact."""
    offset_kwargs = {'dimension_offsets': dimension_offsets} if dimension_offsets else {}
    if machine.guide_sections == 2:
        from .dual_guide_engine import DualGuideTemplateEngine

        engine = DualGuideTemplateEngine(machine)
        build_doc = getattr(engine, 'build_dxf_document', None)
        if callable(build_doc):
            try:
                built = build_doc(profile, output_mode='debug', **offset_kwargs)
                doc = built[0] if isinstance(built, tuple) else built
                if hasattr(doc, 'modelspace'):
                    return scene_from_document(
                        doc,
                        machine,
                        source='parametric_preview',
                        audit_by_handle=audit_by_handle,
                    )
            except TypeError:
                pass
    else:
        from . import dxf_writer

        build_doc = getattr(dxf_writer, 'build_dxf_document', None)
        if callable(build_doc):
            try:
                built = build_doc(
                    profile,
                    output_mode='debug',
                    machine_id=machine.machine_id,
                    machine_config_override=machine,
                    **offset_kwargs,
                )
                doc = built[0] if isinstance(built, tuple) else built
                if hasattr(doc, 'modelspace'):
                    return scene_from_document(
                        doc,
                        machine,
                        source='parametric_preview',
                        audit_by_handle=audit_by_handle,
                    )
            except TypeError:
                pass

    with TemporaryDirectory(prefix='cad-scene-', ignore_cleanup_errors=True) as directory:
        path = Path(directory) / 'preview.dxf'
        if machine.guide_sections == 2:
            from .dual_guide_engine import DualGuideTemplateEngine

            DualGuideTemplateEngine(machine).write_dxf(
                profile,
                path,
                output_mode='debug',
                **offset_kwargs,
            )
        else:
            from .dxf_writer import write_dxf

            write_dxf(
                profile,
                path,
                output_mode='debug',
                machine_id=machine.machine_id,
                machine_config_override=machine,
                **offset_kwargs,
            )
        return scene_from_dxf(
            path,
            machine,
            source='parametric_preview',
            audit_by_handle=audit_by_handle,
        )


def parsed_values(value: Any) -> dict[str, Any]:
    return asdict(value) if is_dataclass(value) else {}
