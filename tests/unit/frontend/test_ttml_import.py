"""TTML 导入前端管线测试（不构造主窗口）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from strange_uta_game.backend.application import ProjectImportService
from strange_uta_game.backend.application.export_service import ExportService
from strange_uta_game.backend.domain import Project, Sentence, Singer
from strange_uta_game.frontend.editor.timing.file_loader import (
    FileLoader,
    LYRIC_EXTENSIONS,
    classify_supported_file,
)
from strange_uta_game.frontend.editor.timing.lyric_loader import (
    detect_lyric_format,
    parse_lyric_content,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ttml"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_ttml_is_detected_and_classified(tmp_path):
    content = _read("sug_roundtrip.ttml")
    assert detect_lyric_format(content) == "ttml"
    assert ".ttml" in LYRIC_EXTENSIONS

    path = tmp_path / "sample.ttml"
    path.write_text(content, encoding="utf-8")
    assert classify_supported_file(str(path)) == "lyric"


def test_parse_custom_ttml_maps_singers_ruby_and_metadata():
    content = _read("sug_roundtrip.ttml")
    project = Project()

    sentences, is_nicokara, new_singers, meta = parse_lyric_content(
        content, project.singers[0].id, project.singers
    )

    assert is_nicokara is False
    main_lines = [s for s in sentences if not s.aux_role]
    aux_lines = [s for s in sentences if s.aux_role]
    assert len(main_lines) == 5
    assert len(aux_lines) == 1
    assert {char.singer_id for char in main_lines[2].characters} == {new_singers[1].id}
    assert [singer.name for singer in new_singers] == [
        "初音ミク",
        "鏡音リン",
        "翻译 (zh-CN)",
    ]
    assert meta["format"] == "ttml"
    assert meta["title"] == "SUG TTML Roundtrip"
    assert meta["prompt_ruby_choice"] == "1"

    ruby_char = main_lines[1].characters[0]
    assert [part.text for part in ruby_char.ruby.parts] == ["ひ", "か", "り"]
    assert ruby_char.timestamps == [3500, 3800, 4100]
    assert aux_lines[0].aux_role == "x-translation"
    assert aux_lines[0].text == "向着光"
    assert aux_lines[0].aux_lang == "zh-CN"
    assert aux_lines[0].aux_parent_id == main_lines[1].id


def test_ttml_import_without_agents_keeps_default_singer():
    """无 ttm:agent、只有翻译角色的 TTML 不能把占位歌手改成翻译角色。"""
    project = Project()
    default = project.singers[0]
    content = (
        '<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">'
        '<body><div><p begin="00:01.000" end="00:02.000">主歌词'
        '<span ttm:role="x-translation" xml:lang="zh-CN">译文</span>'
        '</p></div></body></tt>'
    )
    lines, _, singers, meta = parse_lyric_content(content, default.id, project.singers)
    assert ProjectImportService.apply_parsed_lyrics(project, lines, singers, meta)

    main, aux = project.sentences
    assert default.ttml_role == ""
    assert default.is_placeholder
    assert main.singer_id == default.id
    assert aux.singer_id != default.id
    mapped = next(s for s in project.singers if s.id == aux.singer_id)
    assert mapped.ttml_role == "x-translation"


def test_parse_real_amll_maps_agents_and_line_end():
    content = _read("amll_101126.ttml")
    project = Project()

    sentences, _is_nicokara, new_singers, meta = parse_lyric_content(
        content, project.singers[0].id, project.singers
    )

    assert len(sentences) == 50
    assert {singer.name for singer in new_singers} == {"河图 (v1)", "河图 (v2)"}
    assert meta["title"] == "第三十八年夏至"
    assert meta["artist"] == "河图"
    assert meta["extra"]["ncmMusicId"] == "101126"
    assert meta["extra"]["isrc"] == "HKG731554003"
    assert sentences[0].text == "衰草连横向晚晴"
    singer_names = {singer.id: singer.name for singer in new_singers}
    assert singer_names[sentences[0].singer_id] == "河图 (v2)"
    assert singer_names[sentences[0].characters[0].singer_id] == "河图 (v2)"
    assert sentences[0].characters[0].timestamps == [2739]
    assert sentences[0].characters[-1].sentence_end_ts == 10_064
    # span 之间的空格是隐式排版空白，不应变成未打轴节奏点。
    assert all(sentence.is_fully_timed() for sentence in sentences)
    # 无名 agent 保留源 xml:id/type/未命名状态，导出时不会固化占位名。
    by_name = {singer.name: singer for singer in new_singers}
    assert by_name["河图 (v1)"].ttml_agent_id == "v1"
    assert by_name["河图 (v1)"].ttml_agent_type == "person"
    assert by_name["河图 (v1)"].ttml_agent_named is False


def test_parse_section_fixture_keeps_aux_sentences_and_agent_types():
    content = _read("amll_qq_002dB4xY3S3gCr.ttml")
    project = Project()

    sentences, _is_nicokara, new_singers, meta = parse_lyric_content(
        content, project.singers[0].id, project.singers
    )

    roles = {
        sentence.aux_role.split()[0]
        for sentence in sentences
        if sentence.aux_role
    }
    assert "x-bg" in roles and "x-translation" in roles
    assert "已忽略" not in " ".join(meta.get("warnings") or [])
    # 源文件具名 agent 的 type=group 也要保留；与 person 同名时展示名
    # 加 id 后缀以便 UI 区分，但源 ttm:name 仍原样保存。
    group_singer = next(
        singer for singer in new_singers if singer.ttml_agent_type == "group"
    )
    assert group_singer.name == "张靓颖 (v1000)"
    assert group_singer.ttml_agent_source_name == "张靓颖"
    assert group_singer.ttml_agent_named is True
    # 辅助角色变成独立 Sentence + 角色 Singer，时间轴保留。
    bgs = [s for s in sentences if s.aux_role.startswith("x-bg")]
    assert bgs and all(s.aux_begin is not None for s in bgs)
    translations = [
        s for s in sentences if s.aux_role.startswith("x-translation")
    ]
    assert any("太棒了！" in s.text for s in translations)
    role_singers = {
        singer.name for singer in new_singers if singer.ttml_role
    }
    assert "翻译 (zh-CN)" in role_singers
    assert "和声" in role_singers


def test_export_interface_keeps_ttml_before_ass_text(qapp):
    from PyQt6.QtCore import Qt

    from strange_uta_game.frontend.export.export_interface import ExportInterface

    page = ExportInterface()
    names = [
        page.format_list.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(page.format_list.count())
    ]
    assert names[-2:] == ["TTML", "ASS 骨架（TXT）"]
    assert page.format_list.item(len(names) - 2).text() == "TTML（Beta） (.ttml)"


def test_ttml_beta_marker_in_export_settings():
    from strange_uta_game.frontend.settings.sub_interfaces.export import (
        _FMT_TO_IDX,
        _IDX_TO_FMT,
    )

    assert _FMT_TO_IDX["TTML"] == 13
    assert _IDX_TO_FMT[13] == "TTML"


def test_file_loader_applies_ttml_singers_and_metadata(monkeypatch):
    from strange_uta_game.frontend.editor.timing import file_loader as module

    project = Project()
    default = project.get_default_singer()
    notifications = []
    editor = SimpleNamespace(
        _project=project,
        _store=SimpleNamespace(notify=notifications.append),
        _timing_service=None,
        _reapply_global_offset=lambda: None,
        refresh_lyric_display=lambda: None,
    )
    loader = FileLoader(editor)
    monkeypatch.setattr(module.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(loader, "_post_import_ruby_handling", lambda *args: None)

    lines, is_nicokara, singers, meta = parse_lyric_content(
        _read("sug_roundtrip.ttml"), default.id, project.singers,
        reuse_ttml_placeholder=True,
    )
    loader._apply_lyrics_result(lines, is_nicokara, singers, meta)

    assert notifications == ["singers", "lyrics"]
    assert [singer.name for singer in project.singers] == [
        "初音ミク",
        "鏡音リン",
        "翻译 (zh-CN)",
    ]
    assert default is project.get_default_singer()
    assert not default.is_placeholder
    assert default.ttml_agent_id == "v1"
    assert default.ttml_agent_type == "person"
    assert project.singers[1].ttml_agent_id == "v2"
    main = [s for s in project.sentences if not s.aux_role]
    assert len(main) == 5
    assert main[0].singer_id == default.id
    assert {c.singer_id for c in main[0].characters} == {default.id}
    assert main[1].characters[0].ruby.singer_id == default.id
    assert {c.singer_id for c in main[2].characters} == {project.singers[1].id}
    (aux,) = [s for s in project.sentences if s.aux_role]
    assert aux.singer_id == project.singers[2].id
    assert aux.aux_parent_id == main[1].id
    assert aux.text == "向着光"
    assert aux.aux_lang == "zh-CN"
    assert project.metadata.title == "SUG TTML Roundtrip"
    assert project.metadata.artist == "初音ミク / 鏡音リン"
    assert project.metadata.album == "SUG TTML Fixtures"
    assert project.metadata.language == "ja"
    assert project.metadata.extra == meta["extra"]


def test_file_loader_rejects_bad_ttml_before_replacing(monkeypatch, tmp_path):
    from strange_uta_game.frontend.editor.timing import file_loader as module

    errors: list[dict] = []
    monkeypatch.setattr(
        module.InfoBar, "error", lambda **kwargs: errors.append(kwargs)
    )
    monkeypatch.setattr(module.InfoBar, "warning", lambda **_kwargs: None)

    loader = FileLoader(SimpleNamespace())

    bad = tmp_path / "bad.ttml"
    bad.write_text("<tt><body>", encoding="utf-8")
    assert loader._validate_ttml_before_replace(str(bad)) is False
    assert errors

    good = tmp_path / "good.ttml"
    good.write_text(_read("sug_roundtrip.ttml"), encoding="utf-8")
    assert loader._validate_ttml_before_replace(str(good)) is True


def test_ttml_import_reuses_existing_singer_and_preserves_project_metadata():
    project = Project()
    default = project.get_default_singer()
    existing = Singer(name="鏡音リン", color="#112233")
    project.add_singer(existing)
    project.sentences.append(Sentence.from_text("旧歌词", default.id))
    project.metadata.language = "zh-Hans"
    project.metadata.artist = "原演唱者"
    project.metadata.extra = {"ncmMusicId": "123"}
    lines, _, singers, meta = parse_lyric_content(
        _read("sug_roundtrip.ttml"), default.id, project.singers
    )
    assert ProjectImportService.apply_parsed_lyrics(project, lines, singers, meta)

    assert project.metadata.language == "zh-Hans"
    assert project.metadata.artist == "原演唱者"
    assert project.metadata.extra == {"ncmMusicId": "123"}
    assert project.metadata.title == "SUG TTML Roundtrip"
    assert default.is_placeholder
    assert [s for s in project.singers if s.name == existing.name] == [existing]
    assert existing.color == "#112233"
    second_voice = next(s for s in project.sentences if s.text == "ララ")
    assert second_voice.singer_id == existing.id
    assert all(c.singer_id == existing.id for c in second_voice.characters)


def test_ttml_agent_named_like_placeholder_stays_separate():
    project = Project()
    default = project.get_default_singer()
    content = _read("sug_roundtrip.ttml").replace("初音ミク", default.name)
    lines, _, singers, meta = parse_lyric_content(
        content, default.id, project.singers, reuse_ttml_placeholder=True
    )
    assert ProjectImportService.apply_parsed_lyrics(project, lines, singers, meta)

    main = [s for s in project.sentences if not s.aux_role]
    assert main[0].singer_id == default.id
    assert default.name == "未命名"
    assert project.get_singer(main[2].singer_id).name == "鏡音リン"


def test_nicokara_import_keeps_default_placeholder_behavior():
    project = Project()
    default = project.get_default_singer()
    lines, is_nicokara, singers, meta = parse_lyric_content(
        "[00:00:10]【sv1】あ[00:00:20]\n@Offset=-250\n",
        default.id,
        project.singers,
        skip_settings_sync=True,
    )
    assert is_nicokara
    assert ProjectImportService.apply_parsed_lyrics(project, lines, singers, meta)
    assert [singer.name for singer in project.singers] == ["未命名", "sv1"]
    assert default.is_placeholder
    assert project.sentences[0].singer_id == project.singers[1].id


def test_export_service_keeps_ttml_before_ass_text():
    formats = ExportService().get_available_formats()
    assert [(fmt["name"], fmt["extension"]) for fmt in formats[-2:]] == [
        ("TTML", ".ttml"), ("ASS 骨架（TXT）", ".txt"),
    ]
    # 既有格式顺序不变。
    assert formats[0]["name"] == "LRC (增强型)"
