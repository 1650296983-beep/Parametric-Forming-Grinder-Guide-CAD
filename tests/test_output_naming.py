from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.generate_machine import _resolve_output_name
from src.output_naming import build_machine_output_stem


def test_machine_output_stem_uses_calculated_slot_dimensions() -> None:
    stem = build_machine_output_stem(
        "8.85*20*2",
        8.89,
        2.07,
        "双头机（上下）",
    )

    assert stem == "8.85×20×2（8.89×2.07）双头机（上下）"


def test_machine_output_stem_rounds_forming_radius_like_dxf() -> None:
    stem = build_machine_output_stem(
        "R14.545*R12.445*5.65*12.0*2.1", 5.68, 2.30, "三头机单导轨（上上）",
        forming_arc_count=1, forming_radius=14.545,
    )
    assert "（R14.55×5.68×2.30）" in stem


@pytest.mark.parametrize(
    ("arc_count", "expected"),
    (
        (1, "R32.95×6.81×2.82"),
        (2, "2-R32.95×6.81×2.82"),
    ),
)
def test_machine_output_stem_includes_real_cavity_arc_topology(
    arc_count: int,
    expected: str,
) -> None:
    stem = build_machine_output_stem(
        "R9.25*R32.95*6.8*33*2.5",
        6.81,
        2.82,
        "三头机单导轨（下上）",
        forming_arc_count=arc_count,
        forming_radius=32.95,
    )

    assert f"（{expected}）" in stem


def test_explicit_input_cannot_override_required_output_name() -> None:
    explicit_input = {
        "finished_spec": "R20.15*7*41*1.65",
        "pre_grinding_spec": "41*7(+0.01/-0.01)*1.7(+0.02/+0)",
    }
    profile = SimpleNamespace(
        guide_spec=SimpleNamespace(guide_slot_width=7.04, guide_thickness=1.82)
    )

    assert _resolve_output_name(
        None,
        explicit_input,
        "双头机（上下）",
        None,
        profile=profile,
    ).endswith("双头机（上下）")
    with pytest.raises(ValueError, match="不支持 --name"):
        _resolve_output_name("custom", explicit_input, "双头机（上下）", None)


def test_output_stem_reserves_bytes_for_dimension_audit_suffix() -> None:
    from src.output_naming import (
        _MAX_ARTIFACT_SUFFIX_BYTES,
        _MAX_FILENAME_BYTES,
        _MAX_FILENAME_CHARS,
    )

    audit_suffix = "_dimension_definition_point_audit.json"
    assert _MAX_ARTIFACT_SUFFIX_BYTES == len(audit_suffix.encode("utf-8"))
    # Leave safe headroom below POSIX 255B limit and Windows MAX_PATH (260).
    assert _MAX_FILENAME_BYTES + _MAX_ARTIFACT_SUFFIX_BYTES <= 220
    assert _MAX_FILENAME_CHARS + len(audit_suffix) <= 145

    # Exceeding character budget (ASCII) is rejected.
    base_stem = build_machine_output_stem("8.85*20*2", 8.89, 2.07, "M")
    char_overflow = _MAX_FILENAME_CHARS + 1 - len(base_stem)
    with pytest.raises(ValueError, match="输出文件名过长"):
        build_machine_output_stem("8.85*20*2" + "1" * char_overflow, 8.89, 2.07, "M")

    # Exceeding UTF-8 byte budget (multibyte CJK) is rejected even when under char limit.
    cjk_overflow = (_MAX_FILENAME_BYTES - len(base_stem.encode("utf-8"))) // 3 + 1
    with pytest.raises(ValueError, match="输出文件名过长"):
        build_machine_output_stem("8.85*20*2" + "规" * cjk_overflow, 8.89, 2.07, "M")

    max_ok_chars = _MAX_FILENAME_CHARS - len(base_stem)
    ok_stem = build_machine_output_stem("8.85*20*2" + "1" * max_ok_chars, 8.89, 2.07, "M")
    assert len((ok_stem + audit_suffix).encode("utf-8")) <= 255
    assert len(ok_stem) == _MAX_FILENAME_CHARS
