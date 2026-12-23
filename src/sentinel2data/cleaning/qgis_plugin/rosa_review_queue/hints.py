"""What each review panel button does, shown as its tooltip and in the status
bar while the pointer is over it."""

# Selected flag and flag list buttons, by key.
ACTIONS = {
    "A": "Apply the fix shown for this flag and mark it reviewed (A).",
    "X": "Reject the proposal, leaving the labels as they are, and mark it reviewed (X).",
    "V": "Mark the flag reviewed, or unmark it, without changing the labels (V).",
    ",": "Go to the previous flag in the list (,).",
    ".": "Go to the next flag in the list (.).",
}

CHIPS = {
    "[": "Go to the previous chip in the chip order ([).",
    "H": (
        "Mark the chip reviewed: closes its unreviewed flags and rejects its "
        "pending proposals. On a reviewed chip, unmarks it (H)."
    ),
    "]": "Go to the next chip in the chip order (]).",
}

ROADS = {
    "C": "Map tool: click a road on the map to cut it in two there (C).",
    "P": "Map tool: click a road piece on the map to pick it for Keep or Delete (P).",
    "K": "Keep the picked road pieces as roads (K).",
    "D": "Delete the picked road pieces with the delete reason (D).",
    "L": "Draw a missing road on Labels with QGIS's Add Line Feature (L).",
    "O": "Copy the selected Reference roads into Labels as added roads (O).",
    "B": (
        "Map tool: drag a box on the map to delete the label roads touching it "
        "and copy in the Reference roads touching it or running along a deleted "
        "road, as replaced (B)."
    ),
}

CATEGORIES = {
    "large": "Make the picked roads the road label base's large class (Shift+1).",
    "medium": "Make the picked roads the road label base's medium class (Shift+2).",
    "small": "Make the picked roads the road label base's small class (Shift+3).",
}
CATEGORIES_DONE = (
    "Record the category pass of this road label base as done, or clear it."
)

LAYOUTS = {
    "tabs": "Show the panel as one full-height tab of the right dock area.",
    "split": "Show the panel above a docked Labels attribute table.",
}

RELOAD = "Rebuild the flag list from the zone's GeoPackage."
UNDO_FIX = "Put back what Apply fix or Reject did on this flag."
SELECT_FLAGS = (
    "Start QGIS's Select tool on the current flag's layer, so a drag on the map "
    "selects flags and not roads."
)
BULK_FIX = (
    "Show what fixing every selected flag of one type changes, then confirm or "
    "cancel. Select two or more flags on the map first."
)
BULK_TYPE = "The flag type to fix. The selected flags of other types stay as they are."
SNAPPING = "Turn the project's snapping on or off. QGIS's S key does the same."
GRAPH_PREVIEW = "Show the training graph for the current chip's parent tile (5)."
ROAD_CATEGORIES = "Show the labels by category over NGI aerial: large and medium bold, small faded (6)."
LOAD_LIST = "Go to the first label, raw label or flag named in the pasted text."
LIST_STEPS = {
    "previous": "Go to the previous entry of the pasted list.",
    "next": "Go to the next entry of the pasted list.",
}
CLEAR_LIST = "Forget the pasted list."
ROADS_OVERLAY = (
    "Show or hide Labels, Raw labels, Reference roads and the cyan fix highlight."
)
FLAGS_OVERLAY = "Show or hide the flag points and areas on the map."
SELECTION_HIGHLIGHT = (
    "Show or hide selection colouring and outlines. The features stay selected."
)
NEXT_FLAG_AFTER_ACTION = (
    "On: Apply fix, Reject, Mark reviewed and Undo fix go to the next flag. "
    "Off: they stay on this flag. , and . still step the list."
)
MENU_HINT = "rosaReviewHint"
SELECT_FLAG = "Select this flag in the review panel and keep the map in place."
COPY_ROAD = "Copy this reference road into Labels as an added road."
GO_TO_CHIP = (
    "Make this chip the current chip in the review panel and keep the map in place."
)


def view(theme: str, key: str) -> str:
    return f"Show the {theme} map theme ({key})."
