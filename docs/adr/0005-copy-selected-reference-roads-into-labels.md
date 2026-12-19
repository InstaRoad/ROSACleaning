---
status: accepted
---

# Annotators may copy selected reference roads into the labels through the review service

[ADR 0003](0003-overture-geometry-in-labels-with-attribution.md) allowed Overture geometry in the labels only through an accepted detector proposal, because a hand copy would carry no `data_source` attribution. In practice, annotators also find reference roads that the detector did not propose (or whose proposal only covers part of a road) where the reference line matches the aerial imagery. Drawing those roads by hand costs annotator time.

This ADR extends [ADR 0003](0003-overture-geometry-in-labels-with-attribution.md) and [ADR 0004](0004-satellite-existence-basemap-per-zone-and-odbl.md) to cover copying selected reference roads directly from the zone's reference roads layer through the review service, in both CDNGI-base and Overture-base zones.

## Decisions

- **Copy whole selected reference roads through the review service.** From the review queue panel, an annotator copies selected rows of **Reference roads** with `O` (**Copy to labels**) or copies the road under the cursor from the map right-click menu (**Copy this road**). The review core (`review.copy_reference`) reads the lines from `<label_base>/<zone>_reference.gpkg` and inserts each whole 2D `LineString` into `labels` as one `added` row with `reason = additional_reference_road`, `raw_id = NULL`, and the annotator's name. Existing rows in `labels` are never touched.
- **Record attribution and map the road class.** Each copied row sets `data_source` to the zone's reference source (`overture` in a CDNGI version, `cdngi` in an Overture version). Its `road_class`, `scale_class` and `buffer` come from the version's added-road classes via `OVERTURE_TO_LABEL_CLASS` (CDNGI base, default `Other Road`) or `CDNGI_TO_LABEL_CLASS` (Overture base, default `unclassified`).
- **Log every copy and refuse repeats.** Each copy writes `(label_fid, reference_fid, annotator)` into the `reference_copies` table of the zone GeoPackage. Requesting a `reference_fid` already logged in that zone fails with `ReferenceAlreadyCopied` without writing anything. `packager.zone_cleaning_work` counts copied reference roads as cleaning work, and `migrate-zones` carries both the copied label rows and `reference_copies`.
- **No hand copying or tracing.** Annotators still never copy-paste or trace reference roads in QGIS. A hand copy bypasses the review service, drops `data_source` attribution and class mapping, and leaves no `reference_copies` record.

## Consequences

- Reference geometry now enters `labels` in two ways, both through the pipeline with attribution: accepted `additional_reference_road` proposals and roads copied with `copy_reference`. [ADR 0004](0004-satellite-existence-basemap-per-zone-and-odbl.md)'s ODbL release and `data_source` attribution rule cover both.
- Copying a road never deletes or clips overlapping label rows. When an existing label road overlaps part of the copied road, the annotator cuts or deletes the unwanted piece with the panel's road tools.
- The review core reads `<zone>_reference.gpkg` alongside the zone GeoPackage when `copy_reference` runs.

## Considered options

- **PR #21's area switch (draw a polygon to replace existing labels with clipped reference roads).** Considered and rejected. Replacing everything inside a box deletes or clips existing `raw_id` rows automatically and mixes two distinct edits (deleting bad labels and adding reference roads) into one irreversible bulk change. Copying whole selected reference roads keeps existing rows untouched and leaves every deletion explicit. [ADR 0007](0007-replace-a-box-of-labels-with-reference-roads.md) later adopts a version that replaces whole roads, marks both sides `replaced`, and undoes in one step.
- **Keep reference copying restricted to detector proposals only.** Rejected. Proposals only exist where the reference detector fired on its configured classes and length thresholds; drawing other accurate reference roads by hand wastes annotator time.
- **Allow copy-paste from Reference roads into Labels in plain QGIS.** Rejected. Plain QGIS paste gives the pasted feature the road label base's `data_source`, skips the reference-to-label class map, and records no copy log.
