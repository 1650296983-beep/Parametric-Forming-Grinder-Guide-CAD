from __future__ import annotations

from dataclasses import dataclass
from math import atan2, degrees, ceil, hypot
from typing import Any

from ezdxf.math import Vec3

from .annotation_metrics import annotation_text_extents
from .dimension_roles import SECTION_CENTER_OPENING, get_dimension_role


# A little air between neighbouring annotations; drawings are read at plot
# scale, so boxes that merely touch still look crowded.
TEXT_OVERLAP_MARGIN = 1.2
MAX_LAYOUT_MOVES = 40
MAX_LAYOUT_SHIFT = 24.0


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


def _movement_axis(dimension: Any) -> str | None:
    """Return the axis perpendicular to the dimension line.

    Linear dimensions translate along group 10 while defpoint2/defpoint3 stay
    on the measured geometry.  Radius and diameter dimensions keep group 10 and
    group 15 on the arc and shift only their text_midpoint when needed.
    """
    dimtype = int(dimension.dxf.dimtype) & 15
    if dimtype in {3, 4} and dimension.dxf.hasattr("text_midpoint"):
        return "radial_y"
    if dimtype not in {0, 1} or not dimension.dxf.hasattr("defpoint"):
        return None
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


def _translate_radial_dimension_text(
    doc: Any,
    dimension: Any,
    delta: float,
) -> bool:
    """Shift radial/diameter text and realign external leader end without moving defpoints."""
    if not dimension.dxf.hasattr("text_midpoint"):
        return False
    name = dimension.dxf.get("geometry")
    if not name or name not in doc.blocks:
        return False
    center_anchor: tuple[float, float] | None = None
    target_anchor: tuple[float, float] | None = None
    if dimension.dxf.hasattr("defpoint"):
        pt = dimension.dxf.defpoint
        center_anchor = (float(pt.x), float(pt.y))
    if dimension.dxf.hasattr("defpoint4"):
        pt = dimension.dxf.defpoint4
        target_anchor = (float(pt.x), float(pt.y))
    center_anchors = [center_anchor] if center_anchor is not None else []
    target_anchors = [target_anchor] if target_anchor is not None else []
    midpoint = dimension.dxf.text_midpoint
    dimension.dxf.text_midpoint = Vec3(midpoint.x, midpoint.y + delta, midpoint.z)
    moved = False
    block = doc.blocks[name]
    leader_target: tuple[float, float] | None = None
    leader_free_end: tuple[float, float] | None = None
    for entity in block:
        if entity.dxftype() in {"TEXT", "MTEXT"} and entity.dxf.hasattr("insert"):
            insert = entity.dxf.insert
            entity.dxf.insert = Vec3(insert.x, insert.y + delta, insert.z)
            moved = True
        elif entity.dxftype() == "LINE":
            start = entity.dxf.start
            end = entity.dxf.end
            start_at_center = _point_near(start, center_anchors)
            end_at_center = _point_near(end, center_anchors)
            if start_at_center or end_at_center:
                # Internal radius bar from arc center toward arrow base: leave pinned
                # to avoid detaching it from the arrowhead on defpoint4.
                continue
            start_at_target = _point_near(start, target_anchors, tol=0.05)
            end_at_target = _point_near(end, target_anchors, tol=0.05)
            if start_at_target and not end_at_target:
                new_end = Vec3(end.x, end.y + delta, end.z)
                entity.dxf.end = new_end
                leader_target = (float(start.x), float(start.y))
                leader_free_end = (float(new_end.x), float(new_end.y))
            elif end_at_target and not start_at_target:
                new_start = Vec3(start.x, start.y + delta, start.z)
                entity.dxf.start = new_start
                leader_target = (float(end.x), float(end.y))
                leader_free_end = (float(new_start.x), float(new_start.y))
            elif not start_at_target and not end_at_target:
                # Free text-landing shelf line: translate with the text.
                entity.dxf.start = Vec3(start.x, start.y + delta, start.z)
                entity.dxf.end = Vec3(end.x, end.y + delta, end.z)
    if leader_target is not None and leader_free_end is not None:
        dx = leader_free_end[0] - leader_target[0]
        dy = leader_free_end[1] - leader_target[1]
        length = hypot(dx, dy)
        if length > 1e-9:
            ux = dx / length
            uy = dy / length
            for entity in block:
                if entity.dxftype() != "SOLID":
                    continue
                vtx0 = entity.dxf.vtx0
                if hypot(float(vtx0.x) - leader_target[0], float(vtx0.y) - leader_target[1]) > 0.05:
                    continue
                vtx1 = entity.dxf.vtx1
                vtx2 = entity.dxf.vtx2
                arrow_len = max(
                    hypot(float(vtx1.x) - leader_target[0], float(vtx1.y) - leader_target[1]),
                    hypot(float(vtx2.x) - leader_target[0], float(vtx2.y) - leader_target[1]),
                    1.0,
                )
                half_w = arrow_len / 6.0
                base_x = leader_target[0] + ux * arrow_len
                base_y = leader_target[1] + uy * arrow_len
                px = -uy * half_w
                py = ux * half_w
                entity.dxf.vtx0 = (leader_target[0], leader_target[1], float(vtx0.z))
                entity.dxf.vtx1 = (base_x + px, base_y + py, float(vtx1.z))
                entity.dxf.vtx2 = (base_x - px, base_y - py, float(vtx2.z))
                entity.dxf.vtx3 = (base_x - px, base_y - py, float(vtx2.z))
    return moved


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
