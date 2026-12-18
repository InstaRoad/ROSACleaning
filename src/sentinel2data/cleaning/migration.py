"""Zone migration: rebuild an annotator's zone with the current code and carry
the cleaning work of its old package over.

``migrate_zone`` builds the zone fresh into a staging folder with the
``build-zones`` packager, both versions included. The old zone's work is
carried version by version: a package from before the road label base choice, one
flat GeoPackage, holds CDNGI raw labels, so its work goes into ``cdngi/`` and
``overture/`` stays fresh; a zone folder carries each ``<label_base>/`` into its
own. The ``label_base`` file names the old folder's road label base, read
from its ``basemap`` file up to package version 3, and ``cdngi`` for a flat
package whatever the zone's suffix, so the work never hides behind a new
default.

Into each version, given its old package:

1. Reads it and applies each version step in ``VERSION_STEPS`` up to
   ``PACKAGE_VERSION``. A package newer than the code is refused.
2. Compares its ``raw_labels`` with the rebuilt one by ``raw_id`` and exact
   geometry, and refuses the zone on any difference.
3. Leaves out the ``proposed`` rows no annotator saved and no reviewed flag
   names, and checks the other labels and the tiles with
   ``migration_checks``. A problem refuses the zone, a warning is listed. A
   single ``kept`` row whose geometry differs from its raw road gets the raw
   geometry back.
4. Writes the labels into the staged package with their fids, copies the
   chips' ``reviewed`` and ``annotator`` and, from version 5, the category
   pass record, and writes its reviewed flags with their fids. Up to version 3 a flag held a ``decision`` (``real`` and
   ``not_defect`` become reviewed; ``pending`` and ``needs_qgis`` do not)
   and tiles held ``reviewed``, ``note`` and ``annotator`` (each reviewed
   kept tile becomes 16 reviewed chips, and the tile review fields drop).
   Up to version 4 a chip was numbered 1..16 within its tile; it is matched
   to the staged chip by its place on the zone grid, which names it.

Then it runs the detectors on each staged version. ``detect`` never changes a
reviewed flag and adds no flag with a key one already has, so a reviewed flag
the run finds again stays as it was. A reviewed flag whose key the run did not
find is dropped and listed. The flags that stay get their review logs back,
which still name the right label rows because the label fids are kept, so
Undo fix in the review core works on them. Flags not reviewed are never
carried over: the run regenerates them.

It never writes the old package. The CLI moves the staged folder into
``--out`` once every zone is free of problems.
"""

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import pyogrio

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.allocation import annotator_of
from sentinel2data.cleaning.contract import (
    CATEGORY_PASS_LAYER,
    CHIP_COLUMNS,
    CHIP_ROWS,
    CHIPS_LAYER,
    CONNECTOR_VERTICES_LAYER,
    FLAG_DELETIONS_LAYER,
    FLAG_TYPES,
    FLAGS_LAYER,
    LABEL_BASES,
    LABELS_LAYER,
    PACKAGE_VERSION,
    PROPOSAL_ROWS_LAYER,
    RAW_LABELS_LAYER,
    REFERENCE_COPIES_LAYER,
    REFERENCE_LAYER,
    TILES_LAYER,
    is_reviewed,
)
from sentinel2data.cleaning.detect import detect_zone, find_packaged_zones
from sentinel2data.cleaning.detectors import DetectorConfig
from sentinel2data.cleaning.migration_checks import check_carried
from sentinel2data.cleaning.packager import (
    LabelBaseUnset,
    ZoneFolder,
    ZoneInputs,
    is_open_elsewhere,
    package_version,
    package_zone,
    read_label_base_file,
    zone_folder_of,
)
from sentinel2data.cleaning.review import ensure_review_tables

# Up to version 3, tile fields that held an annotator's review.
V3_TILE_WORK_FIELDS = ("reviewed", "note", "annotator")
# Columns carried for chips, matched to the rebuilt chips by their place on the
# zone grid. Version 4 chips are read as V4_CHIP_COLUMNS: numbered 1..16 within
# their tile.
CHIP_CARRY_COLUMNS = ("grid_row", "grid_col", "reviewed", "annotator")
V4_CHIP_COLUMNS = ("tile_id", "chip", "reviewed", "annotator")
# The column of ``OldPackage.labels`` and ``flags`` that holds each row's geometry blob.
GEOMETRY = "__geometry__"
# The review core's logs of what each flag's fix did to labels, by ``flag_fid``.
REVIEW_LOGS = (FLAG_DELETIONS_LAYER, PROPOSAL_ROWS_LAYER, CONNECTOR_VERTICES_LAYER)


@dataclass
class OldPackage:
    """The parts of an old zone package that are carried over, as read, and
    translated in place by the version steps.

    ``labels``, ``tiles``, ``flags`` and each review log are indexed by fid.
    ``labels``, ``flags`` and the logs hold every attribute field. ``labels``,
    ``raw`` and ``flags`` also hold each row's GeoPackage geometry blob in
    ``GEOMETRY``, so a carried row's geometry is copied byte for byte.
    """

    version: int
    labels: pd.DataFrame
    raw: pd.DataFrame  # raw_id and GEOMETRY
    tiles: pd.DataFrame  # tile_id, row, col, status (and V3_TILE_WORK_FIELDS up to version 3)
    flags: pd.DataFrame
    # The largest labels fid the package ever used, deleted rows included.
    last_label_fid: int
    # Review log table -> its rows, for the ones the package has.
    logs: dict[str, pd.DataFrame] = field(default_factory=dict)
    # Carried chip review rows: CHIP_CARRY_COLUMNS (V4_CHIP_COLUMNS until
    # translated to version 5).
    chips: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=CHIP_CARRY_COLUMNS))
    # Copied reference roads log (keyed by label_fid/reference_fid, not flag_fid).
    reference_copies: pd.DataFrame | None = None
    # The category pass record, from version 5; None before, so the rebuilt
    # package's record, not done, stays.
    category_pass: pd.DataFrame | None = None

    def reviewed_flags(self) -> pd.DataFrame:
        return self.flags.loc[is_reviewed(self.flags)]


@dataclass(frozen=True)
class StepResult:
    translations: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


# v1 ``defect`` -> v2 ``reason``. Any other value is a problem.
V1_DEFECT_REASONS = {
    "phantom": "missing_overture_road",
    "missing": "additional_overture_road",
    "stub": "stub",
    "gap": "gap",
}
# v1 flag types that v2 renames. The other v2 types are the same in v1.
V1_FLAG_TYPES = {"phantom?": "missing_overture_road", "missing?": "additional_overture_road"}


def _v1_to_v2(package: OldPackage) -> StepResult:
    """``defect`` becomes ``reason``, and the renamed flag types and the flag
    keys that embed them are rewritten."""
    result = StepResult()
    labels = package.labels
    defects = labels.pop("defect") if "defect" in labels else pd.Series(pd.NA, index=labels.index, dtype="string")
    for fid, defect in defects.dropna().items():
        if defect not in V1_DEFECT_REASONS:
            result.problems.append(f"label fid {fid}: defect {defect!r} has no v2 reason")
    labels["reason"] = defects.map(V1_DEFECT_REASONS, na_action="ignore").astype("string")
    for (defect, reason), n in sorted(Counter(zip(defects.dropna(), labels["reason"].dropna())).items()):
        result.translations.append(f"defect {defect} -> reason {reason} ({_rows(n)})")

    flags = package.flags
    for fid, flag_type in flags["type"].dropna().items():
        if flag_type not in V1_FLAG_TYPES and flag_type not in FLAG_TYPES:
            result.problems.append(f"flag fid {fid}: type {flag_type!r} has no v2 type")
    renamed = flags["type"].isin(list(V1_FLAG_TYPES))
    for old, n in sorted(Counter(flags.loc[renamed, "type"]).items()):
        result.translations.append(f"flag type {old} -> {V1_FLAG_TYPES[old]} ({n} flag(s), keys rewritten)")
    flags.loc[renamed, "flag_key"] = flags.loc[renamed, "flag_key"].map(_v1_flag_key)
    flags.loc[renamed, "type"] = flags.loc[renamed, "type"].map(V1_FLAG_TYPES)

    deletions = package.logs.get(FLAG_DELETIONS_LAYER)
    if deletions is not None and "defect" in deletions:
        was = deletions.pop("defect")
        for fid, defect in was.dropna().items():
            if defect not in V1_DEFECT_REASONS:
                result.problems.append(f"flag_deletions fid {fid}: defect {defect!r} has no v2 reason")
        deletions["reason"] = was.map(V1_DEFECT_REASONS, na_action="ignore")
    proposal_rows = package.logs.get(PROPOSAL_ROWS_LAYER)
    if proposal_rows is not None:
        translated = []
        for fid, before in zip(proposal_rows.index, proposal_rows["before"]):
            row = json.loads(str(before))
            defect = row.pop("defect", None)
            if defect is not None and defect not in V1_DEFECT_REASONS:
                result.problems.append(f"proposal_rows fid {fid}: defect {defect!r} has no v2 reason")
            row["reason"] = V1_DEFECT_REASONS.get(defect) if defect is not None else row.get("reason")
            translated.append(json.dumps(row))
        proposal_rows["before"] = translated
    vertices = package.logs.get(CONNECTOR_VERTICES_LAYER)
    if vertices is not None and "status" in vertices:
        # v1 made a kept road an accept added a vertex to ``modified``; v2
        # leaves it as it is, so its undo cannot put that status back.
        made_modified = sum(not _missing(status) for status in vertices["status"])
        if made_modified:
            result.translations.append(
                f"{made_modified} connector vertex log row(s) lose the status they restored; "
                "undoing their flag leaves the road modified"
            )
        package.logs[CONNECTOR_VERTICES_LAYER] = vertices.drop(columns=["status", "defect", "annotator"], errors="ignore")
    return result


def _v1_flag_key(key):
    """A key ``<detector>:<type>:<raw_ids>@<x>,<y>`` with its type renamed."""
    if pd.isna(key):
        return key
    detector, flag_type, rest = str(key).split(":", 2)
    return f"{detector}:{V1_FLAG_TYPES.get(flag_type, flag_type)}:{rest}"


# v2 reasons, flag types and detector names that v3 renames. ``parallel_lines``
# has no v3 reason: the reason check refuses a row that still has it.
V2_RENAMES = {
    "temporally_added": "identified_satellite_road",
    "temporally_removed": "identified_satellite_no_road",
    "additional_overture_road": "additional_reference_road",
    "missing_overture_road": "missing_reference_road",
    "invalid_car_overture_road": "invalid_car_reference_road",
}


def _v2_to_v3(package: OldPackage) -> StepResult:
    """Rename the reasons in labels and the review logs, and the flag types
    and the flag keys that embed them, listing each rename with its fids."""
    translations = []
    labels = package.labels
    translations += _renamed("reason", labels["reason"], V2_RENAMES)
    labels["reason"] = labels["reason"].replace(V2_RENAMES)

    flags = package.flags
    translations += _renamed("flag type", flags["type"], V2_RENAMES, "flag", "keys rewritten")
    flags["type"] = flags["type"].replace(V2_RENAMES)
    flags["flag_key"] = flags["flag_key"].map(_v2_flag_key)

    deletions = package.logs.get(FLAG_DELETIONS_LAYER)
    if deletions is not None:
        translations += _renamed("flag_deletions reason", deletions["reason"], V2_RENAMES)
        deletions["reason"] = deletions["reason"].replace(V2_RENAMES)
    proposal_rows = package.logs.get(PROPOSAL_ROWS_LAYER)
    if proposal_rows is not None:
        rows = {fid: json.loads(str(before)) for fid, before in proposal_rows["before"].items()}
        reasons = pd.Series({fid: row.get("reason") for fid, row in rows.items()}, dtype="object")
        translations += _renamed("proposal_rows reason", reasons, V2_RENAMES)
        for row in rows.values():
            if row.get("reason") in V2_RENAMES:
                row["reason"] = V2_RENAMES[row["reason"]]
        proposal_rows["before"] = [json.dumps(rows[fid]) for fid in proposal_rows.index]
    return StepResult(translations)


def _renamed(what, values, renames, noun="row", note="") -> list[str]:
    """One line per renamed value of ``values``, a Series indexed by fid: the
    rename, how many there are and their fids."""
    lines = []
    for old, new in renames.items():
        fids = sorted(int(fid) for fid, value in values.items() if isinstance(value, str) and value == old)
        if fids:
            count = f"{len(fids)} {noun}{'' if len(fids) == 1 else 's'}"
            extra = f", {note}" if note else ""
            lines.append(f"{what} {old} -> {new} ({count}{extra}: fid {_fid_list(fids)})")
    return lines


FID_LIST_LIMIT = 10


def _fid_list(fids: list[int]) -> str:
    """The first ``FID_LIST_LIMIT`` fids, then how many more, so a big rename stays one short line."""
    shown = ", ".join(map(str, fids[:FID_LIST_LIMIT]))
    rest = len(fids) - FID_LIST_LIMIT
    return f"{shown}, ... and {rest} more" if rest > 0 else shown


def _v2_flag_key(key):
    """A key ``<detector>:<type>:<raw_ids>@<x>,<y>`` with its detector and type renamed."""
    if pd.isna(key):
        return key
    detector, flag_type, rest = str(key).split(":", 2)
    return f"{V2_RENAMES.get(detector, detector)}:{V2_RENAMES.get(flag_type, flag_type)}:{rest}"


# The detector and flag source that a package from before the road label base
# choice names ``overture``, and the names they have now, which fit either base.
FLAT_RENAMES = {"overture": "reference"}


def _flat_to_folder(package: OldPackage) -> StepResult:
    """A flat package's flags name the ``overture`` detector and source,
    which compare the labels with the reference source now. Rename both, and
    the detector in the flag keys, listing each rename with its fids."""
    flags = package.flags
    translations = _renamed("flag detector", flags["detector"], FLAT_RENAMES, "flag", "keys rewritten")
    translations += _renamed("flag source", flags["source"], FLAT_RENAMES, "flag")
    flags["detector"] = flags["detector"].replace(FLAT_RENAMES)
    flags["source"] = flags["source"].replace(FLAT_RENAMES)
    flags["flag_key"] = flags["flag_key"].map(_flat_flag_key)
    return StepResult(translations)


def _flat_flag_key(key):
    """A key ``<detector>:<type>:<raw_ids>@<x>,<y>`` with its detector renamed."""
    if pd.isna(key):
        return key
    detector, rest = str(key).split(":", 1)
    return f"{FLAT_RENAMES.get(detector, detector)}:{rest}"


# v3 flag ``decision`` -> v4 ``reviewed``. ``pending`` is not reviewed too.
V3_REVIEWED = {"real": True, "not_defect": True, "needs_qgis": False}


def _v3_to_v4(package: OldPackage) -> StepResult:
    """Turn each flag's ``decision`` into ``reviewed``, listing each decided
    flag's new value with its fids. The annotator stays. Turn each reviewed
    v3 kept tile into 16 reviewed chips with the tile's annotator, and drop
    the tile review fields.

    Version 4 also renames ``basemap`` to ``label_base``, but the folder's
    file and the ``package_metadata`` column are written fresh by the
    rebuild: ``_old_label_base`` reads the old file."""
    flags = package.flags
    decision = flags.pop("decision")
    names = {d: "reviewed" if r else "not reviewed" for d, r in V3_REVIEWED.items()}
    translations = _renamed("flag decision", decision, names, "flag")
    flags["reviewed"] = decision.map(V3_REVIEWED).fillna(False).astype(bool)

    problems = []
    tiles = package.tiles
    reviewed_col = tiles.pop("reviewed") if "reviewed" in tiles else pd.Series(0, index=tiles.index)
    if "note" in tiles:
        tiles.pop("note")
    annotator_col = tiles.pop("annotator") if "annotator" in tiles else pd.Series(pd.NA, index=tiles.index)
    chip_rows = []
    n_chips = CHIP_COLUMNS * CHIP_ROWS
    for fid, tile_id, status, reviewed, annotator in zip(
        tiles.index.tolist(),
        tiles["tile_id"].tolist(),
        tiles["status"].tolist(),
        reviewed_col.tolist(),
        annotator_col.tolist(),
    ):
        if not _missing(reviewed) and reviewed not in (0, 1):
            problems.append(f"tile fid {fid}: non-boolean reviewed: {reviewed!r} ({tile_id})")
            continue
        if not _missing(reviewed) and bool(reviewed) and status == "kept":
            for chip in range(1, n_chips + 1):
                chip_rows.append(
                    {"tile_id": tile_id, "chip": chip, "reviewed": True, "annotator": annotator}
                )
            translations.append(f"reviewed tile {tile_id} -> {n_chips} reviewed chips")
    package.chips = pd.DataFrame(chip_rows, columns=V4_CHIP_COLUMNS)
    return StepResult(translations, problems)


def _v4_to_v5(package: OldPackage) -> StepResult:
    """Name the reference layer of each copied reference road: a v4 package
    copied only from ``REFERENCE_LAYER``. Place each chip, numbered 1..16
    within its tile, on the zone grid.

    Version 5's new layers come with the rebuild: the all-classes reference
    roads are written fresh next to the zone GeoPackage, the buildings are
    clipped from the buildings cache into the zone folder, the chips are named
    from their place on the grid, the reasons list ``reclassified``, the
    added-road classes list the small class first, and the category pass
    starts not done."""
    copies = package.reference_copies
    if copies is not None:
        copies["reference_layer"] = REFERENCE_LAYER
    tile_at = package.tiles.set_index("tile_id")[["row", "col"]]
    chips = package.chips
    tile = tile_at.loc[chips["tile_id"]]
    chip_row, chip_col = divmod(chips["chip"].astype(int).to_numpy() - 1, CHIP_COLUMNS)
    package.chips = pd.DataFrame(
        {
            "grid_row": tile["row"].astype(int).to_numpy() * CHIP_ROWS + chip_row,
            "grid_col": tile["col"].astype(int).to_numpy() * CHIP_COLUMNS + chip_col,
            "reviewed": chips["reviewed"].to_numpy(),
            "annotator": chips["annotator"].to_numpy(),
        },
        columns=CHIP_CARRY_COLUMNS,
    )
    return StepResult()


# Package version -> the step that translates a package of that version to the next.
VERSION_STEPS: dict[int, Callable[[OldPackage], StepResult]] = {
    1: _v1_to_v2, 2: _v2_to_v3, 3: _v3_to_v4, 4: _v4_to_v5,
}
assert set(VERSION_STEPS) == set(range(1, PACKAGE_VERSION)), "every old version needs a step"


def _rows(n):
    return f"{n} row{'' if n == 1 else 's'}"


@dataclass(frozen=True)
class LabelSummary:
    """What happened to each raw road, and the rows with no raw road."""

    unchanged: int
    deleted: int
    modified: int
    added: int
    splits: dict[int, list[str]]  # raw_id -> its piece statuses, in fid order

    def lines(self) -> list[str]:
        counts = (
            f"unchanged {self.unchanged}, deleted {self.deleted}, modified {self.modified}, "
            f"added {self.added}, split {len(self.splits)}"
        )
        return [counts] + [f"split raw_id {raw_id}: {', '.join(s)}" for raw_id, s in self.splits.items()]


def summarise_labels(labels: pd.DataFrame) -> LabelSummary:
    """Classify carried labels: a row with no ``raw_id`` is added, a raw_id
    with one row is unchanged (``kept``), deleted or modified, and a raw_id
    with several rows is split."""
    added, pieces = 0, defaultdict(list)
    rows = labels.sort_index()
    for raw_id, status in zip(rows["raw_id"], rows["status"]):
        if _missing(raw_id):
            added += 1
        else:
            pieces[int(raw_id)].append(str(status))
    single = Counter(statuses[0] for statuses in pieces.values() if len(statuses) == 1)
    return LabelSummary(
        unchanged=single["kept"],
        deleted=single["deleted"],
        modified=single["modified"],
        added=added,
        splits={raw_id: s for raw_id, s in sorted(pieces.items()) if len(s) > 1},
    )


@dataclass
class VersionMigration:
    """One version of a zone copy's migration: what to report."""

    old_version: int | None = None  # None: no old package, a fresh build
    translations: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: LabelSummary | None = None
    carried_flags: int = 0
    dropped_flags: list[str] = field(default_factory=list)

    def report(self) -> list[str]:
        if self.old_version is None:
            return ["fresh build (no old work)"]
        lines = [f"migrated from package version {self.old_version}"]
        if self.summary is not None:
            lines += self.summary.lines()
        lines += [f"translated {t}" for t in self.translations]
        lines += [f"warning: {w}" for w in self.warnings]
        if self.carried_flags:
            lines.append(f"carried over {self.carried_flags} reviewed flag(s)")
        if self.dropped_flags:
            lines.append(f"dropped {len(self.dropped_flags)} reviewed flag(s): {'; '.join(self.dropped_flags)}")
        return lines


@dataclass
class ZoneMigration:
    """One zone copy's migration: the staged folder, its road label base and each
    version's report."""

    staged: ZoneFolder
    label_base: str
    versions: dict[str, VersionMigration]
    old: "OldZone | None" = None
    # Problems with the old zone as a whole, before any version is carried.
    zone_problems: list[str] = field(default_factory=list)

    @property
    def problems(self) -> list[str]:
        return self.zone_problems + [
            f"{label_base}: {problem}" for label_base, v in self.versions.items() for problem in v.problems
        ]

    def report(self) -> list[str]:
        if self.old is None:
            return [f"fresh build (no old copy), road label base {self.label_base}"]
        lines = [f"road label base {self.label_base}"]
        for label_base, version in self.versions.items():
            lines += [f"{label_base}: {line}" for line in version.report()]
        return lines


@dataclass(frozen=True)
class OldZone:
    """An old zone copy: its zone GeoPackage per road label base and its road label base. A
    flat package, from before the road label base choice, is one CDNGI version."""

    versions: dict[str, Path]
    label_base: str
    flat: bool


def find_old_copies(old_dir, annotator: str) -> dict[str, list[tuple[str, "OldZone | str"]]]:
    """zone filename -> the (key, old zone) of each zone in ``old_dir`` that
    can be ``annotator``'s old copy of it: one outside the annotator layout,
    as in a flat folder, or one under the annotator's code. A zone folder
    whose ``label_base`` file (``basemap`` up to version 3) is missing or
    names no road label base is a problem string in place of the old zone."""
    by_folder: dict[Path, dict[str, Path]] = defaultdict(dict)
    keys: dict[Path, str] = {}
    for key, gpkg in find_packaged_zones(old_dir).items():
        folder = zone_folder_of(gpkg)
        if annotator_of(folder.root) not in (annotator, None):
            continue
        flat = folder.flat_gpkg == gpkg
        by_folder[folder.root]["" if flat else gpkg.parent.name] = gpkg
        keys[folder.root] = key if flat else key.rsplit("/", 1)[0]
    found = defaultdict(list)
    for root, versions in by_folder.items():
        found[root.name].append((keys[root], _old_zone(ZoneFolder(root, root.name), versions)))
    return dict(found)


def _old_zone(folder: ZoneFolder, versions: dict[str, Path]) -> "OldZone | str":
    if "" in versions:
        if len(versions) > 1:
            return f"{folder.root} holds both a flat GeoPackage and road label base versions"
        return OldZone({"cdngi": versions[""]}, "cdngi", flat=True)
    try:
        label_base = _old_label_base(folder)
    except LabelBaseUnset as exc:
        return str(exc)
    return OldZone({b: versions[b] for b in LABEL_BASES if b in versions}, label_base, flat=False)


# The name of the zone folder's ``label_base`` file up to package version 3.
V3_LABEL_BASE_FILE = "basemap"


def _old_label_base(folder: ZoneFolder) -> str:
    """The road label base an old zone folder names: in its ``label_base``
    file, or in its ``basemap`` file if it is from version 3 or before."""
    if folder.label_base_file.exists():
        return folder.read_label_base()
    return read_label_base_file(folder.root / V3_LABEL_BASE_FILE)


def migrate_zone(
    zone: ZoneInputs, old: OldZone | None, staging_dir: Path, config: DetectorConfig, **build
) -> ZoneMigration:
    """Build ``zone`` into ``staging_dir`` on ``old``'s road label base and carry each
    of ``old``'s versions into its own, then run the detectors on every
    version and keep the carried reviewed flags the run found again. ``build``
    holds the ``package_zone`` inputs. A problem in the carry-over stops the
    migration before the detector runs; writing the review logs after them
    can add one too. A migration with problems must not have its staged
    folder used."""
    folder = package_zone(zone, output_dir=staging_dir, label_base=old.label_base if old else None, **build)
    migration = ZoneMigration(
        folder, folder.read_label_base(), {b: VersionMigration() for b in LABEL_BASES}, old
    )
    packages = {}
    if old is not None:
        for label_base, old_gpkg in old.versions.items():
            packages[label_base] = _carry_over(
                Path(old_gpkg), folder.version(label_base).gpkg, migration.versions[label_base], old.flat
            )
    if migration.problems:
        return migration
    for version in folder.versions:
        run = detect_zone(version.gpkg, config)
        package = packages.get(version.label_base)
        if package is not None:
            _keep_found_flags(version.gpkg, package, run.flag_keys, migration.versions[version.label_base])
    return migration


def _carry_over(old_gpkg: Path, new_gpkg: Path, migration: VersionMigration, flat: bool) -> OldPackage | None:
    if is_open_elsewhere(old_gpkg):
        migration.problems.append(f"{old_gpkg} is open in another program (it has a -wal file); close it in QGIS")
        return None
    version = package_version(old_gpkg)
    migration.old_version = version
    if version > PACKAGE_VERSION:
        migration.problems.append(
            f"{old_gpkg} is package version {version}, newer than this code's {PACKAGE_VERSION}; update the code"
        )
        return None
    package = _read_old(old_gpkg, version)
    while package.version < PACKAGE_VERSION:
        step = VERSION_STEPS[package.version](package)
        migration.translations += step.translations
        migration.problems += step.problems
        package.version += 1
    if flat:
        migration.translations += _flat_to_folder(package).translations
    migration.problems += _raw_mismatch(old_gpkg, new_gpkg)

    old_labels = package.labels
    # A reviewed flag keeps its proposed row, saved or not: Mark reviewed leaves it unsaved.
    reviewed_proposals = {int(fid) for fid in package.reviewed_flags()["proposal_fid"].dropna()}
    unsaved_proposals = [
        fid for fid, status, annotator in zip(old_labels.index, old_labels["status"], old_labels["annotator"])
        if status == "proposed" and _missing(annotator) and int(fid) not in reviewed_proposals
    ]
    labels = old_labels.drop(index=unsaved_proposals)
    # Checked against the old raw labels: the ones the annotator edited.
    check = check_carried(labels, package.raw, package.tiles, _tile_statuses(new_gpkg), GEOMETRY)
    migration.problems += check.problems
    migration.warnings += check.warnings
    if migration.problems:
        return None
    migration.summary = summarise_labels(labels)
    migration.problems += _write_rows(new_gpkg, LABELS_LAYER, labels, last_fid=package.last_label_fid)
    _write_chips(new_gpkg, package.chips)
    if package.category_pass is not None:
        migration.problems += _write_rows(new_gpkg, CATEGORY_PASS_LAYER, package.category_pass)
    migration.problems += _write_rows(new_gpkg, FLAGS_LAYER, package.reviewed_flags())
    return package


def _keep_found_flags(gpkg, package: OldPackage, found_keys, migration: VersionMigration):
    """Drop and list each carried reviewed flag whose key the detector run did
    not find, with its proposed row if no one saved it, and give the others
    their review logs back."""
    reviewed = package.reviewed_flags()
    not_found = reviewed[~reviewed["flag_key"].isin(list(found_keys))]
    with closing(sqlite3.connect(gpkg)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.executemany(f'DELETE FROM "{FLAGS_LAYER}" WHERE fid = ?', [(int(fid),) for fid in not_found.index])
        con.executemany(
            f'DELETE FROM "{LABELS_LAYER}" WHERE fid = ? AND status = \'proposed\' AND annotator IS NULL',
            [(int(fid),) for fid in not_found["proposal_fid"] if not _missing(fid)],
        )
        ensure_review_tables(con)
    migration.dropped_flags = [f"fid {fid} {flag_type}" for fid, flag_type in zip(not_found.index, not_found["type"])]
    carried = reviewed.index.difference(not_found.index)
    migration.carried_flags = len(carried)
    for table, rows in package.logs.items():
        migration.problems += _write_rows(gpkg, table, rows.loc[rows["flag_fid"].isin(list(carried))])
    if package.reference_copies is not None:
        migration.problems += _write_rows(gpkg, REFERENCE_COPIES_LAYER, package.reference_copies)


def _raw_mismatch(old_gpkg, new_gpkg) -> list[str]:
    """A problem naming every ``raw_id`` the old and rebuilt raw labels do not
    share with the exact same geometry, or none."""
    old = pyogrio.read_dataframe(old_gpkg, layer=RAW_LABELS_LAYER)
    new = pyogrio.read_dataframe(new_gpkg, layer=RAW_LABELS_LAYER)
    old_geom, new_geom = dict(zip(old["raw_id"], old.geometry)), dict(zip(new["raw_id"], new.geometry))
    differ = sorted(
        int(raw_id)
        for raw_id in set(old_geom) | set(new_geom)
        if raw_id not in old_geom or raw_id not in new_geom or not old_geom[raw_id].equals_exact(new_geom[raw_id], 0)
    )
    if not differ:
        return []
    ids = ", ".join(map(str, differ))
    return [f"raw_labels differ from the rebuild for raw_id {ids}; was the zone built from other roads or imagery?"]


def _read_old(gpkg, version) -> OldPackage:
    """The old package's labels, raw labels and flags (with geometry blobs),
    tiles and review logs. Opened read-only, so the file is never changed."""
    with closing(sqlite3.connect(f"{Path(gpkg).resolve().as_uri()}?mode=ro", uri=True)) as con:
        labels = _read_table(con, LABELS_LAYER)
        raw = _read_table(con, RAW_LABELS_LAYER)
        tiles = _read_table(con, TILES_LAYER)
        tables = {name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        flags = _read_table(con, FLAGS_LAYER) if FLAGS_LAYER in tables else pd.DataFrame()
        logs = {table: _read_table(con, table) for table in REVIEW_LOGS if table in tables}
        reference_copies = (
            _read_table(con, REFERENCE_COPIES_LAYER)
            if REFERENCE_COPIES_LAYER in tables
            else None
        )
        category_pass = _read_table(con, CATEGORY_PASS_LAYER) if CATEGORY_PASS_LAYER in tables else None
        chips = (
            _read_chips(con, version)
            if version >= 4 and CHIPS_LAYER in tables
            else pd.DataFrame(columns=V4_CHIP_COLUMNS)
        )
        # GeoPackage fids only grow: sqlite_sequence holds the largest one ever used.
        sequence = con.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (LABELS_LAYER,)).fetchone()
    review_column = "decision" if version < 4 else "reviewed"
    for column in ("flag_key", "type", review_column, "annotator", "proposal_fid"):
        if column not in flags:
            flags[column] = pd.Series(pd.NA, index=flags.index, dtype="object")
    last_fid = max([int(fid) for fid in labels.index] + [int(sequence[0]) if sequence else 0], default=0)
    tile_cols = ["tile_id", "row", "col", "status"]
    if version < 4:
        tile_cols += V3_TILE_WORK_FIELDS
    tiles = tiles.filter(items=tile_cols)
    return OldPackage(
        version,
        labels,
        raw.filter(items=["raw_id", GEOMETRY]),
        tiles,
        flags,
        last_fid,
        logs,
        chips=chips,
        reference_copies=reference_copies,
        category_pass=category_pass,
    )


def _read_chips(con, version) -> pd.DataFrame:
    """The old package's chips, as the columns its version carries them in."""
    if version >= 5:
        query = f'SELECT fid, grid_row, grid_col, reviewed, annotator FROM "{CHIPS_LAYER}"'
    else:
        query = (
            f'SELECT c.fid, t.tile_id, c.chip, c.reviewed, c.annotator '
            f'FROM "{CHIPS_LAYER}" AS c JOIN "{TILES_LAYER}" AS t ON t.fid = c.tile_fid'
        )
    return pd.read_sql_query(query, con, index_col="fid")


def _tile_statuses(gpkg) -> dict[str, str | None]:
    """tile_id -> status of every tile in ``gpkg``."""
    with closing(sqlite3.connect(gpkg)) as con:
        return dict(con.execute(f'SELECT tile_id, status FROM "{TILES_LAYER}"').fetchall())


def _read_table(con, table) -> pd.DataFrame:
    """Every row of ``table`` indexed by fid, its geometry blob in ``GEOMETRY``."""
    geometry = _geometry_column(con, table)
    rows = pd.read_sql_query(f'SELECT * FROM "{table}"', con, index_col="fid")
    return rows.rename(columns={geometry: GEOMETRY}) if geometry else rows


def _geometry_column(con, table) -> str | None:
    row = con.execute("SELECT column_name FROM gpkg_geometry_columns WHERE table_name = ?", (table,)).fetchone()
    return row[0] if row else None


def _write_rows(gpkg, layer, rows: pd.DataFrame, last_fid: int = 0) -> list[str]:
    """Replace the staged ``layer``'s rows with ``rows``, fids kept. A new row
    then gets a fid after ``last_fid``, so no fid the old package used comes
    back."""
    with closing(sqlite3.connect(gpkg)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        geometry = _geometry_column(con, layer)
        fields = [row[1] for row in con.execute(f'PRAGMA table_info("{layer}")') if row[1] not in ("fid", geometry)]
        lost = [c for c in rows.columns if c not in fields and c != GEOMETRY and bool(rows[c].notna().any())]
        if lost:
            return [f"{layer} field(s) {', '.join(lost)} hold values but the rebuilt package has no such field"]
        columns = [c for c in fields if c in rows.columns]
        con.execute(f'DELETE FROM "{layer}"')
        if len(rows):
            names = ["fid", *([geometry] if geometry else []), *columns]
            srs = _srs(con, layer) if geometry else None
            values = [
                [int(fid), *([_in_srs(row[GEOMETRY], srs)] if geometry else []), *(_sql(row[c]) for c in columns)]
                for fid, (_, row) in zip(rows.index, rows.iterrows())
            ]
            quoted = ", ".join(f'"{n}"' for n in names)
            con.executemany(f'INSERT INTO "{layer}" ({quoted}) VALUES ({", ".join("?" * len(names))})', values)
        if not con.execute("UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = ?", (last_fid, layer)).rowcount:
            con.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (layer, last_fid))
    return []


def _srs(con, layer) -> int:
    (srs,) = con.execute("SELECT srs_id FROM gpkg_geometry_columns WHERE table_name = ?", (layer,)).fetchone()
    return srs


def _in_srs(blob, srs):
    if blob is None or gpkg_geometry.srs_id(blob) == srs:
        return blob
    return gpkg_geometry.encode(gpkg_geometry.decode(blob), srs)


def _missing(value) -> bool:
    return value is None or bool(pd.isna(value))


def _sql(value):
    if _missing(value):
        return None
    return value.item() if hasattr(value, "item") else value


def _write_chips(gpkg, chips: pd.DataFrame):
    """Copy each carried chip's review onto the staged chip at the same
    ``grid_row`` and ``grid_col``."""
    if chips.empty:
        return
    worked = chips[chips["reviewed"].fillna(0).astype(bool) | chips["annotator"].notna()]
    if worked.empty:
        return
    with closing(sqlite3.connect(gpkg)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.executemany(
            f'UPDATE "{CHIPS_LAYER}" SET reviewed = ?, annotator = ? WHERE grid_row = ? AND grid_col = ?',
            [
                (int(bool(_sql(reviewed))), _sql(annotator), int(grid_row), int(grid_col))
                for grid_row, grid_col, reviewed, annotator in zip(
                    worked["grid_row"], worked["grid_col"], worked["reviewed"], worked["annotator"]
                )
            ],
        )
