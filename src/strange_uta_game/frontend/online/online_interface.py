"""在线查询界面。

暂定不开发，仅保留占位标签页。
"""

from PyQt6.QtWidgets import QWidget, QVBoxLayout
from PyQt6.QtCore import QEvent, Qt
from qfluentwidgets import SubtitleLabel


class OnlineQueryInterface(QWidget):
    """在线查询 - 占位界面"""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._label = SubtitleLabel(self.tr("在线查询 - 暂未开发"))
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._label)

    def changeEvent(self, event: QEvent) -> None:
        """页面常驻导航栏，切换语言时更新占位说明。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self._label.setText(self.tr("在线查询 - 暂未开发"))
