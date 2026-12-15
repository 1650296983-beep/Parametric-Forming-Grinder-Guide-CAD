from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from math import isclose

from .global_rules import format_dimension, round_dimension, section_center_opening


THICKNESS_TOLERANCE = 0.001


def _tolerance_midpoint(nominal: float, upper: float, lower: float) -> float:
    return float(Decimal(str(nominal)) + (Decimal(str(upper)) + Decimal(str(lower))) / 2)


def calculate_raw_guide_thickness(thickness_mid: float, clearance: float) -> float:
    return float(Decimal(str(thickness_mid)) + Decimal(str(clearance)))


@dataclass(frozen=True)
class FinishedSpec:
    raw: str
    R_outer_finished: float
    R_inner_finished: float
    chord_width: float
    length: float
    finished_thickness: float
    chord_width_tolerance_upper: float | None = None
    chord_width_tolerance_lower: float | None = None
    thickness_tolerance_upper: float | None = None
    thickness_tolerance_lower: float | None = None
    finished_shape: str = "tile"

    @property
    def computed_finished_thickness(self) -> float:
        if self.finished_shape == "bread":
            return self.finished_thickness
        return abs(self.R_outer_finished - self.R_inner_finished)

    @property
    def computed_thickness(self) -> float:
        return self.computed_finished_thickness

    @property
    def R_outer(self) -> float:
        return self.R_outer_finished

    @property
    def R_inner(self) -> float:
        return self.R_inner_finished

    @property
    def thickness(self) -> float:
        return self.finished_thickness

    @property
    def width(self) -> float:
        return self.chord_width

    @property
    def has_chord_width_tolerance(self) -> bool:
        return self.chord_width_tolerance_upper is not None and self.chord_width_tolerance_lower is not None

    @property
    def has_thickness_tolerance(self) -> bool:
        return self.thickness_tolerance_upper is not None and self.thickness_tolerance_lower is not None

    @property
    def preform_thickness_mid(self) -> float:
        if not self.has_thickness_tolerance:
            return self.finished_thickness
        return _tolerance_midpoint(
            self.finished_thickness, self.thickness_tolerance_upper, self.thickness_tolerance_lower
        )


@dataclass(frozen=True)
class BlockSpec:
    raw: str
    length: float
    width: float
    thickness: float
    length_tolerance_upper: float | None = None
    length_tolerance_lower: float | None = None
    width_tolerance_upper: float | None = None
    width_tolerance_lower: float | None = None
    thickness_tolerance_upper: float | None = None
    thickness_tolerance_lower: float | None = None

    @property
    def has_length_tolerance(self) -> bool:
        return self.length_tolerance_upper is not None and self.length_tolerance_lower is not None

    @property
    def has_width_tolerance(self) -> bool:
        return self.width_tolerance_upper is not None and self.width_tolerance_lower is not None

    @property
    def has_thickness_tolerance(self) -> bool:
        return self.thickness_tolerance_upper is not None and self.thickness_tolerance_lower is not None

    @property
    def thickness_mid(self) -> float:
        if not self.has_thickness_tolerance:
            return self.thickness
        return _tolerance_midpoint(
            self.thickness, self.thickness_tolerance_upper, self.thickness_tolerance_lower
        )


@dataclass(frozen=True)
class FormingSpec:
    R_form: float
    chord_width: float
    length: float
    finished_thickness: float
    forming_radius_mode: str = "same_R_big_R"

    @property
    def R_form_outer(self) -> float:
        return self.R_form

    @property
    def R_form_inner(self) -> float:
        return self.R_form


@dataclass(frozen=True)
class GuideSpec:
    finished_thickness: float
    chord_width: float
    machining_allowance: float = 0.18
    guide_extra_clearance: float = 0.07
    thickness_clearance_mid: float | None = None
    slot_width_tolerance: float = 0.01
    preform_tolerance: "ProductPreFormTolerance" = None
    relief: "ReliefSpec" = None
    outer_width: float = 33.0
    outer_height: float = 27.0
    slot_base_height: float = 12.0
    center_offset: float = 1.5  # Historical fixed opening, now the machine-specific cap.
    slot_center_offset: float = 0.0
    tolerance_slot_clearance: float | None = None
    use_tolerance_based_slot_width: bool = False

    def __post_init__(self) -> None:
        if self.preform_tolerance is None:
            object.__setattr__(self, "preform_tolerance", ProductPreFormTolerance())
        if self.relief is None:
            object.__setattr__(self, "relief", ReliefSpec())
        if self.tolerance_slot_clearance is None:
            object.__setattr__(
                self,
                "tolerance_slot_clearance",
                _standard_width_clearance(self.chord_width, self.preform_tolerance),
            )

    @property
    def guide_thickness_raw(self) -> float:
        return calculate_raw_guide_thickness(self.finished_thickness, self.thickness_clearance_mid_value)

    @property
    def guide_thickness(self) -> float:
        return round_dimension(self.guide_thickness_raw)

    @property
    def thickness_clearance_mid_value(self) -> float:
        if self.thickness_clearance_mid is not None:
            return self.thickness_clearance_mid
        return self.machining_allowance + self.guide_extra_clearance

    @property
    def guide_slot_width(self) -> float:
        if self.use_tolerance_based_slot_width:
            return round_dimension(self.guide_slot_width_raw)
        return self.chord_width

    @property
    def guide_slot_width_raw(self) -> float:
        return float(
            Decimal(str(self.product_preform_width_average)) + Decimal(str(self.tolerance_slot_clearance))
        )

    @property
    def slot_width_dimension_text(self) -> str:
        return f"{format_dimension(self.guide_slot_width)}±{format_dimension(self.slot_width_tolerance)}"

    @property
    def slot_width_nominal(self) -> float:
        return self.guide_slot_width

    @property
    def slot_width_min(self) -> float:
        return self.slot_width_nominal - self.slot_width_tolerance

    @property
    def slot_width_max(self) -> float:
        return self.slot_width_nominal + self.slot_width_tolerance

    @property
    def product_preform_width_max(self) -> float:
        return self.chord_width + self.preform_tolerance.upper

    @property
    def product_preform_width_min(self) -> float:
        return self.chord_width + self.preform_tolerance.lower

    @property
    def product_preform_width_average(self) -> float:
        return _tolerance_midpoint(
            self.chord_width, self.preform_tolerance.upper, self.preform_tolerance.lower
        )

    @property
    def total_clearance_min(self) -> float:
        return self.slot_width_min - self.product_preform_width_max

    @property
    def total_clearance_max(self) -> float:
        return self.slot_width_max - self.product_preform_width_min

    @property
    def side_clearance_min(self) -> float:
        return self.total_clearance_min / 2.0

    @property
    def side_clearance_max(self) -> float:
        return self.total_clearance_max / 2.0

    @property
    def center_opening(self) -> float:
        # Historical fixed template openings now serve as per-machine caps.
        return section_center_opening(self.guide_slot_width, maximum=self.center_offset)


@dataclass(frozen=True)
class ReliefSpec:
    relief_count: int = 4
    relief_size: float = 1.0

    def __post_init__(self) -> None:
        if self.relief_count != 4:
            raise ValueError(
                f"避空数量必须为 4（四处侧部避空 + 中心固定 2-R0.50 拓扑），"
                f"当前收到 {self.relief_count}；请使用 4-1 或 4-0.6 等格式。"
            )
        if self.relief_size <= 0:
            raise ValueError("避空直径必须大于 0。")

    @property
    def relief_label(self) -> str:
        return f"{self.relief_count}-R{format_dimension(self.relief_size / 2.0)}"


@dataclass(frozen=True)
class ProductPreFormTolerance:
    upper: float = 0.0
    lower: float = 0.0

    def __post_init__(self) -> None:
        if self.upper < self.lower - 1e-12:
            raise ValueError(
                f"宽度上公差 ({self.upper:g}) 不能小于下公差 ({self.lower:g})。"
            )


CompanyTileSpec = FinishedSpec


def _tolerance_group_pattern(prefix: str) -> str:
    number = r"[+-]?\d+(?:\.\d+)?"
    unsigned = r"\d+(?:\.\d+)?"
    return (
        r"(?:\s*[（(]\s*(?:"
        r"(?P<" + prefix + r"_upper>" + number + r")\s*[/／]\s*(?P<" + prefix + r"_lower>" + number + r")"
        r"|"
        r"(?:±|\+\s*/?\s*-)\s*(?P<" + prefix + r"_sym>" + unsigned + r")"
        r")\s*[）)])?"
    )


def _extract_tolerance_pair(
    values: dict[str, float | None],
    prefix: str,
    nominal: float,
    label: str,
) -> tuple[float | None, float | None]:
    sym = values.get(f"{prefix}_sym")
    if sym is not None:
        upper = float(sym)
        lower = -float(sym)
    else:
        upper = values.get(f"{prefix}_upper")
        lower = values.get(f"{prefix}_lower")
    if upper is None or lower is None:
        return None, None
    if upper < lower - 1e-12:
        raise ValueError(
            f"{label}上公差 ({upper:g}) 不能小于下公差 ({lower:g})。"
        )
    min_limit = nominal + lower
    if min_limit <= 0.0:
        raise ValueError(
            f"{label}最小极限尺寸（{nominal:g} + {lower:g} = {min_limit:g} mm）必须大于 0。"
        )
    return upper, lower


def parse_relief_spec(label: str) -> ReliefSpec:
    pattern = re.compile(r"^\s*(?P<count>\d+)\s*-\s*(?P<size>\d+(?:\.\d+)?)\s*$")
    match = pattern.match(label)
    if not match:
        raise ValueError("避空规格格式必须为 数量-直径（如 4-1 或 4-0.6）。")
    count = int(match.group("count"))
    size = float(match.group("size"))
    if count != 4:
        raise ValueError(
            f"避空数量必须为 4（四处侧部避空 + 中心固定 2-R0.50 拓扑），"
            f"当前收到 {count}；请使用 4-1 或 4-0.6 等格式。"
        )
    if size <= 0:
        raise ValueError("避空直径必须大于 0。")
    return ReliefSpec(relief_count=count, relief_size=size)


def parse_company_tile_spec(spec: str, require_chord_tolerance: bool = True) -> FinishedSpec:
    """Parse company format: R_outer * R_inner * chord_width * length * thickness."""
    sep = r"\s*[*xX×]\s*"
    chord_width = r"(?P<chord_width>\d+(?:\.\d+)?)" + _tolerance_group_pattern("tol")
    thickness = r"(?P<thickness>\d+(?:\.\d+)?)" + _tolerance_group_pattern("thickness_tol")
    pattern = re.compile(
        r"^\s*R(?P<R_outer>\d+(?:\.\d+)?)"
        + sep
        + r"R(?P<R_inner>\d+(?:\.\d+)?)"
        + sep
        + chord_width
        + sep
        + r"(?P<length>\d+(?:\.\d+)?)"
        + sep
        + thickness
        + r"\s*$",
        re.IGNORECASE,
    )
    match = pattern.match(spec)
    if not match:
        raise ValueError(
            "Specification must use format: R_outer*R_inner*chord_width*length*thickness, "
            "and chord_width must include upper/lower tolerance, "
            "for example R17.45*R15.8*6.20(-0.02/-0.04)*15.5*1.65."
        )

    values = {name: (None if value is None else float(value)) for name, value in match.groupdict().items()}
    for field_name in ("R_outer", "R_inner", "chord_width", "length", "thickness"):
        if values[field_name] <= 0:
            raise ValueError(f"{field_name} must be greater than 0.")
    chord_tol_upper, chord_tol_lower = _extract_tolerance_pair(
        values, "tol", values["chord_width"], "弦宽"
    )
    thick_tol_upper, thick_tol_lower = _extract_tolerance_pair(
        values, "thickness_tol", values["thickness"], "厚度"
    )
    tile_spec = FinishedSpec(
        raw=spec,
        R_outer_finished=values["R_outer"],
        R_inner_finished=values["R_inner"],
        chord_width=values["chord_width"],
        length=values["length"],
        finished_thickness=values["thickness"],
        chord_width_tolerance_upper=chord_tol_upper,
        chord_width_tolerance_lower=chord_tol_lower,
        thickness_tolerance_upper=thick_tol_upper,
        thickness_tolerance_lower=thick_tol_lower,
    )

    if require_chord_tolerance and not tile_spec.has_chord_width_tolerance:
        raise ValueError(
            "chord_width must include upper/lower tolerance, "
            "for example 6.20(-0.02/-0.04)."
        )

    return tile_spec


def parse_company_bread_spec(spec: str) -> FinishedSpec:
    """Parse bread/mantou format: R * length * width * thickness."""
    sep = r"\s*[*xX×]\s*"
    pattern = re.compile(
        r"^\s*R(?P<radius>\d+(?:\.\d+)?)"
        + sep
        + r"(?P<length>\d+(?:\.\d+)?)"
        + sep
        + r"(?P<width>\d+(?:\.\d+)?)"
        + sep
        + r"(?P<thickness>\d+(?:\.\d+)?)\s*$",
        re.IGNORECASE,
    )
    match = pattern.match(spec)
    if not match:
        raise ValueError(
            "Bread specification must use format R*length*width*thickness, "
            "for example R40.75*30*22*3.3."
        )
    values = {name: float(value) for name, value in match.groupdict().items()}
    for field_name, value in values.items():
        if value <= 0:
            raise ValueError(f"{field_name} must be greater than 0.")
    return FinishedSpec(
        raw=spec,
        R_outer_finished=values["radius"],
        R_inner_finished=values["radius"],
        chord_width=values["width"],
        length=values["length"],
        finished_thickness=values["thickness"],
        finished_shape="bread",
    )


def parse_block_spec(spec: str) -> BlockSpec:
    """Parse QG 38002 block format: length * width * thickness."""
    sep = r"\s*[*xX×]\s*"
    length = r"(?P<length>\d+(?:\.\d+)?)" + _tolerance_group_pattern("length_tol")
    width = r"(?P<width>\d+(?:\.\d+)?)" + _tolerance_group_pattern("width_tol")
    thickness = r"(?P<thickness>\d+(?:\.\d+)?)" + _tolerance_group_pattern("thickness_tol")
    pattern = re.compile(
        r"^\s*"
        + length
        + sep
        + width
        + sep
        + thickness
        + r"\s*$",
        re.IGNORECASE,
    )
    match = pattern.match(spec)
    if not match:
        raise ValueError("Block specification must use format: length*width*thickness, for example 8.94*3*2.5.")
    values = {name: (None if value is None else float(value)) for name, value in match.groupdict().items()}
    for field_name in ("length", "width", "thickness"):
        if values[field_name] <= 0:
            raise ValueError(f"{field_name} must be greater than 0.")
    length_tol_upper, length_tol_lower = _extract_tolerance_pair(
        values, "length_tol", values["length"], "方块长度"
    )
    width_tol_upper, width_tol_lower = _extract_tolerance_pair(
        values, "width_tol", values["width"], "方块宽度"
    )
    thick_tol_upper, thick_tol_lower = _extract_tolerance_pair(
        values, "thickness_tol", values["thickness"], "方块厚度"
    )
    return BlockSpec(
        raw=spec,
        length=values["length"],
        width=values["width"],
        thickness=values["thickness"],
        length_tolerance_upper=length_tol_upper,
        length_tolerance_lower=length_tol_lower,
        width_tolerance_upper=width_tol_upper,
        width_tolerance_lower=width_tol_lower,
        thickness_tolerance_upper=thick_tol_upper,
        thickness_tolerance_lower=thick_tol_lower,
    )


def validate_company_tile_spec(
    tile_spec: FinishedSpec,
    tolerance: float = THICKNESS_TOLERANCE,
) -> tuple[str, ...]:
    return ()


def _standard_width_clearance(chord_width: float, preform_tolerance: ProductPreFormTolerance) -> float:
    width_tolerance_range = abs(preform_tolerance.upper - preform_tolerance.lower)
    if width_tolerance_range <= 0.02 + 1e-9:
        return 0.04
    return 0.05
