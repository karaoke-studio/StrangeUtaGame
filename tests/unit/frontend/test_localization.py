"""LocalizationManager + pseudo translator 单测。

主要守护：
- 语言注册表至少包含 zh_CN 默认 + pseudo 可视化校验语言
- pseudo translator 把 tr 调用映射为 ⟦原文⟧
- 切换语言时正确卸装旧 translator
- embedded 模式不需要专门守护（由 test_embedded_contract.py 覆盖）
"""

from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QWidget

from strange_uta_game.frontend.localization import (
    AVAILABLE_LANGUAGES,
    DEFAULT_LANGUAGE,
    PSEUDO_LANGUAGE_CODE,
    install_translators,
    language_by_code,
    localization,
)


class TestLanguageRegistry:
    def test_default_is_auto(self):
        # 默认从 zh_CN 改成 auto（按系统 locale 解析到 zh_CN/ja_JP/en_US）
        assert DEFAULT_LANGUAGE.code == "auto"
        assert DEFAULT_LANGUAGE.native_name == "自动 / Auto"

    def test_pseudo_registered(self):
        codes = {l.code for l in AVAILABLE_LANGUAGES}
        assert PSEUDO_LANGUAGE_CODE in codes

    def test_auto_resolves_to_real_language(self, qapp):
        from strange_uta_game.frontend.localization import resolve_auto_language
        assert resolve_auto_language() in ("zh_CN", "ja_JP", "en_US")

    def test_native_names_unique(self):
        names = [l.native_name for l in AVAILABLE_LANGUAGES]
        assert len(names) == len(set(names))

    def test_language_lookup_is_public(self):
        assert language_by_code("ja_JP").code == "ja_JP"


class TestPseudoTranslator:
    """⟦pseudo⟧ 模式：tr() 必须返回 ⟦原文⟧。"""

    @pytest.fixture(autouse=True)
    def _restore(self, qapp):
        before = localization.current_code
        yield
        # 测试结束恢复默认 zh_CN，免得污染后续测试
        install_translators(before)

    def test_pseudo_wraps_tr_calls(self, qapp):
        install_translators("pseudo")
        w = QWidget()
        assert w.tr("打轴设定") == "⟦打轴设定⟧"
        assert w.tr("Cancel") == "⟦Cancel⟧"

    def test_pseudo_empty_returns_empty(self, qapp):
        install_translators("pseudo")
        w = QWidget()
        assert w.tr("") == ""  # 空源串不加括号，避免 ⟦⟧ 噪点

    def test_zh_cn_passthrough(self, qapp):
        install_translators("zh_CN")
        w = QWidget()
        # zh_CN 无 .qm 时回落到源串
        assert w.tr("打轴设定") == "打轴设定"

    def test_switch_between_languages(self, qapp):
        install_translators("pseudo")
        assert QWidget().tr("X") == "⟦X⟧"
        install_translators("zh_CN")
        assert QWidget().tr("X") == "X"
        install_translators("pseudo")
        assert QWidget().tr("X") == "⟦X⟧"


class TestApplyLanguageState:
    @pytest.fixture(autouse=True)
    def _restore(self, qapp):
        before = localization.current_code
        yield
        install_translators(before)

    def test_unknown_code_falls_back_to_default(self, qapp):
        result = localization.apply_language("xx_YY")
        assert result.code == DEFAULT_LANGUAGE.code

    def test_current_code_reflects_applied(self, qapp):
        localization.apply_language("pseudo")
        assert localization.current_code == "pseudo"
        localization.apply_language("zh_CN")
        assert localization.current_code == "zh_CN"

    def test_language_changed_signal(self, qapp):
        received: list[str] = []
        conn = localization.language_changed.connect(received.append)
        try:
            localization.apply_language("pseudo")
            assert received[-1] == "pseudo"
            localization.apply_language("zh_CN")
            assert received[-1] == "zh_CN"
        finally:
            localization.language_changed.disconnect(conn)


def test_packaged_japanese_catalog_matches_sources(qapp):
    """逐项核对抽取结果、非空译文和发行版 QM，避免新增提示只进入源码。"""
    from pathlib import Path
    import importlib.util
    import xml.etree.ElementTree as ET
    from PyQt6.QtCore import QTranslator

    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("extract_ts", root / "scripts/extract_ts.py")
    extractor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(extractor)
    catalog = extractor.scan_dir(root / "src/strange_uta_game", root / "updater_app")
    extracted = {(context, source) for context, sources in catalog.items() for source in sources}
    prefix = root / "src/strange_uta_game/frontend/localization/translations/app.ja_JP.ts"
    compiled = QTranslator()
    assert compiled.load(str(prefix.with_suffix(".qm")))
    published = set()
    for context in ET.parse(prefix).getroot().findall("context"):
        name = context.findtext("name")
        for message in context.findall("message"):
            source = message.findtext("source")
            target = message.find("translation")
            assert target is not None and not target.get("type") and (target.text or "").strip(), (name, source)
            # QTranslator 的底层接口接收 UTF-8 字节串，直接检查二进制可排除 TS 回退干扰。
            assert compiled.translate(name.encode(), source.encode()) == target.text, (name, source)
            published.add((name, source))
    assert published == extracted


class TestJapaneseEditorPaths:
    @pytest.fixture(autouse=True)
    def _japanese_catalog(self, qapp):
        """直接安装发行版 QM，验证真正编译进语言包的文案，并在测试后卸载。"""
        from importlib.resources import files
        from PyQt6.QtCore import QTranslator

        catalog = files("strange_uta_game.frontend.localization") / "translations" / "app.ja_JP.qm"
        translator = QTranslator()
        assert translator.load(str(catalog))
        assert qapp.installTranslator(translator)
        try:
            yield
        finally:
            qapp.removeTranslator(translator)

    def test_line_pause_marker_round_trip(self):
        """日语表格里的「はい」和从中文表格粘贴的「是」都应保存为同一布尔标志。"""
        from strange_uta_game.backend.domain import Character, Sentence
        from strange_uta_game.frontend.editor.line_detail_dialog import LineDetailDialog

        char = Character(char="歌", check_count=1, is_sentence_end=True)
        dialog = LineDetailDialog(Sentence(singer_id="lead", characters=[char]))
        try:
            marker = dialog.table.item(0, 3)
            assert marker.text() == "はい"
            for text, expected in (("はい", True), ("是", True), ("", False)):
                marker.setText(text)
                data, errors = dialog._parse_row(0, {})
                assert not errors
                assert data["is_sentence_end"] is expected
        finally:
            dialog.close()

    def test_concat_uses_japanese_and_preserves_filename(self, tmp_path):
        """缺失工程也会上报读取阶段，动态文件名必须原样显示。"""
        from strange_uta_game.frontend.editor.timing.sug_concat_dialog import SugEntry
        from strange_uta_game.frontend.editor.timing.sug_concat_worker import SugConcatWorker

        filename = "自定义文件.sug"
        worker = SugConcatWorker([SugEntry(file_path=str(tmp_path / filename))], "", 0)
        progress, errors = [], []
        worker.progress.connect(lambda message, current, total: progress.append((message, current, total)))
        worker.error.connect(errors.append)
        worker.run()
        assert progress == [(f"{filename} を読み込み中", 1, 1)]
        assert errors == ["どの SUG ファイルからも有効な歌詞データを読み込めませんでした。"]
