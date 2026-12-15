from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP


WHEEL_CUT_IN_RATIO = 0.6
WHEEL_NOTCH_OPENING_RATIO = 0.6
DEFAULT_WHEEL_RADIUS = 80.0
CENTER_TRANSITION_RADIUS = 0.5
SECTION_OPENING_RATIO = 0.30
SECTION_OPENING_MAX = 2.0
DIMENSION_DECIMAL_PLACES = 2
MACHINE_PRECISION = 0.01
# Subtracting DXF coordinates around 3500 mm can lose a few 1e-13 mm.
_MIDPOINT_NOISE_MM = Decimal("1e-12")

ENDPOINT_TOLERANCE = 0.001
GEOMETRY_MEASUREMENT_TOLERANCE = 0.001
DIMENSION_MEASUREMENT_TOLERANCE = 0.001
DIMENSION_POINT_BINDING_TOLERANCE = 0.01
DUPLICATE_ENTITY_TOLERANCE = 0.001

BLOCK_THICKNESS_CLEARANCE = 0.12
HIGH_REQUIREMENT_THICKNESS_CLEARANCE = 0.09
SMALL_TILE_THICKNESS_CLEARANCE = 0.18
LARGE_TILE_THICKNESS_CLEARANCE = 0.25
LARGE_TILE_WIDTH_THRESHOLD = 15.0

HIGH_SYMMETRY_SLOT_CLEARANCE = 0.03
LARGE_TILE_SLOT_CLEARANCE = 0.08


@dataclass(frozen=True)
class ProcessOptions:
    """Explicit process choices shared by every machine type."""

    single_side_or_high_requirement: bool = False
    high_symmetry_requirement: bool = False
    large_tile_clearance: bool = False
    wheel_radius: float = DEFAULT_WHEEL_RADIUS

    def __post_init__(self) -> None:
        if self.high_symmetry_requirement and self.large_tile_clearance:
            raise ValueError(
                "高对称度槽宽和大瓦放宽槽宽不能同时选择。"
            )
        if self.wheel_radius <= 0.0:
            raise ValueError("砂轮半径必须大于 0。")

    @property
    def thickness_clearance_override(self) -> float | None:
        if self.single_side_or_high_requirement:
            return HIGH_REQUIREMENT_THICKNESS_CLEARANCE
        return None

    @property
    def slot_clearance_override(self) -> float | None:
        if self.high_symmetry_requirement:
            return HIGH_SYMMETRY_SLOT_CLEARANCE
        if self.large_tile_clearance:
            return LARGE_TILE_SLOT_CLEARANCE
        return None


def process_options_from_mapping(data: dict[str, object]) -> ProcessOptions:
    return ProcessOptions(
        single_side_or_high_requirement=bool(
            data.get("single_side_or_high_requirement", False)
        ),
        high_symmetry_requirement=bool(
            data.get("high_symmetry_requirement", False)
        ),
        large_tile_clearance=bool(data.get("large_tile_clearance", False)),
        wheel_radius=float(data.get("wheel_radius", DEFAULT_WHEEL_RADIUS)),
    )


def default_thickness_clearance(pre_grinding_shape: str, width: float) -> float:
    if pre_grinding_shape == "block":
        return BLOCK_THICKNESS_CLEARANCE
    if width > LARGE_TILE_WIDTH_THRESHOLD:
        return LARGE_TILE_THICKNESS_CLEARANCE
    return SMALL_TILE_THICKNESS_CLEARANCE


def _quantized_dimension(value: float, digits: int) -> Decimal:
    """Snap only arithmetic noise at a half-step, then round the original value once."""
    quantum = Decimal("1").scaleb(-digits)
    number = Decimal(str(value))
    midpoint = number.quantize(quantum, rounding=ROUND_DOWN) + (quantum / 2).copy_sign(number)
    if abs(number - midpoint) <= _MIDPOINT_NOISE_MM:
        number = midpoint
    rounded = number.quantize(quantum, rounding=ROUND_HALF_UP)
    return rounded if rounded else rounded.copy_abs()


def round_dimension(value: float, digits: int = DIMENSION_DECIMAL_PLACES) -> float:
    return float(_quantized_dimension(value, digits))


def format_dimension(
    value: float,
    digits: int = DIMENSION_DECIMAL_PLACES,
) -> str:
    """Format a formal CAD dimension label deterministically with decimal ROUND_HALF_UP."""
    return format(_quantized_dimension(value, digits), "f")


def section_center_opening(slot_width: float, maximum: float = SECTION_OPENING_MAX) -> float:
    """Scale the wire-entry opening from the final slot width for every machine."""
    width = Decimal(str(slot_width))
    if not width.is_finite() or width <= 0:
        raise ValueError("槽宽必须为有限正数。")
    cap = Decimal(str(maximum))
    if not cap.is_finite() or cap <= 0:
        raise ValueError("机台中心开口上限必须为有限正数。")
    opening = min(width * Decimal(str(SECTION_OPENING_RATIO)), cap)
    opening = opening.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if opening <= 0:
        raise ValueError("槽宽过小，按 30% 计算的中心开口不足 0.01 mm。")
    return float(opening)


def wheel_notch_opening_limit(product_length: float) -> float:
    """Return the shared maximum wheel-notch opening for every machine."""
    length = float(product_length)
    if length <= 0.0:
        raise ValueError("产品长度必须大于 0。")
    return length * WHEEL_NOTCH_OPENING_RATIO
