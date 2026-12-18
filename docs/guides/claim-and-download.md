# File Downloads

Download from the shared Drive.

## Download the zone package

Each zone package is a folder named after its zone in the shared Drive. Ask kelviy for the link.

1. In the shared Drive, open the folder with your annotator code, `A`, `B` or `C`. It holds `Shared/`, with your own copy of each shared zone, and `Train/`, `Val/` and `Test/`, with the zones you own. Find the folder of the zone you claimed.
2. Download the whole folder. Drive downloads a folder as a zip file.
3. Unzip it into `<zones-dir>`, a folder you choose for zone packages. You get `<zones-dir>/<zone>/`.
4. Check that `<zone>.qgs`, `label_base`, `cdngi/` and `overture/` are in that folder.
5. Start QGIS.
6. Select **Project > Open**, then select `<zone>.qgs`.

The review queue panel docks on the right and goes to the first item that is not done. If the panel does not show, select **Plugins > ROSA review queue > Review queue panel**. Continue with [Review with the plugin](review-with-plugin.md).

!!! note "Screenshot: a zone project just opened, with the review queue panel docked on the right"

## What is in a zone package

Kelviy built the package with `build-zones` and then ran the detectors on it with `detect`. The GeoPackages already hold the detectors' flags and proposals when you download them.

The package holds two versions of the zone, one per road label base: in `cdngi/` the raw labels come from CDNGI, in `overture/` from Overture. You clean one of them, the one the `label_base` file names. [Review with the plugin](review-with-plugin.md#choose-the-road-label-base) explains how to switch.

| File | What it is |
| --- | --- |
| `<zone>.qgs` | The QGIS project. Open this file. |
| `label_base` | `cdngi` or `overture`, the version you clean and the one that is published. |
| `<zone>_s2_rgbnir.tif` | The zone's Sentinel-2 red, green, blue and near-infrared bands, each contrast-enhanced for viewing. |
| `<zone>_buildings.gpkg` | Overture buildings clipped to the zone, shared by both versions. |
| `<label_base>/<zone>.gpkg` | The version's zone GeoPackage. It holds the layers `raw_labels`, `labels`, `tiles`, `flags` and `detector_runs`, and the tables `label_reasons`, `added_road_classes` and `package_metadata`. The review queue adds `flag_deletions`, `review_position`, `proposal_rows` and `connector_vertices` the first time it writes. |
| `<label_base>/<zone>_reference.gpkg` | The reference source's roads clipped to the zone, with `road_class`: Overture in `cdngi/`, CDNGI in `overture/`. |

All paths in the project are relative, so you can put the folder anywhere. Move or copy the folder as a whole.

The project shows these layers, from top to bottom:

- **Flags (points)** and **Flags (areas)**: the detectors' flags.
- **Labels**: the layer you edit, coloured by `status`.
- **Raw labels**: the frozen raw labels, read-only, drawn as a yellow casing under the labels.
- **Reference roads**: the reference source, the one that is not your road label base, read-only.
- **Reference roads (all classes)**: the same reference source with every road class, tracks and footpaths included, read-only and hidden when the project opens.
- **Tiles**: kept tiles outlined in cyan. You edit only inside kept tiles.
- **Buildings**: Overture buildings with a light orange fill, read-only and hidden when the project opens. Turn them on to judge whether a faint line leads to houses. Snapping never uses them.
- **Sentinel-2 RGB** and **Sentinel-2 false colour**: hidden when the project opens.
- **NGI aerial**: the reference imagery, loaded from the web.

[Review with the plugin](review-with-plugin.md) and [Clean by hand in QGIS](clean-by-hand.md) explain how to use each layer.
