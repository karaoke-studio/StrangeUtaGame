"""AutoCheck「额外check规则 → 汉字后空格视为停顿点」设置项测试。"""

from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.settings.sub_interfaces.auto_check import (
    AutoCheckSubInterface,
)


class _SettingsStub:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.save_count = 0

    def get(self, path, default=None):
        return self.values.get(path, default)

    def set(self, path, value):
        self.values[path] = value

    def save(self):
        self.save_count += 1


KEY = "check_space_as_line_end_after_kanji"
PATH = f"auto_check.{KEY}"


def test_default_is_on():
    defaults = AppSettings.DEFAULT_SETTINGS["auto_check"]
    assert defaults[KEY] is True


def test_rule_item_present(qapp):
    page = AutoCheckSubInterface()
    labels = dict(page.card_check_rules._items)
    assert KEY in labels
    assert "汉字" in labels[KEY]
    page.deleteLater()
    qapp.processEvents()


def test_load_and_collect_round_trip(qapp):
    page = AutoCheckSubInterface()
    settings = _SettingsStub()
    page.load_settings(settings)
    assert page.card_check_rules.values()[KEY] is True  # 缺键 → 默认开

    values = page.card_check_rules.values()
    values[KEY] = False
    page.card_check_rules.setValues(values)
    page.collect_settings(settings)
    assert settings.values[PATH] is False

    # 关闭后再加载应回显关闭状态
    page.load_settings(settings)
    assert page.card_check_rules.values()[KEY] is False

    page.deleteLater()
    qapp.processEvents()
