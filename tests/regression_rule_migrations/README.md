# 2026-10-20 approved rule migration

The 42 original `tests/regression/**/expected_*` artifacts remain frozen.
`20261020_opening_and_wheels.json` records a bounded compatibility overlay for
the seven existing `case_001` fixtures. It does not replace or regenerate those
artifacts, and is not used for other cases.

The user approved two rules: use 30% of slot width, floored to two decimals,
with each machine's original opening cap; apply the existing `product_length *
0.6` wheel-opening limit to every true cavity projection, including curved
cavity crowns, and recalculate wheel placement. Approval covers these rules;
the manifest does not claim that the user reviewed individual golden values.

| Fixture | Approved geometric effect |
| --- | --- |
| bed_618 | Opening 2.00 → 1.86; upper clearance 4.405255 → 4.127689; remove one obsolete side projection segment |
| double_head_up_down | Opening 1.50 → 1.35; upper clearance 13.271857 → 13.123447; remove one obsolete side projection segment |
| double_head_up_up | No geometric change; add opening rule/cap report fields |
| triple_single_down_up | Opening 2.00 → 1.68 and the corresponding dimension definition points |
| triple_single_up_up | No geometric change; add opening rule/cap report fields |
| triple_double_down_up_up | Recalculate four upper wheels in the second section and assembly; clearance 12.70 → 11.926594 and corresponding radius/height definition points |
| triple_double_up_up_up | No change |

Every manifest entry binds all original fixture artifacts and the input by
SHA-256. Each change names one exact path with its old and new value. The
comparison fails if a bound source changes, if a source leaf does not match,
or if any non-migrated field changes. There are no wildcard paths, skipped
dimensions, skipped layers, or ignored opening checks. Original 0.01 mm
regression numeric tolerance is retained.

The original JSON dimension sorting used display text and could reorder rows
when a dimension changed from 12.70 to 11.93. The migration compares all real
DXF dimensions in original modelspace order, retaining their values, labels
and every definition point. It re-reads actual release/debug DXFs rather than
trusting the persisted summary. Fixed template geometry and machine/product
values remain compared.

Both actual DXFs must independently pass DXF validity, real definition-point
binding, closed section contours and real wheel projections/cut-in checks.
The release also passes its complete release inspection. Failed physical
audits cannot be waived by the overlay or by a persisted passed report.

`tests/test_approved_regression_rule_migration.py` generates all seven cases in
a temporary directory and confirms that changing a fixed dimension, moving a
wheel in release/debug, detaching an opening definition point, or modifying a
frozen source is rejected. It checks that all original fixture hashes survive
generation and comparison unchanged.

The v1.2.6 cross-platform annotation repair uses the STIX font shipped with
Matplotlib for layout measurements only. The overlay records 70 changed
coordinate leaves relative to the preceding layout: text midpoints and four
linear annotation-line offsets (two in each output mode). Real measurement
endpoints, displayed values, product/machine geometry and frozen source hashes
remain unchanged. These generated coordinate values document the authorized
repair; they are not represented as individually reviewed production goldens.
The exact comparison and every independent physical release audit still apply.

On 2026-11-16 the user explicitly changed only `triple_double_up_up_up`'s
center-opening cap from 1.00 to 2.00 mm. Its frozen 9.15 mm slot therefore has
two actual 2.00 mm openings. The overlay records exactly 21 additional changed
leaves: the required opening measurement and each opening's actual measurement,
text and bound annotation/extension X coordinates in release/debug. The archived
1.00 mm template and all original expected files remain frozen. New API/DXF
tests cover both the screenshot's 5.28 mm slot (1.58 mm opening) and a wide slot
(2.00 mm opening), including synchronization and live definition-point audits.

The user's subsequent request to pull the 1.58 annotation out of the crowded
cavity is recorded separately: exactly 28 annotation-line/text coordinate
leaves change across the two dual-guide fixtures and both output modes.
The shared layout places both section labels above and to the right of their
openings. Measured endpoints, values, real cavity geometry and every original
fixture hash are unchanged. Single-guide layouts remain unchanged.

The 2026-12-12 dimension arrow integrity repair enforces canonical linear
definition-point ordering (`(defpoint3 - defpoint2) · (cos(angle), sin(angle)) >= 0`)
before rendering, replaces piecewise `*D` vertex warping with full canonical `*D`
rebuilding (including near-side `top_gap` binding and GB/T 4458.4 radial/diameter
rebuilds), and enables the `*D` arrow & extension-line release gate across all 7
machines. The overlay updates only annotation `definition_points` (canonical
`defpoint2`/`defpoint3` order, `defpoint` sync, `text_midpoint`, and near-side
`top_gap` X anchor) and corresponding DXF `extents` leaves. All measured values,
product/machine geometry, and frozen source SHA-256 hashes remain unchanged.

The 2026-12-12 systemic P0 #6 and P1 #11 repair filters single-guide
`side_template.dxf` copies by side-view bounds (`is_side_template_entity_in_bounds`,
preserving the adjacent GD&T perpendicularity callout box while eliminating
duplicated `PCCAD_TEMPLATE` `INSERT`, title-block `LINE`/`TEXT`, section-region
`MTEXT`, empty text, and far-right `HATCH`/junk from `SIDE_TEMPLATE`) and enables
`side_clearance_height_dimension` inspection across all single-guide modes. Across
the four affected single-guide fixtures (`double_head_up_down`, `double_head_up_up`,
`triple_single_down_up`, `triple_single_up_up`), the overlay updates only those
deduplicated entity counts and appends the passing `side_clearance_height_dimension`
check to `report.dimension_checks`. All geometry, dimension measurements,
definition points, extents, and frozen source SHA-256 hashes remain unchanged.
