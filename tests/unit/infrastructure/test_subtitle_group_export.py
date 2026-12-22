"""逐字分组的导出契约，直接调用导出器以及通过 ExportService 调用。"""

from copy import deepcopy

import pytest

from strange_uta_game.backend.application.export_service import ExportService
from strange_uta_game.backend.domain import AxisGroup, Project, Ruby, RubyPart, Sentence, Singer
from strange_uta_game.backend.infrastructure.exporters import (
    TXTExporter,
    get_all_exporters,
    get_exporter_by_name,
)


@pytest.fixture
def duet():
    """B 为行级演唱者，A 是默认演唱者。前两字连词，首字有句中停顿。"""
    project = Project(singers=[
        Singer(id="b", name="VocalB"), Singer(id="a", name="VocalA", is_default=True),
    ])
    line = Sentence.from_text("朝夕月星", "b")
    readings = ("あさ", "ゆう", "つき", "ほし")
    for i, char in enumerate(line.characters):
        char.singer_id = ("a", "", "已删除", "b")[i]
        char.set_ruby(Ruby(parts=[RubyPart(text=readings[i])]))
        char.add_timestamp((i + 1) * 1000)
        char.set_offset(75)
    line.characters[0].linked_to_next = True
    line.characters[0].is_sentence_end = True
    line.characters[0].set_sentence_end_ts(1700)
    line.characters[-1].set_sentence_end_ts(4500)
    project.add_sentence(line)
    project.add_sentence(Sentence(singer_id="b"))
    project.add_sentence(Sentence.from_text("除外", "b"))
    untimed = Sentence.from_text("青赤", "b")
    untimed.characters[0].singer_id = "?"
    project.add_sentence(untimed)
    return project


@pytest.mark.parametrize("exporter", get_all_exporters(), ids=lambda e: type(e).__name__)
def test_direct_export_filters_by_character_without_mutating(duet, tmp_path, exporter):
    original = deepcopy(duet)
    for included, excluded, expected, forbidden in (
        ("a", "b", "朝月", "夕星赤除外"),
        ("b", "a", "夕星", "朝月青"),
    ):
        path = tmp_path / (included + exporter.file_extension)
        exporter.export(duet, str(path), singer_ids={included})
        text = path.read_text(encoding="utf-8-sig")
        assert all(char in text for char in expected)
        assert all(char not in text for char in forbidden)
        assert "Vocal" + excluded.upper() not in text
        for reading in (("ゆう", "ほし") if included == "a" else ("あさ", "つき")):
            assert reading not in text
        if exporter.name in ("ASS", "ASS 骨架（TXT）"):
            assert ("青" if included == "a" else "赤") not in text
        else:
            assert ("青" if included == "a" else "赤") in text
        assert duet == original


@pytest.mark.parametrize("name", ["LRC", "LRC (逐字)", "KRA", "ASS", "ASS 骨架（TXT）", "txt2ass"])
def test_filtered_tail_does_not_use_midline_pause_as_line_end(duet, tmp_path, name):
    path = tmp_path / ("group" + get_exporter_by_name(name).file_extension)
    result = ExportService().export(
        duet, name, str(path), singer_ids={"a"}, software_compensation_ms=55,
    )
    assert result.success, result.error_message
    text = path.read_text(encoding="utf-8")
    # 末字属于 B。A 的最后一拍是 3000 + 全局偏移 75 + 软件补偿 55。
    if name in ("ASS", "ASS 骨架（TXT）"):
        assert "0:00:00.93,0:00:03.83,Default,VocalA," in text
        assert r"{\k50}月|<つき" in text
    elif name == "txt2ass":
        assert text.splitlines() == [
            "[00:01:13]朝[00:01:13]([00:01:13]あさ[00:01:83])[00:01:83]"
            "[00:03:13]月[00:03:13]([00:03:13]つき[00:03:13])[00:03:13]",
            "",
            "青",
        ]
    else:
        assert "00:03.13" in text
        assert "00:01.83" not in text
        assert "00:04." not in text
    assert duet.sentences[0].characters[2].global_timestamps == [3075]


def test_txt_only_counts_selected_lines_beats_and_rubies(duet, tmp_path):
    path = tmp_path / "group.txt"
    TXTExporter(include_rubies=True).export(duet, str(path), singer_ids={"a"})
    text = path.read_text(encoding="utf-8")
    assert "# 总行数: 2" in text and "# 进度: 3/4" in text
    assert "朝月" in text and "节奏点: 3" in text
    assert "あさ, つき" in text and "ゆう" not in text
    assert "\n\n[003] [--:--.--] 青" in text


def test_group_validation_keeps_original_coordinates_and_excludes_other_parts(duet):
    duet.set_axis_groups([AxisGroup("正歌", ["a"]), AxisGroup("重唱", ["a"])])
    for line in duet.sentences:
        for char in line.characters:
            char.needs_guide = True
    service = ExportService()
    scope, marks = service.prepare_group_validation(duet)
    assert marks == [(0, 0), (0, 2), (3, 0)]
    assert [s.text for s in scope.sentences] == ["朝月", "", "", "青"]
    assert scope.get_timing_statistics()["total_lines"] == 2
    assert duet.sentences[0].text == "朝夕月星"

    duet.set_axis_groups([AxisGroup("正歌", ["a"]), AxisGroup("全部", [])])
    scope, marks = service.prepare_group_validation(duet)
    assert scope is duet
    assert marks == [(0, 0), (0, 1), (0, 2), (0, 3), (2, 0), (2, 1), (3, 0), (3, 1)]


@pytest.mark.parametrize("name", ["RL 编辑模式", "春日向注音"])
def test_filter_breaks_links_and_preserves_layout(duet, tmp_path, name):
    path = tmp_path / "group.txt"
    get_exporter_by_name(name).export(duet, str(path), singer_ids={"a"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert "{朝|" in lines[0] and "{月|" in lines[0]
    assert "あさ" in lines[0] and "つき" in lines[0]
    assert len(lines) == 3 and lines[1] == "" and "青" in lines[2]
    assert duet.sentences[0].characters[0].linked_to_next
