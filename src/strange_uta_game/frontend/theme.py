"""主题管理器 — 支持浅色/深色模式动态切换。

集成 qfluentwidgets 主题框架，监听系统主题变化。

使用方式：
    from strange_uta_game.frontend.theme import theme, ThemeMode

    # 获取颜色
    bg_color = theme.bg_primary
    text_color = theme.text_primary

    # 切换主题
    theme.mode = ThemeMode.DARK
    theme.mode = ThemeMode.AUTO  # 跟随系统
"""

from __future__ import annotations

import sys
from enum import Enum, auto
from typing import Callable, Optional

from PyQt6 import sip
from PyQt6.QtCore import QEvent, Qt, pyqtSignal, QObject, QTimer
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QDialog, QHeaderView, QProgressBar, QScrollBar, QWidget

from strange_uta_game.frontend.app_events import observe_app_events
from strange_uta_game.frontend.background_throttle import background_throttle


class ThemeMode(Enum):
    """主题模式"""
    LIGHT = auto()
    DARK = auto()
    AUTO = auto()  # 跟随系统


class ThemeColors:
    """颜色方案定义"""

    def __init__(self, is_dark: bool):
        self._is_dark = is_dark

    @property
    def is_dark(self) -> bool:
        return self._is_dark

    # ── 背景色 ──

    @property
    def bg_primary(self) -> QColor:
        """主背景色"""
        return QColor("#1E1E1E" if self._is_dark else "#FFFFFF")

    @property
    def bg_secondary(self) -> QColor:
        """次级背景色（面板、卡片）"""
        return QColor("#252526" if self._is_dark else "#F0F0F0")

    @property
    def bg_tertiary(self) -> QColor:
        """三级背景色（输入框、下拉框）"""
        return QColor("#2D2D2D" if self._is_dark else "#FFFFFF")

    @property
    def bg_hover(self) -> QColor:
        """悬停背景色"""
        return QColor("#3E3E3E" if self._is_dark else "#E5E5E5")

    @property
    def bg_selected(self) -> QColor:
        """选中背景色"""
        return QColor("#094771" if self._is_dark else "#CCE4F7")

    # ── 文字色 ──

    @property
    def text_primary(self) -> QColor:
        """主文字色"""
        return QColor("#CCCCCC" if self._is_dark else "#333333")

    @property
    def text_secondary(self) -> QColor:
        """次级文字色"""
        return QColor("#888888")

    @property
    def text_hint(self) -> QColor:
        """提示文字色"""
        return QColor("#666666" if self._is_dark else "#999999")

    @property
    def text_disabled(self) -> QColor:
        """禁用文字色"""
        return QColor("#636363" if self._is_dark else "#CCCCCC")

    # ── 边框色 ──

    @property
    def border_primary(self) -> QColor:
        """主边框色"""
        return QColor("#3E3E3E" if self._is_dark else "#DDDDDD")

    @property
    def border_secondary(self) -> QColor:
        """次级边框色"""
        return QColor("#2D2D2D" if self._is_dark else "#EEEEEE")

    # ── 强调色 ──

    @property
    def accent_primary(self) -> QColor:
        """主强调色（播放头、进度条）"""
        return QColor("#4ECDC4")

    @property
    def accent_secondary(self) -> QColor:
        """次级强调色"""
        return QColor("#5B9BD5")

    @property
    def accent_warning(self) -> QColor:
        """警告色（时间标签、高亮）"""
        return QColor("#FF6B6B")

    # ── 主窗口和编辑工具 ──
    # 这些颜色供标题栏、导航、表单、列表及弹窗共用。强调色取当前 Fluent
    # 配置，不能在构造 ThemeColors 时缓存，用户可以仅切换强调色。

    @property
    def ui_accent(self) -> QColor:
        from qfluentwidgets import themeColor

        return QColor(themeColor())

    @property
    def embedded_bg(self) -> QColor:
        """嵌入宿主时沿用 Fluent 原本的底色和半透明页面。"""
        return self.bg_primary if self._is_dark else QColor("#f9f9f9")

    @property
    def embedded_panel(self) -> QColor:
        return QColor(255, 255, 255, 8 if self._is_dark else 128)

    @property
    def embedded_border(self) -> QColor:
        return QColor(0, 0, 0, 46 if self._is_dark else 17)

    @property
    def workspace_bg(self) -> QColor:
        return QColor("#131418" if self._is_dark else "#eef0f4")

    @property
    def workspace_card(self) -> QColor:
        return QColor("#1e2025" if self._is_dark else "#fcfdfe")

    @property
    def workspace_border(self) -> QColor:
        return QColor("#33363d" if self._is_dark else "#dfe3ea")

    @property
    def workspace_text(self) -> QColor:
        return QColor("#eaebf0" if self._is_dark else "#21242c")

    @property
    def workspace_secondary(self) -> QColor:
        return QColor("#b0b3be" if self._is_dark else "#5d6473")

    @property
    def workspace_warning(self) -> QColor:
        return QColor("#ffbe77" if self._is_dark else "#a34a00")

    @property
    def workspace_selection(self) -> QColor:
        color = self.ui_accent
        color.setAlpha(38 if self._is_dark else 22)
        return color

    @property
    def workspace_hover(self) -> QColor:
        color = self.workspace_text
        color.setAlpha(16)
        return color

    @property
    def field_bg(self) -> QColor:
        return QColor("#17181d" if self._is_dark else "#f2f4f7")

    @property
    def field_border(self) -> QColor:
        return QColor("#383b45" if self._is_dark else "#d8dce4")

    @property
    def field_border_hover(self) -> QColor:
        return QColor("#575d6a" if self._is_dark else "#adb5c4")

    @property
    def field_focus(self) -> QColor:
        return QColor("#15161a" if self._is_dark else "#ffffff")

    def close_button_bg(self, pressed: bool) -> QColor:
        return QColor("#aa2331" if pressed else "#c42b3b")

    @property
    def close_button_text(self) -> QColor:
        return QColor(Qt.GlobalColor.white)

    @property
    def mode_edit_bg(self) -> QColor:
        """编辑模式指示器背景色"""
        return QColor("#3E3E3E" if self._is_dark else "#E0E0E0")

    @property
    def mode_edit_text(self) -> QColor:
        """编辑模式指示器文字色"""
        return QColor("#E6E6E6" if self._is_dark else "#444444")

    @property
    def mode_timing_bg(self) -> QColor:
        """打轴模式指示器背景色"""
        return QColor("#FFD54F")

    @property
    def mode_timing_text(self) -> QColor:
        """打轴模式指示器文字色"""
        return QColor("#333333")

    @property
    def timetag_nonmonotonic(self) -> QColor:
        """非单调时间戳警告色（时序回退提示）"""
        return QColor("#CC44FF" if self._is_dark else "#9922CC")

    @property
    def timetag_sentence_end(self) -> QColor:
        """句尾/句中停顿结束点，与普通红色轴点区分。"""
        return QColor("#62D98B" if self._is_dark else "#2E9B57")

    # ── 卡拉OK专用色 ──

    @property
    def karaoke_bg(self) -> QColor:
        """卡拉OK预览背景"""
        return QColor("#1E1E1E" if self._is_dark else "#FFFFFF")

    @property
    def karaoke_text_past(self) -> QColor:
        """已唱文字（当前行之前）"""
        return QColor("#666666" if self._is_dark else "#AAAAAA")

    @property
    def karaoke_text_future(self) -> QColor:
        """未唱文字（当前行之后）"""
        return QColor("#888888" if self._is_dark else "#666666")

    @property
    def karaoke_text_current(self) -> QColor:
        """当前行文字"""
        return QColor("#FFFFFF" if self._is_dark else "#000000")

    @property
    def karaoke_highlight_bg(self) -> QColor:
        """当前字符高亮背景"""
        return QColor("#3E3E3E" if self._is_dark else "#FFE0E0")

    @property
    def karaoke_selection_bg(self) -> QColor:
        """划词选中背景"""
        return QColor("#264F78" if self._is_dark else "#BDE0FE")

    # ── 波形专用色 ──

    @property
    def waveform_bg(self) -> QColor:
        """波形背景"""
        return QColor("#1E1E1E" if self._is_dark else "#F0F0F0")

    @property
    def waveform_fill(self) -> QColor:
        """波形填充色"""
        return QColor("#3A7CA5" if self._is_dark else "#9DC8E8")

    @property
    def waveform_line(self) -> QColor:
        """波形中心线"""
        return QColor("#4A9EC5" if self._is_dark else "#6BA8D4")

    # ── 行号专用色 ──

    @property
    def line_number_current(self) -> QColor:
        """当前行号颜色"""
        return QColor("#FF6B6B")

    @property
    def line_number_normal(self) -> QColor:
        """普通行号颜色"""
        return QColor("#666666" if self._is_dark else "#AAAAAA")

    # ── 全文本编辑器专用色 ──

    @property
    def editor_gutter_bg(self) -> QColor:
        """行号栏背景"""
        return QColor("#24262c" if self._is_dark else "#f3f5f9")

    @property
    def editor_gutter_fg(self) -> QColor:
        """行号栏文字"""
        return QColor("#a5adbd" if self._is_dark else "#667183")

    @property
    def editor_current_line(self) -> QColor:
        """当前光标行整行高亮背景"""
        return QColor("#303540" if self._is_dark else "#e9eff9")

    @property
    def syntax_separator(self) -> QColor:
        """语法着色：花括号/分隔符 { } || | ,（偏绿的靛蓝/青蓝色，醒目）"""
        return QColor("#6cceb5" if self._is_dark else "#157765")

    @property
    def syntax_singer(self) -> QColor:
        """语法着色：演唱者标签 【名】"""
        return QColor("#d8a2f1" if self._is_dark else "#8744a8")

    @property
    def syntax_timestamp(self) -> QColor:
        """语法着色：起始时间戳 [..]"""
        return QColor("#86bafa" if self._is_dark else "#2b64aa")

    @property
    def syntax_timestamp_end(self) -> QColor:
        """语法着色：停顿点时间戳 [>..]"""
        return QColor("#eda58d" if self._is_dark else "#ad462e")

    @property
    def editor_search_match(self) -> QColor:
        color = self.syntax_timestamp
        color.setAlpha(56 if self._is_dark else 40)
        return color

    @property
    def editor_search_active(self) -> QColor:
        return QColor("#825226" if self._is_dark else "#ffd397")

    # ── 进度状态色 ──

    @property
    def status_success_text(self) -> QColor:
        return QColor("#80d6a3" if self._is_dark else "#2d7d46")

    @property
    def status_error_text(self) -> QColor:
        return QColor("#ffa49c" if self._is_dark else "#b93325")

    @property
    def status_complete(self) -> QColor:
        """完成状态（绿色）"""
        return QColor("#2ecc71")

    @property
    def status_partial(self) -> QColor:
        """部分完成状态（橙色）"""
        return QColor("#f39c12")

    @property
    def status_none(self) -> QColor:
        """未完成状态（灰色）"""
        return QColor("#666666" if self._is_dark else "#999999")

    # ── 默认高亮色（无演唱者时使用）──

    @property
    def default_highlight(self) -> QColor:
        """默认高亮色（红色）"""
        return QColor("#FF6B6B")

    @property
    def default_highlight_complement(self) -> QColor:
        """默认高亮补色"""
        return QColor("#6BFFB6")

    # ── 颜色调整辅助 ──

    def ensure_contrast(self, color: QColor, bg: Optional[QColor] = None) -> QColor:
        """确保颜色在背景上有足够对比度。"""
        if bg is None:
            bg = self.bg_primary

        def relative_luminance(c: QColor) -> float:
            r, g, b = c.redF(), c.greenF(), c.blueF()
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        l1 = relative_luminance(color)
        l2 = relative_luminance(bg)
        contrast = (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)

        if contrast >= 4.5:
            return color

        h, s, v, a = color.getHsvF()
        if relative_luminance(bg) > 0.5:
            v = max(0.0, v * 0.7)
        else:
            v = min(1.0, v * 1.3 + 0.2)

        return QColor.fromHsvF(h, s, v, a)

    # ── 样式表辅助 ──

    def get_hint_style(self) -> str:
        """获取提示文字的样式表"""
        color = self.text_hint.name()
        return f"color: {color};"

    def get_secondary_style(self) -> str:
        """获取次级文字的样式表"""
        color = self.text_secondary.name()
        return f"color: {color};"

    def get_caption_style(self) -> str:
        """获取说明文字的样式表"""
        color = self.text_secondary.name()
        return f"font-size: 13px; color: {color};"


# ── 弹窗原生标题栏跟随应用主题 ─────────────────────────────────────────────
# QDialog 及其子类默认用系统原生标题栏，明暗跟随 Windows 系统设置而非本应用
# 主题（深色应用 + 系统浅色时，弹窗顶部是一条刺眼的白色标题栏）。主窗口
# MSFluentWindow 在 Win11 上通过 DWMWA_USE_IMMERSIVE_DARK_MODE 让系统标题栏
# 跟随 qfluentwidgets 主题，这里对弹窗沿用同一机制。


def _apply_native_titlebar_theme(dialog: QDialog, dark: bool) -> None:
    """把弹窗原生标题栏的明暗设为 ``dark``（仅 Windows）。

    系统不支持该属性（老 Win10 / 非 Windows）时调用失败，静默保持系统
    默认样式，与 qfluentwidgets 自身处理 DWM 调用的策略一致。
    """
    if sys.platform != "win32":
        return
    if not dialog.isWindow():
        # qfluentwidgets 的遮罩弹窗（MessageBoxBase，如字体选择器）是 QDialog
        # 子类，但 setWindowFlags(FramelessWindowHint) 丢弃了 Qt.Window 顶层
        # 标志，实际是宿主窗口内的子控件。对子控件调用 winId() 会强制创建
        # 原生子窗口，并连带要求 z 序在它之上的兄弟控件（导航条、页面栈等）
        # 也变原生；这些原生子窗口会截住主窗口边缘的鼠标消息，导致窗口
        # 无法拖拽边缘缩放。原生标题栏明暗只对真正的顶层窗口有意义。
        return
    try:
        hwnd = int(dialog.winId())
        if not hwnd:
            return
        import ctypes

        value = ctypes.c_int(1 if dark else 0)
        dwm = ctypes.windll.dwmapi
        size = ctypes.sizeof(value)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE（19041+）；旧 Win10 曾用未公开
        # 编号 19，先试 20 失败再试 19 兼容老系统。
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), size) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), size)
    except Exception:
        pass


class _DialogTitleBarThemeFilter(QObject):
    """共用一个应用级过滤器，处理控件首次样式、隐藏页补刷和弹窗标题栏。"""

    def __init__(self, theme_ref: Theme):
        super().__init__(theme_ref)
        self._theme = theme_ref

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.Paint:
            # A hidden widget can be rendered directly without receiving Show.
            if getattr(watched, "_sug_fluent_pending", False):
                self._theme._refresh_widget(watched)
            return False
        if kind in (QEvent.Type.Polish, QEvent.Type.Show) and isinstance(watched, QWidget):
            if kind == QEvent.Type.Polish:
                self._theme._prepare_widget(watched)
            elif self._theme._revision:
                self._theme._refresh_widget(watched)
        if kind in (QEvent.Type.Show, QEvent.Type.WinIdChange) and isinstance(watched, QDialog):
            _apply_native_titlebar_theme(watched, self._theme.is_dark)
        return False


class Theme(QObject):
    """主题管理器单例

    集成 qfluentwidgets 主题框架，支持运行时动态切换。
    监听系统主题变化，自动更新颜色方案。
    """

    changing = pyqtSignal()  # 宿主先更新选择器和强调色，再统一刷新 Fluent 样式
    changed = pyqtSignal()  # 主题变化信号
    editorColorsChanged = pyqtSignal()  # 编辑器色板变化，单独更换界面强调色时不触发

    _instance: Optional[Theme] = None

    def __new__(cls) -> Theme:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        super().__init__()
        self._initialized = True

        self._mode: ThemeMode = ThemeMode.AUTO
        self._colors: Optional[ThemeColors] = None
        self._system_is_dark: bool = False
        self._poll_timer: Optional[QTimer] = None
        self._is_win10: bool = self._detect_windows_version()
        self._revision = 0
        self._mode_revision = 0
        self._palette_customizer: Optional[Callable[[QPalette, bool], None]] = None
        self._titlebar_filter: Optional[_DialogTitleBarThemeFilter] = None

        # 检测初始系统主题
        self._detect_system_theme()

        # 启动时强制同步一次 QApplication palette，使其与解析出的主题一致。
        #
        # 必要性：qfluentwidgets 的 setTheme 只改自有控件的 QSS，不改 QPalette；
        # 而 Win10 上 Qt 平台层不会跟随系统深色模式自动写入暗色 palette（Win11
        # 才会，且通过 colorSchemeChanged → _reapply_win11_appearance 矫正）。
        # 若此处不主动同步，Win10 深色模式下 QDialog / QWidget 等依赖 palette
        # 渲染背景的容器仍保持浅色（Window=#f3f3f3、Base=#fff），而 qfluentwidgets
        # 深色 LineEdit/TextEdit 的背景是 6% 半透明白 + 白色文字，叠在浅色容器上
        # 就呈现「白底白字」无法使用。AUTO 模式下 mode setter 会因 mode 未变而
        # 提前 return，_apply_theme_change（含 _sync_app_palette）不会触发，故必须
        # 在此显式同步一次。
        self._sync_app_palette()

        # 启动时一并写入全局样式表，使无法被 Fluent 接管的原生滚动条
        # 在深色模式下也跟随主题。
        self._apply_global_qss()

        # 监听系统主题变化
        self._setup_system_theme_listener()

        # 弹窗原生标题栏跟随应用主题（应用级事件过滤器）
        self._setup_dialog_titlebar_sync()

    @staticmethod
    def _detect_windows_version() -> bool:
        """检测是否为 Windows 10。

        Returns:
            True 表示 Win10，False 表示 Win11 或非 Windows 系统。
        """
        if sys.platform != "win32":
            return False
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
            )
            build_str, _ = winreg.QueryValueEx(key, "CurrentBuildNumber")
            winreg.CloseKey(key)
            build = int(build_str)
            # Win10: 10240-22000, Win11: >= 22000
            return build < 22000
        except Exception:
            return False

    def _detect_system_theme(self) -> None:
        """检测系统主题"""
        if sys.platform == "win32":
            try:
                import winreg
                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
                )
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                winreg.CloseKey(key)
                self._system_is_dark = (value == 0)
            except Exception:
                self._system_is_dark = False
        else:
            app = QApplication.instance()
            if app:
                palette = app.palette()
                bg = palette.color(QPalette.ColorRole.Window)
                self._system_is_dark = (bg.lightness() < 128)
            else:
                self._system_is_dark = False

    def _setup_system_theme_listener(self) -> None:
        """设置系统主题变化监听器"""
        app = QApplication.instance()
        if not app:
            return

        # Qt 6.5+ 支持 colorSchemeChanged 信号（Win11 上有效）
        connected = False
        try:
            app.styleHints().colorSchemeChanged.connect(self._on_system_theme_changed)
            connected = True
        except AttributeError:
            pass

        # Win10 上 colorSchemeChanged 不触发，使用定时器轮询
        if self._is_win10 or not connected:
            self._start_polling()

    def _setup_dialog_titlebar_sync(self) -> None:
        """安装弹窗标题栏主题过滤器（幂等）。

        QApplication 尚未创建（如无 GUI 的测试进程先 import 本模块）时
        本次跳过，待下一次 ``_apply_theme_change`` / ``_sync_dialog_titlebar_theme``
        再补装。
        """
        if self._titlebar_filter is not None:
            return
        app = QApplication.instance()
        if not app:
            return
        self._titlebar_filter = _DialogTitleBarThemeFilter(self)
        observe_app_events(
            app, self._titlebar_filter,
            (QEvent.Type.Polish, QEvent.Type.Show, QEvent.Type.Paint, QEvent.Type.WinIdChange),
        )

    def _sync_dialog_titlebar_theme(self) -> None:
        """只更新可见弹窗。隐藏弹窗在 Show 时同步，避免提前创建原生窗口。"""
        self._setup_dialog_titlebar_sync()
        app = QApplication.instance()
        if not app:
            return
        dark = self.is_dark
        for widget in app.topLevelWidgets():
            if isinstance(widget, QDialog) and widget.isVisible():
                _apply_native_titlebar_theme(widget, dark)

    def _start_polling(self) -> None:
        """启动定时器轮询系统主题（Win10 兼容方案）"""
        if self._poll_timer is not None:
            return
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2000)  # 每 2 秒检查一次
        self._poll_timer.timeout.connect(self._poll_system_theme)
        self._poll_timer.start()
        # 应用所有窗口都隐藏/最小化时没人看主题，停掉轮询省电；重新可见时
        # 先补一次检测再恢复（窗口可见但失焦不降频——用户可能分屏使用）
        throttle = background_throttle()
        if throttle is not None:
            throttle.visibility_maybe_changed.connect(
                self._on_ui_visibility_maybe_changed
            )
            # 接入时立即校正一次：轮询可能在全部窗口隐藏的状态下启动
            # （如嵌入宿主隐藏 SUG 后才初始化主题监听），不能等下一次
            # 可见性事件才停
            self._on_ui_visibility_maybe_changed()

    def _on_ui_visibility_maybe_changed(self) -> None:
        """应用可见性变化：全部窗口隐藏时暂停系统主题轮询，恢复可见补测。"""
        timer = self._poll_timer
        if timer is None:
            return
        throttle = background_throttle()
        if throttle is not None and throttle.is_visible:
            if not timer.isActive():
                self._poll_system_theme()
            timer.start()
        else:
            timer.stop()

    def _poll_system_theme(self) -> None:
        """轮询检测系统主题变化"""
        if self._mode != ThemeMode.AUTO:
            return

        old_dark = self._system_is_dark
        self._detect_system_theme()

        if old_dark != self._system_is_dark:
            self._apply_theme_change()

    def _on_system_theme_changed(self, scheme: Qt.ColorScheme) -> None:
        """系统主题变化回调（Win11 colorSchemeChanged 信号）

        AUTO 模式：跟随系统切换应用主题。
        LIGHT/DARK 强制模式：qfluentwidgets 内部也连接了 colorSchemeChanged，
        其 lazy 更新会在下一个 singleShot(0) 触发。用 double-singleShot(0)
        确保在那之后再重新强制我们的主题外观（标题栏 + 窗口背景色）。
        """
        old_dark = self._system_is_dark
        self._system_is_dark = scheme == Qt.ColorScheme.Dark
        if self._mode != ThemeMode.AUTO:
            QTimer.singleShot(0, lambda: QTimer.singleShot(0, self._reapply_win11_appearance))
        elif old_dark != self._system_is_dark:
            self._apply_theme_change()

    def set_palette_customizer(self, customizer: Optional[Callable[[QPalette, bool], None]]) -> None:
        """Let the embedding host adjust roles before Qt broadcasts PaletteChange."""
        if self._palette_customizer is not customizer:
            self._palette_customizer = customizer
            self._sync_app_palette()

    def _sync_app_palette(self) -> None:
        """强制 QApplication palette 与当前主题一致。

        系统主题改变时，Qt 平台层会自动更新 QApplication.palette()，导致
        所有依赖 palette 渲染的控件（QListWidget、autoFillBackground=True 的
        QWidget 等）跟随系统主题变化。通过强制覆盖 palette，确保强制主题
        模式下外观正确。在 AUTO 模式中也调用，保证 palette 始终与
        qfluentwidgets 主题保持一致。
        """
        app = QApplication.instance()
        if not app:
            return
        palette = QPalette()
        if self.is_dark:
            palette.setColor(QPalette.ColorRole.Window,          QColor(32, 32, 32))
            palette.setColor(QPalette.ColorRole.WindowText,      QColor(255, 255, 255))
            palette.setColor(QPalette.ColorRole.Base,            QColor(25, 25, 25))
            palette.setColor(QPalette.ColorRole.AlternateBase,   QColor(45, 45, 45))
            palette.setColor(QPalette.ColorRole.Text,            QColor(255, 255, 255))
            palette.setColor(QPalette.ColorRole.BrightText,      QColor(255, 255, 255))
            palette.setColor(QPalette.ColorRole.Button,          QColor(45, 45, 45))
            palette.setColor(QPalette.ColorRole.ButtonText,      QColor(255, 255, 255))
            palette.setColor(QPalette.ColorRole.Highlight,       QColor(42, 130, 218))
            palette.setColor(QPalette.ColorRole.HighlightedText, QColor(0, 0, 0))
            palette.setColor(QPalette.ColorRole.ToolTipBase,     QColor(45, 45, 45))
            palette.setColor(QPalette.ColorRole.ToolTipText,     QColor(255, 255, 255))
            palette.setColor(QPalette.ColorRole.Link,            QColor(42, 130, 218))
            palette.setColor(QPalette.ColorRole.Mid,             QColor(60, 60, 60))
            palette.setColor(QPalette.ColorRole.Dark,            QColor(20, 20, 20))
        else:
            palette.setColor(QPalette.ColorRole.Window,          QColor(243, 243, 243))
            palette.setColor(QPalette.ColorRole.WindowText,      QColor(0, 0, 0))
            palette.setColor(QPalette.ColorRole.Base,            QColor(255, 255, 255))
            palette.setColor(QPalette.ColorRole.AlternateBase,   QColor(233, 231, 227))
            palette.setColor(QPalette.ColorRole.Text,            QColor(0, 0, 0))
            palette.setColor(QPalette.ColorRole.BrightText,      QColor(0, 0, 0))
            palette.setColor(QPalette.ColorRole.Button,          QColor(240, 240, 240))
            palette.setColor(QPalette.ColorRole.ButtonText,      QColor(0, 0, 0))
            palette.setColor(QPalette.ColorRole.Highlight,       QColor(0, 103, 192))
            palette.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
            palette.setColor(QPalette.ColorRole.ToolTipBase,     QColor(255, 255, 220))
            palette.setColor(QPalette.ColorRole.ToolTipText,     QColor(0, 0, 0))
            palette.setColor(QPalette.ColorRole.Link,            QColor(0, 0, 255))
            palette.setColor(QPalette.ColorRole.Mid,             QColor(160, 160, 160))
            palette.setColor(QPalette.ColorRole.Dark,            QColor(160, 160, 160))
        if self._palette_customizer is not None:
            self._palette_customizer(palette, self.is_dark)
        app.setPalette(palette)

    def _build_global_qss(self) -> str:
        """构建应用级全局样式表，仅针对 qfluentwidgets 无法接管的原生 Qt 控件。

        qfluentwidgets 通过 **逐控件** setStyleSheet 应用样式，其优先级高于
        application 级样式表；因此这里用 ``app.setStyleSheet`` 设置的全局规则
        只会命中没有自管理 QSS 的原生控件，不会污染任何 Fluent 控件。

        QScrollBar：timeline / karaoke 预览把它当作独立数值滑条使用（自定义
        range/value），而 Fluent ScrollBar 必须依附 QAbstractScrollArea，无法直接替换。
        QToolTip / QHeaderView：Windows 10 的原生样式不会可靠采用 ToolTipBase、
        ToolTipText 及表头 palette role，因此需要 QSS 兜底，避免深色模式下仍显示白底。
        其余原生控件（QGroupBox / QMessageBox / QDialogButtonBox 按钮等）已统一改用
        Fluent 控件接管，不在此处理。
        """
        # 两套规则只安装一次。替换 QApplication QSS 会沿每层父子关系重复
        # 发送 StyleChange；即使只改一个滚动条颜色也会波及所有隐藏页面。
        return """
        QToolTip {
            color: #000000;
            background-color: #FFFFDC;
            border: 1px solid #A0A0A0;
            padding: 4px;
        }
        QToolTip[sugDark="true"] {
            color: #FFFFFF;
            background-color: #2D2D2D;
            border-color: #555555;
        }
        QHeaderView::section {
            color: #333333;
            background-color: #F0F0F0;
            border: none;
            border-right: 1px solid #DDDDDD;
            border-bottom: 1px solid #DDDDDD;
            padding: 4px;
        }
        QHeaderView::section:hover { background-color: #E5E5E5; }
        QHeaderView[sugDark="true"]::section {
            color: #CCCCCC;
            background-color: #2D2D2D;
            border-right: 1px solid #3E3E3E;
            border-bottom: 1px solid #3E3E3E;
        }
        QHeaderView[sugDark="true"]::section:hover { background-color: #3E3E3E; }
        QScrollBar:vertical, QScrollBar:horizontal {
            background: transparent;
            border: none;
        }
        QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
            background: rgba(0, 0, 0, 0.28);
            border-radius: 4px;
        }
        QScrollBar::handle:vertical { min-height: 24px; }
        QScrollBar::handle:horizontal { min-width: 24px; }
        QScrollBar::handle:hover { background: rgba(0, 0, 0, 0.45); }
        QScrollBar[sugDark="true"]::handle { background: rgba(255, 255, 255, 0.28); }
        QScrollBar[sugDark="true"]::handle:hover { background: rgba(255, 255, 255, 0.45); }
        QScrollBar::add-line, QScrollBar::sub-line {
            width: 0px; height: 0px; background: none; border: none;
        }
        QScrollBar::add-page, QScrollBar::sub-page { background: none; }
        """

    def _apply_global_qss(self) -> None:
        """把全局样式表写入 QApplication（覆盖原生控件，不影响 Fluent 控件）。"""
        app = QApplication.instance()
        if not app:
            return
        app.setStyleSheet(self._build_global_qss())

    def _apply_theme_change(self, *, accent_only: bool = False) -> None:
        """应用主题变更（统一入口）"""
        if not accent_only:
            self._invalidate()
        if self._titlebar_filter is None:
            # 有些嵌入宿主在 QApplication 构造前已导入 theme。
            self._apply_global_qss()
            self._setup_system_theme_listener()
            self._setup_dialog_titlebar_sync()
        self._revision += 1
        if not accent_only:
            self._mode_revision = self._revision
        self.changing.emit()
        self._sync_app_palette()
        self._apply_qfluentwidgets_theme(accent_only=accent_only)
        self._refresh_visible_widgets()
        if not accent_only:
            self._sync_dialog_titlebar_theme()
            self.editorColorsChanged.emit()
        self.changed.emit()

    def refresh_accent(self) -> None:
        """Refresh the host UI accent without changing mode or editor colors."""
        self._apply_theme_change(accent_only=True)

    def _reapply_win11_appearance(self) -> None:
        """系统覆盖强制模式时恢复调色板和原生外观，不重复通知业务界面。"""
        if self._mode == ThemeMode.AUTO:
            return
        self._sync_app_palette()
        self._revision += 1
        self._mode_revision = self._revision
        self._apply_qfluentwidgets_theme(restore=True)
        self._refresh_visible_widgets()
        self._sync_dialog_titlebar_theme()

    @property
    def mode(self) -> ThemeMode:
        return self._mode

    @mode.setter
    def mode(self, value: ThemeMode) -> None:
        if self._mode == value:
            return
        was_dark = self.is_dark
        self._mode = value
        if value == ThemeMode.AUTO and self._is_win10:
            self._detect_system_theme()
        if self.is_dark != was_dark or self._titlebar_filter is None:
            self._apply_theme_change()
        else:
            # 在系统和固定模式之间切换，即使明暗相同也重新确认原生标题栏。
            self._sync_dialog_titlebar_theme()

    @property
    def is_dark(self) -> bool:
        """当前是否为深色模式"""
        if self._mode == ThemeMode.AUTO:
            return self._system_is_dark
        return self._mode == ThemeMode.DARK

    @property
    def colors(self) -> ThemeColors:
        """获取当前颜色方案"""
        if self._colors is None:
            self._colors = ThemeColors(self.is_dark)
        return self._colors

    def _invalidate(self) -> None:
        """清除颜色缓存"""
        self._colors = None

    def _apply_qfluentwidgets_theme(self, *, restore: bool = False, accent_only: bool = False) -> None:
        from qfluentwidgets import Theme as QfwTheme, qconfig
        from qfluentwidgets.common.style_sheet import renderQss, styleSheetManager

        target = QfwTheme.DARK if self.is_dark else QfwTheme.LIGHT
        if not restore or qconfig.theme != target:
            accent_only = accent_only and qconfig.theme == target
            if not accent_only:
                qconfig.set(qconfig.themeMode, target, save=False)
            # setTheme(lazy=True) 会把已登记的组合样式再次包入组合，随切换次数
            # 累积。只读取既有 source。隐藏控件的待刷新标志放在 Python 侧，
            # 避免第一次切换时给数千个控件逐个派发 DynamicPropertyChange。
            # The composed content includes per-widget overrides. Cache only
            # for this pass so later font and accent changes take effect.
            rendered: dict[str, str] = {}
            for widget, source in list(styleSheetManager.items()):
                if sip.isdeleted(widget):
                    styleSheetManager.deregister(widget)
                elif widget.isVisible():
                    dirty = widget.property("dirty-qss")
                    raw = source.content(target)
                    if (accent_only and not dirty and not getattr(widget, "_sug_fluent_pending", False)
                            and "--ThemeColor" not in raw):
                        continue
                    widget._sug_fluent_pending = False
                    if dirty:
                        widget.setProperty("dirty-qss", False)
                    if raw not in rendered:
                        rendered[raw] = renderQss(raw)
                    self._set_fluent_qss(widget, rendered[raw])
                else:
                    widget._sug_fluent_pending = True
        # MSFluentWindow 在此重新同步 Mica。
        if not accent_only:
            qconfig.themeChangedFinished.emit()

    def _set_fluent_qss(self, widget: QWidget, qss: str) -> None:
        if widget.styleSheet() != qss:
            # Qt repolishes the widget itself on setStyleSheet. Set selectors
            # first and let the visible walk skip that second polish.
            self._prepare_widget(widget)
            widget.setStyleSheet(qss)

    def _prepare_widget(self, widget: QWidget) -> None:
        widget._sug_theme_revision = self._revision
        if isinstance(widget, (QHeaderView, QScrollBar)) or widget.inherits("QTipLabel"):
            widget.setProperty("sugDark", self.is_dark)

    def _refresh_widget(self, widget: QWidget) -> None:
        # 在 Show 时先于局部样式处理待更新的 Fluent QSS，避免首帧 Paint
        # 内改写父控件样式，或覆盖业务控件刚写入的配色。
        dirty = widget.property("dirty-qss")
        if dirty or getattr(widget, "_sug_fluent_pending", False):
            from qfluentwidgets.common.style_sheet import getStyleSheet, styleSheetManager

            widget._sug_fluent_pending = False
            if dirty:
                widget.setProperty("dirty-qss", False)
            if widget in styleSheetManager.widgets:
                qss = getStyleSheet(styleSheetManager.source(widget))
                self._set_fluent_qss(widget, qss)
        previous = getattr(widget, "_sug_theme_revision", -1)
        if previous == self._revision:
            return
        if previous >= self._mode_revision:
            widget._sug_theme_revision = self._revision
            # Palette changes stop at QSS boundaries. Progress chunks also
            # cache palette(accent) in the style until polished again.
            QApplication.sendEvent(widget, QEvent(QEvent.Type.ApplicationPaletteChange))
            if not isinstance(widget, QProgressBar):
                widget.update()
                return
        else:
            self._prepare_widget(widget)
        if (
            widget.testAttribute(Qt.WidgetAttribute.WA_StyleSheetTarget)
            or isinstance(widget, (QHeaderView, QScrollBar))
            or widget.inherits("QTipLabel")
        ):
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
        else:
            # Qt stops palette propagation at stylesheet boundaries, even for
            # plain descendants. Resolve inherited roles without reparsing QSS.
            QApplication.sendEvent(widget, QEvent(QEvent.Type.ApplicationPaletteChange))
        widget.update()

    def _refresh_visible_widgets(self) -> None:
        """父控件先更新。隐藏子树在 Show 时补齐，期间不嵌套事件循环。"""
        app = QApplication.instance()
        if not app:
            return
        pending = list(app.topLevelWidgets())
        while pending:
            widget = pending.pop()
            if sip.isdeleted(widget) or not widget.isVisible():
                continue
            self._refresh_widget(widget)
            pending.extend(child for child in widget.findChildren(
                QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
            ) if not child.isWindow())

    def refresh(self) -> None:
        """刷新主题（重新检测系统主题）"""
        self._detect_system_theme()
        self._apply_theme_change()

    def __getattr__(self, name: str):
        """代理 ThemeColors 的属性访问"""
        if name.startswith('_') or name in ('changed', 'mode', 'is_dark', 'colors',
                                              'refresh',
                                              '_invalidate', '_apply_qfluentwidgets_theme',
                                              '_detect_system_theme', '_setup_system_theme_listener',
                                              '_on_system_theme_changed', '_apply_theme_change',
                                              '_start_polling', '_poll_system_theme',
                                              '_detect_windows_version'):
            raise AttributeError(name)
        return getattr(self.colors, name)


def _patch_round_menu() -> None:
    """统一修正所有 RoundMenu（含 ComboBoxMenu 子类）的阴影与动画行为。

    缩小默认阴影的透明光晕，保留调用方选择的上下方向。位移和透明度
    同时到位，系统或调用方关闭动效时直接显示终态。

    同时修复 MSFluentWindow 页面切换后点击下拉菜单时 Qt 报警
    "QWidgetWindow(StackedWidgetClassWindow) must be a top level window"。
    根因：PopUpAniStackedWidget 在页面切换动画期间可能获得杂散原生窗口句柄，
    导致 RoundMenu 弹窗解析 transient parent 时走到错误的 QWidgetWindow。
    修复：在 exec 前对按钮所在顶层窗口调用 winId()，强制 Qt 理顺窗口父子链。

    详见 qfluentwidgets PopUpAniStackedWidget.setCurrentIndex 中对子 widget
    pos 属性的 QPropertyAnimation，该动画可能在页面显隐切换后使中间层
    QStackedWidget 持有不应存在的原生窗口句柄。
    """
    try:
        from PyQt6 import sip
        from PyQt6.QtCore import QEasingCurve, QPoint
        from qfluentwidgets import MenuAnimationType, RoundMenu

        _orig_init = RoundMenu.__init__
        _orig_exec = RoundMenu.exec
        _orig_hide = RoundMenu.hideEvent
        _orig_set_style = RoundMenu.setStyle

        def _set_style(self, style):
            # RoundMenu creates a private Fusion style in __init__. setStyle
            # only retains a Python reference. GC can clear it between
            # deleteLater() and the last native Polish/FontChange event.
            if (getattr(self, "_sug_creating_menu", False) and style is not None
                    and sip.ispyowned(style) and style.parent() is None):
                style.setParent(self)
            _orig_set_style(self, style)

        def _slim_init(self, *args, **kwargs):
            self._sug_creating_menu = True
            try:
                _orig_init(self, *args, **kwargs)
            finally:
                self._sug_creating_menu = False
            self.setShadowEffect(blurRadius=2, offset=(0, 1))
            self.hBoxLayout.setContentsMargins(1, 1, 1, 2)

        def _menu_exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):  # noqa: N803
            from strange_uta_game.frontend.ui_motion import can_animate

            # 页面切换后 QStackedWidget 可能持有杂散原生窗口句柄，
            # 导致弹窗 transient parent 检查时 Qt 报警。
            # 提前 pin 顶层窗口的原生句柄，强制理顺窗口父子链。
            try:
                parent = self.parent()
                if parent is not None:
                    top = parent.window()
                    if top is not None:
                        top.winId()
            except Exception:
                pass
            upward = aniType in (MenuAnimationType.PULL_UP, MenuAnimationType.FADE_IN_PULL_UP)
            if upward:
                # Fluent 1.11.2 的上拉落点包含 15 px 的阴影补偿，换成紧凑边距。
                pos = pos - QPoint(0, 15 - self.hBoxLayout.contentsMargins().bottom())
            effect = MenuAnimationType.FADE_IN_PULL_UP if upward else MenuAnimationType.FADE_IN_DROP_DOWN
            _orig_exec(self, pos, ani=ani, aniType=effect)
            manager = self.aniManager
            # 此版 Fluent 的 exec 忽略 ani 参数，仅凭 aniType 创建动画。
            if not ani or aniType == MenuAnimationType.NONE or not can_animate(self):
                manager.aniGroup.setCurrentTime(manager.aniGroup.duration())
                return
            for motion in (manager.ani, manager.opacityAni):
                motion.setDuration(120)
                motion.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _menu_hide(self, event):
            # ComboBoxMenu 关闭后会销毁 view，先停掉仍会更新 viewport 的动画。
            group = getattr(getattr(self, "aniManager", None), "aniGroup", None)
            if group is not None:
                group.stop()
            _orig_hide(self, event)

        RoundMenu.setStyle = _set_style
        RoundMenu.__init__ = _slim_init
        RoundMenu.exec = _menu_exec
        RoundMenu.hideEvent = _menu_hide
    except Exception:
        pass


def _patch_tool_tip() -> None:
    """统一修正 Fluent ToolTip（fluent_tooltips 悬停提示）的透明光晕。

    qfluentwidgets 默认（与 RoundMenu 默认光晕同源）：
    - shadowEffect blurRadius=25、offset=(0,5)
    - 窗口布局 margins=(12,8,12,12)
      → 提示框周围形成 8-12px 的透明光晕区域

    修正为与 _patch_round_menu 一致的紧凑阴影：
    - blurRadius=2、offset=(0,1)、margins=(1,1,1,2)

    直接 patch ToolTip.__init__：ToolTipFilter（含 ItemViewToolTip 子类）
    在运行时才创建提示实例，改类本身即可让全应用生效，
    与 _patch_round_menu patch RoundMenu.__init__ 的方式对称。
    """
    try:
        from PyQt6.QtCore import QEasingCurve
        from PyQt6.QtWidgets import QStyle
        from qfluentwidgets.components.widgets.tool_tip import ToolTip
        _orig_init = ToolTip.__init__

        def _slim_init(self, *args, **kwargs):
            _orig_init(self, *args, **kwargs)
            self.shadowEffect.setBlurRadius(2)
            self.shadowEffect.setOffset(0, 1)
            self.layout().setContentsMargins(1, 1, 1, 2)
            animate = self.style().styleHint(QStyle.StyleHint.SH_Widget_Animate, None, self)
            self.opacityAni.setDuration(100 if animate else 0)
            self.opacityAni.setEasingCurve(QEasingCurve.Type.InOutSine)

        ToolTip.__init__ = _slim_init
    except Exception:
        pass


def _patch_editable_combobox_disconnect() -> None:
    """修复 EditableComboBox 的通配符 disconnect 警告。

    原始 __init__ 末尾调用 self.clearButton.disconnect()（无参数 = 通配符），
    会把 StyleSheetManager 在 clearButton.destroyed 上注册的清理 lambda 也断开，
    触发 Qt 的「wildcard call disconnects from destroyed signal」警告。
    改为只断开 clicked→self.clear 这条具体连接即可。
    """
    try:
        from qfluentwidgets import EditableComboBox
        from qfluentwidgets.components.widgets.line_edit import LineEdit, LineEditButton
        from qfluentwidgets import FluentIcon as FIF
        from PyQt6.QtCore import Qt

        def _fixed_init(self, parent=None):
            # 等价于原始 super().__init__(parent=parent)：
            # 经 MRO 链依次触发 LineEdit / QLineEdit / QWidget / ComboBoxBase 的初始化
            LineEdit.__init__(self, parent=parent)

            self.dropButton = LineEditButton(FIF.ARROW_DOWN, self)
            self.setTextMargins(0, 0, 29, 0)
            self.dropButton.setFixedSize(30, 25)
            self.hBoxLayout.addWidget(self.dropButton, 0, Qt.AlignmentFlag.AlignRight)

            self.dropButton.clicked.connect(self._toggleComboMenu)
            self.textChanged.connect(self._onComboTextChanged)
            self.returnPressed.connect(self._onReturnPressed)

            # FIX：只断开 clicked→clear 这条连接，避免通配符误伤 destroyed 信号
            try:
                self.clearButton.clicked.disconnect(self.clear)
            except TypeError:
                pass
            self.clearButton.clicked.connect(self._onClearButtonClicked)

        EditableComboBox.__init__ = _fixed_init
    except Exception:
        pass


_patch_round_menu()
_patch_tool_tip()
_patch_editable_combobox_disconnect()

# 全局单例
theme = Theme()
