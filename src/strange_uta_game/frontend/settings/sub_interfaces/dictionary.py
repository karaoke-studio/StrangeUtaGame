"""读音词典子页面。

设置卡片布局
------------
1. "自定义读音"（本地词典编辑入口）
2. "启用网络词典"（SwitchSettingCard，即时落盘 ``config.json``）
3. "网络词典管理"（按钮 → :class:`NetworkDictionaryDialog`）
4. "字典源优先级"（按钮 → :class:`PriorityOrderDialog`，每次打开重新加载源列表）
5. "根据用户词典给片假名标注英文"（SwitchSettingCard）

数据流（防失联）
----------------
* 优先级对话框每次 ``_on_open_priority_order`` 时调用 ``load_network_dictionary()``
  → 反映管理对话框中刚添加的源 / `ensure_builtin_sources` 新追加的内置源。
* 管理对话框 accept 后，会调用 ``save_network_dictionary``，并把可能的新增 id
  自动补到 ``source_order`` 末尾再回写。
"""

from __future__ import annotations

from typing import Any, Dict, List

from PyQt6.QtCore import Qt, QThread, QTimer
from PyQt6.QtGui import QFont
from strange_uta_game.frontend.font_utils import ui_font
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtGui import QIntValidator
from strange_uta_game.frontend.window_sizing import fit_min_size
from qfluentwidgets import (
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SettingCard,
    SettingCardGroup,
)

from ..cards import SwitchSettingCard
from ..dictionary_dialog import DictionaryEditDialog
from ..network_dictionary_dialog import NetworkDictionaryDialog
from .base import SubSettingInterface


_LOCAL_ID = "local"


class PriorityOrderDialog(QDialog):
    """字典源优先级编辑对话框。

    输入 ``sources`` 与 ``source_order``，UI 表现为可上下移的列表（含 sentinel
    "本地词典"）；``确定`` 后通过 :meth:`get_order` 取新顺序。

    显式接收源列表而非自己 load —— 这样调用方负责"每次打开都取最新数据"，
    避免对话框生命周期内 stale 数据问题。
    """

    def __init__(
        self,
        sources: List[Dict[str, Any]],
        source_order: List[str],
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(self.tr("字典源优先级"))
        fit_min_size(self, 420, 360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title = QLabel(self.tr("字典源优先级"))
        title.setFont(ui_font(14))
        layout.addWidget(title)

        desc = QLabel(self.tr(
            "lookup 时按下方顺序自顶向下遍历各字典源，每源内按 entries 自顶向下首个命中即停。\n"
            "📒 本地词典 sentinel 代表 dictionary.json；其他项对应网络源。"
        ))
        desc.setFont(ui_font(10))
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self._list = QListWidget(self)
        layout.addWidget(self._list, 1)

        # 数据准备：sources -> id->name；source_order 补全缺失 id；保证 local 存在
        id_to_name = {s.get("id"): s.get("name", s.get("id", "")) for s in (sources or [])}
        id_to_name[_LOCAL_ID] = self.tr("📒 本地词典")
        order = list(source_order or [_LOCAL_ID])
        for s in sources or []:
            sid = s.get("id")
            if sid and sid not in order:
                order.append(sid)
        if _LOCAL_ID not in order:
            order.insert(0, _LOCAL_ID)
        # 去除孤儿 id（既不是 local 也不在 sources 表中）
        valid_ids = {_LOCAL_ID} | {s.get("id") for s in (sources or []) if s.get("id")}
        order = [sid for sid in order if sid in valid_ids]

        for sid in order:
            item = QListWidgetItem(id_to_name.get(sid, sid))
            item.setData(Qt.ItemDataRole.UserRole, sid)
            self._list.addItem(item)
        if self._list.count() > 0:
            self._list.setCurrentRow(0)

        btn_row = QHBoxLayout()
        btn_up = PushButton(self.tr("上移"), self)
        btn_up.clicked.connect(lambda: self._move(-1))
        btn_dn = PushButton(self.tr("下移"), self)
        btn_dn.clicked.connect(lambda: self._move(+1))
        btn_row.addWidget(btn_up)
        btn_row.addWidget(btn_dn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        ok_row = QHBoxLayout()
        btn_ok = PrimaryPushButton(self.tr("确定"), self)
        btn_ok.clicked.connect(self.accept)
        btn_cancel = PushButton(self.tr("取消"), self)
        btn_cancel.clicked.connect(self.reject)
        ok_row.addStretch()
        ok_row.addWidget(btn_ok)
        ok_row.addWidget(btn_cancel)
        layout.addLayout(ok_row)

    def _move(self, delta: int) -> None:
        row = self._list.currentRow()
        if row < 0:
            return
        new_row = row + delta
        if not (0 <= new_row < self._list.count()):
            return
        item = self._list.takeItem(row)
        self._list.insertItem(new_row, item)
        self._list.setCurrentRow(new_row)

    def get_order(self) -> List[str]:
        return [
            self._list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self._list.count())
        ]


class DictionarySubInterface(SubSettingInterface):
    def __init__(self, parent=None, *, defer_cards=False):
        super().__init__(parent)
        self._settings_ref = None
        # 更新间隔变更的延迟应用标记（防抖：连续快速调整只应用最后一次）
        self._interval_apply_pending = False
        if not defer_cards:
            for _ in self.build_cards():
                pass

    def build_cards(self):
        tr = self.tr
        g = SettingCardGroup(tr("读音词典"), self.scrollWidget)
        self._tr_register(g, title_source="读音词典")

        # 1. 本地词典
        dict_card = SettingCard(FIF.DICTIONARY, tr("自定义读音"),
            tr("固定特定词汇的注音读法（最长匹配优先）"), g)
        self._tr_register(dict_card, title_source="自定义读音",
            content_source="固定特定词汇的注音读法（最长匹配优先）")
        self.btn_open_dict = PushButton(tr("编辑词典"), dict_card)
        self._tr_register_text(self.btn_open_dict, "setText", "编辑词典")
        self.btn_open_dict.setFont(ui_font(10))
        self.btn_open_dict.clicked.connect(self._on_open_dictionary)
        dict_card.hBoxLayout.addWidget(self.btn_open_dict, 0, Qt.AlignmentFlag.AlignRight)
        dict_card.hBoxLayout.addSpacing(16)
        self.dict_card = dict_card

        # 2. 网络词典总开关
        self.card_network_enabled = self._tr_register(
            SwitchSettingCard(
                FIF.CLOUD, tr("启用网络词典"),
                tr("开启后注音时叠加网络词典源的条目（按优先级链）；关闭则仅使用本地词典。"),
                parent=g),
            title_source="启用网络词典",
            content_source="开启后注音时叠加网络词典源的条目（按优先级链）；关闭则仅使用本地词典。")

        # 3. 网络词典管理
        net_card = SettingCard(FIF.CLOUD_DOWNLOAD, tr("网络词典管理"),
            tr("管理网络词典源（含 RL 官方 )，可添加自定义 URL、查看条目"), g)
        self._tr_register(net_card, title_source="网络词典管理",
            content_source="管理网络词典源（含 RL 官方 )，可添加自定义 URL、查看条目")
        self.btn_open_net = PushButton(tr("管理网络词典"), net_card)
        self._tr_register_text(self.btn_open_net, "setText", "管理网络词典")
        self.btn_open_net.setFont(ui_font(10))
        self.btn_open_net.clicked.connect(self._on_open_network_dictionary)
        net_card.hBoxLayout.addWidget(self.btn_open_net, 0, Qt.AlignmentFlag.AlignRight)
        net_card.hBoxLayout.addSpacing(16)
        self.net_card = net_card

        # 3b. 网络源自动更新开关
        yield
        self.card_auto_update_enabled = self._tr_register(
            SwitchSettingCard(
                FIF.SYNC, tr("启用网络源自动更新"),
                tr("应用启动时检查所有启用的网络源是否到期，到期则后台自动拉取"),
                parent=g),
            title_source="启用网络源自动更新",
            content_source="应用启动时检查所有启用的网络源是否到期，到期则后台自动拉取")

        # 3c. 自动更新间隔（LineEdit 数字输入 + ComboBox 内嵌到 SettingCard）
        interval_card = SettingCard(FIF.DATE_TIME, tr("网络源自动更新间隔"),
            tr("距上次自动同步超过此间隔后，下次启动触发后台拉取"), g)
        self._tr_register(interval_card, title_source="网络源自动更新间隔",
            content_source="距上次自动同步超过此间隔后，下次启动触发后台拉取")
        self._interval_edit = LineEdit(interval_card)
        self._interval_edit.setMinimumWidth(120)
        self._interval_edit.setPlaceholderText(tr("数值"))
        self._tr_register_text(self._interval_edit, "setPlaceholderText", "数值")
        self._interval_edit.setValidator(QIntValidator(1, 9999, self._interval_edit))
        self._interval_edit.setClearButtonEnabled(False)
        self._interval_combo = ComboBox(interval_card)
        # 显示文本 ↔ 内部 unit key
        self._UNIT_LABELS = [(tr("周"), "week"), (tr("天"), "day"), (tr("小时"), "hour")]
        for label, _key in self._UNIT_LABELS:
            self._interval_combo.addItem(label)
        self._interval_combo.setMinimumWidth(90)
        interval_card.hBoxLayout.addWidget(self._interval_edit, 0, Qt.AlignmentFlag.AlignRight)
        interval_card.hBoxLayout.addSpacing(8)
        interval_card.hBoxLayout.addWidget(self._interval_combo, 0, Qt.AlignmentFlag.AlignRight)
        interval_card.hBoxLayout.addSpacing(16)
        self.interval_card = interval_card

        # 4. 字典源优先级（按钮卡片 → 打开 PriorityOrderDialog）
        prio_card = SettingCard(FIF.ALIGNMENT, tr("字典源优先级"),
            tr("调整本地词典与各网络源的全局优先级（自顶向下递减）"), g)
        self._tr_register(prio_card, title_source="字典源优先级",
            content_source="调整本地词典与各网络源的全局优先级（自顶向下递减）")
        self.btn_open_prio = PushButton(tr("编辑优先级"), prio_card)
        self._tr_register_text(self.btn_open_prio, "setText", "编辑优先级")
        self.btn_open_prio.setFont(ui_font(10))
        self.btn_open_prio.clicked.connect(self._on_open_priority_order)
        prio_card.hBoxLayout.addWidget(self.btn_open_prio, 0, Qt.AlignmentFlag.AlignRight)
        prio_card.hBoxLayout.addSpacing(16)
        self.prio_card = prio_card

        # 5. 片假名标注英文开关
        yield
        self.card_annotate_katakana_with_english = self._tr_register(
            SwitchSettingCard(
                FIF.LANGUAGE, tr("根据用户词典给片假名标注英文"),
                tr("开启后，用户词典中纯片假名词条或读音为英文的词条将被应用；关闭时拦截这类词条"),
                parent=g),
            title_source="根据用户词典给片假名标注英文",
            content_source="开启后，用户词典中纯片假名词条或读音为英文的词条将被应用；关闭时拦截这类词条")

        g.addSettingCard(self.dict_card)
        g.addSettingCard(self.card_network_enabled)
        g.addSettingCard(self.net_card)
        g.addSettingCard(self.card_auto_update_enabled)
        g.addSettingCard(self.interval_card)
        g.addSettingCard(self.prio_card)
        g.addSettingCard(self.card_annotate_katakana_with_english)
        self.expandLayout.addWidget(g)

        yield
        self._init_llm_ui()

    _LLM_DESC = ("开启后注音改用 LLM（整首一次发送、保留上下文），跳过 WinRT/Sudachi/pykakasi；"
                 "请求失败时自动回退本地引擎。")
    _LLM_PROVIDER_DESC = ("选择服务商的接口形态：Chat Completions 覆盖大多数（含本地 Ollama/LM Studio）；"
                          "Anthropic 用 /v1/messages；Responses 用 /v1/responses（OpenAI 新接口）")

    def _register_literal_class_constants_for_extractor(self):
        """class 级常量 .ts 抽取器拿不到字面参数；这里显式 self.tr 一遍
        每个长描述，把它们登记进 DictionarySubInterface 上下文。运行时
        ``tr(self._LLM_DESC)`` 才能查到 → 翻译生效。
        """
        tr = self.tr
        tr("开启后注音改用 LLM（整首一次发送、保留上下文），跳过 WinRT/Sudachi/pykakasi；"
           "请求失败时自动回退本地引擎。")
        tr("选择服务商的接口形态：Chat Completions 覆盖大多数（含本地 Ollama/LM Studio）；"
           "Anthropic 用 /v1/messages；Responses 用 /v1/responses（OpenAI 新接口）")
        tr("如 https://api.openai.com/v1（自动补 /chat/completions）；填完整端点也可，"
           "末尾加 # 表示按字面 URL 使用不再追加路径")

    def _init_llm_ui(self):
        """LLM 注音设置组。"""
        self._register_literal_class_constants_for_extractor()
        tr = self.tr
        g = SettingCardGroup(tr("LLM 注音"), self.scrollWidget)
        self._tr_register(g, title_source="LLM 注音")

        # 1. 总开关
        self.card_llm_enabled = self._tr_register(
            SwitchSettingCard(FIF.ROBOT, tr("启用 LLM 注音"), tr(self._LLM_DESC), parent=g),
            title_source="启用 LLM 注音", content_source=self._LLM_DESC)

        # 2. 接口格式
        provider_card = SettingCard(FIF.GLOBE, tr("接口格式"), tr(self._LLM_PROVIDER_DESC), g)
        self._tr_register(provider_card, title_source="接口格式",
            content_source=self._LLM_PROVIDER_DESC)
        self._llm_provider_combo = ComboBox(provider_card)
        # 显示文本 ↔ 内部 key（与 LLMRubyConfig.api_format 对应）。第一项含中文，走 tr()
        self._LLM_PROVIDERS = [
            (tr("OpenAI Chat Completions（兼容）"), "openai"),
            ("Anthropic Messages", "anthropic"),
            ("OpenAI Responses", "responses"),
        ]
        for label, _key in self._LLM_PROVIDERS:
            self._llm_provider_combo.addItem(label)
        self._llm_provider_combo.setMinimumWidth(240)
        provider_card.hBoxLayout.addWidget(self._llm_provider_combo, 0, Qt.AlignmentFlag.AlignRight)
        provider_card.hBoxLayout.addSpacing(16)
        self.provider_card = provider_card

        # 3. Base URL
        _BASE_DESC = ("如 https://api.openai.com/v1（自动补 /chat/completions）；填完整端点也可，"
                      "末尾加 # 表示按字面 URL 使用不再追加路径")
        base_card = SettingCard(FIF.LINK, tr("API 地址 (Base URL)"), tr(_BASE_DESC), g)
        self._tr_register(base_card, title_source="API 地址 (Base URL)",
            content_source=_BASE_DESC)
        self._llm_base_edit = LineEdit(base_card)
        self._llm_base_edit.setMinimumWidth(320)
        self._llm_base_edit.setPlaceholderText("https://api.openai.com/v1")
        self._llm_base_edit.setClearButtonEnabled(True)
        base_card.hBoxLayout.addWidget(self._llm_base_edit, 0, Qt.AlignmentFlag.AlignRight)
        base_card.hBoxLayout.addSpacing(16)
        self.base_card = base_card

        # 4. API Key（密码回显）
        key_card = SettingCard(FIF.VPN, "API Key",
            tr("仅保存在本地 config.json（明文）；默认留空"), g)
        # title 是 "API Key" 产品名固定，不走 tr；只刷 content
        self._tr_register(key_card, content_source="仅保存在本地 config.json（明文）；默认留空")
        self._llm_key_edit = LineEdit(key_card)
        self._llm_key_edit.setMinimumWidth(320)
        self._llm_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._llm_key_edit.setPlaceholderText("sk-...")
        self._llm_key_edit.setClearButtonEnabled(True)
        key_card.hBoxLayout.addWidget(self._llm_key_edit, 0, Qt.AlignmentFlag.AlignRight)
        key_card.hBoxLayout.addSpacing(16)
        self.key_card = key_card

        # 5. 模型
        model_card = SettingCard(FIF.TAG, tr("模型 (Model)"),
            tr("如 gpt-4o-mini、deepseek-chat、claude-3-5-haiku-latest"), g)
        self._tr_register(model_card, title_source="模型 (Model)",
            content_source="如 gpt-4o-mini、deepseek-chat、claude-3-5-haiku-latest")
        self._llm_model_edit = LineEdit(model_card)
        self._llm_model_edit.setMinimumWidth(320)
        self._llm_model_edit.setPlaceholderText("gpt-4o-mini")
        self._llm_model_edit.setClearButtonEnabled(True)
        model_card.hBoxLayout.addWidget(self._llm_model_edit, 0, Qt.AlignmentFlag.AlignRight)
        model_card.hBoxLayout.addSpacing(16)
        self.model_card = model_card

        # 6. 测试连通性
        test_card = SettingCard(FIF.CONNECT, tr("测试连通性"),
            tr("用当前配置对一行示例发起注音请求，验证地址/Key/模型是否可用"), g)
        self._tr_register(test_card, title_source="测试连通性",
            content_source="用当前配置对一行示例发起注音请求，验证地址/Key/模型是否可用")
        self.btn_llm_test = PushButton(tr("测试"), test_card)
        self._tr_register_text(self.btn_llm_test, "setText", "测试")
        self.btn_llm_test.setFont(ui_font(10))
        self.btn_llm_test.clicked.connect(self._on_llm_test)
        test_card.hBoxLayout.addWidget(self.btn_llm_test, 0, Qt.AlignmentFlag.AlignRight)
        test_card.hBoxLayout.addSpacing(16)
        self.test_card = test_card

        # 7. LLM 注音时应用用户词典
        self.card_llm_apply_dict = self._tr_register(
            SwitchSettingCard(
                FIF.DICTIONARY, tr("LLM 注音时应用用户词典"),
                tr("开启后即便使用 LLM 注音，用户词典条目仍以最高优先级覆盖；关闭则完全以 LLM 结果为准"),
                parent=g),
            title_source="LLM 注音时应用用户词典",
            content_source="开启后即便使用 LLM 注音，用户词典条目仍以最高优先级覆盖；关闭则完全以 LLM 结果为准")

        g.addSettingCard(self.card_llm_enabled)
        g.addSettingCard(self.provider_card)
        g.addSettingCard(self.base_card)
        g.addSettingCard(self.key_card)
        g.addSettingCard(self.model_card)
        g.addSettingCard(self.test_card)
        g.addSettingCard(self.card_llm_apply_dict)
        self.expandLayout.addWidget(g)

    # ──────────────────────────────────────────────
    # 对话框入口（按钮槽）
    # ──────────────────────────────────────────────

    def _on_open_dictionary(self):
        if self._settings_ref is None:
            return
        entries = self._settings_ref.load_dictionary()
        dialog = DictionaryEditDialog(entries, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._settings_ref.save_dictionary(dialog.get_entries())

    def _on_open_network_dictionary(self):
        if self._settings_ref is None:
            return
        doc = self._settings_ref.load_network_dictionary()
        net_path = self._settings_ref.config_paths.network_dictionary
        cache_path = str(net_path) if net_path is not None else None
        dialog = NetworkDictionaryDialog(doc, cache_path=cache_path, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            new_doc = dialog.get_doc()
            # 总开关由外卡片掌管
            new_doc["enabled"] = self.card_network_enabled.isChecked()
            # 新增源补到 source_order 末尾，删除的源从 order 中剔除
            existing_ids = {s.get("id") for s in (new_doc.get("sources") or []) if s.get("id")}
            existing_ids.add(_LOCAL_ID)
            order: List[str] = list(new_doc.get("source_order") or [_LOCAL_ID])
            order = [sid for sid in order if sid in existing_ids]
            for sid in (s.get("id") for s in (new_doc.get("sources") or []) if s.get("id")):
                if sid not in order:
                    order.append(sid)
            if _LOCAL_ID not in order:
                order.insert(0, _LOCAL_ID)
            new_doc["source_order"] = order
            self._settings_ref.save_network_dictionary(new_doc)

    def _rebuild_for_language_change(self) -> None:
        # 默认基类按 _tr_register 表刷新 SettingCard 文本；这里追加两个
        # 裸 ComboBox 的 items 刷新，它们持有 (中文显示 / 内部 key) 两层映射。
        super()._rebuild_for_language_change()
        # 单位下拉「周/天/小时」
        if hasattr(self, "_interval_combo") and hasattr(self, "_UNIT_LABELS"):
            idx = max(0, self._interval_combo.currentIndex())
            # _UNIT_LABELS 里的 label 已经是 tr 过的旧语言；这里用 key
            # 映射回中文源串再 tr 一遍当前语言
            UNIT_SRC = {"week": "周", "day": "天", "hour": "小时"}
            self._interval_combo.blockSignals(True)
            self._interval_combo.clear()
            new_labels = [self.tr(UNIT_SRC[key]) for _label, key in self._UNIT_LABELS]
            self._interval_combo.addItems(new_labels)
            self._interval_combo.setCurrentIndex(min(idx, self._interval_combo.count() - 1))
            if self._interval_combo.count() > 0:
                self._interval_combo.setCurrentText(
                    self._interval_combo.itemText(self._interval_combo.currentIndex())
                )
            self._interval_combo.blockSignals(False)
            self._interval_combo.update()
            # 同步更新 _UNIT_LABELS 缓存（保留 key，刷新 label）
            self._UNIT_LABELS = [
                (new_labels[i], self._UNIT_LABELS[i][1]) for i in range(len(self._UNIT_LABELS))
            ]
        # LLM 接口格式下拉
        if hasattr(self, "_llm_provider_combo") and hasattr(self, "_LLM_PROVIDERS"):
            idx = max(0, self._llm_provider_combo.currentIndex())
            # 第一项是中文（"OpenAI Chat Completions（兼容）"），需要重译；
            # 后两项是英文产品名，保持不变
            providers_src = [
                ("OpenAI Chat Completions（兼容）", "openai"),
                ("Anthropic Messages", "anthropic"),
                ("OpenAI Responses", "responses"),
            ]
            self._llm_provider_combo.blockSignals(True)
            self._llm_provider_combo.clear()
            new_labels = [
                self.tr(label) if i == 0 else label
                for i, (label, _key) in enumerate(providers_src)
            ]
            self._llm_provider_combo.addItems(new_labels)
            self._llm_provider_combo.setCurrentIndex(
                min(idx, self._llm_provider_combo.count() - 1)
            )
            if self._llm_provider_combo.count() > 0:
                self._llm_provider_combo.setCurrentText(
                    self._llm_provider_combo.itemText(self._llm_provider_combo.currentIndex())
                )
            self._llm_provider_combo.blockSignals(False)
            self._llm_provider_combo.update()
            self._LLM_PROVIDERS = [
                (new_labels[i], providers_src[i][1]) for i in range(len(providers_src))
            ]

    def _on_open_priority_order(self):
        """打开优先级编辑对话框 —— 每次都重新 load_network_dictionary 取最新源列表。"""
        if self._settings_ref is None:
            return
        doc = self._settings_ref.load_network_dictionary()
        dialog = PriorityOrderDialog(
            sources=doc.get("sources") or [],
            source_order=doc.get("source_order") or [_LOCAL_ID],
            parent=self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # 落盘：仅改 source_order，保留 sources + cache
            doc["source_order"] = dialog.get_order()
            doc["enabled"] = self.card_network_enabled.isChecked()
            self._settings_ref.save_network_dictionary(doc)
            self._notify_changed()

    # ──────────────────────────────────────────────
    # 开关槽
    # ──────────────────────────────────────────────

    def connect_signals(self):
        self.card_annotate_katakana_with_english.checked_changed.connect(self._notify_changed)
        self.card_network_enabled.checked_changed.connect(self._on_network_enabled_changed)
        self.card_auto_update_enabled.checked_changed.connect(self._on_auto_update_enabled_changed)
        self._interval_edit.editingFinished.connect(self._on_interval_changed)
        self._interval_combo.currentIndexChanged.connect(lambda _: self._on_interval_changed())
        # LLM 注音
        self.card_llm_enabled.checked_changed.connect(
            lambda _: self._save_llm("enabled", self.card_llm_enabled.isChecked()))
        self.card_llm_apply_dict.checked_changed.connect(
            lambda _: self._save_llm("apply_user_dict", self.card_llm_apply_dict.isChecked()))
        self._llm_provider_combo.currentIndexChanged.connect(self._on_llm_provider_changed)
        self._llm_base_edit.editingFinished.connect(
            lambda: self._save_llm("base_url", self._llm_base_edit.text().strip()))
        self._llm_key_edit.editingFinished.connect(
            lambda: self._save_llm("api_key", self._llm_key_edit.text().strip()))
        self._llm_model_edit.editingFinished.connect(
            lambda: self._save_llm("model", self._llm_model_edit.text().strip()))

    # ──────────────────────────────────────────────
    # LLM 注音槽
    # ──────────────────────────────────────────────

    def _save_llm(self, key: str, value) -> None:
        if self._settings_ref is None:
            return
        self._settings_ref.set(f"llm_ruby.{key}", value)
        self._settings_ref.save()
        self._notify_changed()

    def _on_llm_provider_changed(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._LLM_PROVIDERS):
            return
        self._save_llm("provider", self._LLM_PROVIDERS[idx][1])

    def _on_llm_test(self) -> None:
        """后台测试 LLM 连通性，结果以 InfoBar 展示。"""
        if self._settings_ref is None:
            return
        # 先把当前输入框内容落盘，确保用最新配置测试
        self._save_llm("base_url", self._llm_base_edit.text().strip())
        self._save_llm("api_key", self._llm_key_edit.text().strip())
        self._save_llm("model", self._llm_model_edit.text().strip())

        from strange_uta_game.backend.infrastructure.parsers.llm_ruby import (
            LLMRubyConfig,
            _resolve_proxies,
        )
        from strange_uta_game.frontend.workers import LLMTestWorker

        cfg = LLMRubyConfig.from_settings(self._settings_ref)
        if not cfg.is_complete():
            InfoBar.warning(
                title=self.tr("连接信息不完整"),
                content=self.tr("请先填写 Base URL、API Key 与模型"),
                orient=Qt.Orientation.Horizontal, isClosable=True,
                position=InfoBarPosition.TOP, duration=3000, parent=self)
            return

        self.btn_llm_test.setEnabled(False)
        self.btn_llm_test.setText(self.tr("测试中…"))

        worker = LLMTestWorker(cfg, proxies=_resolve_proxies(self._settings_ref))
        # parent=None：不让 Qt 把 QThread 生命周期绑到本子页面——测试进行中
        # 销毁设置页时，Qt 会 destroy 运行中的 QThread（"Destroyed while
        # thread is still running" 崩溃）。上方 self._llm_test_* 强引用防 GC，
        # thread.finished 的 _cleanup 负责释放（同 update_card._LaunchUpdaterWorker）。
        thread = QThread(None)
        worker.moveToThread(thread)
        # 强引用防回收
        self._llm_test_worker = worker
        self._llm_test_thread = thread

        def _on_finished(ok: bool, msg: str) -> None:
            self.btn_llm_test.setEnabled(True)
            self.btn_llm_test.setText(self.tr("测试"))
            if ok:
                InfoBar.success(
                    title=self.tr("连接成功"), content=msg,
                    orient=Qt.Orientation.Horizontal, isClosable=True,
                    position=InfoBarPosition.TOP, duration=4000, parent=self)
            else:
                InfoBar.warning(
                    title=self.tr("连接失败"), content=msg,
                    orient=Qt.Orientation.Horizontal, isClosable=True,
                    position=InfoBarPosition.TOP, duration=6000, parent=self)
            thread.quit()

        def _cleanup() -> None:
            self._llm_test_worker = None
            self._llm_test_thread = None

        worker.finished.connect(_on_finished)
        thread.started.connect(worker.run)
        thread.finished.connect(_cleanup)
        thread.start()

    def _on_auto_update_enabled_changed(self, _checked: bool):
        if self._settings_ref is None:
            return
        self._settings_ref.set(
            "network_dictionary.auto_update.enabled",
            self.card_auto_update_enabled.isChecked(),
        )
        self._settings_ref.save()
        self._notify_changed()

    def _on_interval_changed(self):
        """延迟到下一轮事件循环执行（防抖合并连续调整）。

        qfluentwidgets 的 currentIndexChanged 在弹层（RoundMenu）自身的
        激活/关闭调用栈内同步发出，此时 save() 同步落盘会与弹层销毁
        竞争（同 ai_timing_dialog 模型下拉的修复）。editingFinished 走
        同一延迟，0ms 对用户无感。
        """
        if self._interval_apply_pending:
            return
        self._interval_apply_pending = True
        QTimer.singleShot(0, self._apply_interval_change)

    def _apply_interval_change(self) -> None:
        self._interval_apply_pending = False
        if self._settings_ref is None:
            return
        unit_idx = self._interval_combo.currentIndex()
        if unit_idx < 0 or unit_idx >= len(self._UNIT_LABELS):
            return
        unit_key = self._UNIT_LABELS[unit_idx][1]
        # LineEdit 文本 → 整数（validator 已保证字符合法，但仍兜底）
        raw = (self._interval_edit.text() or "").strip()
        try:
            value = max(1, int(raw)) if raw else 1
        except ValueError:
            value = 1
        # 把规范化值写回控件，避免空 / 0 / 负数显示残留
        self._interval_edit.blockSignals(True)
        self._interval_edit.setText(str(value))
        self._interval_edit.blockSignals(False)
        self._settings_ref.set("network_dictionary.auto_update.interval_value", value)
        self._settings_ref.set("network_dictionary.auto_update.interval_unit", unit_key)
        self._settings_ref.save()
        self._notify_changed()

    def _on_network_enabled_changed(self, _checked: bool):
        if self._settings_ref is None:
            return
        self._settings_ref.set(
            "network_dictionary.enabled",
            self.card_network_enabled.isChecked(),
        )
        self._settings_ref.save()
        self._notify_changed()

    def load_settings(self, s):
        self._settings_ref = s
        self.card_annotate_katakana_with_english.setChecked(
            s.get("ruby_dictionary.annotate_katakana_with_english", False))
        self.card_network_enabled.setChecked(
            bool(s.get("network_dictionary.enabled", True)))
        self.card_auto_update_enabled.setChecked(
            bool(s.get("network_dictionary.auto_update.enabled", False)))
        self._interval_edit.setText(
            str(int(s.get("network_dictionary.auto_update.interval_value", 1) or 1)))
        unit_key = str(s.get("network_dictionary.auto_update.interval_unit", "week") or "week")
        for i, (_label, key) in enumerate(self._UNIT_LABELS):
            if key == unit_key:
                self._interval_combo.setCurrentIndex(i)
                break

        # LLM 注音
        self.card_llm_enabled.setChecked(bool(s.get("llm_ruby.enabled", False)))
        self.card_llm_apply_dict.setChecked(bool(s.get("llm_ruby.apply_user_dict", True)))
        self._llm_base_edit.setText(str(s.get("llm_ruby.base_url", "") or ""))
        self._llm_key_edit.setText(str(s.get("llm_ruby.api_key", "") or ""))
        self._llm_model_edit.setText(str(s.get("llm_ruby.model", "") or ""))
        provider_key = str(s.get("llm_ruby.provider", "openai") or "openai")
        for i, (_label, key) in enumerate(self._LLM_PROVIDERS):
            if key == provider_key:
                self._llm_provider_combo.setCurrentIndex(i)
                break

    def collect_settings(self, s):
        s.set("ruby_dictionary.annotate_katakana_with_english",
              self.card_annotate_katakana_with_english.isChecked())
        s.set("network_dictionary.enabled",
              self.card_network_enabled.isChecked())
        s.set("network_dictionary.auto_update.enabled",
              self.card_auto_update_enabled.isChecked())
        try:
            iv = max(1, int((self._interval_edit.text() or "1").strip()))
        except ValueError:
            iv = 1
        s.set("network_dictionary.auto_update.interval_value", iv)
        unit_idx = self._interval_combo.currentIndex()
        if 0 <= unit_idx < len(self._UNIT_LABELS):
            s.set("network_dictionary.auto_update.interval_unit",
                  self._UNIT_LABELS[unit_idx][1])

        # LLM 注音
        s.set("llm_ruby.enabled", self.card_llm_enabled.isChecked())
        s.set("llm_ruby.apply_user_dict", self.card_llm_apply_dict.isChecked())
        s.set("llm_ruby.base_url", self._llm_base_edit.text().strip())
        s.set("llm_ruby.api_key", self._llm_key_edit.text().strip())
        s.set("llm_ruby.model", self._llm_model_edit.text().strip())
        prov_idx = self._llm_provider_combo.currentIndex()
        if 0 <= prov_idx < len(self._LLM_PROVIDERS):
            s.set("llm_ruby.provider", self._LLM_PROVIDERS[prov_idx][1])
