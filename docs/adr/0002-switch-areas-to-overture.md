---
status: accepted
---

# Annotators may switch an area's labels to Overture

CDNGI, the raw label source, is weak in places, most of all in urban areas, where Overture often maps the streets more completely. So an annotator may switch an area's labels to Overture from the review panel. Every label road that touches a box they drag is set to `deleted`, and the Overture roads there come in as `added` rows. Both carry the defect `replaced`. A switch can be undone exactly. This ends the earlier rule that second sources are flags only.

The team has decided licensing is not an issue here. It accepts the ODbL terms that copied Overture geometry brings to the published labels. The copied rows stay identifiable: each has the defect `replaced`, and the zone's `source_switch_rows` table records which Overture road each came from.

## Considered options

- **Flags only, draw every road from the imagery.** The earlier rule. Rejected for urban areas, where redrawing a street network by hand costs far more than checking Overture's.
- **Cut roads at the box edge.** Switch only the part of each road inside the box. Rejected because it breaks roads at the edge. A switch takes whole roads instead.
- **Copy single roads only.** Not needed as its own tool: a click with the switch tool switches the roads under the click.
