"""Kirakara 文件级分页：导出副本归一化、筛选及导入降级。"""

import os
from copy import deepcopy

import pytest

from strange_uta_game.backend.application import ExportService
from strange_uta_game.backend.domain import Project, Sentence, Singer
from strange_uta_game.backend.infrastructure.exporters import KirakaraExporter
from strange_uta_game.backend.infrastructure.parsers.kasugamuki_format import (
    is_kasugamuki_content,
    sentences_from_kasugamuki,
)
from strange_uta_game.backend.infrastructure.parsers.romaji import RomajiOptions


def _project_with_lines(lines):
    project = Project()
    singer_id = project.singers[0].id
    project.sentences = [
        Sentence.from_text(text, singer_id) if text else Sentence(singer_id=singer_id)
        for text in lines
    ]
    return project


def _export(tmp_path, project, **kwargs):
    output = tmp_path / "pages.krl"
    KirakaraExporter().export(project, str(output), **kwargs)
    return output.read_text(encoding="utf-8")


@pytest.mark.parametrize("gap", [["", ""], ["", "", "", ""], ["", " \t", "\u3000", ""]])
def test_consecutive_blanks_form_one_boundary(tmp_path, gap):
    project = _project_with_lines(["A", "B", *gap, "C", "D", "E"])

    assert _export(tmp_path, project, auto_pagination=True, export_romaji=False) == (
        "【>LR】\nA\nB\n【>LRC】\nC\nD\nE"
    )


@pytest.mark.parametrize(
    "leading,trailing",
    [(["", "", " \t"], []), ([], ["", "\u3000", ""]), (["", ""], ["", ""])],
)
def test_leading_and_trailing_blanks_do_not_create_pages(tmp_path, leading, trailing):
    project = _project_with_lines([*leading, "A", *trailing])
    assert _export(tmp_path, project, auto_pagination=True, export_romaji=False) == (
        "【>C】\nA"
    )


@pytest.mark.parametrize(
    "count,alignment", [(1, "C"), (2, "LR"), (3, "LRC"), (4, "LRLR"), (7, "LRLR")]
)
def test_first_page_defaults_and_overflow_preserve_all_lines(
    tmp_path, count, alignment
):
    lines = list("ABCDEFG"[:count])
    project = _project_with_lines(lines)
    assert _export(tmp_path, project, auto_pagination=True, export_romaji=False) == (
        f"【>{alignment}】\n" + "\n".join(lines)
    )


@pytest.mark.parametrize("export_romaji", [False, True])
def test_disabled_pagination_preserves_legacy_bytes(tmp_path, export_romaji):
    project = _project_with_lines(["", "", "か", "", "", " \t", "B", "", ""])
    project.sentences[2].characters[0].add_timestamp(1000)
    lyric = "{か|>[00:01:00]ka}" if export_romaji else "[00:01:00]か"
    expected = f"\n\n{lyric}\n\n\n \t\nB\n\n".replace("\n", os.linesep).encode("utf-8")

    for kwargs in ({}, {"auto_pagination": False}):
        output = tmp_path / "legacy.krl"
        KirakaraExporter().export(
            project, str(output), export_romaji=export_romaji, **kwargs
        )
        assert output.read_bytes() == expected


def test_single_and_dual_ruby_share_page_boundaries(tmp_path):
    project = _project_with_lines(["か", "き", "", "", "く"])
    for index, sentence in enumerate(project.sentences):
        for char in sentence.characters:
            char.add_timestamp(1000 + index * 1000)

    for export_romaji in (False, True):
        content = _export(
            tmp_path, project, auto_pagination=True, export_romaji=export_romaji
        )
        assert [line for line in content.splitlines() if line.startswith("【>")] == [
            "【>LR】",
            "【>C】",
        ]
        assert [
            s.text for s in sentences_from_kasugamuki(content, project.singers[0].id)
        ] == ["か", "き", "", "く"]


def test_singer_filter_runs_before_normalization_and_page_counts(tmp_path):
    project = _project_with_lines(["A", "B", "C", "", "", "D", "", "", "E", "F", "G"])
    singer_a = project.singers[0]
    singer_b = Singer(name="B", color="#00FF00")
    project.add_singer(singer_b)
    for index in (1, 5, 9):
        sentence = project.sentences[index]
        sentence.singer_id = singer_b.id
        for char in sentence.characters:
            char.singer_id = singer_b.id

    assert _export(
        tmp_path,
        project,
        singer_ids={singer_a.id},
        auto_pagination=True,
        export_romaji=False,
    ) == ("【>LR】\nA\nC\n【>LR】\nE\nG")


@pytest.mark.parametrize("filtered", [False, True])
def test_no_lyrics_means_no_page_markers(tmp_path, filtered):
    project = _project_with_lines(["", " \t", "A" if filtered else "", ""])
    kwargs = {"singer_ids": {"not-exported"}} if filtered else {}
    assert _export(tmp_path, project, auto_pagination=True, **kwargs) == ""


@pytest.mark.parametrize("export_romaji", [False, True])
def test_export_does_not_modify_project_or_sentence_identity(tmp_path, export_romaji):
    project = Project()
    singer_id = project.singers[0].id
    project.sentences = sentences_from_kasugamuki(
        "\n\n{明日|[00:01:00]あ[00:01:20]し[00:01:40]た}[00:02:00]\n\n \t\n{ピー|>[00:03:00]pii}\n\n",
        singer_id,
    )
    before = deepcopy(project)
    identities = [(id(s), [id(c) for c in s.characters]) for s in project.sentences]

    _export(
        tmp_path,
        project,
        auto_pagination=True,
        export_romaji=export_romaji,
        insert_singer_tags=True,
        insert_singer_each_line=True,
        singer_map={singer_id: "A"},
        romaji_options=RomajiOptions(uppercase=True),
    )

    assert project == before
    assert [
        (id(s), [id(c) for c in s.characters]) for s in project.sentences
    ] == identities


def test_service_passes_pagination_to_kirakara_only(tmp_path):
    project = _project_with_lines(["A", "", "", "B"])
    output = tmp_path / "service.krl"
    result = ExportService().export(
        project,
        "Kirakara",
        str(output),
        export_romaji=False,
        kirakara_auto_pagination=True,
    )
    assert result.success, result.error_message
    assert output.read_text(encoding="utf-8") == "【>C】\nA\n【>C】\nB"

    text_output = tmp_path / "plain.txt"
    result = ExportService().export(
        project, "TXT", str(text_output), kirakara_auto_pagination=True
    )
    assert result.success, result.error_message
    assert "【>" not in text_output.read_text(encoding="utf-8")


def test_import_page_markers_become_single_blank_boundaries():
    content = "【>LR】\nA\nB\n【>LRC】\nC\nD\nE"
    assert [s.text for s in sentences_from_kasugamuki(content, "s")] == [
        "A",
        "B",
        "",
        "C",
        "D",
        "E",
    ]


def test_import_coalesces_markers_and_adjacent_blanks_without_empty_pages():
    content = (
        'config {"fontSize": 62, "nested": {"text": "}"}}\n\n'
        "\n \t\n【>LR】\n\n【>C】\n \nA\n\n \t\n"
        "【>LRC】\n\n【>C】\n\nB\n \n【>C】\n\n【>C】\n\n"
    )
    assert [s.text for s in sentences_from_kasugamuki(content, "s")] == ["A", "", "B"]


def test_import_prefixes_keep_roles_and_timestamps_on_inline_lyrics():
    content = (
        "[00:01.250]【@miku+rin】【>LR】A[00:02.5]\n"
        "[00:03]B[00:03:75]\n"
        "【@rin】[00:04:5]【>C】C[00:05]\n"
    )
    sentences = sentences_from_kasugamuki(
        content, "s", {"miku+rin": "duet", "rin": "rin"}
    )
    assert [s.text for s in sentences] == ["A", "B", "", "C"]
    assert [sentences[i].singer_id for i in (0, 1, 3)] == ["duet", "duet", "rin"]
    assert [sentences[i].characters[0].timestamps for i in (0, 1, 3)] == [
        [1250],
        [3000],
        [4500],
    ]
    assert [sentences[i].characters[0].sentence_end_ts for i in (0, 1, 3)] == [
        2500,
        3750,
        5000,
    ]


def test_marker_only_prefix_preserves_role_inheritance():
    content = "【@miku】[00:01:00]【>C】\n\nA\n【@rin】【>C】\nB"
    sentences = sentences_from_kasugamuki(content, "s", {"miku": "m", "rin": "r"})
    assert [s.text for s in sentences] == ["A", "", "B"]
    assert sentences[0].singer_id == "m"
    assert sentences[2].singer_id == "r"


@pytest.mark.parametrize("alignment", ["", "ABC", "lrc", "LRLRL", "L R"])
def test_invalid_page_markers_are_visible_lyrics(alignment):
    content = f"【>{alignment}】A"
    assert not is_kasugamuki_content(content)
    assert [s.text for s in sentences_from_kasugamuki(content, "s")] == [content]


@pytest.mark.parametrize(
    "content,expected",
    [
        (r"\【>C】A", "【>C】A"),
        (r"\\【>C】A", "\\【>C】A"),
        ("A【>C】B", "A【>C】B"),
        ("【@+】【>C】A", "【>C】A"),
    ],
)
def test_visible_prefix_prevents_page_recognition(content, expected):
    assert not is_kasugamuki_content(content)
    assert [s.text for s in sentences_from_kasugamuki(content, "s")] == [expected]


def test_marker_shape_inside_ruby_is_lyric_text():
    sentences = sentences_from_kasugamuki("{【>C】|[00:01:00]し}\nB", "s")
    assert [s.text for s in sentences] == ["【>C】", "B"]


def test_page_marker_routes_plain_krl_through_frontend_import():
    from strange_uta_game.frontend.editor.timing.lyric_loader import (
        detect_lyric_format,
        parse_lyric_content,
    )

    content = "【>LR】\n[00:01.25]A\n[00:02]B\n【>C】\n[00:03:00]C"
    assert detect_lyric_format(content) == "krl"
    sentences, _, _, metadata = parse_lyric_content(content, "s")
    assert metadata["format"] == "krl"
    assert [s.text for s in sentences] == ["A", "B", "", "C"]
    assert sentences[0].characters[0].timestamps == [1250]


@pytest.mark.parametrize("export_romaji", [False, True])
def test_helper_overrides_only_change_the_target_marker(tmp_path, export_romaji):
    project = _project_with_lines(["か", "き", "く", "", "け"])
    singer = project.singers[0]
    for index, sentence in enumerate(project.sentences):
        for char in sentence.characters:
            char.add_timestamp(1000 + index * 1000)
    before = deepcopy(project)
    pages = KirakaraExporter().prepare_pages(project)
    service = ExportService()
    options = {
        "kirakara_auto_pagination": True,
        "export_romaji": export_romaji,
        "insert_singer_tags": True,
        "singer_map": {singer.id: "A"},
    }
    baseline = tmp_path / "auto.krl"
    custom = tmp_path / "custom.krl"
    assert service.export(project, "Kirakara", str(baseline), **options).success
    assert service.export(
        project,
        "Kirakara",
        str(custom),
        **options,
        kirakara_page_overrides={pages[0].key: "CLR"},
    ).success
    assert custom.read_bytes() == baseline.read_bytes().replace(
        "【>LRC】".encode(), "【>CLR】".encode(), 1
    )
    assert project == before


def test_stale_helper_settings_do_not_follow_changed_or_split_pages(tmp_path):
    project = _project_with_lines(["A", "B", "C"])
    page = KirakaraExporter().prepare_pages(project)[0]
    overrides = {page.key: "CLR"}
    project.sentences[1].characters[0].char = "Z"
    options = {
        "auto_pagination": True,
        "export_romaji": False,
        "page_overrides": overrides,
    }
    assert _export(tmp_path, project, **options) == "【>LRC】\nA\nZ\nC"
    project.sentences.insert(1, Sentence(singer_id=project.singers[0].id))
    assert _export(tmp_path, project, **options) == "【>C】\nA\n【>LR】\nZ\nC"


def test_invalid_or_disabled_helper_settings_use_the_original_output(tmp_path):
    project = _project_with_lines(["A", "B", "C"])
    page = KirakaraExporter().prepare_pages(project)[0]
    for alignment in ("LR", "XYZ"):
        assert (
            _export(
                tmp_path,
                project,
                auto_pagination=True,
                export_romaji=False,
                page_overrides={page.key: alignment},
            )
            == "【>LRC】\nA\nB\nC"
        )
    assert (
        _export(
            tmp_path, project, export_romaji=False, page_overrides={page.key: "CLR"}
        )
        == "A\nB\nC"
    )
