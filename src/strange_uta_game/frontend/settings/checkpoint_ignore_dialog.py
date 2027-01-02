"""AutoCheck 和全文本编辑器共用的节奏点类型选择窗口。"""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QGridLayout, QVBoxLayout
from qfluentwidgets import CaptionLabel, CheckBox, SubtitleLabel, TransparentPushButton

from strange_uta_game.frontend.dialog_title_bar import AppDialog
from strange_uta_game.frontend.fluent_widgets import dialog_button_row


class CheckpointIgnoreDialog(AppDialog):
    SETTINGS_KEY = "auto_check.ignored_checkpoint_types"

    def __init__(self, parent, selected: list[str]):
        super().__init__(parent)
        self.setWindowTitle(self.tr("节奏点设置"))
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        layout.addWidget(SubtitleLabel(self.tr("忽略的字符类型"), self))
        hint = CaptionLabel(
            self.tr("勾选的类型不新增节奏点，保留已有时间戳和停顿规则。"), self
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        options = [
            ("hiragana", self.tr("平假名（含っ）")),
            ("katakana", self.tr("片假名（含ッ、ー）")),
            ("kanji", self.tr("汉字（含连词）")),
            ("hangul", self.tr("韩文（谚文）")),
            ("alphabet", self.tr("字母（A、é 等）")),
            ("number", self.tr("数字")),
            ("sokuon", self.tr("促音（っ/ッ）")),
            ("long_vowel", self.tr("长音符号（ー、～等）")),
            ("small_kana", self.tr("小写假名（ぁゃ等）")),
            ("space", self.tr("空格（半角、全角）")),
            ("symbol", self.tr("标点和符号（♪、☆）")),
            ("other", self.tr("其他字符")),
        ]
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.checkboxes = {}
        for i, (key, text) in enumerate(options):
            box = CheckBox(text, self)
            box.setMinimumWidth(box.sizeHint().width())
            box.setChecked(key in selected)
            self.checkboxes[key] = box
            grid.addWidget(box, i // 2, i % 2)
        layout.addSpacing(4)
        layout.addLayout(grid)
        layout.addSpacing(8)

        row, save, _ = dialog_button_row(self, ok_text=self.tr("保存"))
        save.setDefault(True)
        clear = TransparentPushButton(self.tr("全不选"), self)
        clear.setAutoDefault(False)
        clear.clicked.connect(self._clear)
        row.insertWidget(0, clear)
        layout.addLayout(row)

    def _clear(self):
        for box in self.checkboxes.values():
            box.setChecked(False)

    @classmethod
    def edit_settings(cls, parent, settings):
        # 每次打开都读共享配置，避免设置页的旧副本覆盖全文本中的修改。
        selected = settings.get(cls.SETTINGS_KEY, []) or []
        dialog = cls(parent, selected)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                values = [key for key, box in dialog.checkboxes.items() if box.isChecked()]
                if values != selected:
                    settings.set(cls.SETTINGS_KEY, values)
                    settings.save()
        finally:
            dialog.deleteLater()
