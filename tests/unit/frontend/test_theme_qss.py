from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QTableWidget, QWidget
from qfluentwidgets import PushButton, Theme as FluentTheme, qconfig
from qfluentwidgets.common.style_sheet import getStyleSheet, styleSheetManager

from strange_uta_game.frontend.theme import ThemeMode, theme


def test_dark_global_qss_styles_native_tooltips_and_headers():
    qss = theme._build_global_qss()

    assert 'QToolTip[sugDark="true"]' in qss
    assert 'QHeaderView[sugDark="true"]::section' in qss
    assert "background-color: #2D2D2D" in qss
    assert "color: #FFFFFF" in qss
    assert "QHeaderView::section" in qss
    assert "color: #CCCCCC" in qss


def test_light_global_qss_keeps_native_tooltips_and_headers_light():
    qss = theme._build_global_qss()

    assert "QToolTip" in qss
    assert "background-color: #FFFFDC" in qss
    assert "color: #000000" in qss
    assert "QHeaderView::section" in qss
    assert "color: #333333" in qss


def test_switch_once_without_nested_events_or_replacing_application_qss(qapp, monkeypatch):
    original = theme.mode
    theme.mode = ThemeMode.LIGHT
    pending = []
    calls = []
    hidden = QWidget()
    table = QTableWidget(1, 1, hidden)
    button = PushButton("test", hidden)
    hidden.ensurePolished()
    header = table.horizontalHeader()
    source = styleSheetManager.source(button)
    applied = []
    monkeypatch.setattr(qapp, "setStyleSheet", applied.append)

    def record():
        calls.append(theme.is_dark)

    theme.changed.connect(record)
    try:
        QTimer.singleShot(0, lambda: pending.append(True))
        theme.mode = ThemeMode.DARK
        assert not pending
        for _ in range(4):
            qapp.processEvents()
        assert pending
        assert calls == [True]
        assert not applied
        assert button.property("dirty-qss")
        assert not header.property("sugDark")
        hidden.show()
        assert header.property("sugDark")
        assert not button.property("dirty-qss")
        assert button.styleSheet() == getStyleSheet(source, FluentTheme.DARK)
        assert styleSheetManager.source(button) is source
        theme.mode = ThemeMode.LIGHT
        assert not header.property("sugDark")
        assert calls == [True, False]
        assert styleSheetManager.source(button) is source
        assert not applied
    finally:
        theme.changed.disconnect(record)
        hidden.close()
        hidden.deleteLater()
        theme.mode = original


def test_forced_theme_tracks_system_for_return_to_auto(qapp, monkeypatch):
    original = theme.mode
    monkeypatch.setattr(theme, "_is_win10", False)
    previous = theme._system_is_dark
    try:
        theme.mode = ThemeMode.LIGHT
        revision = theme._revision
        theme._on_system_theme_changed(Qt.ColorScheme.Dark)
        for _ in range(4):
            qapp.processEvents()
        assert theme.is_dark is False
        assert qconfig.theme == FluentTheme.LIGHT
        assert theme._revision == revision + 1
        theme.mode = ThemeMode.AUTO
        assert theme.is_dark is True
        assert qconfig.theme == FluentTheme.DARK
        revision = theme._revision
        theme.mode = ThemeMode.DARK
        assert theme._revision == revision
    finally:
        theme._system_is_dark = previous
        theme.mode = original


def test_fluent_qss_change_does_not_require_a_second_polish(qapp, monkeypatch):
    original = theme.mode
    button = PushButton("test")
    button.show()
    revisions = []
    refresh = theme._refresh_widget

    def record(widget):
        if widget is button:
            # The visible walk should find the new revision already installed.
            revisions.append(getattr(widget, "_sug_theme_revision", None))
        refresh(widget)

    monkeypatch.setattr(theme, "_refresh_widget", record)
    try:
        theme.mode = ThemeMode.LIGHT if theme.is_dark else ThemeMode.DARK
        assert revisions == [theme._revision]
        assert button.styleSheet() == getStyleSheet(styleSheetManager.source(button))
    finally:
        button.close()
        button.deleteLater()
        theme.mode = original


def test_fulltext_editor_defers_highlighting_until_visible(qapp, monkeypatch):
    from strange_uta_game.frontend.editor.fulltext_interface import RubyInterface

    original = theme.mode
    editor = RubyInterface()
    editor.text_edit.setPlainText("[00:03.00]test")
    calls = []
    refresh = editor._highlighter.rehighlight_with_theme

    def record():
        calls.append(theme.is_dark)
        refresh()

    monkeypatch.setattr(editor._highlighter, "rehighlight_with_theme", record)
    try:
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT, ThemeMode.DARK):
            theme.mode = mode
        assert not calls
        editor.show()
        assert calls == [True]
        assert editor._highlighter._formats["start"].foreground().color() == theme.syntax_timestamp
        editor.hide()
        editor.show()
        assert calls == [True]
        theme.mode = ThemeMode.LIGHT
        assert calls == [True, False]
    finally:
        editor.close()
        editor.deleteLater()
        theme.mode = original
