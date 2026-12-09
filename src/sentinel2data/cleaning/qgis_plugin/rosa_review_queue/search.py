"""Read the fids an annotator types or pastes into the panel's search: "label
123", "raw 55", "flag 12", a bare number (a label), or the lines a
``migrate-zones`` or ``check-zones`` report prints. Plain Python, so it runs
without QGIS."""

import re

# Word -> the kind of fid the numbers after it name. A report's "raw_id" is a
# raw label's number, and tiles cannot be searched, so their numbers are skipped.
KIND_WORDS = {
    "label": "label",
    "labels": "label",
    "raw": "raw",
    "raw_id": "raw",
    "flag": "flag",
    "flags": "flag",
    "tile": None,
}

# The feature a report line is about, before the colon: "label fid 12:",
# "tile fid 3:" or "raw_id 7:". Numbers later in such a line (a raw_id the
# row was split from, the coordinates it lies at) are not what it names.
REPORT_SUBJECT = re.compile(r"\b(label fid|tile fid|raw_id) (\d+):")


def parse(text: str) -> list[tuple[str, int]]:
    """The ``(kind, fid)`` pairs in ``text``, in order and each once."""
    found: list[tuple[str, int]] = []
    for line in text.splitlines():
        for pair in _line(line):
            if pair not in found:
                found.append(pair)
    return found


def _line(line: str) -> list[tuple[str, int]]:
    subject = REPORT_SUBJECT.search(line)
    if subject is not None:
        kind = KIND_WORDS[subject.group(1).split()[0]]
        return [] if kind is None else [(kind, int(subject.group(2)))]
    # A typed list: a kind word names the numbers after it, until the next
    # one, and numbers before any kind word are labels. Other words are skipped.
    pairs, kind = [], "label"
    for token in re.split(r"[\s,;:]+", line.lower()):
        if token in KIND_WORDS:
            kind = KIND_WORDS[token]
        elif re.fullmatch(r"#?\d+", token) and kind is not None:
            pairs.append((kind, int(token.lstrip("#"))))
    return pairs
