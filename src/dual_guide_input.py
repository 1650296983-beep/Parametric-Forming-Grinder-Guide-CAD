from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .block_geometry import (
    BlockGuideSection,
    build_block_guide_section,
    validate_section_cavity_geometry,
)
from .geometry import (
    TileSection,
    build_block_to_tile_section,
    build_tile_section,
)
from .global_rules import (
    BLOCK_THICKNESS_CLEARANCE,
    default_thickness_clearance,
    process_options_from_mapping,
)
from .groove_profile import determine_groove_profile, normalize_shape
from .guide_design_input import (
    _block_to_tile_slot_base_height,
    _legacy_finished_shape,
    _legacy_pre_grinding_shape,
    _machine_first_wheel_side,
    _normalize_dual_spec_input,
    _parse_finished_spec,
    _validate_explicit_metadata,
    machine_template_rules,
    side_vector_in_template,
)
from .machine_config import MachineConfig
from .spec_parser import (
    BlockSpec,
    FinishedSpec,
    parse_block_spec,
    parse_company_tile_spec,
    parse_relief_spec,
)


@dataclass(frozen=True)
class DualGuideInputDecision:
    finished_product_spec: str
    pre_grinding_spec: str
    finished_product_shape: str
    pre_grinding_shape: str
    guide_profile_source: str
    final_section_profile_type: str
    R_form_source: str
    process_options: dict[str, Any]
    arc_center_side: str | None = None
    dimension_source: dict[str, str] | None = None
    finished_spec_order: str | None = None
    groove_profile: str | None = None
    wheel_sequence: tuple[str, ...] = ()
    first_wheel_side: str | None = None
    arc_side: str | None = None
    arc_radius: float | None = None
    first_wheel_vector: tuple[float, float] | None = None
    arc_center_vector: tuple[float, float] | None = None
    template_coordinate_system: str | None = None
    confidence: str = "high"
    warnings: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "finished_product_spec": self.finished_product_spec,
            "finished_spec": self.finished_product_spec,
            "pre_grinding_spec": self.pre_grinding_spec,
            "finished_product_shape": self.finished_product_shape,
            "pre_grinding_shape": self.pre_grinding_shape,
            "product_shape_before": normalize_shape(self.pre_grinding_shape),
            "product_shape_after": normalize_shape(self.finished_product_shape),
            "guide_profile_source": self.guide_profile_source,
            "final_section_profile_type": self.final_section_profile_type,
            "R_form_source": self.R_form_source,
            "process_options": dict(self.process_options),
            "arc_center_side": self.arc_center_side,
            "dimension_source": dict(self.dimension_source or {}),
            "confidence": self.confidence,
            "warnings": list(self.warnings),
        }
        if self.finished_spec_order is not None:
            payload["finished_spec_order"] = self.finished_spec_order
        if self.groove_profile is not None:
            payload["groove_profile"] = self.groove_profile
        if self.wheel_sequence:
            payload["wheel_sequence"] = list(self.wheel_sequence)
        if self.first_wheel_side is not None:
            payload["first_wheel_side"] = self.first_wheel_side
        if self.arc_side is not None:
            payload["arc_side"] = self.arc_side
        if self.arc_radius is not None:
            payload["arc_radius"] = self.arc_radius
        if self.first_wheel_vector is not None:
            payload["first_wheel_vector"] = list(self.first_wheel_vector)
        if self.arc_center_vector is not None:
            payload["arc_center_vector"] = list(self.arc_center_vector)
        if self.template_coordinate_system is not None:
            payload["template_coordinate_system"] = self.template_coordinate_system
        return payload


def _dual_slot_base_height(
    thickness_mid: float,
    thickness_clearance_mid: float,
    machine: MachineConfig,
) -> float:
    if machine.side_layout.block_side_mode != "fixed_top_gap":
        return machine.section_slot_base_height
    top_gap = machine.side_layout.block_fixed_top_gap
    if top_gap is None:
        raise ValueError("fixed_top_gap block side-view mode requires block_fixed_top_gap.")
    return 27.0 - float(top_gap) - (float(thickness_mid) + float(thickness_clearance_mid))


def build_dual_guide_profile_from_input(
    input_data: dict[str, Any],
    machine: MachineConfig,
) -> tuple[
    FinishedSpec,
    FinishedSpec | BlockSpec,
    TileSection | BlockGuideSection,
    DualGuideInputDecision,
]:
    normalized = _normalize_dual_spec_input(input_data)
    required = (
        "finished_spec",
        "pre_grinding_spec",
        "product_shape_after",
        "product_shape_before",
    )
    missing = [key for key in required if not normalized.get(key)]
    if missing:
        raise ValueError(
            "Dual-guide input requires explicit fields: " + ", ".join(missing)
        )

    finished_raw = str(normalized["finished_spec"])
    pre_grinding_raw = str(normalized["pre_grinding_spec"])
    finished_shape = _legacy_finished_shape(str(normalized["product_shape_after"]))
    pre_grinding_shape = _legacy_pre_grinding_shape(
        str(normalized["product_shape_before"])
    )
    requested_profile_source = normalized.get("guide_profile_source")
    if requested_profile_source is not None:
        requested_profile_source = str(requested_profile_source)
    first_wheel_side = (
        str(normalized["first_wheel_side"]).strip().lower()
        if normalized.get("first_wheel_side") is not None
        else _machine_first_wheel_side(machine)
    )
    _validate_explicit_metadata(
        normalized,
        machine,
        finished_shape,
        pre_grinding_shape,
        first_wheel_side,
    )

    relief = parse_relief_spec(str(normalized.get("relief", "4-1")))
    process_options = process_options_from_mapping(normalized)

    pre_grinding_spec = (
        parse_block_spec(pre_grinding_raw)
        if pre_grinding_shape == "block"
        else parse_company_tile_spec(pre_grinding_raw)
    )
    finished_spec, finished_spec_order = _parse_finished_spec(
        finished_raw,
        finished_shape,
        normalized.get("finished_spec_order"),
        pre_grinding_spec,
    )
    radii = (
        (finished_spec.R_outer_finished,)
        if finished_shape == "bread"
        else (
            finished_spec.R_outer_finished,
            finished_spec.R_inner_finished,
        )
    )
    groove = determine_groove_profile(
        product_shape_before=pre_grinding_shape,
        product_shape_after=finished_shape,
        finished_radius_count=len(radii),
        machine_type=machine.machine_id,
        guide_rail_type=machine.guide_type,
        wheel_sequence=machine.wheel_positions,
        template_rules=machine_template_rules(machine),
        finished_radii=radii,
        first_wheel_side=first_wheel_side,
    )
    if groove.groove_profile == "manual_review" or groove.guide_profile_source is None:
        raise ValueError("; ".join(groove.warnings) or "Invalid explicit dual-guide rule combination.")

    accepted_sources = {groove.guide_profile_source}
    if pre_grinding_shape == "block" and finished_shape == "bread":
        accepted_sources.add("pre_grinding_spec")
    if requested_profile_source is not None and requested_profile_source not in accepted_sources:
        raise ValueError(
            "guide_profile_source conflicts with the centralized groove decision: "
            f"expected '{groove.guide_profile_source}'."
        )

    first_vector = side_vector_in_template(first_wheel_side, machine)
    arc_center_vector = (
        side_vector_in_template(groove.arc_center_side, machine)
        if groove.arc_center_side is not None
        else None
    )

    if pre_grinding_shape == "block":
        if not isinstance(pre_grinding_spec, BlockSpec):
            raise TypeError("block pre-grinding input must parse as BlockSpec.")
        thickness_clearance = (
            process_options.thickness_clearance_override
            or BLOCK_THICKNESS_CLEARANCE
        )
        if finished_shape == "bread":
            if abs(pre_grinding_spec.length - finished_spec.length) > 0.01:
                raise ValueError(
                    "方块成型磨前长度必须与成品长度一致（误差不得超过 0.01 mm）。"
                )
            slot_reference = str(normalized.get("slot_reference", "width"))
            profile = build_block_guide_section(
                pre_grinding_spec,
                relief=relief,
                slot_reference=slot_reference,
                slot_clearance=process_options.slot_clearance_override,
                outer_width=machine.section_outer_width,
                thickness_clearance_mid=thickness_clearance,
                slot_base_height=_dual_slot_base_height(
                    pre_grinding_spec.thickness_mid,
                    thickness_clearance,
                    machine,
                ),
                center_opening=machine.section_center_opening,
                finished_spec=finished_spec,
                process_type="block_to_bread_rectangular",
            )
            validate_section_cavity_geometry(profile, machine)
            decision = DualGuideInputDecision(
                finished_product_spec=finished_raw,
                pre_grinding_spec=pre_grinding_raw,
                finished_product_shape=finished_shape,
                pre_grinding_shape=pre_grinding_shape,
                guide_profile_source=groove.guide_profile_source,
                final_section_profile_type="rectangular_block",
                R_form_source="finished_product_target_only_not_guide_profile",
                process_options=asdict(process_options),
                dimension_source=dict(groove.dimension_source),
                finished_spec_order=finished_spec_order,
                groove_profile=groove.groove_profile,
                wheel_sequence=machine.wheel_positions,
                first_wheel_side=first_wheel_side,
                arc_side=groove.arc_side,
                arc_radius=groove.arc_radius,
                first_wheel_vector=first_vector,
                arc_center_vector=arc_center_vector,
                template_coordinate_system=machine.template_coordinate_system,
                confidence=groove.confidence,
                warnings=groove.warnings,
            )
            return finished_spec, pre_grinding_spec, profile, decision

        if groove.arc_side not in {"upper", "lower"}:
            raise ValueError(
                "Dual-guide flat-arc geometry requires an upper or lower first wheel."
            )
        profile = build_block_to_tile_section(
            finished_spec,
            pre_grinding_spec,
            relief=relief,
            thickness_clearance_mid=thickness_clearance,
            tolerance_slot_clearance=process_options.slot_clearance_override,
            outer_width=machine.section_outer_width,
            slot_base_height=_block_to_tile_slot_base_height(
                pre_grinding_spec,
                machine,
                thickness_clearance,
            ),
            center_opening=machine.section_center_opening,
            arc_side=groove.arc_side,
            arc_center_side=groove.arc_center_side,
            forming_radius=groove.arc_radius,
        )
        validate_section_cavity_geometry(profile, machine)
        decision = DualGuideInputDecision(
            finished_product_spec=finished_raw,
            pre_grinding_spec=pre_grinding_raw,
            finished_product_shape=finished_shape,
            pre_grinding_shape=pre_grinding_shape,
            guide_profile_source=groove.guide_profile_source,
            final_section_profile_type=f"flat_arc_{groove.arc_side}_big_r_block_preform",
            R_form_source="max(finished_product_R_outer, finished_product_R_inner)",
            process_options=asdict(process_options),
            arc_center_side=groove.arc_center_side,
            dimension_source=dict(groove.dimension_source),
            finished_spec_order=finished_spec_order,
            groove_profile=groove.groove_profile,
            wheel_sequence=machine.wheel_positions,
            first_wheel_side=first_wheel_side,
            arc_side=groove.arc_side,
            arc_radius=groove.arc_radius,
            first_wheel_vector=first_vector,
            arc_center_vector=arc_center_vector,
            template_coordinate_system=machine.template_coordinate_system,
            confidence=groove.confidence,
            warnings=groove.warnings,
        )
        return finished_spec, pre_grinding_spec, profile, decision

    if not isinstance(pre_grinding_spec, FinishedSpec):
        raise TypeError("same_r_tile pre-grinding input must parse as FinishedSpec.")
    if abs(
        pre_grinding_spec.R_outer_finished
        - pre_grinding_spec.R_inner_finished
    ) > 1e-9:
        raise ValueError(
            "pre_grinding_shape='same_r_tile' requires equal pre-grinding radii."
        )
    same_r_thickness_clearance = (
        process_options.thickness_clearance_override
        or default_thickness_clearance(
            "same_r_tile",
            pre_grinding_spec.chord_width,
        )
    )
    profile = build_tile_section(
        pre_grinding_spec,
        relief=relief,
        thickness_clearance_mid=same_r_thickness_clearance,
        tolerance_slot_clearance=process_options.slot_clearance_override,
        outer_width=machine.section_outer_width,
        slot_base_height=_dual_slot_base_height(
            pre_grinding_spec.preform_thickness_mid,
            same_r_thickness_clearance,
            machine,
        ),
        center_opening=machine.section_center_opening,
    )
    validate_section_cavity_geometry(profile, machine)
    decision = DualGuideInputDecision(
        finished_product_spec=finished_raw,
        pre_grinding_spec=pre_grinding_raw,
        finished_product_shape=finished_shape,
        pre_grinding_shape=pre_grinding_shape,
        guide_profile_source=groove.guide_profile_source,
        final_section_profile_type="same_r_tile",
        R_form_source="pre_grinding_spec_equal_R",
        process_options=asdict(process_options),
        dimension_source=dict(groove.dimension_source),
        finished_spec_order=finished_spec_order,
        groove_profile=groove.groove_profile,
        wheel_sequence=machine.wheel_positions,
        first_wheel_side=first_wheel_side,
        arc_side=groove.arc_side,
        arc_radius=groove.arc_radius,
        first_wheel_vector=first_vector,
        arc_center_vector=arc_center_vector,
        template_coordinate_system=machine.template_coordinate_system,
        confidence=groove.confidence,
        warnings=groove.warnings,
    )
    return finished_spec, pre_grinding_spec, profile, decision
