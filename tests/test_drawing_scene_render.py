from __future__ import annotations

import json
from math import hypot
from pathlib import Path

import ezdxf
import pytest

from src.dimension_roles import set_dimension_role
from src.drawing_scene import scene_from_document, scene_from_dxf
from src.dual_guide_engine import DualGuideTemplateEngine
from src.dual_guide_release_audit import write_dimension_definition_point_audit
from src.dxf_writer import write_dxf
from src.geometry import build_block_to_tile_section
from src.machine_config import load_machine_config
from src.spec_parser import parse_block_spec, parse_company_tile_spec


def _build_single_block_to_tile(machine_id: str = "triple_single_down_up"):
    machine = load_machine_config(machine_id)
    finished = parse_company_tile_spec("R23.57*R21.53*6.56(-0.02/-0.04)*13.73*2.04")
    preform = parse_block_spec("13.73*6.6(-0.02/-0.04)*2.4(+0.01/-0.01)")
    arc_side = "lower" if machine.wheel_positions[0] == "下" else "upper"
    profile = build_block_to_tile_section(
        finished,
        preform,
        arc_side=arc_side,
        outer_width=machine.section_outer_width,
        slot_base_height=machine.section_slot_base_height,
        center_opening=machine.section_center_opening,
    )
    return machine, profile


def _assert_no_none_values(obj: object) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            assert value is not None, f"Unexpected None value for optional key {key!r}"
            _assert_no_none_values(value)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_none_values(item)


def test_single_guide_dimension_bounds_filter_blocks_stray_title_and_side_dims(
    tmp_path: Path,
) -> None:
    """P0 regression: single-guide DIMENSIONs must respect view region bounds."""
    machine, profile = _build_single_block_to_tile("triple_single_down_up")
    dxf_path = tmp_path / "release.dxf"
    write_dxf(profile, dxf_path, output_mode="release", machine_id=machine.machine_id)

    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()

    # Inject a stray title-block DIMENSION on layer DIMENSION far outside section_1.
    stray_title_dim = msp.add_linear_dim(
        base=(1000.0, 520.0),
        p1=(1000.0, 500.0),
        p2=(1040.0, 500.0),
        angle=0.0,
        dxfattribs={"layer": "DIMENSION"},
    )
    stray_title_dim.render()
    stray_title_handle = str(stray_title_dim.dimension.dxf.handle)

    # Inject a side-view DIMENSION placed on layer DIMENSION (not SIDE_DIMENSION).
    layout = machine.side_layout
    side_dim = msp.add_linear_dim(
        base=(layout.left_x + 25.0, layout.upper_y + 8.0),
        p1=(layout.left_x + 10.0, layout.upper_y),
        p2=(layout.left_x + 40.0, layout.upper_y),
        angle=0.0,
        dxfattribs={"layer": "DIMENSION"},
    )
    side_dim.render()
    side_dim_handle = str(side_dim.dimension.dxf.handle)

    scene = scene_from_document(doc, machine, source="test")
    views = {view["id"]: view for view in scene["views"]}
    assert set(views) == {"section_1", "side_1"}

    section_view = views["section_1"]
    side_view = views["side_1"]

    section_dim_handles = {
        item["dim_handle"]
        for item in section_view["primitives"]
        if "dim_handle" in item
    }
    side_dim_handles = {
        item["dim_handle"]
        for item in side_view["primitives"]
        if "dim_handle" in item
    }

    # Neither the title-block dimension nor the side-area dimension may leak into section_1.
    assert stray_title_handle not in section_dim_handles
    assert stray_title_handle not in side_dim_handles
    assert side_dim_handle not in section_dim_handles
    assert side_dim_handle in side_dim_handles

    # No dimension may be duplicated across views.
    assert section_dim_handles.isdisjoint(side_dim_handles)

    # section_1 zoom bounds must remain tightly framed around the 40 mm guide section.
    sec_width = section_view["bounds"][2] - section_view["bounds"][0]
    sec_height = section_view["bounds"][3] - section_view["bounds"][1]
    assert sec_width < 130.0
    assert sec_height < 130.0


@pytest.mark.parametrize(
    "machine_id",
    [
        "triple_single_down_up",
        "bed_618",
        "triple_single_up_up",
        "triple_double_down_up_up",
        "triple_double_up_up_up",
    ],
)
def test_scene_from_document_matches_scene_from_dxf_on_templates(machine_id: str) -> None:
    """In-memory scene_from_document must match disk-based scene_from_dxf identically."""
    machine = load_machine_config(machine_id)
    template_path = machine.section_template_path
    doc = ezdxf.readfile(template_path)

    from_dxf = scene_from_dxf(template_path, machine, source="dxf")
    from_doc = scene_from_document(doc, machine, source="dxf")
    from_machine_type = scene_from_document(doc, machine_type=machine_id, source="dxf")

    assert from_doc == from_dxf
    assert from_machine_type == from_dxf
    assert len(from_doc["views"]) >= 1
    if machine.guide_sections == 2:
        assert {v["id"] for v in from_doc["views"]} == {
            "section_1",
            "side_1",
            "section_2",
            "side_2",
            "assembly",
        }
    else:
        assert from_doc["views"][0]["id"] == "section_1"


def test_scene_from_document_matches_scene_from_dxf_on_generated_single_and_dual(
    tmp_path: Path,
) -> None:
    """Generated single-guide and dual-guide DXFs produce identical document vs file scenes."""
    single_machine, single_profile = _build_single_block_to_tile("triple_single_down_up")
    single_path = tmp_path / "single_release.dxf"
    write_dxf(single_profile, single_path, output_mode="release", machine_id=single_machine.machine_id)

    single_doc = ezdxf.readfile(single_path)
    assert scene_from_document(single_doc, single_machine, source="release_dxf") == scene_from_dxf(
        single_path, single_machine, source="release_dxf"
    )
    # Also works via section_count without passing machine.
    inferred_single = scene_from_document(single_doc, section_count=1, source="release_dxf")
    assert {v["id"] for v in inferred_single["views"]} == {"section_1", "side_1"}

    dual_machine, dual_profile = _build_single_block_to_tile("triple_double_down_up_up")
    dual_path = tmp_path / "dual_release.dxf"
    DualGuideTemplateEngine(dual_machine).write_dxf(dual_profile, dual_path, output_mode="release")

    dual_doc = ezdxf.readfile(dual_path)
    assert scene_from_document(dual_doc, dual_machine, source="release_dxf") == scene_from_dxf(
        dual_path, dual_machine, source="release_dxf"
    )
    inferred_dual = scene_from_document(dual_doc, section_count=2, source="release_dxf")
    assert {v["id"] for v in inferred_dual["views"]} >= {"section_1", "section_2"}


def test_interactive_cad_metadata_on_primitives_dimensions_and_arcs(tmp_path: Path) -> None:
    """Verify additive CAD metadata, audit attachment, arc geometry, and lean JSON."""
    machine, profile = _build_single_block_to_tile("triple_single_down_up")
    dxf_path = tmp_path / "release.dxf"
    audit_path = tmp_path / "audit.json"
    write_dxf(profile, dxf_path, output_mode="release", machine_id=machine.machine_id)
    audit = write_dimension_definition_point_audit(dxf_path, profile, machine, audit_path)

    audit_by_handle = {
        entry["dimension_handle"]: entry
        for entry in audit["dimensions"]
        if entry.get("dimension_handle")
    }
    doc = ezdxf.readfile(dxf_path)
    scene = scene_from_document(
        doc,
        machine,
        source="release_dxf",
        audit_by_handle=audit_by_handle,
    )
    assert scene == scene_from_dxf(
        dxf_path,
        machine,
        source="release_dxf",
        audit_by_handle=audit_by_handle,
    )

    # No None-valued optional metadata keys and no REFERENCE/DEBUG leakage.
    _assert_no_none_values(scene)
    serialized = json.dumps(scene, ensure_ascii=False)
    assert "REFERENCE_PROFILE" not in serialized

    all_primitives = [p for view in scene["views"] for p in view["primitives"]]
    assert all_primitives
    for prim in all_primitives:
        assert isinstance(prim["layer"], str) and prim["layer"]
        assert isinstance(prim["entity_type"], str) and prim["entity_type"]
        assert isinstance(prim["handle"], str) and prim["handle"]

    # Verify DIMENSION-derived primitives have full interactive metadata + audit fields.
    dim_primitives = [p for p in all_primitives if "dim_handle" in p]
    assert dim_primitives
    seen_roles: set[str] = set()
    for prim in dim_primitives:
        assert prim["handle"] == prim["dim_handle"]
        assert isinstance(prim["measurement"], float)
        assert prim["measurement"] == round(prim["measurement"], 4)
        assert isinstance(prim["display_text"], str) and prim["display_text"]
        assert isinstance(prim["defpoints"], list) and len(prim["defpoints"]) >= 1
        for dp in prim["defpoints"]:
            assert set(dp) == {"x", "y"}
            assert dp["x"] == round(dp["x"], 4)
            assert dp["y"] == round(dp["y"], 4)
        if prim["dim_handle"] in audit_by_handle:
            assert prim["audit_ok"] is True
            assert isinstance(prim["point_error"], float)
            assert prim["point_error"] <= 0.01
        if "role" in prim:
            seen_roles.add(prim["role"])

    assert {"slot_width", "guide_thickness", "R_form", "section_center_opening"}.issubset(
        seen_roles
    )
    assert "lower_wheel_notch_opening" in seen_roles

    # Verify standalone ARC/CIRCLE primitives carry SVG-coord center & radius while preserving 1e-7 points.
    dxf_circular = {
        str(entity.dxf.handle): entity
        for entity in doc.modelspace()
        if entity.dxftype() in {"ARC", "CIRCLE"}
    }
    circular_primitives = [
        p
        for p in all_primitives
        if p["entity_type"] in {"ARC", "CIRCLE"} and "dim_handle" not in p
    ]
    assert circular_primitives
    for prim in circular_primitives:
        entity = dxf_circular[prim["handle"]]
        expected_r = float(entity.dxf.radius)
        cx, cy = float(entity.dxf.center.x), float(entity.dxf.center.y)
        assert prim["radius"] == pytest.approx(round(expected_r, 4), abs=1e-9)
        assert prim["center"] == {"x": round(cx, 4), "y": round(-cy, 4)}
        # Polyline points must keep full precision (not degraded to 4 decimals).
        for px, py in prim["points"]:
            assert hypot(px - cx, -py - cy) == pytest.approx(expected_r, abs=1e-6)


def test_dimension_audit_overlay_supports_custom_audit_ok_and_case_insensitive_handles() -> None:
    """Explicit audit_by_handle dicts with audit_ok and mixed-case handles attach accurately."""
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_line((0.0, 0.0), (40.0, 0.0), dxfattribs={"layer": "PARAM_SLOT"})
    msp.add_line((0.0, 0.0), (0.0, 27.0), dxfattribs={"layer": "PARAM_SLOT"})
    msp.add_line((40.0, 0.0), (40.0, 27.0), dxfattribs={"layer": "PARAM_SLOT"})

    dim = msp.add_linear_dim(
        base=(20.0, -5.0),
        p1=(0.0, 0.0),
        p2=(40.0, 0.0),
        angle=0.0,
        dxfattribs={"layer": "DIMENSION"},
    )
    dim.render()
    dim_entity = dim.dimension
    set_dimension_role(dim_entity, "slot_width")
    handle = str(dim_entity.dxf.handle)

    scene = scene_from_document(
        doc,
        section_count=1,
        source="audit_test",
        audit_by_handle={
            handle.lower(): {
                "audit_ok": False,
                "point_error": 0.0456789,
            }
        },
    )
    dim_prims = [
        p
        for view in scene["views"]
        for p in view["primitives"]
        if p.get("dim_handle") == handle
    ]
    assert dim_prims
    for prim in dim_prims:
        assert prim["role"] == "slot_width"
        assert prim["audit_ok"] is False
        assert prim["point_error"] == 0.0457
        assert prim["measurement"] == 40.0
        assert prim["defpoints"] == [{"x": 0.0, "y": 0.0}, {"x": 40.0, "y": 0.0}]
