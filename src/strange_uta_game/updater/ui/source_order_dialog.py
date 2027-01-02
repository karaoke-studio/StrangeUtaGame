"""更新源优先级编辑弹窗。

提供 :class:`SourceOrderDialog`：

* 一个可拖动重排的 ``QListWidget``（也支持上移/下移按钮）。
* 卡片内说明排序规则，底部保留确定和取消操作。
* 用户点确定后，:attr:`order` 暴露最终排序，调用方负责持久化。
"""

from __future__ import annotations

from PyQt6.QtCore import QCoreApplication, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import ListWidget

from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.ui_motion import ActionButton as PushButton
from strange_uta_game.frontend.workbench import ActionDialog, editor_label
from strange_uta_game.messages import ui_text

from ..sources import SOURCE_IDS, SOURCE_LABELS, SourceId, normalize_order


def _tr(s: str) -> str:
    return QCoreApplication.translate("UpdaterUI", s)


class SourceOrderDialog(ActionDialog):
    """让用户拖拽 / 上下移动编辑更新源优先级。

    使用方式：

    .. code-block:: python

        dlg = SourceOrderDialog(current=["github", "gh-proxy"], parent=self)
        if dlg.exec():
            new_order = dlg.order  # ["gh-proxy", "github"] 之类
    """

    def __init__(self, current: list[str], parent: QWidget | None = None):
        super().__init__(parent, _tr("调整更新源优先级"), (_tr("确定"), _tr("取消")))
        self._initial: list[SourceId] = normalize_order(current)
        self.order: list[SourceId] = list(self._initial)
        self._build_ui()

    # ── 暴露给外部的最终选择 ──

    def accept(self) -> None:  # type: ignore[override]
        # 在关闭前从 list widget 同步出最终顺序
        self.order = self._read_order()
        super().accept()

    # ── UI ──

    def _build_ui(self) -> None:
        hint = editor_label(
            _tr(
                "按顺序尝试，前一项失败时自动降级到下一项。\n"
                "你可以拖动条目，或选中条目后用右侧 ↑/↓ 按钮调整。"
            ),
        )
        hint.setWordWrap(True)
        self.viewLayout.addWidget(hint)

        body = QWidget(self)
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 8, 0, 0)
        body_layout.setSpacing(10)

        # 列表
        self.list_widget = ListWidget(body)
        self.list_widget.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list_widget.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.list_widget.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list_widget.setFont(ui_font(10))
        self.list_widget.setMinimumWidth(275)
        self.list_widget.setMinimumHeight(180)
        for sid in self._initial:
            item = QListWidgetItem(ui_text(SOURCE_LABELS.get(sid, sid)))
            item.setData(Qt.ItemDataRole.UserRole, sid)
            self.list_widget.addItem(item)
        body_layout.addWidget(self.list_widget, 1)

        # 右侧按钮列
        btn_col = QWidget(body)
        btn_col_layout = QVBoxLayout(btn_col)
        btn_col_layout.setContentsMargins(0, 0, 0, 0)
        btn_col_layout.setSpacing(6)
        self.btn_up = PushButton(_tr("↑ 上移"), btn_col)
        self.btn_up.setFont(ui_font(10))
        self.btn_up.clicked.connect(self._on_up)
        btn_col_layout.addWidget(self.btn_up)
        self.btn_down = PushButton(_tr("↓ 下移"), btn_col)
        self.btn_down.setFont(ui_font(10))
        self.btn_down.clicked.connect(self._on_down)
        btn_col_layout.addWidget(self.btn_down)
        self.btn_reset = PushButton(_tr("恢复默认"), btn_col)
        self.btn_reset.setFont(ui_font(10))
        self.btn_reset.clicked.connect(self._on_reset)
        btn_col_layout.addWidget(self.btn_reset)
        btn_col_layout.addStretch(1)
        body_layout.addWidget(btn_col, 0)

        self.viewLayout.addWidget(body)

        for button in (self.btn_up, self.btn_down, self.btn_reset):
            button.setAutoDefault(False)
        self.list_widget.setCurrentRow(0)

        self.setMinimumWidth(520)

    # ── 槽 ──

    def _selected_row(self) -> int:
        items = self.list_widget.selectedItems()
        if not items:
            return -1
        return self.list_widget.row(items[0])

    def _on_up(self) -> None:
        row = self._selected_row()
        if row <= 0:
            return
        item = self.list_widget.takeItem(row)
        if item is None:
            return
        self.list_widget.insertItem(row - 1, item)
        self.list_widget.setCurrentRow(row - 1)

    def _on_down(self) -> None:
        row = self._selected_row()
        if row < 0 or row >= self.list_widget.count() - 1:
            return
        item = self.list_widget.takeItem(row)
        if item is None:
            return
        self.list_widget.insertItem(row + 1, item)
        self.list_widget.setCurrentRow(row + 1)

    def _on_reset(self) -> None:
        self.list_widget.clear()
        for sid in SOURCE_IDS:
            item = QListWidgetItem(ui_text(SOURCE_LABELS.get(sid, sid)))
            item.setData(Qt.ItemDataRole.UserRole, sid)
            self.list_widget.addItem(item)
        self.list_widget.setCurrentRow(0)

    # ── 读出最终顺序 ──

    def _read_order(self) -> list[SourceId]:
        out: list[SourceId] = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is None:
                continue
            sid = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(sid, str) and sid in SOURCE_IDS:
                out.append(sid)  # type: ignore[arg-type]
        return normalize_order(out)
