from __future__ import annotations

from dataclasses import dataclass
from math import atan2, ceil, degrees, hypot, isfinite
from typing import Any

from ezdxf.math import Vec3

from .annotation_metrics import annotation_text_extents
from .dimension_roles import SECTION_CENTER_OPENING, get_dimension_role


# A little air between neighbouring annotations; drawings are read at plot
# scale, so boxes that merely touch still look crowded.
TEXT_OVERLAP_MARGIN = 1.2
MAX_LAYOUT_MOVES = 40
MAX_LAYOUT_SHIFT = 24.0
MAX_CUSTOM_OFFSET = 60.0
CUSTOM_OFFSET_EPS = 1e-4

_EXCLUDED_DIM_LAYERS = ("DEBUG", "REFERENCE", "CONTROL", "FORMULA")


@dataclass(frozen=True)
class DimensionText:
    handle: str
    measurement: float | None
    text: str
    bounds: tuple[float, float, float, float]
    axis: str | None
    movable: bool

    def shifted(self, delta: float) -> tuple[float, float, float, float]:
        left, bottom, right, top = self.bounds
        if self.axis == "x":
            return (left + delta, bottom, right + delta, top)
        return (left, bottom + delta, right, top + delta)


def _dimension_text(doc: Any, dimension: Any) -> str:
    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return ""
    for entity in doc.blocks[name]:
        if entity.dxftype() == "TEXT":
            return str(entity.dxf.text or "")
        if entity.dxftype() == "MTEXT":
            return str(entity.text or "")
    return ""


def _text_bounds(doc: Any, dimension: Any) -> tuple[float, float, float, float] | None:
    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return None
    boxes = []
    for entity in doc.blocks[name]:
        if entity.dxftype() not in {"TEXT", "MTEXT"}:
            continue
        text = (
            str(entity.dxf.text or "")
            if entity.dxftype() == "TEXT"
            else str(entity.text or "")
        )
        if not text.strip():
            continue
        extent = annotation_text_extents(entity)
        if extent.has_data:
            boxes.append(
                (
                    float(extent.extmin.x),
                    float(extent.extmin.y),
                    float(extent.extmax.x),
                    float(extent.extmax.y),
                )
            )
    if not boxes:
        return None
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def dimension_text_bounds_cad(
    doc: Any,
    dimension: Any,
) -> tuple[float, float, float, float] | None:
    """Return the dimension's rendered text bounding box in CAD Y-up coordinates."""
    return _text_bounds(doc, dimension)


def dimension_axis(dimension: Any) -> str | None:
    """Return the public CAD dimension axis: 'x', 'y', or 'radial'.

    - Linear vertical dimension (dim line shifts along X) -> 'x'
    - Linear horizontal dimension (dim line shifts along Y) -> 'y'
    - Radial / diameter dimension -> 'radial'
    """
    dimtype = int(dimension.dxf.get("dimtype", 0)) & 15
    if dimtype in {3, 4} and (
        dimension.dxf.hasattr("text_midpoint")
        or (dimension.dxf.hasattr("defpoint") and dimension.dxf.hasattr("defpoint4"))
    ):
        return "radial"
    if dimtype not in {0, 1} or not dimension.dxf.hasattr("defpoint"):
        return None
    if (
        dimtype == 1
        and dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        point_2 = dimension.dxf.defpoint2
        point_3 = dimension.dxf.defpoint3
        angle = degrees(
            atan2(
                float(point_3.y) - float(point_2.y),
                float(point_3.x) - float(point_2.x),
            )
        )
    else:
        try:
            angle = float(dimension.dxf.angle)
        except (AttributeError, ValueError):
            angle = 0.0
            if dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr(
                "defpoint3"
            ):
                point_2 = dimension.dxf.defpoint2
                point_3 = dimension.dxf.defpoint3
                angle = degrees(
                    atan2(
                        float(point_3.y) - float(point_2.y),
                        float(point_3.x) - float(point_2.x),
                    )
                )
    angle %= 180.0
    return "x" if 45.0 < angle < 135.0 else "y"


def _movement_axis(dimension: Any) -> str | None:
    """Return the axis perpendicular to the dimension line for auto-layout.

    Linear dimensions translate along group 10 while defpoint2/defpoint3 stay
    on the measured geometry.  Radius and diameter dimensions keep group 10 and
    group 15 on the arc and shift only their text_midpoint when needed.
    """
    axis = dimension_axis(dimension)
    if axis == "radial":
        return "radial_y" if dimension.dxf.hasattr("text_midpoint") else None
    return axis


def _zero_safe(value: float) -> float:
    return 0.0 if abs(value) < 1e-9 else value


def _dimension_key_components(
    dimension: Any,
) -> tuple[str, tuple[float, float, float, float]]:
    """Build the deterministic base key and tie-break tuple from locked geometry."""
    dimtype = int(dimension.dxf.get("dimtype", 0)) & 15
    role = get_dimension_role(dimension) or "dim"
    axis = dimension_axis(dimension) or "unknown"
    try:
        measurement = float(dimension.get_measurement())
        if not isfinite(measurement):
            measurement = 0.0
    except Exception:
        try:
            measurement = float(dimension.dxf.get("actual_measurement", 0.0) or 0.0)
            if not isfinite(measurement):
                measurement = 0.0
        except Exception:
            measurement = 0.0

    if (
        dimtype in {0, 1}
        and dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        pts = sorted(
            (
                (float(p2.x), float(p2.y)),
                (float(p3.x), float(p3.y)),
            )
        )
        anchor_x = (pts[0][0] + pts[1][0]) / 2.0
        anchor_y = (pts[0][1] + pts[1][1]) / 2.0
        tie = (
            round(pts[0][0], 3),
            round(pts[0][1], 3),
            round(pts[1][0], 3),
            round(pts[1][1], 3),
        )
    elif (
        dimtype in {3, 4}
        and dimension.dxf.hasattr("defpoint")
        and dimension.dxf.hasattr("defpoint4")
    ):
        p1 = dimension.dxf.defpoint
        p4 = dimension.dxf.defpoint4
        pt1 = (float(p1.x), float(p1.y))
        pt4 = (float(p4.x), float(p4.y))
        if dimtype == 3:
            pts = sorted((pt1, pt4))
            anchor_x = (pts[0][0] + pts[1][0]) / 2.0
            anchor_y = (pts[0][1] + pts[1][1]) / 2.0
            tie = (
                round(pts[0][0], 3),
                round(pts[0][1], 3),
                round(pts[1][0], 3),
                round(pts[1][1], 3),
            )
        else:
            anchor_x = (pt1[0] + pt4[0]) / 2.0
            anchor_y = (pt1[1] + pt4[1]) / 2.0
            tie = (
                round(pt4[0], 3),
                round(pt4[1], 3),
                round(pt1[0], 3),
                round(pt1[1], 3),
            )
    elif dimension.dxf.hasattr("defpoint"):
        dp = dimension.dxf.defpoint
        anchor_x = float(dp.x)
        anchor_y = float(dp.y)
        tie = (round(anchor_x, 3), round(anchor_y, 3), 0.0, 0.0)
    else:
        anchor_x = 0.0
        anchor_y = 0.0
        tie = (0.0, 0.0, 0.0, 0.0)

    meas_r = _zero_safe(round(measurement, 2))
    ax_x_r = _zero_safe(round(anchor_x, 1))
    ax_y_r = _zero_safe(round(anchor_y, 1))
    base = f"{role}:{axis}:{meas_r:.2f}:{ax_x_r:.1f}:{ax_y_r:.1f}"
    return base, tie


def compute_dimension_keys(doc: Any) -> dict[str, str]:
    """Compute stable, deterministic handle -> dim_key map for all non-debug DIMENSIONs.

    Keys depend strictly on locked geometric definition points, XDATA role,
    dimension axis, and native measurement so they stay identical across Step 2
    preview (debug), Step 3 release DXF, and compact-mode rebuilds, and never
    drift after custom offsets are applied.
    """
    rows: list[tuple[str, tuple[float, float, float, float], str, str]] = []
    for dimension in doc.modelspace().query("DIMENSION"):
        layer = str(dimension.dxf.get("layer", "0"))
        if any(token in layer.upper() for token in _EXCLUDED_DIM_LAYERS):
            continue
        handle = str(dimension.dxf.get("handle", "") or "").strip()
        if not handle or handle == "0":
            continue
        base, tie = _dimension_key_components(dimension)
        raw_text = str(dimension.dxf.get("text", "") or "").strip()
        rows.append((base, tie, raw_text, handle))

    rows.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    counts: dict[str, int] = {}
    keys_by_handle: dict[str, str] = {}
    for base, _, _, handle in rows:
        index = counts.get(base, 0) + 1
        counts[base] = index
        keys_by_handle[handle] = base if index == 1 else f"{base}#{index}"
    return keys_by_handle


def normalize_dimension_offsets(offsets: Any) -> list[dict[str, Any]]:
    """Validate, clamp to [-60, 60] mm, filter near-zero, and deduplicate offsets."""
    if not offsets:
        return []
    deduped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    fallback_seq = 0
    for raw in offsets:
        if hasattr(raw, "model_dump"):
            item = raw.model_dump()
        elif isinstance(raw, dict):
            item = raw
        else:
            continue
        dim_key = str(item.get("dim_key") or "").strip()
        handle_raw = item.get("handle")
        handle = str(handle_raw).strip() if handle_raw is not None and str(handle_raw).strip() else None
        role_raw = item.get("role")
        role = str(role_raw).strip() if role_raw is not None and str(role_raw).strip() else None
        if not dim_key and not handle:
            continue
        try:
            dx = float(item.get("dx", 0.0))
            dy = float(item.get("dy", 0.0))
        except (TypeError, ValueError):
            continue
        if not (isfinite(dx) and isfinite(dy)):
            continue
        dx = max(-MAX_CUSTOM_OFFSET, min(MAX_CUSTOM_OFFSET, dx))
        dy = max(-MAX_CUSTOM_OFFSET, min(MAX_CUSTOM_OFFSET, dy))
        if abs(dx) < CUSTOM_OFFSET_EPS and abs(dy) < CUSTOM_OFFSET_EPS:
            # If an earlier entry in the same payload existed, drop it when reset to zero.
            if dim_key and dim_key in deduped:
                deduped.pop(dim_key, None)
            continue
        dx = _zero_safe(round(dx, 4))
        dy = _zero_safe(round(dy, 4))
        entry = {
            "dim_key": dim_key,
            "handle": handle,
            "role": role,
            "dx": dx,
            "dy": dy,
        }
        if dim_key:
            bucket = dim_key
        else:
            fallback_seq += 1
            bucket = f"__handle__:{handle}:{fallback_seq}"
        if bucket not in deduped:
            order.append(bucket)
        deduped[bucket] = entry
    return [deduped[bucket] for bucket in order if bucket in deduped]


def _collect_dimension_text(doc: Any, dimension: Any) -> DimensionText | None:
    bounds = _text_bounds(doc, dimension)
    if bounds is None:
        return None
    try:
        measurement = float(dimension.get_measurement())
    except Exception:
        measurement = None
    axis = _movement_axis(dimension)
    return DimensionText(
        handle=str(dimension.dxf.handle),
        measurement=measurement,
        text=_dimension_text(doc, dimension),
        bounds=bounds,
        axis=axis,
        movable=axis is not None,
    )


def collect_dimension_texts(doc: Any) -> list[DimensionText]:
    items = []
    for dimension in doc.modelspace().query("DIMENSION"):
        item = _collect_dimension_text(doc, dimension)
        if item is not None:
            items.append(item)
    return items


def _overlap_pairs(
    items: list[DimensionText],
    margin: float,
) -> list[tuple[DimensionText, DimensionText]]:
    pairs: list[tuple[DimensionText, DimensionText]] = []
    for index, first in enumerate(items):
        for second in items[index + 1 :]:
            if _overlaps(first.bounds, second.bounds, margin):
                pairs.append((first, second))
    return pairs


def _format_overlaps(
    pairs: list[tuple[DimensionText, DimensionText]],
) -> list[dict[str, Any]]:
    return [
        {
            "first_handle": first.handle,
            "first_text": first.text,
            "first_measurement": first.measurement,
            "second_handle": second.handle,
            "second_text": second.text,
            "second_measurement": second.measurement,
        }
        for first, second in pairs
    ]


def _overlaps(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
    margin: float,
) -> bool:
    """True when two text boxes are closer than ``margin`` on both axes."""
    return (
        first[0] < second[2] + margin
        and second[0] < first[2] + margin
        and first[1] < second[3] + margin
        and second[1] < first[3] + margin
    )


def find_dimension_text_overlaps(
    doc: Any,
    margin: float = TEXT_OVERLAP_MARGIN,
) -> list[dict[str, Any]]:
    items = collect_dimension_texts(doc)
    return _format_overlaps(_overlap_pairs(items, margin))


def _shift_toward(
    item: DimensionText,
    other: tuple[float, float, float, float],
    direction: int,
    margin: float,
) -> float | None:
    """Smallest signed shift that moves ``item`` clear of ``other``."""
    if item.axis == "x":
        if direction > 0:
            delta = other[2] + margin - item.bounds[0]
        else:
            delta = other[0] - margin - item.bounds[2]
    elif item.axis in {"y", "radial_y"}:
        if direction > 0:
            delta = other[3] + margin - item.bounds[1]
        else:
            delta = other[1] - margin - item.bounds[3]
    else:
        return None
    if delta * direction <= 0.0:
        return None
    return delta


def _best_move(
    overlaps: list[tuple[DimensionText, DimensionText]],
    items: list[DimensionText],
    margin: float,
) -> tuple[DimensionText, float] | None:
    best: tuple[float, DimensionText, float] | None = None
    for first, second in overlaps:
        for item, partner in ((first, second), (second, first)):
            if not item.movable or item.axis is None:
                continue
            for direction in (1, -1):
                required = _shift_toward(item, partner.bounds, direction, margin)
                if required is None:
                    continue
                for extra in (0.0, 1.0, 2.0, 4.0):
                    # Quantize outward moves to drafting increments so small
                    # font-metric differences do not change final coordinates.
                    delta = direction * ceil(abs(required) / 0.5) * 0.5 + direction * extra
                    if abs(delta) > MAX_LAYOUT_SHIFT:
                        continue
                    moved = item.shifted(delta)
                    if any(
                        other is not item
                        and _overlaps(moved, other.bounds, margin)
                        for other in items
                    ):
                        continue
                    # Prefer the smaller move; when two dimensions can both
                    # clear the collision by the same amount, move the larger
                    # (usually the fixed datum) rather than a small parameter.
                    measurement = item.measurement or 0.0
                    radial_penalty = 50.0 if item.axis == "radial_y" else 0.0
                    score = radial_penalty + abs(delta) - 0.01 * min(measurement, 100.0)
                    if best is None or score < best[0]:
                        best = (score, item, delta)
                    break
    if best is None:
        return None
    return best[1], best[2]


def _capture_texts(doc: Any, dimension: Any) -> list[tuple[str, str]]:
    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return []
    payload = []
    for entity in doc.blocks[name]:
        if entity.dxftype() == "TEXT":
            payload.append(("TEXT", str(entity.dxf.text or "")))
        elif entity.dxftype() == "MTEXT":
            payload.append(("MTEXT", str(entity.text or "")))
    return payload


def _restore_texts(doc: Any, dimension: Any, payload: list[tuple[str, str]]) -> None:
    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks or not payload:
        return
    entities = [
        entity
        for entity in doc.blocks[name]
        if entity.dxftype() in {"TEXT", "MTEXT"}
    ]
    for (kind, text), entity in zip(payload, entities):
        if entity.dxftype() != kind:
            continue
        if kind == "TEXT":
            entity.dxf.text = text
        else:
            entity.text = text


def _primary_text_position(
    doc: Any,
    dimension: Any,
) -> tuple[float, float, float] | None:
    name = dimension.dxf.get("geometry")
    if name and name in doc.blocks:
        for entity in doc.blocks[name]:
            kind = entity.dxftype()
            if kind == "MTEXT" and entity.dxf.hasattr("insert"):
                ins = entity.dxf.insert
                return (float(ins.x), float(ins.y), float(ins.z))
            if kind == "TEXT" and entity.dxf.hasattr("insert"):
                halign = int(entity.dxf.get("halign", 0))
                valign = int(entity.dxf.get("valign", 0))
                ins = entity.dxf.insert
                if (halign or valign) and entity.dxf.hasattr("align_point"):
                    ap = entity.dxf.align_point
                    if any(abs(v) > 1e-6 for v in (ap.x, ap.y)):
                        ins = ap
                return (float(ins.x), float(ins.y), float(ins.z))
    if dimension.dxf.hasattr("text_midpoint"):
        tm = dimension.dxf.text_midpoint
        return (float(tm.x), float(tm.y), float(tm.z))
    return None


def _shift_block_text_entities(
    block: Any,
    dx: float,
    dy: float,
) -> bool:
    moved = False
    for entity in block:
        kind = entity.dxftype()
        if kind == "MTEXT" and entity.dxf.hasattr("insert"):
            ins = entity.dxf.insert
            entity.dxf.insert = Vec3(float(ins.x) + dx, float(ins.y) + dy, float(ins.z))
            moved = True
        elif kind == "TEXT" and entity.dxf.hasattr("insert"):
            ins = entity.dxf.insert
            entity.dxf.insert = Vec3(float(ins.x) + dx, float(ins.y) + dy, float(ins.z))
            if entity.dxf.hasattr("align_point"):
                ap = entity.dxf.align_point
                halign = int(entity.dxf.get("halign", 0))
                valign = int(entity.dxf.get("valign", 0))
                if halign or valign or any(abs(v) > 1e-6 for v in (ap.x, ap.y)):
                    entity.dxf.align_point = Vec3(
                        float(ap.x) + dx,
                        float(ap.y) + dy,
                        float(ap.z),
                    )
            moved = True
    return moved


def _sync_linear_dimension_tail(
    doc: Any,
    dimension: Any,
    axis: str,
) -> None:
    """Keep the dimension line tail cleanly extended under shifted linear text."""
    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return
    if not (
        dimension.dxf.hasattr("defpoint")
        and dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        return
    bounds = _text_bounds(doc, dimension)
    if bounds is None:
        return

    block = doc.blocks[name]
    is_horizontal = axis == "y"
    defpt = dimension.dxf.defpoint
    p2 = dimension.dxf.defpoint2
    p3 = dimension.dxf.defpoint3
    if is_horizontal:
        dim_coord = float(defpt.y)
        ext_min, ext_max = sorted((float(p2.x), float(p3.x)))
        text_min, text_max = bounds[0], bounds[2]
    else:
        dim_coord = float(defpt.x)
        ext_min, ext_max = sorted((float(p2.y), float(p3.y)))
        text_min, text_max = bounds[1], bounds[3]

    # Detect whether arrowheads sit outside [ext_min, ext_max] so we preserve
    # their short stems when the text moves to the opposite side or back inside.
    pos_arrow_outer: float | None = None
    neg_arrow_outer: float | None = None
    for entity in block:
        if entity.dxftype() == "SOLID":
            coords = [
                float(getattr(entity.dxf, attr).x if is_horizontal else getattr(entity.dxf, attr).y)
                for attr in ("vtx0", "vtx1", "vtx2")
                if entity.dxf.hasattr(attr)
            ]
            if not coords:
                continue
            if max(coords) > ext_max + 0.1 and min(coords) >= ext_max - 0.05:
                pos_arrow_outer = max(pos_arrow_outer or max(coords), max(coords))
            if min(coords) < ext_min - 0.1 and max(coords) <= ext_min + 0.05:
                neg_arrow_outer = min(neg_arrow_outer or min(coords), min(coords))

    line_attribs: dict[str, Any] = {}
    pos_tail_starts: list[float] = []
    neg_tail_starts: list[float] = []
    for entity in list(block):
        if entity.dxftype() != "LINE":
            continue
        start = entity.dxf.start
        end = entity.dxf.end
        if is_horizontal:
            on_dim_line = (
                abs(float(start.y) - dim_coord) <= 1e-3
                and abs(float(end.y) - dim_coord) <= 1e-3
            )
            c0, c1 = sorted((float(start.x), float(end.x)))
        else:
            on_dim_line = (
                abs(float(start.x) - dim_coord) <= 1e-3
                and abs(float(end.x) - dim_coord) <= 1e-3
            )
            c0, c1 = sorted((float(start.y), float(end.y)))
        if not on_dim_line:
            continue
        if not line_attribs:
            line_attribs = {
                key: entity.dxf.get(key)
                for key in ("color", "linetype", "lineweight")
                if entity.dxf.hasattr(key)
            }
        if c0 >= ext_max - 1e-3 and c1 > ext_max + 1e-3:
            pos_tail_starts.append(c0)
            block.delete_entity(entity)
        elif c1 <= ext_min + 1e-3 and c0 < ext_min - 1e-3:
            neg_tail_starts.append(c1)
            block.delete_entity(entity)

    tail_padding = 1.5
    default_stem = 2.5
    pos_start = (
        pos_arrow_outer
        if pos_arrow_outer is not None
        else (min(pos_tail_starts) if pos_tail_starts and min(pos_tail_starts) > ext_max + 0.1 else ext_max)
    )
    neg_start = (
        neg_arrow_outer
        if neg_arrow_outer is not None
        else (max(neg_tail_starts) if neg_tail_starts and max(neg_tail_starts) < ext_min - 0.1 else ext_min)
    )

    if text_max > ext_max + 0.25:
        tail_end = max(text_max + tail_padding, pos_start + default_stem)
        if is_horizontal:
            block.add_line((pos_start, dim_coord, 0.0), (tail_end, dim_coord, 0.0), dxfattribs=line_attribs)
        else:
            block.add_line((dim_coord, pos_start, 0.0), (dim_coord, tail_end, 0.0), dxfattribs=line_attribs)
    elif pos_arrow_outer is not None or (pos_tail_starts and min(pos_tail_starts) > ext_max + 0.1):
        # Preserve a short outside arrow stem when arrows sit outside.
        stem_end = pos_start + default_stem
        if is_horizontal:
            block.add_line((pos_start, dim_coord, 0.0), (stem_end, dim_coord, 0.0), dxfattribs=line_attribs)
        else:
            block.add_line((dim_coord, pos_start, 0.0), (dim_coord, stem_end, 0.0), dxfattribs=line_attribs)

    if text_min < ext_min - 0.25:
        tail_end = min(text_min - tail_padding, neg_start - default_stem)
        if is_horizontal:
            block.add_line((neg_start, dim_coord, 0.0), (tail_end, dim_coord, 0.0), dxfattribs=line_attribs)
        else:
            block.add_line((dim_coord, neg_start, 0.0), (dim_coord, tail_end, 0.0), dxfattribs=line_attribs)
    elif neg_arrow_outer is not None or (neg_tail_starts and max(neg_tail_starts) < ext_min - 0.1):
        stem_end = neg_start - default_stem
        if is_horizontal:
            block.add_line((neg_start, dim_coord, 0.0), (stem_end, dim_coord, 0.0), dxfattribs=line_attribs)
        else:
            block.add_line((dim_coord, neg_start, 0.0), (dim_coord, stem_end, 0.0), dxfattribs=line_attribs)


def _apply_linear_custom_offset(
    doc: Any,
    dimension: Any,
    dx: float,
    dy: float,
    axis: str,
) -> bool:
    """Apply a CAD-safe (dx, dy) offset to a linear dimension without touching defpoint2/3."""
    if not (
        dimension.dxf.hasattr("defpoint")
        and dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        return False

    orig_defpoint = Vec3(dimension.dxf.defpoint)
    text_payload = _capture_texts(doc, dimension)
    before_text_pos = _primary_text_position(doc, dimension)
    custom_layout = getattr(dimension, "_cad_custom_dimension_layout", None)
    perp_delta = dy if axis == "y" else dx

    if abs(perp_delta) >= CUSTOM_OFFSET_EPS:
        if axis == "y":
            dimension.dxf.defpoint = Vec3(
                float(orig_defpoint.x),
                float(orig_defpoint.y) + dy,
                float(orig_defpoint.z),
            )
        else:
            dimension.dxf.defpoint = Vec3(
                float(orig_defpoint.x) + dx,
                float(orig_defpoint.y),
                float(orig_defpoint.z),
            )
        try:
            dimension.render()
        except Exception:
            dimension.dxf.defpoint = orig_defpoint
            return False
        _restore_texts(doc, dimension, text_payload)
        if custom_layout and custom_layout.get("kind") == "linear_outside":
            from .dimension_writer import apply_linear_outside_extension

            apply_linear_outside_extension(
                dimension,
                str(custom_layout["direction"]),
                gap_from_boundary=float(custom_layout.get("gap_from_boundary", 2.0)),
                tail_padding=float(custom_layout.get("tail_padding", 1.5)),
            )
            _restore_texts(doc, dimension, text_payload)

    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return abs(perp_delta) >= CUSTOM_OFFSET_EPS
    block = doc.blocks[name]

    current_text_pos = _primary_text_position(doc, dimension)
    if before_text_pos is not None and current_text_pos is not None:
        target_tx = before_text_pos[0] + dx
        target_ty = before_text_pos[1] + dy
        shift_x = target_tx - current_text_pos[0]
        shift_y = target_ty - current_text_pos[1]
        if abs(shift_x) >= 1e-6 or abs(shift_y) >= 1e-6:
            _shift_block_text_entities(block, shift_x, shift_y)
        dimension.dxf.text_midpoint = Vec3(target_tx, target_ty, float(orig_defpoint.z))
    elif current_text_pos is not None:
        para_dx = dx if axis == "y" else 0.0
        para_dy = dy if axis == "x" else 0.0
        if abs(para_dx) >= 1e-6 or abs(para_dy) >= 1e-6:
            _shift_block_text_entities(block, para_dx, para_dy)
        dimension.dxf.text_midpoint = Vec3(
            current_text_pos[0] + para_dx,
            current_text_pos[1] + para_dy,
            float(orig_defpoint.z),
        )

    dimension.dxf.dimtype = int(dimension.dxf.dimtype) | 128
    _sync_linear_dimension_tail(doc, dimension, axis)
    return True


def _translate_dimension(
    doc: Any,
    handle: str,
    delta: float,
    axis: str,
    *,
    dimension: Any | None = None,
) -> bool:
    if dimension is None:
        matched = doc.modelspace().query(f'DIMENSION[handle=="{handle}"]')
        if not matched:
            return False
        dimension = matched[0]
    if axis == "radial_y":
        return _translate_radial_dimension_text(doc, dimension, delta)
    if not dimension.dxf.hasattr("defpoint"):
        return False
    text_payload = _capture_texts(doc, dimension)
    point = dimension.dxf.defpoint
    if axis == "x":
        dimension.dxf.defpoint = Vec3(point.x + delta, point.y, point.z)
    else:
        dimension.dxf.defpoint = Vec3(point.x, point.y + delta, point.z)
    try:
        dimension.render()
    except Exception:
        # Leave the drawing unchanged when a template dimension cannot be
        # re-rendered; the overlap audit will keep release blocked.
        dimension.dxf.defpoint = point
        return False
    _restore_texts(doc, dimension, text_payload)
    custom_layout = getattr(dimension, "_cad_custom_dimension_layout", None)
    if custom_layout and custom_layout.get("kind") == "linear_outside":
        from .dimension_writer import apply_linear_outside_extension

        apply_linear_outside_extension(
            dimension,
            str(custom_layout["direction"]),
            gap_from_boundary=float(custom_layout.get("gap_from_boundary", 2.0)),
            tail_padding=float(custom_layout.get("tail_padding", 1.5)),
        )
        _restore_texts(doc, dimension, text_payload)
    return True


def _point_near(point: Any, anchors: list[tuple[float, float]], tol: float = 0.02) -> bool:
    px, py = float(point.x), float(point.y)
    return any(hypot(px - ax, py - ay) <= tol for ax, ay in anchors)


def _solid_arrow_geometry(
    entity: Any,
) -> tuple[tuple[float, float], tuple[float, float], float, float, float] | None:
    """Extract (tip_xy, base_mid_xy, arrow_len, half_w, z) from a triangle SOLID."""
    if not (
        entity.dxf.hasattr("vtx0")
        and entity.dxf.hasattr("vtx1")
        and entity.dxf.hasattr("vtx2")
    ):
        return None
    pts = [
        (float(entity.dxf.vtx0.x), float(entity.dxf.vtx0.y)),
        (float(entity.dxf.vtx1.x), float(entity.dxf.vtx1.y)),
        (float(entity.dxf.vtx2.x), float(entity.dxf.vtx2.y)),
    ]
    z = float(entity.dxf.vtx0.z)
    # The two base corners form the shortest edge of the arrowhead triangle.
    edges = [
        (hypot(pts[1][0] - pts[2][0], pts[1][1] - pts[2][1]), 0, 1, 2),
        (hypot(pts[0][0] - pts[2][0], pts[0][1] - pts[2][1]), 1, 0, 2),
        (hypot(pts[0][0] - pts[1][0], pts[0][1] - pts[1][1]), 2, 0, 1),
    ]
    base_width, tip_idx, b1_idx, b2_idx = min(edges, key=lambda item: item[0])
    tip = pts[tip_idx]
    b1 = pts[b1_idx]
    b2 = pts[b2_idx]
    base_mid = ((b1[0] + b2[0]) / 2.0, (b1[1] + b2[1]) / 2.0)
    arrow_len = hypot(base_mid[0] - tip[0], base_mid[1] - tip[1])
    if arrow_len <= 1e-6:
        return None
    half_w = max(base_width / 2.0, arrow_len / 6.0)
    return tip, base_mid, arrow_len, half_w, z


def _realign_solid_arrow(
    entity: Any,
    tip: tuple[float, float],
    free_end: tuple[float, float],
    arrow_len: float,
    half_w: float,
    z: float,
) -> tuple[float, float] | None:
    dx = free_end[0] - tip[0]
    dy = free_end[1] - tip[1]
    length = hypot(dx, dy)
    if length <= 1e-9:
        return None
    ux = dx / length
    uy = dy / length
    base_x = tip[0] + ux * arrow_len
    base_y = tip[1] + uy * arrow_len
    px = -uy * half_w
    py = ux * half_w
    entity.dxf.vtx0 = (tip[0], tip[1], z)
    entity.dxf.vtx1 = (base_x + px, base_y + py, z)
    entity.dxf.vtx2 = (base_x - px, base_y - py, z)
    entity.dxf.vtx3 = (base_x - px, base_y - py, z)
    return (base_x, base_y)


def _translate_radial_dimension_text(
    doc: Any,
    dimension: Any,
    delta_y: float,
    *,
    delta_x: float = 0.0,
) -> bool:
    """Shift radial/diameter text in 2D and realign external leader without moving defpoints."""
    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return False
    dimtype = int(dimension.dxf.get("dimtype", 0)) & 15
    is_diameter = dimtype == 3

    center_anchors: list[tuple[float, float]] = []
    target_anchors: list[tuple[float, float]] = []
    if dimension.dxf.hasattr("defpoint"):
        pt = dimension.dxf.defpoint
        pt_xy = (float(pt.x), float(pt.y))
        if is_diameter:
            target_anchors.append(pt_xy)
        else:
            center_anchors.append(pt_xy)
    if dimension.dxf.hasattr("defpoint4"):
        pt = dimension.dxf.defpoint4
        target_anchors.append((float(pt.x), float(pt.y)))

    if dimension.dxf.hasattr("text_midpoint"):
        midpoint = dimension.dxf.text_midpoint
        dimension.dxf.text_midpoint = Vec3(
            float(midpoint.x) + delta_x,
            float(midpoint.y) + delta_y,
            float(midpoint.z),
        )
    dimension.dxf.dimtype = int(dimension.dxf.dimtype) | 128

    block = doc.blocks[name]
    solid_arrows: list[tuple[Any, tuple[float, float], tuple[float, float], float, float, float]] = []
    if not is_diameter:
        for entity in block:
            if entity.dxftype() == "SOLID":
                geom = _solid_arrow_geometry(entity)
                if geom is not None:
                    solid_arrows.append((entity, *geom))

    moved = _shift_block_text_entities(block, delta_x, delta_y)

    leader_target: tuple[float, float] | None = None
    old_leader_free_end: tuple[float, float] | None = None
    leader_free_end: tuple[float, float] | None = None
    realigned_solids: set[int] = set()

    for entity in block:
        if entity.dxftype() != "LINE":
            continue
        start = entity.dxf.start
        end = entity.dxf.end
        start_at_center = _point_near(start, center_anchors)
        end_at_center = _point_near(end, center_anchors)
        if start_at_center or end_at_center:
            # Internal radius bar from arc center toward arrow tip/base: leave pinned
            # to avoid detaching it from the arrowhead on defpoint4.
            continue

        start_at_target = _point_near(start, target_anchors, tol=0.05)
        end_at_target = _point_near(end, target_anchors, tol=0.05)
        if start_at_target and end_at_target:
            # Internal diameter bar connecting defpoint and defpoint4: leave pinned.
            continue
        if start_at_target and not end_at_target:
            old_free = (float(end.x), float(end.y))
            new_end = Vec3(float(end.x) + delta_x, float(end.y) + delta_y, float(end.z))
            entity.dxf.end = new_end
            leader_target = (float(start.x), float(start.y))
            old_leader_free_end = old_free
            leader_free_end = (float(new_end.x), float(new_end.y))
            continue
        if end_at_target and not start_at_target:
            old_free = (float(start.x), float(start.y))
            new_start = Vec3(float(start.x) + delta_x, float(start.y) + delta_y, float(start.z))
            entity.dxf.start = new_start
            leader_target = (float(end.x), float(end.y))
            old_leader_free_end = old_free
            leader_free_end = (float(new_start.x), float(new_start.y))
            continue

        # Handle AutoCAD template radial leaders anchored at the SOLID arrow base
        # (for example 2-R0.50 / R15.00 where the internal bar stops at the arrow tip
        # and the external leader starts at the arrowhead base midpoint).
        matched_arrow = None
        anchored_end = None
        for solid_entry in solid_arrows:
            _, tip, base_mid, _, _, _ = solid_entry
            if _point_near(start, [base_mid], tol=0.06):
                matched_arrow = solid_entry
                anchored_end = "start"
                break
            if _point_near(end, [base_mid], tol=0.06):
                matched_arrow = solid_entry
                anchored_end = "end"
                break

        if matched_arrow is not None and anchored_end is not None:
            solid_entity, tip, _, arrow_len, half_w, solid_z = matched_arrow
            if anchored_end == "start":
                new_free = Vec3(float(end.x) + delta_x, float(end.y) + delta_y, float(end.z))
                entity.dxf.end = new_free
                new_base = _realign_solid_arrow(
                    solid_entity, tip, (float(new_free.x), float(new_free.y)), arrow_len, half_w, solid_z
                )
                if new_base is not None:
                    realigned_solids.add(id(solid_entity))
                    if hypot(float(new_free.x) - tip[0], float(new_free.y) - tip[1]) > arrow_len:
                        entity.dxf.start = Vec3(new_base[0], new_base[1], float(start.z))
                    else:
                        entity.dxf.start = Vec3(tip[0], tip[1], float(start.z))
            else:
                new_free = Vec3(float(start.x) + delta_x, float(start.y) + delta_y, float(start.z))
                entity.dxf.start = new_free
                new_base = _realign_solid_arrow(
                    solid_entity, tip, (float(new_free.x), float(new_free.y)), arrow_len, half_w, solid_z
                )
                if new_base is not None:
                    realigned_solids.add(id(solid_entity))
                    if hypot(float(new_free.x) - tip[0], float(new_free.y) - tip[1]) > arrow_len:
                        entity.dxf.end = Vec3(new_base[0], new_base[1], float(end.z))
                    else:
                        entity.dxf.end = Vec3(tip[0], tip[1], float(end.z))
            continue

        # Free text-landing shelf line: translate cleanly with the text.
        entity.dxf.start = Vec3(
            float(start.x) + delta_x,
            float(start.y) + delta_y,
            float(start.z),
        )
        entity.dxf.end = Vec3(
            float(end.x) + delta_x,
            float(end.y) + delta_y,
            float(end.z),
        )

    if (
        not is_diameter
        and leader_target is not None
        and leader_free_end is not None
        and old_leader_free_end is not None
    ):
        old_dx = old_leader_free_end[0] - leader_target[0]
        old_dy = old_leader_free_end[1] - leader_target[1]
        new_dx = leader_free_end[0] - leader_target[0]
        new_dy = leader_free_end[1] - leader_target[1]
        old_len = hypot(old_dx, old_dy)
        new_len = hypot(new_dx, new_dy)
        if new_len > 1e-9:
            for solid_entity, tip, _, arrow_len, half_w, solid_z in solid_arrows:
                if id(solid_entity) in realigned_solids:
                    continue
                if hypot(tip[0] - leader_target[0], tip[1] - leader_target[1]) > 0.05:
                    continue
                _realign_solid_arrow(
                    solid_entity,
                    leader_target,
                    leader_free_end,
                    max(arrow_len, 1.0),
                    half_w,
                    solid_z,
                )
            if old_len > 1e-9:
                delta_theta = degrees(atan2(new_dy, new_dx)) - degrees(atan2(old_dy, old_dx))
                for entity in block:
                    if entity.dxftype() != "INSERT" or not entity.dxf.hasattr("insert"):
                        continue
                    ins = entity.dxf.insert
                    if hypot(float(ins.x) - leader_target[0], float(ins.y) - leader_target[1]) > 0.05:
                        continue
                    old_rot = float(entity.dxf.get("rotation", 0.0))
                    entity.dxf.rotation = (old_rot + delta_theta) % 360.0
    return moved


def apply_custom_dimension_offsets(
    doc: Any,
    offsets: Any,
) -> list[dict[str, Any]]:
    """Apply operator-supplied dimension offsets after auto-layout.

    Never alters measured values or geometric definition points (`defpoint2`/
    `defpoint3` on linear dimensions; `defpoint`/`defpoint4` on radial/diameter
    dimensions). Returns a list of applied offset audit records.
    """
    normalized = normalize_dimension_offsets(offsets)
    if not normalized:
        return []

    keys_by_handle = compute_dimension_keys(doc)
    dim_by_handle: dict[str, Any] = {}
    dim_by_key: dict[str, Any] = {}
    for dimension in doc.modelspace().query("DIMENSION"):
        handle = str(dimension.dxf.get("handle", "") or "").strip()
        if not handle or handle == "0":
            continue
        dim_by_handle[handle] = dimension
        dim_by_handle[handle.upper()] = dimension
        dim_by_handle[handle.lower()] = dimension
        dim_key = keys_by_handle.get(handle)
        if dim_key:
            dim_by_key[dim_key] = dimension

    applied: list[dict[str, Any]] = []
    for entry in normalized:
        dim_key = entry["dim_key"]
        handle = entry["handle"]
        role = entry["role"]
        dx = float(entry["dx"])
        dy = float(entry["dy"])

        dimension = dim_by_key.get(dim_key) if dim_key else None
        if dimension is None and not dim_key and handle:
            candidate = (
                dim_by_handle.get(handle)
                or dim_by_handle.get(handle.upper())
                or dim_by_handle.get(handle.lower())
            )
            if candidate is not None:
                cand_role = get_dimension_role(candidate)
                if role is None or cand_role is None or cand_role == role:
                    dimension = candidate
        if dimension is None:
            continue

        axis = dimension_axis(dimension)
        if axis is None:
            continue
        before = _text_bounds(doc, dimension)
        if axis in {"x", "y"}:
            ok = _apply_linear_custom_offset(doc, dimension, dx, dy, axis)
        elif axis == "radial":
            ok = _translate_radial_dimension_text(doc, dimension, dy, delta_x=dx)
        else:
            ok = False
        if not ok:
            continue
        after = _text_bounds(doc, dimension)
        actual_handle = str(dimension.dxf.handle)
        applied.append(
            {
                "dim_key": keys_by_handle.get(actual_handle, dim_key),
                "handle": actual_handle,
                "role": get_dimension_role(dimension) or role,
                "axis": axis,
                "dx": dx,
                "dy": dy,
                "before": list(before) if before is not None else None,
                "after": list(after) if after is not None else None,
            }
        )
    return applied


def place_center_opening_dimensions_outside(doc: Any) -> None:
    """Place dual-section entry labels above the opening and outside its right edge."""
    # The entry opening is too narrow to carry its own text between the
    # extension lines. Lift its dimension line above the measured edge and
    # extend the text to the right; actual measured endpoints stay untouched.
    from .dimension_writer import apply_linear_outside_extension

    for dimension in doc.modelspace().query("DIMENSION"):
        if get_dimension_role(dimension) != SECTION_CENTER_OPENING:
            continue
        point = dimension.dxf.defpoint
        edge_y = max(dimension.dxf.defpoint2.y, dimension.dxf.defpoint3.y)
        dimension.dxf.defpoint = Vec3(point.x, max(point.y, edge_y + 4.0), point.z)
        apply_linear_outside_extension(dimension, "right")


def resolve_dimension_text_overlaps(
    doc: Any,
    margin: float = TEXT_OVERLAP_MARGIN,
    max_moves: int = MAX_LAYOUT_MOVES,
) -> dict[str, Any]:
    """Offset colliding dimension lines until annotation text is readable.

    Linear dimension lines are translated along the axis perpendicular to their
    own direction.  Their extension points are left untouched, so measurements
    and definition-point binding stay valid; only the annotation offset moves.
    """
    dim_by_handle: dict[str, Any] = {}
    items: list[DimensionText] = []
    index_by_handle: dict[str, int] = {}
    for dimension in doc.modelspace().query("DIMENSION"):
        handle = str(dimension.dxf.handle)
        dim_by_handle[handle] = dimension
        item = _collect_dimension_text(doc, dimension)
        if item is not None:
            index_by_handle[handle] = len(items)
            items.append(item)

    overlaps = _overlap_pairs(items, margin)
    initial_count = len(overlaps)
    if not overlaps:
        return {
            "margin": margin,
            "initial_overlap_count": 0,
            "moves": [],
            "remaining_overlaps": [],
            "release_allowed": True,
        }

    moves = []
    for _ in range(max_moves):
        if not overlaps:
            break
        choice = _best_move(overlaps, items, margin)
        if choice is None:
            break
        item, delta = choice
        dimension = dim_by_handle.get(item.handle)
        if not _translate_dimension(
            doc,
            item.handle,
            delta,
            item.axis or "y",
            dimension=dimension,
        ):
            break
        refreshed = (
            _collect_dimension_text(doc, dimension)
            if dimension is not None
            else None
        )
        idx = index_by_handle.get(item.handle)
        if idx is not None and refreshed is not None:
            items[idx] = refreshed
        moves.append(
            {
                "handle": item.handle,
                "text": item.text,
                "axis": item.axis,
                "delta": round(delta, 6),
                "before": list(item.bounds),
                "after": list(refreshed.bounds) if refreshed else list(item.shifted(delta)),
            }
        )
        overlaps = _overlap_pairs(items, margin)
    remaining = _format_overlaps(overlaps)
    return {
        "margin": margin,
        "initial_overlap_count": initial_count,
        "moves": moves,
        "remaining_overlaps": remaining,
        "release_allowed": not remaining,
    }
