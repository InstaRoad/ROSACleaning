from pathlib import Path
from typing import Annotated, List, Optional, Tuple
import typer
import yaml

from sentinel2data.supplementary.roads import RoadVectorExtractor
from sentinel2data.generator.config import EXCLUDED_ROAD_CLASSES
from sentinel2data.generator.pipeline import make_rosa_pipeline

app = typer.Typer(help="ROSA Dataset CLI")

DATASET_HELP = "Base path to the ROSA dataset directory"
DatasetDir = Annotated[Path, typer.Option(help=DATASET_HELP)]


@app.callback()
def _main(
    ctx: typer.Context,
    config: Annotated[
        Optional[Path],
        typer.Option("--config", help="Check example config or cli.py for config options"),
    ] = None,
):
    """The flag (--config) pre-fills each command's options."""
    if config is not None:
        loaded = yaml.safe_load(config.read_text()) or {}
        ctx.default_map = {**(ctx.default_map or {}), **loaded}


@app.command()
def generate(
    roads: Annotated[
        Path, 
        typer.Option(help="Cleaned geoparquet roads. Use `roads` command")
    ],
    imagery_dir: Annotated[
        Optional[Path],
        typer.Option(help="Pre-split imagery root folder containing train, val, test of imagery"),
    ],
    output_dir: Annotated[
        Optional[Path], 
        typer.Option(help="Output dataset directory")
    ],
    tile_size: Annotated[
        int, 
        typer.Option(help="Tiling size in pixels")
    ] = 512,
    patch_size: Annotated[
        int, 
        typer.Option(help="Image COG internal block size")
    ] = 256,
    exclude_road_class: Annotated[
        List[str],
        typer.Option(help="Road class removed before any label is produced. Repeat for several"),
    ] = list(EXCLUDED_ROAD_CLASSES),
    keep_all_road_classes: Annotated[
        bool,
        typer.Option(help="Exclude no road classes (ignores --exclude-road-class)"),
    ] = False,
):
    """Generate the ROSA dataset from a pre-split imagery root, then check it
    against the dataset contract. Fails if the dataset breaks the contract."""
    import rosa_contract

    metadata_path = make_rosa_pipeline(
        imagery_dir=imagery_dir,
        output_dir=output_dir,
        roads_parquet_path=roads,
        tile_size=tile_size,
        patch_size=patch_size,
        excluded_road_classes=() if keep_all_road_classes else tuple(exclude_road_class),
    ).run()
    if metadata_path is None:
        return
    report = rosa_contract.validate(metadata_path.parent)
    typer.echo(str(report))
    if not report.ok:
        raise typer.Exit(1)


@app.command()
def package_zones(
    roads: Annotated[
        Path,
        typer.Option(help="The baseline roads parquet that `generate` was run with"),
    ],
    imagery_dir: Annotated[
        Path,
        typer.Option(help="Pre-split imagery root (train, val, test) that `generate` was run with"),
    ],
    dataset_dir: Annotated[
        Path,
        typer.Option(help="Baseline dataset directory written by `generate` (holds tile_status/)"),
    ],
    output_dir: Annotated[
        Path,
        typer.Option(help="Directory to write one folder per zone into"),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Zone filename stem to package. Repeat for several; default all zones"),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(help="Repackage zones whose GeoPackage already holds cleaning work (old file kept as .bak)"),
    ] = False,
    overture: Annotated[
        Optional[Path],
        typer.Option(help="Second-source roads parquet (the `overture.path` that `detect` compares with). "
                          "Each zone gets a read-only Overture roads layer clipped to it"),
    ] = None,
):
    """Package zones for cleaning: a zone GeoPackage and a QGIS project per zone."""
    from sentinel2data.cleaning.packager import ZoneHasCleaningWork, ZoneIsOpen, find_zones, package_zone

    if overture is not None and not overture.expanduser().is_file():
        raise typer.BadParameter(f"No second-source roads file at {overture}", param_hint="--overture")
    zones = find_zones(imagery_dir)
    names = list(zone) if zone else sorted(zones)
    unknown = [n for n in names if n not in zones]
    if unknown:
        raise typer.BadParameter(f"No zone COG under {imagery_dir} for: {', '.join(unknown)}")

    refused = []
    for name in names:
        try:
            folder = package_zone(
                zones[name], roads_path=roads, dataset_dir=dataset_dir,
                output_dir=output_dir, overwrite=overwrite,
                overture_path=overture.expanduser() if overture else None,
            )
        except (ZoneHasCleaningWork, ZoneIsOpen) as exc:
            refused.append(name)
            typer.echo(f"Refused {name}: {exc}", err=True)
            continue
        typer.echo(f"Packaged {name} -> {folder.root}")

    if refused:
        typer.echo(f"{len(refused)} zone(s) not repackaged (cleaning work, or open elsewhere): {', '.join(refused)}", err=True)
        raise typer.Exit(1)


def _packaged_zones(zones_dir, names) -> dict:
    """zone filename -> zone GeoPackage under ``zones_dir``, for ``names`` or
    every zone when none are given. An unknown name stops the command."""
    from sentinel2data.cleaning.detect import find_packaged_zones

    zones = find_packaged_zones(zones_dir)
    unknown = [n for n in names or () if n not in zones]
    if unknown:
        raise typer.BadParameter(f"No zone GeoPackage under {zones_dir} for: {', '.join(unknown)}")
    return {n: zones[n] for n in names} if names else zones


@app.command()
def detect(
    zones_dir: Annotated[
        Path,
        typer.Option(help="Directory `package-zones` wrote, one folder per zone"),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Zone filename stem to run on. Repeat for several; default all zones"),
    ] = None,
    detector_config: Annotated[
        Optional[Path],
        typer.Option(help="Detector thresholds and toggles (default src/sentinel2data/configs/detectors.yaml)"),
    ] = None,
):
    """Run the detectors on zone packages and write their flags into each zone GeoPackage."""
    from collections import Counter

    from sentinel2data.cleaning.detect import ZoneSchemaOutdated, detect_zone
    from sentinel2data.cleaning.detectors import DEFAULT_CONFIG_PATH, DetectorConfig
    from sentinel2data.cleaning.packager import ZoneIsOpen

    try:
        config = DetectorConfig.load(detector_config or DEFAULT_CONFIG_PATH)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--detector-config") from exc
    zones = _packaged_zones(zones_dir, zone)

    def counts(found):
        return ", ".join(f"{t} {n}" for t, n in sorted(found.items())) or "no flags"

    total, refused = Counter(), []
    for name, gpkg in zones.items():
        try:
            zone_counts = detect_zone(gpkg, config)
        except (ZoneIsOpen, ZoneSchemaOutdated) as exc:
            refused.append(name)
            typer.echo(f"Refused {name}: {exc}", err=True)
            continue
        total.update(zone_counts)
        typer.echo(f"{name}: {counts(zone_counts)}")
    typer.echo(f"All zones: {counts(total)}")

    if refused:
        typer.echo(f"{len(refused)} zone(s) not run (open elsewhere, or packaged before the flag contract): {', '.join(refused)}", err=True)
        raise typer.Exit(1)


@app.command()
def rewrite_qgis_project(
    zones_dir: Annotated[
        Path,
        typer.Option(help="Directory `package-zones` wrote, one folder per zone"),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Zone filename stem to rewrite. Repeat for several; default all zones"),
    ] = None,
):
    """Write each zone's QGIS project again with the current styling. Close the zone in QGIS first."""
    from sentinel2data.cleaning.packager import (
        ZoneFolder,
        ZoneIsOpen,
        ZoneProjectIncomplete,
        ZoneVersionMismatch,
        rewrite_zone_project,
    )

    zones = _packaged_zones(zones_dir, zone)

    refused = []
    for name, gpkg in zones.items():
        try:
            project = rewrite_zone_project(ZoneFolder(gpkg.parent, name))
        except (ZoneIsOpen, ZoneProjectIncomplete, ZoneVersionMismatch) as exc:
            refused.append(name)
            typer.echo(f"Refused {name}: {exc}", err=True)
            continue
        typer.echo(f"Rewrote {project}")

    if refused:
        typer.echo(
            f"{len(refused)} project(s) not rewritten (open elsewhere, another package version, "
            "or missing a file): "
            f"{', '.join(refused)}",
            err=True,
        )
        raise typer.Exit(1)


@app.command()
def progress(
    zones_dir: Annotated[
        Path,
        typer.Option(help="Directory `package-zones` wrote, one folder per zone"),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Zone filename stem to report on. Repeat for several; default all zones"),
    ] = None,
):
    """Print how far through its review queue each zone is."""
    from sentinel2data.cleaning import review

    zones = _packaged_zones(zones_dir, zone)
    for name, gpkg in zones.items():
        p = review.progress(gpkg)
        typer.echo(
            f"{name}: {p.done}/{p.total} done, {p.remaining} remaining "
            f"(flags {p.flags_decided}/{p.flags_total} decided, "
            f"kept tiles {p.tiles_reviewed}/{p.tiles_kept} reviewed)"
        )


@app.command("needs-qgis")
def needs_qgis(
    zones_dir: Annotated[
        Path,
        typer.Option(help="Directory `package-zones` wrote, one folder per zone"),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Zone filename stem to list. Repeat for several; default all zones"),
    ] = None,
):
    """List every flag marked needs_qgis, with a point on it in the zone CRS, to fix in QGIS."""
    from sentinel2data.cleaning import review

    for name, gpkg in _packaged_zones(zones_dir, zone).items():
        for item in review.needs_qgis_items(gpkg):
            x, y = item.location
            typer.echo(f"{name}: flag {item.fid} {item.type} at {x:.1f}, {y:.1f}")


@app.command()
def precision(
    zones_dir: Annotated[
        Path,
        typer.Option(help="Directory `package-zones` wrote, one folder per zone"),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Zone filename stem to report on. Repeat for several; default all zones"),
    ] = None,
):
    """Print detector precision, the share of decided flags marked real, per zone and over all of them."""
    from sentinel2data.cleaning import precision as prec

    def line(label, group, c):
        detector, flag_type = group
        share = (
            f"{c.precision:.1%} ({c.real} real / {c.judged} judged)"
            if c.precision is not None
            else "no decisions"
        )
        return f"{label}: {detector}:{flag_type} {share}, needs_qgis {c.needs_qgis}, pending {c.pending}"

    try:
        per_zone = {name: prec.zone_counts(gpkg) for name, gpkg in _packaged_zones(zones_dir, zone).items()}
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1)
    overall = "All zones" if not zone else f"{len(per_zone)} selected zone(s)"
    typer.echo(
        "Precision = real / (real + not_defect). needs_qgis and pending flags are left out "
        f"of it and counted apart. {overall} pools every zone's flags; it does not average "
        "the zone shares."
    )
    for name, groups in per_zone.items():
        if not groups:
            typer.echo(f"{name}: no flags")
        for group, c in groups.items():
            typer.echo(line(name, group, c))
    for group, c in prec.pooled(per_zone.values()).items():
        typer.echo(line(overall, group, c))


@app.command("install-qgis-plugin")
def install_qgis_plugin(
    profile_dir: Annotated[
        Optional[Path],
        typer.Option(help="QGIS 3 profile folder (default: the `default` profile of this user)"),
    ] = None,
):
    """Install the review queue plugin into QGIS, run by this Python. Then enable it in Plugins > Manage and Install Plugins."""
    import sys

    from sentinel2data.cleaning import plugin_install

    target = plugin_install.install(profile_dir or plugin_install.default_profile_dir(), sys.executable)
    typer.echo(f"Installed the review queue plugin into {target}, using {sys.executable}")


@app.command()
def roads(
    out: Annotated[
        Path, 
        typer.Option(help="Output path (.parquet GeoParquet or .gpkg)")
    ],
    cdngi: Annotated[
        Optional[Path],
        typer.Option(help="CDNGI GeoPackage file, or a directory of province *.gpkg"),
    ] = None,
    overture: Annotated[
        Optional[Path], typer.Option(help="Overture roads GeoParquet")
    ] = None,
    frst: Annotated[
        Optional[Path], typer.Option(help="FRST roads shapefile (.shp)")
    ] = None,
):
    """Converts road vector files from CDNGI, Overture or FRST into a cleaned roads parquet."""
    if sum(p is not None for p in (cdngi, overture, frst)) != 1:
        raise typer.BadParameter("Provide exactly one of --cdngi, --overture or --frst.")

    RoadVectorExtractor.from_paths(
        out_path=out, cdngi_path=cdngi, overture_path=overture, frst_path=frst,
    ).build()


@app.command()
def norm_stats(
    dataset_dir: DatasetDir,
    out: Annotated[
        Optional[Path],
        typer.Option(help="Output config YAML (default <dataset_dir>/norm_stats.yaml)"),
    ] = None,
    exclude_zero: Annotated[
        bool,
        typer.Option(help="If COG contains no nodata, drop 0-valued pixels from the stats"),
    ] = True,
    sar_clip: Annotated[
        Optional[Tuple[float, float]],
        typer.Option(help="Input (LOW, HIGH). Clip SAR bands (VV/VH) before stats"),
    ] = None,
):
    """Pre-compute per-band mean and std over train split"""
    from sentinel2data.supplementary.compute_norm_stats import (
        compute,
        print_table,
        write_stats_yaml,
    )

    out = out or dataset_dir / "norm_stats.yaml"
    names, mean, std = compute(dataset_dir, exclude_zero=exclude_zero, sar_clip=sar_clip)
    saved = write_stats_yaml(out, mean, std)
    typer.echo(f"\nSaved {saved}")
    print_table(names, mean, std)


@app.command()
def change_report(
    dataset_dir: Annotated[
        Path,
        typer.Option(help="Baseline dataset directory written by `generate` (holds tile_status/)"),
    ],
    previous_dir: Annotated[
        Path,
        typer.Option(help="Previous dataset directory to compare with (its generation_report.yaml)"),
    ],
    out: Annotated[
        Optional[Path],
        typer.Option(help="Output markdown (default <dataset_dir>/kept_dropped_report.md)"),
    ] = None,
):
    """Kept/dropped tiles per split and zone against a previous dataset, plus excluded road classes."""
    from sentinel2data.supplementary.change_report import write_change_report

    typer.echo(f"Wrote {write_change_report(dataset_dir, previous_dir, out)}")


@app.command()
def assign_zones(
    dataset_dir: Annotated[
        Path,
        typer.Option(help="Baseline dataset directory written by `generate` (metadata.parquet)"),
    ],
    annotator: Annotated[
        List[str],
        typer.Option(help="Annotator name. Repeat for each, in a fixed order: the order decides ties"),
    ],
    out: Annotated[Path, typer.Option(help="Output CSV, one row per zone copy an annotator cleans")],
    shared_zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Shared zone to use instead of the median pick. Give one per stratum"),
    ] = None,
):
    """Assign zones to annotators by urbanisation and road km, with one shared test zone per stratum."""
    from sentinel2data.cleaning.assignment import assign, workload, zone_table

    if len(set(annotator)) != len(annotator) or len(annotator) < 2:
        raise typer.BadParameter("give at least two distinct --annotator names")
    try:
        table = assign(zone_table(dataset_dir), annotator, shared_zone or None)
    except ValueError as err:
        raise typer.BadParameter(str(err)) from err
    table.round({"road_km": 2}).to_csv(out, index=False)

    typer.echo(f"Wrote {out}")
    typer.echo(workload(table).round(1).to_string())
    shared = table.loc[table["shared"], "zone"].unique()
    typer.echo(f"Shared zones (cleaned by everyone): {', '.join(shared)}")


@app.command()
def summary(
    dataset_dir: DatasetDir,
    out: Annotated[
        Optional[Path],
        typer.Option(help="Output summary YAML (default <dataset_dir>/dataset_summary.yaml)"),
    ] = None,
):
    """Per-split biome + urbanisation ratios and road-density stats from metadata.parquet."""
    from sentinel2data.supplementary.summary import summarise_metadata

    metadata_path = dataset_dir / "metadata.parquet"
    if not metadata_path.exists():
        raise typer.BadParameter(f"metadata.parquet not found under {dataset_dir}")
    summarise_metadata(metadata_path, out)


if __name__ == "__main__":
    app()
