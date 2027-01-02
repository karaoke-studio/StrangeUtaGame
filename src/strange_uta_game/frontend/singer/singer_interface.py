"""演唱者管理界面。

管理演唱者的添加、删除、重命名、颜色设置、顺序调整等。

主要交互：
- 多选（Ctrl/Shift）→ 批量删除 / 启用 / 禁用 / 上移 / 下移 / 置顶 / 置底
- Qt 原生拖放调整顺序
- 顶部常驻搜索框过滤（过滤期间禁用拖放与顺序按钮，避免操作隐藏项）
"""

import json
import logging
from copy import deepcopy

from PyQt6.QtWidgets import (
    QApplication,
    QAbstractButton,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QColorDialog,
    QCompleter,
    QDialog,
    QFormLayout,
    QAbstractItemView,
    QButtonGroup,
    QSizePolicy,
    QStyle,
    QStyleOptionViewItem,
)
from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, QRect, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    EditableComboBox,
    RadioButton,
    LineEdit,
    ListWidget,
    ScrollArea,
    TransparentPushButton,
    TransparentToolButton,
    InfoBar,
    InfoBarPosition,
    FluentIcon as FIF,
)

from typing import Optional, List, Set
from strange_uta_game.frontend.dialog_title_bar import WindowCaptionMixin
from strange_uta_game.frontend.key_names import format_key_for_display
from strange_uta_game.frontend.singer.singer_rows import SingerRowDelegate, paint_colors, set_singer_row, singer_icon
from strange_uta_game.frontend.workbench import (
    EditorDialog, editor_card, editor_label, separator, workbench_style,
)

from strange_uta_game.frontend.ui_motion import (
    ActionButton as PushButton,
    PrimaryActionButton as PrimaryPushButton,
)

# 分组过滤哨兵：表示「只显示无分组演唱者」，与「全部」("") 区分
_FILTER_NO_GROUP = "\x00nogroup"

# 目标下拉里「新建「和声」演唱者」的哨兵（不与 Singer.id 冲突）
_CHORUS_NEW_TARGET = "\x00new_chorus"

# 演唱者预设导入时是否用第一位导入的演唱者替换默认「未命名」占位演唱者。
# 用户可在「从软件预设加载演唱者」弹窗里切换，并用本设置记忆上次选择；
# 读取处 fallback True（见 _on_load_preset），app_settings 的 import 段同名项需一起改。
_PRESET_REPLACE_PLACEHOLDER_KEY = "import.singer_preset_replace_placeholder"

from strange_uta_game.backend.domain import Project, Singer
from strange_uta_game.backend.application import SingerService
from strange_uta_game.backend.application.chorus_detection import (
    DEFAULT_CHORUS_BEGIN_CHARS,
    DEFAULT_CHORUS_END_CHARS,
    DEFAULT_CHORUS_SINGER_NAME,
    apply_chorus_singer,
    detect_project_chorus_spans,
    normalize_chorus_symbols,
    pick_chorus_singer,
)
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.backend.domain.entities import _compute_complement_color
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.fluent_widgets import dialog_button_row, message_question
from strange_uta_game.frontend.window_sizing import fit_to_screen


def build_singer_names_field(project: Optional[Project]) -> str:
    """将项目中的全部演唱者名称序列化为紧凑 JSON 数组。"""
    names = [singer.name for singer in project.singers] if project else []
    return json.dumps(names, ensure_ascii=False, separators=(",", ":"))


class _ColorSwatch(QAbstractButton):
    """Color swatch with visible keyboard focus and a separate selection ring."""

    def __init__(self, color: str, *, active: bool = False):
        super().__init__()
        self._color = color
        self._active = active
        self.setFixedSize(36, 36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(color)
        self.setToolTip(self.tr("点击设置颜色\n{color}").format(color=color))
        theme.changed.connect(self.update)

    def set_color(self, color: str):
        self._color = color
        self.setAccessibleName(color)
        self.setToolTip(self.tr("点击设置颜色\n{color}").format(color=color))
        self.update()

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as painter:
            paint_colors(painter, self.rect().adjusted(3, 3, -3, -3), [self._color])
            if self._active or self.hasFocus() or self.underMouse():
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(theme.ui_accent, 2 if self._active else 1))
                painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)


class SingerEditDialog(EditorDialog):
    """演唱者编辑对话框，支持单色与分色（最多5色）模式"""

    MAX_COLORS = 5

    # 演唱者名会被原样嵌入各种列分隔/标签序列：行详情「演唱者」列以逗号
    # 分隔；全文本/Nicokara 以【名】作切换标签。名称含这些字符会破坏序列
    # （如字符的 singer_id 被静默清空）。上游评审：不做硬拒绝，统一自动
    # 清洗为全角形近字（老用户加载旧工程时同样自动修复）。
    _INVALID_NAME_CHARS = set(",{}|[]>【】")
    _NAME_CHAR_REPAIR = str.maketrans({
        ",": "，", "{": "｛", "}": "｝", "|": "｜", ">": "＞",
        "[": "［", "]": "］", "【": "〖", "】": "〗",
    })

    @classmethod
    def sanitize_singer_name(cls, name: str) -> str:
        """把会破坏列分隔/【名】标签序列的字符替换为全角形近字。"""
        return name.translate(cls._NAME_CHAR_REPAIR)

    def __init__(
        self,
        singer: Singer = None,
        existing_groups: List[str] = None,
        existing_singers: List[Singer] = None,
        parent=None,
    ):
        super().__init__(parent, self.tr("编辑演唱者") if singer else self.tr("添加演唱者"))
        self._singer = singer
        self._color = singer.color if singer else Singer.color
        self._color_mode = singer.color_mode if singer else "solid"
        self._split_colors: List[str] = list(singer.split_colors) if singer else []
        self._existing_groups = existing_groups or []
        # 项目全部演唱者（用于提取已用颜色）
        self._all_singers: List[Singer] = list(existing_singers or [])
        # 可用于"加载颜色"的演唱者列表（排除自身）
        self._existing_singers: List[Singer] = [
            s for s in self._all_singers
            if not singer or s.id != singer.id
        ]
        # 分色模式下当前激活的颜色槽位（用于右侧已用颜色面板的赋值目标）
        self._active_split_idx = 0

        self._init_ui()

    def _init_ui(self):
        fields = QHBoxLayout()
        fields.setSpacing(16)
        name = QVBoxLayout()
        name.setSpacing(6)
        name.addWidget(editor_label(self.tr("显示名称")))
        self.line_name = LineEdit()
        self.line_name.setAccessibleName(self.tr("显示名称"))
        self.line_name.setPlaceholderText(self.tr("输入演唱者名称（留空自动编号）..."))
        if self._singer:
            self.line_name.setText(self._singer.name)
        name.addWidget(self.line_name)
        fields.addLayout(name, 3)
        group = QVBoxLayout()
        group.setSpacing(6)
        group.addWidget(editor_label(self.tr("分组")))
        self.combo_group = EditableComboBox(self)
        self.combo_group.setAccessibleName(self.tr("分组"))
        self.combo_group.setPlaceholderText(self.tr("留空为默认分组"))
        self.combo_group.setClearButtonEnabled(True)
        self.combo_group.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        for g in self._existing_groups:
            self.combo_group.addItem(g)
        if self._existing_groups:
            completer = QCompleter(self._existing_groups, self.combo_group)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            self.combo_group.setCompleter(completer)
        self.combo_group.setText(self._singer.group if self._singer else "")
        group.addWidget(self.combo_group)
        fields.addLayout(group, 2)
        self.body.addLayout(fields)

        columns = QHBoxLayout()
        columns.setSpacing(14)
        card, layout = editor_card()
        modes = QHBoxLayout()
        modes.setSpacing(15)
        self._rb_solid = RadioButton(self.tr("单色"))
        self._rb_split = RadioButton(self.tr("分色（最多5色）"))
        mode_grp = QButtonGroup(self)
        mode_grp.addButton(self._rb_solid, 0)
        mode_grp.addButton(self._rb_split, 1)
        (self._rb_split if self._color_mode == "split" else self._rb_solid).setChecked(True)
        self._rb_solid.toggled.connect(self._on_mode_changed)
        modes.addWidget(self._rb_solid)
        modes.addWidget(self._rb_split)
        modes.addStretch()
        layout.addLayout(modes)
        layout.addWidget(separator())

        self._solid_panel = QWidget()
        solid = QHBoxLayout(self._solid_panel)
        solid.setContentsMargins(0, 0, 0, 0)
        self._lbl_solid_preview = _ColorSwatch(self._color)
        self._lbl_solid_preview.setFixedWidth(60)
        self._lbl_solid_preview.clicked.connect(self._on_pick_solid)
        self._solid_code = editor_label("", "heading", 11, True)
        self._solid_code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pick = PushButton(self.tr("选择颜色..."))
        pick.setIcon(FIF.BRUSH)
        pick.clicked.connect(self._on_pick_solid)
        solid.addWidget(self._lbl_solid_preview)
        solid.addWidget(self._solid_code, 1)
        solid.addWidget(pick)
        layout.addWidget(self._solid_panel)

        self._split_panel = QWidget()
        split = QVBoxLayout(self._split_panel)
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(8)
        self._split_rows_layout = QVBoxLayout()
        self._split_rows_layout.setSpacing(5)
        split.addLayout(self._split_rows_layout)
        self._btn_add_split = PushButton(self.tr("添加颜色"))
        self._btn_add_split.setIcon(FIF.ADD)
        self._btn_add_split.clicked.connect(self._on_add_split_color)
        split.addWidget(self._btn_add_split)
        layout.addWidget(self._split_panel)
        layout.addStretch()
        if self._existing_singers:
            self._btn_load_color = TransparentPushButton(self.tr("从已有演唱者加载颜色…"))
            self._btn_load_color.setIcon(FIF.PALETTE)
            self._btn_load_color.clicked.connect(self._on_load_from_singer)
            layout.addWidget(self._btn_load_color)
        columns.addWidget(card, 1)
        self._used_colors_panel = self._build_used_colors_panel()
        columns.addWidget(self._used_colors_panel)
        self.body.addLayout(columns, 1)

        self.chk_default = CheckBox(self.tr("设为默认演唱者"))
        if self._singer and self._singer.is_default:
            self.chk_default.setChecked(True)
            self.chk_default.setEnabled(False)
            self.chk_default.setToolTip(self.tr("该演唱者已是默认演唱者"))
        ok = PrimaryPushButton(self.tr("确定"))
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        cancel = PushButton(self.tr("取消"))
        cancel.clicked.connect(self.reject)
        self.add_actions(self.chk_default, ok, cancel)
        self._rebuild_split_rows()
        self._update_panel_visibility()
        self.line_name.setFocus()

    def _update_panel_visibility(self):
        is_split = self._rb_split.isChecked()
        self._solid_panel.setVisible(not is_split)
        self._split_panel.setVisible(is_split)
        self._refresh_solid_swatch()
        self._refresh_split_preview()
        self.body.invalidate()
        fit_to_screen(self, max(self.width(), 654), self.sizeHint().height())

    def _on_mode_changed(self):
        self._color_mode = "split" if self._rb_split.isChecked() else "solid"
        if self._color_mode == "split" and not self._split_colors:
            # 切换到分色时自动补一个对比色
            self._split_colors = [_compute_complement_color(self._color)]
            self._rebuild_split_rows()
        self._update_panel_visibility()

    # ── 单色面板 ──────────────────────────────────────────────────────────

    def _refresh_solid_swatch(self):
        self._lbl_solid_preview.set_color(self._color)
        self._solid_code.setText(self._color.upper())
        self._refresh_split_preview()

    def _on_pick_solid(self):
        color = QColorDialog.getColor(QColor(self._color), self, self.tr("选择演唱者颜色"))
        if color.isValid():
            self._color = color.name()
            self._refresh_solid_swatch()

    # ── 分色面板 ──────────────────────────────────────────────────────────

    def _all_split_colors(self) -> List[str]:
        return [self._color] + self._split_colors

    def _rebuild_split_rows(self):
        while self._split_rows_layout.count():
            item = self._split_rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        all_colors = self._all_split_colors()
        n = len(all_colors)
        for i, color in enumerate(all_colors):
            active = (i == self._active_split_idx)
            self._split_rows_layout.addWidget(self._make_split_row(i, color, n, active))

        self._btn_add_split.setEnabled(n < self.MAX_COLORS)
        self._refresh_split_preview()

    def _set_active_split_idx(self, idx: int):
        if self._active_split_idx != idx:
            self._active_split_idx = idx
            self._rebuild_split_rows()

    def _make_split_row(self, idx: int, color: str, total: int, active: bool = False) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        swatch = _ColorSwatch(color, active=active)
        swatch.setFixedWidth(60)
        swatch.setToolTip(self.tr("点击选中此颜色位，然后从右侧面板选择颜色"))
        swatch.clicked.connect(lambda: self._set_active_split_idx(idx))
        layout.addWidget(swatch)
        code = editor_label(color.upper(), "heading" if active else "caption", 10, active)
        code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(code, 1)
        pick = PushButton(self.tr("颜色 {n}").format(n=idx + 1))
        pick.setIcon(FIF.BRUSH)
        pick.clicked.connect(lambda: self._on_pick_split_color(idx))
        layout.addWidget(pick)
        if total > 2:
            remove = TransparentToolButton(FIF.DELETE, row)
            remove.setToolTip(self.tr("删除颜色 {n}").format(n=idx + 1))
            remove.setAccessibleName(remove.toolTip())
            remove.clicked.connect(lambda: self._on_remove_split_color(idx))
            layout.addWidget(remove)
        return row

    def _on_pick_split_color(self, idx: int):
        self._set_active_split_idx(idx)
        all_colors = self._all_split_colors()
        current = all_colors[idx] if idx < len(all_colors) else self._color
        color = QColorDialog.getColor(QColor(current), self, self.tr("选择颜色 {n}").format(n=idx + 1))
        if not color.isValid():
            return
        if idx == 0:
            self._color = color.name()
        else:
            self._split_colors[idx - 1] = color.name()
        self._rebuild_split_rows()

    def _on_remove_split_color(self, idx: int):
        if idx == 0:
            if self._split_colors:
                self._color = self._split_colors.pop(0)
        else:
            del self._split_colors[idx - 1]
        # 确保激活索引不越界
        total = len(self._all_split_colors())
        if self._active_split_idx >= total:
            self._active_split_idx = max(0, total - 1)
        self._rebuild_split_rows()

    def _on_add_split_color(self):
        if len(self._all_split_colors()) >= self.MAX_COLORS:
            return
        new_color = _compute_complement_color(self._all_split_colors()[-1])
        self._split_colors.append(new_color)
        self._active_split_idx = len(self._split_colors)
        self._rebuild_split_rows()

    def _refresh_split_preview(self):
        colors = self._all_split_colors() if self._rb_split.isChecked() else [self._color]
        self._lbl_split_preview.set_colors(colors)

    def _on_load_from_singer(self):
        """弹出菜单，从已有演唱者中选择颜色配置复制过来"""
        from PyQt6.QtWidgets import QMenu

        menu = QMenu(self)
        for s in self._existing_singers:
            icon = singer_icon(s.get_all_colors())
            label = s.name
            if s.group:
                label += f"  [{s.group}]"
            action = menu.addAction(icon, label)
            action.setData(s)

        chosen = menu.exec(self._btn_load_color.mapToGlobal(
            self._btn_load_color.rect().bottomLeft()
        ))
        if not chosen:
            return

        src: Singer = chosen.data()
        # 以实际存储的颜色列表为准，而不是只看 src.color_mode：
        # 历史工程/外部导入可能出现 color_mode 仍为 solid、但 split_colors
        # 已有内容的组合。此时若照搬 color_mode，界面会显示单色且只带入
        # 主色，正是「多色演唱者加载后只剩第一个颜色」的原因。
        self._color = src.color
        self._split_colors = list(src.split_colors or [])
        self._color_mode = "split" if self._split_colors else "solid"
        # 颜色列表整体替换，激活槽位重新指到主色，避免残留旧索引越界失效
        self._active_split_idx = 0

        # 同步 UI
        if self._color_mode == "split":
            self._rb_split.setChecked(True)
        else:
            self._rb_solid.setChecked(True)
        self._refresh_solid_swatch()
        self._rebuild_split_rows()
        self._update_panel_visibility()

    # ── 项目已用颜色面板 ──────────────────────────────────────────────────

    def _get_project_used_colors(self) -> List[str]:
        """从项目全部演唱者中提取所有不重复的颜色（拆分多色为单色，按 RGB 去重）"""
        seen: Set[str] = set()
        colors: List[str] = []
        for s in self._all_singers:
            for c in s.get_all_colors():
                key = c.upper()
                if key not in seen:
                    seen.add(key)
                    colors.append(c)
        return colors

    def _build_used_colors_panel(self) -> QWidget:
        from PyQt6.QtWidgets import QGridLayout

        panel, layout = editor_card(14, 8)
        panel.setMinimumWidth(210)
        layout.addWidget(editor_label(self.tr("颜色预览"), "heading", 10, True))
        self._lbl_split_preview = _SingerSwatch(panel)
        self._lbl_split_preview.setFixedHeight(66)
        layout.addWidget(self._lbl_split_preview)
        layout.addSpacing(4)
        layout.addWidget(editor_label(self.tr("项目已用颜色"), "heading", 10, True))
        colors = self._get_project_used_colors()
        scroll = ScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        scroll.setMinimumHeight(82 if len(colors) > 4 else 42)
        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setContentsMargins(0, 0, 8, 0)
        grid.setSpacing(4)
        for i, color in enumerate(colors):
            swatch = _ColorSwatch(color)
            swatch.clicked.connect(lambda checked, c=color: self._on_used_color_clicked(c))
            grid.addWidget(swatch, i // 4, i % 4, Qt.AlignmentFlag.AlignCenter)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        if not colors:
            grid.addWidget(editor_label(self.tr("暂无已用颜色"), size=9), 0, 0, 1, 4)
        grid.setRowStretch(grid.rowCount(), 1)
        scroll.setWidget(grid_widget)
        scroll.viewport().setAutoFillBackground(False)
        grid_widget.setAutoFillBackground(False)
        layout.addWidget(scroll, 1)
        return panel

    def _on_used_color_clicked(self, color: str):
        """点击已用颜色块：单色模式设置主颜色，分色模式设置当前激活槽位"""
        if self._color_mode == "split":
            idx = self._active_split_idx
            if idx == 0:
                self._color = color
            else:
                if idx - 1 < len(self._split_colors):
                    self._split_colors[idx - 1] = color
            self._rebuild_split_rows()
        else:
            self._color = color
            self._refresh_solid_swatch()

    # ── 安全关闭 ──────────────────────────────────────────────────────────

    def accept(self):
        # 名称含分隔/标签字符时自动清洗为全角形近字（上游评审：不硬拒绝，
        # 避免老用户已有的演唱者名失效）
        name = self.line_name.text().strip()
        fixed = self.sanitize_singer_name(name)
        if fixed != name:
            self.line_name.setText(fixed)
            InfoBar.warning(
                title=self.tr("演唱者名称已自动修正"),
                content=self.tr("名称中会破坏歌词标注/导出序列的字符已替换为全角：{name}").format(
                    name=fixed
                ),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=5000,
                parent=self,
            )
        super().accept()

    def done(self, result):
        combo = getattr(self, "combo_group", None)
        if combo is not None:
            menu = getattr(combo, "_completerMenu", None)
            if menu is not None:
                menu.close()
            combo.setCompleter(None)
        super().done(result)

    # ── 数据获取 ──────────────────────────────────────────────────────────

    def get_data(self) -> dict:
        return {
            "name": self.line_name.text().strip(),
            "color": self._color,
            "color_mode": self._color_mode,
            "split_colors": list(self._split_colors),
            "is_default": self.chk_default.isChecked(),
            "group": self.combo_group.text().strip(),
        }


class BatchGroupDialog(EditorDialog):
    """批量设置演唱者分组的对话框"""

    def __init__(self, existing_groups: List[str], parent=None):
        super().__init__(parent, self.tr("批量设置分组"))
        self.setMinimumWidth(410)
        card, layout = editor_card()
        self.body.addWidget(card)
        layout.addWidget(editor_label(self.tr("选择或输入分组名称"), "heading", 10, True))
        self.combo = EditableComboBox(self)
        self.combo.setPlaceholderText(self.tr("留空则清除分组"))
        self.combo.setClearButtonEnabled(True)
        for g in existing_groups:
            self.combo.addItem(g)
        if existing_groups:
            _completer = QCompleter(existing_groups, self.combo)
            _completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            self.combo.setCompleter(_completer)
        layout.addWidget(self.combo)

        button_row, ok_button, cancel_button = dialog_button_row(
            self, ok_text=self.tr("确定"), cancel_text=self.tr("取消")
        )
        for button in (ok_button, cancel_button):
            button.setMinimumWidth(max(88, button.sizeHint().width()))
        self.body.addLayout(button_row)

    def done(self, result):
        combo = getattr(self, "combo", None)
        if combo is not None:
            menu = getattr(combo, "_completerMenu", None)
            if menu is not None:
                menu.close()
            combo.setCompleter(None)
        super().done(result)

    def get_group(self) -> str:
        return self.combo.text().strip()


class TransferTargetDialog(EditorDialog):
    """批量删除时选择转移目标的对话框"""

    def __init__(
        self,
        candidates: List[Singer],
        default_id: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent, self.tr("选择转移目标"))
        self.setMinimumWidth(430)
        self._candidates = candidates
        card, layout = editor_card()
        self.body.addWidget(card)
        hint = editor_label(self.tr("被删除演唱者的歌词将转移到以下演唱者："))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.combo = ComboBox(self)
        self.combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.combo.setIconSize(QSize(28, 16))
        for s in candidates:
            label = s.name + (self.tr("（默认）") if s.is_default else "")
            self.combo.addItem(label, icon=singer_icon(s.get_all_colors()), userData=s.id)
        self.combo.currentIndexChanged.connect(self._sync_icon)
        self._sync_icon()
        if default_id:
            idx = self.combo.findData(default_id)
            if idx >= 0:
                self.combo.setCurrentIndex(idx)
        layout.addWidget(self.combo)

        button_row, ok_button, cancel_button = dialog_button_row(
            self, ok_text=self.tr("确定"), cancel_text=self.tr("取消")
        )
        for button in (ok_button, cancel_button):
            button.setMinimumWidth(max(88, button.sizeHint().width()))
        self.body.addLayout(button_row)

    def _sync_icon(self):
        self.combo.setIcon(self.combo.itemIcon(self.combo.currentIndex()))

    def get_target_id(self) -> Optional[str]:
        return self.combo.currentData()


class ChorusSymbolsDialog(EditorDialog):
    """「按符号自动识别和声」的识别符号设置弹窗。

    与「设置 → 打轴 → 和声识别」写同一组设置键，这里只是就近入口。
    """

    def __init__(self, begin_chars: str, end_chars: str, parent=None):
        super().__init__(parent, self.tr("识别符号"))
        self.setMinimumWidth(470)
        card, layout = editor_card()
        self.body.addWidget(card)
        hint = editor_label(
            self.tr(
                "成对符号可填多个字符，任意一个都算数；默认同时识别全角与半角圆括号。"
            )
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)
        self.begin_edit = LineEdit(self)
        self.begin_edit.setText(begin_chars)
        self.begin_edit.setMaxLength(16)
        self.end_edit = LineEdit(self)
        self.end_edit.setText(end_chars)
        self.end_edit.setMaxLength(16)
        form.addRow(self.tr("识别起始符号"), self.begin_edit)
        form.addRow(self.tr("识别结束符号"), self.end_edit)
        layout.addLayout(form)

        button_row, ok_button, cancel_button = dialog_button_row(
            self, ok_text=self.tr("确定"), cancel_text=self.tr("取消")
        )
        for button in (ok_button, cancel_button):
            button.setMinimumWidth(max(88, button.sizeHint().width()))
        self.body.addLayout(button_row)
        self._ok_button = ok_button
        self._cancel_button = cancel_button
        for edit in (self.begin_edit, self.end_edit):
            edit.textChanged.connect(self._sync_ok_enabled)
        self._sync_ok_enabled()

    def _sync_ok_enabled(self) -> None:
        self._ok_button.setEnabled(
            bool(self.begin_edit.text().strip()) and bool(self.end_edit.text().strip())
        )

    def symbols(self) -> tuple[str, str]:
        return (
            normalize_chorus_symbols(self.begin_edit.text()),
            normalize_chorus_symbols(self.end_edit.text()),
        )


class _CheckableRowListWidget(ListWidget):
    """复选列表：点击复选框以外的行区域时也切换勾选状态。"""

    def _check_indicator_rect(self, item: QListWidgetItem) -> QRect:
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = self.visualItemRect(item)
        option.features |= QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        option.checkState = item.checkState()
        return self.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator,
            option,
            self,
        )

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event and event.button() == Qt.MouseButton.LeftButton:
            position = event.position().toPoint()
            item = self.itemAt(position)
            if (
                item is not None
                and item.flags() & Qt.ItemFlag.ItemIsEnabled
                and item.flags() & Qt.ItemFlag.ItemIsUserCheckable
                and not self._check_indicator_rect(item).contains(position)
            ):
                next_state = (
                    Qt.CheckState.Unchecked
                    if item.checkState() == Qt.CheckState.Checked
                    else Qt.CheckState.Checked
                )
                item.setCheckState(next_state)
                event.accept()
                return
        super().mouseReleaseEvent(event)


class SingerPresetLoadDialog(EditorDialog):
    """从软件预设加载演唱者的多选对话框（用 CheckState 驱动选中，避免 MultiSelection UI 刷新 BUG）"""

    def __init__(
        self,
        presets: list,
        existing_names: set,
        app_settings=None,
        parent=None,
        *,
        replace_placeholder: bool = True,
        has_placeholder: bool = False,
    ):
        super().__init__(parent, self.tr("从软件预设加载演唱者"))
        fit_to_screen(self, 700, 530)

        self._presets = presets
        self._existing_names = existing_names
        self._app_settings = app_settings
        self._has_placeholder = bool(has_placeholder)
        self._replace_placeholder = bool(replace_placeholder)

        self._init_ui()
        self._populate_list()

        self.list_widget.itemChanged.connect(self._update_stats)

    def _init_ui(self):
        card, layout = editor_card(14)
        self.body.addWidget(card, 1)
        filter_layout = QHBoxLayout()
        self.line_filter = LineEdit()
        self.line_filter.setClearButtonEnabled(True)
        self.line_filter.setPlaceholderText(self.tr("输入名称搜索..."))
        self.line_filter.textChanged.connect(self._apply_filter)
        filter_layout.addWidget(self.line_filter, 1)
        self.combo_group = ComboBox(self)
        self.combo_group.setFixedWidth(148)
        self.combo_group.setAccessibleName(self.tr("分组"))
        self.combo_group.currentIndexChanged.connect(self._apply_filter)
        filter_layout.addWidget(self.combo_group)

        layout.addLayout(filter_layout)

        # 演唱者列表（NoSelection，选中状态完全由 CheckState 驱动）
        self.list_widget = _CheckableRowListWidget()
        self.list_widget.setIconSize(QSize(40, 24))
        self.list_widget.setMinimumHeight(158)
        self.list_widget.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        layout.addWidget(self.list_widget)

        layout.addWidget(separator())
        select_layout = QHBoxLayout()
        btn_select_all = TransparentPushButton(self.tr("全选"), self)
        btn_select_all.clicked.connect(self._on_select_all)
        select_layout.addWidget(btn_select_all)
        btn_deselect_all = TransparentPushButton(self.tr("全不选"), self)
        btn_deselect_all.clicked.connect(self._on_deselect_all)
        select_layout.addWidget(btn_deselect_all)
        self.lbl_stats = editor_label("", size=9)
        self.lbl_stats.setWordWrap(True)
        select_layout.addWidget(self.lbl_stats, 1)
        self.btn_delete_selected = TransparentPushButton(self.tr("删除选中预设"), self)
        self.btn_delete_selected.setIcon(FIF.DELETE)
        self.btn_delete_selected.clicked.connect(self._on_delete_selected)
        select_layout.addWidget(self.btn_delete_selected)
        layout.addLayout(select_layout)

        # 是否替换默认「未命名」占位演唱者：勾选后，导入的第一位演唱者会接管
        # 项目里默认占位演唱者的位置（其歌词一并转移）。没有可替换的占位演唱者
        # 时禁用，但仍按记忆的设置显示勾选状态。
        self.chk_replace_placeholder = CheckBox(self.tr("替换默认「未命名」"), self)
        self.chk_replace_placeholder.setChecked(self._replace_placeholder)
        self.chk_replace_placeholder.setEnabled(self._has_placeholder)
        # 小屏 / 高缩放下 fit_to_screen 会把弹窗裁窄，QHBoxLayout 会持续压缩
        # 按钮行里唯一可压缩的这个 CheckBox，直到文字被截断且无省略号。用
        # sizeHint 锁住最小宽度（WORKFLOW「多语言下的 UI 大小」），这样窄窗口
        # 下是整窗放不下、而不是标签被切一半。
        self.chk_replace_placeholder.setMinimumWidth(
            self.chk_replace_placeholder.sizeHint().width()
        )
        self.chk_replace_placeholder.setToolTip(
            self.tr(
                "导入时用第一位演唱者替换项目里默认的「未命名」占位演唱者，"
                "该占位演唱者名下的歌词会一并转移。"
            )
            if self._has_placeholder
            else self.tr(
                "当前项目没有可替换的默认「未命名」演唱者"
                "（仅当项目里只有这一位时才替换）。"
            )
        )
        self.btn_load = PrimaryPushButton(self.tr("加载选中"), self)
        self.btn_load.setIcon(FIF.DOWNLOAD)
        self.btn_load.clicked.connect(self._on_accept)
        btn_cancel = PushButton(self.tr("取消"), self)
        btn_cancel.clicked.connect(self.reject)
        self.add_actions(self.chk_replace_placeholder, self.btn_load, btn_cancel)

    def _populate_list(self):
        """填充列表"""
        # 同步更新分组过滤下拉
        self.combo_group.blockSignals(True)
        saved_group = self.combo_group.currentData()
        self.combo_group.clear()
        self.combo_group.addItem(self.tr("全部分组"), userData="")
        groups = sorted(set(p.get("group", "") for p in self._presets if p.get("group", "")))
        has_no_group = any(not p.get("group", "") for p in self._presets)
        if has_no_group:
            self.combo_group.addItem(self.tr("（无分组）"), userData=_FILTER_NO_GROUP)
        for g in groups:
            self.combo_group.addItem(g, userData=g)
        idx = self.combo_group.findData(saved_group)
        self.combo_group.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_group.blockSignals(False)

        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for preset in self._presets:
            name = preset.get("name", "")
            if not name:
                continue

            is_existing = name in self._existing_names
            color = preset.get("color", Singer.color)
            split_colors = preset.get("split_colors", [])
            group = preset.get("group", "")

            # 预设有旧模式（solid）却仍有分色数据；有分色就按分色预览，
            # 与「从已有演唱者加载颜色」的修复口径保持一致。
            all_colors = ([color] + list(split_colors)) if split_colors else [color]

            item = QListWidgetItem()
            display_name = f"{name} [{group}]" if group else name
            item.setText(self.tr("{name}  (已存在)").format(name=display_name) if is_existing else display_name)

            item.setIcon(singer_icon(all_colors, 40, 24))
            item.setSizeHint(QSize(140, 44))
            item.setToolTip(Qt.convertFromPlainText(item.text() + "\n" + " / ".join(all_colors)))

            if is_existing:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setCheckState(Qt.CheckState.Unchecked)
            else:
                # 打开后默认全不选，上次commit提交漏拆分，使用注释提示。
                item.setCheckState(Qt.CheckState.Unchecked)

            item.setData(Qt.ItemDataRole.UserRole, preset)
            item.setData(Qt.ItemDataRole.UserRole + 1, is_existing)

            self.list_widget.addItem(item)

        self.list_widget.blockSignals(False)
        self._apply_filter()

    def _apply_filter(self):
        """过滤列表（名称 + 分组），只控制显示/隐藏，不影响勾选状态"""
        filter_text = self.line_filter.text().strip().lower()
        group_filter = self.combo_group.currentData() or ""
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            preset = item.data(Qt.ItemDataRole.UserRole)
            name = preset.get("name", "").lower()
            group = preset.get("group", "")
            name_match = not filter_text or filter_text in name
            if group_filter == _FILTER_NO_GROUP:
                group_match = not group
            elif group_filter:
                group_match = group == group_filter
            else:
                group_match = True
            item.setHidden(not (name_match and group_match))
        self._update_stats()

    def _on_select_all(self):
        """全选可见且未存在的项"""
        self.list_widget.blockSignals(True)
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if not item.isHidden() and not item.data(Qt.ItemDataRole.UserRole + 1):
                item.setCheckState(Qt.CheckState.Checked)
        self.list_widget.blockSignals(False)
        self._update_stats()

    def _on_deselect_all(self):
        """取消勾选所有可见项"""
        self.list_widget.blockSignals(True)
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if not item.isHidden() and not item.data(Qt.ItemDataRole.UserRole + 1):
                item.setCheckState(Qt.CheckState.Unchecked)
        self.list_widget.blockSignals(False)
        self._update_stats()

    # 旧名称兼容（不需要对外暴露，但防止万一有其他地方连接）
    def _on_filter_changed(self, text: str = ""):
        self._apply_filter()

    def _update_stats(self):
        """更新统计信息（总勾选数/总数）"""
        checked = hidden = 0
        total = self.list_widget.count()
        for i in range(total):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                checked += 1
                hidden += int(item.isHidden())
        text = self.tr("已选 {checked}/{total}").format(checked=checked, total=total)
        if hidden:
            text += self.tr("（含 {n} 位隐藏项）").format(n=hidden)
        self.lbl_stats.setText(text)
        self.btn_delete_selected.setEnabled(checked > 0)
        self.btn_load.setEnabled(checked > 0)

    def _on_delete_selected(self):
        """删除选中的演唱者预设"""
        # 获取选中的预设
        selected_presets = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                preset = item.data(Qt.ItemDataRole.UserRole)
                if preset:
                    selected_presets.append(preset)
        
        if not selected_presets:
            InfoBar.warning(title=self.tr("未选择"), content=self.tr("请至少选择一位演唱者"),
                            parent=self, duration=2000)
            return

        # 二次确认
        names = "、".join(p.get("name", "") for p in selected_presets[:5])
        if len(selected_presets) > 5:
            names += self.tr(" 等 {n} 位").format(n=len(selected_presets))

        if not message_question(
            self,
            self.tr("确认删除"),
            self.tr("确定要从预设中删除以下演唱者吗？\n\n{names}\n\n删除后将无法恢复。").format(names=names),
            yes_text=self.tr("删除"),
            no_text=self.tr("取消"),
            default_cancel=True,
        ):
            return

        # 从预设中删除选中的演唱者
        if not self._app_settings:
            InfoBar.error(title=self.tr("错误"), content=self.tr("无法访问设置"),
                          parent=self, duration=3000)
            return
        
        try:
            # 获取当前预设
            current_presets = self._app_settings.load_singer_presets()
            
            # 按 (name, group) 精确匹配删除，避免误删同名不同分组的预设
            keys_to_delete = {(p.get("name", ""), p.get("group", "")) for p in selected_presets}
            updated_presets = [
                p for p in current_presets
                if (p.get("name", ""), p.get("group", "")) not in keys_to_delete
            ]
            
            # 保存更新后的预设
            self._app_settings.save_singer_presets(updated_presets)
            
            # 更新本地预设列表
            self._presets = updated_presets
            
            # 重新填充列表
            self._populate_list()
            
            InfoBar.success(title=self.tr("删除成功"),
                            content=self.tr("已删除 {n} 位演唱者预设").format(n=len(selected_presets)),
                            parent=self, duration=2000)
        except Exception as e:
            InfoBar.error(title=self.tr("删除失败"),
                          content=self.tr("保存预设时出错: {err}").format(err=e),
                          parent=self, duration=3000)

    def _on_accept(self):
        """确认选择"""
        has_checked = any(
            self.list_widget.item(i).checkState() == Qt.CheckState.Checked
            for i in range(self.list_widget.count())
        )
        if not has_checked:
            InfoBar.warning(title=self.tr("未选择"), content=self.tr("请至少选择一位演唱者"),
                            parent=self, duration=2000)
            return
        self.accept()

    def should_replace_placeholder(self) -> bool:
        """是否用导入的第一位演唱者替换默认「未命名」占位演唱者。"""
        return bool(self.chk_replace_placeholder.isChecked())

    def get_selected_presets(self) -> list:
        """获取勾选的预设列表"""
        result = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                preset = item.data(Qt.ItemDataRole.UserRole)
                if preset:
                    result.append(preset)
        return result


class _SingerSwatch(QWidget):
    """A resizable preview keeping the original split colors at any DPI."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(120, 72)
        self._colors = ()
        self._samples = ()
        theme.changed.connect(self.update)

    def set_colors(self, colors):
        self._samples = ()
        self._colors = tuple(colors)
        self.setToolTip(" / ".join(self._colors))
        self.update()

    def set_samples(self, singers):
        self._samples = [s.get_all_colors() for s in singers[:8]]
        self.setToolTip(Qt.convertFromPlainText("\n".join(
            f"{s.name}  {' / '.join(s.get_all_colors())}" for s in singers
        )))
        self.update()

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as painter:
            count = len(self._samples)
            if not count:
                paint_colors(painter, self.rect(), self._colors, 8)
                return
            for i, colors in enumerate(self._samples):
                left = i * (self.width() + 4) // count
                right = (i + 1) * (self.width() + 4) // count - 4
                paint_colors(painter, QRect(left, 0, right - left, self.height()), colors)


class SingerColorPreviewPanel(QWidget):
    """Selected singer and palette, kept separate from the list's selection tint."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._swatch = _SingerSwatch(self)
        self._swatch.setFixedHeight(78)
        self._swatch.setAccessibleName(self.tr("颜色预览"))
        layout.addWidget(self._swatch)
        self._name_label = editor_label("", "heading", 11, True)
        self._name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._detail = editor_label("", size=9)
        self._detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(self._name_label)
        layout.addWidget(self._detail)
        self._clear()

    def _display(self, name, colors, detail):
        self._swatch.set_colors(colors)
        for label, text in ((self._name_label, name), (self._detail, detail)):
            label.setAccessibleName(text)
            label.setToolTip(Qt.convertFromPlainText(text))
        self._fit_text()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit_text()

    def _fit_text(self):
        for label in (self._name_label, self._detail):
            label.setText(label.fontMetrics().elidedText(
                label.accessibleName(), Qt.TextElideMode.ElideRight, self.width()
            ))

    def set_preview(self, name: str, colors: list):
        self._display(name, colors, "  ·  ".join(c.upper() for c in colors))

    def set_multiple(self, count: int, singers=()):
        self._display(self.tr("已选中 {n} 位").format(n=count), (),
                      "、".join(s.name for s in singers))
        self._swatch.set_samples(singers)

    def _clear(self):
        self._display(self.tr("未选中"), (), self.tr("选择演唱者以预览颜色"))


class SingerManagerInterface(QWidget):
    """演唱者管理界面"""

    singers_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)

        self._project: Optional[Project] = None
        self._singer_service: Optional[SingerService] = None
        # 当前搜索关键词（用于禁用顺序按钮）
        self._filter_text: str = ""
        # 当前分组过滤
        self._group_filter: str = ""
        # 持久选中状态：跨搜索/刷新保留，以 singer.id 为键
        self._selected_ids: Set[str] = set()
        # 分组下拉触发的列表刷新延迟标记（防抖：连续快速切换只刷新一次）
        self._list_refresh_pending = False
        # 「按符号自动识别和声」目标下拉的当前选择（singer.id 或新建哨兵）；
        # 切语言重建 / 列表刷新时据此回填，None 表示按关键词自动挑选。
        self._auto_chorus_target_id: Optional[str] = None

        self._init_ui()
        self._apply_theme()
        theme.changed.connect(self._apply_theme)

    def changeEvent(self, event):
        """切语言时整张演唱者管理页拆掉重建。
        _selected_ids / _filter_text / _group_filter / _project 都是 self
        实例状态——重建后 _refresh_list() 会按这些原状态恢复。"""
        if event.type() == QEvent.Type.LanguageChange:
            try:
                from strange_uta_game.frontend.localization import detach_layout_for_rebuild
                saved_search = self.line_search.text() if hasattr(self, "line_search") else ""
                detach_layout_for_rebuild(self)
                self._init_ui()
                if saved_search and hasattr(self, "line_search"):
                    self.line_search.setText(saved_search)
                self._refresh_list()
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(
                    "[SingerInterface] changeEvent(LanguageChange) 失败: %s",
                    e, exc_info=True)
                if getattr(self, "_store", None) is not None:
                    self._store.error_notify.emit(self.tr("界面重建异常"), str(e))
        super().changeEvent(event)

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._scroll_area = ScrollArea(self)
        self._scroll_area.setFrameShape(ScrollArea.Shape.NoFrame)
        self._scroll_area.setWidgetResizable(True)
        outer.addWidget(self._scroll_area)
        content = QWidget()
        layout = QVBoxLayout(content)
        floating = isinstance(self.parentWidget(), WindowCaptionMixin)
        layout.setContentsMargins(16, 6 if floating else 16, 16, 16)
        layout.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(14)
        if not floating:
            top.addWidget(editor_label(self.tr("演唱者管理"), "heading", 16, True))
        hint = editor_label(self.tr("双击编辑，拖动排序，按住 {ctrl} 或 {shift} 多选。").format(
            ctrl=format_key_for_display("Ctrl"), shift=format_key_for_display("Shift")
        ))
        hint.setWordWrap(True)
        top.addWidget(hint, 1)
        self.btn_add = self._make_add_button()
        top.addWidget(self.btn_add)
        layout.addLayout(top)

        columns = QHBoxLayout()
        columns.setSpacing(14)
        columns.addWidget(self._build_singer_list(), 1)
        tools = QVBoxLayout()
        tools.setSpacing(14)
        tools.addWidget(self._build_selection_card())
        tools.addWidget(self._build_chorus_card())
        tools.addStretch()
        columns.addLayout(tools)
        layout.addLayout(columns, 1)

        self._scroll_area.setWidget(content)
        self._scroll_area.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        self._refresh_auto_chorus_targets()
        self._refresh_auto_chorus_controls_enabled()
        self._sync_selection()

    def _make_add_button(self):
        button = PrimaryPushButton(self.tr("添加演唱者"), self)
        button.setIcon(FIF.ADD)
        button.clicked.connect(self._on_add_singer)
        return button

    def _build_singer_list(self):
        card, layout = editor_card(14)
        card.setMinimumWidth(450)
        row = QHBoxLayout()
        self.line_search = LineEdit()
        self.line_search.setPlaceholderText(self.tr("搜索演唱者名称..."))
        self.line_search.setClearButtonEnabled(True)
        self.line_search.textChanged.connect(self._on_search_changed)
        row.addWidget(self.line_search, 1)
        self.combo_group_filter = ComboBox(self)
        self.combo_group_filter.setAccessibleName(self.tr("分组"))
        self.combo_group_filter.addItem(self.tr("全部分组"), userData="")
        self.combo_group_filter.setFixedWidth(138)
        self.combo_group_filter.currentIndexChanged.connect(self._on_group_filter_changed)
        row.addWidget(self.combo_group_filter)
        layout.addLayout(row)

        self.list_singers = QListWidget()
        SingerRowDelegate(self.list_singers, numbered=True)
        self.list_singers.setAccessibleName(self.tr("演唱者"))
        self.list_singers.setMinimumHeight(190)
        self.list_singers.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_singers.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list_singers.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list_singers.itemDoubleClicked.connect(self._on_edit_singer)
        self.list_singers.itemSelectionChanged.connect(self._on_selection_changed)
        self.list_singers.model().rowsMoved.connect(self._on_rows_moved)
        layout.addWidget(self.list_singers, 1)
        self._empty_state = editor_label("")
        self._empty_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_state.setWordWrap(True)
        layout.addWidget(self._empty_state, 1)

        layout.addWidget(separator())
        order = QHBoxLayout()
        order.setSpacing(3)
        self.lbl_stats = editor_label("", size=9)
        self.lbl_stats.setWordWrap(True)
        order.addWidget(self.lbl_stats, 1)

        def order_button(text, direction):
            button = TransparentPushButton(text, self)
            button.clicked.connect(lambda: self._on_move(direction))
            order.addWidget(button)
            return button

        self.btn_top = order_button(self.tr("置顶"), "top")
        self.btn_up = order_button(self.tr("上移"), "up")
        self.btn_down = order_button(self.tr("下移"), "down")
        self.btn_bottom = order_button(self.tr("置底"), "bottom")
        layout.addLayout(order)

        presets = QHBoxLayout()
        presets.setSpacing(8)
        self.btn_add_bottom = self._make_add_button()
        presets.addWidget(self.btn_add_bottom)
        self.btn_load_preset = PushButton(self.tr("加载预设"), self)
        self.btn_load_preset.setIcon(FIF.DOWNLOAD)
        self.btn_load_preset.setToolTip(self.tr("从软件设置中加载已保存的演唱者预设到当前项目"))
        self.btn_load_preset.clicked.connect(self._on_load_preset)
        presets.addWidget(self.btn_load_preset)
        self.btn_save_preset = PushButton(self.tr("保存预设"), self)
        self.btn_save_preset.setIcon(FIF.SAVE)
        self.btn_save_preset.setToolTip(self.tr("将当前演唱者列表保存到软件设置，每次启动自动加载"))
        self.btn_save_preset.clicked.connect(self._on_save_preset)
        presets.addWidget(self.btn_save_preset)
        presets.addStretch()
        self.btn_copy_names = TransparentPushButton(self.tr("复制演唱者名称"), self)
        self.btn_copy_names.setIcon(FIF.COPY)
        self.btn_copy_names.setToolTip(
            self.tr("忽略分组和当前筛选，将项目中的全部演唱者名称复制为 JSON 数组")
        )
        self.btn_copy_names.clicked.connect(self._on_copy_singer_names)
        presets.addWidget(self.btn_copy_names)
        layout.addLayout(presets)
        return card

    def _build_selection_card(self):
        card, body = editor_card()
        card.setMinimumWidth(280)
        title = QHBoxLayout()
        title.addWidget(editor_label(self.tr("当前选择"), "heading", 11, True))
        title.addStretch()
        self._clear_button = TransparentToolButton(FIF.CLEAR_SELECTION, self)
        self._clear_button.setToolTip(self.tr("清除全部选择"))
        self._clear_button.setAccessibleName(self._clear_button.toolTip())
        self._clear_button.clicked.connect(self._clear_selection)
        title.addWidget(self._clear_button)
        body.addLayout(title)
        self._color_preview_panel = SingerColorPreviewPanel(self)
        body.addWidget(self._color_preview_panel)
        self._hidden_count = editor_label("", "warning", 9)
        self._hidden_count.setWordWrap(True)
        body.addWidget(self._hidden_count)

        def action(text, icon, callback):
            button = PushButton(text, self)
            button.setIcon(icon)
            button.clicked.connect(callback)
            return button

        self.btn_edit = action(self.tr("编辑"), FIF.EDIT, self._on_edit_singer)
        self.btn_delete = action(self.tr("删除"), FIF.DELETE, self._on_delete_singers)
        self.btn_enable = action(self.tr("启用"), FIF.ACCEPT, lambda: self._on_set_enabled(True))
        self.btn_disable = action(self.tr("禁用"), FIF.CLOSE, lambda: self._on_set_enabled(False))
        self.btn_set_group = action(self.tr("设置分组"), FIF.TAG, self._on_set_group)
        for left, right in ((self.btn_edit, self.btn_delete), (self.btn_enable, self.btn_disable)):
            row = QHBoxLayout()
            row.addWidget(left, 1)
            row.addWidget(right, 1)
            body.addLayout(row)
        body.addWidget(self.btn_set_group)
        return card

    def _build_chorus_card(self):
        card, body = editor_card()
        row = QHBoxLayout()
        self.lbl_auto_chorus_target = editor_label(self.tr("和声目标"), "heading", 11, True)
        row.addWidget(self.lbl_auto_chorus_target)
        row.addStretch()
        self.btn_auto_chorus_symbols = TransparentToolButton(FIF.SETTING, self)
        self.btn_auto_chorus_symbols.setToolTip(self.tr("识别符号…"))
        self.btn_auto_chorus_symbols.setAccessibleName(self.btn_auto_chorus_symbols.toolTip())
        self.btn_auto_chorus_symbols.clicked.connect(self._on_edit_chorus_symbols)
        row.addWidget(self.btn_auto_chorus_symbols)
        body.addLayout(row)
        self.combo_auto_chorus_target = ComboBox(self)
        self.combo_auto_chorus_target.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.combo_auto_chorus_target.setIconSize(QSize(20, 12))
        self.combo_auto_chorus_target.setAccessibleName(self.lbl_auto_chorus_target.text())
        self.combo_auto_chorus_target.setToolTip(
            self.tr("选择目标演唱者；默认自动选择名字含「和声」或「コーラス」的演唱者")
        )
        self.combo_auto_chorus_target.currentIndexChanged.connect(
            self._on_auto_chorus_target_changed
        )
        body.addWidget(self.combo_auto_chorus_target)
        self.btn_auto_chorus = PushButton(self.tr("按符号自动识别和声"), self)
        self.btn_auto_chorus.setIcon(FIF.PEOPLE)
        self.btn_auto_chorus.setToolTip(
            self.tr("把成对符号之间的文字（含符号本身）分配给所选演唱者；"
                    "识别符号可点右侧齿轮修改。")
        )
        self.btn_auto_chorus.clicked.connect(self._on_auto_chorus_clicked)
        body.addWidget(self.btn_auto_chorus)
        return card

    def _apply_theme(self):
        self.setStyleSheet(workbench_style())

    def set_project(self, project: Project):
        """设置项目"""
        self._project = project
        self._singer_service = SingerService(project)
        self._selected_ids.clear()
        # 新项目重新按关键词挑目标和声演唱者。
        self._auto_chorus_target_id = None
        self._repair_legacy_singer_names()
        self._refresh_list()

    def _repair_legacy_singer_names(self):
        """上游评审：老工程里的演唱者名可能含 ,{}|[]>【】 等会破坏列分隔/
        【名】标签序列的字符——加载时自动替换为全角形近字并去重，替代
        直接拒绝（避免老用户的演唱者名失效）。修复须弹通知告知用户。"""
        if not self._project:
            return
        seen = set()
        repairs: list = []  # [(旧名, 新名)]
        for singer in self._project.singers:
            fixed = SingerEditDialog.sanitize_singer_name(singer.name)
            base, n = fixed, 2
            while fixed in seen:
                fixed = f"{base} {n}"
                n += 1
            seen.add(fixed)
            if fixed != singer.name:
                repairs.append((singer.name, fixed))
                singer.name = fixed
        if repairs and getattr(self, "_store", None) is not None:
            self._store.mark_dirty()
        if repairs:
            # 静默改名会让用户在导出/对轴时才发现名字变了。以顶层窗口为
            # 父弹通知——加载工程时本页通常不可见，parent=self 会被埋掉
            shown = "；".join(f"{old} → {new}" for old, new in repairs[:3])
            if len(repairs) > 3:
                shown += self.tr("；等 {count} 个").format(count=len(repairs))
            InfoBar.warning(
                title=self.tr("演唱者名称已自动修复"),
                content=self.tr(
                    "工程中有会破坏歌词标注/导出序列的字符，已替换为全角：{names}"
                ).format(names=shown),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=8000,
                parent=self.window(),
            )

    def set_store(self, store):
        """接入 ProjectStore 统一数据中心。"""
        self._store = store
        store.data_changed.connect(self._on_data_changed)

    def _on_data_changed(self, change_type: str):
        """响应 ProjectStore 的数据变更。"""
        try:
            if change_type == "project":
                project = self._store.project
                if project:
                    self._project = project
                    self._singer_service = SingerService(project)
                else:
                    self._project = None
                    self._singer_service = None
                self._selected_ids.clear()
                self._auto_chorus_target_id = None
                self._refresh_list()
            elif change_type == "singers":
                self._refresh_list()
            elif change_type == "lyrics":
                # 是否有歌词决定识别按钮的可用性；不必整表刷新演唱者列表。
                self._refresh_auto_chorus_controls_enabled()
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(
                "[SingerInterface] _on_data_changed(%s) 失败: %s",
                change_type, e, exc_info=True)
            if getattr(self, "_store", None) is not None:
                self._store.error_notify.emit(self.tr("数据刷新异常"), str(e))

    # ==================== 列表刷新 ====================

    def _refresh_list(self):
        """Rebuild without treating Qt's intermediate clear as a user deselection."""
        self._refresh_auto_chorus_targets()
        self._refresh_auto_chorus_controls_enabled()
        singers = self._project.singers if self._project else []
        self._selected_ids.intersection_update(s.id for s in singers)
        with QSignalBlocker(self.combo_group_filter):
            self.combo_group_filter.clear()
            self.combo_group_filter.addItem(self.tr("全部分组"), userData="")
            if any(not s.group for s in singers):
                self.combo_group_filter.addItem(self.tr("（无分组）"), userData=_FILTER_NO_GROUP)
            for group in sorted({s.group for s in singers if s.group}):
                self.combo_group_filter.addItem(group, userData=group)
            idx = self.combo_group_filter.findData(self._group_filter)
            self.combo_group_filter.setCurrentIndex(max(0, idx))
            if idx < 0:
                self._group_filter = ""

        query = self._filter_text.strip().lower()
        scroll = self.list_singers.verticalScrollBar()
        offset = scroll.value()
        with QSignalBlocker(self.list_singers):
            self.list_singers.clear()
            for singer in singers:
                if query and query not in singer.name.lower():
                    continue
                if self._group_filter and self._group_filter != (singer.group or _FILTER_NO_GROUP):
                    continue

                name = self.tr("未命名") if singer.name == "未命名" else singer.name
                label = name + (f" ({singer.group})" if singer.group else "")
                if singer.is_default:
                    label += self.tr(" [默认]")
                if not singer.enabled:
                    label += self.tr(" (已禁用)")
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, singer.id)
                set_singer_row(item, singer, name)
                colors = singer.get_all_colors()
                if len(colors) > 1:
                    item.setIcon(singer_icon(colors))
                flags = item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled
                if query or self._group_filter:
                    flags &= ~Qt.ItemFlag.ItemIsDragEnabled
                item.setFlags(flags)
                self.list_singers.addItem(item)
                if singer.id in self._selected_ids:
                    item.setSelected(True)
            if offset:
                self.list_singers.doItemsLayout()
                scroll.setValue(offset)
        self._sync_selection()

    def _get_selected_singer_ids(self) -> List[str]:
        """获取当前选中的演唱者 ID 列表。

        以后端 project.singers 的排列顺序为基准，返回 _selected_ids 中存在的 ID。
        这样即使在搜索状态下，不可见的选中项也会被包含，且顺序稳定。
        """
        if not self._project:
            return []
        return [s.id for s in self._project.singers if s.id in self._selected_ids]

    def _on_selection_changed(self):
        # Keep selections outside the filtered view until explicitly cleared.
        for i in range(self.list_singers.count()):
            item = self.list_singers.item(i)
            sid = item.data(Qt.ItemDataRole.UserRole)
            if item.isSelected():
                self._selected_ids.add(sid)
            else:
                self._selected_ids.discard(sid)
        self._sync_selection()

    def _clear_selection(self):
        self._selected_ids.clear()
        with QSignalBlocker(self.list_singers):
            self.list_singers.clearSelection()
        self._sync_selection()

    def _sync_selection(self):
        self._update_button_state()
        self._update_color_preview()
        selected = len(self._get_selected_singer_ids())
        hidden = selected - len(self.list_singers.selectedItems())
        self._clear_button.setEnabled(selected > 0)
        self._hidden_count.setVisible(hidden > 0)
        self._hidden_count.setText(self.tr("选择中包含 {n} 位被筛选隐藏的演唱者").format(n=hidden))
        visible = self.list_singers.count()
        self.list_singers.setVisible(visible > 0)
        self._empty_state.setVisible(not visible)
        if not self._project:
            self.lbl_stats.setText(self.tr("未加载项目"))
            self._empty_state.setText(self.tr("请先打开或创建一个项目"))
            return
        self._empty_state.setText(self.tr("没有匹配的演唱者") if self._project.singers
                                  else self.tr("添加演唱者"))
        singers = self._project.singers
        stats = self.tr("共 {total} 位演唱者（{enabled} 位启用）").format(
            total=len(singers), enabled=sum(s.enabled for s in singers)
        )
        if self._filter_text.strip() or self._group_filter:
            stats += self.tr("  [过滤中：{n} 项可见]").format(n=visible)
        self.lbl_stats.setText(stats)

    def _update_button_state(self):
        """根据当前选中数量、过滤状态、项目状态更新按钮可用性"""
        has_project = self._project is not None
        selected_ids = self._get_selected_singer_ids()
        n_selected = len(selected_ids)
        is_filtering = bool(self._filter_text.strip())

        # 编辑：仅单选可用
        self.btn_edit.setEnabled(has_project and n_selected == 1)

        # 删除：至少 1 项，且不会清空所有演唱者
        total = len(self._project.singers) if self._project else 0
        self.btn_delete.setEnabled(
            has_project and n_selected >= 1 and (total - n_selected) >= 1
        )

        # 设置分组
        self.btn_set_group.setEnabled(has_project and n_selected >= 1)

        # 启用/禁用
        self.btn_enable.setEnabled(has_project and n_selected >= 1)
        self.btn_disable.setEnabled(has_project and n_selected >= 1)

        # 顺序：过滤时禁用（看不到完整列表，操作会困惑）
        order_ok = has_project and n_selected >= 1 and not is_filtering and not self._group_filter
        self.btn_top.setEnabled(order_ok)
        self.btn_up.setEnabled(order_ok)
        self.btn_down.setEnabled(order_ok)
        self.btn_bottom.setEnabled(order_ok)

    def _update_color_preview(self):
        """更新右侧独立颜色预览面板"""
        if not self._project:
            self._color_preview_panel._clear()
            return

        selected_ids = self._get_selected_singer_ids()
        if not selected_ids:
            self._color_preview_panel._clear()
            return

        if len(selected_ids) > 1:
            singers = [s for s in self._project.singers if s.id in self._selected_ids]
            self._color_preview_panel.set_multiple(len(selected_ids), singers)
            return

        singer = self._project.get_singer(selected_ids[0])
        if not singer:
            self._color_preview_panel._clear()
            return

        colors = singer.get_all_colors()
        self._color_preview_panel.set_preview(singer.name, colors)

    # ==================== 搜索 / 分组过滤 ====================

    def _on_search_changed(self, text: str):
        self._filter_text = text or ""
        self._refresh_list()

    def _on_group_filter_changed(self):
        self._group_filter = self.combo_group_filter.currentData() or ""
        self._schedule_list_refresh()

    def _schedule_list_refresh(self) -> None:
        """分组切换触发的刷新延迟到下一轮事件循环（防抖合并连续切换）。

        qfluentwidgets 的 currentIndexChanged 在弹层（RoundMenu）自身的
        激活/关闭调用栈内同步发出，此时 _refresh_list 会 clear() 这个
        下拉本身并整表重建演唱者列表，与弹层销毁竞争（快速连续切换
        闪退，同 ai_timing_dialog 模型下拉的修复）。
        """
        if self._list_refresh_pending:
            return
        self._list_refresh_pending = True
        QTimer.singleShot(0, self._apply_list_refresh)

    def _apply_list_refresh(self) -> None:
        self._list_refresh_pending = False
        self._refresh_list()

    def _on_copy_singer_names(self):
        """复制当前项目的全部演唱者 name；不受搜索和分组筛选影响。"""
        if not self._project:
            self._warn(self.tr("未加载项目"), self.tr("请先打开或创建一个项目"))
            return

        QApplication.clipboard().setText(build_singer_names_field(self._project))
        self._info(
            self.tr("复制成功"),
            self.tr("已复制 {n} 位演唱者的名称").format(
                n=len(self._project.singers)
            ),
        )

    # ==================== 拖放重排 ====================

    def _on_rows_moved(self, *args, **kwargs):
        """Qt 内部拖放完成后触发：读取当前列表顺序并提交后端"""
        if not self._project or not self._singer_service:
            return
        # 搜索过滤期间不允许拖放（项的 DragEnabled 已被禁，但稳妥起见再判一次）
        if self._filter_text.strip() or self._group_filter:
            return

        ordered_ids: List[str] = []
        for i in range(self.list_singers.count()):
            item = self.list_singers.item(i)
            sid = item.data(Qt.ItemDataRole.UserRole)
            if sid:
                ordered_ids.append(sid)

        if len(ordered_ids) != len(self._project.singers):
            # 不一致：回滚刷新
            self._refresh_list()
            return

        before_singers = deepcopy(self._project.singers)
        ok = self._singer_service.reorder_singers(ordered_ids)
        if not ok:
            self._refresh_list()
            return

        self._push_singers_undo(before_singers, self.tr("调整演唱者顺序"))
        self._notify_singers_changed()

    # ==================== 添加 / 编辑 ====================

    def _get_existing_groups(self) -> List[str]:
        """获取当前项目中已存在的分组名称列表"""
        if not self._project:
            return []
        return sorted(set(s.group for s in self._project.singers if s.group))

    def _on_add_singer(self):
        if not self._project:
            self._warn(self.tr("未加载项目"), self.tr("请先打开或创建一个项目"))
            return
        if not self._singer_service:
            self._warn(self.tr("服务未就绪"), self.tr("演唱者服务尚未初始化，请稍后重试"))
            return

        dialog = SingerEditDialog(
            existing_groups=self._get_existing_groups(),
            existing_singers=list(self._project.singers),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        data = dialog.get_data()
        try:
            before_singers = deepcopy(self._project.singers)
            singer_name = data["name"] if data["name"] else None
            singer = self._singer_service.add_singer(
                name=singer_name,
                color=data["color"],
                color_mode=data.get("color_mode", "solid"),
                split_colors=data.get("split_colors", []),
                group=data.get("group", ""),
            )
            if data["is_default"]:
                self._singer_service.set_default_singer(singer.id)

            self._push_singers_undo(
                before_singers,
                self.tr("添加演唱者 {name}").format(name=singer.name),
            )
            self._notify_singers_changed()
            self._info(self.tr("添加成功"),
                       self.tr("已添加演唱者: {name}").format(name=singer.name))
        except Exception as e:
            self._error(self.tr("添加失败"), str(e))

    def _on_edit_singer(self):
        selected_ids = self._get_selected_singer_ids()
        if len(selected_ids) != 1:
            return
        singer = self._project.get_singer(selected_ids[0])
        if not singer:
            return

        dialog = SingerEditDialog(
            singer,
            existing_groups=self._get_existing_groups(),
            existing_singers=list(self._project.singers),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        data = dialog.get_data()
        try:
            before_singers = deepcopy(self._project.singers)
            if data["name"] and data["name"] != singer.name:
                self._singer_service.rename_singer(singer.id, data["name"])
            color_changed = (
                data["color"] != singer.color
                or data["color_mode"] != singer.color_mode
                or data["split_colors"] != list(singer.split_colors)
            )
            if color_changed:
                self._singer_service.change_singer_color(
                    singer.id,
                    data["color"],
                    color_mode=data["color_mode"],
                    split_colors=data["split_colors"],
                )
            if data["is_default"] and not singer.is_default:
                self._singer_service.set_default_singer(singer.id)
            new_group = data.get("group", "")
            if new_group != singer.group:
                self._singer_service.change_singer_group(singer.id, new_group)

            self._push_singers_undo(
                before_singers,
                self.tr("编辑演唱者 {name}").format(name=data["name"] or singer.name),
            )
            self._notify_singers_changed()
            self._info(self.tr("修改成功"),
                       self.tr("已更新演唱者: {name}").format(name=singer.name))
        except Exception as e:
            self._error(self.tr("修改失败"), str(e))

    # ==================== 批量删除 ====================

    def _on_delete_singers(self):
        if not self._project:
            return

        selected_ids = self._get_selected_singer_ids()
        if not selected_ids:
            return

        total = len(self._project.singers)
        if total - len(selected_ids) < 1:
            self._warn(self.tr("无法删除"), self.tr("必须至少保留一个演唱者"))
            return

        selected_singers = [self._project.get_singer(sid) for sid in selected_ids]
        selected_singers = [s for s in selected_singers if s is not None]

        # 候选转移目标：不在被删除集合中的演唱者
        candidates = [
            s for s in self._project.singers if s.id not in set(selected_ids)
        ]
        if not candidates:
            self._warn(self.tr("无法删除"), self.tr("没有可用的转移目标"))
            return

        # 弹窗选择转移目标
        default_singer = self._project.get_default_singer()
        default_target_id = (
            default_singer.id
            if default_singer and default_singer.id not in set(selected_ids)
            else candidates[0].id
        )
        dlg = TransferTargetDialog(candidates, default_target_id, self)

        # 简要确认信息
        names = "、".join(s.name for s in selected_singers[:5])
        if len(selected_singers) > 5:
            names += self.tr(" 等 {n} 位").format(n=len(selected_singers))
        if not message_question(
            self,
            self.tr("确认批量删除"),
            self.tr(
                "确定要删除 {n} 位演唱者吗？\n\n{names}\n\n"
                "这些演唱者的歌词将转移到你下一步选择的演唱者."
            ).format(n=len(selected_singers), names=names),
            yes_text=self.tr("继续"),
            no_text=self.tr("取消"),
        ):
            return

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        transfer_to = dlg.get_target_id()
        if not transfer_to:
            return

        # 删除会转移/级联句子，singers 与 sentences 都要快照才能完整撤销
        before_singers = deepcopy(self._project.singers)
        from strange_uta_game.backend.application.commands.ui_extra_commands import SingerAssignments
        before_sentences = SingerAssignments(self._project)
        ok = self._singer_service.batch_remove_singers(selected_ids, transfer_to)
        if not ok:
            self._error(self.tr("删除失败"), self.tr("请检查转移目标是否有效"))
            return

        self._push_singers_undo(
            before_singers,
            self.tr("删除 {n} 位演唱者").format(n=len(selected_singers)),
            before_sentences=before_sentences,
        )
        self._notify_singers_changed()
        self._info(self.tr("删除成功"),
                   self.tr("已删除 {n} 位演唱者").format(n=len(selected_singers)))

    # ==================== 批量启用/禁用 ====================

    def _on_set_enabled(self, enabled: bool):
        selected_ids = self._get_selected_singer_ids()
        if not selected_ids:
            return
        before_singers = deepcopy(self._project.singers)
        ok = self._singer_service.batch_set_enabled(selected_ids, enabled)
        if not ok:
            self._error(
                self.tr("操作失败"),
                self.tr("部分演唱者状态未能更新") if not enabled else self.tr("部分演唱者未能启用"),
            )
            return
        self._push_singers_undo(
            before_singers,
            self.tr("启用演唱者") if enabled else self.tr("禁用演唱者"),
        )
        self._notify_singers_changed()
        self._info(
            self.tr("完成"),
            (self.tr("已启用 {n} 位演唱者") if enabled else self.tr("已禁用 {n} 位演唱者")
             ).format(n=len(selected_ids)),
        )

    # ==================== 批量设置分组 ====================

    def _on_set_group(self):
        selected_ids = self._get_selected_singer_ids()
        if not selected_ids:
            return

        dialog = BatchGroupDialog(self._get_existing_groups(), parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        new_group = dialog.get_group()
        before_singers = deepcopy(self._project.singers)
        ok = all(
            self._singer_service.change_singer_group(sid, new_group)
            for sid in selected_ids
        )
        if not ok:
            self._error(self.tr("操作失败"), self.tr("部分演唱者分组未能更新"))
            return

        self._push_singers_undo(before_singers, self.tr("设置演唱者分组"))
        self._notify_singers_changed()
        label = f"「{new_group}」" if new_group else self.tr("（无分组）")
        self._info(self.tr("完成"),
                   self.tr("已将 {n} 位演唱者设为分组 {label}").format(
                       n=len(selected_ids), label=label))

    # ==================== 顺序调整（按钮） ====================

    def _on_move(self, direction: str):
        selected_ids = self._get_selected_singer_ids()
        if not selected_ids:
            return
        # 顺序操作期间用 backend 提供的"保持相对间隔"语义
        before_singers = deepcopy(self._project.singers)
        ok = self._singer_service.move_singers(selected_ids, direction)
        if not ok:
            return
        self._push_singers_undo(before_singers, self.tr("移动演唱者"))
        self._notify_singers_changed()

    # ==================== 演唱者预设 ====================

    def _on_save_preset(self):
        """将当前项目的演唱者保存到软件全局设置
        
        比较现有预设：同名则覆盖，不同名则新增。
        预设中有但本次项目未使用的保留。新更新的预设放在顶部。
        """
        if not self._project or not self._project.singers:
            self._warn(self.tr("无法保存"), self.tr("当前没有演唱者可保存"))
            return

        from strange_uta_game.frontend.settings.settings_interface import AppSettings

        app_settings = AppSettings()
        existing_presets = app_settings.load_singer_presets()

        current_singers = self._project.singers

        # 合并规则：
        # 旧预设被「替换」的条件（即不保留）：
        #   同名 且（旧分组为空 或 旧分组 == 当前演唱者分组）
        # 旧预设被「保留」：同名但旧分组非空且与任何当前同名演唱者分组均不同
        kept_presets = []
        for ep in existing_presets:
            ep_name = ep.get("name", "")
            ep_group = ep.get("group", "")
            covered = any(
                s.name == ep_name and (ep_group == "" or ep_group == s.group)
                for s in current_singers
            )
            if not covered:
                kept_presets.append(ep)

        # 当前项目演唱者转预设（放在顶部）
        # 只存「角色本身」的属性：颜色/分色/分组。像 is_default、is_placeholder、
        # backend_number 这类属于工程运行期状态（默认只能有一个、编号按工程递增），
        # 存进角色库会在导入时反写别人的工程，因此不再写入；老 singers.json 里
        # 残留的这几个键在读取时被忽略，下次保存预设时自然消失。
        new_presets = [
            {
                "name": s.name,
                "color": s.color,
                "color_mode": s.color_mode,
                "split_colors": s.split_colors,
                "group": s.group,
            }
            for s in current_singers
        ]

        # 合并：新预设在前，保留的旧预设在后
        merged = new_presets + kept_presets
        app_settings.save_singer_presets(merged)

        self._info(
            self.tr("保存成功"),
            self.tr("已保存 {n} 位演唱者预设到软件设置").format(n=len(new_presets)),
        )

    def _on_load_preset(self):
        """从软件全局设置加载演唱者预设到当前项目（弹窗多选）"""
        if not self._project or not self._singer_service:
            self._warn(self.tr("未加载项目"), self.tr("请先打开或创建一个项目"))
            return

        from strange_uta_game.frontend.settings.settings_interface import AppSettings

        app_settings = AppSettings()
        presets = app_settings.load_singer_presets()

        if not presets:
            self._warn(self.tr("无预设"), self.tr("软件中没有保存的演唱者预设，请先保存"))
            return

        existing_names = {s.name for s in self._project.singers}

        # 若项目中仅有一个占位演唱者（软件初始占位符），可用导入的第一位替换它。
        # 是否替换由弹窗开关决定，并记忆在设置里（默认替换）。
        placeholder_singer = None
        if (
            len(self._project.singers) == 1
            and self._project.singers[0].is_placeholder
        ):
            placeholder_singer = self._project.singers[0]

        # 弹出多选对话框
        dialog = SingerPresetLoadDialog(
            presets,
            existing_names,
            app_settings,
            self,
            replace_placeholder=bool(
                app_settings.get(_PRESET_REPLACE_PLACEHOLDER_KEY, True)
            ),
            has_placeholder=placeholder_singer is not None,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        selected_presets = dialog.get_selected_presets()
        if not selected_presets:
            return

        replace_placeholder = dialog.should_replace_placeholder()
        # 默认演唱者只在「替换占位演唱者」时转移给第一位导入者（删占位符前必须
        # 先有别的默认）。其余情况下导入一律不动默认：角色库不携带工程的默认
        # 标记，导入只是往工程里追加角色。
        unnamed_default_id = (
            placeholder_singer.id
            if placeholder_singer is not None and replace_placeholder
            else None
        )

        # 导入会添加演唱者并删除占位符（句子转移），两者都要快照
        before_singers = deepcopy(self._project.singers)
        from strange_uta_game.backend.application.commands.ui_extra_commands import SingerAssignments
        before_sentences = SingerAssignments(self._project)
        added = 0
        for preset in selected_presets:
            name = preset.get("name", "")
            if not name or name in existing_names:
                continue
            try:
                # 旧预设可能只写了 split_colors、没写（或写错）color_mode；
                # 只要还有分色数据就按分色恢复，避免导入后只剩主色。
                split_colors = list(preset.get("split_colors") or [])
                color_mode = (
                    "split" if split_colors else preset.get("color_mode", "solid")
                )
                singer = self._singer_service.add_singer(
                    name=name,
                    color=preset.get("color", Singer.color),
                    color_mode=color_mode,
                    split_colors=split_colors,
                    group=preset.get("group", ""),
                )
                if added == 0 and unnamed_default_id:
                    # 第一个导入的演唱者：设为默认，再删除初始占位符（先加后删保证至少有一个）。
                    # 必须把占位符名下的句子转移给新演唱者，否则原默认演唱者的歌词会被级联删除。
                    self._singer_service.set_default_singer(singer.id)
                    self._singer_service.remove_singer(
                        unnamed_default_id, transfer_to=singer.id
                    )
                    unnamed_default_id = None
                added += 1
                existing_names.add(name)
            except Exception:
                pass

        if added > 0 and placeholder_singer is not None:
            # 确实导入成功后记忆开关选择；值没变化就不落盘/不通知宿主。
            # 没有可替换的占位演唱者时不写，避免把禁用状态写回设置。
            if (
                app_settings.get(_PRESET_REPLACE_PLACEHOLDER_KEY, True)
                != replace_placeholder
            ):
                app_settings.set(
                    _PRESET_REPLACE_PLACEHOLDER_KEY, replace_placeholder
                )
                app_settings.save()

        if added > 0:
            self._push_singers_undo(
                before_singers,
                self.tr("加载演唱者预设（{n} 位）").format(n=added),
                before_sentences=before_sentences,
            )

        self._notify_singers_changed()

        if added > 0:
            self._info(self.tr("加载成功"),
                       self.tr("已从预设加载 {n} 位新演唱者").format(n=added))

    # ==================== 按符号自动识别和声 ====================

    def _refresh_auto_chorus_targets(self) -> None:
        """重建目标下拉：全部演唱者 + 「新建「和声」」，尽量保留当前选择。

        ``_auto_chorus_target_id`` 为 ``None`` 表示「自动挑选」：默认选关键词
        匹配的演唱者，没有再选「新建「和声」」。用户手动改过下拉或执行过
        一次后会记住明确目标；记住的目标被删除时回落为自动挑选，保证下拉
        显示与实际解析结果一致。
        """
        combo = getattr(self, "combo_auto_chorus_target", None)
        if combo is None:
            return
        singers = list(self._project.singers) if self._project else []
        combo.blockSignals(True)
        try:
            combo.clear()
            for singer in singers:
                # 与左侧列表一致：占位名「未命名」走 tr，用户输入的名字原样显示。
                display = self.tr("未命名") if singer.name == "未命名" else singer.name
                combo.addItem(display, userData=singer.id)
                combo.setItemIcon(
                    combo.count() - 1,
                    singer_icon(singer.get_all_colors(), 20, 12),
                )
            combo.addItem(self.tr("新建「和声」"), userData=_CHORUS_NEW_TARGET)

            wanted = self._auto_chorus_target_id
            if (
                wanted is not None
                and wanted != _CHORUS_NEW_TARGET
                and combo.findData(wanted) < 0
            ):
                # 目标演唱者已被删除：回落自动挑选，避免下拉显示与实际分配不一致。
                self._auto_chorus_target_id = None
                wanted = None
            if wanted is None:
                # 优先沿用上次手动选择/执行成功的目标名（跨工程、跨重启）。
                remembered = self._remembered_auto_chorus_target_name()
                if remembered:
                    matched = next((s for s in singers if s.name == remembered), None)
                    if matched is not None:
                        wanted = matched.id
                if wanted is None:
                    picked = pick_chorus_singer(singers)
                    wanted = picked.id if picked is not None else _CHORUS_NEW_TARGET
            index = combo.findData(wanted)
            if index < 0:
                index = combo.findData(_CHORUS_NEW_TARGET)
            if index >= 0:
                combo.setCurrentIndex(index)
                combo.setIcon(combo.itemIcon(index))
        finally:
            combo.blockSignals(False)

    def _refresh_auto_chorus_controls_enabled(self) -> None:
        """没有项目时目标下拉置灰；没有歌词时识别按钮置灰。

        齿轮改的是应用级设置，不依赖工程，始终可用。
        """
        has_project = bool(self._project)
        has_lyrics = bool(self._project and self._project.sentences)
        button = getattr(self, "btn_auto_chorus", None)
        if button is not None:
            button.setEnabled(has_lyrics)
        combo = getattr(self, "combo_auto_chorus_target", None)
        if combo is not None:
            combo.setEnabled(has_project)

    def _on_auto_chorus_target_changed(self, _index: int) -> None:
        """记住用户在下拉里选的目标，切语言 / 列表刷新后回填。"""
        combo = getattr(self, "combo_auto_chorus_target", None)
        if combo is None:
            return
        combo.setIcon(combo.itemIcon(_index))
        target = combo.currentData()
        self._auto_chorus_target_id = target
        if target and target != _CHORUS_NEW_TARGET and self._project is not None:
            singer = self._project.get_singer(str(target))
            self._persist_auto_chorus_target(singer.name if singer is not None else "")
        else:
            self._persist_auto_chorus_target("")

    def _remembered_auto_chorus_target_name(self) -> str:
        """上次使用/选择的目标演唱者名（应用级记忆，空 = 自动挑选）。"""
        try:
            return str(AppSettings().get("auto_chorus.target_name", "") or "").strip()
        except Exception:
            logging.getLogger(__name__).warning("读取和声识别目标失败", exc_info=True)
            return ""

    def _persist_auto_chorus_target(self, name: str) -> None:
        """把目标演唱者名写入应用设置，跨工程与重启记忆。"""
        value = str(name or "").strip()
        try:
            settings = AppSettings()
            if str(settings.get("auto_chorus.target_name", "") or "") == value:
                return
            settings.set("auto_chorus.target_name", value)
            settings.save()
        except Exception:
            logging.getLogger(__name__).warning("保存和声识别目标失败", exc_info=True)

    def _auto_chorus_symbols(self) -> tuple[str, str]:
        """识别符号（设置 → 打轴 → 和声识别 / 演唱者管理齿轮）；不可读时回落默认值。"""
        try:
            settings = AppSettings()
            begin = normalize_chorus_symbols(
                settings.get("auto_chorus.begin_chars", DEFAULT_CHORUS_BEGIN_CHARS)
            )
            end = normalize_chorus_symbols(
                settings.get("auto_chorus.end_chars", DEFAULT_CHORUS_END_CHARS)
            )
            return begin, end
        except Exception:
            logging.getLogger(__name__).warning(
                "读取和声识别符号失败，使用默认符号", exc_info=True
            )
            return DEFAULT_CHORUS_BEGIN_CHARS, DEFAULT_CHORUS_END_CHARS

    def _on_auto_chorus_clicked(self) -> None:
        """「按符号自动识别和声」按钮：扫描当前工程并分配。"""
        self.run_auto_chorus_from_menu()

    def _on_edit_chorus_symbols(self) -> None:
        """齿轮入口：修改识别起止符号（与设置页共用同一组设置键）。"""
        begin_chars, end_chars = self._auto_chorus_symbols()
        dialog = ChorusSymbolsDialog(begin_chars, end_chars, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_begin, new_end = dialog.symbols()
        new_begin = normalize_chorus_symbols(new_begin)
        new_end = normalize_chorus_symbols(new_end)
        if not new_begin or not new_end:
            self._warn(
                self.tr("请先设置识别符号"),
                self.tr("识别起止符号不能为空。"),
            )
            return
        try:
            settings = AppSettings()
            settings.set("auto_chorus.begin_chars", new_begin)
            settings.set("auto_chorus.end_chars", new_end)
            settings.save()
        except Exception as exc:
            logging.getLogger(__name__).exception("保存和声识别符号失败")
            self._error(self.tr("保存识别符号失败"), str(exc))
            return
        self._sync_symbol_settings_cards(new_begin, new_end)

    def _sync_symbol_settings_cards(self, begin_chars: str, end_chars: str) -> None:
        """把齿轮保存的结果同步到已加载的设置页卡片。

        设置页的自动保存会用卡片当前值整体 ``collect_settings``；不同步时，
        齿轮的修改会在下一次设置页保存时被旧值静默覆盖。
        """
        interface = self._find_setting_interface()
        timing = getattr(interface, "timingInterface", None)
        begin_card = getattr(timing, "card_chorus_begin", None)
        end_card = getattr(timing, "card_chorus_end", None)
        if begin_card is None or end_card is None:
            return
        for card, value in ((begin_card, begin_chars), (end_card, end_chars)):
            card.blockSignals(True)
            card.setValue(value)
            card.blockSignals(False)

    def _find_setting_interface(self):
        """沿父链找 SUG 设置页（独立版侧边栏 / 嵌入工作台都可用）。"""
        widget = self
        while widget is not None:
            interface = getattr(widget, "settingInterface", None)
            if interface is not None:
                return interface
            widget = widget.parentWidget()
        return getattr(self.window(), "settingInterface", None)

    def _resolved_auto_chorus_singer(self) -> Optional[Singer]:
        """解析目标演唱者：下拉所选 / 新建哨兵，必要时复用或新建。"""
        if self._singer_service is None or self._project is None:
            return None
        target = self._auto_chorus_target_id
        if target and target != _CHORUS_NEW_TARGET:
            singer = self._project.get_singer(str(target))
            if singer is not None:
                return singer
            # 目标已被删除：回落自动挑选。
            target = None
        if target is None:
            # 自动模式：与下拉的默认显示一致，先按关键词挑选。
            picked = pick_chorus_singer(self._project.singers)
            if picked is not None:
                return picked
        # 新建哨兵（或已无关键词候选）：优先复用同名，避免重名冲突。
        name = DEFAULT_CHORUS_SINGER_NAME
        existing = next((s for s in self._project.singers if s.name == name), None)
        if existing is not None:
            return existing
        return self._singer_service.add_singer(name=name)

    def _run_auto_chorus(self, *, notify_parent=None) -> None:
        """扫描当前工程，把成对符号内的字符分配给目标演唱者。"""
        if not self._project or not self._project.sentences:
            self._warn(
                self.tr("没有可识别的歌词"),
                self.tr("当前工程还没有歌词。"),
                parent=notify_parent,
            )
            return
        if self._singer_service is None:
            self._error(
                self.tr("自动识别和声失败"),
                self.tr("演唱者服务尚未初始化，请稍后重试"),
                parent=notify_parent,
            )
            return

        begin_chars, end_chars = self._auto_chorus_symbols()
        if not begin_chars.strip() or not end_chars.strip():
            self._warn(
                self.tr("请先设置识别符号"),
                self.tr(
                    "请先在「设置 → 打轴 → 和声识别」或右侧齿轮中填写识别起止符号。"
                ),
                parent=notify_parent,
            )
            return

        timing_page = self._find_timing_page()
        checker = getattr(timing_page, "is_ruby_analysis_in_progress", None)
        if callable(checker) and checker():
            # 注音分析完成后会整体替换 sentences，期间写入会被静默回滚。
            self._warn(
                self.tr("注音分析进行中"),
                self.tr("请等待当前注音分析完成后再试"),
                parent=notify_parent,
            )
            return

        spans = detect_project_chorus_spans(
            self._project, begin_chars=begin_chars, end_chars=end_chars
        )
        if not spans:
            self._info(
                self.tr("没有找到和声"),
                self.tr(
                    "主歌词中没有成对的起止符号（翻译 / 音译 / 和声副轴行不参与）。"
                ),
                parent=notify_parent,
            )
            return

        before_singers = deepcopy(self._project.singers)
        from strange_uta_game.backend.application.commands.ui_extra_commands import SingerAssignments
        before_sentences = SingerAssignments(self._project)
        try:
            singer = self._resolved_auto_chorus_singer()
            if singer is None:
                self._error(
                    self.tr("自动识别和声失败"),
                    self.tr("演唱者服务尚未初始化，请稍后重试"),
                    parent=notify_parent,
                )
                return
            enabled_before = bool(singer.enabled)
            if not singer.enabled:
                # 禁用的演唱者不参与上色；本功能需要它可见，顺手启用（可撤销）。
                singer.enabled = True

            changed_rows = apply_chorus_singer(self._project, spans, singer.id)
        except Exception:
            # 失败时回滚半成品（新建/启用演唱者、已改的部分字符），不留混合状态。
            self._project.singers = deepcopy(before_singers)
            before_sentences.restore(self._project)
            self._refresh_list()
            raise

        if not changed_rows:
            # 符号内已经全部是目标演唱者：本功能没有可做的修改。
            if singer.id not in {s.id for s in before_singers}:
                # 防御：本次新建过演唱者却没产生变更时一并回滚。
                self._project.singers = deepcopy(before_singers)
                before_sentences.restore(self._project)
                self._refresh_list()
            else:
                singer.enabled = enabled_before
            self._info(
                self.tr("无变化"),
                self.tr("符号内的字符已经全部分配给「{name}」。").format(
                    name=singer.name
                ),
                parent=notify_parent,
            )
            return

        self._auto_chorus_target_id = singer.id
        self._persist_auto_chorus_target(singer.name)
        self._push_singers_undo(
            before_singers,
            self.tr("按符号自动识别和声"),
            before_sentences=before_sentences,
        )
        self._notify_singers_changed()
        self._sync_timing_after_chorus(timing_page)
        self._refresh_auto_chorus_targets()
        InfoBar.success(
            title=self.tr("已识别和声"),
            content=self.tr("已把 {count} 行的符号内容分配给「{name}」。").format(
                count=len(changed_rows), name=singer.name
            ),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=2500,
            parent=notify_parent or self.window(),
        )

    def run_auto_chorus_from_menu(self, parent=None) -> None:
        """打轴工具栏「演唱者相关 → 按符号自动识别和声」入口。

        与按钮共用同一执行逻辑；提示弹在传入的宿主界面（打轴页），
        演唱者管理页未打开时也能看到结果。
        """
        try:
            self._run_auto_chorus(notify_parent=parent)
        except Exception as exc:
            logging.getLogger(__name__).exception("按符号自动识别和声失败")
            self._error(self.tr("自动识别和声失败"), str(exc), parent=parent)

    def _sync_timing_after_chorus(self, timing_page) -> None:
        """把逐字歌手的改动同步到打轴预览（失败不影响数据落盘）。"""
        if timing_page is None:
            return
        sync = getattr(timing_page, "sync_after_singers_changed", None)
        if not callable(sync):
            return
        try:
            sync()
        except Exception:
            logging.getLogger(__name__).warning(
                "同步打轴界面（按符号自动识别和声）失败", exc_info=True
            )

    def _find_timing_page(self):
        """沿父链找打轴编辑器。

        嵌入宿主的顶端窗口不是 SUG 窗口，迷你浮窗的 ``window()`` 也只是
        浮窗本身；统一用 parentWidget 链（SUG 主窗口把编辑器挂在
        ``editorInterface`` 上），再退回 ``window()`` 的编辑器属性。
        """
        widget = self
        while widget is not None:
            if hasattr(widget, "sync_after_singers_changed"):
                return widget
            editor = getattr(widget, "editorInterface", None)
            if editor is not None and hasattr(editor, "sync_after_singers_changed"):
                return editor
            widget = widget.parentWidget()
        main_window = self.window()
        for attr in ("editorInterface", "timingInterface"):
            candidate = getattr(main_window, attr, None)
            if candidate is not None and hasattr(
                candidate, "sync_after_singers_changed"
            ):
                return candidate
        return None

    # ==================== 工具方法 ====================

    def _find_timing_service(self):
        """沿父链找共享 TimingService（嵌入宿主 / 迷你浮窗下 window() 不可靠）。"""
        widget = self
        while widget is not None:
            timing_service = getattr(widget, "_timing_service", None)
            if timing_service is not None:
                return timing_service
            widget = widget.parentWidget()
        return getattr(self.window(), "_timing_service", None)

    def _get_shared_command_manager(self):
        """获取主窗口共享的 CommandManager（经打轴服务只读属性），无则 None。

        演唱者界面不持有撤销栈；登记到打轴服务的 CommandManager 后，
        演唱者操作与打轴操作共用同一套撤销/重做（同批量变更弹窗的做法）。
        """
        timing_service = self._find_timing_service()
        if timing_service is None:
            return None
        return getattr(timing_service, "command_manager", None)

    def _push_singers_undo(self, before_singers, description: str, before_sentences=None) -> None:
        """把一次演唱者操作登记为 SingersSnapshotCommand（可撤销）。

        before_* 传操作前的深拷贝快照；句子未被操作触碰时 before_sentences
        传 None（拖放重排等高频操作免整表歌词快照开销）。删除演唱者会转移/
        级联句子，必须传入句子快照。拿不到共享 CommandManager 时静默跳过。
        """
        if not self._project:
            return
        command_manager = self._get_shared_command_manager()
        if command_manager is None:
            return

        from strange_uta_game.backend.application.commands.ui_extra_commands import (
            SingerAssignments,
            SingersSnapshotCommand,
        )

        command = SingersSnapshotCommand(
            self._project,
            before_singers,
            deepcopy(self._project.singers),
            description,
            before_sentences=before_sentences,
            after_sentences=(
                SingerAssignments(self._project) if isinstance(before_sentences, SingerAssignments)
                else deepcopy(self._project.sentences)
                if before_sentences is not None
                else None
            ),
        )
        command_manager.execute(command)

    def _notify_singers_changed(self):
        """统一通知：刷新本地列表 + 通知 ProjectStore"""
        # 清理僵尸选中 ID（如删除演唱者后残留），避免统计栏长期显示错误
        if self._project:
            alive_ids = {s.id for s in self._project.singers}
            self._selected_ids &= alive_ids
        else:
            self._selected_ids.clear()
        self._refresh_list()
        if getattr(self, "_store", None) is not None:
            self._store.notify("singers")
        self.singers_changed.emit()

    def _info(self, title: str, content: str, duration: int = 2000, *, parent=None):
        InfoBar.success(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=duration,
            parent=parent or self,
        )

    def _warn(self, title: str, content: str, duration: int = 3000, *, parent=None):
        InfoBar.warning(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=duration,
            parent=parent or self,
        )

    def _error(self, title: str, content: str, duration: int = 5000, *, parent=None):
        InfoBar.error(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=duration,
            parent=parent or self,
        )
