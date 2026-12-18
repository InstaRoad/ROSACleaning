from pathlib import Path
from typing import TYPE_CHECKING, Annotated, List, Optional, Tuple
import typer
import yaml

from sentinel2data.supplementary.roads import RoadVectorExtractor
from sentinel2data.generator.config import EXCLUDED_ROAD_CLASSES
from sentinel2data.generator.pipeline import make_rosa_pipeline

if TYPE_CHECKING:
    from sentinel2data.cleaning.allocation import ZoneCopy
    from sentinel2data.cleaning.detectors import DetectorConfig
    from sentinel2data.cleaning.migration import OldZone
    from sentinel2data.cleaning.packager import ZoneInputs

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


def _build_inputs(imagery_dir, allocation, overture):
    """The zones of the imagery (zone filename -> ZoneInputs) and the
    allocation checked against them. A bad input stops the command."""
    from sentinel2data.cleaning.allocation import Allocation, AllocationError
    from sentinel2data.cleaning.packager import find_zones

    if not overture.expanduser().is_file():
        raise typer.BadParameter(f"No Overture roads file at {overture}", param_hint="--overture")
    zones = find_zones(imagery_dir)
    try:
        plan = Allocation.load(allocation)
        plan.check_against_imagery({name: z.split for name, z in zones.items()})
    except AllocationError as exc:
        raise typer.BadParameter(str(exc), param_hint="--allocation") from exc
    return zones, plan


@app.command()
def build_zones(
    roads: Annotated[
        Path,
        typer.Option(help="The baseline (dense CDNGI) roads parquet that `generate` was run with"),
    ],
    overture: Annotated[
        Path,
        typer.Option(help="The dense Overture roads parquet (`roads --overture`): the raw labels of "
                          "each zone's Overture version, and the reference roads of its CDNGI version"),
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
        typer.Option(help="Directory to write <code>/<Shared|Train|Val|Test>/<zone>/ into"),
    ],
    allocation: Annotated[
        Path,
        typer.Option(help="Allocation CSV: zone, split, owner code and shared marker per zone "
                          "(src/sentinel2data/configs/allocation.csv)"),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help="Zone filename stem to build, every copy of it. Repeat for several; default all zones"),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(help="Rebuild zones whose GeoPackage already holds cleaning work, losing it "
                          "(old file kept as .bak)"),
    ] = False,
    detector_config: Annotated[
        Path | None,
        typer.Option(help="Detector config whose reference full layers the all-classes reference roads "
                          "come from (default src/sentinel2data/configs/detectors.yaml)"),
    ] = None,
    buildings: Annotated[
        Path | None,
        typer.Option(help="Buildings cache GeoPackage (`fetch-buildings`) each zone's buildings layer is "
                          "clipped from. Without it every zone gets an empty buildings layer"),
    ] = None,
):
    """Build fresh zone packages into one folder per annotator: per copy, a CDNGI and an Overture
    version of the zone and one QGIS project. The road label base starts as Overture for _Urban zones and
    CDNGI otherwise."""
    from sentinel2data.cleaning.detectors import DEFAULT_CONFIG_PATH, DetectorConfig
    from sentinel2data.cleaning.packager import ZoneHasCleaningWork, ZoneIsOpen, package_zone

    try:
        config = DetectorConfig.read(detector_config or DEFAULT_CONFIG_PATH)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--detector-config") from exc
    zones, plan = _build_inputs(imagery_dir, allocation, overture)
    names = list(zone) if zone else sorted(zones)
    unknown = [n for n in names if n not in zones]
    if unknown:
        raise typer.BadParameter(f"No zone COG under {imagery_dir} for: {', '.join(unknown)}")

    all_classes_roads = _all_classes_roads(config, roads, overture.expanduser())
    refused = []
    for name in names:
        for copy in plan.copies(name):
            label = copy.relative_dir.as_posix()
            try:
                folder = package_zone(
                    zones[name], roads_path=roads, overture_path=overture.expanduser(),
                    all_classes_roads=all_classes_roads, dataset_dir=dataset_dir, output_dir=output_dir / copy.relative_dir.parent,
                    overwrite=overwrite, buildings=buildings,
                )
            except (ZoneHasCleaningWork, ZoneIsOpen) as exc:
                refused.append(label)
                typer.echo(f"Refused {label}: {exc}", err=True)
                continue
            typer.echo(f"Built {label} -> {folder.root} (road label base {folder.read_label_base()})")

    if refused:
        typer.echo(f"{len(refused)} zone(s) not rebuilt (cleaning work, or open elsewhere): {', '.join(refused)}", err=True)
        raise typer.Exit(1)


@app.command()
def fetch_buildings(
    dataset_dir: Annotated[
        Path,
        typer.Option(help="Baseline dataset directory written by `generate`: its tile_status/ gives each "
                          "zone's tile grid"),
    ],
    out: Annotated[
        Path,
        typer.Option(help="Buildings cache GeoPackage to fill (layer overture_buildings); created if missing"),
    ],
    zone: Annotated[
        list[str] | None,
        typer.Option(help="Zone filename stem to fetch. Repeat for several; default every zone"),
    ] = None,
    release: Annotated[
        str | None,
        typer.Option(help="Overture release, such as 2026-11-18.0 (default: the latest)"),
    ] = None,
):
    """Fetch Overture buildings over each zone's whole tile grid from the public Overture release on S3 into
    the buildings cache that `build-zones --buildings` reads. Zones already in the cache are skipped, so an
    interrupted run resumes; delete the cache to fetch again."""
    from sentinel2data.cleaning.buildings import (
        OvertureBuildings,
        fetch_buildings,
        latest_overture_release,
        zone_areas,
    )

    areas = zone_areas(dataset_dir, zone)
    unknown = sorted(set(zone or ()) - set(areas))
    if unknown:
        raise typer.BadParameter(f"No zone with kept tiles in {dataset_dir} for: {', '.join(unknown)}")
    release = release or latest_overture_release()
    out.parent.mkdir(parents=True, exist_ok=True)
    reader = OvertureBuildings(release, out.with_name(f"overture_buildings_extents_{release}.json"))
    typer.echo(f"Release {release}: {len(reader.files)} building files overlap South Africa")
    fetch_buildings(out, areas, reader, release=release)


def _all_classes_roads(config: "DetectorConfig", roads: Path, overture: Path) -> dict[str, Path]:
    """Each road label base's layer for the all-classes reference roads: the
    full layer ``config`` names, or the dense one when that is missing."""
    from sentinel2data.cleaning.packager import all_classes_road_layers

    return all_classes_road_layers(config.full_road_layers(), {"cdngi": roads, "overture": overture})


@app.command()
def migrate_zones(
    annotator: Annotated[str, typer.Option(help="Annotator code (A, B or C) whose zones to migrate")],
    old: Annotated[
        Path,
        typer.Option(help="Folder of the old zone packages, flat (<zone>/) or in the annotator layout. "
                          "Only read, never changed"),
    ],
    out: Annotated[Path, typer.Option(help="Directory to write <code>/<Shared|Train|Val|Test>/<zone>/ into")],
    roads: Annotated[Path, typer.Option(help="The baseline roads parquet that `generate` was run with")],
    overture: Annotated[
        Path,
        typer.Option(help="The dense Overture roads parquet (`roads --overture`), as for `build-zones`"),
    ],
    imagery_dir: Annotated[
        Path,
        typer.Option(help="Pre-split imagery root (train, val, test) that `generate` was run with"),
    ],
    dataset_dir: Annotated[
        Path,
        typer.Option(help="Baseline dataset directory written by `generate` (holds tile_status/)"),
    ],
    allocation: Annotated[
        Path,
        typer.Option(help="Allocation CSV: zone, split, owner code and shared marker per zone "
                          "(src/sentinel2data/configs/allocation.csv)"),
    ],
    detector_config: Annotated[
        Optional[Path],
        typer.Option(help="Detector thresholds and toggles (default src/sentinel2data/configs/detectors.yaml)"),
    ] = None,
    resume: Annotated[
        bool, typer.Option("--resume", help="Keep the zones already in --out and migrate only the rest"),
    ] = False,
    buildings: Annotated[
        Path | None,
        typer.Option(help="Buildings cache GeoPackage (`fetch-buildings`) each zone's buildings layer is "
                          "clipped from. Without it every zone gets an empty buildings layer"),
    ] = None,
):
    """Rebuild an annotator's zones with the current code and carry their labels and tiles over from --old.

    A package from before the road label base choice has its work carried into the CDNGI version, with the
    road label base left as CDNGI, and gets a fresh Overture version. Each zone is written to --out as soon as
    it passes. A zone with a problem is refused and not written, and the summary at the end lists what
    to fix. After fixing them in --old, rerun with --resume to migrate only the zones not yet in --out."""
    import shutil
    import tempfile

    from sentinel2data.cleaning.allocation import ANNOTATORS
    from sentinel2data.cleaning.detectors import DEFAULT_CONFIG_PATH, DetectorConfig
    from sentinel2data.cleaning.migration import find_old_copies

    if annotator not in ANNOTATORS:
        raise typer.BadParameter(f"not one of {', '.join(ANNOTATORS)}", param_hint="--annotator")
    if not old.is_dir():
        raise typer.BadParameter(f"No folder at {old}", param_hint="--old")
    try:
        config = DetectorConfig.load(detector_config or DEFAULT_CONFIG_PATH)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--detector-config") from exc
    zones, plan = _build_inputs(imagery_dir, allocation, overture)
    copies = [c for name in sorted(zones) for c in plan.copies(name) if c.annotator == annotator]

    leftovers = [p for p in out.rglob(_pending_name("*")) if p.is_dir()] if out.is_dir() else []
    for leftover in sorted(leftovers):
        shutil.rmtree(leftover)
        typer.echo(f"Deleted {leftover}, left by an interrupted run; its zone is migrated again")
    done = [c for c in copies if (out / c.relative_dir).exists()]
    if done and not resume:
        raise typer.BadParameter(
            f"already holds {len(done)} of {annotator}'s zones; pass --resume to keep them, or pick a fresh --out",
            param_hint="--out",
        )

    all_classes_roads = _all_classes_roads(config, roads, overture.expanduser())
    old_copies = find_old_copies(old, annotator)
    refused: dict[str, list[str]] = {}
    written = 0
    with tempfile.TemporaryDirectory(prefix="migrate-zones-") as staging:
        for copy in copies:
            if copy in done:
                continue
            label = copy.relative_dir.as_posix()
            problems = _migrate_one(
                copy, zones[copy.zone], old_copies.get(copy.zone, []), Path(staging), out, config,
                roads_path=roads, dataset_dir=dataset_dir, overture_path=overture.expanduser(),
                all_classes_roads=all_classes_roads, buildings=buildings,
            )
            if problems:
                refused[label] = problems
                for problem in problems:
                    typer.echo(f"Refused {label}: {problem}", err=True)
            else:
                written += 1
                typer.echo(f"Wrote {out / copy.relative_dir}")

    typer.echo(f"Written {written}, skipped {len(done)} (already in --out), refused {len(refused)}.", err=True)
    if refused:
        typer.echo("Refused zones, fix these in --old then rerun with --resume:", err=True)
        for label, problems in refused.items():
            typer.echo(f"  {label}:", err=True)
            for problem in problems:
                typer.echo(f"    - {problem}", err=True)
        raise typer.Exit(1)


def _pending_name(zone_folder: str) -> str:
    """The hidden name a zone folder is copied into ``--out`` under before it
    is renamed into place. ``"*"`` gives the glob for every leftover."""
    return f".{zone_folder}.migrating"


def _migrate_one(
    copy: "ZoneCopy",
    zone: "ZoneInputs",
    old_candidates: "list[tuple[str, OldZone | str]]",
    staging: Path,
    out: Path,
    config: "DetectorConfig",
    *,
    roads_path: Path,
    dataset_dir: Path,
    overture_path: Path,
    all_classes_roads: dict[str, Path],
    buildings: Path | None,
) -> list[str]:
    """Migrate ``copy`` of ``zone`` from its one old copy in ``old_candidates``
    (none for a fresh build) through ``staging`` and, if it has no problems,
    write it to ``out``. Returns its problems. The staged folder is deleted
    either way."""
    import shutil

    from sentinel2data.cleaning.migration import migrate_zone

    if len(old_candidates) > 1:
        return [f"several old copies: {', '.join(key for key, _ in old_candidates)}"]
    old_zone = old_candidates[0][1] if old_candidates else None
    if isinstance(old_zone, str):
        return [old_zone]
    migration = migrate_zone(
        zone, old_zone, staging / copy.relative_dir.parent, config,
        roads_path=roads_path, dataset_dir=dataset_dir, overture_path=overture_path,
        all_classes_roads=all_classes_roads, buildings=buildings,
    )
    typer.echo(f"{copy.relative_dir.as_posix()}:")
    for line in migration.report():
        typer.echo(f"  {line}")
    try:
        if migration.problems:
            return migration.problems
        _write_zone(migration.staged.root, out / copy.relative_dir)
        return []
    finally:
        shutil.rmtree(migration.staged.root, ignore_errors=True)


def _write_zone(staged: Path, target: Path) -> None:
    """Copy ``staged`` to ``target`` under its hidden pending name, then
    rename it into place, so ``target`` is complete whenever it exists. A
    partial copy is removed when the copy fails."""
    import shutil

    pending = target.with_name(_pending_name(target.name))
    try:
        shutil.copytree(staged, pending)
    except BaseException:
        shutil.rmtree(pending, ignore_errors=True)
        raise
    pending.rename(target)


ZONES_DIR_HELP = "Directory `build-zones` wrote, or any folder under it; zone folders are found at any depth"
ZONE_HELP = "Zone filename stem (every copy of it) or zone path under --zones-dir. Repeat for several; default all zones"


def _packaged_zones(zones_dir, names) -> dict:
    """zone package key under ``zones_dir`` -> zone GeoPackage, for ``names``
    or every zone when none are given. Each version of a zone is a package,
    keyed ``<zone path>/<label_base>``. A name matches a package key, a zone
    path, or a zone filename, so a zone filename picks both versions of
    every copy of a shared zone. A name that matches nothing stops the
    command."""
    from sentinel2data.cleaning.detect import find_packaged_zones
    from sentinel2data.cleaning.packager import zone_folder_of

    def matches(key, gpkg, name):
        zone_path = key if zone_folder_of(gpkg).flat_gpkg == gpkg else key.rsplit("/", 1)[0]
        return name in (key, zone_path, gpkg.stem)

    zones = find_packaged_zones(zones_dir)
    if not names:
        return zones
    picked = {key: gpkg for key, gpkg in zones.items() if any(matches(key, gpkg, n) for n in names)}
    unknown = [n for n in names if not any(matches(key, gpkg, n) for key, gpkg in picked.items())]
    if unknown:
        raise typer.BadParameter(f"No zone GeoPackage under {zones_dir} for: {', '.join(unknown)}")
    return picked


def _zone_folders(zones_dir, names) -> dict:
    """zone path under ``zones_dir`` -> ZoneFolder, for every zone with any
    package that ``_packaged_zones`` picks for ``names``. A package from
    before the road label base choice is a zone folder too, with no versions."""
    from sentinel2data.cleaning.packager import zone_folder_of

    folders = {}
    for key, gpkg in _packaged_zones(zones_dir, names).items():
        folder = zone_folder_of(gpkg)
        folders.setdefault(key if folder.flat_gpkg == gpkg else key.rsplit("/", 1)[0], folder)
    return folders


@app.command()
def detect(
    zones_dir: Annotated[
        Path,
        typer.Option(help=ZONES_DIR_HELP),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help=ZONE_HELP),
    ] = None,
    detector_config: Annotated[
        Optional[Path],
        typer.Option(help="Detector thresholds and toggles (default src/sentinel2data/configs/detectors.yaml)"),
    ] = None,
):
    """Run the detectors on zone packages and write their flags into each zone GeoPackage."""
    from collections import Counter

    from sentinel2data.cleaning.contract import reference_of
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

    def ratio(run):
        if run.length_ratio is None:
            return "no reference length ratio (no reference layer or no road label base roads)"
        return f"{reference_of(run.label_base)}/{run.label_base} road length ratio {run.length_ratio:.2f}"

    total, refused = Counter(), []
    for name, gpkg in zones.items():
        try:
            run = detect_zone(gpkg, config)
        except (ZoneIsOpen, ZoneSchemaOutdated) as exc:
            refused.append(name)
            typer.echo(f"Refused {name}: {exc}", err=True)
            continue
        total.update(run.counts)
        typer.echo(f"{name}: {counts(run.counts)}; {ratio(run)}")
    typer.echo(f"All zones: {counts(total)}")

    if refused:
        typer.echo(f"{len(refused)} zone(s) not run (open elsewhere, or packaged before the flag contract): {', '.join(refused)}", err=True)
        raise typer.Exit(1)


@app.command()
def rewrite_qgis_project(
    zones_dir: Annotated[
        Path,
        typer.Option(help=ZONES_DIR_HELP),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help=ZONE_HELP),
    ] = None,
):
    """Write each zone's QGIS project again with the current styling. Close the zone in QGIS first."""
    from sentinel2data.cleaning.packager import (
        LabelBaseUnset,
        ZoneIsOpen,
        ZoneProjectIncomplete,
        ZoneVersionMismatch,
        rewrite_zone_project,
    )

    refused = []
    for name, folder in _zone_folders(zones_dir, zone).items():
        try:
            project = rewrite_zone_project(folder)
        except (ZoneIsOpen, ZoneProjectIncomplete, ZoneVersionMismatch, LabelBaseUnset) as exc:
            refused.append(name)
            typer.echo(f"Refused {name}: {exc}", err=True)
            continue
        typer.echo(f"Rewrote {project}")

    if refused:
        typer.echo(
            f"{len(refused)} project(s) not rewritten (open elsewhere, another package version, "
            "no road label base, or missing a file): "
            f"{', '.join(refused)}",
            err=True,
        )
        raise typer.Exit(1)


@app.command()
def progress(
    zones_dir: Annotated[
        Path,
        typer.Option(help=ZONES_DIR_HELP),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help=ZONE_HELP),
    ] = None,
):
    """Print how far through its review queue each zone is."""
    from sentinel2data.cleaning import review

    zones = _packaged_zones(zones_dir, zone)
    for name, gpkg in zones.items():
        p = review.progress(gpkg)
        typer.echo(
            f"{name}: {p.chips_reviewed}/{p.chips_total} chips reviewed, "
            f"{p.remaining} remaining "
            f"(flags {p.flags_reviewed}/{p.flags_total} reviewed), "
            f"categories {'done' if p.categories_done else 'not done'}"
        )


@app.command("check-zones")
def check_zones(
    zones_dir: Annotated[
        Path,
        typer.Option(help=ZONES_DIR_HELP),
    ],
    zone: Annotated[
        Optional[List[str]],
        typer.Option(help=ZONE_HELP),
    ] = None,
):
    """Check zones before hand-back: a road label base chosen, and in both versions closed in QGIS, current
    package version, and every reason allowed for its row's status. Hand back the whole zone folder."""
    from sentinel2data.cleaning.zone_check import check_zone_folder

    refused = 0
    for name, folder in _zone_folders(zones_dir, zone).items():
        problems = check_zone_folder(folder)
        refused += bool(problems)
        for problem in problems:
            typer.echo(f"Not ready {name}: {problem}", err=True)
        if not problems:
            typer.echo(f"{name}: ready to hand back (road label base {folder.read_label_base()})")
    if refused:
        typer.echo(f"{refused} zone(s) not ready to hand back", err=True)
        raise typer.Exit(1)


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
    all_classes: Annotated[
        bool,
        typer.Option(help="With --cdngi or --overture: keep the ignored road classes too (CDNGI "
                          "Footpath, Track, Slipway; Overture service, track, path, footway, ...). "
                          "Overture also gets its class and subclass columns. Writes the full "
                          "layer (cdngi_full or overture_full)"),
    ] = False,
):
    """Converts road vector files from CDNGI, Overture or FRST into a cleaned roads parquet."""
    if sum(p is not None for p in (cdngi, overture, frst)) != 1:
        raise typer.BadParameter("Provide exactly one of --cdngi, --overture or --frst.")
    if all_classes and frst is not None:
        raise typer.BadParameter("--all-classes needs --cdngi or --overture.", param_hint="--all-classes")

    RoadVectorExtractor.from_paths(
        out_path=out, cdngi_path=cdngi, overture_path=overture, frst_path=frst,
        all_classes=all_classes,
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
