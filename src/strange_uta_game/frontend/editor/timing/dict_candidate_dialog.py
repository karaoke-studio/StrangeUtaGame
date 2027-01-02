"""候补字典查询对话框 + 字典条目 → 字符行填充工具。

被「批量变更 / 修改所选字符 / 编辑字符(F2)」三个对话框复用：底部操作区的
"查询候补字典"按钮，点击弹出本对话框，列出**完全匹配** word 的所有词典条目
（本地 + 启用网络源，经 ``load_effective_dictionary``）。用户双击条目或点"应用"
后，调用方按选中条目的 annotated reading 解析填充字符行（含 RubyPart / check_count /
连词），再执行原对话框的应用逻辑并关闭两窗口。

公共 API
--------
* :func:`query_dict_candidates` — word → 完全匹配的条目列表（保序、去重 reading）。
* :func:`delete_dict_candidate` — 从本地词典 + 所有网络源缓存删除某 ``(word, reading)``。
* :func:`apply_entry_to_dialog_rows` — 把 ``(word, reading)`` 解析并填充到一个具备
  ``edit_new_chars`` + ``_char_rows`` 结构的对话框；返回是否成功。
* :class:`DictCandidateDialog` — 候补列表对话框（支持选中应用 / 删除条目）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QCoreApplication, QSignalBlocker, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QTableWidgetItem, QVBoxLayout
from qfluentwidgets import (
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    TableWidget,
)

from strange_uta_game.backend.domain.graphemes import split_graphemes
from strange_uta_game.frontend.fluent_widgets import message_question
from strange_uta_game.frontend.window_sizing import fit_to_screen

from .character_editor import (
    CharacterEditorDialog,
    EditorDialog,
    RubyPreview,
    SourceLabel,
    editor_label,
)


def query_dict_candidates(word: str) -> List[Dict[str, Any]]:
    """返回 word 完全匹配的词典条目（本地 + 启用网络源）。

    Args:
        word: 待查询原文（完全相等匹配 entry["word"]）。

    Returns:
        ``[{"word": str, "reading": str}, ...]``，按 effective dict 顺序（优先级），
        相同 reading 去重。查询失败 / 无匹配 → 空列表。
    """
    word = (word or "").strip()
    if not word:
        return []
    try:
        from strange_uta_game.frontend.settings.app_settings import AppSettings

        entries = AppSettings().load_effective_dictionary()
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    seen_readings: set = set()
    for e in entries or []:
        if (e.get("word") or "").strip() != word:
            continue
        reading = (e.get("reading") or "").strip()
        if reading in seen_readings:
            continue
        seen_readings.add(reading)
        out.append({"word": word, "reading": reading})
    return out


def delete_dict_candidate(word: str, reading: str) -> int:
    """从本地词典 + 所有网络源缓存删除完全匹配 ``(word, reading)`` 的条目。

    Args:
        word: 待删除原文（完全相等匹配）。
        reading: 待删除注音（完全相等匹配）。

    Returns:
        删除的条目总数（本地 + 各网络源累计）。失败 / 无匹配 → 0。
        网络源条目下次拉取会被重新写回（删除不持久），由网络源语义决定。
    """
    try:
        from strange_uta_game.frontend.settings.app_settings import AppSettings

        return AppSettings().delete_dictionary_entry(word, reading)
    except Exception:
        return 0


def _reading_items(word: str, reading: str) -> list[tuple[str, list[str], bool]]:
    """预览和应用共享同一套词典分段、字素簇校验和连词规则。"""
    from strange_uta_game.backend.application.auto_check_service import (
        _parse_dict_reading,
    )

    parsed = _parse_dict_reading(reading, word)
    glyphs = split_graphemes(word)
    if parsed is None or len(parsed[0]) != len(glyphs):
        return []
    parts, blocks = parsed
    items = []
    for i, char in enumerate(glyphs):
        linked = i + 1 < len(glyphs) and blocks[i] != -1 and blocks[i] == blocks[i + 1]
        items.append((char, parts[i], linked))
    return items


def apply_entry_to_dialog_rows(dialog: Any, word: str, reading: str) -> bool:
    """把词典条目 ``(word, reading)`` 解析后填充到对话框的字符行。

    要求 ``dialog`` 具备：
      * ``edit_new_chars`` (QLineEdit)：设置其文本会触发行重建到 len(word) 行；
      * ``_char_rows``：``[(label, edit_ruby, edit_check, chk_linked), ...]``。

    解析按"完全遵循词典格式"：
      * RubyPart：annotated 段内 ``|`` 分隔 → 行注音框用半角逗号连接（行约定）；
      * check_count：= 该字符 RubyPart 数（无 part → 1）；
      * 连词：同 annotated block 内相邻字符 linked=True。

    Returns:
        成功填充 True；reading 解析失败 / raw≠word → False（不改动对话框）。
    """
    items = _reading_items(word, reading)
    if not items:
        return False

    # 强制"直接应用"分段模式：使行注音框里的逗号分段被原样采纳，
    # 不被"按字符/按 mora 均分"重新切分，确保完全遵循词典格式。
    radio_direct = getattr(dialog, "_radio_direct", None)
    if radio_direct is not None:
        try:
            radio_direct.setChecked(True)
        except Exception:
            pass

    if isinstance(dialog, CharacterEditorDialog):
        dialog.set_draft(
            word,
            [
                (",".join(parts), str(max(1, len(parts))), linked)
                for _, parts, linked in items
            ],
        )
        return True

    # 嵌入宿主也可以只实现 edit_new_chars + _char_rows 协议。
    dialog.edit_new_chars.setText(word)

    rows = getattr(dialog, "_char_rows", [])
    if len(rows) != len(items):
        return False

    for (_, edit_ruby, edit_check, chk_linked), (_, parts, linked) in zip(rows, items):
        edit_ruby.setText(",".join(parts))
        edit_check.setText(str(max(1, len(parts))))
        chk_linked.setChecked(linked)
    return True


class DictCandidateDialog(EditorDialog):
    """候补字典查询对话框：列出 word 的完全匹配条目，供选择应用。"""

    def __init__(self, word: str, parent=None):
        super().__init__(
            parent, QCoreApplication.translate("DictCandidateDialog", "查询候补字典")
        )
        self._word = (word or "").strip()
        self._candidates = query_dict_candidates(self._word)
        self._selected_entry: Optional[Dict[str, Any]] = None

        self._count = editor_label("")
        self._hint = editor_label(
            self.tr("双击条目或点击「应用」，立即写入注音、节奏点和连词。")
        )
        self._hint.setWordWrap(True)
        intro = QHBoxLayout()
        intro.addWidget(self._hint, 1)
        self.add_title_action(self._count, intro)
        self.body.addLayout(intro)

        panel = QFrame(self)
        panel.setObjectName("editorCard")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(10)
        self._table = TableWidget(panel)
        self._table.setColumnCount(2)
        self._table.setHorizontalHeaderLabels([self.tr("原文"), self.tr("词典注音")])
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.verticalHeader().hide()
        self._table.setColumnWidth(0, 136)
        self._table.setAlternatingRowColors(False)
        self._table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(TableWidget.SelectionMode.SingleSelection)
        self._table.cellDoubleClicked.connect(self._on_double_clicked)
        self._table.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self._table, 1)

        self._word_label = SourceLabel(self._word)
        self._word_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._word_label, 1, Qt.AlignmentFlag.AlignBottom)
        self._empty_label = editor_label(self.tr("词典中没有完全匹配的条目"))
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty_label, 1, Qt.AlignmentFlag.AlignTop)
        self.body.addWidget(panel, 1)
        self._preview = RubyPreview(self)
        self.body.addWidget(self._preview)
        self._invalid = editor_label(
            self.tr("这条注音与原文不匹配，无法应用。"), "warning"
        )
        self.body.addWidget(self._invalid)

        self.btn_delete = PushButton(FluentIcon.DELETE, self.tr("删除条目"), self)
        self.btn_delete.setAutoDefault(False)
        self.btn_delete.clicked.connect(self._on_delete)
        self.btn_apply = PrimaryPushButton(self.tr("应用"), self)
        self.btn_apply.setDefault(True)
        self.btn_apply.clicked.connect(self._on_apply)
        btn_cancel = PushButton(self.tr("取消"), self)
        btn_cancel.clicked.connect(self.reject)
        self.add_actions(self.btn_delete, self.btn_apply, btn_cancel)

        self._reload_candidates()
        fit_to_screen(
            self,
            560,
            320 + min(5, len(self._candidates)) * 38 if self._candidates else 246,
        )
        if self._candidates:
            self._table.setFocus()
        else:
            btn_cancel.setFocus()

    def _reload_candidates(self) -> None:
        """列表重载后，如果已无候补，直接在列表位置显示空态。"""
        with QSignalBlocker(self._table):
            self._table.setRowCount(0)
            self._table.setRowCount(len(self._candidates))
            for row, entry in enumerate(self._candidates):
                for col, key in enumerate(("word", "reading")):
                    item = QTableWidgetItem(entry[key])
                    item.setToolTip(Qt.convertFromPlainText(entry[key]))
                    self._table.setItem(row, col, item)
            if self._candidates:
                self._table.setCurrentCell(0, 0)
                self._table.selectRow(0)
        has = bool(self._candidates)
        self._count.setText(self.tr("{n} 条候补").format(n=len(self._candidates)))
        self._hint.setVisible(has)
        self._table.setVisible(has)
        self._word_label.setVisible(not has)
        self._empty_label.setVisible(not has)
        self._selection_changed()

    def _selection_changed(self):
        selected = self._table.selectedIndexes()
        entry = self._row_to_entry(selected[0].row()) if selected else None
        items = _reading_items(entry["word"], entry["reading"]) if entry else []
        self._preview.set_items(items)
        self._invalid.setVisible(bool(entry) and not items)
        self.btn_apply.setEnabled(bool(items))
        self.btn_delete.setEnabled(bool(entry))

    def _row_to_entry(self, row: int) -> Optional[Dict[str, Any]]:
        if 0 <= row < len(self._candidates):
            return self._candidates[row]
        return None

    def _on_double_clicked(self, row: int, _col: int) -> None:
        entry = self._row_to_entry(row)
        if entry is not None and _reading_items(entry["word"], entry["reading"]):
            self._selected_entry = entry
            self.accept()

    def _on_apply(self) -> None:
        rows = sorted(set(idx.row() for idx in self._table.selectedIndexes()))
        if not rows:
            return
        self._on_double_clicked(rows[0], 0)

    def _on_delete(self) -> None:
        """删除所选候补：从本地词典 + 所有网络源缓存移除该 ``(word, reading)``。

        删除后原位刷新列表（本对话框不关闭，便于继续删除 / 应用其他条目）。
        """
        rows = sorted(set(idx.row() for idx in self._table.selectedIndexes()))
        if not rows:
            return
        entry = self._row_to_entry(rows[0])
        if entry is None:
            return
        reading = entry["reading"]
        if not message_question(
            self,
            self.tr("确认删除"),
            self.tr(
                "从本地词典及所有网络源缓存中删除条目「{word}」→「{reading}」？\n"
                "（网络源条目下次更新时会被重新拉回。）"
            ).format(word=entry["word"], reading=reading or self.tr("（空）")),
            default_cancel=True,
        ):
            return

        removed = delete_dict_candidate(entry["word"], reading)
        # 重新查询并刷新（已删除的 reading 不会再出现）
        self._candidates = query_dict_candidates(self._word)
        self._reload_candidates()

        if removed > 0:
            InfoBar.success(
                title=self.tr("已删除"),
                content=self.tr("已删除 {n} 条匹配条目").format(n=removed),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=3000,
                parent=self,
            )
        else:
            InfoBar.warning(
                title=self.tr("未删除"),
                content=self.tr("没有可删除的本地 / 网络缓存条目"),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=3000,
                parent=self,
            )

    def get_selected_entry(self) -> Optional[Dict[str, Any]]:
        return self._selected_entry
