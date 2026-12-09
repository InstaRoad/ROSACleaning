# Hand back your zone

Upload your cleaned zone and mark it done.

Hand back a zone when every item in its review queue is done and you have fixed the rest by hand, as described in [Review with the plugin](review-with-plugin.md) and [Clean by hand in QGIS](clean-by-hand.md). Terms such as zone GeoPackage, road label base and cleaning work are defined in the [glossary](../glossary.md).

Hand back the whole zone folder, `<zone>/`, as it is. Don't pick out a version. The version the `label_base` file names is the one that is published, so check that it names the road label base you cleaned on. The review queue panel's **Road label base** list shows it.

## Close QGIS

While QGIS has a zone GeoPackage open, it writes your changes to a separate file next to it, `<label_base>/<zone>.gpkg-wal`. Changes in that file are not yet in `<zone>.gpkg`. When QGIS closes the GeoPackage, it moves them into `<zone>.gpkg` and deletes the `-wal` file.

1. Select **Save Layer Edits** on the toolbar, or select **Layer > Save Layer Edits**.
2. Quit QGIS.
3. List the zone folder:

    ```sh
    ls <zones-dir>/<zone>/cdngi/ <zones-dir>/<zone>/overture/
    ```

4. Check that neither folder has a `<zone>.gpkg-wal` file.

If a `-wal` file is still there after QGIS crashed, start QGIS, open `<zone>.qgs`, and quit QGIS again. That writes the edits from the `-wal` file into `<zone>.gpkg`. Do not delete a `-wal` file yourself, because your last edits may be in it.

`build-zones` also refuses a zone that has a `-wal` file, so a forgotten `-wal` file blocks kelviy too.

## Check the zone

Run `check-zones` from `<repo>` on the zone you are handing back:

```sh
.venv/bin/python -m sentinel2data.cli check-zones --zones-dir <zones-dir> --zone <zone>
```

It checks both versions, because you hand back both. It prints `<zone>: ready to hand back (road label base <label_base>)` when the zone passes, naming the version that is published. Otherwise it prints `Not ready <zone>: <problem>` for each problem and exits with code 1. A problem in one version starts with its road label base, for example `Not ready <zone>: overture: label fid 7: ...`. A zone is not ready when:

- QGIS still has a version open, so a `-wal` file is next to it. Close QGIS as above.
- The zone has no `label_base` file, or one that names neither `cdngi` nor `overture`. Pick the road label base in the review queue panel's **Road label base** list, which writes the file.
- The zone is a package from before the road label base choice, one flat `<zone>.gpkg`, or a version is of an older package version. Ask kelviy to migrate it.
- A file is missing: the project, the Sentinel-2 image, or a version's `<zone>.gpkg` or `<zone>_reference.gpkg`. Or a version's GeoPackage records the other road label base, because a file was copied into the wrong folder. Put the zone folder back as you received it, or ask kelviy to rebuild it.
- A label row has a reason its status does not allow, or a status that does not exist. The QGIS form refuses most of these, and the check catches any that get past it. The message names the row's fid and a point on it in the zone CRS, for example `label fid 7: illegal status/reason pair: deleted with reason 'gap'; deleted allows stub, ... (at 370312.5, 6249300.0)`. Open the zone in QGIS, fix the row with the reasons in [Reason values](clean-by-hand.md#reason-values), save, quit QGIS and run the check again.

`migrate-zones`, and the assembler once it is built, run the same reason check.

## Assembler

The assembler turns the cleaned zones into tiles again, as [Assemble and retile](assemble-and-retile.md) describes. It publishes only the version the zone's `label_base` file names. That step is not built yet.
