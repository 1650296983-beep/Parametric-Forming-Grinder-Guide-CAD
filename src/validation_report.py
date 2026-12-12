from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .block_geometry import BlockGuideSection
from .geometry import TileSection
from .dimension_arrow_audit import build_dimension_arrow_audit
from .dimension_precision import build_dimension_precision_audit
from .inspection import inspect_release_doc
from .machine_config import MachineConfig
from .global_rules import WHEEL_CUT_IN_RATIO
from .groove_profile import LARGE_INNER_RADIUS_DIFFERENCE_THRESHOLD
from .release_entity_audit import build_modelspace_parametric_duplicate_audit
from .spec_parser import BlockSpec, FinishedSpec
from .side_view import build_side_view_geometry
from .side_view_config import SideViewTemplateConfig


WORKFLOW_STEPS = (
    "read_config",
    "parse_product_spec",
    "derive_process_parameters",
    "load_machine_template",
    "remove_old_parametric_geometry",
    "rebuild_parametric_slot",
    "rebuild_dimensions",
    "generate_debug_dxf",
    "generate_release_dxf_candidate",
    "render_preview_png",
    "run_validation",
    "write_report_json",
    "promote_release_dxf_after_validation",
)


_ROLE_LABELS_ZH = {
    "slot_width": "槽宽",
    "guide_thickness": "导轨厚度",
    "R_form": "主弧 R_form",
    "section_center_opening": "截面上口",
    "relief": "避空标注",
    "lower_wheel_crown_depth": "下砂轮关键高度",
    "upper_wheel_related": "上砂轮关键高度",
    "lower_cavity_notch_opening": "下砂轮缺口开口",
    "lower_wheel_notch_opening": "下砂轮缺口开口",
    "lower_wheel_key_process_height": "下砂轮关键高度",
    "upper_wheel_key_process_height": "上砂轮关键高度",
    "upper_wheel_local_cut_in_depth": "上砂轮局部吃刀深度",
    "fixed_guide_length_590": "导轨总长 590",
    "fixed_slot_base_12": "固定槽底高度 12",
}

_SINGLE_CHECK_LABELS_ZH = {
    "dxf_audit": "DXF 实体完整性审计未通过",
    "machine_config": "机台配置参数或模板路径校验失败",
    "release_layers": "正式图图层包含禁止的调试/异常图层",
    "section_display_styles": "截面图层颜色或线型不符合规范（PARAM_SLOT 须白色，SECTION_CENTER 须红色 CENTER）",
    "formula_text_absent": "正式图中残留公式或调试说明文字",
    "old_parametric_geometry_absent": "固定模板层残留旧规格参数化槽口图元",
    "block_to_tile_main_arc_sweeps": "主圆弧扫角异常（须为 0°~180° 有效短弧）",
    "relief_topology": "截面避空 4-* + 2-R0.50 六圆弧拓扑校验失败",
    "four_relief_arcs_are_outer": "四处侧部避空圆弧未全部保持外补弧（扫角须 > 180°）",
    "section_contour_closure": "截面型腔轮廓未严格闭合或存在断口",
    "side_wheel_arc_outer_connectivity": "侧视砂轮圆弧与外轮廓连接线存在断口",
    "dimension_arrow_integrity": "尺寸标注块（*D）箭头或尺寸界线几何完整性校验未通过",
    "slot_width_dimension": "槽宽尺寸文字、定义点与实测几何不一致",
    "guide_thickness_dimension": "导轨厚度尺寸文字、定义点与实测几何不一致",
    "R_form_dimension": "主弧 R_form 尺寸数量、文字或实测半径不一致",
    "side_cavity_projection_from_pre_grinding_shape": "侧视型腔投影线数量与成型磨前形状规则不符",
    "section_side_cavity_height_consistency": "截面与侧视型腔投影竖向高度不一致",
    "side_clearance_height_dimension": "侧视上砂轮关键高度尺寸与实测几何不一致",
    "lower_wheel_notch_safety": "下砂轮缺口开口超限或与报告不一致",
    "upper_wheel_notch_safety": "上砂轮缺口开口超限或真实投影交点校验未通过",
    "side_r80_dimensions_bound_to_arcs": "侧视砂轮半径标注未绑定真实砂轮圆弧",
    "required_dimension_roles": "必备工艺尺寸角色缺失、重复或未绑定几何",
    "upper_wheel_cut_in": "上砂轮局部吃入深度与目标值不一致",
    "stale_section_center_opening_absent": "正式图中残留旧 4.00 mm 截面上口尺寸",
    "block_bread_side_geometry": "方块磨面包型侧视几何与机台固定基准不一致",
    "release_candidate_exists": "正式候选 DXF 文件不存在",
}

_DUAL_CHECK_LABELS_ZH = {
    "debug_generated": "调试 DXF 未成功生成",
    "release_generated": "正式 DXF 未成功生成",
    "both_sections_updated": "双导轨两节截面未全部更新",
    "synchronized_parameters": "双导轨两节参数不同步",
    "section_1.slot_width == section_2.slot_width": "双导轨两节槽宽不一致",
    "section_1.guide_thickness == section_2.guide_thickness": "双导轨两节导轨厚度不一致",
    "section_1.relief == section_2.relief": "双导轨两节避空参数不一致",
    "section_1.slot_depth == section_2.slot_depth": "双导轨两节槽底高度不一致",
    "section_1.profile_type == section_2.profile_type": "双导轨两节型腔类型不一致",
    "section_1_profile == section_2_profile": "双导轨两节型腔轮廓不一致",
    "side_view_dimensions_bound_to_r80_wheel_crowns": "侧视关键高度尺寸未绑定砂轮弧顶",
    "r80_radius_dimensions_bound_to_wheel_crowns": "侧视砂轮半径标注未绑定砂轮弧顶",
    "side_cavity_projection_matches_pre_grinding_shape": "侧视型腔投影线数量与磨前形状不符",
    "no_legacy_4p29_dimension": "正式图残留历史 4.29 尺寸",
    "no_unexplained_1p80_dimension": "正式图残留异常 1.80 尺寸",
    "release_side_dimensions_match_report": "侧视标注测量值与报告不一致",
    "wheel_notches_match_actual_cavity_geometry": "侧视砂轮真实切入与型腔投影开口校验未通过",
    "lower_wheel_notch_opening <= product_length * 0.6": "下砂轮缺口开口超过 product_length × 0.6 限制",
    "lower_cavity_notch_opening_less_than_product_length": "下砂轮缺口开口不小于产品长度",
    "upper_wheel_notch_opening <= product_length * 0.6": "上砂轮缺口开口超过 product_length × 0.6 限制",
    "upper_cavity_notch_opening_less_than_product_length": "上砂轮缺口开口不小于产品长度",
    "input_rule_valid": "显式双规格输入规则校验未通过",
    "SIDE_DERIVED_release_lines_are_continuous": "双导轨图层颜色/线型或 SIDE_CAVITY 规范校验未通过",
    "section_contours_are_closed": "双导轨截面型腔轮廓未严格闭合",
    "all_release_dimensions_bound_to_geometry": "存在未绑定几何的正式尺寸定义点",
    "all_required_dimension_roles_pass": "必备尺寸角色审计未通过",
    "main_arc_sweeps_valid": "双导轨主圆弧扫角异常（须为 0°~180° 短弧）",
    "dimension_arrow_integrity": "尺寸标注块（*D）箭头或尺寸界线几何完整性校验未通过",
    "dxf_audit": "DXF 实体完整性审计未通过",
    "release_layers_clean": "正式图图层包含禁止的调试/异常图层",
    "formula_text_absent": "正式图中残留公式或调试说明文字",
    "old_parametric_geometry_absent": "固定模板层残留旧规格参数化槽口图元",
    "section_side_height_consistent": "双导轨截面与侧视型腔竖向高度不一致",
    "dual_spec_validation": "双规格规则校验未通过",
    "release_hides_unqualified_product_thickness": "正式图残留未规范的产品参考厚度标注",
}


def _describe_single_inspection_check(check: dict[str, Any]) -> str:
    name = str(check.get("name", "unknown_check"))
    details = check.get("details") or {}
    base = _SINGLE_CHECK_LABELS_ZH.get(name, f"校验项 {name} 未通过")
    if name == "dxf_audit" and "error_count" in details:
        return f"{base}（错误数：{details['error_count']}）"
    if name == "release_layers":
        bad = [*(details.get("debug_layers") or []), *(details.get("unexpected_layers") or [])]
        if bad:
            return f"{base}（{', '.join(map(str, bad))}）"
    if name == "old_parametric_geometry_absent" and details.get("residue_count"):
        return f"{base}（残留 {details['residue_count']} 处）"
    if name == "block_to_tile_main_arc_sweeps":
        return f"{base}（实测扫角：{details.get('sweeps_deg')}）"
    if name == "side_wheel_arc_outer_connectivity":
        return (
            f"{base}（实测圆弧 {details.get('actual_wheel_arc_count')}/"
            f"{details.get('expected_wheel_arc_count')}，最大断口 {details.get('max_endpoint_gap')} mm）"
        )
    if name == "section_contour_closure":
        return (
            f"{base}（实测节数 {details.get('actual_section_count')}/"
            f"{details.get('expected_section_count')}）"
        )
    if name in {"slot_width_dimension", "guide_thickness_dimension", "R_form_dimension"}:
        return (
            f"{base}（期望 {details.get('expected')}，几何实测 {details.get('geometry_measured')}，"
            f"标注数 {details.get('dimension_count')}/{details.get('expected_count')}）"
        )
    if name in {"lower_wheel_notch_safety", "upper_wheel_notch_safety"}:
        return (
            f"{base}（上限 {details.get('opening_limit')} mm，"
            f"报告值 {details.get('opening_report_value')} mm）"
        )
    if name == "required_dimension_roles":
        failed_roles = [
            _ROLE_LABELS_ZH.get(role, role)
            for role, item in (details.get("roles") or {}).items()
            if isinstance(item, dict) and item.get("status") != "PASS"
        ]
        if failed_roles:
            return f"{base}（未通过：{'、'.join(failed_roles)}）"
        if details.get("error"):
            return f"{base}（{details['error']}）"
    return base


def _collect_failure_reasons(report: dict[str, Any]) -> list[str]:
    reasons: list[str] = []

    def add_reason(text: str) -> None:
        cleaned = str(text).strip()
        if cleaned and cleaned not in reasons:
            reasons.append(cleaned)

    audit = report.get("dimension_definition_point_audit") or {}
    tol = audit.get("point_tolerance", 0.01)
    for dimension in audit.get("dimensions", []) or []:
        if not dimension.get("bound_to_geometry", True):
            label = dimension.get("display_text") or _ROLE_LABELS_ZH.get(
                str(dimension.get("dimension_role", "")),
                dimension.get("dimension_role"),
            )
            handle = dimension.get("dimension_handle")
            handle_suffix = f"，句柄 {handle}" if handle else ""
            add_reason(
                f"尺寸 {label} 定义点未绑定几何（偏差 {dimension.get('point_error')} mm，"
                f"允许 {tol} mm{handle_suffix}）"
            )
    for role, item in (audit.get("required_roles") or {}).items():
        if isinstance(item, dict) and item.get("status") != "PASS":
            role_label = _ROLE_LABELS_ZH.get(role, role)
            add_reason(
                f"必备尺寸角色「{role_label}」未通过（数量 {item.get('actual_count')}/"
                f"{item.get('minimum_count')}，期望测量值 {item.get('expected_measurement')} mm）"
            )
    for mismatch in audit.get("text_measurement_mismatches") or []:
        add_reason(
            f"尺寸显示文字与几何实测不符：{mismatch.get('display_text')} "
            f"vs {mismatch.get('native_measurement')} mm（句柄 {mismatch.get('dimension_handle')}）"
        )
    for orphan in audit.get("orphan_parametric_dimensions") or []:
        add_reason(
            f"参数槽区内残留未分类尺寸：{orphan.get('display_text') or orphan.get('measurement')} "
            f"（句柄 {orphan.get('dimension_handle')}）"
        )
    for overlap in audit.get("dimension_text_overlaps") or []:
        add_reason(
            f"尺寸文字重叠：{overlap.get('first_text')}（{overlap.get('first_handle')}）"
            f"与 {overlap.get('second_text')}（{overlap.get('second_handle')}）"
        )
    arrow_audit = report.get("dimension_arrow_audit") or audit.get("dimension_arrow_audit")
    if isinstance(arrow_audit, dict) and arrow_audit.get("release_allowed") is False:
        invalid_arrows = arrow_audit.get("invalid_dimensions") or []
        for entry in invalid_arrows[:5]:
            label = entry.get("display_text") or _ROLE_LABELS_ZH.get(
                str(entry.get("dimension_role", "")),
                entry.get("dimension_role") or entry.get("dimension_handle"),
            )
            issues = "、".join(str(item) for item in (entry.get("issues") or []))
            add_reason(
                f"尺寸 {label} 箭头/标注块异常（句柄 {entry.get('dimension_handle')}：{issues}）"
            )

    # Single-guide inspection and dual_spec_validation gates
    inspection = report.get("inspection")
    if isinstance(inspection, dict):
        for check in inspection.get("checks") or []:
            if check.get("ok") is False:
                add_reason(_describe_single_inspection_check(check))
    dual_spec = report.get("dual_spec_validation")
    if isinstance(dual_spec, dict):
        for check in dual_spec.get("checks") or []:
            if check.get("ok") is False:
                add_reason(f"双规格规则校验未通过：{check.get('name')}")

    # Shared duplicate / precision audits
    dup_audit = report.get("parametric_duplicate_audit")
    if isinstance(dup_audit, dict) and dup_audit.get("release_allowed") is False:
        groups = dup_audit.get("duplicate_groups") or []
        add_reason(f"正式图存在重复参数化图元（{len(groups)} 组）")
    prec_audit = report.get("dimension_precision_audit")
    if isinstance(prec_audit, dict) and prec_audit.get("release_allowed") is False:
        invalid = prec_audit.get("invalid_dimensions") or []
        samples = "、".join(str(item.get("text")) for item in invalid[:5])
        add_reason(
            f"尺寸小数位数不符合两位小数规范（{len(invalid)} 处"
            + (f"：{samples}" if samples else "")
            + "）"
        )

    # Dual-guide detailed gates
    wheel_audit = report.get("wheel_notch_geometry_audit")
    if isinstance(wheel_audit, dict) and wheel_audit.get("release_allowed") is False:
        for wheel in wheel_audit.get("wheels") or []:
            if wheel.get("release_allowed") is False:
                add_reason(
                    f"侧视砂轮校验失败（视图 {wheel.get('view')} 第 {wheel.get('station')} 砂轮/"
                    f"{wheel.get('wheel_position')}：实测吃入 {wheel.get('measured_cut_in_depth')} mm，"
                    f"期望 {wheel.get('expected_cut_in_depth')} mm；实测开口 {wheel.get('measured_opening')} mm，"
                    f"上限 {wheel.get('opening_limit')} mm；外轮廓连通={wheel.get('outer_endpoints_connected')}）"
                )
    line_type_audit = report.get("release_line_type_audit")
    if isinstance(line_type_audit, dict) and line_type_audit.get("release_allowed") is False:
        add_reason("双导轨图层/线型/颜色规范校验未通过（SIDE_CAVITY 须绿色 DASHED，PARAM_SLOT 须白色，中心线须红色 CENTER）")
    contour_audit = report.get("section_contour_closure_audit")
    if isinstance(contour_audit, dict) and contour_audit.get("release_allowed") is False:
        add_reason(
            f"截面型腔轮廓未严格闭合（实测节数 {contour_audit.get('actual_section_count')}/"
            f"{contour_audit.get('expected_section_count')}）"
        )
    main_arc_audit = report.get("main_arc_sweeps_audit")
    if isinstance(main_arc_audit, dict) and main_arc_audit.get("release_allowed") is False:
        add_reason(
            f"双导轨主圆弧扫角异常（实测 {main_arc_audit.get('actual_arc_count')}/"
            f"{main_arc_audit.get('expected_arc_count')} 段，扫角 {main_arc_audit.get('sweeps_deg')}）"
        )
    dual_checks = report.get("checks")
    if isinstance(dual_checks, dict):
        skip_if_already_detailed = {
            "all_release_dimensions_bound_to_geometry",
            "all_required_dimension_roles_pass",
            "section_contours_are_closed",
            "SIDE_DERIVED_release_lines_are_continuous",
            "wheel_notches_match_actual_cavity_geometry",
            "main_arc_sweeps_valid",
            "release_generated",
        }
        for key, passed in dual_checks.items():
            if passed is False:
                if key in skip_if_already_detailed and reasons:
                    continue
                add_reason(_DUAL_CHECK_LABELS_ZH.get(key, f"双导轨校验项 {key} 未通过"))

    if audit.get("all_required_roles_pass") is False and not any("必备尺寸角色" in r for r in reasons):
        add_reason("关键尺寸角色审计未通过")
    return reasons


def build_audit_summary(report: dict[str, Any]) -> dict[str, Any]:
    """Build one compact, uniform audit summary for both single- and dual-guide reports."""
    audit = report.get("dimension_definition_point_audit") or {}
    dimensions = audit.get("dimensions") or []
    dimension_total = int(audit.get("dimension_count", len(dimensions)))
    dimension_failed = sum(
        1 for entry in dimensions if not entry.get("bound_to_geometry", True)
    )
    point_errors = [
        float(entry["point_error"])
        for entry in dimensions
        if entry.get("point_error") is not None
    ]
    max_point_error_mm = round(max(point_errors, default=0.0), 6)

    inspection = report.get("inspection")
    if isinstance(inspection, dict) and isinstance(inspection.get("checks"), list):
        checks_by_name = {
            str(check.get("name")): bool(check.get("ok"))
            for check in inspection.get("checks", [])
            if isinstance(check, dict)
        }
        contour_closed = checks_by_name.get("section_contour_closure", False)
        layers_clean = (
            checks_by_name.get("release_layers", False)
            and checks_by_name.get("section_display_styles", True)
            and checks_by_name.get("formula_text_absent", True)
        )
    else:
        contour_audit = report.get("section_contour_closure_audit") or {}
        line_type_audit = report.get("release_line_type_audit") or {}
        dual_checks = report.get("checks") if isinstance(report.get("checks"), dict) else {}
        contour_closed = bool(
            contour_audit.get(
                "release_allowed",
                dual_checks.get("section_contours_are_closed", False),
            )
        )
        layers_clean = (
            bool(
                line_type_audit.get(
                    "release_allowed",
                    dual_checks.get("SIDE_DERIVED_release_lines_are_continuous", False),
                )
            )
            and bool(
                (report.get("release_layers_audit") or {}).get(
                    "release_allowed",
                    dual_checks.get("release_layers_clean", True),
                )
            )
            and bool(
                (report.get("formula_text_audit") or {}).get(
                    "release_allowed",
                    dual_checks.get("formula_text_absent", True),
                )
            )
        )

    dimensions_bound = bool(audit.get("release_allowed", False)) if audit else False
    failure_reasons = _collect_failure_reasons(report)
    return {
        "release_allowed": bool(report.get("release_allowed", False)),
        "contour_closed": bool(contour_closed),
        "layers_clean": bool(layers_clean),
        "dimensions_bound": bool(dimensions_bound),
        "dimension_total": dimension_total,
        "dimension_failed": dimension_failed,
        "max_point_error_mm": max_point_error_mm,
        "failure_reasons": failure_reasons,
    }


def validation_failure_message(report: dict[str, Any]) -> str:
    """Describe failed release gates using the persisted validation evidence."""
    reasons = build_audit_summary(report)["failure_reasons"]
    message = "完整 DXF 校验未通过，正式图纸未输出。"
    return message + ("\n" + "\n".join(reasons) if reasons else "")


def write_validation_report_json(
    profile: TileSection | BlockGuideSection,
    parsed_spec: FinishedSpec | BlockSpec,
    machine: MachineConfig,
    debug_dxf: str | Path,
    release_dxf: str | Path,
    preview_png: str | Path,
    report_path: str | Path,
    release_inspection_dxf: str | Path | None = None,
    input_rule: dict[str, Any] | None = None,
    dimension_definition_point_audit: dict[str, Any] | None = None,
    *,
    release_doc: Any | None = None,
) -> dict[str, Any]:
    report = build_validation_report_payload(
        profile,
        parsed_spec,
        machine,
        debug_dxf=debug_dxf,
        release_dxf=release_dxf,
        preview_png=preview_png,
        release_inspection_dxf=release_inspection_dxf,
        input_rule=input_rule,
        dimension_definition_point_audit=dimension_definition_point_audit,
        release_doc=release_doc,
    )
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def build_validation_report_payload(
    profile: TileSection | BlockGuideSection,
    parsed_spec: FinishedSpec | BlockSpec,
    machine: MachineConfig,
    debug_dxf: str | Path,
    release_dxf: str | Path,
    preview_png: str | Path,
    release_inspection_dxf: str | Path | None = None,
    input_rule: dict[str, Any] | None = None,
    dimension_definition_point_audit: dict[str, Any] | None = None,
    *,
    release_doc: Any | None = None,
) -> dict[str, Any]:
    guide = profile.guide_spec
    side = build_side_view_geometry(
        profile,
        template=SideViewTemplateConfig(wheel_radius=machine.wheel_radius),
        layout=machine.side_layout,
    )  # type: ignore[arg-type]
    inspection_path = Path(release_inspection_dxf or release_dxf)
    doc_for_audit = release_doc
    if doc_for_audit is None and inspection_path.exists():
        import ezdxf

        doc_for_audit = ezdxf.readfile(inspection_path)
    if doc_for_audit is not None:
        release_inspection = inspect_release_doc(
            profile,
            machine,
            doc_for_audit,
            dxf_path=inspection_path,
        )
        duplicate_entity_audit = build_modelspace_parametric_duplicate_audit(
            doc_for_audit.modelspace()
        )
        dimension_precision_audit = build_dimension_precision_audit(
            doc_for_audit.modelspace()
        )
        dimension_arrow_audit = build_dimension_arrow_audit(doc_for_audit)
    else:
        release_inspection = {
            "dxf_path": str(inspection_path),
            "release_allowed": False,
            "checks": [
                {
                    "name": "release_candidate_exists",
                    "ok": False,
                    "details": {"path": str(inspection_path)},
                }
            ],
        }
        duplicate_entity_audit = {
            "audited_entity_count": 0,
            "duplicate_groups": [],
            "release_allowed": False,
        }
        dimension_precision_audit = {
            "checked_dimension_count": 0,
            "invalid_dimensions": [],
            "release_allowed": False,
        }
        dimension_arrow_audit = {
            "checked_dimension_count": 0,
            "invalid_dimension_count": 0,
            "invalid_dimensions": [],
            "release_allowed": False,
        }
    required_dimensions = _required_dimension_roles_payload(release_inspection)
    dual_spec_validation = _dual_spec_validation_payload(profile, input_rule)

    release_allowed = bool(release_inspection["release_allowed"])
    release_allowed = release_allowed and bool(
        duplicate_entity_audit["release_allowed"]
    )
    release_allowed = release_allowed and bool(
        dimension_precision_audit["release_allowed"]
    )
    release_allowed = release_allowed and bool(
        dimension_arrow_audit["release_allowed"]
    )
    if dimension_definition_point_audit is not None:
        release_allowed = release_allowed and bool(
            dimension_definition_point_audit.get("release_allowed")
        )
    release_allowed = release_allowed and bool(
        dual_spec_validation["all_pass"]
    )

    return {
        "workflow": list(WORKFLOW_STEPS),
        "paths": {
            "debug_dxf": str(debug_dxf),
            "release_dxf": str(release_dxf),
            "release_inspection_dxf": str(inspection_path),
            "preview_png": str(preview_png),
        },
        "machine": {
            "machine_id": machine.machine_id,
            "machine_name": machine.machine_name,
            "guide_length": machine.guide_length,
            "wheel_positions": list(machine.wheel_positions),
            "guide_sections": machine.guide_sections,
            "wheel_radius": machine.wheel_radius,
            "side_fixed_spans": list(machine.side_fixed_spans),
            "section_template_path": str(machine.section_template_path),
            "side_template_path": str(machine.side_template_path),
        },
        "input_rule": input_rule,
        "product_spec": _product_spec_payload(parsed_spec, profile),
        "process_parameters": {
            "R_form": _r_form_payload(profile),
            "slot_width": _slot_width_payload(profile),
            "guide_thickness": {
                "formula": (
                    "preform_block_thickness_mid + global_thickness_clearance"
                    if (
                        isinstance(profile, BlockGuideSection)
                        or isinstance(profile, TileSection)
                        and profile.preform_block_spec is not None
                    )
                    else "preform_thickness_mid + thickness_clearance_mid"
                ),
                "base_thickness": guide.finished_thickness,
                "thickness_clearance_mid": guide.thickness_clearance_mid_value,
                "result": guide.guide_thickness,
            },
            "relief": {
                "relief_count": guide.relief.relief_count,
                "relief_size": guide.relief.relief_size,
                "relief_label": guide.relief.relief_label,
                "topology": _relief_topology_payload(profile, machine),
            },
        },
        "side_view": {
            "slot_base_height": side.derived.slot_base_height,
            "side_cut_in_allowance": side.derived.side_cut_in_allowance,
            "side_projected_slot_height": _side_projected_slot_height_payload(profile, machine),
            "guide_outer_height": side.derived.guide_outer_height,
            "guide_thickness": side.derived.guide_thickness,
            "wheel_cut_allowance": side.derived.wheel_cut_allowance,
            "side_clearance_height": _side_clearance_height_payload(profile, side),
            "wheel_notch": _wheel_notch_payload(profile, machine, side),
        },
        "fixed_template_dimensions": {
            "section": {
                "outer_width": guide.outer_width,
                "outer_height": guide.outer_height,
                "slot_base_height": guide.slot_base_height,
                "center_opening": guide.center_opening,
                "center_opening_max": machine.section_center_opening,
                "center_opening_rule": "floor(min(slot_width * 0.30, machine.section_center_opening), 0.01 mm)",
                "slot_center_offset": guide.slot_center_offset,
            },
            "side": {
                "fixed_spans": list(machine.side_fixed_spans),
                "guide_length": machine.guide_length,
                "wheel_radius": side.template.wheel_radius,
            },
        },
        "required_dimension_roles": required_dimensions,
        "dual_spec_validation": dual_spec_validation,
        "inspection": release_inspection,
        "dimension_definition_point_audit": dimension_definition_point_audit,
        "parametric_duplicate_audit": duplicate_entity_audit,
        "dimension_precision_audit": dimension_precision_audit,
        "dimension_arrow_audit": dimension_arrow_audit,
        "release_allowed": release_allowed,
    }


def _dual_spec_validation_payload(
    profile: TileSection | BlockGuideSection,
    input_rule: dict[str, Any] | None,
) -> dict[str, Any]:
    if not input_rule or "groove_profile" not in input_rule:
        return {
            "applicable": False,
            "checks": [],
            "all_pass": True,
        }
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, **details: Any) -> None:
        checks.append({"name": name, "ok": bool(ok), "details": details})

    add(
        "separate_pre_and_finished_specs",
        bool(input_rule.get("pre_grinding_spec"))
        and bool(input_rule.get("finished_spec")),
        pre_grinding_spec=input_rule.get("pre_grinding_spec"),
        finished_spec=input_rule.get("finished_spec"),
    )
    add(
        "centralized_groove_decision",
        input_rule.get("groove_profile")
        in {"rectangular_groove", "flat_arc_groove", "same_r_tile_groove"},
        groove_profile=input_rule.get("groove_profile"),
        confidence=input_rule.get("confidence"),
    )
    add(
        "no_unresolved_warnings",
        not input_rule.get("warnings"),
        warnings=input_rule.get("warnings", []),
    )
    wheel_sequence = input_rule.get("wheel_sequence") or []
    wheel_side_map = {"上": "upper", "下": "lower", "左": "left", "右": "right"}
    configured_first_side = (
        wheel_side_map.get(str(wheel_sequence[0])) if wheel_sequence else None
    )
    add(
        "first_wheel_side_matches_machine_sequence",
        configured_first_side is not None
        and input_rule.get("first_wheel_side") == configured_first_side,
        wheel_sequence=wheel_sequence,
        first_wheel_side=input_rule.get("first_wheel_side"),
        expected_first_wheel_side=configured_first_side,
    )

    if (
        isinstance(profile, TileSection) and profile.preform_block_spec is not None
    ) or (
        isinstance(profile, BlockGuideSection) and profile.finished_spec is not None
    ):
        preform = profile.preform_block_spec
        guide = profile.guide_spec
        finished = (
            profile.finished_spec
            if isinstance(profile, BlockGuideSection)
            else profile.finished_spec
        )
        uses_length_ref = (
            isinstance(profile, BlockGuideSection)
            and profile.slot_reference == "length"
        )
        expected_ref_nominal = preform.length if uses_length_ref else preform.width
        add(
            "slot_width_uses_pre_grinding_nominal_width",
            abs(guide.chord_width - expected_ref_nominal) <= 1e-9,
            guide_chord_width=guide.chord_width,
            pre_grinding_width=expected_ref_nominal,
            finished_width=finished.chord_width,
        )
        if uses_length_ref:
            tol_upper = (
                float(preform.length_tolerance_upper)
                if preform.has_length_tolerance
                else 0.0
            )
            tol_lower = (
                float(preform.length_tolerance_lower)
                if preform.has_length_tolerance
                else 0.0
            )
            tol_ok = (
                abs(guide.preform_tolerance.upper - tol_upper) <= 1e-9
                and abs(guide.preform_tolerance.lower - tol_lower) <= 1e-9
            )
            preform_tol_payload = [
                preform.length_tolerance_upper,
                preform.length_tolerance_lower,
            ]
        else:
            tol_ok = (
                preform.has_width_tolerance
                and abs(
                    guide.preform_tolerance.upper - float(preform.width_tolerance_upper)
                )
                <= 1e-9
                and abs(
                    guide.preform_tolerance.lower - float(preform.width_tolerance_lower)
                )
                <= 1e-9
            )
            preform_tol_payload = [
                preform.width_tolerance_upper,
                preform.width_tolerance_lower,
            ]
        add(
            "slot_width_uses_pre_grinding_tolerance",
            tol_ok,
            guide_tolerance=[guide.preform_tolerance.upper, guide.preform_tolerance.lower],
            pre_grinding_tolerance=preform_tol_payload,
        )
        add(
            "guide_thickness_uses_pre_grinding_thickness",
            abs(guide.finished_thickness - preform.thickness_mid) <= 1e-9,
            guide_base_thickness=guide.finished_thickness,
            pre_grinding_thickness_mid=preform.thickness_mid,
            finished_thickness=finished.finished_thickness,
        )
        expected_radius = (
            finished.R_outer_finished
            if finished.finished_shape == "bread"
            else max(
                finished.R_outer_finished,
                finished.R_inner_finished,
            )
        )
        if isinstance(profile, BlockGuideSection):
            add(
                "single_R_block_preform_uses_rectangular_groove",
                finished.finished_shape == "bread"
                and input_rule.get("groove_profile") == "rectangular_groove"
                and input_rule.get("arc_radius") is None
                and profile.process_type == "block_to_bread_rectangular",
                process_type=profile.process_type,
                groove_profile=input_rule.get("groove_profile"),
                finished_target_radius=expected_radius,
            )
        else:
            add(
                "arc_radius_uses_finished_spec",
                abs(profile.forming_spec.R_form - expected_radius) <= 1e-9
                and abs(float(input_rule.get("arc_radius")) - expected_radius) <= 1e-9,
                R_form=profile.forming_spec.R_form,
                expected_finished_radius=expected_radius,
            )
            add(
                "double_R_tile_keeps_tile_classification",
                input_rule.get("product_shape_after") == "tile_shape"
                and profile.process_type == "block_to_tile",
                process_type=profile.process_type,
                product_shape_after=input_rule.get("product_shape_after"),
            )
        opposite = {
            "upper": "lower",
            "lower": "upper",
            "left": "right",
            "right": "left",
        }.get(str(input_rule.get("first_wheel_side")))
        large_inner_radius = (
            finished.finished_shape == "tile"
            and finished.R_inner_finished - finished.R_outer_finished
            > LARGE_INNER_RADIUS_DIFFERENCE_THRESHOLD
        )
        expected_arc_center_side = "lower" if large_inner_radius else opposite
        if isinstance(profile, TileSection):
            add(
                "arc_surface_follows_first_wheel",
                input_rule.get("arc_side") == input_rule.get("first_wheel_side"),
                first_wheel_side=input_rule.get("first_wheel_side"),
                arc_side=input_rule.get("arc_side"),
            )
            add(
                "arc_center_follows_resolved_orientation_rule",
                expected_arc_center_side is not None
                and input_rule.get("arc_center_side") == expected_arc_center_side
                and profile.arc_center_side == expected_arc_center_side,
                first_wheel_side=input_rule.get("first_wheel_side"),
                arc_center_side=input_rule.get("arc_center_side"),
                expected_arc_center_side=expected_arc_center_side,
                large_inner_radius_rule=large_inner_radius,
            )
        first_vector = input_rule.get("first_wheel_vector")
        center_vector = input_rule.get("arc_center_vector")
        vectors_opposite = (
            isinstance(first_vector, list)
            and isinstance(center_vector, list)
            and len(first_vector) == 2
            and len(center_vector) == 2
            and all(
                abs(float(first_vector[index]) + float(center_vector[index])) <= 1e-9
                for index in (0, 1)
            )
        )
        vectors_equal = (
            isinstance(first_vector, list)
            and isinstance(center_vector, list)
            and len(first_vector) == 2
            and len(center_vector) == 2
            and all(
                abs(float(first_vector[index]) - float(center_vector[index])) <= 1e-9
                for index in (0, 1)
            )
        )
        expected_vectors_match = (
            vectors_equal
            if expected_arc_center_side == input_rule.get("first_wheel_side")
            else vectors_opposite
        )
        if isinstance(profile, TileSection):
            add(
                "template_coordinate_transform_preserves_arc_center_direction",
                expected_vectors_match,
                template_coordinate_system=input_rule.get("template_coordinate_system"),
                first_wheel_vector=first_vector,
                arc_center_vector=center_vector,
                expected_arc_center_side=expected_arc_center_side,
            )

    return {
        "applicable": True,
        "checks": checks,
        "all_pass": all(check["ok"] for check in checks),
    }


def _required_dimension_roles_payload(inspection: dict[str, Any]) -> dict[str, Any]:
    for check in inspection.get("checks", []):
        if check.get("name") == "required_dimension_roles":
            return dict(check.get("details", {}).get("roles", {}))
    return {}


def _relief_topology_payload(
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
) -> dict[str, Any]:
    if (
        machine.machine_id == "triple_single_down_up"
        and profile.process_type
        in {"block_to_tile", "block_to_bread", "block_to_bread_rectangular"}
    ):
        return {
            "source": "archived triple_single_down_up standard CAD",
            "total_local_arcs": 6,
            "groups": {
                "4-1": {
                    "count": 4,
                    "radius": profile.guide_spec.relief.relief_size / 2.0,
                    "dependency": "slot side boundaries and current upper/lower profile tangency",
                },
                "2-0.5": {
                    "count": 2,
                    "radius": 0.5,
                    "dependency": "section_center_opening and local profile tangency",
                    "independent_of_slot_width": True,
                },
            },
        }
    return {
        "total_local_arcs": profile.guide_spec.relief.relief_count,
        "groups": {
            "configured_relief": {
                "count": profile.guide_spec.relief.relief_count,
                "radius": profile.guide_spec.relief.relief_size / 2.0,
            }
        },
    }


def _product_spec_payload(
    parsed_spec: FinishedSpec | BlockSpec,
    profile: TileSection | BlockGuideSection,
) -> dict[str, Any]:
    if isinstance(parsed_spec, FinishedSpec):
        payload = {
            "shape": parsed_spec.finished_shape,
            "process_type": profile.process_type,
            "raw_spec": parsed_spec.raw,
            "R_outer_finished": parsed_spec.R_outer_finished,
            "R_inner_finished": (
                None if parsed_spec.finished_shape == "bread" else parsed_spec.R_inner_finished
            ),
            "nominal_chord_width": parsed_spec.chord_width,
            "product_length": parsed_spec.length,
            "finished_thickness": parsed_spec.finished_thickness,
            "thickness_tolerance_upper": parsed_spec.thickness_tolerance_upper,
            "thickness_tolerance_lower": parsed_spec.thickness_tolerance_lower,
            "preform_thickness_mid": parsed_spec.preform_thickness_mid,
            "preform_upper_tol": parsed_spec.chord_width_tolerance_upper,
            "preform_lower_tol": parsed_spec.chord_width_tolerance_lower,
        }
        if (
            isinstance(profile, TileSection) and profile.preform_block_spec is not None
        ) or (
            isinstance(profile, BlockGuideSection) and profile.finished_spec is not None
        ):
            preform = profile.preform_block_spec
            payload["preform_block"] = {
                "raw_spec": preform.raw,
                "length": preform.length,
                "width": preform.width,
                "width_tolerance_upper": preform.width_tolerance_upper,
                "width_tolerance_lower": preform.width_tolerance_lower,
                "thickness": preform.thickness,
                "thickness_tolerance_upper": preform.thickness_tolerance_upper,
                "thickness_tolerance_lower": preform.thickness_tolerance_lower,
                "thickness_mid": preform.thickness_mid,
            }
        return payload
    return {
        "shape": "block",
        "raw_spec": parsed_spec.raw,
        "length": parsed_spec.length,
        "width": parsed_spec.width,
        "thickness": parsed_spec.thickness,
        "length_tolerance_upper": parsed_spec.length_tolerance_upper,
        "length_tolerance_lower": parsed_spec.length_tolerance_lower,
        "width_tolerance_upper": parsed_spec.width_tolerance_upper,
        "width_tolerance_lower": parsed_spec.width_tolerance_lower,
        "thickness_tolerance_upper": parsed_spec.thickness_tolerance_upper,
        "thickness_tolerance_lower": parsed_spec.thickness_tolerance_lower,
    }


def _r_form_payload(profile: TileSection | BlockGuideSection) -> dict[str, Any] | None:
    if isinstance(profile, BlockGuideSection):
        if profile.finished_spec is None:
            return None
        return {
            "formula": "finished single R is the product target only; guide groove follows the rectangular preform envelope",
            "R_outer_finished": profile.finished_spec.R_outer_finished,
            "R_inner_finished": None,
            "result": None,
            "guide_section_arc_radius": None,
            "lower_surface": "plane",
            "upper_surface": "plane",
        }
    if not isinstance(profile, TileSection):
        return None
    spec = profile.finished_spec
    block_to_tile = profile.process_type == "block_to_tile"
    block_to_bread = profile.process_type == "block_to_bread"
    return {
        "formula": (
            (
                "max finished radius on first-wheel side; opposite surface is plane"
                if profile.process_type == "block_to_tile"
                else "max finished radius for upper arc; lower surface is plane"
            )
            if block_to_tile
            else (
                "single finished bread radius for upper arc; lower surface is plane"
                if block_to_bread
                else "max(R_outer_finished, R_inner_finished)"
            )
        ),
        "R_outer_finished": spec.R_outer_finished,
        "R_inner_finished": None if block_to_bread else spec.R_inner_finished,
        "result": profile.forming_spec.R_form,
        "arc_surface_side": profile.arc_side,
        "arc_center_side": profile.arc_center_side,
        "guide_thickness_reference": (
            "narrowest_gap_between_arc_apex_and_opposing_plane"
            if block_to_tile
            and profile.arc_side == "lower"
            and profile.arc_center_side == "lower"
            and spec.R_inner_finished - spec.R_outer_finished
            > LARGE_INNER_RADIUS_DIFFERENCE_THRESHOLD
            else "standard_cavity_base_datum"
        ),
        "forming_profile_R_outer": profile.forming_profile.params.R_outer,
        "forming_profile_R_inner": (
            None if block_to_tile or block_to_bread else profile.forming_profile.params.R_inner
        ),
        "lower_surface": (
            "R_form_arc"
            if block_to_tile and profile.arc_side == "lower"
            else "plane"
            if block_to_tile or block_to_bread
            else "R_form_arc"
        ),
        "upper_surface": (
            "R_form_arc"
            if not block_to_tile or profile.arc_side == "upper"
            else "plane"
        ),
    }


def _slot_width_payload(profile: TileSection | BlockGuideSection) -> dict[str, Any]:
    guide = profile.guide_spec
    return {
        "formula": "nominal_chord_width + (preform_upper_tol + preform_lower_tol) / 2 + slot_clearance_mid",
        "nominal_chord_width": guide.chord_width,
        "preform_upper_tol": guide.preform_tolerance.upper,
        "preform_lower_tol": guide.preform_tolerance.lower,
        "preform_width_max": guide.product_preform_width_max,
        "preform_width_min": guide.product_preform_width_min,
        "preform_width_mid": guide.product_preform_width_average,
        "preform_width_tolerance_range": _rounded(
            guide.product_preform_width_max - guide.product_preform_width_min
        ),
        "slot_clearance_mid": guide.tolerance_slot_clearance,
        "slot_width_raw": guide.guide_slot_width_raw,
        "machine_precision": 0.01,
        "rounding": "round_half_up_to_0.01",
        "slot_width": guide.guide_slot_width,
        "slot_width_tolerance": guide.slot_width_tolerance,
        "slot_width_range": [_rounded(guide.slot_width_min), _rounded(guide.slot_width_max)],
        "product_width_range": [_rounded(guide.product_preform_width_min), _rounded(guide.product_preform_width_max)],
        "total_clearance_range": [_rounded(guide.total_clearance_min), _rounded(guide.total_clearance_max)],
        "single_side_clearance_range": [_rounded(guide.side_clearance_min), _rounded(guide.side_clearance_max)],
        "uses_tolerance_based_slot_width": guide.use_tolerance_based_slot_width,
    }


def _side_projected_slot_height_payload(profile: TileSection | BlockGuideSection, machine: MachineConfig) -> dict[str, Any]:
    side = build_side_view_geometry(
        profile,
        template=SideViewTemplateConfig(wheel_radius=machine.wheel_radius),
        layout=machine.side_layout,
    )  # type: ignore[arg-type]
    if isinstance(profile, TileSection) and machine.section_style == "triple_single_down_up_flat_arc":
        return {
            "formula": "fixed_slot_base_height",
            "fixed_slot_base_height": profile.guide_spec.slot_base_height,
            "result": profile.guide_spec.slot_base_height,
            "note": "三头机单导轨（下上）侧面不使用 slot_base_height + 0.50；12.0 为固定型腔下沿。",
        }
    if isinstance(profile, TileSection) and machine.section_style == "bed_618_fixed_base":
        return {
            "formula": "fixed_slot_base_height",
            "fixed_slot_base_height": profile.guide_spec.slot_base_height,
            "result": side.derived.side_projected_slot_height,
            "note": "618磨床导轨型腔下沿高度20.9为固定数值；侧面投影不使用 slot_base_height + 0.50。",
        }
    if (
        isinstance(profile, BlockGuideSection)
        and machine.side_layout.block_side_mode == "slot_base_plus_wheel_cut_in"
    ):
        return {
            "formula": "fixed_machine_slot_base_height",
            "fixed_slot_base_height": profile.guide_spec.slot_base_height,
            "wheel_cut_in_formula": "preform_thickness_mid * 0.6",
            "lower_wheel_cut_in": side.derived.wheel_cut_in_depth,
            "upper_wheel_cut_in": side.derived.wheel_cut_allowance,
            "result": side.derived.side_projected_slot_height,
        }
    if (
        isinstance(profile, BlockGuideSection)
        and machine.side_layout.block_side_mode == "fixed_top_gap"
    ):
        return {
            "formula": "guide_outer_height - block_fixed_top_gap - guide_thickness",
            "guide_outer_height": side.derived.guide_outer_height,
            "block_fixed_top_gap": machine.side_layout.block_fixed_top_gap,
            "guide_thickness": profile.guide_spec.guide_thickness,
            "result": side.derived.side_projected_slot_height,
        }
    if isinstance(profile, BlockGuideSection):
        return {
            "formula": "block_side_projected_slot_height",
            "block_side_projected_slot_height": machine.side_layout.block_side_projected_slot_height,
            "result": side.derived.side_projected_slot_height,
        }
    return {
        "formula": "slot_base_height + side_cut_in_allowance",
        "slot_base_height": side.derived.slot_base_height,
        "side_cut_in_allowance": side.derived.side_cut_in_allowance,
        "result": side.derived.side_projected_slot_height,
    }


def _side_clearance_height_payload(profile: TileSection | BlockGuideSection, side) -> dict[str, Any]:
    if isinstance(profile, BlockGuideSection):
        if side.derived.wheel_cut_allowance > 0.0:
            return {
                "formula": "guide_outer_height - slot_base_height - guide_thickness + upper_wheel_cut_in",
                "guide_outer_height": side.derived.guide_outer_height,
                "slot_base_height": side.derived.slot_base_height,
                "guide_thickness": side.derived.guide_thickness,
                "upper_wheel_cut_in": side.derived.wheel_cut_allowance,
                "result": side.derived.side_clearance_height,
            }
        return {
            "formula": "guide_outer_height - side_projected_slot_height - preform_thickness_mid * 0.6",
            "guide_outer_height": side.derived.guide_outer_height,
            "side_projected_slot_height": side.derived.side_projected_slot_height,
            "preform_thickness_mid": profile.block_spec.thickness_mid,
            "result": side.derived.side_clearance_height,
        }
    return {
        "formula": "guide_outer_height - slot_base_height - guide_thickness - upper_cavity_sagitta + wheel_cut_allowance",
        "guide_outer_height": side.derived.guide_outer_height,
        "slot_base_height": side.derived.slot_base_height,
        "guide_thickness": side.derived.guide_thickness,
        "wheel_cut_allowance": side.derived.wheel_cut_allowance,
        "upper_cavity_sagitta": side.derived.upper_cavity_sagitta,
        "result": side.derived.side_clearance_height,
    }


def _wheel_notch_payload(
    profile: TileSection | BlockGuideSection,
    machine: MachineConfig,
    side,
) -> dict[str, Any] | None:
    if not isinstance(profile, (TileSection, BlockGuideSection)) or not any(
        position in {"下", "上"} for position in machine.wheel_positions
    ):
        return None
    radius = side.template.wheel_radius
    has_lower_wheel = "下" in machine.wheel_positions
    has_upper_wheel = "上" in machine.wheel_positions
    cut_in_depth = profile.process_thickness * WHEEL_CUT_IN_RATIO
    lower_cavity_opening = side.derived.lower_cavity_notch_opening
    upper_cavity_opening = side.derived.upper_cavity_notch_opening
    effective_cut_in_depth = side.derived.wheel_notch_depth - profile.guide_spec.slot_base_height
    opening_y = machine.side_layout.lower_y + profile.guide_spec.slot_base_height
    natural_wheel_center_y = opening_y + cut_in_depth - radius
    adjusted_wheel_center_y = machine.side_layout.lower_y + side.derived.wheel_notch_depth - radius
    return {
        "natural_cut_in_formula": (
            "preform_block_thickness_mid * 0.6"
            if profile.preform_block_spec is not None
            else "finished_thickness * 0.6"
        ),
        "process_thickness": profile.process_thickness,
        "natural_cut_in_depth": cut_in_depth,
        "natural_opening": 2.0 * (radius * radius - (radius - cut_in_depth) ** 2) ** 0.5,
        "opening_limit_formula": "product_length * 0.6",
        "opening_limit": side.derived.wheel_notch_opening_limit,
        "lower_cavity_notch_opening": lower_cavity_opening,
        "upper_cavity_notch_opening": upper_cavity_opening,
        "upper_opening_limit": side.derived.upper_cavity_notch_opening_limit,
        "upper_effective_cut_in_depth": side.derived.wheel_cut_allowance,
        "upper_cavity_datum": "highest_actual_cavity_projection",
        "upper_cavity_datum_y": machine.side_layout.lower_y + side.derived.slot_base_height + side.derived.guide_thickness + side.derived.upper_cavity_sagitta,
        "effective_cut_in_depth": effective_cut_in_depth,
        "effective_notch_top_height_from_guide_bottom": side.derived.wheel_notch_depth,
        "wheel_radius": radius,
        "product_length": profile.process_length,
        "lower_cavity_notch_opening_less_than_product_length": (
            lower_cavity_opening < profile.process_length if has_lower_wheel else True
        ),
        "lower_cavity_notch_opening_within_limit": (
            lower_cavity_opening <= side.derived.wheel_notch_opening_limit
            if has_lower_wheel and side.derived.wheel_notch_opening_limit is not None
            else True
        ),
        "upper_cavity_notch_opening_less_than_product_length": (
            upper_cavity_opening < profile.process_length if has_upper_wheel else True
        ),
        "upper_cavity_notch_opening_within_limit": (
            upper_cavity_opening <= side.derived.upper_cavity_notch_opening_limit
            if has_upper_wheel and side.derived.upper_cavity_notch_opening_limit is not None
            else True
        ),
        "natural_wheel_center_y": natural_wheel_center_y,
        "adjusted_wheel_center_y": adjusted_wheel_center_y,
        "wheel_center_shift": adjusted_wheel_center_y - natural_wheel_center_y,
        "lower_wheel_center_y": adjusted_wheel_center_y,
        "note": "上下砂轮的目标吃入深度均按成型磨前厚度中值的0.6倍计算；最终缺口开口不得超过 product_length * 0.6，超限时移动对应砂轮圆心并同步更新连接线。",
    }


def _rounded(value: float) -> float:
    return round(float(value), 6)
