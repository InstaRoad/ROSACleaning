"""The contract spec page states the values rosa_contract defines, and no others."""

import re
from pathlib import Path

import rosa_contract

PAGE = Path(__file__).resolve().parents[2] / "docs" / "contract" / "spec.md"


def table_under(heading: str) -> list[list[str]]:
    """Body rows of the first table after ``heading``, cells stripped of backticks."""
    lines = PAGE.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if re.fullmatch(r"#+ " + re.escape(heading), line))
    rows, in_table = [], False
    for line in lines[start + 1 :]:
        if line.startswith("#"):
            break
        if line.startswith("|"):
            in_table = True
            rows.append([c.strip().strip("`") for c in line.strip("|").split("|")])
        elif in_table:
            break
    return rows[2:]  # drop the header and separator rows


def test_the_band_table_is_the_contract_band_order():
    assert [(int(n), name) for n, name in table_under("Bands")] == list(enumerate(rosa_contract.BANDS, 1))


def test_the_artifact_table_is_the_contract_artifacts():
    def cell(value):
        if value is None:
            return {"none", "any"}
        return {", ".join(map(str, value)) if isinstance(value, tuple) else value}

    rows = table_under("Tiles")
    assert len(rows) == len(rosa_contract.ARTIFACTS)
    for row, a in zip(rows, rosa_contract.ARTIFACTS):
        assert row[:3] == [a.folder, a.extension, a.format]
        assert row[3] in cell(a.dtype) and row[4] in cell(a.values)
        assert row[5] == a.column


def test_the_constants_table_is_the_contract_constants():
    stated = {name: value for name, value, _ in table_under("Constants")}
    assert stated == {
        name: str(getattr(rosa_contract, name))
        for name in ("TILE_SIZE", "PIXEL_SIZE", "CRS_RULE", "BORDER_EPS", "KEYPOINT_RADIUS")
    }


def test_the_column_tables_are_the_contract_columns():
    for heading, columns in [
        ("Metadata table", rosa_contract.METADATA_COLUMNS),
        ("Split CSVs", rosa_contract.SPLIT_COLUMNS),
        ("Graph parquet", rosa_contract.GRAPH_COLUMNS),
    ]:
        assert {name: kind for name, kind, _ in table_under(heading)} == columns, heading


def test_the_manifest_table_lists_the_schema_fields():
    fields = [row[0] for row in table_under("Manifest")]
    assert fields == list(rosa_contract.manifest_schema()["properties"])


def test_the_rule_table_is_every_validator_rule():
    assert {rule: level for rule, level, _ in table_under("Validation")} == {
        rule: level for rule, (level, _) in rosa_contract.RULES.items()
    }


def test_the_page_states_the_contract_version():
    assert PAGE.read_text().splitlines()[0] == f"# Dataset contract {rosa_contract.CONTRACT_VERSION}"
