# Clean by hand in QGIS

Keep, modify, add and delete roads in the labels layer

You edit one layer, **Labels**. Every row in it is a road. Each row has a `status` that says what you did to it, and a `reason` that says why. The packager filled the layer with a copy of the raw labels, all with `status = kept`. The job is to change only the rows that disagree with the reference imagery, and to set `status` and `reason` on each one you change. Hopefully, the [review queue plugin](review-with-plugin.md) does most of the simple cases with one key. This page covers everything you draw yourself.

Terms are defined in the [glossary](../glossary.md).

Before you start, finish [Setup](setup.md) and [File Downloads](claim-and-download.md). To open the zone, select **Project > Open** (++ctrl+o++) and choose `<zone>.qgs` in the zone package folder. Open the `.qgs` file, not the `.gpkg` file. The `.qgs` file holds the styles, drop-down lists and rules that this page relies on.

## The layers

The **Layers** panel lists the layers of the zone project. If you cannot see the panel, select **View > Panels > Layers**. Tick or untick the box next to a layer to show or hide it. The layers are listed here from top to bottom.

| Layer | What it is | How it is drawn |
| --- | --- | --- |
| **Flags (points)** | Point flags from the detectors: `gap`, `stub`, `duplicate` and `crossing`. | Each type has its own colour and marker. `gap` is a pink diamond, `stub` a red circle, `duplicate` a purple square and `crossing` a brown triangle. Each flag is labelled with its fid and its type, then `reviewed` once someone has reviewed it, for example `#12 stub · reviewed`. The fid is the number the review panel names the flag by. |
| **Flags (areas)** | Area flags from the reference source: `additional_reference_road`, `missing_reference_road` and `invalid_car_reference_road`. | `additional_reference_road` is a red box, `missing_reference_road` a purple box and `invalid_car_reference_road` a brown box, each with a light fill. |
| **Labels** | The layer you edit. One row per road. | Coloured by `status`. `kept` is blue, `modified` orange and `added` green. `deleted` is a grey dashed line. `proposed` is a magenta dashed line. |
| **Final preview** | The labels as they will ship: only `kept`, `modified` and `added` rows. Read-only. | Hidden at start. Each road is a yellow line as wide as it is in the training mask, twice its `buffer` in metres. |
| **Raw labels** | The frozen raw labels from your road label base, CDNGI or Overture. Read-only. | A wide yellow line under the labels. Where a label still matches its raw label, you see a blue line with a yellow casing. |
| **Reference roads** | Roads from the reference source, the one that is not your road label base, clipped to the zone. Read-only. | A line of white circles with a black outline. |
| **Tiles** | The tile grid of the zone. | Kept tiles have a cyan outline. `dropped_no_road` tiles are hatched grey. `dropped_nan` and `untiled` tiles are greyed out. |
| **Sentinel-2 RGB** | The 2020 Sentinel-2 image of the zone in true colour. | Hidden at start. |
| **Sentinel-2 false colour** | The same image with NIR shown as red. | Hidden at start. Vegetation is red. Roads, bare ground and buildings are not. |
| **NGI aerial** | The reference imagery, a high-resolution aerial image loaded from the internet. | Visible at start. Needs a network connection. |

The project also has four map themes, in the **Map Themes** button above the **Layers** panel: **Sentinel-2 RGB**, **NGI aerial** and **Sentinel-2 false colour** show the flags, labels, raw labels, reference roads and tiles over that imagery, and **Final preview** shows the Final preview over Sentinel-2 RGB. The project opens in **NGI aerial**. The review plugin puts them on keys `1` to `4`.

A reviewed flag turns grey and faint. A flag no one has reviewed keeps its colour.

!!! note "Screenshot: the Layers panel of a freshly opened zone, with the map showing labels over the NGI aerial and the cyan tile outlines"

## QGIS basics

QGIS tools act on the **active layer**. The active layer is the one highlighted in the **Layers** panel. Click **Labels** in the panel before you use any tool on this page.

### Start and save edits

1. In the **Layers** panel, click **Labels**.
2. Select **Layer > Toggle Editing**, or click the pencil button on the **Digitizing** toolbar. Small vertex markers appear on the roads, and the editing tools become active.
3. Make your edits.
4. Select **Layer > Save Layer Edits**, or click the save button next to the pencil on the **Digitizing** toolbar. QGIS writes your edits to the zone GeoPackage.

Your work lives in the GeoPackage, not in the project file. Saving the project does not save your edits. You can leave editing on for the whole session and save layer edits as you go.

If a toolbar is missing, select **View > Toolbars** and tick it. This page uses the **Digitizing**, **Advanced Digitizing**, **Snapping** and **Attributes** toolbars.

!!! note "Screenshot: the Digitizing toolbar with Toggle Editing and Save Layer Edits marked"

### Open the attribute form

The attribute form shows the fields of one road, and you set `status`, `reason` and `road_class` in it. The fields behave as follows:

- `status`, `reason` and `road_class` are drop-down lists of the allowed values. You cannot type other values.
- `reason` lists only the reasons the row's `status` allows. Set `status` first, then `reason`.
- `raw_id`, `buffer` and `scale_class` are read-only.
- `annotator` fills itself with your full name each time you save a change to the row.

There are three ways to open the form:

- **On draw.** When you finish a new line with **Add Line Feature**, the form opens by itself.
- **With Identify.** Click the **Identify Features** button on the **Attributes** toolbar, then click a road. The **Identify Results** panel opens. Click the **View Feature Form** button at the top of that panel. While editing is on, you can change the fields in the form.
- **With the attribute table.** Right-click **Labels** in the **Layers** panel and select **Open Attribute Table** (++f6++). Each row is a road. Click a cell to change it while editing is on.

!!! note "Screenshot: the attribute form of a Labels row, with the status, reason and road_class drop-downs open"

### Reshape a road with the Vertex tool

1. Turn editing on for **Labels**.
2. On the **Digitizing** toolbar, click the **Vertex Tool** button. Use the drop-down next to it to pick **Vertex Tool (Current Layer)**, so you cannot edit other layers by mistake.
3. Click a vertex to pick it up. Move the mouse and click again to put it down.
4. To add a vertex, double-click on the line where you want it.
5. To remove a vertex, click it so that it is selected, then press ++delete++.

!!! note "Screenshot: the Vertex tool moving one vertex of a road"

### Draw a road with Add Line Feature

1. Turn editing on for **Labels**.
2. On the **Digitizing** toolbar, click the **Add Line Feature** button.
3. Left-click on the map for each vertex of the road.
4. Right-click to finish the line. The attribute form opens.
5. To cancel a line before you finish it, press ++esc++.

!!! note "Screenshot: Add Line Feature mid-way through drawing a road, and the attribute form that opens when it is finished"

### Cut a road with Split Features

**Split Features** cuts one row into two rows. Both pieces keep every attribute of the original row, `raw_id` included. You need it to delete or move only part of a road.

!!! tip "Faster from the review queue panel"
    The panel's **Cut road** button (`C`) cuts a road with one click, and **Delete piece** (`D`) sets the piece you pick to `deleted` and the rest of the raw road to `modified`. See [Edit roads from the panel](review-with-plugin.md#edit-roads-from-the-panel).

1. Turn editing on for **Labels**.
2. Select **Edit > Edit Geometry > Split Features**, or click the **Split Features** button on the **Advanced Digitizing** toolbar.
3. Left-click on one side of the road, then left-click on the other side, so that your line crosses the road where you want to cut it.
4. Right-click to finish. The road is now two rows.

!!! note "Screenshot: Split Features cutting a road, with the two pieces selected afterwards"

### Turn on snapping and tracing

Snapping makes a new vertex jump onto an existing vertex, so that two roads meet exactly. The road graph that the dataset is built from joins roads only where they share a vertex. A road that ends a few centimetres short of another road is not connected.

Snapping is off when the project opens. The project sets it to snap to vertices of **Labels** and **Raw labels** only, within 12 pixels. It never snaps to **Reference roads**.

1. If the **Snapping** toolbar is hidden, select **View > Toolbars > Snapping Toolbar**.
2. Click the magnet button to turn snapping on, or press ++s++.
3. To trace along an existing road while you draw, click the **Tracing** button on the same toolbar, or press ++t++. Tracing needs snapping to be on.
4. To check which layers it snaps to, open the drop-down next to the magnet button and select **Open Snapping Options**. Leave the advanced setting in place. QGIS's default setting snaps to every layer, **Reference roads** included.

The ++s++ and ++t++ keys belong to QGIS while the map has focus. While the review queue panel has focus, the panel takes these keys instead. See [Review with the plugin](review-with-plugin.md).

!!! note "Screenshot: the Snapping toolbar with snapping and tracing on, and the snapping options showing Labels and Raw labels ticked"

## Keep a road

A road that matches the reference imagery needs nothing.

1. Leave the row as it is. Its `status` stays `kept` and its `reason` stays empty.

Leave the fields of a kept road alone, even to set a value back. A save stamps your name in `annotator`, and that counts as cleaning work even when nothing else changed.

## Modify a road

Modify a road when it exists in the reference imagery but its line is wrong. Examples are a road drawn off to one side, a curve cut short, or a road that stops short of the road it joins.

1. Turn editing on for **Labels**.
2. Reshape the road with the [Vertex tool](#reshape-a-road-with-the-vertex-tool). Follow the centre of the road in the **NGI aerial** layer.
3. Open the [attribute form](#open-the-attribute-form) for the road.
4. Set `status` to `modified`.
5. Set `reason`: `misalignment` when the label lies off the road in the imagery, or `moved` when the road itself has changed, for example it was extended or its curve redrawn. See [Reason values](#reason-values).
6. Click **OK**, then save layer edits.

!!! warning "Moving a raw road does not set `modified` for you"
    QGIS does not change `status` when you move vertices. A road you reshaped still reads `kept` until you set `status = modified` yourself. Check the colour on the map. A modified road is orange. A blue road is still `kept`.

To change only part of a road, split it first with [Split Features](#cut-a-road-with-split-features). Then reshape the piece that is wrong and set that piece to `modified`.

!!! note "Screenshot: a misaligned road before and after the fix, with the form showing status = modified and reason = misalignment"

## Add a road

Add a road when the reference imagery shows a road that the labels do not have.

!!! warning "Never copy a reference road by hand"
    Use **Reference roads** to find where to look. Draw every vertex from the imagery. Never copy, paste or trace a reference road into **Labels**. Reference roads enter the labels only through the review panel: an `additional_reference_road` proposal, **Copy to labels** (`O`) or **Replace area** (`B`). Each records the source as `data_source`. A hand copy carries no such mark. Snapping already ignores the reference layer, but nothing stops a copy and paste.

1. Turn editing on for **Labels**.
2. Turn snapping on (++s++), so that the new road meets the roads it joins.
3. Click **Add Line Feature** and draw the road along its centre in the **NGI aerial** layer. Start and end on a vertex of the road it joins.
4. Right-click to finish. The form opens with `status = added` and the road label base's default `road_class`, its small class, already set: **Street** on CDNGI, **residential** on Overture.
5. Set `reason`: `identified_satellite_road` for a road you found in the imagery, `additional_reference_road` for one a reference flag pointed you to, or `gap` for a short connector. A road that only the 2020 Sentinel-2 image shows is also `identified_satellite_road`.
6. If the road is wider than a street, change `road_class` to the medium or large class in the list. `scale_class` and `buffer` follow `road_class` by themselves.
7. Click **OK**, then save layer edits.

The classes come from your road label base, so a road you add matches the rest of the zone:

| Road label base | `road_class` | `scale_class` | `buffer` |
| --- | --- | --- | --- |
| CDNGI | Street | small | 4 m |
| CDNGI | Other Road | medium | 5 m |
| CDNGI | Main Road | large | 8 m |
| Overture | residential | small | 4 m |
| Overture | unclassified | medium | 5 m |
| Overture | primary | large | 8 m |

If the new road meets another road in the middle of a segment, the other road has no vertex there. Add one with the [Vertex tool](#reshape-a-road-with-the-vertex-tool) at the junction, on top of your road's end. Leave that road's `status` as it is. The vertex lies on its line, so a `kept` road is still `kept`. The plugin does the same when it accepts a gap connector.

!!! note "Screenshot: a new road drawn with snapping on, and the form that opens with status = added and road_class = Street"

## Delete a road

Delete a road when the reference imagery shows no road there. Examples are a road the imagery does not show at all, or a short dead-end stub.

!!! warning "Never delete a row. Set `status = deleted`."
    Do not use **Delete Selected** or press ++delete++ on a selected road. Every raw road must keep its row, so that the cleaned labels trace back to the raw labels. QGIS cannot block the delete tool, so this is up to you. If you delete a row by mistake, press ++ctrl+z++ before you save, or select **Layer > Toggle Editing** and choose to discard the edits.

1. Turn editing on for **Labels**.
2. Open the [attribute form](#open-the-attribute-form) for the road.
3. Set `status` to `deleted`.
4. Set `reason`, usually `identified_satellite_no_road`, `missing_reference_road` or `stub`.
5. Click **OK**, then save layer edits. The road turns into a grey dashed line.

To delete only part of a road, split it first with [Split Features](#cut-a-road-with-split-features). Set the unwanted piece to `deleted`. Leave the other piece `kept`. It still lies on its raw road, so it is not modified.

!!! note "Screenshot: a road the imagery does not show, set to status = deleted, drawn as a grey dashed line"

## Reason values

Every row you change gets one `reason`. Each status allows its own reasons, and the `reason` drop-down offers only those. A `kept` row has no reason, and neither does a magenta `proposed` row.

| `status` | `reason` | Use it when |
| --- | --- | --- |
| `added` | `gap` | A road stops short of a road it clearly joins. Add the short connecting road. |
| `added` | `additional_reference_road` | The reference source has a road that the labels do not, and the reference imagery shows it. Accept its proposal, or draw it from the imagery. |
| `added` | `identified_satellite_road` | You found a road in the imagery that the labels do not have, with no flag pointing at it. This includes a road that only the 2020 Sentinel-2 image shows. See [Check a road on Sentinel-2](#check-a-road-on-sentinel-2). |
| `added` | `replaced` | You redrew a road as a new row instead of editing its label. Give the old row `deleted` with `replaced` too. The panel's **Replace area (B)** sets it on every reference road it copies in. |
| `deleted` | `stub` | A short dead-end branch sticks out where the imagery shows no road. The detector looks at branches shorter than 30 m. |
| `deleted` | `missing_reference_road` | The reference source has no road where the label has one, and the reference imagery shows none either. |
| `deleted` | `invalid_car_reference_road` | The label is a track or path that a car can't drive, which the reference source marks as a non-car class. |
| `deleted` | `identified_satellite_no_road` | You found a label where the imagery shows no road, with no flag pointing at it. This includes a road that the 2020 Sentinel-2 image clearly lacks. |
| `deleted` | `duplicate` | Two labels lie on the same road. Delete the extra one. |
| `deleted` | `replaced` | You redrew this road as a new row. Give the new row `added` with `replaced` too. The panel's **Replace area (B)** sets it on every label road it deletes. |
| `modified` | `misalignment` | The road exists but the line lies off its centre in the reference imagery. |
| `modified` | `crossing` | Two roads cross without a shared vertex, and you add the junction vertex. |
| `modified` | `moved` | The road itself has changed, for example it was extended or its curve redrawn. |

A multi-lane road, such as a highway, gets one line down its middle. That is how CDNGI labels it in Cape Town and Johannesburg. The methodology still has this standard as open, so check with kelviy before you clean many of them.

Package version 3 removed `temporally_added`, `temporally_removed` and `parallel_lines`. `migrate-zones` turns the temporal reasons into the `identified_satellite_*` ones, and refuses a zone with a `parallel_lines` row until you give that row another reason.

QGIS refuses to save a row whose status and reason do not go together. If **OK** stays greyed out in the form, check the `reason`.

The reference imagery decides where a road lies. The 2020 Sentinel-2 image decides whether it exists, and you confirm what it shows with the reference imagery. When either image is unclear, the raw label stands. You don't have to judge whether a disagreement comes from a road built or removed after 2020. [ADR 0004](../adr/0004-satellite-existence-basemap-per-zone-and-odbl.md) records this rule.

### Check a road on Sentinel-2

The aerial imagery is not from 2020, but the labels must describe the 2020 Sentinel-2 image. A road built after 2020 shows in the aerial but not in Sentinel-2.

1. In the **Layers** panel, tick **Sentinel-2 false colour**. It draws above **NGI aerial**.
2. Look along the road. Vegetation is red. A road, bare ground and buildings are not red, so a road through vegetation shows as a thin line that is not red.
3. Tick and untick the layer to compare it with the aerial. **Sentinel-2 RGB** gives a true-colour view of the same image.
4. Decide as follows:
    - If Sentinel-2 clearly shows no road where the aerial shows one, delete the label with `reason = identified_satellite_no_road`.
    - If Sentinel-2 clearly shows a road that the aerial does not, add it with `reason = identified_satellite_road`. Trace it from Sentinel-2, and do not correct it for misalignment.
    - If you are not sure, leave the label as it is.
5. Untick the Sentinel-2 layer to see the aerial again.

Sentinel-2 pixels are 10 m wide, so a narrow road may not show at all. Don't delete a road only because it is too narrow to see in Sentinel-2.

!!! note "Screenshot: the same place in NGI aerial and in Sentinel-2 false colour, with a new road visible only in the aerial"

## Rules

- **Edit only inside kept tiles.** Kept tiles have a cyan outline. Only kept tiles become part of the dataset, so edits elsewhere are lost effort.
- **Never copy reference geometry.** Reference roads are a hint for where to look. Draw from the imagery.
- **An existing road keeps its class.** A row with a `raw_id` keeps the `road_class` of its raw road. QGIS refuses to save a change to it. Only a road you added can take one of the road label base's added classes.
- **`scale_class` and `buffer` follow `road_class`.** They are read-only and are set again on every save.
- **Never delete a row.** Set `status = deleted`.
- **Never merge rows.** Each row traces back to at most one raw road. Splitting is fine. Joining two rows into one is not.

## Tips and tricks

- **Save often.** Select **Layer > Save Layer Edits** after every few fixes. A crash loses only unsaved edits.
- **Undo** with ++ctrl+z++. Undo works only back to your last save. The review queue plugin saves your open edits before each action, so undo cannot reach past the last key you pressed in the panel.
- **Zoom with the mouse wheel and pan by dragging with the middle button.** The **Pan Map** button on the **Map Navigation** toolbar also pans.
- **Zoom to a road.** Open the attribute table, right-click a row, and select **Zoom to Feature**.
- **Filter the attribute table.** Click **Show All Features** at the bottom left of the attribute table and select **Advanced Filter (Expression)**. Type an expression such as `"raw_id" = 124` or `"status" = 'deleted'`.
- **Hide layers that get in the way.** Untick **Raw labels** to see the imagery under a road. Untick **Flags (areas)** when a box hides what you need to see.
- **Check for a missing reason.** Every `added`, `deleted` or `modified` road needs a `reason`. The form refuses to save one without it, but an edit made outside the form can still leave it empty. Filter the attribute table on `"status" IN ('added', 'deleted', 'modified') AND "reason" IS NULL` to find the rows you missed.
- **Leave proposals to the plugin.** A magenta dashed line is a proposal. Press `A` or `X` on it in the review queue panel. If the road runs elsewhere, draw it by hand and press `V` on the proposal.

### Find the flags no one has reviewed

A flag keeps its colour until someone reviews it. To list the flags left, right-click **Flags (points)** or **Flags (areas)**, open the attribute table, and filter it on `NOT coalesce("reviewed", false)`. Right-click a row and select **Zoom to Feature**. Fix each one with the recipes on this page, then press `V` on it in the review queue panel.

## Troubleshooting

### QGIS refuses to save a road class change

The form or the save shows a constraint message: *A road takes one of the road label base's added road classes; an existing road may keep its raw class.*

- Pick one of the classes in the drop-down list: **Street**, **Other Road** or **Main Road** on CDNGI.
- For a row with a `raw_id`, you can also set `road_class` back to its raw value. To see the raw value, click the road with **Identify Features** and look at the **Raw labels** result.

To change a road's category, use the [category pass](review-with-plugin.md#check-road-categories) in the review panel instead of the form: it also sets the row's `status` and `reason`.

Some existing roads have a class, such as National Road, that is not in the drop-down list. That is expected. Leave the value as it is.

### `annotator` is empty, or the panel says your full name is missing

QGIS fills `annotator` with the full name of your computer account. With no full name set, `annotator` stays empty and the review queue panel refuses to write.

1. Set a full name for your account, for example `Jane Doe`. [Setup](setup.md) shows how on Linux and macOS.
2. Quit QGIS and open it again, so that it reads the new name.

Rows you saved before the fix keep an empty `annotator` until you change and save them again. Tell kelviy which zone it was.

### A zone is refused because of a `-wal` file

The packager or `detect` refuses the zone because `<zone>.gpkg-wal` exists next to `<zone>.gpkg` in `cdngi/` or `overture/`. A `-wal` file means QGIS has the GeoPackage open, and edits may still be waiting in that file.

1. Save layer edits in QGIS.
2. Select **Project > Close**, or quit QGIS. The `-wal` file goes away when QGIS closes the GeoPackage.
3. If QGIS crashed and the `-wal` file is still there, open the `.qgs` project again, then close it properly.

Do not delete the `-wal` file by hand. It can hold edits that are not in the `.gpkg` file yet. Close the zone before you [hand it back](hand-back.md).
