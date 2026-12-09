"""The panel's two layouts in the main window. Tabs makes the panel one
full-height tab among the right dock area's docks. Split stacks the panel
above a docked Labels attribute table that shows the selected features, so
the table lists the roads the annotator picked."""

from qgis.core import QgsSettings
from qgis.gui import QgsAttributeTableFilterModel, QgsDualView
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QAction, QDockWidget, QMainWindow, QToolButton

TABS, SPLIT = "tabs", "split"
LAYOUTS = (TABS, SPLIT)

RIGHT = Qt.DockWidgetArea.RightDockWidgetArea

# The QGIS settings that dock the attribute table it opens next and remember
# the view (table or form) last used. The plugin changes them only while it
# opens the Labels table, and puts them back.
DOCKED = "attribute-table/attribute-table-default-docked"
LAST_VIEW = "qgis/attributeTableLastView"
# The attribute table's filter menu entry Show Selected Features.
SHOW_SELECTED = "mActionSelectedFilter"
# The attribute table's button that switches it from the form to the table.
TABLE_VIEW = "mTableViewButton"


def tabs(window: QMainWindow, panel: QDockWidget):
    """Make ``panel`` one tab of a single group holding every other dock in
    the right area, so it takes the area's full height."""
    others = _right_docks(window, panel)
    _redock(window, panel)
    for dock in others:
        window.tabifyDockWidget(panel, dock)
    panel.show()
    panel.raise_()


def split(window: QMainWindow, panel: QDockWidget, table: QDockWidget):
    """Stack ``table`` below ``panel`` in the right area. The right area's
    other docks become tabs behind the panel, so the panel and the table
    share the area's height between them."""
    others = [dock for dock in _right_docks(window, panel) if dock is not table]
    _redock(window, panel)
    window.removeDockWidget(table)
    # Split before tabifying: Qt adds a dock split off a tab group as a tab.
    window.splitDockWidget(panel, table, Qt.Orientation.Vertical)
    table.show()
    for dock in others:
        window.tabifyDockWidget(panel, dock)
    panel.raise_()


def is_open(dock: QDockWidget | None, window: QMainWindow) -> bool:
    """Whether ``dock``, a table opened before, is still docked in ``window``."""
    try:
        return dock is not None and dock.parentWidget() is window
    except RuntimeError:  # closed, and deleted with its table
        return False


def labels_table(window: QMainWindow, labels, canvas, iface=None) -> QDockWidget:
    """Open the Labels attribute table as a dock that shows the selected
    features. With QGIS's interface it is QGIS's own table, toolbar and all;
    without one, in tests, a bare table of the same features."""
    if iface is not None:
        dock = _qgis_table(iface, labels)
        if dock is not None:
            return dock
    dock = QDockWidget(f"{labels.name()}: selected roads", window)
    dock.setObjectName("RosaLabelsTable")
    dock.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    view = QgsDualView(dock)
    view.init(labels, canvas)
    view.setFilterMode(QgsAttributeTableFilterModel.FilterMode.ShowSelected)
    view.setView(QgsDualView.ViewMode.AttributeTable)
    dock.setWidget(view)
    window.addDockWidget(RIGHT, dock)
    return dock


def _qgis_table(iface, labels) -> QDockWidget | None:
    """QGIS's attribute table of ``labels``, opened docked, in its table view,
    switched to its own Show Selected Features filter. The annotator's
    settings for new tables are put back straight after."""
    settings = QgsSettings()
    saved = {key: settings.value(key) for key in (DOCKED, LAST_VIEW)}
    settings.setValue(DOCKED, True)
    try:
        dialog = iface.showAttributeTable(labels)
        if dialog is None:
            return None
        dialog.findChild(QAction, SHOW_SELECTED).trigger()
        # QGIS opens the table in the view last used, which may be the form.
        dialog.findChild(QToolButton, TABLE_VIEW).click()
    finally:
        for key, value in saved.items():
            if value is None:
                settings.remove(key)
            else:
                settings.setValue(key, value)
    widget = dialog
    while widget is not None and not isinstance(widget, QDockWidget):
        widget = widget.parentWidget()
    return widget


def _right_docks(window: QMainWindow, panel: QDockWidget) -> list[QDockWidget]:
    """The docks open in the right area besides ``panel``."""
    return [
        dock
        for dock in window.findChildren(QDockWidget)
        if dock is not panel
        and dock.parentWidget() is window
        and not dock.isFloating()
        and not dock.isHidden()
        and window.dockWidgetArea(dock) == RIGHT
    ]


def _redock(window: QMainWindow, panel: QDockWidget):
    """Take ``panel`` out of any tab group or split, back into the right area
    on its own."""
    window.removeDockWidget(panel)
    window.addDockWidget(RIGHT, panel)
    panel.show()  # removing it hid it
