---
status: accepted
---

# Overture buildings are review context only and never shipped

KEL-136 adds Overture buildings to every zone package. A row of houses is good evidence that a faint line on the imagery is a settlement road, and annotators had nothing to show them. Overture's buildings theme mixes OpenStreetMap and other sources, and the OpenStreetMap part is ODbL, so where the buildings may go has to be settled before they enter the package.

## Decisions

- **Buildings are review context.** `build-zones` and `migrate-zones` clip the buildings to each zone and write them to `<zone>/<zone>_buildings.gpkg`, at the zone folder's root, shared by the CDNGI and Overture versions. The QGIS project shows them read-only, hidden at start and left out of snapping, so a building edge never becomes part of a label.
- **Buildings never reach the dataset.** No detector reads them, no label row is made from them, and neither hand-back nor the assembler publishes the buildings file. The published labels stay as [ADR 0004](0004-satellite-existence-basemap-per-zone-and-odbl.md) describes them.
- **Packaging reads a local cache, never the network.** `fetch-buildings` fills one GeoPackage from the public Overture release, one zone at a time. `build-zones --buildings` and `migrate-zones --buildings` read that file. A zone the cache lacks gets an empty layer and a warning, never a failed build.

## Considered options

- **Ship the buildings with the dataset.** Turned down. Nothing in the dataset needs them, and they would add a second ODbL source to the release for no training value.
- **A detector that flags roads running through buildings.** KEL-136 leaves it out of scope. It would let buildings decide flags, which needs its own decision.
- **Read Overture from S3 while packaging.** Turned down. Packaging must be repeatable offline, and a rebuild after a new Overture release would change the context under annotators' finished work.

## Consequences

- The ODbL position of the dataset does not change. Buildings are like the NGI aerial imagery. An annotator looks at them, and the labels never copy them.
- A zone folder now holds a file hand-back returns but the dataset never uses. `check-zones` does not require it.
- The cache must be re-fetched, and zones migrated, to move to a newer Overture release.
