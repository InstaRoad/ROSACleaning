# ROSA cleaning: open directions

Options for the ROSA label cleaning that are deliberately **not** in the current cleaning spec. They are recorded here so the team can decide later. Each one changes the methodology the paper reports, so adopting one means updating the spec and the affected ADRs.

## Copying geometry from a second source

**Decided:** annotators may switch an area's labels to Overture from the review panel. [ADR 0002](../adr/0002-switch-areas-to-overture.md) records the decision, including licensing. Copied rows carry the defect `replaced`, and the zone's `source_switch_rows` table records which Overture road each came from, so statistics can separate them from roads drawn from imagery.

**Still open:** copying from OpenStreetMap, and measuring how much annotator time a switch saves compared with tracing.

## Moving tiles to cover more valuable roads

**Current rule:** the tile grid is fixed by the baseline regeneration, and annotators edit only within `kept` tiles.

**Possible direction:** shift or re-place tiles within a zone so they cover more of the valuable roads, instead of the fixed grid from the zone origin.

- Not planned yet. It would change the tile set, the baseline vs cleaned comparison and possibly the split statistics, so it would need its own decision.

## Model-assisted detectors

**Current rule:** all detectors are model-agnostic (geometry rules plus disagreement with a second source) on every split.

**Possible direction:** use GeoSAMRoad predictions to flag (option C) or propose geometry for (option D) suspected missing or phantom roads, on train/val only.

- **Never on test:** it would bias evaluation towards our own model.
- **Known problems:** the model was trained on the same noisy CDNGI labels, so it tends to agree with their errors. It has memorised the train tiles unless k-fold retrained. At about 50 APLS it would produce many false proposals.
- **Likely not pursued** before the 5 Dec 2026 deadline.
