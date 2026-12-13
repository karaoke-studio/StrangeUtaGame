from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QTableWidget, QWidget
from qfluentwidgets import PushButton, Theme as FluentTheme, qconfig
from qfluentwidgets.common.style_sheet import getStyleSheet, styleSheetManager

from strange_uta_game.frontend.theme import ThemeMode, theme


def test_round_menu_owns_its_private_style_until_native_deletion(qtbot):
    from PyQt6.QtWidgets import QStyle
    from qfluentwidgets import RoundMenu

    menu = RoundMenu()
    qtbot.addWidget(menu)
    # PyQt can clear wrapper references before the deferred Qt deletion.
    # A late font or polish event still needs the underlying Fusion style.
    styles = menu.findChildren(QStyle, options=Qt.FindChildOption.FindDirectChildrenOnly)
    assert any(style.objectName().lower() == "fusion" for style in styles)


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
    original_qss = button.styleSheet()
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
        assert button._sug_fluent_pending
        assert not button.property("dirty-qss")
        assert button.styleSheet() == original_qss
        assert not header.property("sugDark")
        hidden.show()
        assert not button._sug_fluent_pending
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
        theme.refresh_accent()
        assert calls == [True]
        editor.hide()
        theme.refresh_accent()
        editor.show()
        assert calls == [True]
        theme.mode = ThemeMode.LIGHT
        assert calls == [True, False]
    finally:
        editor.close()
        editor.deleteLater()
        theme.mode = original


def test_host_palette_reaches_plain_children_below_styled_ancestor(qapp):
    from PyQt6.QtGui import QColor, QPalette
    from PyQt6.QtWidgets import QLabel

    original = theme.mode
    host = QWidget()
    host.setObjectName("host")
    host.setStyleSheet("#host { padding: 1px; }")
    page = QWidget(host)
    label = QLabel("test", page)
    custom = QLabel("custom", page)
    role = QPalette.ColorRole.WindowText
    colors = custom.palette()
    colors.setColor(role, QColor("#bb3355"))
    custom.setPalette(colors)

    def customize(palette, dark):
        palette.setColor(role, QColor("#eeeeee" if dark else "#222222"))

    try:
        theme.mode = ThemeMode.LIGHT
        theme.set_palette_customizer(customize)
        host.show()
        for mode, expected in ((ThemeMode.DARK, "#eeeeee"), (ThemeMode.LIGHT, "#222222")):
            theme.mode = mode
            assert label.palette().color(role) == QColor(expected)
            assert custom.palette().color(role) == QColor("#bb3355")
            page.hide()
            theme.mode = ThemeMode.LIGHT if theme.is_dark else ThemeMode.DARK
            theme.mode = mode
            page.show()
            assert label.palette().color(role) == QColor(expected)
    finally:
        host.close()
        host.deleteLater()
        theme.set_palette_customizer(None)
        theme.mode = original


def test_repeated_fluent_templates_render_once_and_preserve_overrides(qapp, monkeypatch):
    from qfluentwidgets.common import style_sheet

    original = theme.mode
    theme.mode = ThemeMode.LIGHT
    host = QWidget()
    buttons = [PushButton(str(i), host) for i in range(3)]
    style_sheet.setCustomStyleSheet(buttons[2], "PushButton { padding: 3px; }", "PushButton { padding: 4px; }")
    host.show()
    calls = []
    render = style_sheet.renderQss

    def record(raw):
        calls.append(raw)
        return render(raw)

    monkeypatch.setattr(style_sheet, "renderQss", record)
    try:
        theme.mode = ThemeMode.DARK
        raw = styleSheetManager.source(buttons[0]).content(FluentTheme.DARK)
        assert calls.count(raw) == 1
        assert buttons[0].styleSheet() == buttons[1].styleSheet() == render(raw)
        assert "padding: 4px" in buttons[2].styleSheet()
        theme.mode = ThemeMode.LIGHT
        assert "padding: 3px" in buttons[2].styleSheet()
    finally:
        host.close()
        host.deleteLater()
        theme.mode = original


def test_hidden_fluent_render_uses_latest_theme_without_show(qapp):
    original = theme.mode
    theme.mode = ThemeMode.LIGHT
    button = PushButton("test")
    button.ensurePolished()
    try:
        theme.mode = ThemeMode.DARK
        assert button._sug_fluent_pending
        button.grab()
        assert not button.isVisible()
        assert not button._sug_fluent_pending
        assert button.styleSheet() == getStyleSheet(styleSheetManager.source(button), FluentTheme.DARK)
    finally:
        button.deleteLater()
        theme.mode = original


def test_refresh_accent_updates_fluent_without_changing_mode_or_editor(qapp, monkeypatch):
    from PyQt6.QtGui import QColor
    from qfluentwidgets import PrimaryPushButton, themeColor

    previous_mode, previous_accent = theme.mode, qconfig.get(qconfig.themeColor)
    theme.mode = ThemeMode.LIGHT
    visible = PrimaryPushButton("visible")
    hidden = PrimaryPushButton("hidden")
    visible.show()
    hidden.ensurePolished()
    original_qss = hidden.styleSheet()
    editor_colors = theme.colors
    playhead = theme.accent_primary
    calls = []
    monkeypatch.setattr(theme, "_sync_dialog_titlebar_theme", lambda: calls.append("native"))
    monkeypatch.setattr(qapp, "setStyleSheet", lambda *_: calls.append("global"))
    try:
        qconfig.set(qconfig.themeColor, QColor("#2843af"), save=False)
        theme.refresh_accent()
        assert theme.mode is ThemeMode.LIGHT
        assert theme.colors is editor_colors
        assert theme.accent_primary == playhead
        assert themeColor().name() in visible.styleSheet().lower()
        assert hidden.styleSheet() == original_qss
        assert not calls
        hidden.show()
        assert hidden.styleSheet() == visible.styleSheet()

        # A hidden control may also have missed a complete mode change.
        hidden.hide()
        theme.mode = ThemeMode.DARK
        theme.refresh_accent()
        hidden.show()
        assert hidden.styleSheet() == getStyleSheet(styleSheetManager.source(hidden), FluentTheme.DARK)
        assert hidden.styleSheet() == visible.styleSheet()
    finally:
        for button in (visible, hidden):
            button.close()
            button.deleteLater()
        qconfig.set(qconfig.themeColor, previous_accent, save=False)
        theme.refresh_accent()
        theme.mode = previous_mode


def test_accent_refresh_preserves_waveform_cache_and_recolors_page_marker(qapp, monkeypatch):
    from PyQt6.QtGui import QColor
    from qfluentwidgets import themeColor
    from strange_uta_game.frontend.editor.timing.timeline_widget import WaveformDisplay
    from strange_uta_game.frontend.export.kirakara_page_dialog import KirakaraPage, _KirakaraPageCard

    original = qconfig.get(qconfig.themeColor)
    waveform = WaveformDisplay()
    card = _KirakaraPageCard(0, KirakaraPage((), ""), "")
    card.show()
    invalidations = []
    monkeypatch.setattr(waveform, "_invalidate_static_layer", lambda: invalidations.append(True))
    try:
        qconfig.set(qconfig.themeColor, QColor("#2857cf"), save=False)
        theme.refresh_accent()
        assert not invalidations
        assert card._marker.palette().windowText().color().name() == themeColor().name()
    finally:
        waveform.deleteLater()
        card.close()
        card.deleteLater()
        qconfig.set(qconfig.themeColor, original, save=False)
        theme.refresh_accent()
