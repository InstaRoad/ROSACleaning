---
status: accepted
---

# Annotators may replace a box of labels with reference roads

[ADR 0005](0005-copy-selected-reference-roads-into-labels.md) lets annotators copy selected reference roads into the labels one road at a time, and it rejected PR #21's area switch. In urban zones the raw labels are often weak where the reference roads are good, for example at highway intersections. There an annotator deletes label roads one by one and copies reference roads one by one with `O`. The draft in PR #21 (its ADR 0002, `source_switch`) showed that switching a whole box at once is much faster.

This ADR extends [ADR 0005](0005-copy-selected-reference-roads-into-labels.md). It adds a second way to copy reference roads: replacing a box.

## Decisions

- **Replace whole roads in a box through the review service.** The annotator presses `B`, or **Replace area (B)** in the panel's Selected roads section, and drags a box on the map. The panel sends the box as `[minx, miny, maxx, maxy]` in the zone CRS to the review service's `replace_area` request. The review core (`review.replace_area`) writes both sides in one write transaction.
- **Delete every `kept` or `modified` label road that touches the box, whole.** Each becomes `deleted` with reason `replaced` and the annotator's name. Nothing is cut at the box edge. `added` rows, hand-drawn or copied, are never touched, and nor are `deleted` and `proposed` rows. A row that an applied fix touched is replaced like any other, and that flag keeps its state.
- **Add every Reference roads road that touches the box, or runs along a deleted road, whole.** Every road in Reference roads that intersects the box comes in, and so does every road outside the box with at least half (`REPLACE_ALONG_SHARE = 0.5`) of its length inside the road buffer of the label rows being deleted. That along rule comes from PR #21's `source_switch`, so a long label road that only clips the box gets its matching reference road along its full length instead of leaving a gap outside the box. Each added road goes through the same insert path as `copy_reference`. It gets `data_source`, the mapped `road_class`, `scale_class` and `buffer`, and one `reference_copies` row. Its reason is `replaced`, not `additional_reference_road`. The box reads Reference roads only, never Reference roads (all classes), so non-car classes don't flood the labels. An annotator can still copy one of those with `O`.
- **Skip roads that were already copied.** A reference road already logged in `reference_copies` is skipped and counted, not refused, so overlapping boxes still work. `O` and **Copy this road** keep refusing repeats.
- **One undo step, no new log tables.** The whole request is one entry in the review service's undo history, so `Z` puts every row back and removes the `reference_copies` rows, and `Shift+Z` applies it again. PR #21's `source_switches` and `source_switch_rows` tables and its "switch back" command are not adopted.
- **A box that changes nothing is refused.** If no label road would be deleted and no reference road added, the request raises `NothingToReplace` and writes nothing.

## Consequences

- Reference geometry now enters `labels` in three ways, all through the pipeline with attribution: accepted proposals, `copy_reference`, and `replace_area`. [ADR 0004](0004-satellite-existence-basemap-per-zone-and-odbl.md)'s attribution rule covers all three.
- When a box deletes a long label road that only clips the box, the along rule brings in the Reference roads that follow that road within its buffer, while leaving out cross streets and nearby roads below the 50% share.
- `migrate-zones` carries replaced rows and their `reference_copies` rows like any other cleaning work.

## Considered options

- **Clip roads at the box edge, as PR #21's first draft did.** Rejected. Clipping cuts `raw_id` rows into pieces the annotator never asked for. Whole roads keep every deletion a whole road the annotator can see.
- **PR #21's switch log and switch back.** Rejected. The review service's undo history already restores every row exactly, and a second history would disagree with it.
- **Take roads from Reference roads (all classes).** Rejected. That layer holds tracks and other classes the road label base leaves out. A box over a farm would copy them all in.
- **Ask for confirmation before replacing.** Rejected. One undo step makes a bad box cheap to take back, and a dialog would slow every replace.
