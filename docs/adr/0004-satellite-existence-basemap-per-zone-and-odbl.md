---
status: accepted
supersedes: 0001
---

# 2020 Sentinel-2 decides road existence, each zone chooses its basemap, and the dataset is ODbL

This ADR replaces [ADR 0001](0001-aerial-authority-with-temporal-override.md). KEL-99 made three changes to the cleaning methodology, and they are recorded together because each one changes what the published labels are.

## Decisions

- **The 2020 Sentinel-2 image decides whether a road exists, confirmed with the aerial image.** The aerial image is the reference imagery in the glossary. The labels describe the Sentinel-2 image they are paired with. An annotator who finds a disagreement between the labels and the imagery judges it on Sentinel-2, and uses the aerial image to confirm what Sentinel-2 shows. The aerial image still decides where a road lies. When either image is unclear, the raw label stands. A narrow road that Sentinel-2 cannot resolve at 10 m is not removed on that basis alone.
- **There is no temporal reason.** ADR 0001 asked annotators to tell a road that changed between the two captures from a road the labels simply got wrong, and to give the first one the `temporal` reason. Annotators did not separate the two consistently. A road added on the imagery's evidence gets `identified_satellite_road`, and one deleted gets `identified_satellite_no_road`, whatever the cause. `migrate-zones` maps the old `temporally_added` and `temporally_removed` reasons to these.
- **Each zone has its own basemap.** A zone's raw labels come from either CDNGI or Overture, and the other one is the zone's reference source. Overture maps urban roads better than CDNGI, so `_Urban` zones start on Overture and the rest start on CDNGI. The annotator can switch, and the zone's `basemap` file records the choice. Only the chosen version goes into the dataset.
- **The dataset is released under ODbL 1.0.** Overture's transportation theme and OpenStreetMap, which it builds on, are ODbL. Overture geometry now reaches the labels both as raw labels in Overture zones and as accepted proposals, so the published labels are a derivative database. OpenStreetMap's own guidance says ODbL with attribution is the way to publish one, and the maintainer accepts it. `generate` writes a `LICENSE` file with the ODbL notice and an `ATTRIBUTION` file that credits Overture Maps Foundation, OpenStreetMap contributors and CDNGI at the dataset root, and states `licence: ODbL-1.0` in `manifest.json`. That field is contract 1.1.0.
- **ADR 0003's attribution rule covers raw labels too.** Every label row records its `data_source`, whether it is a raw label or a copied proposal, so the published labels can list and count the rows from each source.

## Considered options

- **Keep ADR 0001's temporal override.** Turned down. The split between `temporally_*` and `identified_satellite_*` rested on a judgement annotators could not make consistently, and the paper reports the reasons.
- **Aerial image only.** Turned down, as in ADR 0001. It labels roads built or removed after 2020 that the paired image cannot show.
- **One basemap for every zone.** Turned down. In urban zones annotators spent their time fixing CDNGI where Overture was already right.
- **Publish under a licence of our own and keep Overture out of the labels.** Turned down. ADR 0003 already lets Overture geometry into the labels, and an Overture basemap needs it in every raw label of the zone.

## Consequences

- Anyone who publishes an adapted version of the dataset must share it under ODbL, and anyone who uses it publicly must credit the sources in `ATTRIBUTION`.
- The `licence` field and the two files apply to every dataset `generate` writes, including a raw dataset built from CDNGI alone.
- CDNGI's terms have not been checked against ODbL. [Open directions](../cleaning/open-directions.md) lists it.
- A 1.1 reader still reads a 1.0.0 dataset. Its manifest has no `licence`, and the reader reports none.
