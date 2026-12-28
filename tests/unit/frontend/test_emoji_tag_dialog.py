"""分色助手只替换工程内的 @Emoji 行，保留其他自定义标签。"""

from strange_uta_game.frontend.export.emoji_tag_dialog import (
    DEFAULT_PARAMS,
    EmojiTagDialog,
    replace_emoji_tags,
    build_emoji_tag,
    strip_emoji_tags,
)


class TestStripEmojiTags:
    """strip_emoji_tags 正确清除 @Emoji 行"""

    def test_removes_at_emoji(self):
        custom = [
            "@Title=Test",
            "@Emoji=【太郎】,img.png,,NoDecor",
            "@Artist=Someone",
        ]
        result = strip_emoji_tags(custom)
        assert result == ["@Title=Test", "@Artist=Someone"]

    def test_removes_numbered_emoji(self):
        """@Emoji1=, @Emoji2= 等也应被清除"""
        custom = [
            "@Emoji1=【甲】,a.png",
            "@Emoji2=【乙】,b.png",
            "@TaggingBy=X",
        ]
        result = strip_emoji_tags(custom)
        assert result == ["@TaggingBy=X"]

    def test_case_insensitive(self):
        custom = ["@emoji=trigger,img.png", "@EMOJI2=t,img.png", "@Title=X"]
        result = strip_emoji_tags(custom)
        assert result == ["@Title=X"]

    def test_empty_list(self):
        assert strip_emoji_tags([]) == []

    def test_no_emoji_lines(self):
        custom = ["@Title=X", "@Artist=Y"]
        assert strip_emoji_tags(custom) == ["@Title=X", "@Artist=Y"]

    def test_preserves_order(self):
        custom = ["@A=1", "@Emoji=t,img.png", "@B=2", "@C=3"]
        result = strip_emoji_tags(custom)
        assert result == ["@A=1", "@B=2", "@C=3"]


class TestBuildEmojiTag:
    """build_emoji_tag 生成正确格式"""

    def test_basic(self):
        tag = build_emoji_tag("【太郎】", "img.png,,NoDecor,MarginRight=-170")
        assert tag == "@Emoji=【太郎】,img.png,,NoDecor,MarginRight=-170"

    def test_single_field(self):
        tag = build_emoji_tag("【花子】", "透明画像1x1.png")
        assert tag == "@Emoji=【花子】,透明画像1x1.png"

    def test_default_params(self):
        tag = build_emoji_tag("【X】", DEFAULT_PARAMS)
        assert tag.startswith("@Emoji=【X】,透明画像1x1.png")


def test_replace_emoji_tags_preserves_other_custom_tags():
    custom = ["@Foo=1", "@Emoji=【旧】,old.png", "@Bar=2"]
    singers = [
        ("太郎", "【太郎】", "img.png,,NoDecor"),
        ("空", "", "ignore.png"),
        ("花子", "【花子】", "img2.png"),
    ]
    assert replace_emoji_tags(custom, singers) == [
        "@Foo=1", "@Bar=2", "@Emoji=【太郎】,img.png,,NoDecor", "@Emoji=【花子】,img2.png",
    ]

def test_helper_reuses_image_options_without_copying_the_trigger(qtbot, tmp_path, monkeypatch):
    from strange_uta_game.frontend.settings.app_settings import AppSettings

    monkeypatch.setattr(AppSettings, "get_config_dir", staticmethod(lambda: tmp_path))
    first = EmojiTagDialog(
        [("1", "甲")], existing_tags={"【甲】": ("first.png", "", "NoDecor")}
    )
    qtbot.addWidget(first)
    first._on_accept()

    second = EmojiTagDialog([("2", "乙")])
    qtbot.addWidget(second)
    assert second.get_singer_params() == [("乙", "【乙】", "first.png,,NoDecor")]
