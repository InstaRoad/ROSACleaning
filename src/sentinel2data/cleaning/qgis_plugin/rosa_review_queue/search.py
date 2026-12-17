"""Read the fids an annotator types or pastes into the panel's search: "label
123", "raw 55", "flag 12", a bare number (a label), a chip name such as "K17",
or the lines a ``migrate-zones`` or ``check-zones`` report prints. Plain
Python, so it runs without QGIS."""

import re

# Word -> the kind of fid the numbers after it name. A report's "raw_id" is a
# raw label's number, and tiles cannot be searched, so their numbers are skipped.
# A chip is searched by name, not number, so "chip" names no numbers either.
KIND_WORDS = {
    "label": "label",
    "labels": "label",
    "raw": "raw",
    "raw_id": "raw",
    "flag": "flag",
    "flags": "flag",
    "tile": None,
    "chip": None,
    "chips": None,
}

# A chip name: column letters, then a row number from 1 (see contract.chip_name).
CHIP_NAME = re.compile(r"[a-z]{1,3}[1-9]\d*")

# Report lines identify their subject, and split reports also name label fids.
REPORT_SUBJECT = re.compile(r"\b(label fid|flag fid|tile fid|raw_id) (\d+):")
REPORT_SPLIT_FIDS = re.compile(r"\bfids (\d+(?:(?:,\s*| and )\d+)*)")


def parse(text: str) -> list[tuple[str, int | str]]:
    """The ``(kind, fid)`` pairs in ``text``, in order and each once. A chip
    comes as ``("chip", name)``, its name in capitals."""
    found: list[tuple[str, int | str]] = []
    for line in text.splitlines():
        for pair in _line(line):
            if pair not in found:
                found.append(pair)
    return found


def _line(line: str) -> list[tuple[str, int | str]]:
    subject = REPORT_SUBJECT.search(line)
    if subject is not None:
        kind = KIND_WORDS[subject.group(1).split()[0]]
        if kind is None:
            return []
        pairs = [(kind, int(subject.group(2)))]
        for group in REPORT_SPLIT_FIDS.findall(line[subject.end() :]):
            pairs.extend(("label", int(fid)) for fid in re.findall(r"\d+", group))
        return pairs
    # A typed list: a kind word names the numbers after it, until the next
    # one, and numbers before any kind word are labels. A chip name stands on
    # its own. Other words are skipped.
    pairs: list[tuple[str, int | str]] = []
    kind = "label"
    for token in re.split(r"[\s,;:]+", line.lower()):
        if token in KIND_WORDS:
            kind = KIND_WORDS[token]
        elif CHIP_NAME.fullmatch(token):
            pairs.append(("chip", token.upper()))
        elif re.fullmatch(r"#?\d+", token) and kind is not None:
            pairs.append((kind, int(token.lstrip("#"))))
    return pairs
