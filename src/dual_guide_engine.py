from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from decimal import Decimal
import json
from math import atan2, cos, degrees, hypot, radians, sin, sqrt
from pathlib import Path
from typing import Any, Union

from .generation_progress import emit, geometry_ready
from .block_geometry import BlockGuideSection
from .cavity_projection import (
    derive_cavity_projection_profile,
    horizontal_arc_gap,
    audit_wheel_projection_openings,
)
from .dimension_writer import (
    DIMENSION_LAYER,
    TEMPLATE_DIMENSION_STYLE,
    TEMPLATE_DIMENSION_TEXT_HEIGHT,
    TEXT_NOTE_LAYER,
    add_linear_dimension_with_text,
    apply_linear_outside_extension,
    build_aligned_radial_block,
    render_linear_dimension,
    select_r_form_aligned_radial_placement,
    select_wheel_radius_aligned_angle,
    sync_aligned_radius_block,
)
from .dimension_roles import (
    SECTION_CENTER_OPENING,
    SECTION_DIMENSION_ROLES,
    SECTION_GUIDE_THICKNESS,
    SECTION_R_FORM,
    SECTION_RELIEF_RADIUS,
    SECTION_SLOT_WIDTH,
    WHEEL_RADIUS,
    get_dimension_role,
    set_dimension_role,
)
from .dimension_layout import (
    apply_custom_dimension_offsets,
    place_center_opening_dimensions_outside,
    resolve_dimension_text_overlaps,
)
from .dimension_precision import (
    build_dimension_precision_audit,
    normalize_dimension_display_precision,
)
from .dimension_arrow_audit import build_dimension_arrow_audit
from .dxf_writer import (
    DEBUG_CONTROL_LAYER,
    DEBUG_POINTS_LAYER,
    PARAM_SLOT_COLOR,
    SECTION_CENTER_LAYER,
    TemplateAnchor,
    _add_block_to_tile_flat_arc_slot_entities,
    _add_block_slot_entities,
    _add_debug_entities,
    _add_down_up_bread_slot_entities,
    _add_param_slot_entities,
    _ensure_dimension_text_style,
    _ensure_layer,
    _find_block_thickness_dimension,
    _find_block_slot_width_dimension,
    _find_block_top_gap_dimension,
    _find_dimension_by_text,
    _is_block_template_param_entity,
    _rebuild_section_top_boundary,
    _set_dimension_actual_measurement,
    _set_dimension_block_text,
    _simplify_release_layers,
    _update_down_up_flat_arc_opening_dimension,
    _update_block_relief_size_dimension,
    _update_block_slot_width_dimension,
    _update_block_thickness_dimension,
    _update_block_top_gap_dimension,
    _update_down_up_flat_arc_r_dimension,
    load_cached_template_writable,
)
from .geometry import TileSection
from .global_rules import (
    DEFAULT_WHEEL_RADIUS,
    MACHINE_PRECISION,
    WHEEL_CUT_IN_RATIO,
    format_dimension,
    wheel_notch_opening_limit,
)
from .machine_config import MachineConfig
from .release_entity_audit import (
    build_modelspace_parametric_duplicate_audit,
    release_geometry_digest,
)
from .relief_arc_audit import build_four_outer_relief_arc_audit
from .section_contour_audit import (
    build_modelspace_section_contour_closure_audit,
    build_section_contour_closure_audit,
)
from .dual_guide_release_audit import (
    build_release_line_type_audit,
    build_release_line_type_audit_from_doc,
    write_dimension_definition_point_audit,
)
from .validation_report import (
    _dual_spec_validation_payload,
    validation_failure_message,
)
from .side_view_writer import (
    SIDE_CAVITY_LAYER,
    SIDE_CENTER_LAYER,
    SIDE_DERIVED_RELEASE_LAYER,
    SIDE_DIMENSION_LAYER,
    SIDE_TEMPLATE_LAYER,
)
from .spec_parser import BlockSpec, FinishedSpec


PRODUCT_REFERENCE_LAYER = "PRODUCT_REFERENCE"
SIDE_DEBUG_LAYER = "SIDE_DEBUG"
DUAL_RELEASE_ALLOWED_LAYERS = frozenset(
    {
        "FIXED_TEMPLATE",
        "PARAM_SLOT",
        "SECTION_CENTER",
        DIMENSION_LAYER,
        TEXT_NOTE_LAYER,
        SIDE_TEMPLATE_LAYER,
        SIDE_DERIVED_RELEASE_LAYER,
        SIDE_CAVITY_LAYER,
        SIDE_DIMENSION_LAYER,
        SIDE_CENTER_LAYER,
    }
)
FORMULA_TEXT_NEEDLES = (
    "+0.50=",
    "+0.20=",
    "12.0+0.50",
    "27.0-12.0",
    "formula",
    "R_form =",
)
DualGuideProfile = Union[BlockGuideSection, TileSection]
DualGuideParsedSpec = Union[BlockSpec, FinishedSpec]


@dataclass(frozen=True)
class GuideSectionInstance:
    section_id: str
    anchor: TemplateAnchor
    fixed_spans: tuple[float, ...]
    side_bounds: tuple[float, float, float, float]
    side_centerline_x_values: tuple[float, ...]
    wheel_positions: tuple[str, ...]

    @property
    def center(self) -> tuple[float, float]:
        return (
            round(self.anchor.slot_center_x, 3),
            round((self.anchor.bottom + self.anchor.top) / 2.0, 3),
        )


@dataclass(frozen=True)
class TemplateFixedGeometry:
    guide_length: float
    side_fixed_spans: tuple[float, ...]
    outer_height: float
    outer_width: float
    r80_radius: float


@dataclass(frozen=True)
class MachineTemplate:
    machine_id: str
    machine_name: str
    dual_section_mode: str
    guide_section_1: GuideSectionInstance
    guide_section_2: GuideSectionInstance
    assembly_side_bounds: tuple[float, float, float, float]
    assembly_side_centerline_x_values: tuple[float, ...]
    fixed_geometry: TemplateFixedGeometry


class DualGuideTemplateEngine:
    def __init__(self, machine: MachineConfig) -> None:
        if machine.guide_sections != 2:
            raise ValueError("DualGuideTemplateEngine requires guide_sections = 2.")
        if machine.machine_id not in {"triple_double_up_up_up", "triple_double_down_up_up"}:
            raise NotImplementedError(f"Dual-guide generation is not implemented for {machine.machine_id}.")
        self.machine = machine

    def build_template(self) -> MachineTemplate:
        if self.machine.machine_id == "triple_double_down_up_up":
            return MachineTemplate(
                machine_id=self.machine.machine_id,
                machine_name=self.machine.machine_name,
                dual_section_mode="synchronized",
                guide_section_1=GuideSectionInstance(
                    section_id="section_1",
                    anchor=TemplateAnchor(
                        left=3222.768,
                        right=3262.768,
                        bottom=-119.995,
                        top=-92.995,
                        slot_center_x=3242.768,
                    ),
                    fixed_spans=(99.0, 90.0),
                    side_bounds=(3360.205, 3549.205, -119.995, -92.995),
                    side_centerline_x_values=(3459.205,),
                    wheel_positions=("下",),
                ),
                guide_section_2=GuideSectionInstance(
                    section_id="section_2",
                    anchor=TemplateAnchor(
                        left=3221.337,
                        right=3261.337,
                        bottom=-200.688,
                        top=-173.688,
                        slot_center_x=3241.337,
                    ),
                    fixed_spans=(90.0, 180.0, 131.0),
                    side_bounds=(3332.707, 3733.707, -200.688, -173.688),
                    side_centerline_x_values=(3422.707, 3602.707),
                    wheel_positions=("上", "上"),
                ),
                assembly_side_bounds=(3389.454, 3979.454, -617.479, -590.479),
                assembly_side_centerline_x_values=(3488.454, 3668.454, 3848.454),
                fixed_geometry=TemplateFixedGeometry(
                    guide_length=590.0,
                    side_fixed_spans=(99.0, 90.0, 90.0, 180.0, 131.0),
                    outer_height=27.0,
                    outer_width=40.0,
                    r80_radius=self.machine.wheel_radius,
                ),
            )
        return MachineTemplate(
            machine_id=self.machine.machine_id,
            machine_name=self.machine.machine_name,
            dual_section_mode="synchronized",
            guide_section_1=GuideSectionInstance(
                section_id="section_1",
                anchor=TemplateAnchor(
                    left=3222.768,
                    right=3262.768,
                    bottom=-119.995,
                    top=-92.995,
                    slot_center_x=3242.768,
                ),
                fixed_spans=(99.0, 90.0),
                side_bounds=(3360.205, 3549.205, -119.995, -92.995),
                side_centerline_x_values=(3459.205,),
                wheel_positions=("上",),
            ),
            guide_section_2=GuideSectionInstance(
                section_id="section_2",
                anchor=TemplateAnchor(
                    left=3222.768,
                    right=3262.768,
                    bottom=-215.629,
                    top=-188.629,
                    slot_center_x=3242.768,
                ),
                fixed_spans=(90.0, 180.0, 131.0),
                side_bounds=(3369.205, 3770.205, -215.629, -188.629),
                side_centerline_x_values=(3459.205, 3639.205),
                wheel_positions=("上", "上"),
            ),
            assembly_side_bounds=(3377.938, 3967.938, -504.684, -477.684),
            assembly_side_centerline_x_values=(3476.938, 3656.938, 3836.938),
            fixed_geometry=TemplateFixedGeometry(
                guide_length=590.0,
                side_fixed_spans=(99.0, 90.0, 90.0, 180.0, 131.0),
                outer_height=27.0,
                outer_width=40.0,
                r80_radius=self.machine.wheel_radius,
            ),
        )

    def write_debug_release_and_report(
        self,
        profile: DualGuideProfile,
        parsed_spec: DualGuideParsedSpec,
        output_dir: Path,
        input_rule: dict[str, Any] | None = None,
        artifact_stem: str | None = None,
        preview_callback: Any | None = None,
        dimension_offsets: Any = None,
    ) -> dict[str, Any]:
        profile = self._with_machine_center_opening(profile)
        output_dir.mkdir(parents=True, exist_ok=True)
        filenames = _artifact_filenames(artifact_stem)
        debug_path = output_dir / filenames["debug_dxf"]
        release_path = output_dir / filenames["release_dxf"]
        release_candidate_path = output_dir / filenames["release_candidate_dxf"]
        report_path = output_dir / filenames["report_json"]
        dimension_audit_path = output_dir / filenames["dimension_audit_json"]
        release_path.unlink(missing_ok=True)
        release_candidate_path.unlink(missing_ok=True)
        debug_doc, debug_result = self._build_dxf_document_with_metadata(
            profile,
            output_mode="debug",
            dimension_offsets=dimension_offsets,
        )
        debug_doc.saveas(debug_path)
        geometry_ready(debug_path, self.machine)
        emit("candidate")
        release_doc, release_result = self._build_dxf_document_with_metadata(
            profile,
            output_mode="release",
            dimension_offsets=dimension_offsets,
            raise_on_release_failure=False,
        )
        release_doc.saveas(release_candidate_path)
        if preview_callback is not None:
            emit("preview")
            preview_callback()
        emit("validation")
        dimension_audit = write_dimension_definition_point_audit(
            release_candidate_path,
            profile,
            self.machine,
            dimension_audit_path,
            doc=release_doc,
        )
        line_type_audit = build_release_line_type_audit_from_doc(release_doc)
        section_contour_audit = build_modelspace_section_contour_closure_audit(
            release_doc.modelspace(),
            expected_sections=self.machine.guide_sections,
        )
        input_rule_payload = input_rule or self._legacy_input_rule(
            profile,
            parsed_spec,
        )
        doc_audit = self.audit_release_document(
            release_doc,
            profile,
            input_rule=input_rule_payload,
            dimension_audit=dimension_audit,
        )
        release_result["cavity_projection_audit"] = doc_audit["cavity_projection_audit"]
        release_result["dxf_audit"] = doc_audit["dxf_audit"]
        release_result["release_layers_audit"] = doc_audit["release_layers_audit"]
        release_result["formula_text_audit"] = doc_audit["formula_text_audit"]
        release_result["old_parametric_geometry_audit"] = doc_audit[
            "old_parametric_geometry_audit"
        ]
        release_result["section_side_height_audit"] = doc_audit[
            "section_side_height_audit"
        ]
        release_result["dual_spec_validation"] = doc_audit["dual_spec_validation"]
        release_result["release_hides_unqualified_product_thickness"] = doc_audit[
            "release_hides_unqualified_product_thickness"
        ]
        release_result["release_cleanup"]["no_unexplained_1p80_dimension"] = doc_audit[
            "no_unexplained_1p80_dimension"
        ]
        release_gate = (
            bool(input_rule_payload.get("input_rule_valid", True))
            and doc_audit["release_allowed"]
            and line_type_audit["release_allowed"]
            and section_contour_audit["release_allowed"]
            and dimension_audit["release_allowed"]
            and release_result["release_side_dimensions_match_report"]
            and all(
                item["is_bound_to_wheel_crown"]
                for item in release_result["side_view_dimension_audit"]
            )
            and bool(release_result["r80_radius_dimension_audit"])
            and all(
                item["is_bound_to_wheel_crown"]
                for item in release_result["r80_radius_dimension_audit"]
            )
            and release_result["release_cleanup"].get("no_legacy_4p29_dimension", False)
            and release_result["release_cleanup"].get(
                "no_unexplained_1p80_dimension", False
            )
            and self._lower_wheel_release_allowed(profile)
            and self._upper_wheel_release_allowed(profile)
            and release_result["wheel_notch_geometry_audit"]["release_allowed"]
            and release_result["parametric_duplicate_audit"]["release_allowed"]
            and release_result["dimension_precision_audit"]["release_allowed"]
            and release_result["dimension_arrow_audit"]["release_allowed"]
            and all(
                item["release_allowed"]
                for item in release_result["outer_relief_arc_audit"]
            )
            and release_result["main_arc_sweeps_audit"]["release_allowed"]
            and release_result["synchronized"]
        )
        if release_gate:
            emit("promotion")
            release_candidate_path.replace(release_path)
        else:
            release_candidate_path.unlink(missing_ok=True)
            release_path.unlink(missing_ok=True)
        report = self._build_report(
            profile,
            parsed_spec,
            debug_path,
            release_path,
            debug_result,
            release_result,
            input_rule=input_rule_payload,
            dimension_audit=dimension_audit,
            line_type_audit=line_type_audit,
            section_contour_audit=section_contour_audit,
            release_gate=release_gate,
        )
        if release_gate:
            report["release_geometry_sha256"] = release_geometry_digest(release_doc)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not release_gate:
            raise ValueError(validation_failure_message(report))
        return {
            "debug_dxf": debug_path,
            "release_dxf": release_path,
            "report_json": report_path,
            "dimension_definition_point_audit_json": dimension_audit_path,
            "report": report,
        }

    def build_dxf_document(
        self,
        profile: DualGuideProfile,
        output_mode: str = "release",
        dimension_offsets: Any = None,
    ) -> Any:
        """Build and return an in-memory ezdxf.Document without writing to disk."""
        doc, _ = self._build_dxf_document_with_metadata(
            profile,
            output_mode,
            dimension_offsets=dimension_offsets,
        )
        return doc

    def write_dxf(
        self,
        profile: DualGuideProfile,
        output_path: Path,
        output_mode: str,
        dimension_offsets: Any = None,
    ) -> dict[str, Any]:
        doc, result = self._build_dxf_document_with_metadata(
            profile,
            output_mode,
            dimension_offsets=dimension_offsets,
        )
        doc.saveas(output_path)
        return result

    def _build_dxf_document_with_metadata(
        self,
        profile: DualGuideProfile,
        output_mode: str,
        dimension_offsets: Any = None,
        *,
        raise_on_release_failure: bool = True,
    ) -> tuple[Any, dict[str, Any]]:
        profile = self._with_machine_center_opening(profile)
        if output_mode not in {"debug", "release"}:
            raise ValueError("output_mode must be debug or release.")
        required_profile = self._section_profile_payload(profile)["profile_type"]
        if required_profile not in self.machine.supported_section_profiles:
            raise ValueError(
                f"{self.machine.machine_id} does not support section profile {required_profile}."
            )
        template = self.build_template()
        doc = load_cached_template_writable(
            self.machine.section_template_path,
            strip_acdsdata=output_mode != "release",
        )
        modelspace = doc.modelspace()
        self._prepare_layers(doc, output_mode)
        self._classify_existing_entities(modelspace)

        section_results = []
        protected_section_dimensions: set[Any] = set()
        for section in (template.guide_section_1, template.guide_section_2):
            section_results.append(self._rebuild_section(doc, modelspace, profile, section, output_mode))
            self._update_side_view(modelspace, profile, section)
            protected_section_dimensions.update(
                self._update_section_dimensions(doc, modelspace, profile, section, section_results[-1]["geometry"])
            )
        for section_result in section_results:
            geometry = section_result["geometry"]
            if not _has_bound_slot_width_dimension(modelspace, geometry):
                added_slot = _add_slot_width_dimension(modelspace, profile, geometry)
                if added_slot is not None:
                    protected_section_dimensions.add(added_slot)

        self._update_assembly_side_view(modelspace, profile)
        cavity_projection_audit = self._rebuild_dual_cavity_projection_lines(
            modelspace,
            profile,
        )
        wheel_notch_geometry_audit = self._audit_wheel_notch_geometry(modelspace, profile)
        removed_side_cavity_duplicates = _deduplicate_exact_side_cavity_lines(
            modelspace
        )
        self._update_side_dimensions(doc, modelspace, profile)
        self._bind_fixed_span_dimensions(modelspace)
        self._bind_r80_radius_dimensions(modelspace)
        self._bind_section_radius_dimensions(modelspace)
        if self._uses_down_up_lower_wheel_rule:
            self._add_lower_cavity_notch_opening_dimension(modelspace, profile)
            self._add_guide_length_dimension(modelspace)
        self._handle_product_reference_dimensions(
            doc,
            modelspace,
            profile,
            output_mode,
            protected_dimensions=protected_section_dimensions,
        )
        self._assert_synchronized(section_results, profile)
        cleanup_summary = {}
        if output_mode == "release":
            cleanup_summary = self._remove_unexplained_release_side_dimensions(doc, modelspace)
            _simplify_release_layers(doc)
            self._strip_nonrelease_text_layers(modelspace)
        normalize_dimension_display_precision(doc, modelspace)
        place_center_opening_dimensions_outside(doc)
        resolve_dimension_text_overlaps(doc)
        if dimension_offsets:
            apply_custom_dimension_offsets(doc, dimension_offsets)
        normalize_dimension_display_precision(doc, modelspace)
        wheel_notch_geometry_audit = self._audit_wheel_notch_geometry(modelspace, profile)
        dimension_precision_audit = build_dimension_precision_audit(
            modelspace
        )
        side_view_dimension_audit = _side_view_dimension_audit(
            modelspace,
            self.machine.wheel_radius,
        )
        r80_radius_dimension_audit = _r80_radius_dimension_audit(
            modelspace,
            self.machine.wheel_radius,
        )
        release_side_dimensions_match_report = _release_side_dimensions_match_report(modelspace, side_view_dimension_audit)
        duplicate_entity_audit = build_modelspace_parametric_duplicate_audit(
            modelspace
        )
        outer_relief_arc_audit = []
        for section_result in section_results:
            geometry = section_result["geometry"]
            outer_relief_arc_audit.append(
                build_four_outer_relief_arc_audit(
                    modelspace,
                    geometry.relief_radius,
                    left_x=geometry.left_x,
                    right_x=geometry.right_x,
                    base_y=geometry.base_y,
                    top_y=geometry.top_y,
                )
            )
        main_arc_sweeps_audit = _audit_dual_main_arc_sweeps(
            modelspace,
            profile,
            expected_sections=self.machine.guide_sections,
        )
        dimension_arrow_audit = build_dimension_arrow_audit(doc)
        doc_audit = (
            self.audit_release_document(doc, profile)
            if output_mode == "release"
            else None
        )
        if doc_audit is not None:
            cavity_projection_audit = doc_audit["cavity_projection_audit"]
            cleanup_summary["no_unexplained_1p80_dimension"] = doc_audit[
                "no_unexplained_1p80_dimension"
            ]
        release_checks_passed = (
            all(item["is_bound_to_wheel_crown"] for item in side_view_dimension_audit)
            and bool(r80_radius_dimension_audit)
            and all(item["is_bound_to_wheel_crown"] for item in r80_radius_dimension_audit)
            and all(
                item["matches_pre_grinding_shape"]
                for item in cavity_projection_audit
            )
            and cleanup_summary.get("no_legacy_4p29_dimension", False)
            and cleanup_summary.get("no_unexplained_1p80_dimension", False)
            and release_side_dimensions_match_report
            and self._lower_wheel_release_allowed(profile)
            and self._upper_wheel_release_allowed(profile)
            and wheel_notch_geometry_audit["release_allowed"]
            and duplicate_entity_audit["release_allowed"]
            and dimension_precision_audit["release_allowed"]
            and dimension_arrow_audit["release_allowed"]
            and all(item["release_allowed"] for item in outer_relief_arc_audit)
            and main_arc_sweeps_audit["release_allowed"]
            and (doc_audit is None or doc_audit["release_allowed"])
        )
        if output_mode == "release" and raise_on_release_failure and not release_checks_passed:
            raise ValueError("Wheel side-view dimensions or notch safety checks failed; release not written.")
        payload: dict[str, Any] = {
            "machine_template": _machine_template_payload(template),
            "section_results": section_results,
            "side_view_dimension_audit": side_view_dimension_audit,
            "r80_radius_dimension_audit": r80_radius_dimension_audit,
            "cavity_projection_audit": cavity_projection_audit,
            "wheel_notch_geometry_audit": wheel_notch_geometry_audit,
            "removed_side_cavity_duplicates": removed_side_cavity_duplicates,
            "parametric_duplicate_audit": duplicate_entity_audit,
            "dimension_precision_audit": dimension_precision_audit,
            "dimension_arrow_audit": dimension_arrow_audit,
            "outer_relief_arc_audit": outer_relief_arc_audit,
            "main_arc_sweeps_audit": main_arc_sweeps_audit,
            "release_cleanup": cleanup_summary,
            "release_side_dimensions_match_report": release_side_dimensions_match_report,
            "synchronized": True,
        }
        if doc_audit is not None:
            payload.update(
                {
                    "dxf_audit": doc_audit["dxf_audit"],
                    "release_layers_audit": doc_audit["release_layers_audit"],
                    "formula_text_audit": doc_audit["formula_text_audit"],
                    "old_parametric_geometry_audit": doc_audit[
                        "old_parametric_geometry_audit"
                    ],
                    "section_side_height_audit": doc_audit["section_side_height_audit"],
                    "dual_spec_validation": doc_audit["dual_spec_validation"],
                    "release_hides_unqualified_product_thickness": doc_audit[
                        "release_hides_unqualified_product_thickness"
                    ],
                }
            )
        return doc, payload

    def _with_machine_center_opening(self, profile: DualGuideProfile) -> DualGuideProfile:
        """Apply the machine's historical opening as a cap on the shared ratio."""
        if abs(profile.guide_spec.center_offset - self.machine.section_center_opening) <= 1e-9:
            return profile
        return replace(
            profile,
            guide_spec=replace(profile.guide_spec, center_offset=self.machine.section_center_opening),
        )

    def _prepare_layers(self, doc: Any, output_mode: str) -> None:
        _ensure_layer(doc, "FIXED_TEMPLATE", color=7)
        _ensure_layer(doc, "PARAM_SLOT", color=PARAM_SLOT_COLOR)
        _ensure_layer(doc, SECTION_CENTER_LAYER, color=1, linetype="CENTER")
        _ensure_layer(doc, DIMENSION_LAYER, color=3)
        _ensure_layer(doc, SIDE_TEMPLATE_LAYER, color=7)
        _ensure_layer(doc, SIDE_DERIVED_RELEASE_LAYER, color=3, linetype="Continuous")
        _ensure_layer(doc, SIDE_CAVITY_LAYER, color=3, linetype="DASHED")
        _ensure_layer(doc, SIDE_DEBUG_LAYER, color=3, linetype="DASHED")
        _ensure_layer(doc, SIDE_DIMENSION_LAYER, color=3)
        _ensure_layer(doc, SIDE_CENTER_LAYER, color=1, linetype="CENTER")
        if output_mode == "debug":
            _ensure_layer(doc, DEBUG_CONTROL_LAYER, color=6)
            _ensure_layer(doc, DEBUG_POINTS_LAYER, color=5)
            _ensure_layer(doc, PRODUCT_REFERENCE_LAYER, color=8)
        _ensure_dimension_text_style(doc)

    def _classify_existing_entities(self, modelspace: Any) -> None:
        for entity in modelspace:
            if entity.dxftype() == "DIMENSION":
                entity.dxf.layer = DIMENSION_LAYER
            elif _is_side_centerline(entity):
                entity.dxf.layer = SIDE_CENTER_LAYER
                entity.dxf.color = 256
                entity.dxf.linetype = "BYLAYER"
            elif _is_cross_section_centerline(entity):
                entity.dxf.layer = SECTION_CENTER_LAYER
                entity.dxf.color = 256
                entity.dxf.linetype = "BYLAYER"
            elif _is_side_cavity_line(entity):
                entity.dxf.layer = SIDE_CAVITY_LAYER
                entity.dxf.color = 256
                entity.dxf.linetype = "BYLAYER"
            elif _is_side_derived_line(entity):
                entity.dxf.layer = SIDE_DERIVED_RELEASE_LAYER
                entity.dxf.linetype = "BYLAYER"
            elif _is_side_template_entity(entity):
                entity.dxf.layer = SIDE_TEMPLATE_LAYER
            else:
                entity.dxf.layer = "FIXED_TEMPLATE"

    def _resolved_slot_base_height(self, profile: DualGuideProfile) -> float:
        """Single source of truth for section and side-view slot_base_height."""
        if self._uses_down_up_lower_wheel_rule:
            return float(self.machine.section_slot_base_height)
        fixed_top_gap = self.machine.side_layout.block_fixed_top_gap
        if fixed_top_gap is None:
            raise ValueError(
                f"Machine '{self.machine.machine_id}' requires block_fixed_top_gap."
            )
        return (
            float(profile.guide_spec.outer_height)
            - float(fixed_top_gap)
            - float(profile.guide_spec.guide_thickness)
        )

    def _rebuild_section(
        self,
        doc: Any,
        modelspace: Any,
        profile: DualGuideProfile,
        section: GuideSectionInstance,
        output_mode: str,
    ) -> dict[str, Any]:
        for entity in list(modelspace):
            if self._is_section_param_entity(entity, section.anchor):
                modelspace.delete_entity(entity)
        slot_base_height = self._resolved_slot_base_height(profile)
        slot_base_y = section.anchor.bottom + slot_base_height
        section_anchor = TemplateAnchor(
            left=section.anchor.left,
            right=section.anchor.right,
            bottom=section.anchor.bottom,
            top=section.anchor.top,
            slot_center_x=section.anchor.slot_center_x,
            slot_base_height=slot_base_height,
        )
        profile_for_section = (
            replace(
                profile,
                guide_spec=replace(
                    profile.guide_spec,
                    slot_base_height=slot_base_height,
                ),
            )
            if abs(profile.guide_spec.slot_base_height - slot_base_height) > 1e-9
            else profile
        )
        if isinstance(profile_for_section, TileSection) and profile_for_section.process_type == "block_to_tile":
            geometry = _add_block_to_tile_flat_arc_slot_entities(
                modelspace,
                profile_for_section,
                section_anchor,
            )
        elif isinstance(profile_for_section, TileSection) and profile_for_section.process_type == "block_to_bread":
            geometry = _add_down_up_bread_slot_entities(
                modelspace,
                profile_for_section,
                section_anchor,
            )
        elif isinstance(profile_for_section, TileSection):
            geometry = _add_param_slot_entities(
                modelspace,
                profile_for_section,
                anchor=section_anchor,
            )
        else:
            geometry = _add_block_slot_entities(
                modelspace,
                profile_for_section,
                section_anchor,
                slot_base_y,
            )
        _rebuild_section_top_boundary(modelspace, geometry)
        if output_mode == "debug":
            _add_debug_entities(modelspace, geometry)
        return {
            "section_id": section.section_id,
            "slot_width": round(geometry.slot_width, 6),
            "guide_thickness": round(geometry.guide_thickness, 6),
            "slot_depth": round(geometry.slot_base_height, 6),
            "relief": profile.guide_spec.relief.relief_size,
            "section_profile": self._section_profile_payload(profile),
            "geometry": geometry,
        }

    @property
    def _uses_down_up_lower_wheel_rule(self) -> bool:
        return self.machine.machine_id == "triple_double_down_up_up"

    def _is_section_param_entity(self, entity: Any, anchor: TemplateAnchor) -> bool:
        if self._uses_down_up_lower_wheel_rule and entity.dxftype() == "ARC":
            center = entity.dxf.center
            return (
                anchor.left - 2.0 <= center.x <= anchor.right + 2.0
                and anchor.bottom - 50.0 <= center.y <= anchor.top + 20.0
                and float(entity.dxf.radius) < 50.0
            )
        return _is_block_template_param_entity(entity, anchor)

    def _update_section_dimensions(
        self,
        doc: Any,
        modelspace: Any,
        profile: DualGuideProfile,
        section: GuideSectionInstance,
        geometry: Any,
    ) -> set[Any]:
        dimensions = [
            entity
            for entity in modelspace.query("DIMENSION")
            if _dimension_near_cross_section(entity, section.anchor)
        ]
        slot_width_dim = _find_dual_block_slot_width_dimension(dimensions, geometry)
        thickness_dim = _find_block_thickness_dimension(dimensions, geometry)
        if thickness_dim is None:
            thickness_dim = _find_dual_guide_thickness_dimension(dimensions)
        slot_base_excluded = {
            dim for dim in (slot_width_dim, thickness_dim) if dim is not None
        }
        slot_base_dim = _find_dual_slot_base_dimension(
            dimensions,
            geometry,
            excluded=slot_base_excluded,
        )
        opening_dim = _find_dual_opening_dimension(
            dimensions,
            geometry,
            excluded={
                dim
                for dim in (slot_width_dim, thickness_dim, slot_base_dim)
                if dim is not None
            },
        )
        relief_size_dim = _find_dimension_by_text(dimensions, "4-<>")
        relief_radius_dim = _find_dimension_by_text(dimensions, "2-<>")
        radius_dim = next(
            (
                dimension
                for dimension in dimensions
                if self._is_stale_cross_section_radius_dimension(dimension)
            ),
            None,
        )
        stale_radius_dimensions = (
            []
            if isinstance(profile, TileSection)
            else [
                dimension
                for dimension in dimensions
                if self._is_stale_cross_section_radius_dimension(dimension)
            ]
        )
        selected_dimensions = {
            dimension
            for dimension in (
                slot_width_dim,
                thickness_dim,
                slot_base_dim,
                opening_dim,
                relief_size_dim,
                relief_radius_dim,
                radius_dim if isinstance(profile, TileSection) else None,
            )
            if dimension is not None
        }
        stale_product_dimensions = [
            dimension
            for dimension in dimensions
            if dimension not in selected_dimensions
            and (
                self._is_stale_down_up_cross_section_dimension(dimension)
                or _is_unselected_small_process_dimension(
                    dimension,
                    profile,
                )
            )
        ]
        protected: set[Any] = set()
        if slot_width_dim is not None:
            slot_mid_y = (geometry.base_y + geometry.top_y) / 2.0
            defpoint_y_override = (
                geometry.outer_bottom - 4.5
                if float(slot_width_dim.dxf.defpoint.y) > geometry.outer_bottom - 1.0
                else None
            )
            _update_block_slot_width_dimension(
                doc,
                slot_width_dim,
                profile.guide_spec.slot_width_dimension_text,
                geometry,
                y_override=slot_mid_y,
                defpoint_y_override=defpoint_y_override,
            )
        else:
            slot_width_dim = _add_slot_width_dimension(
                modelspace,
                profile,
                geometry,
            )
        if slot_width_dim is not None:
            set_dimension_role(slot_width_dim, SECTION_SLOT_WIDTH)
            protected.add(slot_width_dim)
        if thickness_dim is not None:
            point_1, point_2 = _guide_thickness_geometry_points(profile, geometry)
            _update_block_thickness_dimension(
                doc,
                thickness_dim,
                format_dimension(profile.guide_spec.guide_thickness),
                geometry,
                point_1=point_1,
                point_2=point_2,
            )
        else:
            thickness_dim = _add_guide_thickness_dimension(
                modelspace,
                profile,
                geometry,
            )
        if thickness_dim is not None:
            set_dimension_role(thickness_dim, SECTION_GUIDE_THICKNESS)
            protected.add(thickness_dim)
        if slot_base_dim is not None and slot_base_dim not in protected:
            _clear_dimension_block_texts(doc, slot_base_dim)
            modelspace.delete_entity(slot_base_dim)
        if relief_size_dim is not None:
            _bind_relief_dimension(
                doc,
                relief_size_dim,
                geometry,
            )
            set_dimension_role(relief_size_dim, SECTION_RELIEF_RADIUS)
            protected.add(relief_size_dim)
        if relief_radius_dim is not None:
            _clear_dimension_block_texts(doc, relief_radius_dim)
            modelspace.delete_entity(relief_radius_dim)
        if isinstance(profile, TileSection):
            required_upper_flags = (
                (profile.arc_side == "upper",)
                if profile.process_type in {"block_to_tile", "block_to_bread"}
                else (False, True)
            )
            is_dual_r_form = len(required_upper_flags) >= 2
            for idx, is_upper in enumerate(required_upper_flags):
                prefer_side = "left" if (is_dual_r_form and is_upper) else "right"
                if idx == 0 and radius_dim is not None:
                    _update_dual_section_r_form_dimension(
                        doc,
                        modelspace,
                        radius_dim,
                        profile.forming_spec.R_form,
                        geometry,
                        upper_arc=is_upper,
                        prefer_side=prefer_side,
                        keep_side_of_center=is_dual_r_form,
                    )
                    protected.add(radius_dim)
                else:
                    added_r = _add_dual_section_r_form_dimension(
                        doc,
                        modelspace,
                        profile.forming_spec.R_form,
                        geometry,
                        upper_arc=is_upper,
                        prefer_side=prefer_side,
                        keep_side_of_center=is_dual_r_form,
                    )
                    if added_r is not None:
                        protected.add(added_r)
        if opening_dim is not None:
            _update_down_up_flat_arc_opening_dimension(
                doc,
                opening_dim,
                geometry,
            )
            protected.add(opening_dim)
        else:
            added_opening = _add_center_opening_dimension(
                modelspace,
                geometry,
            )
            if added_opening is not None:
                protected.add(added_opening)
        for dimension in [*stale_radius_dimensions, *stale_product_dimensions]:
            if not hasattr(dimension, "dxf") or dimension in protected:
                continue
            _clear_dimension_block_texts(doc, dimension)
            modelspace.delete_entity(dimension)
        return protected

    def _is_stale_cross_section_radius_dimension(self, dimension: Any) -> bool:
        if not self._uses_down_up_lower_wheel_rule:
            return False
        if not (dimension.dxf.hasattr("defpoint") and dimension.dxf.hasattr("defpoint4")):
            return False
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            return False
        return 5.0 < measurement < 50.0

    def _is_stale_down_up_cross_section_dimension(self, dimension: Any) -> bool:
        if not self._uses_down_up_lower_wheel_rule:
            return False
        text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
        if text:
            return False
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            return False
        return 2.0 <= measurement <= 3.0

    def _update_side_view(self, modelspace: Any, profile: DualGuideProfile, section: GuideSectionInstance) -> None:
        if self._uses_down_up_lower_wheel_rule:
            self._update_down_up_side_view(
                modelspace,
                profile,
                section.side_bounds,
                section.side_centerline_x_values,
                section.wheel_positions,
            )
            return
        derived = self._side_derived(profile, section)
        x_min, x_max, bottom_y, top_y = section.side_bounds
        self._update_side_lines(modelspace, x_min, x_max, bottom_y, top_y, derived)
        self._update_side_r80_arcs(
            modelspace,
            section.side_centerline_x_values,
            top_y,
            derived["side_clearance_height"],
            profile,
        )

    def _update_assembly_side_view(self, modelspace: Any, profile: DualGuideProfile) -> None:
        template = self.build_template()
        if self._uses_down_up_lower_wheel_rule:
            self._update_down_up_side_view(
                modelspace,
                profile,
                template.assembly_side_bounds,
                template.assembly_side_centerline_x_values,
                self.machine.wheel_positions,
            )
            return
        derived = self._side_derived(profile, self.build_template().guide_section_1)
        x_min, x_max, bottom_y, top_y = template.assembly_side_bounds
        self._update_side_lines(modelspace, x_min, x_max, bottom_y, top_y, derived)
        self._update_side_r80_arcs(
            modelspace,
            template.assembly_side_centerline_x_values,
            top_y,
            derived["side_clearance_height"],
            profile,
        )

    def _rebuild_dual_cavity_projection_lines(
        self,
        modelspace: Any,
        profile: DualGuideProfile,
    ) -> list[dict[str, Any]]:
        projection = derive_cavity_projection_profile(
            profile,
            profile.guide_spec.guide_thickness,
        )
        template = self.build_template()
        slot_base_height = self._resolved_slot_base_height(profile)
        views = (
            (
                template.guide_section_1.side_bounds,
                template.guide_section_1.side_centerline_x_values,
                template.guide_section_1.wheel_positions,
            ),
            (
                template.guide_section_2.side_bounds,
                template.guide_section_2.side_centerline_x_values,
                template.guide_section_2.wheel_positions,
            ),
            (
                template.assembly_side_bounds,
                template.assembly_side_centerline_x_values,
                self.machine.wheel_positions,
            ),
        )
        for bounds, _center_x_values, _wheel_positions in views:
            x_min, x_max, bottom_y, _top_y = bounds
            base_y = bottom_y + slot_base_height
            _delete_side_cavity_lines_in_bounds(
                modelspace,
                bounds,
            )
            wheel_arcs = [
                arc
                for arc in modelspace.query("ARC")
                if arc.dxf.layer == SIDE_TEMPLATE_LAYER
                and abs(
                    float(arc.dxf.radius) - self.machine.wheel_radius
                )
                <= 0.001
                and x_min - 0.01
                <= float(arc.dxf.center.x)
                <= x_max + 0.01
            ]
            for offset, _role in zip(
                projection.offsets,
                projection.surface_roles,
            ):
                projected_y = base_y + offset
                gaps = [
                    gap
                    for arc in wheel_arcs
                    if (gap := horizontal_arc_gap(arc, projected_y))
                    is not None
                ]
                for start_x, end_x in _subtract_horizontal_gaps(
                    x_min,
                    x_max,
                    gaps,
                ):
                    modelspace.add_line(
                        (start_x, projected_y),
                        (end_x, projected_y),
                        dxfattribs={
                            "layer": SIDE_CAVITY_LAYER,
                            "color": 256,
                            "linetype": "BYLAYER",
                        },
                    )
        return self._audit_dual_cavity_projection(modelspace, profile)

    def _audit_dual_cavity_projection(
        self,
        modelspace: Any,
        profile: DualGuideProfile,
    ) -> list[dict[str, Any]]:
        """Audit actual SIDE_CAVITY lines in every view without pre-filtering by expected_y."""
        projection = derive_cavity_projection_profile(
            profile,
            profile.guide_spec.guide_thickness,
        )
        template = self.build_template()
        slot_base_height = self._resolved_slot_base_height(profile)
        views = (
            template.guide_section_1.side_bounds,
            template.guide_section_2.side_bounds,
            template.assembly_side_bounds,
        )
        audit = []
        for bounds in views:
            x_min, x_max, bottom_y, top_y = bounds
            base_y = bottom_y + slot_base_height
            expected_levels = sorted(
                round(base_y + offset, 6) for offset in projection.offsets
            )
            raw_observed = sorted(
                float(entity.dxf.start.y)
                for entity in modelspace.query("LINE")
                if entity.dxf.layer == SIDE_CAVITY_LAYER
                and abs(float(entity.dxf.start.y) - float(entity.dxf.end.y)) <= 0.001
                and x_min - 0.001
                <= (float(entity.dxf.start.x) + float(entity.dxf.end.x)) / 2.0
                <= x_max + 0.001
                and bottom_y - 2.0 <= float(entity.dxf.start.y) <= top_y + 10.0
            )
            observed_levels: list[float] = []
            for y_val in raw_observed:
                if not observed_levels or abs(y_val - observed_levels[-1]) > 1e-4:
                    observed_levels.append(round(y_val, 6))
            matches = len(observed_levels) == len(expected_levels) and all(
                abs(obs - exp) <= 0.001
                for obs, exp in zip(observed_levels, expected_levels)
            )
            audit.append(
                {
                    "bounds": [round(value, 3) for value in bounds],
                    "pre_grinding_shape": projection.pre_grinding_shape,
                    "expected_line_count": projection.line_count,
                    "line_levels": expected_levels,
                    "observed_line_levels": observed_levels,
                    "matches_pre_grinding_shape": matches,
                    "surface_roles": list(projection.surface_roles),
                }
            )
        return audit

    def _audit_section_side_height_consistency(
        self,
        modelspace: Any,
        profile: DualGuideProfile,
    ) -> dict[str, Any]:
        """Cross-check PARAM_SLOT vertical cavity heights against SIDE_CAVITY projections."""
        template = self.build_template()
        relief_radius = profile.guide_spec.relief.relief_size / 2.0
        section_heights: dict[str, dict[str, float] | None] = {}
        for section in (template.guide_section_1, template.guide_section_2):
            anchor = section.anchor
            relief_arcs = [
                arc
                for arc in modelspace.query('ARC[layer=="PARAM_SLOT"]')
                if abs(float(arc.dxf.radius) - relief_radius) <= 0.001
                and anchor.left - 1.0 <= float(arc.dxf.center.x) <= anchor.right + 1.0
                and anchor.bottom - 1.0 <= float(arc.dxf.center.y) <= anchor.top + 1.0
            ]
            if len(relief_arcs) < 4:
                section_heights[section.section_id] = None
                continue
            min_x = min(float(arc.dxf.center.x) for arc in relief_arcs)
            max_x = max(float(arc.dxf.center.x) for arc in relief_arcs)
            side_arcs = [
                arc
                for arc in relief_arcs
                if abs(float(arc.dxf.center.x) - min_x) <= 0.001
                or abs(float(arc.dxf.center.x) - max_x) <= 0.001
            ]
            if len(side_arcs) < 4:
                section_heights[section.section_id] = None
                continue
            base_rel = min(float(arc.dxf.center.y) for arc in side_arcs) - anchor.bottom
            top_rel = max(float(arc.dxf.center.y) for arc in side_arcs) - anchor.bottom
            section_heights[section.section_id] = {
                "base_rel": round(base_rel, 6),
                "top_edge_rel": round(top_rel, 6),
            }

        projection = derive_cavity_projection_profile(
            profile,
            profile.guide_spec.guide_thickness,
        )
        side_views_spec = (
            ("section_1", template.guide_section_1.side_bounds, "section_1"),
            ("section_2", template.guide_section_2.side_bounds, "section_2"),
            ("assembly", template.assembly_side_bounds, "section_1"),
        )
        view_checks: list[dict[str, Any]] = []
        all_ok = all(value is not None for value in section_heights.values())
        if all_ok:
            s1 = section_heights["section_1"]
            s2 = section_heights["section_2"]
            assert s1 is not None and s2 is not None
            if (
                abs(s1["base_rel"] - s2["base_rel"]) > 0.001
                or abs(s1["top_edge_rel"] - s2["top_edge_rel"]) > 0.001
            ):
                all_ok = False
        for view_id, bounds, ref_section_id in side_views_spec:
            x_min, x_max, bottom_y, top_y = bounds
            raw_ys = sorted(
                float(entity.dxf.start.y)
                for entity in modelspace.query("LINE")
                if entity.dxf.layer == SIDE_CAVITY_LAYER
                and abs(float(entity.dxf.start.y) - float(entity.dxf.end.y)) <= 0.001
                and x_min - 0.001
                <= (float(entity.dxf.start.x) + float(entity.dxf.end.x)) / 2.0
                <= x_max + 0.001
                and bottom_y - 2.0 <= float(entity.dxf.start.y) <= top_y + 10.0
            )
            ys: list[float] = []
            for y_val in raw_ys:
                if not ys or abs(y_val - ys[-1]) > 1e-4:
                    ys.append(y_val)
            ref = section_heights.get(ref_section_id)
            if ref is None or len(ys) != projection.line_count:
                view_ok = False
                side_base_rel = None
                side_top_edge_rel = None
            else:
                if projection.pre_grinding_shape == "tile":
                    sorted_offsets = sorted(projection.offsets)
                    top_edge_idx = min(
                        range(len(sorted_offsets)),
                        key=lambda idx: abs(
                            sorted_offsets[idx] - profile.guide_spec.guide_thickness
                        ),
                    )
                    side_base_rel = round(ys[0] - bottom_y, 6)
                    side_top_edge_rel = round(ys[top_edge_idx] - bottom_y, 6)
                    expected_upper_crown = round(
                        ref["base_rel"] + max(projection.offsets), 6
                    )
                    upper_crown_ok = (
                        abs((ys[-1] - bottom_y) - expected_upper_crown) <= 0.001
                    )
                elif (
                    projection.pre_grinding_shape == "bread"
                    and getattr(profile, "arc_side", None) == "lower"
                ):
                    side_base_rel = round(ys[1] - bottom_y, 6)
                    side_top_edge_rel = round(ys[2] - bottom_y, 6)
                    upper_crown_ok = True
                elif (
                    projection.pre_grinding_shape == "bread"
                    and getattr(profile, "arc_side", None) == "upper"
                ):
                    side_base_rel = round(ys[0] - bottom_y, 6)
                    side_top_edge_rel = round(ys[1] - bottom_y, 6)
                    upper_crown_ok = True
                else:
                    side_base_rel = round(ys[0] - bottom_y, 6)
                    side_top_edge_rel = round(ys[-1] - bottom_y, 6)
                    upper_crown_ok = True
                view_ok = (
                    upper_crown_ok
                    and abs(side_base_rel - ref["base_rel"]) <= 0.001
                    and abs(side_top_edge_rel - ref["top_edge_rel"]) <= 0.001
                )
            if not view_ok:
                all_ok = False
            view_checks.append(
                {
                    "view": view_id,
                    "section_base_rel": None if ref is None else ref["base_rel"],
                    "section_top_edge_rel": None if ref is None else ref["top_edge_rel"],
                    "side_base_rel": side_base_rel,
                    "side_top_edge_rel": side_top_edge_rel,
                    "ok": view_ok,
                }
            )
        return {
            "sections": section_heights,
            "views": view_checks,
            "release_allowed": all_ok,
        }

    def audit_release_document(
        self,
        doc: Any,
        profile: DualGuideProfile,
        *,
        input_rule: dict[str, Any] | None = None,
        dimension_audit: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run shared DXF/layer/formula/residue/projection/height/dual-spec audits."""
        modelspace = doc.modelspace()
        template = self.build_template()
        auditor = doc.audit()
        dxf_audit = {
            "error_count": len(auditor.errors),
            "release_allowed": len(auditor.errors) == 0,
        }
        layers = sorted({entity.dxf.layer for entity in modelspace})
        debug_layers = [
            layer
            for layer in layers
            if "DEBUG" in layer
            or layer in {"REFERENCE_PROFILE", PRODUCT_REFERENCE_LAYER, SIDE_DEBUG_LAYER}
        ]
        unexpected_layers = [
            layer for layer in layers if layer not in DUAL_RELEASE_ALLOWED_LAYERS
        ]
        release_layers_audit = {
            "layers": layers,
            "debug_layers": debug_layers,
            "unexpected_layers": unexpected_layers,
            "allowed_layers": sorted(DUAL_RELEASE_ALLOWED_LAYERS),
            "release_allowed": not debug_layers and not unexpected_layers,
        }
        formula_texts: list[str] = []
        for entity in modelspace:
            text = (
                entity.dxf.text
                if entity.dxftype() == "TEXT"
                else (entity.text if entity.dxftype() == "MTEXT" else "")
            )
            if text and any(needle in text for needle in FORMULA_TEXT_NEEDLES):
                formula_texts.append(text)
        formula_text_audit = {
            "formula_texts": formula_texts,
            "release_allowed": not formula_texts,
        }
        residues: list[dict[str, Any]] = []
        for section in (template.guide_section_1, template.guide_section_2):
            a = section.anchor
            for entity in modelspace:
                if entity.dxf.layer != "FIXED_TEMPLATE":
                    continue
                if entity.dxftype() == "ARC":
                    c = entity.dxf.center
                    sp = entity.start_point
                    ep = entity.end_point
                    in_area = (
                        a.left - 2.0 <= float(c.x) <= a.right + 2.0
                        and a.bottom - 50.0 <= float(c.y) <= a.top + 20.0
                    ) or any(
                        a.left - 1.0 <= float(pt.x) <= a.right + 1.0
                        and a.bottom - 1.0 <= float(pt.y) <= a.top + 1.0
                        for pt in (sp, ep)
                    )
                    if in_area:
                        residues.append(
                            {
                                "section_id": section.section_id,
                                "type": "ARC",
                                "handle": str(entity.dxf.handle),
                                "radius": round(float(entity.dxf.radius), 6),
                                "center": [round(float(c.x), 3), round(float(c.y), 3)],
                            }
                        )
                elif entity.dxftype() == "LINE":
                    s = entity.dxf.start
                    e = entity.dxf.end
                    inside = (
                        a.left - 0.001 <= float(s.x) <= a.right + 0.001
                        and a.left - 0.001 <= float(e.x) <= a.right + 0.001
                        and a.bottom - 0.001 <= float(s.y) <= a.top + 0.5
                        and a.bottom - 0.001 <= float(e.y) <= a.top + 0.5
                    )
                    if not inside:
                        continue
                    is_outer_h = abs(float(s.y) - float(e.y)) <= 0.001 and (
                        abs(float(s.y) - a.bottom) <= 0.001
                        or abs(float(s.y) - a.top) <= 0.001
                    )
                    is_outer_v = abs(float(s.x) - float(e.x)) <= 0.001 and (
                        abs(float(s.x) - a.left) <= 0.001
                        or abs(float(s.x) - a.right) <= 0.001
                    )
                    if not (is_outer_h or is_outer_v):
                        residues.append(
                            {
                                "section_id": section.section_id,
                                "type": "LINE",
                                "handle": str(entity.dxf.handle),
                                "start": [round(float(s.x), 3), round(float(s.y), 3)],
                                "end": [round(float(e.x), 3), round(float(e.y), 3)],
                            }
                        )
        old_parametric_geometry_audit = {
            "residue_count": len(residues),
            "residues": residues[:20],
            "release_allowed": not residues,
        }
        cavity_projection_audit = self._audit_dual_cavity_projection(
            modelspace, profile
        )
        cavity_projection_ok = bool(cavity_projection_audit) and all(
            item["matches_pre_grinding_shape"] for item in cavity_projection_audit
        )
        section_side_height_audit = self._audit_section_side_height_consistency(
            modelspace, profile
        )
        dual_spec_validation = _dual_spec_validation_payload(profile, input_rule)

        product_thickness = self._process_thickness(profile)
        has_unqualified_product_thickness = any(
            entity.dxf.layer == PRODUCT_REFERENCE_LAYER for entity in modelspace
        )
        if not has_unqualified_product_thickness:
            for dim in modelspace.query("DIMENSION"):
                if get_dimension_role(dim) is not None:
                    continue
                if not _dimension_is_in_dual_cross_section(dim):
                    continue
                text = dim.dxf.text if dim.dxf.hasattr("text") else ""
                block_texts = _dimension_block_texts(doc, dim)
                if any("产品厚度" in t or "参考" in t for t in [text, *block_texts]):
                    has_unqualified_product_thickness = True
                    break
                try:
                    meas = float(dim.get_measurement())
                except Exception:
                    continue
                if abs(meas - product_thickness) <= 0.001 and (
                    _text_matches_number(text, product_thickness)
                    or any(
                        _text_matches_number(t, product_thickness)
                        for t in block_texts
                    )
                ):
                    has_unqualified_product_thickness = True
                    break
        release_hides_unqualified_product_thickness = (
            not has_unqualified_product_thickness
        )

        no_unexplained_1p80 = True
        if dimension_audit is not None:
            for entry in dimension_audit.get("dimensions", []) or []:
                display = str(entry.get("display_text") or "").strip()
                if display == "1.80" and (
                    not entry.get("bound_to_geometry", False)
                    or entry.get("dimension_role") == "other_release_dimension"
                ):
                    no_unexplained_1p80 = False
                    break
        else:
            side_audit = _side_view_dimension_audit(
                modelspace, self.machine.wheel_radius
            )
            bound_crown_dims = {
                _dimension_bound_to_crown(
                    modelspace,
                    (
                        item["expected_wheel_crown_point"][0],
                        item["expected_wheel_crown_point"][1],
                    ),
                )
                for item in side_audit
                if item.get("is_bound_to_wheel_crown")
            }
            for dim in modelspace.query("DIMENSION"):
                text = dim.dxf.text if dim.dxf.hasattr("text") else ""
                block_texts = _dimension_block_texts(doc, dim)
                if text == "1.80" or "1.80" in block_texts:
                    if (
                        get_dimension_role(dim) is None
                        and dim not in bound_crown_dims
                    ):
                        no_unexplained_1p80 = False
                        break

        release_allowed = (
            dxf_audit["release_allowed"]
            and release_layers_audit["release_allowed"]
            and formula_text_audit["release_allowed"]
            and old_parametric_geometry_audit["release_allowed"]
            and cavity_projection_ok
            and section_side_height_audit["release_allowed"]
            and bool(dual_spec_validation["all_pass"])
            and release_hides_unqualified_product_thickness
            and no_unexplained_1p80
        )
        return {
            "dxf_audit": dxf_audit,
            "release_layers_audit": release_layers_audit,
            "formula_text_audit": formula_text_audit,
            "old_parametric_geometry_audit": old_parametric_geometry_audit,
            "cavity_projection_audit": cavity_projection_audit,
            "section_side_height_audit": section_side_height_audit,
            "dual_spec_validation": dual_spec_validation,
            "release_hides_unqualified_product_thickness": release_hides_unqualified_product_thickness,
            "no_unexplained_1p80_dimension": no_unexplained_1p80,
            "release_allowed": release_allowed,
        }

    def _update_down_up_side_view(
        self,
        modelspace: Any,
        profile: DualGuideProfile,
        bounds: tuple[float, float, float, float],
        center_x_values: tuple[float, ...],
        wheel_positions: tuple[str, ...],
    ) -> None:
        x_min, x_max, bottom_y, top_y = bounds
        slot_base_height = self._resolved_slot_base_height(profile)
        base_y = bottom_y + slot_base_height
        projection = derive_cavity_projection_profile(
            profile, profile.guide_spec.guide_thickness,
        )
        upper_cavity_y = base_y + max(projection.offsets)
        slot_top_y = upper_cavity_y
        old_internal_ys = _horizontal_internal_y_values(modelspace, x_min, x_max, bottom_y, top_y)
        old_base_y = _nearest_value(old_internal_ys, bottom_y + slot_base_height)
        old_top_y = _nearest_value(old_internal_ys, bottom_y + slot_base_height + 2.4)
        lower_centers = tuple(
            center_x for center_x, position in zip(center_x_values, wheel_positions) if position == "下"
        )
        lower_opening = self._lower_wheel_safety_payload(profile)["lower_cavity_notch_opening"]

        for entity in modelspace.query("LINE"):
            if abs(float(entity.dxf.start.y) - float(entity.dxf.end.y)) > 0.001:
                continue
            y = float(entity.dxf.start.y)
            cx = (float(entity.dxf.start.x) + float(entity.dxf.end.x)) / 2.0
            if not (x_min - 0.001 <= cx <= x_max + 0.001):
                continue
            if old_base_y is not None and abs(y - old_base_y) <= 0.8:
                entity.dxf.start = (entity.dxf.start.x, base_y, entity.dxf.start.z)
                entity.dxf.end = (entity.dxf.end.x, base_y, entity.dxf.end.z)
                entity.dxf.layer = SIDE_CAVITY_LAYER
                entity.dxf.color = 256
                entity.dxf.linetype = "BYLAYER"
                for center_x in lower_centers:
                    _split_lower_cavity_line(entity, center_x, lower_opening)
            elif old_top_y is not None and abs(y - old_top_y) <= 0.8:
                entity.dxf.start = (entity.dxf.start.x, slot_top_y, entity.dxf.start.z)
                entity.dxf.end = (entity.dxf.end.x, slot_top_y, entity.dxf.end.z)
                entity.dxf.layer = SIDE_CAVITY_LAYER
                entity.dxf.color = 256
                entity.dxf.linetype = "BYLAYER"
            elif abs(y - bottom_y) <= 0.001:
                for center_x in lower_centers:
                    _replace_lower_surface_connector(
                        entity,
                        center_x,
                        bottom_y,
                        self._lower_wheel_center_y(profile, bottom_y),
                        self.machine.wheel_radius,
                    )

        for center_x, position in zip(center_x_values, wheel_positions):
            if position == "下":
                self._update_lower_r80_arc(modelspace, center_x, bottom_y, profile)
        upper_centers = tuple(
            center_x for center_x, position in zip(center_x_values, wheel_positions) if position == "上"
        )
        self._update_side_r80_arcs(
            modelspace, upper_centers, top_y, top_y - upper_cavity_y, profile,
        )

    def _lower_wheel_opening(self, profile: DualGuideProfile) -> float:
        radius = self.machine.wheel_radius
        natural_depth = self._process_thickness(profile) * WHEEL_CUT_IN_RATIO
        natural_opening = 2.0 * sqrt(max(0.0, radius * radius - (radius - natural_depth) ** 2))
        opening_limit = max(self._process_length(profile) - 0.2, 0.1)
        return min(natural_opening, opening_limit)

    def _audit_wheel_notch_geometry(self, modelspace: Any, profile: DualGuideProfile) -> dict[str, Any]:
        """Measure every wheel at its assigned station and actual cavity datum."""
        template = self.build_template()
        views = (
            ("section_1", template.guide_section_1.side_bounds, template.guide_section_1.side_centerline_x_values, template.guide_section_1.wheel_positions),
            ("section_2", template.guide_section_2.side_bounds, template.guide_section_2.side_centerline_x_values, template.guide_section_2.wheel_positions),
            ("assembly", template.assembly_side_bounds, template.assembly_side_centerline_x_values, self.machine.wheel_positions),
        )
        projection = derive_cavity_projection_profile(profile, profile.guide_spec.guide_thickness)
        slot_base_height = self._resolved_slot_base_height(profile)
        entries = []
        for view_id, bounds, centers, positions in views:
            _, _, bottom_y, top_y = bounds
            base_y = bottom_y + slot_base_height
            for station, (center_x, position) in enumerate(zip(centers, positions), start=1):
                upper = position == "上"
                safety = self._upper_wheel_safety_payload(profile) if upper else self._lower_wheel_safety_payload(profile)
                # The up/up/up template locates its upper datum at fixed_top_gap.
                if upper:
                    offset = max(projection.offsets)
                else:
                    offset = min(projection.offsets)
                datum_y = base_y + offset
                arcs = [
                    arc for arc in modelspace.query('ARC[layer=="SIDE_TEMPLATE"]')
                    if abs(float(arc.dxf.center.x) - center_x) <= 0.001
                    and (float(arc.dxf.center.y) > top_y if upper else float(arc.dxf.center.y) < bottom_y)
                ]
                arc = (
                    min(
                        arcs,
                        key=lambda item: (
                            abs(
                                (
                                    float(item.dxf.center.y)
                                    + (-float(item.dxf.radius) if upper else float(item.dxf.radius))
                                )
                                - datum_y
                            ),
                            max(
                                abs(float(item.start_point.y) - (top_y if upper else bottom_y)),
                                abs(float(item.end_point.y) - (top_y if upper else bottom_y)),
                            ),
                        ),
                    )
                    if arcs
                    else None
                )
                measured_depth = measured_opening = None
                endpoints_connected = False
                if arc is not None:
                    radius = float(arc.dxf.radius)
                    crown_y = float(arc.dxf.center.y) + (-radius if upper else radius)
                    measured_depth = datum_y - crown_y if upper else crown_y - datum_y
                    gap = horizontal_arc_gap(arc, datum_y)
                    measured_opening = None if gap is None else gap[1] - gap[0]
                    endpoints_connected = all(
                        any(
                            endpoint.distance(point) <= 0.001
                            for line in modelspace.query('LINE[layer=="SIDE_TEMPLATE"]')
                            for point in (line.dxf.start, line.dxf.end)
                        )
                        for endpoint in (arc.start_point, arc.end_point)
                    )
                projection_audit = audit_wheel_projection_openings(
                    arc, tuple(base_y + value for value in projection.offsets), safety["opening_limit"],
                )
                allowed = (
                    projection_audit["release_allowed"]
                    and arc is not None
                    and abs(float(arc.dxf.radius) - self.machine.wheel_radius) <= 0.001
                    and measured_depth is not None
                    and abs(measured_depth - safety["effective_cut_in_depth"]) <= 0.001
                    and measured_opening is not None
                    and abs(measured_opening - safety["cavity_notch_opening"]) <= 0.001
                    and measured_opening <= safety["opening_limit"] + 0.001
                    and endpoints_connected
                )
                entries.append({
                    "view": view_id,
                    "station": station,
                    "wheel_position": position,
                    "center_x": center_x,
                    "cavity_datum_y": datum_y,
                    "expected_cut_in_depth": safety["effective_cut_in_depth"],
                    "measured_cut_in_depth": measured_depth,
                    "expected_opening": safety["cavity_notch_opening"],
                    "measured_opening": measured_opening,
                    "opening_limit": safety["opening_limit"],
                    "projection_opening_audit": projection_audit,
                    "outer_endpoints_connected": endpoints_connected,
                    "release_allowed": allowed,
                })
        return {
            "wheels": entries,
            "release_allowed": bool(entries) and all(item["release_allowed"] for item in entries),
        }

    def _lower_wheel_safety_payload(self, profile: DualGuideProfile) -> dict[str, Any]:
        return self._wheel_notch_safety_payload(profile, wheel_side="lower")

    def _upper_wheel_safety_payload(self, profile: DualGuideProfile) -> dict[str, Any]:
        return self._wheel_notch_safety_payload(profile, wheel_side="upper")

    def _wheel_notch_safety_payload(
        self,
        profile: DualGuideProfile,
        *,
        wheel_side: str,
    ) -> dict[str, Any]:
        radius = self.machine.wheel_radius
        product_length = self._process_length(profile)
        natural_cut_in_depth = self._process_thickness(profile) * WHEEL_CUT_IN_RATIO
        natural_opening = 2.0 * sqrt(
            max(0.0, radius * radius - (radius - natural_cut_in_depth) ** 2)
        )
        opening_limit = wheel_notch_opening_limit(product_length)
        cavity_notch_opening = min(natural_opening, opening_limit)
        half_opening = cavity_notch_opening / 2.0
        effective_cut_in_depth = radius - sqrt(max(0.0, radius * radius - half_opening * half_opening))
        payload = {
            "product_length": product_length,
            "natural_cut_in_formula": (
                "preform_thickness_mid * 0.6"
                if isinstance(profile, TileSection)
                else "thickness * 0.6"
            ),
            "natural_cut_in_depth": round(natural_cut_in_depth, 6),
            "natural_opening": round(natural_opening, 6),
            "opening_limit_formula": "product_length * 0.6",
            "opening_limit": round(opening_limit, 6),
            "cavity_notch_opening": round(cavity_notch_opening, 6),
            "effective_cut_in_depth": round(effective_cut_in_depth, 6),
            "cavity_notch_opening_less_than_product_length": cavity_notch_opening < product_length,
            "cavity_notch_opening_within_limit": cavity_notch_opening <= opening_limit,
        }
        if wheel_side == "lower":
            lower_wheel_center_y = (
                self.machine.side_layout.lower_y
                + self._resolved_slot_base_height(profile)
                + effective_cut_in_depth
                - radius
            )
            payload.update(
                {
                    "lower_cavity_notch_opening": payload["cavity_notch_opening"],
                    "lower_wheel_center_y": round(lower_wheel_center_y, 6),
                    "lower_cavity_notch_opening_less_than_product_length": payload[
                        "cavity_notch_opening_less_than_product_length"
                    ],
                    "lower_cavity_notch_opening_within_limit": payload[
                        "cavity_notch_opening_within_limit"
                    ],
                }
            )
        else:
            payload.update(
                {
                    "upper_cavity_notch_opening": payload["cavity_notch_opening"],
                    "upper_cavity_notch_opening_less_than_product_length": payload[
                        "cavity_notch_opening_less_than_product_length"
                    ],
                    "upper_cavity_notch_opening_within_limit": payload[
                        "cavity_notch_opening_within_limit"
                    ],
                }
            )
        return payload

    def _lower_wheel_release_allowed(self, profile: DualGuideProfile) -> bool:
        if "下" not in self.machine.wheel_positions:
            return True
        safety = self._lower_wheel_safety_payload(profile)
        return (
            safety["lower_cavity_notch_opening_less_than_product_length"]
            and safety["lower_cavity_notch_opening_within_limit"]
        )

    def _upper_wheel_release_allowed(self, profile: DualGuideProfile) -> bool:
        if "上" not in self.machine.wheel_positions:
            return True
        safety = self._upper_wheel_safety_payload(profile)
        return (
            safety["upper_cavity_notch_opening_less_than_product_length"]
            and safety["upper_cavity_notch_opening_within_limit"]
        )

    def _lower_wheel_effective_cut_depth(self, profile: DualGuideProfile) -> float:
        return self._lower_wheel_safety_payload(profile)["effective_cut_in_depth"]

    def _lower_wheel_center_y(self, profile: DualGuideProfile, bottom_y: float) -> float:
        return (
            bottom_y
            + self._resolved_slot_base_height(profile)
            + self._lower_wheel_effective_cut_depth(profile)
            - self.machine.wheel_radius
        )

    def _update_lower_r80_arc(self, modelspace: Any, center_x: float, bottom_y: float, profile: DualGuideProfile) -> None:
        arc = _find_lower_r80_arc_for_center(
            modelspace,
            center_x,
            bottom_y,
            self.machine.wheel_radius,
        )
        if arc is None:
            return
        center_y = self._lower_wheel_center_y(profile, bottom_y)
        half_chord = sqrt(max(0.0, self.machine.wheel_radius ** 2 - (bottom_y - center_y) ** 2))
        arc.dxf.center = (center_x, center_y, arc.dxf.center.z)
        arc.dxf.radius = self.machine.wheel_radius
        arc.dxf.start_angle = _angle_deg(half_chord, bottom_y - center_y)
        arc.dxf.end_angle = _angle_deg(-half_chord, bottom_y - center_y)
        arc.dxf.layer = SIDE_TEMPLATE_LAYER

    def _side_derived(self, profile: DualGuideProfile, section: GuideSectionInstance) -> dict[str, float]:
        del section
        slot_base_height = self._resolved_slot_base_height(profile)
        projection = derive_cavity_projection_profile(
            profile,
            profile.guide_spec.guide_thickness,
        )
        upper_cut_in = self._upper_wheel_safety_payload(profile)["effective_cut_in_depth"]
        side_clearance_height = (
            float(profile.guide_spec.outer_height)
            - slot_base_height
            - max(projection.offsets)
        )
        return {
            "side_projected_slot_height": round(slot_base_height, 6),
            "side_clearance_height": round(side_clearance_height, 6),
            "working_depth": round(upper_cut_in, 6),
        }

    def _update_side_lines(
        self,
        modelspace: Any,
        x_min: float,
        x_max: float,
        bottom_y: float,
        top_y: float,
        derived: dict[str, float],
    ) -> None:
        projected_y = bottom_y + derived["side_projected_slot_height"]
        working_y = top_y - derived["side_clearance_height"]
        internal_ys = []
        for entity in modelspace.query("LINE"):
            if abs(entity.dxf.start.y - entity.dxf.end.y) > 0.001:
                continue
            y = float(entity.dxf.start.y)
            cx = (float(entity.dxf.start.x) + float(entity.dxf.end.x)) / 2.0
            if x_min - 0.001 <= cx <= x_max + 0.001 and bottom_y + 1.0 < y < top_y - 1.0:
                internal_ys.append(y)
        unique_ys = sorted({round(y, 3) for y in internal_ys}, reverse=True)
        if not unique_ys:
            return
        old_working_y = unique_ys[0]
        old_projected_y = unique_ys[-1]
        for entity in modelspace.query("LINE"):
            if abs(entity.dxf.start.y - entity.dxf.end.y) > 0.001:
                continue
            y = round(float(entity.dxf.start.y), 3)
            cx = (float(entity.dxf.start.x) + float(entity.dxf.end.x)) / 2.0
            if not (x_min - 0.001 <= cx <= x_max + 0.001):
                continue
            if abs(y - old_working_y) <= 0.01:
                entity.dxf.start = (entity.dxf.start.x, working_y, entity.dxf.start.z)
                entity.dxf.end = (entity.dxf.end.x, working_y, entity.dxf.end.z)
                entity.dxf.layer = SIDE_CAVITY_LAYER
                entity.dxf.color = 256
                entity.dxf.linetype = "BYLAYER"
            elif abs(y - old_projected_y) <= 0.01:
                entity.dxf.start = (entity.dxf.start.x, projected_y, entity.dxf.start.z)
                entity.dxf.end = (entity.dxf.end.x, projected_y, entity.dxf.end.z)
                entity.dxf.layer = SIDE_CAVITY_LAYER
                entity.dxf.color = 256
                entity.dxf.linetype = "BYLAYER"

    def _update_side_r80_arcs(
        self,
        modelspace: Any,
        center_x_values: tuple[float, ...],
        top_y: float,
        side_clearance_height: float,
        profile: DualGuideProfile,
    ) -> None:
        safety = self._upper_wheel_safety_payload(profile)
        radius = self.machine.wheel_radius
        effective_depth = safety["effective_cut_in_depth"]
        cavity_half_chord = safety["upper_cavity_notch_opening"] / 2.0
        for center_x in center_x_values:
            old_arc = _find_r80_arc_for_center(
                modelspace,
                center_x,
                top_y,
                radius,
            )
            if old_arc is None:
                continue
            cavity_top_y = top_y - side_clearance_height
            old_outer_half_chord = sqrt(
                max(0.0, float(old_arc.dxf.radius) ** 2 - (top_y - float(old_arc.dxf.center.y)) ** 2)
            )
            old_cavity_half_chord = sqrt(
                max(
                    0.0,
                    float(old_arc.dxf.radius) ** 2
                    - (cavity_top_y - float(old_arc.dxf.center.y)) ** 2,
                )
            )
            center_y = cavity_top_y + radius - effective_depth
            outer_half_chord = sqrt(
                max(0.0, radius * radius - (top_y - center_y) ** 2)
            )
            old_arc.dxf.center = (center_x, center_y, old_arc.dxf.center.z)
            old_arc.dxf.radius = radius
            old_arc.dxf.start_angle = _angle_deg(-outer_half_chord, top_y - center_y)
            old_arc.dxf.end_angle = _angle_deg(outer_half_chord, top_y - center_y)
            old_arc.dxf.layer = SIDE_TEMPLATE_LAYER
            self._update_top_surface_connectors(
                modelspace,
                center_x,
                top_y,
                old_outer_half_chord,
                outer_half_chord,
            )
            self._update_top_surface_connectors(
                modelspace,
                center_x,
                cavity_top_y,
                old_cavity_half_chord,
                cavity_half_chord,
            )

    def _update_top_surface_connectors(
        self,
        modelspace: Any,
        center_x: float,
        top_y: float,
        old_half_chord: float,
        new_half_chord: float,
    ) -> None:
        replacements = (
            (center_x - old_half_chord, center_x - new_half_chord),
            (center_x + old_half_chord, center_x + new_half_chord),
        )
        for entity in modelspace.query("LINE"):
            if abs(entity.dxf.start.y - entity.dxf.end.y) > 0.001:
                continue
            if abs(float(entity.dxf.start.y) - top_y) > 0.001:
                continue
            for attr in ("start", "end"):
                point = getattr(entity.dxf, attr)
                for old_x, new_x in replacements:
                    if abs(float(point.x) - old_x) <= 0.05:
                        entity.dxf.set(attr, (new_x, point.y, point.z))

    def _update_side_dimensions(self, doc: Any, modelspace: Any, profile: DualGuideProfile) -> None:
        for dimension in modelspace.query("DIMENSION"):
            if get_dimension_role(dimension) in SECTION_DIMENSION_ROLES:
                continue
            if not _dimension_in_dual_side_region(dimension):
                continue
            try:
                measurement = float(dimension.get_measurement())
            except Exception:
                continue
            if 0.1 <= measurement <= 20.0:
                crown = _nearest_r80_crown_for_dimension(
                    modelspace,
                    dimension,
                    self.machine.wheel_radius,
                )
                if crown is not None:
                    crown_x, crown_y, surface_y = crown
                    arc = _r80_arc_at_crown(
                        modelspace,
                        crown_x,
                        crown_y,
                        self.machine.wheel_radius,
                    )
                    is_upper_wheel = (
                        crown_y < float(arc.dxf.center.y)
                        if arc is not None
                        else surface_y > crown_y
                    )
                    is_local_cut_in = abs(measurement - 1.2) <= 0.05
                    if is_local_cut_in and arc is not None:
                        measured = (
                            self._upper_wheel_safety_payload(profile)[
                                "effective_cut_in_depth"
                            ]
                            if is_upper_wheel
                            else self._lower_wheel_safety_payload(profile)[
                                "effective_cut_in_depth"
                            ]
                        )
                        surface_y = (
                            crown_y + measured
                            if is_upper_wheel
                            else crown_y - measured
                        )
                    measured = abs(surface_y - crown_y)
                    _bind_dimension_to_wheel_crown(dimension, crown_x, crown_y, surface_y)
                    _set_dimension_actual_measurement(dimension, measured)
                    dimension.dxf.text = format_dimension(measured)
                    try:
                        render_linear_dimension(dimension)
                    except Exception:
                        # Some historical template dimensions have incomplete
                        # association data; their definition points and block
                        # text are still updated deterministically below.
                        pass
                    apply_linear_outside_extension(
                        dimension,
                        "up" if is_upper_wheel else "down",
                        gap_from_boundary=5.5 if is_local_cut_in else 2.0,
                    )
                    _set_dimension_block_text(modelspace.doc, dimension, dimension.dxf.text)
                    continue

    def _strip_nonrelease_text_layers(self, modelspace: Any) -> None:
        for entity in modelspace:
            if entity.dxftype() in {"TEXT", "MTEXT", "LWPOLYLINE", "CIRCLE", "INSERT", "ACAD_PROXY_ENTITY"}:
                if entity.dxf.layer not in {
                    "FIXED_TEMPLATE",
                    "PARAM_SLOT",
                    DIMENSION_LAYER,
                    SIDE_TEMPLATE_LAYER,
                    SIDE_DERIVED_RELEASE_LAYER,
                    SIDE_CAVITY_LAYER,
                    SIDE_DIMENSION_LAYER,
                    SIDE_CENTER_LAYER,
                    SECTION_CENTER_LAYER,
                }:
                    entity.dxf.layer = "FIXED_TEMPLATE"

    def _handle_product_reference_dimensions(
        self,
        doc: Any,
        modelspace: Any,
        profile: DualGuideProfile,
        output_mode: str,
        *,
        protected_dimensions: set[Any] | None = None,
    ) -> None:
        product_thickness = self._process_thickness(profile)
        product_label = _format_compact_decimal(product_thickness)
        for dimension in list(modelspace.query("DIMENSION")):
            if get_dimension_role(dimension) is not None:
                continue
            if protected_dimensions and dimension in protected_dimensions:
                continue
            text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
            block_texts = _dimension_block_texts(doc, dimension)
            try:
                measurement = float(dimension.get_measurement())
            except Exception:
                continue
            if (
                text != product_label
                and not any(
                    _text_matches_number(value, product_thickness)
                    for value in block_texts
                )
            ) or abs(measurement - product_thickness) > 0.001:
                continue
            if not _dimension_is_in_dual_cross_section(dimension):
                continue
            if output_mode == "release":
                modelspace.delete_entity(dimension)
            else:
                dimension.dxf.layer = PRODUCT_REFERENCE_LAYER
                dimension.dxf.text = f"产品厚度 {product_label}（参考）"
                _set_dimension_block_text(modelspace.doc, dimension, dimension.dxf.text)

    def _add_lower_cavity_notch_opening_dimension(
        self,
        modelspace: Any,
        profile: DualGuideProfile,
    ) -> None:
        template = self.build_template()
        center_x = template.assembly_side_centerline_x_values[0]
        base_y = (
            template.assembly_side_bounds[2]
            + self._resolved_slot_base_height(profile)
        )
        opening = self._lower_wheel_safety_payload(profile)[
            "lower_cavity_notch_opening"
        ]
        left = center_x - opening / 2.0
        right = center_x + opening / 2.0
        dimension = add_linear_dimension_with_text(
            modelspace,
            (left, base_y),
            (right, base_y),
            (left, base_y - 8.0),
            (right, base_y - 8.0),
            _format_compact_decimal(opening),
            (center_x, base_y - 9.0),
            layer=DIMENSION_LAYER,
            include_fallback=False,
            include_native=True,
            dimstyle=TEMPLATE_DIMENSION_STYLE,
            dimension_text_height=TEMPLATE_DIMENSION_TEXT_HEIGHT,
        )
        if dimension is not None:
            dimension.dxf.defpoint2 = (left, base_y, 0.0)
            dimension.dxf.defpoint3 = (right, base_y, 0.0)
            _set_dimension_actual_measurement(dimension, opening)
            apply_linear_outside_extension(dimension, "right")

    def _add_guide_length_dimension(self, modelspace: Any) -> None:
        template = self.build_template()
        left, right, _, top = template.assembly_side_bounds
        dimension = add_linear_dimension_with_text(
            modelspace,
            (left, top),
            (right, top),
            (left, top + 38.0),
            (right, top + 38.0),
            _format_compact_decimal(self.machine.guide_length),
            ((left + right) / 2.0, top + 39.0),
            layer=DIMENSION_LAYER,
            include_fallback=False,
            include_native=True,
            dimstyle=TEMPLATE_DIMENSION_STYLE,
            dimension_text_height=TEMPLATE_DIMENSION_TEXT_HEIGHT,
        )
        if dimension is not None:
            dimension.dxf.defpoint2 = (left, top, 0.0)
            dimension.dxf.defpoint3 = (right, top, 0.0)
            _set_dimension_actual_measurement(
                dimension,
                self.machine.guide_length,
            )

    def _bind_fixed_span_dimensions(self, modelspace: Any) -> None:
        template = self.build_template()
        top_values = (
            template.guide_section_1.side_bounds[3],
            template.guide_section_2.side_bounds[3],
            template.assembly_side_bounds[3],
        )
        for dimension in modelspace.query("DIMENSION"):
            if not (
                dimension.dxf.hasattr("defpoint2")
                and dimension.dxf.hasattr("defpoint3")
            ):
                continue
            try:
                measurement = float(dimension.get_measurement())
            except Exception:
                continue
            if not any(
                abs(measurement - value) <= 0.01
                for value in (99.0, 90.0, 180.0, 131.0)
            ):
                continue
            p2 = dimension.dxf.defpoint2
            p3 = dimension.dxf.defpoint3
            target_y = min(
                top_values,
                key=lambda value: abs(
                    (float(p2.y) + float(p3.y)) / 2.0 - value
                ),
            )
            dimension.dxf.defpoint2 = (p2.x, target_y, p2.z)
            dimension.dxf.defpoint3 = (p3.x, target_y, p3.z)
            _set_dimension_actual_measurement(dimension, measurement)

    def _bind_r80_radius_dimensions(self, modelspace: Any) -> None:
        radius = self.machine.wheel_radius
        arcs = [
            entity
            for entity in modelspace.query("ARC")
            if abs(float(entity.dxf.radius) - radius) <= 0.001
            and entity.dxf.layer == SIDE_TEMPLATE_LAYER
            and float(entity.dxf.center.x) >= 3310.0
        ]
        if not arcs:
            return
        for dimension in modelspace.query("DIMENSION"):
            if get_dimension_role(dimension) in SECTION_DIMENSION_ROLES:
                continue
            if not _dimension_in_dual_side_region(dimension):
                continue
            if not (
                dimension.dxf.hasattr("defpoint")
                and dimension.dxf.hasattr("defpoint4")
            ):
                continue
            try:
                measurement = float(dimension.get_measurement())
            except Exception:
                continue
            if not (
                abs(measurement - DEFAULT_WHEEL_RADIUS) <= 0.01
                or abs(measurement - radius) <= 0.01
            ):
                continue
            old_center = dimension.dxf.defpoint
            old_target = dimension.dxf.defpoint4
            arc = min(
                arcs,
                key=lambda entity: hypot(
                    float(entity.dxf.center.x) - float(old_target.x),
                    _r80_expected_crown_y(entity) - float(old_target.y),
                ),
            )
            center = (float(arc.dxf.center.x), float(arc.dxf.center.y))
            start_angle = float(arc.dxf.start_angle) % 360.0
            end_angle = float(arc.dxf.end_angle) % 360.0
            prefer_right = float(old_target.x) > float(old_center.x) + 1e-3
            label = f"R{format_dimension(radius)}"
            angle_deg = select_wheel_radius_aligned_angle(
                modelspace.doc,
                modelspace,
                arc,
                radius=float(radius),
                label=label,
                dimension=dimension,
                prefer_right=prefer_right,
                exclude_dimension=dimension,
            )
            set_dimension_role(dimension, WHEEL_RADIUS)
            build_aligned_radial_block(
                modelspace.doc,
                dimension,
                center=center,
                radius=float(radius),
                angle_deg=angle_deg,
                physical_arc_span=(start_angle, end_angle),
                text_override=label,
            )

    def _bind_section_radius_dimensions(self, modelspace: Any) -> None:
        """Bind R-form dimensions to a retained slot arc and keep *D blocks synced."""
        arcs = [
            entity
            for entity in modelspace.query("ARC")
            if entity.dxf.layer == "PARAM_SLOT" and float(entity.dxf.radius) > 2.0
        ]
        for dimension in modelspace.query("DIMENSION"):
            if get_dimension_role(dimension) == WHEEL_RADIUS:
                continue
            if _dimension_in_dual_side_region(dimension):
                continue
            if not (
                dimension.dxf.hasattr("defpoint")
                and dimension.dxf.hasattr("defpoint4")
            ):
                continue
            try:
                measurement = float(dimension.get_measurement())
            except Exception:
                continue
            if measurement <= 2.0:
                continue
            candidates = [
                arc for arc in arcs if abs(float(arc.dxf.radius) - measurement) <= 0.01
            ]
            if not candidates:
                continue
            old_center = dimension.dxf.defpoint
            old_target = dimension.dxf.defpoint4
            arc = min(
                candidates,
                key=lambda entity: (
                    hypot(
                        float(entity.dxf.center.x) - float(old_center.x),
                        float(entity.dxf.center.y) - float(old_center.y),
                    ),
                    hypot(
                        float(entity.start_point.x) - float(old_target.x),
                        float(entity.start_point.y) - float(old_target.y),
                    ),
                ),
            )
            center = arc.dxf.center
            center_err = hypot(
                float(center.x) - float(old_center.x),
                float(center.y) - float(old_center.y),
            )
            target_on_arc = _point_on_arc_within_tolerance(
                float(old_target.x),
                float(old_target.y),
                arc,
                tolerance=1e-4,
            )
            target_on_ext_arc = (
                not target_on_arc
                and center_err <= 1e-4
                and _dimension_has_valid_concentric_extension_arc(
                    modelspace.doc,
                    dimension,
                    arc,
                )
            )
            if center_err <= 1e-4 and (target_on_arc or target_on_ext_arc):
                _set_dimension_actual_measurement(dimension, float(arc.dxf.radius))
                set_dimension_role(dimension, SECTION_R_FORM)
                continue
            target_pt = _retained_arc_point(arc, fraction=0.5)
            angle_deg = degrees(atan2(target_pt[1] - float(center.y), target_pt[0] - float(center.x))) % 360.0
            set_dimension_role(dimension, SECTION_R_FORM)
            build_aligned_radial_block(
                modelspace.doc,
                dimension,
                center=(float(center.x), float(center.y)),
                radius=float(arc.dxf.radius),
                angle_deg=angle_deg,
                physical_arc_span=(
                    float(arc.dxf.start_angle) % 360.0,
                    float(arc.dxf.end_angle) % 360.0,
                ),
                text_override=f"R{format_dimension(float(arc.dxf.radius))}",
            )

    def _remove_unexplained_release_side_dimensions(self, doc: Any, modelspace: Any) -> dict[str, Any]:
        removed = []
        for dimension in list(modelspace.query("DIMENSION")):
            text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
            block_texts = _dimension_block_texts(doc, dimension)
            if text == "4.29" or any(value == "4.29" for value in block_texts):
                removed.append(
                    {
                        "handle": dimension.dxf.handle,
                        "text": text,
                        "measurement": round(float(dimension.get_measurement()), 3),
                        "block_texts": block_texts,
                    }
                )
                _clear_dimension_block_texts(doc, dimension)
                modelspace.delete_entity(dimension)
        residuals = _release_legacy_side_dimension_residuals(doc, modelspace)
        side_audit = _side_view_dimension_audit(modelspace, self.machine.wheel_radius)
        bound_crown_dims = {
            _dimension_bound_to_crown(
                modelspace,
                (
                    item["expected_wheel_crown_point"][0],
                    item["expected_wheel_crown_point"][1],
                ),
            )
            for item in side_audit
            if item.get("is_bound_to_wheel_crown")
        }
        no_unexplained_1p80 = True
        for dimension in modelspace.query("DIMENSION"):
            text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
            block_texts = _dimension_block_texts(doc, dimension)
            if text == "1.80" or "1.80" in block_texts:
                if (
                    get_dimension_role(dimension) is None
                    and dimension not in bound_crown_dims
                ):
                    no_unexplained_1p80 = False
                    break
        return {
            "removed_unexplained_side_dimensions": removed,
            "no_legacy_4p29_dimension": not any(item["text"] == "4.29" for item in residuals),
            "no_unexplained_1p80_dimension": no_unexplained_1p80,
            "residual_legacy_side_dimensions": residuals,
        }

    def _assert_synchronized(self, section_results: list[dict[str, Any]], profile: DualGuideProfile) -> None:
        expected = {
            "slot_width": round(profile.guide_spec.guide_slot_width, 6),
            "guide_thickness": round(profile.guide_spec.guide_thickness, 6),
            "relief": profile.guide_spec.relief.relief_size,
        }
        for result in section_results:
            for key, value in expected.items():
                if result[key] != value:
                    raise ValueError(f"{result['section_id']} is not synchronized for {key}: {result[key]} != {value}")
            if result["section_profile"] != self._section_profile_payload(profile):
                raise ValueError(f"{result['section_id']} section profile is not synchronized.")

    def _section_profile_payload(self, profile: DualGuideProfile) -> dict[str, Any]:
        if isinstance(profile, TileSection):
            if profile.process_type in {"block_to_tile", "block_to_bread"}:
                return {
                    "profile_type": "bread_big_r_block_preform",
                    "arc_center_side": profile.arc_center_side,
                    "bottom_surface_type": (
                        "R_form_arc" if profile.arc_side == "lower" else "plane"
                    ),
                    "top_surface_type": (
                        "R_form_arc" if profile.arc_side == "upper" else "plane"
                    ),
                    "bottom_radius": (
                        profile.forming_spec.R_form
                        if profile.arc_side == "lower"
                        else None
                    ),
                    "top_radius": (
                        profile.forming_spec.R_form
                        if profile.arc_side == "upper"
                        else None
                    ),
                }
            return {
                "profile_type": "same_r_tile",
                "bottom_surface_type": "R_form_arc",
                "top_surface_type": "R_form_arc",
                "bottom_radius": profile.forming_spec.R_form,
                "top_radius": profile.forming_spec.R_form,
            }
        profile = self.machine.section_profile
        return {
            "profile_type": profile.profile_type,
            "bottom_surface_type": profile.bottom_surface_type,
            "top_surface_type": profile.top_surface_type,
            "bottom_radius": profile.bottom_radius,
            "top_radius": profile.top_radius,
        }

    def _build_report(
        self,
        profile: DualGuideProfile,
        parsed_spec: DualGuideParsedSpec,
        debug_path: Path,
        release_path: Path,
        debug_result: dict[str, Any],
        release_result: dict[str, Any],
        input_rule: dict[str, Any] | None = None,
        dimension_audit: dict[str, Any] | None = None,
        line_type_audit: dict[str, Any] | None = None,
        section_contour_audit: dict[str, Any] | None = None,
        release_gate: bool | None = None,
    ) -> dict[str, Any]:
        template = self.build_template()
        release_sections = release_result["section_results"]
        side_view_dimension_audit = release_result["side_view_dimension_audit"]
        r80_radius_dimension_audit = release_result[
            "r80_radius_dimension_audit"
        ]
        cavity_projection_audit = release_result[
            "cavity_projection_audit"
        ]
        release_cleanup = release_result["release_cleanup"]
        lower_wheel_safety = self._lower_wheel_safety_payload(profile)
        upper_wheel_safety = self._upper_wheel_safety_payload(profile)
        input_rule = input_rule or self._legacy_input_rule(
            profile,
            parsed_spec,
        )
        dimension_audit = dimension_audit or {
            "release_allowed": False,
            "all_dimensions_bound_to_geometry": False,
            "all_required_roles_pass": False,
        }
        line_type_audit = line_type_audit or {
            "release_allowed": False,
        }
        section_contour_audit = section_contour_audit or {
            "release_allowed": False,
            "sections": [],
        }
        release_gate = bool(release_gate)
        guide = profile.guide_spec
        return {
            "machine_id": self.machine.machine_id,
            "machine_name": self.machine.machine_name,
            "guide_length": self.machine.guide_length,
            "guide_sections": self.machine.guide_sections,
            "dual_section_mode": "synchronized",
            "debug_dxf": str(debug_path),
            "release_dxf": str(release_path),
            "product": self._product_payload(parsed_spec),
            "input_rule": input_rule,
            "finished_product_shape": input_rule.get(
                "finished_product_shape"
            ),
            "pre_grinding_shape": input_rule.get("pre_grinding_shape"),
            "guide_profile_source": input_rule.get(
                "guide_profile_source"
            ),
            "final_section_profile_type": input_rule.get(
                "final_section_profile_type"
            ),
            "R_form_source": input_rule.get("R_form_source"),
            "formulas": {
                "slot_width": _clearance_formula(
                    guide.product_preform_width_average,
                    guide.tolerance_slot_clearance,
                    guide.guide_slot_width_raw,
                    guide.guide_slot_width,
                ),
                "guide_thickness": _clearance_formula(
                    guide.finished_thickness,
                    guide.thickness_clearance_mid_value,
                    guide.guide_thickness_raw,
                    guide.guide_thickness,
                ),
                "slot_depth": self._slot_depth_formula(template, profile, release_sections[0]["slot_depth"]),
            },
            "thickness_clearance": profile.guide_spec.thickness_clearance_mid_value,
            "thickness_clearance_source": (
                "QG 38012 large-tile thickness clearance"
                if isinstance(profile, TileSection)
                else "global process option/default"
            ),
            "section_profile_type": self._section_profile_payload(profile)["profile_type"],
            "bottom_surface_type": self._section_profile_payload(profile)["bottom_surface_type"],
            "top_surface_type": self._section_profile_payload(profile)["top_surface_type"],
            "bottom_radius": self._section_profile_payload(profile)["bottom_radius"],
            "top_radius": self._section_profile_payload(profile)["top_radius"],
            "section_1_profile": release_sections[0]["section_profile"],
            "section_2_profile": release_sections[1]["section_profile"],
            "lower_wheel_notch_safety": lower_wheel_safety,
            "upper_wheel_notch_safety": upper_wheel_safety,
            "wheel_notch_geometry_audit": release_result["wheel_notch_geometry_audit"],
            "fixed_template_geometry": asdict(template.fixed_geometry),
            "shared_parameters": {
                "R_form": (
                    profile.forming_spec.R_form
                    if isinstance(profile, TileSection)
                    else None
                ),
                "slot_width": guide.guide_slot_width,
                "slot_width_raw": guide.guide_slot_width_raw,
                "center_opening": profile.guide_spec.center_opening,
                "center_opening_max": self.machine.section_center_opening,
                "center_opening_rule": "floor(min(slot_width * 0.30, machine.section_center_opening), 0.01 mm)",
                "guide_thickness": guide.guide_thickness,
                "guide_thickness_raw": guide.guide_thickness_raw,
                "machine_precision": MACHINE_PRECISION,
                "rounding": "round_half_up_to_0.01",
                "relief": profile.guide_spec.relief.relief_size,
                "relief_size": profile.guide_spec.relief.relief_size,
                "relief_radius": profile.guide_spec.relief.relief_size / 2.0,
                "relief_equivalent": f"{profile.guide_spec.relief.relief_count}-{profile.guide_spec.relief.relief_size:g}",
                "slot_depth": release_sections[0]["slot_depth"],
                "section_profile": self._section_profile_payload(profile),
                "lower_cavity_notch_opening": lower_wheel_safety["lower_cavity_notch_opening"],
                "effective_cut_in_depth": lower_wheel_safety["effective_cut_in_depth"],
                "upper_cavity_notch_opening": upper_wheel_safety["upper_cavity_notch_opening"],
                "upper_effective_cut_in_depth": upper_wheel_safety["effective_cut_in_depth"],
            },
            "side_derived_layer_policy": {
                "machine_outline": "SIDE_TEMPLATE contains the white Continuous machine outline.",
                "cavity_geometry": "SIDE_CAVITY contains green DASHED projected cavity lines.",
                "formal_release_geometry": "SIDE_DERIVED_RELEASE is reserved for other green Continuous derived geometry.",
                "auxiliary_geometry": "Hidden or debug helpers use SIDE_DEBUG and are not promoted into release geometry.",
            },
            "side_view_dimension_audit": side_view_dimension_audit,
            "r80_radius_dimension_audit": r80_radius_dimension_audit,
            "cavity_projection_audit": cavity_projection_audit,
            "removed_side_cavity_duplicates": release_result[
                "removed_side_cavity_duplicates"
            ],
            "outer_relief_arc_audit": release_result.get("outer_relief_arc_audit", []),
            "main_arc_sweeps_audit": release_result.get(
                "main_arc_sweeps_audit",
                {"applicable": False, "release_allowed": True},
            ),
            "parametric_duplicate_audit": release_result.get(
                "parametric_duplicate_audit",
                {"release_allowed": True},
            ),
            "dimension_precision_audit": release_result.get(
                "dimension_precision_audit",
                {"release_allowed": True},
            ),
            "release_cleanup": release_cleanup,
            "dimension_definition_point_audit": dimension_audit,
            "dimension_arrow_audit": release_result.get(
                "dimension_arrow_audit",
                dimension_audit.get("dimension_arrow_audit"),
            ),
            "release_line_type_audit": line_type_audit,
            "section_contour_closure_audit": section_contour_audit,
            "dxf_audit": release_result.get("dxf_audit", {"release_allowed": False}),
            "release_layers_audit": release_result.get(
                "release_layers_audit", {"release_allowed": False}
            ),
            "formula_text_audit": release_result.get(
                "formula_text_audit", {"release_allowed": False}
            ),
            "old_parametric_geometry_audit": release_result.get(
                "old_parametric_geometry_audit", {"release_allowed": False}
            ),
            "section_side_height_audit": release_result.get(
                "section_side_height_audit", {"release_allowed": False}
            ),
            "dual_spec_validation": release_result.get(
                "dual_spec_validation", {"all_pass": False, "checks": []}
            ),
            "guide_section_spacing": {
                "section_1_center": template.guide_section_1.center,
                "section_2_center": template.guide_section_2.center,
                "center_distance": round(
                    sqrt(
                        (template.guide_section_2.center[0] - template.guide_section_1.center[0]) ** 2
                        + (template.guide_section_2.center[1] - template.guide_section_1.center[1]) ** 2
                    ),
                    3,
                ),
            },
            "sections": [_public_section_result(section) for section in release_sections],
            "checks": {
                "debug_generated": debug_path.exists() and debug_path.stat().st_size > 0,
                "release_generated": release_path.exists() and release_path.stat().st_size > 0,
                "both_sections_updated": len(release_sections) == 2,
                "synchronized_parameters": _sections_are_synchronized(release_sections),
                "section_1.slot_width == section_2.slot_width": _same_section_value(release_sections, "slot_width"),
                "section_1.guide_thickness == section_2.guide_thickness": _same_section_value(
                    release_sections, "guide_thickness"
                ),
                "section_1.relief == section_2.relief": _same_section_value(release_sections, "relief"),
                "section_1.slot_depth == section_2.slot_depth": _same_section_value(release_sections, "slot_depth"),
                "section_1.profile_type == section_2.profile_type": _same_section_profile_value(
                    release_sections, "profile_type"
                ),
                "section_1_profile == section_2_profile": release_sections[0]["section_profile"]
                == release_sections[1]["section_profile"],
                "release_hides_unqualified_product_thickness": bool(
                    release_result.get(
                        "release_hides_unqualified_product_thickness", False
                    )
                ),
                "dxf_audit": bool(
                    release_result.get("dxf_audit", {}).get("release_allowed", False)
                ),
                "release_layers_clean": bool(
                    release_result.get("release_layers_audit", {}).get(
                        "release_allowed", False
                    )
                ),
                "formula_text_absent": bool(
                    release_result.get("formula_text_audit", {}).get(
                        "release_allowed", False
                    )
                ),
                "old_parametric_geometry_absent": bool(
                    release_result.get("old_parametric_geometry_audit", {}).get(
                        "release_allowed", False
                    )
                ),
                "section_side_height_consistent": bool(
                    release_result.get("section_side_height_audit", {}).get(
                        "release_allowed", False
                    )
                ),
                "dual_spec_validation": bool(
                    release_result.get("dual_spec_validation", {}).get(
                        "all_pass", False
                    )
                ),
                "side_view_dimensions_bound_to_r80_wheel_crowns": all(
                    item["is_bound_to_wheel_crown"] for item in side_view_dimension_audit
                ),
                "r80_radius_dimensions_bound_to_wheel_crowns": bool(
                    r80_radius_dimension_audit
                )
                and all(
                    item["is_bound_to_wheel_crown"]
                    for item in r80_radius_dimension_audit
                ),
                "side_cavity_projection_matches_pre_grinding_shape": bool(
                    cavity_projection_audit
                )
                and all(
                    item["matches_pre_grinding_shape"]
                    for item in cavity_projection_audit
                ),
                "no_legacy_4p29_dimension": release_cleanup["no_legacy_4p29_dimension"],
                "no_unexplained_1p80_dimension": release_cleanup["no_unexplained_1p80_dimension"],
                "release_side_dimensions_match_report": release_result["release_side_dimensions_match_report"],
                "wheel_notches_match_actual_cavity_geometry": release_result["wheel_notch_geometry_audit"]["release_allowed"],
                "lower_wheel_notch_opening <= product_length * 0.6": lower_wheel_safety[
                    "lower_cavity_notch_opening_within_limit"
                ],
                "lower_cavity_notch_opening_less_than_product_length": lower_wheel_safety[
                    "lower_cavity_notch_opening_less_than_product_length"
                ],
                "upper_wheel_notch_opening <= product_length * 0.6": upper_wheel_safety[
                    "upper_cavity_notch_opening_within_limit"
                ],
                "upper_cavity_notch_opening_less_than_product_length": upper_wheel_safety[
                    "upper_cavity_notch_opening_less_than_product_length"
                ],
                "fixed_590_not_parameterized": tuple(self.machine.side_fixed_spans) == template.fixed_geometry.side_fixed_spans,
                "fixed_27_height": template.fixed_geometry.outer_height == 27.0,
                "fixed_40_width": template.fixed_geometry.outer_width == 40.0,
                "input_rule_valid": bool(
                    input_rule.get("input_rule_valid", True)
                ),
                "SIDE_DERIVED_release_lines_are_continuous": line_type_audit[
                    "release_allowed"
                ],
                "section_contours_are_closed": section_contour_audit[
                    "release_allowed"
                ],
                "all_release_dimensions_bound_to_geometry": dimension_audit[
                    "all_dimensions_bound_to_geometry"
                ],
                "all_required_dimension_roles_pass": dimension_audit[
                    "all_required_roles_pass"
                ],
                "main_arc_sweeps_valid": release_result.get(
                    "main_arc_sweeps_audit",
                    {"release_allowed": True},
                )["release_allowed"],
                "dimension_arrow_integrity": release_result.get(
                    "dimension_arrow_audit",
                    dimension_audit.get("dimension_arrow_audit", {"release_allowed": True}),
                )["release_allowed"],
            },
            "release_allowed": release_gate,
        }

    def _slot_depth_formula(
        self,
        template: MachineTemplate,
        profile: DualGuideProfile,
        slot_depth: float,
    ) -> str:
        if self._uses_down_up_lower_wheel_rule:
            return f"fixed section_slot_base_height = {format_dimension(slot_depth)}"
        return (
            f"{format_dimension(template.fixed_geometry.outer_height)} - "
            f"{format_dimension(self.machine.side_layout.block_fixed_top_gap)} - "
            f"{format_dimension(profile.guide_spec.guide_thickness)} = {format_dimension(slot_depth)}"
        )

    @staticmethod
    def _process_thickness(profile: DualGuideProfile) -> float:
        if isinstance(profile, TileSection):
            return profile.process_thickness
        return profile.block_spec.thickness_mid

    @staticmethod
    def _process_length(profile: DualGuideProfile) -> float:
        if isinstance(profile, TileSection):
            return profile.process_length
        return profile.block_spec.length

    @staticmethod
    def _product_payload(parsed_spec: DualGuideParsedSpec) -> dict[str, Any]:
        if isinstance(parsed_spec, FinishedSpec):
            return {
                "shape": parsed_spec.finished_shape,
                "raw_spec": parsed_spec.raw,
                "R_outer_finished": parsed_spec.R_outer_finished,
                "R_inner_finished": parsed_spec.R_inner_finished,
                "width": parsed_spec.chord_width,
                "length": parsed_spec.length,
                "product_length": parsed_spec.length,
                "thickness": parsed_spec.preform_thickness_mid,
                "product_thickness": parsed_spec.preform_thickness_mid,
                "thickness_tolerance_upper": parsed_spec.thickness_tolerance_upper,
                "thickness_tolerance_lower": parsed_spec.thickness_tolerance_lower,
            }
        return {
            "shape": "block",
            "raw_spec": parsed_spec.raw,
            "length": parsed_spec.length,
            "product_length": parsed_spec.length,
            "width": parsed_spec.width,
            "thickness": parsed_spec.thickness,
            "product_thickness": parsed_spec.thickness_mid,
        }

    def _legacy_input_rule(
        self,
        profile: DualGuideProfile,
        parsed_spec: DualGuideParsedSpec,
    ) -> dict[str, Any]:
        section_profile = self._section_profile_payload(profile)
        if isinstance(profile, TileSection):
            return {
                "input_rule_valid": True,
                "input_mode": "legacy_direct_api",
                "finished_product_spec": profile.finished_spec.raw,
                "pre_grinding_spec": parsed_spec.raw,
                "finished_product_shape": profile.finished_spec.finished_shape,
                "pre_grinding_shape": (
                    "block"
                    if profile.preform_block_spec is not None
                    else "same_r_tile"
                ),
                "guide_profile_source": (
                    "finished_product_big_r_with_pre_grinding_block"
                    if profile.preform_block_spec is not None
                    else "pre_grinding_spec"
                ),
                "final_section_profile_type": section_profile[
                    "profile_type"
                ],
                "R_form_source": (
                    "max(finished_product_R_outer, finished_product_R_inner)"
                    if profile.preform_block_spec is not None
                    else "pre_grinding_spec_equal_R"
                ),
            }
        return {
            "input_rule_valid": True,
            "input_mode": "legacy_direct_api",
            "finished_product_spec": parsed_spec.raw,
            "pre_grinding_spec": parsed_spec.raw,
            "finished_product_shape": "bread",
            "pre_grinding_shape": "block",
            "guide_profile_source": "pre_grinding_spec",
            "final_section_profile_type": section_profile["profile_type"],
            "R_form_source": "not_applicable",
        }


def _dimension_near_cross_section(dimension: Any, anchor: TemplateAnchor) -> bool:
    points = []
    for attr in ("defpoint", "defpoint2", "defpoint3", "defpoint4", "text_midpoint"):
        if dimension.dxf.hasattr(attr):
            point = dimension.dxf.get(attr)
            points.append((float(point.x), float(point.y)))
    if not points:
        return False
    center_x = sum(point[0] for point in points) / len(points)
    center_y = sum(point[1] for point in points) / len(points)
    return anchor.left - 40.0 <= center_x <= anchor.right + 40.0 and anchor.bottom - 30.0 <= center_y <= anchor.top + 30.0


def _find_dual_block_slot_width_dimension(dimensions: list[Any], geometry: Any):
    found = _find_block_slot_width_dimension(dimensions, geometry)
    if found is not None:
        return found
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
        text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
        if not (0.5 <= measurement <= 20.0):
            continue
        if "\\S+0" in text or "±" in text:
            return dimension
    return None


def _find_dual_guide_thickness_dimension(dimensions: list[Any]):
    for dimension in dimensions:
        if not (
            dimension.dxf.hasattr("defpoint2")
            and dimension.dxf.hasattr("defpoint3")
        ):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        if abs(float(p2.x) - float(p3.x)) > 0.01:
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if 2.1 <= measurement <= 8.0:
            return dimension
    return None


def _find_dual_slot_base_dimension(
    dimensions: list[Any],
    geometry: Any,
    *,
    excluded: set[Any] | None = None,
):
    for dimension in dimensions:
        if excluded and dimension in excluded:
            continue
        if not (
            dimension.dxf.hasattr("defpoint2")
            and dimension.dxf.hasattr("defpoint3")
        ):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        y_low = min(float(p2.y), float(p3.y))
        y_high = max(float(p2.y), float(p3.y))
        if y_high - y_low <= 0.5:
            continue
        if abs(y_low - geometry.outer_bottom) > 0.05:
            continue
        if not (geometry.outer_bottom + 0.5 < y_high < geometry.outer_top - 0.5):
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if abs(measurement - geometry.slot_base_height) <= 0.1:
            return dimension
    return None


def _find_dual_opening_dimension(
    dimensions: list[Any],
    geometry: Any,
    *,
    excluded: set[Any],
):
    candidates: list[tuple[float, Any]] = []
    for dimension in dimensions:
        if dimension in excluded:
            continue
        if not (
            dimension.dxf.hasattr("defpoint2")
            and dimension.dxf.hasattr("defpoint3")
        ):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        if abs(float(p2.y) - float(p3.y)) > 0.01:
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if 0.5 <= measurement <= 4.0:
            candidates.append((abs(measurement - geometry.center_opening), dimension))
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[0])[1]


def _bind_slot_width_dimension_to_geometry(dimension: Any, geometry: Any) -> None:
    y = (geometry.base_y + geometry.top_y) / 2.0
    dimension.dxf.defpoint2 = (geometry.left_x, y, 0.0)
    dimension.dxf.defpoint3 = (geometry.right_x, y, 0.0)
    _set_dimension_actual_measurement(dimension, geometry.slot_width)


def _add_slot_width_dimension(
    modelspace: Any,
    profile: DualGuideProfile,
    geometry: Any,
):
    y = (geometry.base_y + geometry.top_y) / 2.0
    dimension_y = geometry.outer_bottom - 9.0
    dimension = add_linear_dimension_with_text(
        modelspace,
        (geometry.left_x, y),
        (geometry.right_x, y),
        (geometry.left_x, dimension_y),
        (geometry.right_x, dimension_y),
        profile.guide_spec.slot_width_dimension_text,
        (geometry.center_x - 2.4, dimension_y - 2.0),
        angle=0.0,
        layer=DIMENSION_LAYER,
        include_fallback=False,
        include_native=True,
        dimstyle=TEMPLATE_DIMENSION_STYLE,
        dimension_text_height=TEMPLATE_DIMENSION_TEXT_HEIGHT,
    )
    if dimension is not None:
        _bind_slot_width_dimension_to_geometry(dimension, geometry)
        apply_linear_outside_extension(dimension, "right")
    return dimension


def _has_bound_slot_width_dimension(modelspace: Any, geometry: Any) -> bool:
    expected_y = (geometry.base_y + geometry.top_y) / 2.0
    for dimension in modelspace.query("DIMENSION"):
        if not (
            dimension.dxf.hasattr("defpoint2")
            and dimension.dxf.hasattr("defpoint3")
        ):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        points = sorted(
            (
                (float(p2.x), float(p2.y)),
                (float(p3.x), float(p3.y)),
            )
        )
        if (
            abs(points[0][0] - geometry.left_x) <= 0.001
            and abs(points[1][0] - geometry.right_x) <= 0.001
            and abs(points[0][1] - expected_y) <= 0.001
            and abs(points[1][1] - expected_y) <= 0.001
        ):
            return True
    return False


def _is_unselected_small_process_dimension(
    dimension: Any,
    profile: DualGuideProfile,
) -> bool:
    if not (
        isinstance(profile, TileSection)
        and profile.process_type in {"block_to_tile", "block_to_bread"}
    ):
        return False
    if not (
        dimension.dxf.hasattr("defpoint2")
        and dimension.dxf.hasattr("defpoint3")
    ):
        return False
    try:
        measurement = float(dimension.get_measurement())
    except Exception:
        return False
    return 0.5 <= measurement <= 5.0


def _guide_thickness_geometry_points(
    profile: DualGuideProfile,
    geometry: Any,
) -> tuple[tuple[float, float], tuple[float, float]]:
    if isinstance(profile, TileSection):
        if profile.process_type in {"block_to_tile", "block_to_bread"}:
            x = geometry.guide_thickness_reference_x
            return (x, geometry.guide_thickness_base_y), (x, geometry.top_y)
        radius = profile.forming_spec.R_form
        opening_half = profile.guide_spec.center_opening / 2.0
        half_slot = profile.guide_spec.guide_slot_width / 2.0
        relief_radius = geometry.relief_radius
        center_transition_radius = geometry.center_transition_radius
        min_safe_offset = (
            (opening_half + center_transition_radius)
            * radius
            / (radius + center_transition_radius)
        )
        # Upper-right outer relief trims the main arc at its right intersection;
        # compute the exact retained X limit so defpoints never leave the slot.
        dx_r = half_slot
        dy_r = geometry.top_y - geometry.upper_radius_center[1]
        dist_r = hypot(dx_r, dy_r)
        if dist_r > 1e-12:
            a_r = (radius * radius - relief_radius * relief_radius + dist_r * dist_r) / (
                2.0 * dist_r
            )
            h_r = sqrt(max(0.0, radius * radius - a_r * a_r))
            x2_r = a_r * dx_r / dist_r
            rx_r = -dy_r / dist_r
            max_safe_offset = min(x2_r + h_r * rx_r, x2_r - h_r * rx_r)
        else:
            max_safe_offset = max(half_slot - relief_radius, 0.0)
        preferred_offset = opening_half + 1.0
        if min_safe_offset + 0.01 < preferred_offset < max_safe_offset - 0.01:
            x_offset = preferred_offset
        else:
            x_offset = (min_safe_offset + max_safe_offset) / 2.0
        x = geometry.center_x + x_offset
        arc_y_offset = sqrt(max(0.0, radius * radius - x_offset * x_offset))
        lower_y = geometry.lower_radius_center[1] + arc_y_offset
        upper_y = geometry.upper_radius_center[1] + arc_y_offset
        return (x, lower_y), (x, upper_y)
    x = geometry.left_x + geometry.relief_radius
    return (x, geometry.base_y), (x, geometry.top_y)


def _bind_guide_thickness_dimension_to_geometry(
    dimension: Any,
    profile: DualGuideProfile,
    geometry: Any,
) -> None:
    point_1, point_2 = _guide_thickness_geometry_points(profile, geometry)
    dimension.dxf.defpoint2 = (*point_1, 0.0)
    dimension.dxf.defpoint3 = (*point_2, 0.0)
    _set_dimension_actual_measurement(dimension, geometry.guide_thickness)


def _add_guide_thickness_dimension(
    modelspace: Any,
    profile: DualGuideProfile,
    geometry: Any,
):
    point_1, point_2 = _guide_thickness_geometry_points(profile, geometry)
    x = geometry.outer_right + 7.0
    dimension = add_linear_dimension_with_text(
        modelspace,
        point_1,
        point_2,
        (x, point_1[1]),
        (x, point_2[1]),
        format_dimension(geometry.guide_thickness),
        (x + 1.2, (point_1[1] + point_2[1]) / 2.0),
        angle=90.0,
        text_rotation=90.0,
        layer=DIMENSION_LAYER,
        include_fallback=False,
        include_native=True,
        dimstyle=TEMPLATE_DIMENSION_STYLE,
        dimension_text_height=TEMPLATE_DIMENSION_TEXT_HEIGHT,
    )
    if dimension is not None:
        _bind_guide_thickness_dimension_to_geometry(
            dimension,
            profile,
            geometry,
        )
    return dimension


def _bind_slot_base_dimension_to_geometry(
    dimension: Any,
    geometry: Any,
) -> None:
    dimension.dxf.defpoint2 = (
        geometry.center_x,
        geometry.base_y,
        0.0,
    )
    dimension.dxf.defpoint3 = (
        geometry.center_x,
        geometry.outer_bottom,
        0.0,
    )


def _bind_relief_dimension(
    doc: Any,
    dimension: Any,
    geometry: Any,
) -> None:
    center = (geometry.right_x, geometry.top_y)
    relief_angle_deg = 40.0
    ux = cos(radians(relief_angle_deg))
    uy = sin(radians(relief_angle_deg))
    target = (
        center[0] + ux * geometry.relief_radius,
        center[1] + uy * geometry.relief_radius,
    )
    rise_past_top = (geometry.outer_top - target[1]) + 4.5
    text_dist = (
        max(5.5, rise_past_top / max(uy, 1e-6))
        if (geometry.outer_top - target[1]) < 6.0
        else 5.5
    )
    leader_end = (
        target[0] + ux * (text_dist + 3.0),
        target[1] + uy * (text_dist + 3.0),
    )
    text_midpoint = (
        target[0] + ux * text_dist - uy * 0.9,
        target[1] + uy * text_dist + ux * 0.9,
    )
    dimension.dxf.defpoint = (*center, 0.0)
    dimension.dxf.defpoint4 = (*target, 0.0)
    # The archived annotation is a diameter dimension.  The release label is
    # a radius callout, so retain DXF flags but switch its base type to radius.
    dimension.dxf.dimtype = (int(dimension.dxf.dimtype) & ~0x0F) | 4
    dimension.dxf.text = f"4-R{format_dimension(geometry.relief_radius)}"
    dimension.dxf.text_midpoint = (text_midpoint[0], text_midpoint[1], 0.0)
    _set_dimension_actual_measurement(
        dimension,
        geometry.relief_radius,
    )
    # Re-render the native block after moving the definition points. Updating
    # only DIMENSION attributes leaves the archived leader and arrow in place.
    _clear_dimension_block_texts(doc, dimension)
    dimension.render()
    sync_aligned_radius_block(
        dimension,
        target,
        leader_end,
        text_midpoint,
        relief_angle_deg,
    )
    _set_dimension_block_text(doc, dimension, dimension.dxf.text)


def _select_dual_section_main_arc(
    modelspace: Any,
    radius: float,
    geometry: Any,
    *,
    upper_arc: bool,
):
    expected_center = (
        geometry.upper_radius_center if upper_arc else geometry.lower_radius_center
    )
    candidates = [
        arc
        for arc in modelspace.query('ARC[layer=="PARAM_SLOT"]')
        if abs(float(arc.dxf.radius) - radius) <= 0.01
        and abs(float(arc.dxf.center.x) - expected_center[0]) <= 0.05
        and abs(float(arc.dxf.center.y) - expected_center[1]) <= 0.05
    ]
    if not candidates:
        return None
    if upper_arc:
        # Upper R_form arcs are split by the center opening; choose the left arc
        # so the leader extends cleanly into the upper-left clear zone.
        return min(
            candidates,
            key=lambda arc: (
                float(arc.start_point.x) + float(arc.end_point.x)
            )
            / 2.0,
        )
    return candidates[0]


def _retained_arc_point(arc: Any, *, fraction: float = 0.5) -> tuple[float, float]:
    start_angle = float(arc.dxf.start_angle) % 360.0
    sweep = (float(arc.dxf.end_angle) - start_angle) % 360.0
    angle = radians((start_angle + sweep * fraction) % 360.0)
    center = arc.dxf.center
    radius = float(arc.dxf.radius)
    return (
        float(center.x) + radius * cos(angle),
        float(center.y) + radius * sin(angle),
    )


def _point_on_arc_within_tolerance(
    px: float,
    py: float,
    arc: Any,
    *,
    tolerance: float = 1e-4,
) -> bool:
    center = arc.dxf.center
    radius = float(arc.dxf.radius)
    dist_err = abs(hypot(px - float(center.x), py - float(center.y)) - radius)
    if dist_err > tolerance:
        return False
    angle = degrees(atan2(py - float(center.y), px - float(center.x))) % 360.0
    start_angle = float(arc.dxf.start_angle) % 360.0
    sweep = (float(arc.dxf.end_angle) - start_angle) % 360.0
    rel = (angle - start_angle) % 360.0
    return rel <= sweep + 0.05 or rel >= 360.0 - 0.05


def _dual_section_r_form_layout(
    arc: Any,
    geometry: Any,
    *,
    upper_arc: bool,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], float]:
    if upper_arc:
        target = _retained_arc_point(arc, fraction=0.5)
        angle_deg = 128.0
        text_rotation = -52.0
        ux = cos(radians(angle_deg))
        uy = sin(radians(angle_deg))
        rise_past_top = max(6.5 * uy, (geometry.outer_top - target[1]) + 5.2)
        text_dist = rise_past_top / max(uy, 1e-6)
        leader_len = text_dist + 3.2
    else:
        target = _retained_arc_point(arc, fraction=0.32)
        angle_deg = -128.0
        text_rotation = 52.0
        ux = cos(radians(angle_deg))
        uy = sin(radians(angle_deg))
        drop_past_bottom = max(6.5 * abs(uy), (target[1] - geometry.outer_bottom) + 5.2)
        text_dist = drop_past_bottom / max(abs(uy), 1e-6)
        leader_len = text_dist + 3.2
    leader_end = (target[0] + ux * leader_len, target[1] + uy * leader_len)
    rot_rad = radians(text_rotation)
    text_midpoint = (
        target[0] + ux * text_dist - sin(rot_rad) * 0.9,
        target[1] + uy * text_dist + cos(rot_rad) * 0.9,
    )
    return target, leader_end, text_midpoint, text_rotation


def _apply_dual_r_form_geometry(
    doc: Any,
    dimension: Any,
    arc: Any,
    radius: float,
    geometry: Any,
    *,
    upper_arc: bool,
    prefer_side: str = "right",
    keep_side_of_center: bool = False,
) -> None:
    center = (float(arc.dxf.center.x), float(arc.dxf.center.y))
    label = f"R{format_dimension(float(radius))}"
    angle_deg, arc_span = select_r_form_aligned_radial_placement(
        doc,
        doc.modelspace(),
        geometry,
        center=center,
        radius=float(radius),
        is_lower=not upper_arc,
        label=label,
        dimension=dimension,
        prefer_side=prefer_side,
        keep_side_of_center=keep_side_of_center,
        exclude_dimension=dimension,
    )
    if arc_span is None:
        arc_span = (
            float(arc.dxf.start_angle) % 360.0,
            float(arc.dxf.end_angle) % 360.0,
        )
    set_dimension_role(dimension, SECTION_R_FORM)
    build_aligned_radial_block(
        doc,
        dimension,
        center=center,
        radius=float(radius),
        angle_deg=angle_deg,
        physical_arc_span=arc_span,
        text_override=label,
    )


def _update_dual_section_r_form_dimension(
    doc: Any,
    modelspace: Any,
    dimension: Any,
    radius: float,
    geometry: Any,
    *,
    upper_arc: bool,
    prefer_side: str = "right",
    keep_side_of_center: bool = False,
) -> None:
    arc = _select_dual_section_main_arc(
        modelspace,
        radius,
        geometry,
        upper_arc=upper_arc,
    )
    if arc is None:
        _update_down_up_flat_arc_r_dimension(
            doc,
            dimension,
            radius,
            geometry,
            upper_arc=upper_arc,
            prefer_side=prefer_side,
            keep_side_of_center=keep_side_of_center,
        )
        set_dimension_role(dimension, SECTION_R_FORM)
        return
    _apply_dual_r_form_geometry(
        doc,
        dimension,
        arc,
        radius,
        geometry,
        upper_arc=upper_arc,
        prefer_side=prefer_side,
        keep_side_of_center=keep_side_of_center,
    )


def _add_dual_section_r_form_dimension(
    doc: Any,
    modelspace: Any,
    radius: float,
    geometry: Any,
    *,
    upper_arc: bool,
    prefer_side: str = "right",
    keep_side_of_center: bool = False,
):
    arc = _select_dual_section_main_arc(
        modelspace,
        radius,
        geometry,
        upper_arc=upper_arc,
    )
    if arc is None:
        return None
    center = (float(arc.dxf.center.x), float(arc.dxf.center.y))
    start_angle = float(arc.dxf.start_angle) % 360.0
    label = f"R{format_dimension(float(radius))}"
    # Match archived dual-section radial text scale (~1.0-1.5 mm) rather than 3.5 mm side scale.
    dim = modelspace.add_radius_dim(
        center=center,
        radius=radius,
        angle=start_angle,
        location=(geometry.outer_right + 4.0, geometry.outer_top),
        text=label,
        dimstyle=TEMPLATE_DIMENSION_STYLE,
        override={"dimtxt": 1.0, "dimasz": 1.0, "dimgap": 0.5, "dimexe": 1.0},
        dxfattribs={"layer": DIMENSION_LAYER},
    )
    dim.render()
    dimension = dim.dimension
    _apply_dual_r_form_geometry(
        doc,
        dimension,
        arc,
        radius,
        geometry,
        upper_arc=upper_arc,
        prefer_side=prefer_side,
        keep_side_of_center=keep_side_of_center,
    )
    return dimension


def _resync_radius_block_to_target(
    dimension: Any,
    target: tuple[float, float],
) -> None:
    doc = getattr(dimension, "doc", None)
    if (
        doc is None
        or not dimension.dxf.hasattr("geometry")
        or dimension.dxf.geometry not in doc.blocks
    ):
        return
    midpoint = (
        (float(dimension.dxf.text_midpoint.x), float(dimension.dxf.text_midpoint.y))
        if dimension.dxf.hasattr("text_midpoint")
        else (target[0] + 6.0, target[1] + 6.0)
    )
    dx = midpoint[0] - target[0]
    dy = midpoint[1] - target[1]
    dist = hypot(dx, dy)
    if dist <= 1e-6:
        ux, uy = 0.70710678, 0.70710678
        dist = 6.0
    else:
        ux, uy = dx / dist, dy / dist
    leader_end = (target[0] + ux * (dist + 2.5), target[1] + uy * (dist + 2.5))
    line_deg = degrees(atan2(uy, ux))
    text_rotation = ((line_deg + 90.0) % 180.0) - 90.0
    sync_aligned_radius_block(
        dimension,
        target,
        leader_end,
        midpoint,
        text_rotation,
        arrow_len=1.5,
    )


def _audit_dual_main_arc_sweeps(
    modelspace: Any,
    profile: DualGuideProfile,
    *,
    expected_sections: int,
) -> dict[str, Any]:
    if not isinstance(profile, TileSection):
        return {"applicable": False, "release_allowed": True}
    radius = float(profile.forming_spec.R_form)
    sweeps = [
        (float(entity.dxf.end_angle) - float(entity.dxf.start_angle)) % 360.0
        for entity in modelspace.query('ARC[layer=="PARAM_SLOT"]')
        if abs(float(entity.dxf.radius) - radius) <= 0.001
    ]
    if profile.process_type == "tile":
        per_section = 3
    elif profile.arc_side == "upper" or profile.process_type == "block_to_bread":
        per_section = 2
    else:
        per_section = 1
    expected_count = per_section * expected_sections
    valid = (
        len(sweeps) == expected_count
        and all(0.001 < sweep < 180.0 - 0.001 for sweep in sweeps)
    )
    return {
        "applicable": True,
        "process_type": profile.process_type,
        "radius": round(radius, 6),
        "expected_arc_count": expected_count,
        "actual_arc_count": len(sweeps),
        "sweeps_deg": [round(sweep, 6) for sweep in sweeps],
        "release_allowed": valid,
    }


def _add_center_opening_dimension(modelspace: Any, geometry: Any):
    """Provide a bound center-opening size if a future template lacks one."""
    dimension_y = geometry.outer_top + 5.0
    return add_linear_dimension_with_text(
        modelspace,
        (geometry.opening_left_x, geometry.outer_top),
        (geometry.opening_right_x, geometry.outer_top),
        (geometry.opening_left_x, dimension_y),
        (geometry.opening_right_x, dimension_y),
        format_dimension(geometry.center_opening),
        (geometry.center_x - 1.2, dimension_y + 1.0),
        angle=0.0,
        layer=DIMENSION_LAYER,
        include_fallback=False,
        include_native=True,
        role=SECTION_CENTER_OPENING,
        dimstyle=TEMPLATE_DIMENSION_STYLE,
        dimension_text_height=TEMPLATE_DIMENSION_TEXT_HEIGHT,
    )


def _set_vertical_dimension_measurement(dimension: Any, target: float) -> None:
    if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
        return
    p2 = dimension.dxf.defpoint2
    p3 = dimension.dxf.defpoint3
    if abs(p2.x - p3.x) <= 0.5:
        sign = 1.0 if p3.y >= p2.y else -1.0
        dimension.dxf.defpoint3 = (p3.x, p2.y + sign * target, p3.z)
        return
    if 0.1 <= abs(p3.y - p2.y) <= 10.0:
        if p3.y >= p2.y:
            dimension.dxf.defpoint2 = (p2.x, p3.y - target, p2.z)
        else:
            dimension.dxf.defpoint3 = (p3.x, p2.y - target, p3.z)


def _is_cross_section_centerline(entity: Any) -> bool:
    if entity.dxftype() != "LINE":
        return False
    if abs(float(entity.dxf.start.x) - float(entity.dxf.end.x)) > 0.001:
        return False
    return 3200.0 <= float(entity.dxf.start.x) <= 3300.0 and float(entity.dxf.start.distance(entity.dxf.end)) > 30.0


def _is_side_centerline(entity: Any) -> bool:
    return entity.dxftype() == "LINE" and entity.dxf.layer == "3中心线层"


def _is_side_cavity_line(entity: Any) -> bool:
    if entity.dxftype() != "LINE":
        return False
    if abs(float(entity.dxf.start.y) - float(entity.dxf.end.y)) > 0.001:
        return False
    if min(float(entity.dxf.start.x), float(entity.dxf.end.x)) < 3300.0:
        return False
    linetype = str(entity.dxf.linetype).upper()
    layer = str(entity.dxf.layer)
    return linetype == "DASHED" or "虚线" in layer


def _is_side_derived_line(entity: Any) -> bool:
    if entity.dxftype() != "LINE":
        return False
    if abs(float(entity.dxf.start.y) - float(entity.dxf.end.y)) > 0.001:
        return False
    if min(float(entity.dxf.start.x), float(entity.dxf.end.x)) < 3300.0:
        return False
    if int(entity.dxf.color) != 3:
        return False
    y = float(entity.dxf.start.y)
    return any(
        bottom + 1.0 < y < top - 1.0
        for bottom, top in (
            (-119.995, -92.995),
            (-215.629, -188.629),
            (-504.684, -477.684),
        )
    )


def _is_side_template_entity(entity: Any) -> bool:
    if (
        entity.dxftype() == "ARC"
        and float(entity.dxf.center.x) > 3300.0
        and abs(float(entity.dxf.radius) - DEFAULT_WHEEL_RADIUS) <= 0.001
    ):
        return True
    if entity.dxftype() == "LINE":
        x_values = (float(entity.dxf.start.x), float(entity.dxf.end.x))
        y_values = (float(entity.dxf.start.y), float(entity.dxf.end.y))
        return min(x_values) > 3300.0 and max(y_values) < -10.0
    return False


def _find_r80_arc_for_center(
    modelspace: Any,
    center_x: float,
    top_y: float,
    wheel_radius: float,
):
    candidates = [
        entity
        for entity in modelspace.query('ARC[layer=="SIDE_TEMPLATE"]')
        if _matches_source_or_target_wheel_radius(
            float(entity.dxf.radius),
            wheel_radius,
        )
        and abs(float(entity.dxf.center.x) - center_x) <= 0.02
        and float(entity.dxf.center.y) > top_y
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda entity: (
            max(
                abs(float(entity.start_point.y) - top_y),
                abs(float(entity.end_point.y) - top_y),
            ),
            abs((float(entity.dxf.center.y) - float(entity.dxf.radius)) - top_y),
        ),
    )


def _nearest_r80_crown_for_dimension(
    modelspace: Any,
    dimension: Any,
    wheel_radius: float,
) -> tuple[float, float, float] | None:
    if get_dimension_role(dimension) in SECTION_DIMENSION_ROLES:
        return None
    if not _dimension_in_dual_side_region(dimension):
        return None
    if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
        return None
    p2 = dimension.dxf.defpoint2
    p3 = dimension.dxf.defpoint3
    candidates = []
    for arc in modelspace.query('ARC[layer=="SIDE_TEMPLATE"]'):
        if float(arc.dxf.center.x) < 3310.0:
            continue
        if abs(float(arc.dxf.radius) - wheel_radius) > 0.001:
            continue
        for crown_y in (
            float(arc.dxf.center.y) - float(arc.dxf.radius),
            float(arc.dxf.center.y) + float(arc.dxf.radius),
        ):
            p2_score = abs(float(p2.x) - float(arc.dxf.center.x)) + abs(float(p2.y) - crown_y)
            p3_score = abs(float(p3.x) - float(arc.dxf.center.x)) + abs(float(p3.y) - crown_y)
            # The controlled opening can move an R80 crown by several mm.
            # Match by side-view station (x) first, then rebind the dimension
            # to the new crown instead of retaining the template's old point.
            if min(abs(float(p2.x) - float(arc.dxf.center.x)), abs(float(p3.x) - float(arc.dxf.center.x))) > 60.0:
                continue
            surface_y = float(p3.y) if p2_score <= p3_score else float(p2.y)
            candidates.append(
                (
                    min(p2_score, p3_score),
                    float(arc.dxf.center.x),
                    crown_y,
                    surface_y,
                )
            )
    if not candidates:
        return None
    _, crown_x, crown_y, surface_y = min(candidates, key=lambda item: item[0])
    return crown_x, crown_y, surface_y


def _r80_arc_at_crown(
    modelspace: Any,
    crown_x: float,
    crown_y: float,
    wheel_radius: float,
):
    candidates = [
        arc
        for arc in modelspace.query('ARC[layer=="SIDE_TEMPLATE"]')
        if abs(float(arc.dxf.radius) - wheel_radius) <= 0.001
        and abs(float(arc.dxf.center.x) - crown_x) <= 0.001
        and abs(_r80_expected_crown_y(arc) - crown_y) <= 0.001
    ]
    return candidates[0] if candidates else None


def _bind_dimension_to_wheel_crown(dimension: Any, crown_x: float, crown_y: float, top_y: float) -> None:
    if dimension.dxf.hasattr("defpoint2"):
        p2 = dimension.dxf.defpoint2
        dimension.dxf.defpoint2 = (crown_x, crown_y, p2.z)
    if dimension.dxf.hasattr("defpoint3"):
        p3 = dimension.dxf.defpoint3
        dimension.dxf.defpoint3 = (
            crown_x,
            top_y,
            p3.z,
        )


def _side_view_dimension_audit(
    modelspace: Any,
    wheel_radius: float,
) -> list[dict[str, Any]]:
    audit = []
    for arc in sorted(
        [
            entity
            for entity in modelspace.query("ARC")
            if abs(float(entity.dxf.radius) - wheel_radius) <= 0.001
            and entity.dxf.layer == SIDE_TEMPLATE_LAYER
        ],
        key=lambda entity: (float(entity.dxf.center.y), float(entity.dxf.center.x)),
    ):
        wheel_center = (round(float(arc.dxf.center.x), 3), round(float(arc.dxf.center.y), 3))
        wheel_radius = round(float(arc.dxf.radius), 3)
        crown_y = _r80_expected_crown_y(arc)
        crown = (round(float(arc.dxf.center.x), 3), round(crown_y, 3))
        dimension = _dimension_bound_to_crown(modelspace, crown)
        dimension_defpoint = None
        datum_defpoint = None
        measured_value = None
        is_bound = False
        if dimension is not None:
            p2 = dimension.dxf.defpoint2
            p3 = dimension.dxf.defpoint3
            d2 = abs(float(p2.x) - crown[0]) + abs(float(p2.y) - crown[1])
            d3 = abs(float(p3.x) - crown[0]) + abs(float(p3.y) - crown[1])
            crown_pt, datum_pt = (p2, p3) if d2 <= d3 else (p3, p2)
            dimension_defpoint = (round(float(crown_pt.x), 3), round(float(crown_pt.y), 3))
            datum_defpoint = (round(float(datum_pt.x), 3), round(float(datum_pt.y), 3))
            measured_value = round(float(dimension.get_measurement()), 3)
            is_bound = (
                abs(dimension_defpoint[0] - crown[0]) <= 0.001
                and abs(dimension_defpoint[1] - crown[1]) <= 0.001
                and abs(datum_defpoint[0] - crown[0]) <= 0.001
            )
        audit.append(
            {
                "wheel_center": list(wheel_center),
                "wheel_radius": wheel_radius,
                "expected_wheel_crown_point": list(crown),
                "dimension_defpoint": list(dimension_defpoint) if dimension_defpoint is not None else None,
                "datum_defpoint": list(datum_defpoint) if datum_defpoint is not None else None,
                "measured_value": measured_value,
                "is_bound_to_wheel_crown": is_bound,
            }
        )
    return audit


def _dimension_has_valid_concentric_extension_arc(
    doc: Any,
    dimension: Any,
    physical_arc: Any,
    *,
    tolerance: float = 0.01,
) -> bool:
    if doc is None or not dimension.dxf.hasattr("geometry"):
        return False
    bname = dimension.dxf.geometry
    if not bname or bname not in doc.blocks:
        return False
    center = physical_arc.dxf.center
    cx, cy = float(center.x), float(center.y)
    radius = float(physical_arc.dxf.radius)
    dp4 = dimension.dxf.defpoint4
    px, py = float(dp4.x), float(dp4.y)
    if abs(hypot(px - cx, py - cy) - radius) > tolerance:
        return False
    phys_start = float(physical_arc.dxf.start_angle) % 360.0
    phys_end = float(physical_arc.dxf.end_angle) % 360.0
    dp4_angle = degrees(atan2(py - cy, px - cx)) % 360.0
    ang_tol_deg = degrees(0.02 / max(radius, 1e-6))

    def _ang_diff(a: float, b: float) -> float:
        d = abs((a - b) % 360.0)
        return min(d, 360.0 - d)

    def _on_arc(ang: float, s: float, e: float) -> bool:
        sw = (e - s) % 360.0
        rel = (ang - s) % 360.0
        return rel <= sw + ang_tol_deg or rel >= 360.0 - ang_tol_deg

    for ent in doc.blocks[bname]:
        if ent.dxftype() != "ARC":
            continue
        ec = ent.dxf.center
        if hypot(float(ec.x) - cx, float(ec.y) - cy) > tolerance:
            continue
        if abs(float(ent.dxf.radius) - radius) > tolerance:
            continue
        es = float(ent.dxf.start_angle) % 360.0
        ee = float(ent.dxf.end_angle) % 360.0
        if not _on_arc(dp4_angle, es, ee):
            continue
        if _ang_diff(ee, phys_start) <= ang_tol_deg or _ang_diff(es, phys_end) <= ang_tol_deg:
            return True
    return False


def _r80_radius_dimension_audit(
    modelspace: Any,
    wheel_radius: float,
) -> list[dict[str, Any]]:
    arcs = [
        entity
        for entity in modelspace.query('ARC[layer=="SIDE_TEMPLATE"]')
        if abs(float(entity.dxf.radius) - wheel_radius) <= 0.001
        and float(entity.dxf.center.x) >= 3310.0
    ]
    audit = []
    for dimension in modelspace.query("DIMENSION"):
        role = get_dimension_role(dimension)
        if role in SECTION_DIMENSION_ROLES:
            continue
        if role != WHEEL_RADIUS and not _dimension_in_dual_side_region(dimension):
            continue
        if not (
            dimension.dxf.hasattr("defpoint")
            and dimension.dxf.hasattr("defpoint4")
        ):
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if abs(measurement - wheel_radius) > 0.01 or not arcs:
            continue
        center = dimension.dxf.defpoint
        target = dimension.dxf.defpoint4
        arc = min(
            arcs,
            key=lambda entity: hypot(
                float(entity.dxf.center.x) - float(center.x),
                float(entity.dxf.center.y) - float(center.y),
            ),
        )
        cx, cy = float(arc.dxf.center.x), float(arc.dxf.center.y)
        r = float(arc.dxf.radius)
        center_error = hypot(float(center.x) - cx, float(center.y) - cy)
        tx, ty = float(target.x), float(target.y)
        radial_error = abs(hypot(tx - cx, ty - cy) - r)
        on_physical_arc = _point_on_arc_within_tolerance(tx, ty, arc, tolerance=0.001)
        on_extension_arc = (
            not on_physical_arc
            and center_error <= 0.01
            and _dimension_has_valid_concentric_extension_arc(
                modelspace.doc,
                dimension,
                arc,
                tolerance=0.01,
            )
        )
        if on_physical_arc:
            error = max(center_error, radial_error)
            bound = error <= 0.001
        elif on_extension_arc:
            error = max(center_error, radial_error)
            bound = error <= 0.01
        else:
            # Clamp to nearest physical arc endpoint for diagnostic error reporting.
            p_start = (float(arc.start_point.x), float(arc.start_point.y))
            p_end = (float(arc.end_point.x), float(arc.end_point.y))
            endpoint_err = min(
                hypot(tx - p_start[0], ty - p_start[1]),
                hypot(tx - p_end[0], ty - p_end[1]),
            )
            error = max(center_error, endpoint_err)
            bound = False
        expected = (
            cx,
            _r80_expected_crown_y(arc),
        )
        audit.append(
            {
                "dimension_handle": dimension.dxf.handle,
                "expected_wheel_crown_point": [
                    round(expected[0], 3),
                    round(expected[1], 3),
                ],
                "radius_target_point": [
                    round(tx, 3),
                    round(ty, 3),
                ],
                "point_error": round(error, 6),
                "is_bound_to_wheel_crown": bound,
            }
        )
    return audit


def _deduplicate_exact_side_cavity_lines(modelspace: Any) -> list[str]:
    seen: set[tuple[tuple[float, float], tuple[float, float]]] = set()
    removed: list[str] = []
    for entity in list(modelspace.query("LINE")):
        if entity.dxf.layer != SIDE_CAVITY_LAYER:
            continue
        start = (
            round(float(entity.dxf.start.x), 6),
            round(float(entity.dxf.start.y), 6),
        )
        end = (
            round(float(entity.dxf.end.x), 6),
            round(float(entity.dxf.end.y), 6),
        )
        key = tuple(sorted((start, end)))
        if key in seen:
            removed.append(str(entity.dxf.handle))
            modelspace.delete_entity(entity)
            continue
        seen.add(key)
    return removed


def _delete_side_cavity_lines_in_bounds(
    modelspace: Any,
    bounds: tuple[float, float, float, float],
) -> None:
    x_min, x_max, bottom_y, top_y = bounds
    for entity in list(modelspace.query("LINE")):
        if entity.dxf.layer != SIDE_CAVITY_LAYER:
            continue
        if abs(float(entity.dxf.start.y) - float(entity.dxf.end.y)) > 0.001:
            continue
        center_x = (
            float(entity.dxf.start.x) + float(entity.dxf.end.x)
        ) / 2.0
        y = float(entity.dxf.start.y)
        if (
            x_min - 0.001 <= center_x <= x_max + 0.001
            and bottom_y - 2.0 <= y <= top_y + 10.0
        ):
            modelspace.delete_entity(entity)


def _subtract_horizontal_gaps(
    start_x: float,
    end_x: float,
    gaps: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    segments = [(start_x, end_x)]
    for gap_start, gap_end in sorted(gaps):
        next_segments = []
        for segment_start, segment_end in segments:
            if gap_end <= segment_start or gap_start >= segment_end:
                next_segments.append((segment_start, segment_end))
                continue
            if segment_start < gap_start:
                next_segments.append((segment_start, gap_start))
            if gap_end < segment_end:
                next_segments.append((gap_end, segment_end))
        segments = next_segments
    return [
        (segment_start, segment_end)
        for segment_start, segment_end in segments
        if segment_end - segment_start > 0.001
    ]


def _release_side_dimensions_match_report(modelspace: Any, audit: list[dict[str, Any]]) -> bool:
    return bool(audit) and all(item["is_bound_to_wheel_crown"] and item["measured_value"] is not None for item in audit)


def _dimension_block_texts(doc: Any, dimension: Any) -> list[str]:
    if not dimension.dxf.hasattr("geometry") or dimension.dxf.geometry not in doc.blocks:
        return []
    texts = []
    for entity in doc.blocks[dimension.dxf.geometry]:
        if entity.dxftype() == "TEXT":
            texts.append(entity.dxf.text)
        elif entity.dxftype() == "MTEXT":
            texts.append(entity.text)
    return texts


def _clear_dimension_block_texts(doc: Any, dimension: Any) -> None:
    if not dimension.dxf.hasattr("geometry") or dimension.dxf.geometry not in doc.blocks:
        return
    for entity in doc.blocks[dimension.dxf.geometry]:
        if entity.dxftype() == "TEXT":
            entity.dxf.text = ""
        elif entity.dxftype() == "MTEXT":
            entity.text = ""


def _release_legacy_side_dimension_residuals(doc: Any, modelspace: Any) -> list[dict[str, Any]]:
    residuals = []
    for dimension in modelspace.query("DIMENSION"):
        text = dimension.dxf.text if dimension.dxf.hasattr("text") else ""
        block_texts = _dimension_block_texts(doc, dimension)
        for value in [text, *block_texts]:
            if value == "4.29":
                residuals.append(
                    {
                        "handle": dimension.dxf.handle,
                        "text": value,
                        "dimension_text": text,
                        "block_texts": block_texts,
                    }
                )
    return residuals


def _dimension_bound_to_crown(modelspace: Any, crown: tuple[float, float]):
    candidates = []
    for dimension in modelspace.query("DIMENSION"):
        if not (dimension.dxf.hasattr("defpoint2") and dimension.dxf.hasattr("defpoint3")):
            continue
        try:
            measurement = float(dimension.get_measurement())
        except Exception:
            continue
        if not (0.1 <= measurement <= 20.0):
            continue
        p2 = dimension.dxf.defpoint2
        p3 = dimension.dxf.defpoint3
        dist = min(
            abs(float(p2.x) - crown[0]) + abs(float(p2.y) - crown[1]),
            abs(float(p3.x) - crown[0]) + abs(float(p3.y) - crown[1]),
        )
        candidates.append((dist, dimension))
    if not candidates:
        return None
    distance, dimension = min(candidates, key=lambda item: item[0])
    return dimension if distance <= 0.01 else None


def _angle_deg(dx: float, dy: float) -> float:
    from math import atan2

    return degrees(atan2(dy, dx)) % 360.0


def _sections_are_synchronized(sections: list[dict[str, Any]]) -> bool:
    if len(sections) != 2:
        return False
    keys = ("slot_width", "guide_thickness", "slot_depth", "relief")
    return all(sections[0][key] == sections[1][key] for key in keys) and sections[0].get(
        "section_profile"
    ) == sections[1].get("section_profile")


def _same_section_value(sections: list[dict[str, Any]], key: str) -> bool:
    return len(sections) == 2 and sections[0][key] == sections[1][key]


def _same_section_profile_value(sections: list[dict[str, Any]], key: str) -> bool:
    return (
        len(sections) == 2
        and sections[0].get("section_profile", {}).get(key)
        == sections[1].get("section_profile", {}).get(key)
    )


def _r80_expected_crown_y(arc: Any) -> float:
    midpoint = ((float(arc.dxf.start_angle) + float(arc.dxf.end_angle)) / 2.0) % 360.0
    if 0.0 <= midpoint <= 180.0:
        return float(arc.dxf.center.y) + float(arc.dxf.radius)
    return float(arc.dxf.center.y) - float(arc.dxf.radius)


def _horizontal_internal_y_values(
    modelspace: Any,
    x_min: float,
    x_max: float,
    bottom_y: float,
    top_y: float,
) -> tuple[float, ...]:
    values = []
    for entity in modelspace.query("LINE"):
        if abs(float(entity.dxf.start.y) - float(entity.dxf.end.y)) > 0.001:
            continue
        y = float(entity.dxf.start.y)
        cx = (float(entity.dxf.start.x) + float(entity.dxf.end.x)) / 2.0
        if x_min - 0.001 <= cx <= x_max + 0.001 and bottom_y + 0.5 < y < top_y - 0.5:
            values.append(round(y, 3))
    return tuple(sorted(set(values)))


def _nearest_value(values: tuple[float, ...], target: float) -> float | None:
    if not values:
        return None
    return min(values, key=lambda value: abs(value - target))


def _find_lower_r80_arc_for_center(
    modelspace: Any,
    center_x: float,
    bottom_y: float,
    wheel_radius: float,
):
    candidates = [
        entity
        for entity in modelspace.query('ARC[layer=="SIDE_TEMPLATE"]')
        if _matches_source_or_target_wheel_radius(
            float(entity.dxf.radius),
            wheel_radius,
        )
        and abs(float(entity.dxf.center.x) - center_x) <= 0.02
        and float(entity.dxf.center.y) < bottom_y
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda entity: (
            max(
                abs(float(entity.start_point.y) - bottom_y),
                abs(float(entity.end_point.y) - bottom_y),
            ),
            abs((float(entity.dxf.center.y) + float(entity.dxf.radius)) - bottom_y),
        ),
    )


def _replace_lower_surface_connector(
    entity: Any,
    center_x: float,
    surface_y: float,
    center_y: float,
    radius: float,
) -> None:
    half_chord = sqrt(max(0.0, radius * radius - (surface_y - center_y) ** 2))
    for attr in ("start", "end"):
        point = getattr(entity.dxf, attr)
        distance = float(point.x) - center_x
        if 8.0 <= abs(distance) <= 70.0:
            target_x = center_x - half_chord if distance < 0 else center_x + half_chord
            entity.dxf.set(attr, (target_x, point.y, point.z))


def _matches_source_or_target_wheel_radius(
    entity_radius: float,
    target_radius: float,
) -> bool:
    return (
        abs(entity_radius - DEFAULT_WHEEL_RADIUS) <= 0.001
        or abs(entity_radius - target_radius) <= 0.001
    )


def _split_lower_cavity_line(entity: Any, center_x: float, opening: float) -> None:
    if opening <= 0.0:
        return
    left_gap = center_x - opening / 2.0
    right_gap = center_x + opening / 2.0
    start = entity.dxf.start
    end = entity.dxf.end
    min_x = min(float(start.x), float(end.x))
    max_x = max(float(start.x), float(end.x))
    if max_x < center_x:
        if start.x <= end.x:
            entity.dxf.end = (left_gap, end.y, end.z)
        else:
            entity.dxf.start = (left_gap, start.y, start.z)
    elif min_x > center_x:
        if start.x <= end.x:
            entity.dxf.start = (right_gap, start.y, start.z)
        else:
            entity.dxf.end = (right_gap, end.y, end.z)


def _dimension_in_dual_side_region(dimension: Any) -> bool:
    """Identify dual-guide side-view dimensions by X coordinate region, never radius."""
    if str(dimension.dxf.get("layer", "")) == SIDE_DIMENSION_LAYER:
        return True
    for attr in ("defpoint4", "defpoint2", "defpoint3", "defpoint"):
        if dimension.dxf.hasattr(attr):
            point = dimension.dxf.get(attr)
            return float(point.x) >= 3310.0
    return False


def _dimension_is_in_dual_cross_section(dimension: Any) -> bool:
    points = []
    for attr in ("defpoint", "defpoint2", "defpoint3", "defpoint4", "text_midpoint"):
        if dimension.dxf.hasattr(attr):
            point = dimension.dxf.get(attr)
            points.append((float(point.x), float(point.y)))
    if not points:
        return False
    center_x = sum(point[0] for point in points) / len(points)
    center_y = sum(point[1] for point in points) / len(points)
    return 3180.0 <= center_x <= 3290.0 and -230.0 <= center_y <= -70.0


def _clearance_formula(base: float, clearance: float, raw: float, result: float) -> str:
    """Show unrounded inputs and make any change to machining precision explicit."""
    def exact(value: float) -> str:
        number = Decimal(str(value))
        return format(number, "f") if number.as_tuple().exponent < -2 else format_dimension(value)

    formula = f"{exact(base)} + {exact(clearance)} = {exact(raw)}"
    if raw != result:
        formula += f" → {format_dimension(result)}"
    return formula


def _format_compact_decimal(value: float) -> str:
    return format_dimension(value)


def _text_matches_number(text: str, expected: float) -> bool:
    try:
        return abs(float(text) - expected) <= 0.001
    except (TypeError, ValueError):
        return False


def _public_section_result(section: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in section.items() if key != "geometry"}


def _artifact_filenames(artifact_stem: str | None) -> dict[str, str]:
    if artifact_stem is None:
        return {
            "debug_dxf": "debug.dxf",
            "release_dxf": "release.dxf",
            "release_candidate_dxf": "release.candidate.dxf",
            "report_json": "report.json",
            "dimension_audit_json": "dimension_definition_point_audit.json",
        }
    return {
        "debug_dxf": f"{artifact_stem}（调试）.dxf",
        "release_dxf": f"{artifact_stem}.dxf",
        "release_candidate_dxf": f"{artifact_stem}（正式候选）.dxf",
        "report_json": f"{artifact_stem}_report.json",
        "dimension_audit_json": f"{artifact_stem}_dimension_definition_point_audit.json",
    }


def _machine_template_payload(template: MachineTemplate) -> dict[str, Any]:
    return {
        "machine_id": template.machine_id,
        "machine_name": template.machine_name,
        "dual_section_mode": template.dual_section_mode,
        "guide_section_1": _guide_section_payload(template.guide_section_1),
        "guide_section_2": _guide_section_payload(template.guide_section_2),
        "assembly_side_bounds": template.assembly_side_bounds,
        "assembly_side_centerline_x_values": template.assembly_side_centerline_x_values,
        "fixed_geometry": asdict(template.fixed_geometry),
    }


def _guide_section_payload(section: GuideSectionInstance) -> dict[str, Any]:
    return {
        "section_id": section.section_id,
        "center": section.center,
        "anchor": {
            "left": section.anchor.left,
            "right": section.anchor.right,
            "bottom": section.anchor.bottom,
            "top": section.anchor.top,
            "slot_center_x": section.anchor.slot_center_x,
        },
        "fixed_spans": section.fixed_spans,
        "side_bounds": section.side_bounds,
        "side_centerline_x_values": section.side_centerline_x_values,
        "wheel_positions": section.wheel_positions,
    }
