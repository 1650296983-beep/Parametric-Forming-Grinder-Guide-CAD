from __future__ import annotations

from dataclasses import dataclass
from math import atan2, ceil, cos, degrees, hypot, isfinite, radians, sin
from typing import Any

from ezdxf.math import Vec3
from ezdxf.tools.text import plain_text

from .annotation_metrics import annotation_text_extents
from .dimension_roles import (
    SECTION_CENTER_OPENING,
    SECTION_R_FORM,
    SECTION_RELIEF_DIAMETER,
    SECTION_RELIEF_RADIUS,
    WHEEL_RADIUS,
    get_dimension_role,
)
from .dimension_writer import (
    build_aligned_radial_block,
    find_matching_physical_arcs,
    read_radial_extension_xdata,
    select_nearest_physical_arc,
)
from .global_rules import format_dimension, round_dimension

CAD_DIM_BASE_TEXT_APPID = "CAD_DIM_BASE_TEXT"
_ALIGNED_RADIAL_ROLES = frozenset({SECTION_R_FORM.lower(), WHEEL_RADIUS.lower(), "wheel_r80"})
_DOGLEGGED_RADIAL_ROLES = frozenset({SECTION_RELIEF_DIAMETER.lower(), SECTION_RELIEF_RADIUS.lower(), "relief"})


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


def is_aligned_radial_dimension(dimension: Any) -> bool:
    """Return True when a DIMENSION uses GB/ISO aligned concave radial + arc-extension style."""
    dimtype = int(dimension.dxf.get("dimtype", 0)) & 15
    if dimtype != 4:
        return False
    role = (get_dimension_role(dimension) or "").strip().lower()
    if role in _ALIGNED_RADIAL_ROLES:
        return True
    if role in _DOGLEGGED_RADIAL_ROLES:
        return False
    raw_text = str(dimension.dxf.get("text", "") or "").strip()
    if raw_text.startswith(("2-", "4-")) or any(
        sym in raw_text for sym in ("∅", "Ø", "Φ", "φ", "%%c", "%%C")
    ):
        return False
    try:
        meas = float(dimension.get_measurement())
    except Exception:
        try:
            meas = float(dimension.dxf.get("actual_measurement", 0.0) or 0.0)
        except Exception:
            meas = 0.0
    return isfinite(meas) and meas > 5.0


def radial_dimension_style(dimension: Any) -> str:
    """Return ``'aligned_arc_extension'`` for large-R radii and ``'dogleg'`` for reliefs/diameters."""
    return "aligned_arc_extension" if is_aligned_radial_dimension(dimension) else "dogleg"


def set_dimension_base_text_cad(
    doc: Any,
    dimension: Any,
    pos_xy: tuple[float, float],
) -> None:
    """Persist the un-offset baseline text midpoint (CAD Y-up) in XDATA to prevent 2nd-drag jump."""
    bx, by = float(pos_xy[0]), float(pos_xy[1])
    if not (isfinite(bx) and isfinite(by)):
        return
    if doc is not None and CAD_DIM_BASE_TEXT_APPID not in doc.appids:
        doc.appids.add(CAD_DIM_BASE_TEXT_APPID)
    tags = [(1040, bx), (1040, by)]
    if is_aligned_radial_dimension(dimension):
        # Preserve the original radial line as well as the rendered text center.
        # Later drags rotate defpoint4, so projecting onto the new line would drift.
        ox, oy = aligned_radial_drag_origin_cad(dimension, (bx, by))
        tags.extend([(1040, ox), (1040, oy)])
    dimension.set_xdata(CAD_DIM_BASE_TEXT_APPID, tags)


def _base_text_coords(dimension: Any) -> list[float]:
    try:
        tags = dimension.get_xdata(CAD_DIM_BASE_TEXT_APPID)
    except Exception:
        return []
    return [float(tag.value) for tag in tags if tag.code == 1040]


def get_dimension_base_text_cad(dimension: Any) -> tuple[float, float] | None:
    """Read the un-offset baseline text midpoint (CAD Y-up) from XDATA when present."""
    coords = _base_text_coords(dimension)
    if len(coords) >= 2 and isfinite(coords[0]) and isfinite(coords[1]):
        return (coords[0], coords[1])
    return None


def aligned_radial_drag_origin_cad(
    dimension: Any, base_text: tuple[float, float]
) -> tuple[float, float]:
    """Return the unshifted text's foot on its radial leader, before the text gap."""
    coords = _base_text_coords(dimension)
    if len(coords) >= 4 and isfinite(coords[2]) and isfinite(coords[3]):
        return coords[2], coords[3]
    center = dimension.dxf.defpoint
    radial = dimension.dxf.defpoint4 - center
    length_squared = radial.x**2 + radial.y**2
    if length_squared <= 1e-12:
        return base_text
    along = ((base_text[0] - center.x) * radial.x + (base_text[1] - center.y) * radial.y) / length_squared
    return center.x + along * radial.x, center.y + along * radial.y


def dimension_text_center_cad(
    doc: Any,
    dimension: Any,
) -> tuple[float, float] | None:
    """Return the dimension's rendered text center in CAD Y-up coordinates."""
    bounds = _text_bounds(doc, dimension)
    if bounds is not None:
        cx = (bounds[0] + bounds[2]) / 2.0
        cy = (bounds[1] + bounds[3]) / 2.0
        if isfinite(cx) and isfinite(cy):
            return (cx, cy)
    primary = _primary_text_position(doc, dimension)
    if primary is not None and isfinite(primary[0]) and isfinite(primary[1]):
        return (primary[0], primary[1])
    return None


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
        elif is_aligned_radial_dimension(dimension):
            # Stable across radial angle drags: key strictly on circle center + radius
            # (never defpoint4, which moves along the concentric circle when dragged).
            anchor_x = pt1[0]
            anchor_y = pt1[1]
            tie = (
                round(pt1[0], 3),
                round(pt1[1], 3),
                round_dimension(measurement, 3),
                0.0,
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

    # Subtracting DXF coordinates to measure a rotated radius can straddle a
    # half-step by a few ulps. Use the label's precision for the stable key.
    meas_r = round_dimension(measurement) if dimtype == 4 else _zero_safe(round(measurement, 2))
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
        elif entity.dxftype() == "INSERT" and entity.dxf.hasattr("insert"):
            ins = entity.dxf.insert
            rot_rad = radians(float(entity.dxf.get("rotation", 0.0) or 0.0))
            scale = abs(float(entity.dxf.get("xscale", 1.0) or 1.0))
            if scale <= 1e-6:
                continue
            tip_c = float(ins.x) if is_horizontal else float(ins.y)
            base_x = float(ins.x) - cos(rot_rad) * scale
            base_y = float(ins.y) - sin(rot_rad) * scale
            base_c = base_x if is_horizontal else base_y
            c_min, c_max = sorted((tip_c, base_c))
            if c_max > ext_max + 0.1 and c_min >= ext_max - 0.05:
                pos_arrow_outer = max(pos_arrow_outer or c_max, c_max)
            if c_min < ext_min - 0.1 and c_max <= ext_min + 0.05:
                neg_arrow_outer = min(neg_arrow_outer or c_min, c_min)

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
                for key in ("layer", "color", "linetype", "lineweight")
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


def _relocate_linear_block_in_place(
    dimension: Any,
    block: Any,
    axis: str,
    old_defpoint: Vec3,
    perp_delta: float,
) -> None:
    """Relocate a linear dimension's existing *D block in-place by perp_delta.

    Preserves exact original arrowhead geometry/blocks, extension-line gaps and
    overshoots, font, height, and colors while keeping defpoint2/defpoint3
    100% locked.
    """
    is_horizontal = axis == "y"
    p2 = dimension.dxf.defpoint2
    p3 = dimension.dxf.defpoint3
    p2_xy = (float(p2.x), float(p2.y))
    p3_xy = (float(p3.x), float(p3.y))
    old_dp_xy = (float(old_defpoint.x), float(old_defpoint.y))

    old_dim_coord = old_dp_xy[1] if is_horizontal else old_dp_xy[0]
    new_dim_coord = old_dim_coord + perp_delta
    p2_para, p2_perp = (p2_xy[0], p2_xy[1]) if is_horizontal else (p2_xy[1], p2_xy[0])
    p3_para, p3_perp = (p3_xy[0], p3_xy[1]) if is_horizontal else (p3_xy[1], p3_xy[0])
    perp_dx = 0.0 if is_horizontal else perp_delta
    perp_dy = perp_delta if is_horizontal else 0.0

    locked_p2 = False
    locked_p3 = False
    for entity in block:
        kind = entity.dxftype()
        if kind == "POINT" and entity.dxf.hasattr("location"):
            loc = entity.dxf.location
            lx, ly, lz = float(loc.x), float(loc.y), float(loc.z)
            if not locked_p2 and hypot(lx - p2_xy[0], ly - p2_xy[1]) <= 1e-3:
                locked_p2 = True
                continue
            if not locked_p3 and hypot(lx - p3_xy[0], ly - p3_xy[1]) <= 1e-3:
                locked_p3 = True
                continue
            if hypot(lx - old_dp_xy[0], ly - old_dp_xy[1]) <= 1e-3:
                entity.dxf.location = Vec3(lx + perp_dx, ly + perp_dy, lz)
            continue

        if kind == "LINE":
            start = entity.dxf.start
            end = entity.dxf.end
            sx, sy, sz = float(start.x), float(start.y), float(start.z)
            ex, ey, ez = float(end.x), float(end.y), float(end.z)
            s_para, s_perp = (sx, sy) if is_horizontal else (sy, sx)
            e_para, e_perp = (ex, ey) if is_horizontal else (ey, ex)
            avg_para = (s_para + e_para) / 2.0
            dist_p2 = abs(avg_para - p2_para)
            dist_p3 = abs(avg_para - p3_para)
            is_extension = (
                abs(s_para - e_para) <= 0.02
                and abs(s_perp - e_perp) > 1e-4
                and min(dist_p2, dist_p3) <= 0.05
            )
            if is_extension:
                ref_perp = p2_perp if dist_p2 <= dist_p3 else p3_perp
                old_dir = old_dim_coord - ref_perp
                if abs(old_dir) > 1e-6:
                    old_sign = 1.0 if old_dir > 0.0 else -1.0
                    s_proj = (s_perp - ref_perp) * old_sign
                    e_proj = (e_perp - ref_perp) * old_sign
                    start_is_outer = s_proj > e_proj
                else:
                    start_is_outer = abs(s_perp - ref_perp) > abs(e_perp - ref_perp)
                    outer_tmp = s_perp if start_is_outer else e_perp
                    inner_tmp = e_perp if start_is_outer else s_perp
                    old_sign = 1.0 if (outer_tmp - inner_tmp) >= 0.0 else -1.0

                outer_perp = s_perp if start_is_outer else e_perp
                inner_perp = e_perp if start_is_outer else s_perp
                orig_gap = (inner_perp - ref_perp) * old_sign
                orig_overshoot = (outer_perp - old_dim_coord) * old_sign

                new_dir = new_dim_coord - ref_perp
                if abs(new_dir) <= 1e-6:
                    new_sign = old_sign
                else:
                    new_sign = 1.0 if new_dir > 0.0 else -1.0

                if new_sign == old_sign:
                    if orig_gap <= 0.0 or abs(new_dir) >= orig_gap:
                        new_inner_perp = inner_perp
                    else:
                        new_inner_perp = ref_perp + new_sign * max(0.0, abs(new_dir))
                else:
                    flipped_gap = min(max(0.0, orig_gap), max(0.0, abs(new_dir)))
                    new_inner_perp = ref_perp + new_sign * flipped_gap

                new_outer_perp = new_dim_coord + new_sign * orig_overshoot
                new_s_perp = new_outer_perp if start_is_outer else new_inner_perp
                new_e_perp = new_inner_perp if start_is_outer else new_outer_perp
                if is_horizontal:
                    entity.dxf.start = Vec3(sx, new_s_perp, sz)
                    entity.dxf.end = Vec3(ex, new_e_perp, ez)
                else:
                    entity.dxf.start = Vec3(new_s_perp, sy, sz)
                    entity.dxf.end = Vec3(new_e_perp, ey, ez)
            else:
                entity.dxf.start = Vec3(sx + perp_dx, sy + perp_dy, sz)
                entity.dxf.end = Vec3(ex + perp_dx, ey + perp_dy, ez)
            continue

        if kind == "SOLID":
            for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
                if entity.dxf.hasattr(attr):
                    v = entity.dxf.get(attr)
                    entity.dxf.set(
                        attr,
                        Vec3(float(v.x) + perp_dx, float(v.y) + perp_dy, float(v.z)),
                    )
            continue

        if kind == "INSERT" and entity.dxf.hasattr("insert"):
            ins = entity.dxf.insert
            entity.dxf.insert = Vec3(
                float(ins.x) + perp_dx,
                float(ins.y) + perp_dy,
                float(ins.z),
            )
            continue

        if kind in {"ARC", "CIRCLE"} and entity.dxf.hasattr("center"):
            ctr = entity.dxf.center
            entity.dxf.center = Vec3(
                float(ctr.x) + perp_dx,
                float(ctr.y) + perp_dy,
                float(ctr.z),
            )

    _shift_block_text_entities(block, perp_dx, perp_dy)
    if dimension.dxf.hasattr("text_midpoint"):
        tm = dimension.dxf.text_midpoint
        dimension.dxf.text_midpoint = Vec3(
            float(tm.x) + perp_dx,
            float(tm.y) + perp_dy,
            float(tm.z),
        )


def _apply_linear_custom_offset(
    doc: Any,
    dimension: Any,
    dx: float,
    dy: float,
    axis: str,
) -> bool:
    """Apply a CAD-safe (dx, dy) offset to a linear dimension without touching defpoint2/3.

    Uses QCAD-style in-place relocation of the existing *D block whenever a
    valid block is present so arrowhead size/shape, extension-line gaps and
    overshoots, fonts, and colors stay 100% preserved without visual jumps or
    spurious tails on pure perpendicular drags.
    """
    if not (
        dimension.dxf.hasattr("defpoint")
        and dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        return False

    is_horizontal = axis == "y"
    perp_delta = dy if is_horizontal else dx
    para_delta = dx if is_horizontal else dy
    if abs(perp_delta) < CUSTOM_OFFSET_EPS and abs(para_delta) < CUSTOM_OFFSET_EPS:
        return False

    orig_defpoint = Vec3(dimension.dxf.defpoint)
    name = dimension.dxf.get("geometry")
    has_block = bool(name and name in doc.blocks and len(doc.blocks[name]) > 0)

    if has_block:
        block = doc.blocks[name]
        if abs(perp_delta) >= CUSTOM_OFFSET_EPS:
            if is_horizontal:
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
            _relocate_linear_block_in_place(
                dimension,
                block,
                axis,
                orig_defpoint,
                perp_delta,
            )

        if abs(para_delta) >= CUSTOM_OFFSET_EPS:
            para_dx = para_delta if is_horizontal else 0.0
            para_dy = 0.0 if is_horizontal else para_delta
            _shift_block_text_entities(block, para_dx, para_dy)
            if dimension.dxf.hasattr("text_midpoint"):
                tm = dimension.dxf.text_midpoint
                dimension.dxf.text_midpoint = Vec3(
                    float(tm.x) + para_dx,
                    float(tm.y) + para_dy,
                    float(tm.z),
                )
            else:
                cur_pos = _primary_text_position(doc, dimension)
                if cur_pos is not None:
                    dimension.dxf.text_midpoint = Vec3(
                        cur_pos[0],
                        cur_pos[1],
                        float(orig_defpoint.z),
                    )
            dimension.dxf.dimtype = int(dimension.dxf.dimtype) | 128
            _sync_linear_dimension_tail(doc, dimension, axis)
        return True

    # Fallback ONLY when the *D block is missing or empty.
    text_payload = _capture_texts(doc, dimension)
    before_text_pos = _primary_text_position(doc, dimension)
    custom_layout = getattr(dimension, "_cad_custom_dimension_layout", None)

    if abs(perp_delta) >= CUSTOM_OFFSET_EPS:
        if is_horizontal:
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
            from .dimension_writer import render_linear_dimension

            render_linear_dimension(dimension)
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
                block_text=custom_layout.get("block_text"),
            )
            _restore_texts(doc, dimension, text_payload)

    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return abs(perp_delta) >= CUSTOM_OFFSET_EPS
    block = doc.blocks[name]

    if abs(para_delta) >= CUSTOM_OFFSET_EPS:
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
            para_dx = para_delta if is_horizontal else 0.0
            para_dy = 0.0 if is_horizontal else para_delta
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
        from .dimension_writer import render_linear_dimension

        render_linear_dimension(dimension)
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
            block_text=custom_layout.get("block_text"),
        )
        _restore_texts(doc, dimension, text_payload)
    return True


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


def _add_solid_arrow(
    block: Any,
    tip: tuple[float, float],
    dir_to_base: tuple[float, float],
    arrow_len: float,
    half_w: float,
    z: float,
    dxfattribs: dict[str, Any],
) -> tuple[float, float]:
    """Add a filled triangular SOLID arrowhead with tip pinned at ``tip``."""
    ux, uy = dir_to_base
    norm = hypot(ux, uy)
    if norm <= 1e-9:
        ux, uy = 1.0, 0.0
    else:
        ux, uy = ux / norm, uy / norm
    base_x = tip[0] + ux * arrow_len
    base_y = tip[1] + uy * arrow_len
    px = -uy * half_w
    py = ux * half_w
    block.add_solid(
        [
            (tip[0], tip[1], z),
            (base_x + px, base_y + py, z),
            (base_x - px, base_y - py, z),
            (base_x - px, base_y - py, z),
        ],
        dxfattribs=dxfattribs,
    )
    return (base_x, base_y)


def _measure_horizontal_text_width(
    text_entity: Any | None,
    text_str: str,
    text_height: float,
) -> float:
    """Measure clean horizontal text width using STIX metrics with safe fallback."""
    if text_entity is not None:
        try:
            probe = text_entity.copy()
            probe.dxf.rotation = 0.0
            if probe.dxftype() == "MTEXT" and probe.dxf.hasattr("text_direction"):
                probe.dxf.discard("text_direction")
            extent = annotation_text_extents(probe)
            if extent.has_data and float(extent.size.x) > 1e-4:
                return float(extent.size.x)
        except Exception:
            pass
    cleaned = plain_text(text_str).strip() if text_str else ""
    return max(len(cleaned) * text_height * 0.68, text_height * 2.5)


def _compute_radial_dogleg_geometry(
    *,
    is_diameter: bool,
    defpoint_xy: tuple[float, float],
    defpoint4_xy: tuple[float, float],
    target_text_xy: tuple[float, float],
    text_width: float,
    text_height: float,
    arrow_len: float,
) -> dict[str, Any] | None:
    """Compute GB/T 4458.4 / QCAD / FreeCAD TechDraw dogleg leader geometry."""
    tx, ty = target_text_xy
    if is_diameter:
        p1 = defpoint_xy
        p2 = defpoint4_xy
        diam = hypot(p2[0] - p1[0], p2[1] - p1[1])
        radius = diam / 2.0
        if radius <= 1e-9:
            return None
        center = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
        u = ((p2[0] - p1[0]) / diam, (p2[1] - p1[1]) / diam)
        if (tx - center[0]) * u[0] + (ty - center[1]) * u[1] >= 0.0:
            p_outer, p_other = p2, p1
            u_out = u
        else:
            p_outer, p_other = p1, p2
            u_out = (-u[0], -u[1])
        p_attach = p_outer
        ray = u_out
    else:
        center = defpoint_xy
        p_arc = defpoint4_xy
        radius = hypot(p_arc[0] - center[0], p_arc[1] - center[1])
        if radius <= 1e-9:
            return None
        u_out = ((p_arc[0] - center[0]) / radius, (p_arc[1] - center[1]) / radius)
        p_attach = p_arc
        dot_out = (tx - p_arc[0]) * u_out[0] + (ty - p_arc[1]) * u_out[1]
        ray = u_out if dot_out >= 0.0 else (-u_out[0], -u_out[1])
        p1, p2 = center, p_arc
        diam = 2.0 * radius
        u = u_out
        p_outer, p_other = p_arc, center

    text_gap = max(0.55, text_height * 0.25)
    shelf_pad = max(0.8, text_height * 0.35)
    shelf_len = text_width + 2.0 * shelf_pad
    ey = ty - text_gap - 0.5 * text_height
    min_lead = max(arrow_len * 0.8, 1.5)

    use_radial_ray = False
    elbow_x = 0.0
    side = 1.0 if tx >= p_attach[0] else -1.0
    if (is_diameter or radius > 5.0) and abs(ray[1]) >= 0.22:
        t_hit = (ey - p_attach[1]) / ray[1]
        if min_lead < t_hit <= 45.0:
            cand_ex = p_attach[0] + t_hit * ray[0]
            if abs(ray[0]) > 0.5:
                cand_side = 1.0 if ray[0] > 0.0 else -1.0
                ray_side_ok = cand_side * (tx - cand_ex) >= 0.0
            else:
                cand_side = 1.0 if tx >= cand_ex else -1.0
                ray_side_ok = True
            if ray_side_ok:
                use_radial_ray = True
                elbow_x = cand_ex
                side = cand_side

    if use_radial_ray:
        reach = max(shelf_len, side * (tx - elbow_x) + text_width * 0.5 + shelf_pad)
        shelf_end_x = elbow_x + side * reach
        half_span = text_width * 0.5 + shelf_pad
        if side > 0.0:
            text_cx = max(elbow_x + half_span, min(shelf_end_x - half_span, tx))
        else:
            text_cx = max(shelf_end_x + half_span, min(elbow_x - half_span, tx))
    else:
        side = 1.0 if tx >= p_attach[0] else -1.0
        ex_raw = tx - side * (shelf_len * 0.5)
        if side > 0.0:
            elbow_x = max(ex_raw, p_attach[0] + min_lead)
        else:
            elbow_x = min(ex_raw, p_attach[0] - min_lead)
        shelf_end_x = elbow_x + side * shelf_len
        text_cx = (elbow_x + shelf_end_x) / 2.0

    text_cy = ey + text_gap + 0.5 * text_height
    return {
        "is_diameter": is_diameter,
        "center": center,
        "radius": radius,
        "diameter": diam,
        "p1": p1,
        "p2": p2,
        "u": u,
        "u_out": u_out,
        "p_outer": p_outer,
        "p_other": p_other,
        "p_attach": p_attach,
        "ray": ray,
        "use_radial_ray": use_radial_ray,
        "side": side,
        "elbow": (elbow_x, ey),
        "shelf_end": (shelf_end_x, ey),
        "text_center": (text_cx, text_cy),
    }


def rebuild_radial_dogleg_block(
    doc: Any,
    dimension: Any,
    *,
    target_text_xy: tuple[float, float],
    text_override: str | None = None,
    arrow_len: float | None = None,
    set_user_location: bool = True,
) -> bool:
    """Rebuild a radial/diameter ``*D`` block with GB/T 4458.4 dogleg geometry.

    Keeps ``defpoint`` and ``defpoint4`` 100% locked while reconstructing exact
    ``SOLID`` arrowheads pinned to the arc/circle points, leader, elbow,
    horizontal landing shelf, and horizontal text cleanly.
    """
    if not (dimension.dxf.hasattr("defpoint") and dimension.dxf.hasattr("defpoint4")):
        return False

    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        try:
            dimension.render()
        except Exception:
            return False
        name = dimension.dxf.get("geometry")
        if not name or name not in doc.blocks:
            return False

    dimtype = int(dimension.dxf.get("dimtype", 0)) & 15
    is_diameter = dimtype == 3
    block = doc.blocks[name]

    # Capture original text string, font style, height, colors, layers, and arrow size.
    primary_text_entity: Any | None = None
    text_str = str(text_override) if text_override is not None else ""
    text_height = 0.0
    text_style = ""
    text_color: Any = 256
    text_layer = str(dimension.dxf.get("layer", "0") or "0")

    line_attribs: dict[str, Any] = {}
    arrow_attribs: dict[str, Any] = {}
    point_layer = ""
    measured_arrow: tuple[float, float] | None = None

    for entity in block:
        kind = entity.dxftype()
        if primary_text_entity is None and kind in {"MTEXT", "TEXT"}:
            primary_text_entity = entity
            if text_override is None:
                text_str = (
                    str(entity.text or "")
                    if kind == "MTEXT"
                    else str(entity.dxf.text or "")
                )
            raw_h = (
                entity.dxf.get("char_height", 0.0)
                if kind == "MTEXT"
                else entity.dxf.get("height", 0.0)
            )
            try:
                text_height = float(raw_h or 0.0)
            except (TypeError, ValueError):
                text_height = 0.0
            text_style = str(entity.dxf.get("style", "") or "")
            if entity.dxf.hasattr("color"):
                text_color = entity.dxf.get("color")
            if entity.dxf.hasattr("layer"):
                text_layer = str(entity.dxf.get("layer") or text_layer)
        elif kind == "LINE" and not line_attribs:
            line_attribs = {
                key: entity.dxf.get(key)
                for key in ("layer", "color", "linetype", "lineweight")
                if entity.dxf.hasattr(key)
            }
        elif kind == "SOLID":
            if not arrow_attribs:
                arrow_attribs = {
                    key: entity.dxf.get(key)
                    for key in ("layer", "color", "linetype", "lineweight")
                    if entity.dxf.hasattr(key)
                }
            if measured_arrow is None:
                geom = _solid_arrow_geometry(entity)
                if geom is not None and 0.2 <= geom[2] <= 10.0:
                    measured_arrow = (geom[2], geom[3])
        elif kind == "INSERT":
            if not arrow_attribs:
                arrow_attribs = {
                    key: entity.dxf.get(key)
                    for key in ("layer", "color", "linetype", "lineweight")
                    if entity.dxf.hasattr(key)
                }
            if measured_arrow is None:
                try:
                    sx = abs(float(entity.dxf.get("xscale", 0.0) or 0.0))
                except (TypeError, ValueError):
                    sx = 0.0
                if 0.2 <= sx <= 10.0:
                    measured_arrow = (sx, sx / 6.0)
        elif kind == "POINT" and not point_layer and entity.dxf.hasattr("layer"):
            point_layer = str(entity.dxf.get("layer") or "")

    if not text_str.strip():
        raw_dim_text = str(dimension.dxf.get("text", "") or "").strip()
        try:
            meas_val = float(dimension.get_measurement())
        except Exception:
            meas_val = float(dimension.dxf.get("actual_measurement", 0.0) or 0.0)
        prefix = "∅" if is_diameter else "R"
        formatted = f"{prefix}{format_dimension(meas_val)}"
        if raw_dim_text:
            text_str = raw_dim_text.replace("<>", formatted) if "<>" in raw_dim_text else raw_dim_text
        else:
            text_str = formatted

    style_dimasz: float | None = None
    try:
        ov = dimension.override()
        dimscale = float(ov.get("dimscale", 1.0) or 1.0)
        if dimscale <= 0.0:
            dimscale = 1.0
        raw_asz = float(ov.get("dimasz", 0.0) or 0.0) * dimscale
        if raw_asz > 1e-6:
            style_dimasz = raw_asz
        if text_height <= 1e-6:
            text_height = float(ov.get("dimtxt", 2.5) or 2.5) * dimscale
    except Exception:
        if text_height <= 1e-6:
            text_height = 2.5
    if text_height <= 1e-6:
        text_height = 2.5

    if arrow_len is not None and float(arrow_len) > 1e-6:
        resolved_arrow_len = float(arrow_len)
        arrow_half_w = resolved_arrow_len / 6.0
    elif text_override is not None and style_dimasz is not None:
        resolved_arrow_len = style_dimasz
        arrow_half_w = resolved_arrow_len / 6.0
    elif measured_arrow is not None and (
        style_dimasz is None
        or (0.65 * style_dimasz <= measured_arrow[0] <= 1.35 * style_dimasz)
    ):
        resolved_arrow_len, arrow_half_w = measured_arrow
    elif style_dimasz is not None:
        resolved_arrow_len = style_dimasz
        arrow_half_w = resolved_arrow_len / 6.0
    else:
        resolved_arrow_len = min(2.5, max(1.0, text_height * (2.5 / 3.5)))
        arrow_half_w = resolved_arrow_len / 6.0

    if not line_attribs:
        line_attribs = dict(arrow_attribs) if arrow_attribs else {
            "layer": str(dimension.dxf.get("layer", "0") or "0"),
            "color": 256,
        }
    if not arrow_attribs:
        arrow_attribs = dict(line_attribs)
    if not point_layer:
        point_layer = str(line_attribs.get("layer") or dimension.dxf.get("layer", "0") or "0")

    text_width = _measure_horizontal_text_width(
        primary_text_entity if text_override is None else None,
        text_str,
        text_height,
    )

    p_def = dimension.dxf.defpoint
    p_def4 = dimension.dxf.defpoint4
    z = float(p_def4.z)
    dogleg = _compute_radial_dogleg_geometry(
        is_diameter=is_diameter,
        defpoint_xy=(float(p_def.x), float(p_def.y)),
        defpoint4_xy=(float(p_def4.x), float(p_def4.y)),
        target_text_xy=target_text_xy,
        text_width=text_width,
        text_height=text_height,
        arrow_len=resolved_arrow_len,
    )
    if dogleg is None:
        return False

    elbow_x, ey = dogleg["elbow"]
    shelf_end_x, _ = dogleg["shelf_end"]
    text_cx, text_cy = dogleg["text_center"]

    # Clear stale *D entities and rebuild clean GB/T 4458.4 geometry.
    for entity in list(block):
        block.delete_entity(entity)

    if is_diameter:
        p1 = dogleg["p1"]
        p2 = dogleg["p2"]
        u = dogleg["u"]
        u_out = dogleg["u_out"]
        p_outer = dogleg["p_outer"]
        p_other = dogleg["p_other"]
        diam = dogleg["diameter"]

        if diam < 2.2 * resolved_arrow_len:
            # Small hole (e.g. 4-Ø1.00): internal diameter bar + opposing external arrows.
            block.add_line(
                (p1[0], p1[1], z),
                (p2[0], p2[1], z),
                dxfattribs=line_attribs,
            )
            _add_solid_arrow(
                block,
                p_other,
                (-u_out[0], -u_out[1]),
                resolved_arrow_len,
                arrow_half_w,
                z,
                arrow_attribs,
            )
            outer_base = _add_solid_arrow(
                block,
                p_outer,
                u_out,
                resolved_arrow_len,
                arrow_half_w,
                z,
                arrow_attribs,
            )
            leader_start = (
                outer_base
                if hypot(elbow_x - p_outer[0], ey - p_outer[1]) > resolved_arrow_len
                else p_outer
            )
            block.add_line(
                (leader_start[0], leader_start[1], z),
                (elbow_x, ey, z),
                dxfattribs=line_attribs,
            )
        else:
            # Large hole: inward arrowheads touching P1 and P2 + diameter bar + external leader.
            b1 = _add_solid_arrow(
                block,
                p1,
                u,
                resolved_arrow_len,
                arrow_half_w,
                z,
                arrow_attribs,
            )
            b2 = _add_solid_arrow(
                block,
                p2,
                (-u[0], -u[1]),
                resolved_arrow_len,
                arrow_half_w,
                z,
                arrow_attribs,
            )
            block.add_line(
                (b1[0], b1[1], z),
                (b2[0], b2[1], z),
                dxfattribs=line_attribs,
            )
            block.add_line(
                (p_outer[0], p_outer[1], z),
                (elbow_x, ey, z),
                dxfattribs=line_attribs,
            )
    else:
        p_arc = dogleg["p_attach"]
        dx_e = elbow_x - p_arc[0]
        dy_e = ey - p_arc[1]
        dist_e = hypot(dx_e, dy_e)
        arrow_dir = (dx_e / dist_e, dy_e / dist_e) if dist_e > 1e-6 else dogleg["ray"]
        arrow_base = _add_solid_arrow(
            block,
            p_arc,
            arrow_dir,
            resolved_arrow_len,
            arrow_half_w,
            z,
            arrow_attribs,
        )
        leader_start = arrow_base if dist_e > resolved_arrow_len else p_arc
        block.add_line(
            (leader_start[0], leader_start[1], z),
            (elbow_x, ey, z),
            dxfattribs=line_attribs,
        )

    # Crisp horizontal landing shelf E -> L.
    block.add_line(
        (elbow_x, ey, z),
        (shelf_end_x, ey, z),
        dxfattribs=line_attribs,
    )

    # Horizontal middle-center MTEXT sitting cleanly above the horizontal shelf.
    mtext_attribs: dict[str, Any] = {
        "layer": text_layer,
        "color": text_color,
        "char_height": text_height,
        "attachment_point": 5,
        "rotation": 0.0,
        "insert": (text_cx, text_cy, z),
    }
    if text_style and text_style in doc.styles:
        mtext_attribs["style"] = text_style
    block.add_mtext(text_str, dxfattribs=mtext_attribs)

    # Preserve locked definition-point markers inside *D block.
    block.add_point(
        (float(p_def.x), float(p_def.y), float(p_def.z)),
        dxfattribs={"layer": point_layer},
    )
    block.add_point(
        (float(p_def4.x), float(p_def4.y), float(p_def4.z)),
        dxfattribs={"layer": point_layer},
    )

    dimension.dxf.text_midpoint = Vec3(text_cx, text_cy, z)
    if set_user_location:
        dimension.dxf.dimtype = int(dimension.dxf.dimtype) | 128
    return True


def _infer_aligned_radial_view_envelope(
    doc: Any,
    dimension: Any,
    *,
    center: tuple[float, float],
    radius: float,
    physical_arcs: list[Any],
) -> tuple[float, float, float, float] | None:
    """Infer safe CAD bounds for ``dp4`` so ``drawing_scene._dimension_attaches_in`` stays valid."""
    role = (get_dimension_role(dimension) or "").strip().lower()
    layer = str(dimension.dxf.get("layer", "") or "").upper()
    is_wheel = role in {WHEEL_RADIUS.lower(), "wheel_r80"} or layer == "SIDE_DIMENSION" or (
        bool(physical_arcs) and all(a.dxf.layer == "SIDE_TEMPLATE" for a in physical_arcs)
    )
    cx, cy = center
    msp = doc.modelspace()

    if is_wheel:
        if not physical_arcs:
            return None
        arc = physical_arcs[0]
        p_start = (float(arc.start_point.x), float(arc.start_point.y))
        p_end = (float(arc.end_point.x), float(arc.end_point.y))
        edge_y = (p_start[1] + p_end[1]) * 0.5
        is_upper_wheel = cy > edge_y
        # Locate nearby SIDE_TEMPLATE rail extents for the same side view band.
        xs: list[float] = [p_start[0], p_end[0]]
        ys: list[float] = [p_start[1], p_end[1]]
        for line in msp.query('LINE[layer=="SIDE_TEMPLATE"]'):
            sy = float(line.dxf.start.y)
            ey = float(line.dxf.end.y)
            if abs((sy + ey) * 0.5 - edge_y) <= 35.0:
                xs.extend((float(line.dxf.start.x), float(line.dxf.end.x)))
                ys.extend((sy, ey))
        left_x = min(xs) - 3.5
        right_x = max(xs) + 3.5
        if is_upper_wheel:
            top_y = max(ys) + 3.5
            bottom_y = min(ys) - 3.5
        else:
            bottom_y = min(ys) - 3.5
            top_y = max(ys) + 3.5
        return (left_x, right_x, bottom_y, top_y)

    # Section view (R_form): anchor strictly to the local PARAM_SLOT cluster
    # so nearby drawing borders / title-block FIXED_TEMPLATE lines can never
    # widen the envelope past drawing_scene._dimension_attaches_in bounds.
    ref_x = cx
    ref_y = float(dimension.dxf.defpoint4.y) if dimension.dxf.hasattr("defpoint4") else cy
    if physical_arcs:
        ref_x = (float(physical_arcs[0].start_point.x) + float(physical_arcs[0].end_point.x)) * 0.5
        ref_y = (float(physical_arcs[0].start_point.y) + float(physical_arcs[0].end_point.y)) * 0.5
    slot_xs: list[float] = []
    slot_ys: list[float] = []
    for entity in msp.query('*[layer=="PARAM_SLOT"]'):
        kind = entity.dxftype()
        if kind == "LINE":
            sx, sy = float(entity.dxf.start.x), float(entity.dxf.start.y)
            ex, ey = float(entity.dxf.end.x), float(entity.dxf.end.y)
            if abs((sx + ex) * 0.5 - ref_x) <= 30.0 and abs((sy + ey) * 0.5 - ref_y) <= 30.0:
                slot_xs.extend((sx, ex))
                slot_ys.extend((sy, ey))
        elif kind == "ARC":
            sx, sy = float(entity.start_point.x), float(entity.start_point.y)
            ex, ey = float(entity.end_point.x), float(entity.end_point.y)
            if abs((sx + ex) * 0.5 - ref_x) <= 30.0 and abs((sy + ey) * 0.5 - ref_y) <= 30.0:
                slot_xs.extend((sx, ex))
                slot_ys.extend((sy, ey))
    if slot_xs and slot_ys:
        slot_cx = (min(slot_xs) + max(slot_xs)) * 0.5
        slot_top = max(slot_ys)
        slot_bottom = min(min(slot_ys), slot_top - 22.0)
        # Smallest machine section_outer_width is 33 mm (half = 16.5 mm);
        # drawing_scene accepts [center_x ± (outer_w/2 + 17), bottom - 15 .. top + 17].
        return (
            slot_cx - 27.5,
            slot_cx + 27.5,
            slot_bottom - 9.0,
            slot_top + 11.0,
        )
    return (ref_x - 27.5, ref_x + 27.5, ref_y - 24.0, ref_y + 18.0)


def _clamp_aligned_radial_angle_to_envelope(
    angle_deg: float,
    *,
    center: tuple[float, float],
    radius: float,
    envelope: tuple[float, float, float, float] | None,
    physical_arcs: list[Any],
) -> float:
    ang = float(angle_deg) % 360.0
    if envelope is None:
        return ang
    left, right, bottom, top = envelope
    cx, cy = center

    def _inside(a_deg: float) -> bool:
        a_rad = radians(a_deg)
        px = cx + radius * cos(a_rad)
        py = cy + radius * sin(a_rad)
        return left <= px <= right and bottom <= py <= top

    if _inside(ang):
        return ang

    # Find anchor angle on the physical arc (known to sit inside the view envelope)
    # and binary-search along the shorter angular path for the boundary angle.
    anchor_deg: float | None = None
    if physical_arcs:
        arc = select_nearest_physical_arc(physical_arcs, ang)
        if arc is not None:
            s = float(arc.dxf.start_angle) % 360.0
            sw = (float(arc.dxf.end_angle) - s) % 360.0
            cand = (s + sw * 0.5) % 360.0
            if _inside(cand):
                anchor_deg = cand
    if anchor_deg is None:
        # Fallback: sample circle every 1 deg and return closest inside angle.
        inside_angles = [float(i) for i in range(360) if _inside(float(i))]
        if not inside_angles:
            return ang
        return min(
            inside_angles,
            key=lambda a: min(abs((a - ang) % 360.0), 360.0 - abs((a - ang) % 360.0)),
        )

    signed_diff = ((ang - anchor_deg + 180.0) % 360.0) - 180.0
    lo, hi = 0.0, 1.0
    for _ in range(24):
        mid = (lo + hi) * 0.5
        if _inside((anchor_deg + signed_diff * mid) % 360.0):
            lo = mid
        else:
            hi = mid
    return (anchor_deg + signed_diff * lo) % 360.0


def _translate_radial_dimension_text(
    doc: Any,
    dimension: Any,
    delta_y: float,
    *,
    delta_x: float = 0.0,
    record_base_text: bool = False,
) -> bool:
    """Relocate a radial/diameter ``*D`` block cleanly according to its GB/ISO style.

    - ``aligned_arc_extension`` (``R_form``, ``wheel_radius``): projects target point
      onto the concentric circle (clamped inside view envelope) and rebuilds via
      ``build_aligned_radial_block``, preserving aligned concave text + dynamic
      concentric extension ``ARC`` with zero dogleg.
    - ``dogleg`` (``4-Ø1.00``, ``2-R0.50``, ``4-R0.50``, small radii): keeps
      ``defpoint``/``defpoint4`` locked and rebuilds via ``rebuild_radial_dogleg_block``.
    """
    if not (dimension.dxf.hasattr("defpoint") and dimension.dxf.hasattr("defpoint4")):
        return False

    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        try:
            dimension.render()
        except Exception:
            return False
        name = dimension.dxf.get("geometry")
        if not name or name not in doc.blocks:
            return False

    base_xy = get_dimension_base_text_cad(dimension) if record_base_text else None
    if base_xy is None:
        base_xy = dimension_text_center_cad(doc, dimension)
        if base_xy is None:
            return False
        if record_base_text:
            set_dimension_base_text_cad(doc, dimension, base_xy)

    aligned = is_aligned_radial_dimension(dimension)
    if aligned and record_base_text:
        # build_aligned_radial_block adds the perpendicular MTEXT gap itself.
        base_xy = aligned_radial_drag_origin_cad(dimension, base_xy)
    target_xy = (base_xy[0] + delta_x, base_xy[1] + delta_y)

    if aligned:
        p_def = dimension.dxf.defpoint
        p_def4 = dimension.dxf.defpoint4
        cx, cy = float(p_def.x), float(p_def.y)
        radius = hypot(float(p_def4.x) - cx, float(p_def4.y) - cy)
        if radius <= 1e-6:
            return False

        vx = target_xy[0] - cx
        vy = target_xy[1] - cy
        if hypot(vx, vy) > 1e-6:
            raw_theta = degrees(atan2(vy, vx)) % 360.0
        else:
            raw_theta = degrees(atan2(float(p_def4.y) - cy, float(p_def4.x) - cx)) % 360.0

        role = (get_dimension_role(dimension) or "").strip().lower()
        if role == SECTION_R_FORM.lower():
            allowed_layers: set[str] | None = {"PARAM_SLOT"}
        elif role in {WHEEL_RADIUS.lower(), "wheel_r80"} or str(dimension.dxf.get("layer", "")).upper() == "SIDE_DIMENSION":
            allowed_layers = {"SIDE_TEMPLATE"}
        else:
            allowed_layers = {"PARAM_SLOT", "SIDE_TEMPLATE"}

        physical_arcs = find_matching_physical_arcs(
            doc.modelspace(),
            (cx, cy),
            radius,
            allowed_layers=allowed_layers,
        )
        envelope = _infer_aligned_radial_view_envelope(
            doc,
            dimension,
            center=(cx, cy),
            radius=radius,
            physical_arcs=physical_arcs,
        )
        clamped_theta = _clamp_aligned_radial_angle_to_envelope(
            raw_theta,
            center=(cx, cy),
            radius=radius,
            envelope=envelope,
            physical_arcs=physical_arcs,
        )
        matched_arc = select_nearest_physical_arc(physical_arcs, clamped_theta)
        if matched_arc is not None:
            arc_span: tuple[float, float] | None = (
                float(matched_arc.dxf.start_angle) % 360.0,
                float(matched_arc.dxf.end_angle) % 360.0,
            )
        else:
            arc_span = read_radial_extension_xdata(dimension)

        build_aligned_radial_block(
            doc,
            dimension,
            center=(cx, cy),
            radius=radius,
            angle_deg=clamped_theta,
            physical_arc_span=arc_span,
            target_cursor_xy=target_xy,
        )
        return True

    return rebuild_radial_dogleg_block(
        doc,
        dimension,
        target_text_xy=target_xy,
    )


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
            ok = _translate_radial_dimension_text(
                doc,
                dimension,
                dy,
                delta_x=dx,
                record_base_text=True,
            )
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
