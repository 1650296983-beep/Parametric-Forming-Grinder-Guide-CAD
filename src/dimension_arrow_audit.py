"""Shared `*D` block arrowhead & extension-line integrity audit for release DXFs.

Every release DIMENSION entity must carry a valid rendered ``*D`` anonymous
block whose arrowheads and extension lines match its geometric definition points
and effective dimension style (``dimasz * dimscale``).  This catches both:

- Root Cause A: warped, stretched, crushed, or detached ``*D`` block arrows
  caused by piecewise vertex transforms or partial radial updates.
- Root Cause B: flipped/inverted linear arrowheads caused by non-canonical
  ``defpoint2`` / ``defpoint3`` ordering when rendering with ``ezdxf``.
"""

from __future__ import annotations

from math import atan2, cos, hypot, radians, sin
from pathlib import Path
from typing import Any

from .dimension_roles import get_dimension_role


LINEAR_TIP_TOLERANCE = 0.02
RADIAL_TIP_TOLERANCE = 0.05
ARROW_LENGTH_MATCH_TOLERANCE = 0.05
ARROW_DIMASZ_MIN_RATIO = 0.65
ARROW_DIMASZ_MAX_RATIO = 1.35
ARROW_ASPECT_MIN = 1.8
ARROW_ASPECT_MAX = 4.8
OPPOSITE_DIRECTION_DOT_MAX = -0.95
AXIS_ALIGNMENT_DOT_MIN = 0.95
EXTENSION_OFFSET_CHECK_THRESHOLD = 0.5
EXTENSION_LINE_MATCH_TOLERANCE = 0.05
ZERO_LINE_LENGTH_TOLERANCE = 1e-6

_EXCLUDED_DIM_LAYERS = ("DEBUG", "REFERENCE", "CONTROL", "FORMULA", "FALLBACK")


def _extract_solid_arrow(entity: Any) -> dict[str, Any] | None:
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
    edges = [
        (hypot(pts[1][0] - pts[2][0], pts[1][1] - pts[2][1]), 0, 1, 2),
        (hypot(pts[0][0] - pts[2][0], pts[0][1] - pts[2][1]), 1, 0, 2),
        (hypot(pts[0][0] - pts[1][0], pts[0][1] - pts[1][1]), 2, 0, 1),
    ]
    base_w, tip_idx, b1_idx, b2_idx = min(edges, key=lambda item: item[0])
    tip = pts[tip_idx]
    base_mid = (
        (pts[b1_idx][0] + pts[b2_idx][0]) / 2.0,
        (pts[b1_idx][1] + pts[b2_idx][1]) / 2.0,
    )
    dx = base_mid[0] - tip[0]
    dy = base_mid[1] - tip[1]
    length = hypot(dx, dy)
    if length <= 1e-6 or base_w <= 1e-6:
        return {
            "kind": "SOLID",
            "tip": tip,
            "base_mid": base_mid,
            "length": length,
            "base_w": base_w,
            "aspect": float("inf") if base_w <= 1e-9 else length / base_w,
            "dir": (0.0, 0.0),
            "degenerate": True,
        }
    # Direction vector points from base toward tip (the arrow's pointing direction).
    return {
        "kind": "SOLID",
        "tip": tip,
        "base_mid": base_mid,
        "length": length,
        "base_w": base_w,
        "aspect": length / base_w,
        "dir": (-dx / length, -dy / length),
        "degenerate": False,
    }


def _extract_insert_arrow(entity: Any) -> dict[str, Any] | None:
    if not entity.dxf.hasattr("insert"):
        return None
    ins = entity.dxf.insert
    tip = (float(ins.x), float(ins.y))
    rot = radians(float(entity.dxf.get("rotation", 0.0) or 0.0))
    xscale = abs(float(entity.dxf.get("xscale", 1.0) or 1.0))
    yscale = abs(float(entity.dxf.get("yscale", xscale) or xscale))
    dir_vec = (cos(rot), sin(rot))
    base_mid = (tip[0] - dir_vec[0] * xscale, tip[1] - dir_vec[1] * xscale)
    if xscale <= 1e-6 or yscale <= 1e-6:
        return {
            "kind": "INSERT",
            "tip": tip,
            "base_mid": base_mid,
            "length": xscale,
            "base_w": yscale / 3.0,
            "aspect": float("inf"),
            "dir": dir_vec,
            "degenerate": True,
        }
    return {
        "kind": "INSERT",
        "tip": tip,
        "base_mid": base_mid,
        "length": xscale,
        "base_w": yscale / 3.0,
        "aspect": 3.0 * (xscale / yscale),
        "dir": dir_vec,
        "degenerate": False,
    }


def _dimension_display_text(doc: Any, dimension: Any) -> str:
    bname = dimension.dxf.get("geometry", "") if dimension.dxf.hasattr("geometry") else ""
    if bname and bname in doc.blocks:
        for entity in doc.blocks[bname]:
            if entity.dxftype() == "MTEXT" and str(entity.text or "").strip():
                return str(entity.text).strip()
            if entity.dxftype() == "TEXT" and str(entity.dxf.text or "").strip():
                return str(entity.dxf.text).strip()
    return str(dimension.dxf.get("text", "") or "").strip()


def _effective_style_metrics(dimension: Any) -> tuple[float, float, bool, bool]:
    ov = dimension.override()
    dimscale = float(ov.get("dimscale", 1.0) or 1.0)
    if dimscale <= 0.0:
        dimscale = 1.0
    dimasz = float(ov.get("dimasz", 2.5) or 2.5) * dimscale
    dimgap = abs(float(ov.get("dimgap", 0.625) or 0.625)) * dimscale
    dimse1 = bool(ov.get("dimse1", 0))
    dimse2 = bool(ov.get("dimse2", 0))
    return dimasz, dimgap, dimse1, dimse2


def _has_extension_line(
    lines: list[tuple[tuple[float, float], tuple[float, float], float]],
    dl: tuple[float, float],
    ux: float,
    uy: float,
) -> bool:
    for start, end, length in lines:
        if length < EXTENSION_LINE_MATCH_TOLERANCE:
            continue
        lx = (end[0] - start[0]) / length
        ly = (end[1] - start[1]) / length
        # Must be perpendicular to dimension-line axis (ux, uy).
        if abs(lx * ux + ly * uy) > 0.05:
            continue
        # Extension line must pass within tolerance of projected point ``dl``.
        perp_dist = abs((dl[0] - start[0]) * ux + (dl[1] - start[1]) * uy)
        if perp_dist <= EXTENSION_LINE_MATCH_TOLERANCE:
            return True
    return False


def audit_dimension_block_arrows(doc: Any, dimension: Any) -> dict[str, Any]:
    """Audit one DIMENSION entity's ``*D`` block arrowheads and extension lines."""
    handle = str(dimension.dxf.get("handle", "") or "")
    role = get_dimension_role(dimension) or ""
    dimtype = int(dimension.dxf.get("dimtype", 0)) & 15
    display_text = _dimension_display_text(doc, dimension)
    dimasz, dimgap, dimse1, dimse2 = _effective_style_metrics(dimension)

    issues: list[str] = []
    span: float | None = None

    bname = dimension.dxf.get("geometry", "") if dimension.dxf.hasattr("geometry") else ""
    block = doc.blocks.get(bname) if bname else None
    if block is None or len(block) == 0:
        issues.append(f"missing_or_empty_block({bname})")
        return {
            "dimension_handle": handle,
            "dimension_role": role,
            "display_text": display_text,
            "dimtype": dimtype,
            "dimasz": round(dimasz, 4),
            "span": span,
            "issues": issues,
            "ok": False,
        }

    arrows: list[dict[str, Any]] = []
    lines: list[tuple[tuple[float, float], tuple[float, float], float]] = []
    zero_lines = 0
    for entity in block:
        kind = entity.dxftype()
        if kind == "SOLID":
            info = _extract_solid_arrow(entity)
            if info is not None:
                arrows.append(info)
        elif kind == "INSERT":
            info = _extract_insert_arrow(entity)
            if info is not None:
                arrows.append(info)
        elif kind == "LINE":
            s = entity.dxf.start
            e = entity.dxf.end
            length = hypot(float(e.x) - float(s.x), float(e.y) - float(s.y))
            if length <= ZERO_LINE_LENGTH_TOLERANCE:
                zero_lines += 1
            lines.append(((float(s.x), float(s.y)), (float(e.x), float(e.y)), length))

    if zero_lines:
        issues.append(f"zero_length_line({zero_lines})")

    if dimtype in {0, 1}:
        if not (
            dimension.dxf.hasattr("defpoint")
            and dimension.dxf.hasattr("defpoint2")
            and dimension.dxf.hasattr("defpoint3")
        ):
            issues.append("missing_linear_defpoints")
        else:
            dp = dimension.dxf.defpoint
            p2 = dimension.dxf.defpoint2
            p3 = dimension.dxf.defpoint3
            if dimtype == 1:
                ang = atan2(float(p3.y) - float(p2.y), float(p3.x) - float(p2.x))
            else:
                ang = radians(float(dimension.dxf.get("angle", 0.0) or 0.0))
            ux, uy = cos(ang), sin(ang)
            nx, ny = -uy, ux

            def _project(pt: Any) -> tuple[float, float]:
                dist = (float(dp.x) - float(pt.x)) * nx + (float(dp.y) - float(pt.y)) * ny
                return (float(pt.x) + dist * nx, float(pt.y) + dist * ny)

            dl1 = _project(p2)
            dl2 = _project(p3)
            span = hypot(dl2[0] - dl1[0], dl2[1] - dl1[1])

            if len(arrows) != 2:
                issues.append(f"linear_arrow_count({len(arrows)})")
            else:
                a0, a1 = arrows
                if a0["degenerate"] or a1["degenerate"]:
                    issues.append("degenerate_arrow_geometry")
                else:
                    err_direct = max(
                        hypot(a0["tip"][0] - dl1[0], a0["tip"][1] - dl1[1]),
                        hypot(a1["tip"][0] - dl2[0], a1["tip"][1] - dl2[1]),
                    )
                    err_swap = max(
                        hypot(a0["tip"][0] - dl2[0], a0["tip"][1] - dl2[1]),
                        hypot(a1["tip"][0] - dl1[0], a1["tip"][1] - dl1[1]),
                    )
                    if err_direct <= err_swap:
                        tip_err = err_direct
                        paired = ((a0, dl1, dl2), (a1, dl2, dl1))
                    else:
                        tip_err = err_swap
                        paired = ((a0, dl2, dl1), (a1, dl1, dl2))

                    if tip_err > LINEAR_TIP_TOLERANCE:
                        issues.append(f"linear_tip_error({tip_err:.4f})")
                    if abs(a0["length"] - a1["length"]) > ARROW_LENGTH_MATCH_TOLERANCE:
                        issues.append(
                            f"arrow_length_mismatch({a0['length']:.3f},{a1['length']:.3f})"
                        )
                    for idx, arrow in enumerate(arrows):
                        if not (
                            ARROW_DIMASZ_MIN_RATIO * dimasz
                            <= arrow["length"]
                            <= ARROW_DIMASZ_MAX_RATIO * dimasz
                        ):
                            issues.append(
                                f"arrow_length_vs_dimasz({idx}:{arrow['length']:.3f} vs {dimasz:.3f})"
                            )
                        if not (ARROW_ASPECT_MIN <= arrow["aspect"] <= ARROW_ASPECT_MAX):
                            issues.append(f"arrow_aspect({idx}:{arrow['aspect']:.2f})")
                        axis_dot = abs(arrow["dir"][0] * ux + arrow["dir"][1] * uy)
                        if axis_dot < AXIS_ALIGNMENT_DOT_MIN:
                            issues.append(f"arrow_off_axis({idx}:dot={axis_dot:.3f})")

                    opp_dot = a0["dir"][0] * a1["dir"][0] + a0["dir"][1] * a1["dir"][1]
                    if opp_dot > OPPOSITE_DIRECTION_DOT_MAX:
                        issues.append(f"arrows_not_opposite(dot={opp_dot:.3f})")

                    if span > 1e-6:
                        sides: list[str] = []
                        for arrow, dl_self, dl_other in paired:
                            vx = (dl_other[0] - dl_self[0]) / span
                            vy = (dl_other[1] - dl_self[1]) / span
                            in_dot = arrow["dir"][0] * vx + arrow["dir"][1] * vy
                            if in_dot > 0.5:
                                sides.append("outside")
                            elif in_dot < -0.5:
                                sides.append("inside")
                            else:
                                sides.append("misaligned")
                        if sides[0] != sides[1] or "misaligned" in sides:
                            issues.append(f"inconsistent_arrow_sides({sides})")
                        else:
                            side = sides[0]
                            min_len = min(a0["length"], a1["length"])
                            if side == "inside" and span < 2.0 * min_len - 0.05:
                                issues.append(
                                    f"crushed_inside_arrows(span={span:.3f},arrow_len={min_len:.3f})"
                                )
                            outside_span_limit = max(
                                2.0 * dimasz + dimgap + 1.0,
                                2.5 * dimasz + 1.0,
                            )
                            if side == "outside" and span > outside_span_limit:
                                issues.append(
                                    f"inverted_outside_arrows(span={span:.3f},dimasz={dimasz:.3f})"
                                )

            for idx, (pt, dl, suppressed) in enumerate(
                ((p2, dl1, dimse1), (p3, dl2, dimse2))
            ):
                if suppressed:
                    continue
                ext_dist = hypot(float(pt.x) - dl[0], float(pt.y) - dl[1])
                if ext_dist > EXTENSION_OFFSET_CHECK_THRESHOLD and not _has_extension_line(
                    lines, dl, ux, uy
                ):
                    issues.append(f"missing_extension_line_{idx + 1}(offset={ext_dist:.3f})")

    elif dimtype in {3, 4}:
        if not (dimension.dxf.hasattr("defpoint") and dimension.dxf.hasattr("defpoint4")):
            issues.append("missing_radial_defpoints")
        else:
            p1 = (float(dimension.dxf.defpoint.x), float(dimension.dxf.defpoint.y))
            p4 = (float(dimension.dxf.defpoint4.x), float(dimension.dxf.defpoint4.y))
            if not arrows:
                issues.append("missing_radial_arrow")
            else:
                for idx, arrow in enumerate(arrows):
                    if arrow["degenerate"]:
                        issues.append(f"degenerate_radial_arrow({idx})")
                        continue
                    if not (
                        ARROW_DIMASZ_MIN_RATIO * dimasz
                        <= arrow["length"]
                        <= ARROW_DIMASZ_MAX_RATIO * dimasz
                    ):
                        issues.append(
                            f"radial_arrow_length_vs_dimasz({idx}:{arrow['length']:.3f} vs {dimasz:.3f})"
                        )
                    if not (ARROW_ASPECT_MIN <= arrow["aspect"] <= ARROW_ASPECT_MAX):
                        issues.append(f"radial_arrow_aspect({idx}:{arrow['aspect']:.2f})")

                if dimtype == 4:
                    for idx, arrow in enumerate(arrows):
                        err_p4 = hypot(arrow["tip"][0] - p4[0], arrow["tip"][1] - p4[1])
                        if err_p4 > RADIAL_TIP_TOLERANCE:
                            issues.append(f"radial_arrow_detached({idx}:err={err_p4:.4f})")
                else:
                    # Diameter dimension: single arrow pins to defpoint4 or defpoint;
                    # 2+ arrows must pin to both endpoints with zero floating arrows.
                    errs_p4 = [
                        hypot(arrow["tip"][0] - p4[0], arrow["tip"][1] - p4[1])
                        for arrow in arrows
                    ]
                    errs_p1 = [
                        hypot(arrow["tip"][0] - p1[0], arrow["tip"][1] - p1[1])
                        for arrow in arrows
                    ]
                    if len(arrows) == 1:
                        if min(errs_p4[0], errs_p1[0]) > RADIAL_TIP_TOLERANCE:
                            issues.append(
                                f"diameter_arrow_detached(err={min(errs_p4[0], errs_p1[0]):.4f})"
                            )
                    else:
                        if min(errs_p4) > RADIAL_TIP_TOLERANCE:
                            issues.append(f"diameter_missing_p4_arrow(err={min(errs_p4):.4f})")
                        if min(errs_p1) > RADIAL_TIP_TOLERANCE:
                            issues.append(f"diameter_missing_p1_arrow(err={min(errs_p1):.4f})")
                        for idx, (e4, e1) in enumerate(zip(errs_p4, errs_p1)):
                            if min(e4, e1) > RADIAL_TIP_TOLERANCE:
                                issues.append(
                                    f"diameter_floating_arrow({idx}:err={min(e4, e1):.4f})"
                                )

    return {
        "dimension_handle": handle,
        "dimension_role": role,
        "display_text": display_text,
        "dimtype": dimtype,
        "dimasz": round(dimasz, 4),
        "span": None if span is None else round(span, 4),
        "issues": issues,
        "ok": not issues,
    }


def build_dimension_arrow_audit(doc: Any) -> dict[str, Any]:
    """Audit all release DIMENSION ``*D`` blocks in ``doc``."""
    checked = 0
    invalid: list[dict[str, Any]] = []
    for dimension in doc.modelspace().query("DIMENSION"):
        layer = str(dimension.dxf.get("layer", "0") or "0").upper()
        if any(token in layer for token in _EXCLUDED_DIM_LAYERS):
            continue
        checked += 1
        entry = audit_dimension_block_arrows(doc, dimension)
        if not entry["ok"]:
            invalid.append(entry)
    return {
        "checked_dimension_count": checked,
        "invalid_dimension_count": len(invalid),
        "invalid_dimensions": invalid,
        "release_allowed": not invalid,
    }


def build_dimension_arrow_file_audit(dxf_path: str | Path) -> dict[str, Any]:
    """Read a DXF file from disk and run ``build_dimension_arrow_audit``."""
    import ezdxf

    doc = ezdxf.readfile(dxf_path)
    return build_dimension_arrow_audit(doc)
