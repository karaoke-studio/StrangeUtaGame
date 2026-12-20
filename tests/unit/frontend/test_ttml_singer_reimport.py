"""已有演唱者的项目中，TTML 解析及导入应保留声部身份。"""

from copy import deepcopy
from pathlib import Path

from strange_uta_game.backend.application import ProjectImportService
from strange_uta_game.backend.domain import Project, Singer
from strange_uta_game.frontend.editor.timing.lyric_loader import parse_lyric_content


def _ttml() -> str:
    path = (
        Path(__file__).resolve().parents[2] / "fixtures" / "ttml" / "sug_roundtrip.ttml"
    )
    return path.read_text(encoding="utf-8")


def _import_lyrics(project: Project, text: str) -> None:
    # 单独调用解析器时也不能修改传入的演唱者。
    before = deepcopy(project.singers)
    lines, _, singers, meta = parse_lyric_content(
        text,
        project.get_default_singer().id,
        list(project.singers),
        skip_settings_sync=True,
        reuse_ttml_placeholder=not project.sentences,
    )
    assert project.singers == before
    assert ProjectImportService.apply_parsed_lyrics(project, lines, singers, meta)


def test_reimport_reuses_translation_and_keeps_user_color():
    project = Project()
    _import_lyrics(project, _ttml())
    ids = [s.id for s in project.singers]
    translation = next(s for s in project.singers if s.ttml_role == "x-translation")
    translation.change_color("#112233")

    _import_lyrics(project, _ttml())

    assert [s.id for s in project.singers] == ids
    aux = next(line for line in project.sentences if line.aux_role)
    assert aux.singer_id == translation.id
    assert all(c.singer_id == translation.id for c in aux.characters)
    assert project.get_singer(aux.singer_id).color == "#112233"


def test_lead_does_not_reuse_an_existing_translation_with_the_same_name():
    project = Project()
    translation = Singer(name="初音ミク", ttml_role="x-translation")
    project.add_singer(translation)

    _import_lyrics(project, _ttml())

    lead = project.get_singer(project.sentences[0].singer_id)
    assert lead.id != translation.id
    assert lead.ttml_role == ""
    assert lead.ttml_agent_id == "v1"
    assert translation.ttml_role == "x-translation"


def test_translation_does_not_repurpose_an_existing_lead_with_the_same_name():
    project = Project()
    lead = project.get_default_singer()
    lead.rename("翻译 (zh-CN)")

    _import_lyrics(project, _ttml())

    aux = next(line for line in project.sentences if line.aux_role)
    assert aux.singer_id != lead.id
    assert project.get_singer(aux.singer_id).ttml_role == "x-translation"
    assert lead.ttml_role == ""


def test_ttml_after_nicokara_keeps_ruby_on_the_non_default_singer():
    project = Project()
    _import_lyrics(project, "[00:00:10]【sv1】あ[00:00:20]\n@Offset=-250\n")
    _import_lyrics(project, _ttml())

    char = next(c for line in project.sentences for c in line.characters if c.ruby)
    assert char.singer_id != project.get_default_singer().id
    assert project.get_singer(char.singer_id).name == "初音ミク"
    assert char.ruby.singer_id == char.singer_id


def test_matching_lead_gets_missing_agent_metadata_only_when_applied():
    project = Project()
    existing = Singer(name="鏡音リン", color="#112233")
    project.add_singer(existing)

    _import_lyrics(project, _ttml())

    line = next(s for s in project.sentences if s.text == "ララ")
    assert line.singer_id == existing.id
    assert existing.color == "#112233"
    assert existing.ttml_agent_id == "v2"
    assert existing.ttml_agent_type == "person"
    assert existing.ttml_agent_source_name == "鏡音リン"
