"""界面设定子页面。"""

from __future__ import annotations

from PyQt6.QtCore import QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QColorDialog
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import SettingCard, SettingCardGroup

from strange_uta_game.frontend.appearance import (
    UI_ACCENTS,
    accent_color,
    normalize_ui_accent,
)
from strange_uta_game.frontend.ui_motion import ActionButton as PushButton, transition
from strange_uta_game.messages import translate_noop
from strange_uta_game.frontend.font_utils import (
    DEFAULT_FONT_FAMILY,
    resolve_font_family,
    resolve_ui_font_override,
    set_ui_font_override,
)

from ..app_settings import (
    DEFAULT_SINGER_LABEL_WIDTH,
    SINGER_LABEL_WIDTH_MAX,
    SINGER_LABEL_WIDTH_MIN,
    singer_label_width,
)
from ..cards import (
    ComboSettingCard,
    DoubleSpinSettingCard,
    FontSettingCard,
    SpinSettingCard,
    SwitchSettingCard,
    TextSettingCard,
)
from ..checkpoint_marker_dialog import CheckpointMarkerDialog
from ..ui_preview import InterfacePreview
from .base import SubSettingInterface


# 配色预设的显示名，与 UI_ACCENTS 一一对应（标记给提取器，显示时按当前语言翻译）。
_ACCENT_LABELS = (
    translate_noop("UISubInterface", "默认"),
    translate_noop("UISubInterface", "凛红"),
    translate_noop("UISubInterface", "海蓝"),
    translate_noop("UISubInterface", "藤紫"),
    translate_noop("UISubInterface", "薄荷"),
    translate_noop("UISubInterface", "琥珀"),
)


class UISubInterface(SubSettingInterface):
    @staticmethod
    def _swatch(key: str) -> QIcon:
        pixmap = QPixmap(40, 40)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(128, 128, 128, 120))
        painter.setBrush(QColor(key if key.startswith("#") else accent_color(key, False)))
        painter.drawEllipse(3, 3, 34, 34)
        painter.end()
        return QIcon(pixmap)

    def __init__(self, parent=None, *, defer_cards=False, embedded=False):
        super().__init__(parent)
        self._embedded = embedded
        self._owns_appearance = False
        self._store = None
        self._settings_ref = None
        if not defer_cards:
            for _ in self.build_cards():
                pass

    def set_store(self, store):
        self._store = store

    def build_cards(self):
        tr = self.tr
        # 预览随视口固定，独立版默认下移，留出顶部主题和配色控件。
        self.preview = InterfacePreview(self.viewport(), floating=True)
        self.preview.show()
        QTimer.singleShot(0, self._position_preview)

        g = SettingCardGroup(tr("界面设定"), self.scrollWidget)
        self._tr_register(g, title_source="界面设定")
        yield
        self.card_theme = self._tr_register(
            ComboSettingCard(FIF.BRUSH, tr("主题"),
                tr("选择界面主题，或设为自动跟随系统切换"),
                items=[tr("自动"), tr("浅色"), tr("深色")], parent=g),
            title_source="主题", content_source="选择界面主题，或设为自动跟随系统切换")
        self.card_theme.set_item_sources(["自动", "浅色", "深色"])
        self.card_accent = self._tr_register(
            ComboSettingCard(FIF.PALETTE, tr("界面配色"),
                tr("按钮和选中项随明暗模式调整，不影响歌词颜色"), items=[], parent=g),
            title_source="界面配色", content_source="按钮和选中项随明暗模式调整，不影响歌词颜色")
        combo = self.card_accent.combo
        for key, label in zip(UI_ACCENTS, _ACCENT_LABELS, strict=True):
            combo.addItem(tr(label), self._swatch(key), userData=key)
        self.custom_accent = PushButton(tr("自选颜色"), self.card_accent)
        self._tr_register_text(self.custom_accent, "setText", "自选颜色")
        self.custom_accent.clicked.connect(self._choose_accent)
        self.card_accent.hBoxLayout.addWidget(self.custom_accent)
        self.card_accent.hBoxLayout.addSpacing(16)
        self.card_interface_font = self._tr_register(
            FontSettingCard(
                FIF.FONT,
                tr("界面字体"),
                tr("应用菜单、按钮和对话框字体；留空时按界面语言自动选择，选择后立即应用"),
                parent=g,
                allow_auto=True,
            ),
            title_source="界面字体",
            content_source="应用菜单、按钮和对话框字体；留空时按界面语言自动选择，选择后立即应用",
        )
        self.card_main_font = self._tr_register(
            FontSettingCard(FIF.FONT, tr("主文字字体"),
                tr("卡拉OK预览主文字（当前行/上下文行）字体，取自系统已安装字体；同时用于全文本编辑的字宽统计"), parent=g),
            title_source="主文字字体",
            content_source="卡拉OK预览主文字（当前行/上下文行）字体，取自系统已安装字体；同时用于全文本编辑的字宽统计")
        yield
        self.card_ruby_font = self._tr_register(
            FontSettingCard(FIF.FONT, tr("注音字体"),
                tr("卡拉OK预览 Ruby 注音字体（节奏点标记跟随界面字体）"), parent=g),
            title_source="注音字体",
            content_source="卡拉OK预览 Ruby 注音字体（节奏点标记跟随界面字体）")
        self.card_font_size = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("基础字体大小"),
                tr("非当前行的歌词字体像素大小"),
                min_val=1, max_val=99, step=2, suffix=" px", parent=g),
            title_source="基础字体大小", content_source="非当前行的歌词字体像素大小")
        self.card_current_line_font_size = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("当前行字体大小"),
                tr("当前高亮行的字体像素大小（放大效果）"),
                min_val=1, max_val=99, step=2, suffix=" px", parent=g),
            title_source="当前行字体大小", content_source="当前高亮行的字体像素大小（放大效果）")
        self.card_ruby_size = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("注音字体大小"),
                tr("Ruby注音的字体像素大小"),
                min_val=1, max_val=99, step=1, suffix=" px", parent=g),
            title_source="注音字体大小", content_source="Ruby注音的字体像素大小")
        yield
        self.card_ruby_spacing = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("注音与主文字间距"),
                tr("Ruby注音与主文字之间的垂直间距"),
                min_val=0, max_val=99, step=1, suffix=" px", parent=g),
            title_source="注音与主文字间距", content_source="Ruby注音与主文字之间的垂直间距")
        self.card_cp_size = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("节奏点标记大小"),
                tr("Checkpoint节奏点标记的字体像素大小"),
                min_val=1, max_val=99, step=1, suffix=" px", parent=g),
            title_source="节奏点标记大小", content_source="Checkpoint节奏点标记的字体像素大小")
        self.card_cp_spacing = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("节奏点与主文字间距"),
                tr("节奏点标记顶端与主文字底部的垂直间距（增大避免大字号时被文字遮挡）"),
                min_val=0, max_val=99, step=1, suffix=" px", parent=g),
            title_source="节奏点与主文字间距",
            content_source="节奏点标记顶端与主文字底部的垂直间距（增大避免大字号时被文字遮挡）")
        yield
        self.card_line_height_factor = self._tr_register(
            DoubleSpinSettingCard(FIF.FONT_SIZE, tr("行间距系数"),
                tr("行高 = (当前行字体 + 注音 + 注音间距 + 节奏点)高度 × 系数"),
                min_val=-1.00, max_val=5.00, step=0.05, decimals=2, suffix=" x", parent=g),
            title_source="行间距系数",
            content_source="行高 = (当前行字体 + 注音 + 注音间距 + 节奏点)高度 × 系数")
        self.card_alignment_margin = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("左/右对齐时页边距"),
                tr("左对齐或右对齐时歌词与窗口边缘的间距"),
                min_val=0, max_val=500, step=4, suffix=" px", parent=g),
            title_source="左/右对齐时页边距",
            content_source="左对齐或右对齐时歌词与窗口边缘的间距")
        self.card_lyrics_alignment = self._tr_register(
            ComboSettingCard(FIF.ALIGNMENT, tr("歌词对齐方式"),
                tr("卡拉OK预览中歌词文本的水平对齐方式（左对齐时注意行号区域不被覆盖）"),
                items=[tr("左对齐"), tr("居中对齐"), tr("右对齐")], parent=g),
            title_source="歌词对齐方式",
            content_source="卡拉OK预览中歌词文本的水平对齐方式（左对齐时注意行号区域不被覆盖）")
        self.card_lyrics_alignment.set_item_sources(["左对齐", "居中对齐", "右对齐"])
        yield
        self.card_show_singer_labels = self._tr_register(
            SwitchSettingCard(FIF.PEOPLE, tr("显示演唱者标签"),
                tr("新项目和新歌词轴的默认值；每条轴可在预览左上方单独切换"), g),
            title_source="显示演唱者标签",
            content_source="新项目和新歌词轴的默认值；每条轴可在预览左上方单独切换")
        self.card_singer_label_width = self._tr_register(
            SpinSettingCard(FIF.TAG, tr("演唱者标签宽度"),
                tr("含色点和间距，过长的姓名自动缩短"),
                min_val=SINGER_LABEL_WIDTH_MIN, max_val=SINGER_LABEL_WIDTH_MAX,
                step=1, suffix=" px", parent=g),
            title_source="演唱者标签宽度",
            content_source="含色点和间距，过长的姓名自动缩短")
        yield
        self.card_checkpoint_markers = self._tr_register(
            SettingCard(FIF.FONT_SIZE, tr("Checkpoint 字符设定"),
                tr("自定义节奏点标记的显示字符（首节奏点 / 后续 / 停顿点，已打轴 / 未打轴）"), g),
            title_source="Checkpoint 字符设定",
            content_source="自定义节奏点标记的显示字符（首节奏点 / 后续 / 停顿点，已打轴 / 未打轴）")
        self.btn_cp_markers = PushButton(tr("设置字符"), self.card_checkpoint_markers)
        self._tr_register_text(self.btn_cp_markers, "setText", "设置字符")
        self.btn_cp_markers.clicked.connect(self._on_open_checkpoint_markers)
        self.card_checkpoint_markers.hBoxLayout.addWidget(
            self.btn_cp_markers, 0, Qt.AlignmentFlag.AlignRight)
        self.card_checkpoint_markers.hBoxLayout.addSpacing(16)
        self.card_needs_guide_symbol = self._tr_register(
            TextSettingCard(FIF.PIN, tr("导唱待办标记符号"),
                tr("标记某字符前需要插入导唱符时显示的符号（叠加在字符左上角，红色半透明）"),
                placeholder="✚", max_length=2, parent=g),
            title_source="导唱待办标记符号",
            content_source="标记某字符前需要插入导唱符时显示的符号（叠加在字符左上角，红色半透明）")
        self.card_needs_guide_size = self._tr_register(
            SpinSettingCard(FIF.FONT_SIZE, tr("导唱待办标记大小"),
                tr("导唱待办标记符号的字体像素大小"),
                min_val=4, max_val=64, step=1, suffix=" px", parent=g),
            title_source="导唱待办标记大小",
            content_source="导唱待办标记符号的字体像素大小")

        for c in [self.card_theme, self.card_accent, self.card_interface_font,
                  self.card_main_font, self.card_ruby_font,
                  self.card_font_size, self.card_current_line_font_size,
                  self.card_ruby_size, self.card_ruby_spacing, self.card_cp_size,
                  self.card_cp_spacing,
                  self.card_line_height_factor, self.card_alignment_margin,
                  self.card_lyrics_alignment, self.card_show_singer_labels,
                  self.card_singer_label_width, self.card_checkpoint_markers,
                  self.card_needs_guide_symbol, self.card_needs_guide_size]:
            g.addSettingCard(c)
        self.expandLayout.addWidget(g)

    def _position_preview(self):
        viewport = self.viewport()
        margin = 18
        viewport_width = viewport.width()
        viewport_height = viewport.height()
        available_width = max(1, viewport_width - margin * 2)
        available_height = max(1, viewport_height - margin * 2)
        width = min(680, max(420, int(viewport_width * 0.46)), available_width)
        height = min(480, max(380, int(viewport_height * 0.48)), available_height)
        if not self.preview.user_resized:
            self.preview.resize(width, height)
        if self.preview.user_positioned:
            self.preview.clamp_to_parent()
        else:
            # 预览固定在视口内，右侧留出数值框和开关，便于边调边看。
            control_width = self.card_singer_label_width.spin.width() if hasattr(
                self, "card_singer_label_width"
            ) else 180
            self.preview.move(
                max(margin, viewport_width - self.preview.width() - control_width - 3 * margin),
                min(240, max(margin, viewport_height - self.preview.height() - margin))
                if self._owns_appearance else margin,
            )
        self.preview.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "preview"):
            self._position_preview()

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "preview"):
            self._position_preview()

    def _on_open_checkpoint_markers(self):
        if self._settings_ref is None:
            return
        current = self._settings_ref.get("ui.checkpoint_markers", {})
        dialog = CheckpointMarkerDialog(current, self)
        if dialog.exec() == CheckpointMarkerDialog.DialogCode.Accepted:
            markers = dialog.get_markers()
            self._settings_ref.set("ui.checkpoint_markers", markers)
            self._settings_ref.save()
            self._refresh_preview()
            # 通知外层
            self._notify_changed()

    def _rebuild_for_language_change(self) -> None:
        super()._rebuild_for_language_change()
        card = getattr(self, "card_accent", None)
        if card is None:
            return  # 卡片延迟构建，尚未创建
        # 逐项改文字：整表重建会丢掉色块图标、颜色键和自选颜色项。
        for index, label in enumerate(_ACCENT_LABELS):
            card.combo.setItemText(index, self.tr(label))

    def _select_accent(self, key):
        combo = self.card_accent.combo
        with QSignalBlocker(combo):
            if key.startswith("#"):
                if combo.count() > len(UI_ACCENTS):
                    combo.removeItem(len(UI_ACCENTS))
                combo.addItem(key.upper(), self._swatch(key), userData=key)
            combo.setCurrentIndex(combo.findData(key))
            combo.setIcon(combo.itemIcon(combo.currentIndex()))

    def _choose_accent(self):
        key = self.card_accent.combo.currentData()
        initial = key if key.startswith("#") else accent_color(key, False)
        color = QColorDialog.getColor(QColor(initial), self, self.tr("自选颜色"))
        if color.isValid():
            self._select_accent(color.name())
            # The dialog has closed. Commit the first custom entry immediately,
            # even when inserting it did not emit currentIndexChanged.
            self._appearance_timer.stop()
            self._save_appearance()

    def _appearance_changed(self):
        combo = self.card_accent.combo
        combo.setIcon(combo.itemIcon(combo.currentIndex()))
        if self._owns_appearance:
            self._appearance_timer.start()

    def _save_appearance(self):
        s = self._settings_ref
        if s is None or not self._owns_appearance:
            return
        from strange_uta_game.frontend.appearance import apply_appearance
        self._collect_appearance(s)
        s.save()
        # 只为独立版用户主动换肤做过渡，启动、预载和宿主换肤不抓取窗口。
        with transition(self.window(), origin=self.card_theme.combo):
            apply_appearance(s)

    def _collect_appearance(self, s):
        if self._owns_appearance:
            s.set("ui.theme", ("auto", "light", "dark")[self.card_theme.currentIndex()])
            s.set("ui.accent", self.card_accent.combo.currentData())

    def connect_signals(self):
        # Apply after the Fluent popup closes, without reloading the editor.
        self._appearance_timer = QTimer(self)
        self._appearance_timer.setSingleShot(True)
        self._appearance_timer.timeout.connect(self._save_appearance)
        self.card_theme.index_changed.connect(self._appearance_changed)
        self.card_accent.index_changed.connect(self._appearance_changed)
        self.card_interface_font.value_changed.connect(
            self._on_interface_font_changed
        )
        for signal in (
            self.card_main_font.value_changed,
            self.card_ruby_font.value_changed,
            self.card_font_size.value_changed,
            self.card_current_line_font_size.value_changed,
            self.card_ruby_size.value_changed,
            self.card_ruby_spacing.value_changed,
            self.card_cp_size.value_changed,
            self.card_cp_spacing.value_changed,
            self.card_line_height_factor.value_changed,
            self.card_alignment_margin.value_changed,
            self.card_lyrics_alignment.index_changed,
            self.card_show_singer_labels.checked_changed,
            self.card_singer_label_width.value_changed,
            self.card_needs_guide_symbol.value_changed,
            self.card_needs_guide_size.value_changed,
        ):
            signal.connect(self._on_preview_setting_changed)

    def _on_interface_font_changed(self, family: str) -> None:
        """立即保存并热应用 UI 字体；嵌入模式由宿主管理全局字体。"""
        if self._settings_ref is None:
            return
        if getattr(self._settings_ref, "_provider", None) is not None:
            return
        effective = set_ui_font_override(family)
        self.card_interface_font.setValue(effective)
        self._settings_ref.set("ui.interface_font", effective)
        self._settings_ref.save()

    def _on_preview_setting_changed(self, *_args):
        self._refresh_preview()
        self._notify_changed()

    def _refresh_preview(self):
        show_labels = self.card_show_singer_labels.isChecked()
        self.card_singer_label_width.setEnabled(show_labels)
        markers = (
            self._settings_ref.get("ui.checkpoint_markers", {})
            if self._settings_ref is not None
            else {}
        )
        self.preview.set_preview_values(
            main_font=self.card_main_font.value(),
            ruby_font=self.card_ruby_font.value(),
            font_size=self.card_font_size.value(),
            current_line_font_size=self.card_current_line_font_size.value(),
            ruby_size=self.card_ruby_size.value(),
            ruby_spacing=self.card_ruby_spacing.value(),
            cp_size=self.card_cp_size.value(),
            cp_spacing=self.card_cp_spacing.value(),
            line_height_factor=self.card_line_height_factor.value(),
            alignment_margin=self.card_alignment_margin.value(),
            show_singer_labels=show_labels,
            singer_label_width=self.card_singer_label_width.value(),
            alignment={0: "left", 1: "center", 2: "right"}.get(
                self.card_lyrics_alignment.currentIndex(), "center"
            ),
            needs_guide_symbol=(self.card_needs_guide_symbol.value() or "✚").strip()
            or "✚",
            needs_guide_size=self.card_needs_guide_size.value(),
            checkpoint_markers=markers,
        )

    def load_settings(self, s):
        self._settings_ref = s
        # embedded 模式下宿主接管主题（见 EMBEDDING.md §5）；隐藏 SUG 自己的
        # 主题选择卡，避免用户在子模块里改主题导致与宿主状态不一致。
        embedded = self._embedded or getattr(s, "_provider", None) is not None
        self._owns_appearance = not embedded
        self.card_accent.setVisible(not embedded)
        self.card_theme.setVisible(not embedded)
        self.card_interface_font.setVisible(not embedded)
        theme_idx = {"auto": 0, "light": 1, "dark": 2}.get(s.get("ui.theme", "auto"), 0)
        with QSignalBlocker(self.card_theme):
            self.card_theme.setCurrentIndex(theme_idx)
        self._select_accent(normalize_ui_accent(s.get("ui.accent")))
        self.card_interface_font.setValue(
            resolve_ui_font_override(s.get("ui.interface_font", ""))
        )
        # 显示实际生效的字体族：存储值在本平台不可用时（如 Windows 项目带到 mac，
        # 存的是"Microsoft YaHei"）回退到平台默认，避免选择器显示一个本机没有的字体名。
        self.card_main_font.setValue(resolve_font_family(s.get("ui.main_font", DEFAULT_FONT_FAMILY)))
        self.card_ruby_font.setValue(resolve_font_family(s.get("ui.ruby_font", DEFAULT_FONT_FAMILY)))
        self.card_font_size.setValue(s.get("ui.font_size", 18))
        self.card_current_line_font_size.setValue(s.get("ui.current_line_font_size", 22))
        self.card_ruby_size.setValue(s.get("ui.ruby_size", 10))
        self.card_ruby_spacing.setValue(s.get("ui.ruby_spacing", 4))
        self.card_cp_size.setValue(s.get("ui.cp_size", 8))
        self.card_cp_spacing.setValue(s.get("ui.cp_spacing", 4))
        self.card_line_height_factor.setValue(s.get("ui.line_height_factor", 1.20))
        self.card_alignment_margin.setValue(s.get("ui.alignment_margin", 168))
        alignment_idx = {"left": 0, "center": 1, "right": 2}.get(s.get("ui.lyrics_alignment", "center"), 1)
        self.card_lyrics_alignment.setCurrentIndex(alignment_idx)
        self.card_show_singer_labels.setChecked(s.get("ui.show_singer_labels", True))
        self.card_singer_label_width.setValue(
            singer_label_width(s.get("ui.singer_label_width", DEFAULT_SINGER_LABEL_WIDTH))
        )
        self.card_needs_guide_symbol.setValue(s.get("ui.needs_guide_symbol", "✚"))
        self.card_needs_guide_size.setValue(s.get("ui.needs_guide_size", 12))
        self._refresh_preview()

    def collect_settings(self, s):
        self._collect_appearance(s)
        s.set("ui.interface_font", self.card_interface_font.value())
        s.set("ui.main_font", self.card_main_font.value())
        s.set("ui.ruby_font", self.card_ruby_font.value())
        s.set("ui.font_size", self.card_font_size.value())
        s.set("ui.current_line_font_size", self.card_current_line_font_size.value())
        s.set("ui.ruby_size", self.card_ruby_size.value())
        s.set("ui.ruby_spacing", self.card_ruby_spacing.value())
        s.set("ui.cp_size", self.card_cp_size.value())
        s.set("ui.cp_spacing", self.card_cp_spacing.value())
        s.set("ui.line_height_factor", self.card_line_height_factor.value())
        s.set("ui.alignment_margin", self.card_alignment_margin.value())
        s.set("ui.show_singer_labels", self.card_show_singer_labels.isChecked())
        s.set("ui.singer_label_width", self.card_singer_label_width.value())
        s.set("ui.lyrics_alignment",
              {0: "left", 1: "center", 2: "right"}.get(self.card_lyrics_alignment.currentIndex(), "center"))
        sym = (self.card_needs_guide_symbol.value() or "✚").strip() or "✚"
        s.set("ui.needs_guide_symbol", sym)
        s.set("ui.needs_guide_size", self.card_needs_guide_size.value())
