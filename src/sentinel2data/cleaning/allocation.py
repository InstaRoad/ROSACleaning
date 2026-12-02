"""Zone allocation: which annotator cleans which zone, and where each copy goes.

The allocation file has one row per zone: ``zone``, ``split``, ``owner`` (an
annotator code) and ``shared``. The owner of a shared zone owns its published
copy, but every annotator cleans their own copy of it.

``build-zones`` writes each copy to ``<out>/<code>/<folder>/<zone>/``, where
``folder`` is ``Shared`` for a shared zone and the zone's split otherwise
(``Train``, ``Val`` or ``Test``). A shared zone sits only under ``Shared``.
"""

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

ANNOTATORS = ("A", "B", "C")
SHARED_FOLDER = "Shared"
SPLIT_FOLDERS = {"train": "Train", "val": "Val", "test": "Test"}
COLUMNS = ["zone", "split", "owner", "shared"]
DEFAULT_ALLOCATION_PATH = Path(__file__).parents[1] / "configs" / "allocation.csv"


class AllocationError(ValueError):
    """The allocation file is malformed or disagrees with the zone imagery."""


@dataclass(frozen=True)
class ZoneCopy:
    """One annotator's copy of a zone."""

    annotator: str
    folder: str
    zone: str

    @property
    def relative_dir(self) -> Path:
        return Path(self.annotator, self.folder, self.zone)


@dataclass(frozen=True)
class Allocation:
    rows: pd.DataFrame  # COLUMNS, one row per zone, indexed by zone

    @classmethod
    def load(cls, path) -> "Allocation":
        """Read and check an allocation CSV on its own: the columns, the
        codes, the splits, the shared marker, and no zone twice."""
        try:
            table = pd.read_csv(path, dtype=str, keep_default_na=False)
        except (OSError, pd.errors.ParserError) as exc:
            raise AllocationError(f"cannot read allocation {path}: {exc}") from exc
        if list(table.columns) != COLUMNS:
            raise AllocationError(
                f"{path}: columns must be {COLUMNS}, got {list(table.columns)}"
            )
        for column in COLUMNS:
            table[column] = table[column].str.strip()
        problems = []
        repeated = sorted(set(table.loc[table["zone"].duplicated(), "zone"]))
        if repeated:
            problems.append(f"zones listed more than once: {', '.join(repeated)}")
        for column, allowed in (
            ("owner", ANNOTATORS),
            ("split", tuple(SPLIT_FOLDERS)),
            ("shared", ("true", "false")),
        ):
            bad = table.loc[~table[column].isin(allowed), "zone"]
            if len(bad):
                problems.append(
                    f"{column} not one of {', '.join(allowed)} for: {', '.join(bad)}"
                )
        if problems:
            raise AllocationError(f"{path}: " + "; ".join(problems))
        table["shared"] = table["shared"] == "true"
        return cls(table.set_index("zone", drop=False))

    def check_splits(self, imagery_splits: dict[str, str]):
        """Raise unless the allocation lists exactly the zones of the imagery
        (zone -> split), each with the imagery's split."""
        problems = []
        missing = sorted(set(imagery_splits) - set(self.rows.index))
        if missing:
            problems.append(f"zones missing from the allocation: {', '.join(missing)}")
        unknown = sorted(set(self.rows.index) - set(imagery_splits))
        if unknown:
            problems.append(f"zones with no imagery: {', '.join(unknown)}")
        wrong = [
            f"{zone} (allocation {split}, imagery {imagery_splits[zone]})"
            for zone, split in zip(self.rows.index, self.rows["split"])
            if zone in imagery_splits and split != imagery_splits[zone]
        ]
        if wrong:
            problems.append(f"split differs from the imagery for: {', '.join(wrong)}")
        if problems:
            raise AllocationError("; ".join(problems))

    def copies(self, zone: str) -> list[ZoneCopy]:
        """Every annotator's copy of ``zone``: one per annotator under
        ``Shared`` for a shared zone, else the owner's under its split."""
        if bool(self.rows.at[zone, "shared"]):
            return [ZoneCopy(code, SHARED_FOLDER, zone) for code in ANNOTATORS]
        owner, split = (
            str(self.rows.at[zone, "owner"]),
            str(self.rows.at[zone, "split"]),
        )
        return [ZoneCopy(owner, SPLIT_FOLDERS[split], zone)]


LAYOUT_FOLDERS = (SHARED_FOLDER, *SPLIT_FOLDERS.values())


def annotator_of(zone_dir) -> str | None:
    """The annotator code a zone folder belongs to, read from its path
    ``.../<code>/<folder>/<zone>``, or None outside that layout."""
    parts = Path(zone_dir).resolve().parts
    if len(parts) >= 3 and parts[-2] in LAYOUT_FOLDERS and parts[-3] in ANNOTATORS:
        return parts[-3]
    return None
