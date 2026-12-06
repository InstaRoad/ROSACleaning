---
status: accepted
---

# Overture geometry may be copied into the labels when `data_source` records it

KEL-5 and KEL-51 kept Overture out of the labels. Flags marked where Overture and CDNGI disagreed, and an annotator drew every missing road from the aerial imagery. The reason was the licence. Overture's transportation theme is ODbL, and copying its geometry makes the cleaned labels a derivative database.

Drawing each missing road by hand costs annotator time on roads Overture already maps well. In KEL-98 the maintainer decided that copying Overture geometry is acceptable if the copied row says where it came from. This reverses the area-only rule of KEL-5 and KEL-51 for labels. Flags stay areas.

## Decisions

- **An `additional_overture_road` flag proposes the Overture road.** `detect` writes the unmatched stretch of the Overture road into `labels` as a `proposed` row, linked from the flag, like a gap connector. Only the stretch with no label road nearby is copied, and each end within the match tolerance of a label road is joined to it.
- **Every copied row records `data_source = overture`.** The detector sets it on the proposed row, and accepting keeps it. A row with any other `data_source` holds no Overture geometry. This is the attribution rule. With it, the published labels can list and count the rows that came from Overture.
- **An annotator decides each copy.** Accepting the proposal turns it into an `added` road with reason `additional_overture_road`. Rejecting removes it. Nothing is copied into the labels without a decision against the aerial imagery, so the imagery stays the authority, as [ADR 0004](0004-satellite-existence-basemap-per-zone-and-odbl.md) sets.
- **Copy through the proposal only.** An annotator still never copies or traces Overture by hand. A hand copy would carry no `data_source = overture`, and nothing could tell it from a road drawn from the imagery.

## Consequences

- The published labels hold Overture geometry once an annotator accepts a proposal, so ODbL share-alike applies to them. [ADR 0004](0004-satellite-existence-basemap-per-zone-and-odbl.md) settles this: the dataset is released under ODbL, and the attribution rule covers raw labels too.
- The zone GeoPackage, which becomes the published labels, now holds Overture geometry in `proposed` and accepted rows. Rejected proposals are removed.

## Considered options

- **Keep flags as areas and draw every road by hand.** The KEL-5 rule. Turned down by the maintainer for its annotator time.
- **Copy the whole Overture line.** Turned down. The matched parts lie on CDNGI roads already, so the copy would duplicate them.
- **Copy when the annotator presses `R`, with no proposal.** Turned down. The annotator would not see the road before deciding, and the review service would need the Overture file.
