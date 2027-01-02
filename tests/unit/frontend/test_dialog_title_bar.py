"""Shared caption layout and window controls, independent of the host platform."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QLabel, QVBoxLayout

from strange_uta_game.frontend import dialog_title_bar as captions
from strange_uta_game.frontend import fluent_widgets
from strange_uta_game.frontend.dialog_title_bar import AppDialog, DialogTitleBar


def _window(qtbot):
    dialog = AppDialog()
    qtbot.addWidget(dialog)
    dialog.setWindowTitle("查找和替换")
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(0, 0, 0, 0)
    content = QLabel("内容", dialog)
    content.setMinimumSize(320, 140)
    layout.addWidget(content)
    return dialog, content


@pytest.mark.parametrize("fixed", [True, False])
def test_caption_preserves_content_size_on_reopen(qtbot, monkeypatch, fixed):
    monkeypatch.setattr(captions, "use_dialog_caption", lambda: True)
    dialog, content = _window(qtbot)
    if fixed:
        dialog.setFixedSize(420, 220)
    else:
        dialog.resize(420, 220)
    dialog.show()
    bar = dialog._title_bar
    assert isinstance(bar, DialogTitleBar)
    assert bar.minimize_button is None and bar.maximize_button is None
    assert content.geometry().getRect() == (0, bar.height(), 420, 220)
    dialog.hide()
    dialog.show()
    assert dialog._title_bar is bar
    assert content.height() == 220
    if fixed:
        assert dialog.size() == dialog.minimumSize() == dialog.maximumSize()
    else:
        content.setMinimumHeight(360)
        qtbot.waitUntil(lambda: dialog.minimumHeight() == 360 + bar.height())


def test_platform_and_frameless_windows_keep_their_caption(qtbot, monkeypatch):
    monkeypatch.setattr(captions, "use_dialog_caption", lambda: False)
    dialog, content = _window(qtbot)
    dialog.resize(420, 220)
    dialog.show()
    assert dialog._title_bar is None
    assert content.height() == 220

    monkeypatch.setattr(captions, "use_dialog_caption", lambda: True)
    popup, _ = _window(qtbot)
    popup.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    popup.show()
    assert popup._title_bar is None
    assert popup.layout().menuBar() is None


def test_fulltext_window_actions_follow_flags_and_state(qtbot, monkeypatch):
    monkeypatch.setattr(captions, "use_dialog_caption", lambda: True)
    dialog, _ = _window(qtbot)
    dialog.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint)
    dialog.resize(640, 400)
    dialog.show()
    bar = dialog._title_bar
    assert bar.minimize_button.isVisible()
    assert bar.maximize_button.isVisible()
    assert bar.maximize_button.accessibleName() == bar.tr("最大化")
    bar.maximize_button.click()
    qtbot.waitUntil(dialog.isMaximized)
    assert bar.maximize_button.accessibleName() == bar.tr("还原窗口")
    bar.maximize_button.click()
    qtbot.waitUntil(lambda: not dialog.isMaximized())
    assert bar.maximize_button.toolTip() == bar.tr("最大化")


def test_fluent_messages_use_one_title_and_keep_busy_controls_hidden(
    qtbot, monkeypatch
):
    monkeypatch.setattr(fluent_widgets, "use_dialog_caption", lambda: True)
    message = fluent_widgets.make_message_box(None, "确认批量替换", "继续替换？")
    qtbot.addWidget(message)
    message.show()
    assert message._title_bar.title.text() == message.windowTitle()
    assert not message.titleLabel.isVisible()
    assert not message.windowTitleLabel.isVisible()
    with qtbot.waitSignal(message.rejected):
        message._title_bar.close_button.click()
    busy = fluent_widgets.message_busy(None, "任务执行中", "请稍候")
    qtbot.addWidget(busy)
    busy.show()
    assert busy._title_bar.close_button.isHidden()
    assert busy.yesButton.isHidden()
    assert busy.cancelButton.isHidden()
    busy.accept()


def test_caption_tracks_window_title_and_close_rejects(qtbot):
    dialog = QDialog()
    dialog.resize(420, 180)
    body = QVBoxLayout(dialog)
    bar = DialogTitleBar(dialog)
    body.setMenuBar(bar)
    dialog.setWindowTitle("修改所选字符")
    qtbot.addWidget(dialog)
    dialog.show()
    assert bar.title.text() == dialog.windowTitle()
    dialog.setWindowTitle("星空" * 80)
    assert bar.title.text().endswith("…")
    assert bar.title.accessibleName() == dialog.windowTitle()
    assert bar.title.toolTip()
    assert bar.geometry().top() == 0
    assert bar.width() == dialog.width()
    assert bar.close_button.accessibleName() == bar.tr("关闭")
    with qtbot.waitSignal(dialog.rejected):
        qtbot.mouseClick(bar.close_button, Qt.MouseButton.LeftButton)
