"""Headless Qt/QGIS tests for the review status bar widgets and feedback rules."""

from qgis.gui import QgsStatusBar
from qgis.PyQt.QtCore import QEvent, Qt, QTimer
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QApplication, QLabel, QMainWindow, QPushButton
from rosa_review_queue.status import (
    FOCUS_IN,
    FOCUS_OUT,
    FOCUS_TYPING,
    KIND_ERROR,
    KIND_HINT,
    KIND_INFO,
    KIND_SUCCESS,
    ReviewStatusBar,
)


def test_focus_badge_shows_three_states_and_emits_click_in_qstatusbar(qgis_app):
    window = QMainWindow()
    window.resize(1000, 600)
    clicked = []
    status = ReviewStatusBar(on_focus_click=lambda: clicked.append(True))
    status.attach(window.statusBar())
    window.show()
    qgis_app.processEvents()

    try:
        badge = status.focus_badge
        assert badge.parentWidget() is window.statusBar()
        assert badge.isVisible()
        # Badge sits at the far right of the status bar, to the right of feedback.
        assert badge.geometry().right() > status.message_label.geometry().right()

        status.set_focus_state(FOCUS_OUT)
        assert badge.state == FOCUS_OUT
        assert badge.text() == "Out of Focus"
        out_style = badge.styleSheet()

        status.set_focus_state(FOCUS_IN)
        assert badge.state == FOCUS_IN
        assert badge.text() == "In Focus"
        in_style = badge.styleSheet()

        status.set_focus_state(FOCUS_TYPING)
        assert badge.state == FOCUS_TYPING
        assert badge.text() == "Typing"
        typing_style = badge.styleSheet()

        assert len({out_style, in_style, typing_style}) == 3

        QTest.mouseClick(badge, Qt.MouseButton.LeftButton)
        qgis_app.processEvents()
        assert clicked == [True]
    finally:
        status.detach()
        window.close()


def test_status_bar_places_focus_badge_at_far_right_of_qgsstatusbar_and_detaches(
    qgis_app,
):
    window = QMainWindow()
    window.resize(1200, 600)
    qgs_bar = QgsStatusBar()
    parent_bar = window.statusBar()
    assert parent_bar is not None
    qgs_bar.setParentStatusBar(parent_bar)
    parent_bar.addWidget(qgs_bar, 1)

    native_left = QLabel("Locator")
    native_right = QLabel("EPSG:32735")
    qgs_bar.addPermanentWidget(native_left, 0, QgsStatusBar.Anchor.AnchorLeft)
    qgs_bar.addPermanentWidget(native_right, 0, QgsStatusBar.Anchor.AnchorRight)

    status = ReviewStatusBar()
    status.attach(qgs_bar)
    window.show()
    qgis_app.processEvents()

    try:
        assert status.focus_badge.isVisible()
        assert native_left.isVisible() and native_right.isVisible()
        # Focus badge is at the far right, after native controls and feedback.
        assert (
            status.focus_badge.geometry().left()
            >= status.message_label.geometry().right()
        )
        assert status.message_label.geometry().left() >= native_right.geometry().right()
    finally:
        status.detach()
        qgis_app.processEvents()
        assert not status.focus_badge.isVisible()
        assert not status.message_label.isVisible()
        assert native_left.isVisible() and native_right.isVisible()
        window.close()


def test_feedback_levels_style_success_error_and_info_distinctly(qgis_app):
    window = QMainWindow()
    status = ReviewStatusBar()
    status.attach(window.statusBar())
    window.show()
    qgis_app.processEvents()

    try:
        status.show_success("Applied fix on #12: deleted label rows 4, 5.")
        assert status.kind == KIND_SUCCESS
        assert status.text == "Applied fix on #12: deleted label rows 4, 5."
        assert status.message_label.text() == status.text
        success_style = status.message_label.styleSheet()

        status.show_info("Cut road active: click a road to cut it.")
        assert status.kind == KIND_INFO
        assert status.text == "Cut road active: click a road to cut it."
        info_style = status.message_label.styleSheet()

        status.show_error("Could not save edits:\ndatabase is locked")
        assert status.kind == KIND_ERROR
        assert status.has_error is True
        assert status.text == "Could not save edits: database is locked"
        assert "database is locked" in status.message_label.toolTip()
        error_style = status.message_label.styleSheet()

        assert len({success_style, info_style, error_style}) == 3

        status.clear()
        assert status.text == ""
        assert status.kind == ""
        assert status.has_error is False
    finally:
        status.detach()
        window.close()


def test_hover_replaces_routine_feedback_restores_on_leave_and_keeps_errors(qgis_app):
    window = QMainWindow()
    button = QPushButton("Apply fix (A)", window)
    dynamic_label = ["Mark reviewed"]
    other = QPushButton("Mark reviewed (V)", window)
    status = ReviewStatusBar()
    status.attach(window.statusBar())
    status.register_hover(button, "Apply the current flag's fix (A)")
    status.register_hover(other, lambda: f"{dynamic_label[0]} (V)")
    window.show()
    qgis_app.processEvents()

    try:
        # Routine info feedback: hover replaces, leave restores.
        status.show_info("Flag 2 of 10: #5 stub.")
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
        assert status.kind == KIND_HINT
        assert status.text == "Apply the current flag's fix (A)"
        QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
        assert status.kind == KIND_INFO
        assert status.text == "Flag 2 of 10: #5 stub."

        # Routine success feedback: hover replaces, leave restores green success.
        status.show_success("Marked flag #5 reviewed.")
        dynamic_label[0] = "Unmark reviewed"
        QApplication.sendEvent(other, QEvent(QEvent.Type.Enter))
        assert status.kind == KIND_HINT
        assert status.text == "Unmark reviewed (V)"
        QApplication.sendEvent(other, QEvent(QEvent.Type.Leave))
        assert status.kind == KIND_SUCCESS
        assert status.text == "Marked flag #5 reviewed."

        # Action triggered while pointer stays over button shows the outcome,
        # and leaving afterwards keeps that outcome visible.
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
        assert status.kind == KIND_HINT
        status.show_success("Applied fix on #5.")
        assert status.kind == KIND_SUCCESS
        assert status.text == "Applied fix on #5."
        QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
        assert status.kind == KIND_SUCCESS
        assert status.text == "Applied fix on #5."

        # Error remains visible across hover enter and exit until next action.
        status.show_error("X does not apply to a flag.")
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
        assert status.kind == KIND_ERROR
        assert status.text == "X does not apply to a flag."
        QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
        assert status.kind == KIND_ERROR
        assert status.text == "X does not apply to a flag."

        # Next action replaces the error and resumes normal hover behavior.
        status.show_info("Flag 3 of 10: #8 gap.")
        assert status.has_error is False
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
        assert status.kind == KIND_HINT
        assert status.text == "Apply the current flag's fix (A)"
        QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
        assert status.kind == KIND_INFO
        assert status.text == "Flag 3 of 10: #8 gap."
    finally:
        status.detach()
        window.close()


def test_clipped_feedback_can_be_opened_with_the_keyboard(qgis_app):
    window = QMainWindow()
    status = ReviewStatusBar()
    status.attach(window.statusBar())
    feedback = status.message_label
    feedback.setFixedWidth(120)
    window.show()
    qgis_app.processEvents()

    try:
        message = (
            "Could not save edits:\nLabel 42 was changed outside the review panel."
        )
        status.show_error(message)
        assert (
            feedback.fontMetrics().horizontalAdvance(feedback.text()) > feedback.width()
        )
        menu = feedback.menu()
        seen = []

        def inspect_popup():
            details = menu.findChild(QLabel)
            seen.append((menu.isVisible(), details.text()))
            menu.hide()

        feedback.setFocus()
        QTimer.singleShot(50, inspect_popup)
        QTest.keyClick(feedback, Qt.Key.Key_Space)
        QTest.qWait(60)
        assert seen == [(True, message)]
        assert status.kind == KIND_ERROR
    finally:
        status.detach()
        window.close()
