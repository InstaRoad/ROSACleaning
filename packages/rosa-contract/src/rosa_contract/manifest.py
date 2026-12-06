"""``manifest.json``: the format facts a dataset states about itself."""

import json
import re
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

from rosa_contract.constants import (
    ARTIFACTS,
    BANDS,
    BORDER_EPS,
    CONTRACT_VERSION,
    CRS_RULE,
    KEYPOINT_RADIUS,
    LICENCE,
    PIXEL_SIZE,
    TILE_SIZE,
    Artifact,
)
from rosa_contract.errors import ManifestError, UnknownVersionError
from rosa_contract.schema import schema_errors

MANIFEST_NAME = "manifest.json"
# Files written next to the manifest: the licence notice and the source credits.
LICENCE_FILES = ("LICENSE", "ATTRIBUTION")
SUPPORTED_MAJOR = int(CONTRACT_VERSION.split(".")[0])
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

Labels = Literal["raw", "cleaned"]


@dataclass(frozen=True)
class Manifest:
    contract_version: str
    labels: Labels
    bands: tuple[str, ...]
    tile_size: int
    pixel_size: float
    crs_rule: str
    border_eps: float
    keypoint_radius: int
    artifacts: tuple[Artifact, ...]
    licence: str | None = None  # absent from 1.0.x manifests

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def manifest_schema() -> dict[str, Any]:
    """The JSON Schema every manifest of this contract major version satisfies."""
    return json.loads(files("rosa_contract").joinpath("manifest.schema.json").read_text())


def build_manifest(labels: Labels, tile_size: int = TILE_SIZE) -> Manifest:
    """The manifest of a dataset written to this contract version."""
    return Manifest(
        contract_version=CONTRACT_VERSION,
        labels=labels,
        bands=BANDS,
        tile_size=tile_size,
        pixel_size=PIXEL_SIZE,
        crs_rule=CRS_RULE,
        border_eps=BORDER_EPS,
        keypoint_radius=KEYPOINT_RADIUS,
        artifacts=ARTIFACTS,
        licence=LICENCE,
    )


def write_manifest(dataset_dir: str | Path, manifest: Manifest) -> Path:
    """Write ``manifest.json`` and the ``LICENSE`` and ``ATTRIBUTION`` files beside it."""
    path = Path(dataset_dir) / MANIFEST_NAME
    path.write_text(json.dumps(manifest.to_json(), indent=2) + "\n")
    for name in LICENCE_FILES:
        (path.parent / name).write_text(files("rosa_contract").joinpath("licence", name).read_text())
    return path


def read_manifest(dataset_dir: str | Path) -> Manifest:
    """Read and check a dataset's manifest.

    Raises ``UnknownVersionError`` for a contract major version this package
    does not know, and ``ManifestError`` for a missing or invalid manifest.
    Fields this version does not know are ignored.
    """
    path = Path(dataset_dir) / MANIFEST_NAME
    if not path.is_file():
        raise ManifestError(f"no {MANIFEST_NAME} in {dataset_dir}")
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ManifestError(f"{MANIFEST_NAME} is not JSON: {exc}") from exc

    version = data.get("contract_version") if isinstance(data, dict) else None
    match = _VERSION_RE.match(version) if isinstance(version, str) else None
    if match and int(match[1]) != SUPPORTED_MAJOR:
        raise UnknownVersionError(
            f"contract version {version} has major version {match[1]}; "
            f"this reader knows major version {SUPPORTED_MAJOR}"
        )
    errors = schema_errors(data, manifest_schema())
    if errors:
        raise ManifestError(f"{MANIFEST_NAME} does not match the schema: " + "; ".join(errors))

    known = {f for f in Artifact.__dataclass_fields__}
    return Manifest(
        contract_version=data["contract_version"],
        labels=data["labels"],
        bands=tuple(data["bands"]),
        tile_size=data["tile_size"],
        pixel_size=float(data["pixel_size"]),
        crs_rule=data["crs_rule"],
        border_eps=float(data["border_eps"]),
        keypoint_radius=data["keypoint_radius"],
        artifacts=tuple(
            Artifact(**{
                **{k: v for k, v in a.items() if k in known},
                "values": None if a["values"] is None else tuple(a["values"]),
            })
            for a in data["artifacts"]
        ),
        licence=data.get("licence"),
    )
