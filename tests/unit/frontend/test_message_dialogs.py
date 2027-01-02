"""验证消息窗口的默认操作、返回索引和长文布局。"""

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from strange_uta_game.frontend import fluent_widgets as dialogs
from strange_uta_game.frontend.editor.timing.ttml_notice import (
    TtmlDroppedFeaturesDialog,
)
from strange_uta_game.frontend.ui_motion import ActionButton, PrimaryActionButton


@pytest.fixture
def window(qtbot):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.show()
    return owner


@pytest.mark.parametrize("pick", [0, 1, 2, "return", "esc", "close"])
def test_choice_uses_requested_default_and_keeps_original_index(window, pick):
    labels = ["全部重新分析", "仅分析未注音字符", "取消"]
    before = []

    def choose():
        box = window.findChild(dialogs.FluentMessageBox)
        before.append(
            (
                [button.text() for button in box.action_buttons],
                [button.isDefault() for button in box.action_buttons],
                [type(button) for button in box.action_buttons],
                box.isModal(),
            )
        )
        if pick == "return":
            QTest.keyClick(box, Qt.Key.Key_Return)
        elif pick == "esc":
            QTest.keyClick(box, Qt.Key.Key_Escape)
        elif pick == "close":
            box.close()
        else:
            box.action_buttons[pick].click()

    QTimer.singleShot(0, choose)
    result = dialogs.message_choice(
        window, "自动分析", "请选择分析范围", labels, default=1
    )
    assert result == (pick if isinstance(pick, int) else 1 if pick == "return" else -1)
    assert before == [
        (
            labels,
            [False, True, False],
            [ActionButton, PrimaryActionButton, ActionButton],
            False,
        )
    ]


@pytest.mark.parametrize("default_cancel", [True, False])
def test_confirmation_enter_respects_the_safe_default(window, default_cancel):
    def press_enter():
        box = window.findChild(dialogs.FluentMessageBox)
        QTest.keyClick(box, Qt.Key.Key_Return)

    QTimer.singleShot(0, press_enter)
    result = dialogs.message_question(
        window,
        "删除演唱者",
        "确定删除选中的演唱者？",
        yes_text="删除",
        default_cancel=default_cancel,
    )
    assert result is not default_cancel


def test_long_copyable_notification_scrolls_without_moving_actions(qtbot):
    content = "<项目> " + "a" * 350 + "\n" + "\n".join(f"第 {i} 行" for i in range(100))
    dialog = dialogs.make_message_box(None, "导入提示", content)
    qtbot.addWidget(dialog)
    dialog.setContentCopyable(True)
    dialog.hideCancelButton()
    dialog.show()
    qtbot.waitExposed(dialog)
    text = dialog.contentLabel
    assert text.toPlainText() == content
    assert text.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    assert text.verticalScrollBar().maximum() > 0
    assert text.horizontalScrollBar().maximum() == 0
    assert dialog.cancelButton.isHidden()
    assert dialog.yesButton.width() < dialog.width() / 2
    assert dialog.rect().contains(dialog.yesButton.geometry())
    assert dialog.card.geometry().bottom() < dialog.yesButton.y()
    text.verticalScrollBar().setValue(text.verticalScrollBar().maximum())
    assert dialog.yesButton.isVisible()


def test_compact_notice_and_suppression_control_stay_separate(qtbot):
    features = ["字体、颜色、位置", "头部翻译"]
    dialog = TtmlDroppedFeaturesDialog(None, features)
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    assert all(item in dialog.contentLabel.toPlainText() for item in features)
    assert not dialog.contentLabel.verticalScrollBar().isVisible()
    assert dialog.check_suppress.geometry().right() < dialog.yesButton.x()
    assert dialog.card.geometry().bottom() < dialog.check_suppress.y()
    dialog.check_suppress.click()
    assert dialog.suppress_future
    with qtbot.waitSignal(dialog.accepted):
        dialog.yesButton.click()


def test_long_choices_stack_in_source_order(qtbot):
    labels = [
        "Keep the current text " * 2,
        "Replace changed entries " * 2,
        "Analyze all characters " * 2,
    ]
    box = dialogs.make_message_box(None, "Import", "Select an option", buttons=labels)
    qtbot.addWidget(box)
    box.show()
    qtbot.waitExposed(box)
    previous = box.card.geometry().bottom()
    for button in box.action_buttons:
        assert button.y() > previous
        assert box.rect().contains(button.geometry())
        assert button.width() >= button.sizeHint().width()
        previous = button.geometry().bottom()
