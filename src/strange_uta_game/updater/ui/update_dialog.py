"""更新提示弹窗。

* :class:`UpdateAvailableDialog` —— 检测到新版本时展示版本号、发布说明与"立即更新 /
  稍后 / 跳过此版本"按钮。
* :class:`UpdateCheckErrorDialog` —— 手动检查时如失败，给用户一个明确反馈。

与项目通知和设置窗口共用标题栏与按钮区。
"""

from __future__ import annotations

from PyQt6.QtCore import QCoreApplication
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import FluentIcon, HyperlinkButton, TextEdit, TransparentPushButton

from strange_uta_game.frontend.fluent_widgets import FluentMessageBox
from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.window_sizing import fit_to_screen
from strange_uta_game.frontend.workbench import ActionDialog, editor_label

from ..manifest import LatestRelease


def _tr(s: str) -> str:
    return QCoreApplication.translate("UpdaterUI", s)


class UpdateAvailableDialog(ActionDialog):
    """有新版本可用时弹出。

    返回值约定（通过 :attr:`user_choice`）：

    * ``"update"``  —— 用户点击立即更新（外层应启动 Updater.exe）
    * ``"later"``   —— 用户选择稍后
    * ``"skip"``    —— 用户选择跳过此版本（外层应将版本号写入 ``skipped_version``）

    布局参考 March7thAssistant 的更新弹窗：标题 + 副标题（版本号 + 发布时间）+
    可滚动 changelog + 操作按钮。
    """

    def __init__(
        self,
        release: LatestRelease,
        local_version: str,
        primary_source_label: str = "",
        all_releases: list[LatestRelease] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent, _tr("发现新版本"), (_tr("立即更新"), _tr("稍后再说")))
        fit_to_screen(self, 660, 540)
        self.user_choice: str = "later"
        self._release = release
        self._build_ui(release, local_version, primary_source_label, all_releases or [])

    def _build_ui(
        self,
        release: LatestRelease,
        local_version: str,
        source_label: str,
        all_releases: list[LatestRelease],
    ):
        self.viewLayout.addWidget(
            editor_label(f"v{release.version}", "heading", 15, True)
        )
        unknown_date = _tr("未知日期")
        meta_line = editor_label(
            _tr("当前版本 v{local}　|　发布于 {date}").format(
                local=local_version,
                date=release.published_at[:10] or unknown_date,
            )
        )
        meta_line.setWordWrap(True)
        self.viewLayout.addWidget(meta_line)
        if source_label:
            source = editor_label(_tr("下载源：{label}").format(label=source_label))
            source.setWordWrap(True)
            self.viewLayout.addWidget(source)

        # changelog —— 使用 Qt 原生 ``setMarkdown`` 渲染 GitHub Release body 的 Markdown。
        # 该 API 在 Qt 5.14+ 可用，PyQt6 全面支持；覆盖 #/##、列表、链接、行内代码、
        # 代码块等绝大多数 GFM 语法，零额外依赖。
        # 跨版本更新时（all_releases 包含多个版本）拼合所有中间版本的 changelog，
        # 每段以版本号和发布日期作为二级标题，让用户看到完整的变更历史。
        changelog_label = editor_label(_tr("更新内容："), "heading", 11, True)
        self.viewLayout.addWidget(changelog_label)

        body_view = TextEdit(self)
        body_view.setReadOnly(True)
        body_view.setMinimumHeight(150)
        body_view.setFont(ui_font(10))

        if len(all_releases) > 1:
            sections: list[str] = []
            for rel in all_releases:
                date = rel.published_at[:10] if rel.published_at else unknown_date
                header = f"## v{rel.version}（{date}）"
                body = rel.body.strip()
                sections.append(f"{header}\n\n{body}" if body else header)
            body_text = "\n\n---\n\n".join(sections)
        else:
            body_text = release.body.strip()

        if body_text:
            try:
                body_view.setMarkdown(body_text)
            except Exception:
                body_view.setPlainText(body_text)
        else:
            body_view.setPlainText(_tr("（发布说明为空）"))
        self.viewLayout.addWidget(body_view, 1)

        # 链接到 release 页面
        if release.html_url:
            link = HyperlinkButton(
                release.html_url, _tr("在浏览器中查看完整发布说明"), self
            )
            link.setAutoDefault(False)
            self.viewLayout.addWidget(link)

        self.skip_btn = TransparentPushButton(_tr("跳过此版本"), self)
        self.skip_btn.setAutoDefault(False)
        self.skip_btn.clicked.connect(self._on_skip_clicked)
        self.footer.insertWidget(0, self.skip_btn)
        self.setMinimumWidth(480)

    def _choose(self, index: int) -> None:
        self.user_choice = "update" if index == 0 else "later"
        super()._choose(index)

    def _on_skip_clicked(self) -> None:
        self.user_choice = "skip"
        # 视作"接受"关闭弹窗
        self.accept()


class UpdateCheckErrorDialog(FluentMessageBox):
    """检查更新失败时（仅在用户主动触发的入口）展示错误详情。"""

    def __init__(
        self,
        message: str,
        attempts: list[tuple[str, str, str]] | None = None,
        parent: QWidget | None = None,
    ):
        if attempts:
            lines = [message, "", _tr("源尝试记录：")]
            for source_id, url, error in attempts:
                tag = "FAIL" if error else "OK"
                lines.append(f"[{tag}] {source_id} - {url}")
                if error:
                    lines.append(f"    {error}")
            message = "\n".join(lines)
        super().__init__(_tr("检查更新失败"), message, parent, icon=FluentIcon.CLOSE)
        self.setContentCopyable(True)
        self.hideCancelButton()
        self.yesButton.setText(_tr("我知道了"))
