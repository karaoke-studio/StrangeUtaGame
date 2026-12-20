"""快捷键默认值迁移：Ctrl+A 改为全选后的旧默认键位迁移。

规则：
- ``analyze_rubies_selected`` 仍是旧默认 ``CTRL+A``（短按）→ 当前平台默认键；
- ``analyze_rubies_by_line`` 仍是旧默认 ``CTRL+SHIFT+A``（短按）→ 空（不绑定）；
- 用户改过的值 / 多键绑定 / ``:long`` 长按保持原样；
- 迁移一次性：写回 ``shortcut_defaults_rev`` 标记后不再重复；
- 独立版（文件）与 embedded（provider）都要迁移并写回。
"""

import sys
from copy import deepcopy

import pytest

from strange_uta_game.frontend.settings.app_settings import (
    SHORTCUT_DEFAULTS_MAC_REV,
    SHORTCUT_DEFAULTS_REV,
    AppSettings,
    _is_legacy_default_binding,
    platform_shortcut_updates,
)

_SELECTED = "CTRL+ALT+3:short" if sys.platform == "darwin" else "CTRL+SHIFT+3:short"
_FIRST, _LAST = (
    ("CTRL+UP", "CTRL+DOWN") if sys.platform == "darwin" else ("CTRL+HOME", "CTRL+END")
)


class _MemProvider:
    def __init__(self, data):
        self.main = deepcopy(data)
        self.save_calls = 0

    def load(self):
        return deepcopy(self.main)

    def save(self, data):
        self.main = deepcopy(data)
        self.save_calls += 1

    def save_partial(self, payload):
        for path, value in payload.items():
            node = self.main
            keys = path.split(".")
            for key in keys[:-1]:
                node = node.setdefault(key, {})
            node[keys[-1]] = deepcopy(value)
        self.save_calls += 1

    def load_extra(self, key, default):
        return default

    def save_extra(self, key, data):
        pass


def _legacy_shortcuts():
    return {
        "timing_mode": {
            "analyze_rubies_selected": "CTRL+A:short",
            "analyze_rubies_by_line": "CTRL+SHIFT+A:short",
        },
        "edit_mode": {
            "analyze_rubies_selected": "CTRL+A:short",
            "analyze_rubies_by_line": "CTRL+SHIFT+A:short",
        },
    }


def test_legacy_default_binding_helpers():
    assert not _is_legacy_default_binding("", "CTRL+A")
    assert not _is_legacy_default_binding(None, "CTRL+A")
    assert _is_legacy_default_binding("CTRL+A", "CTRL+A")
    assert _is_legacy_default_binding("CTRL+A:short", "CTRL+A")
    assert _is_legacy_default_binding(" ctrl+shift+a : SHORT ", "CTRL+SHIFT+A")
    # 多键绑定、长按都属于用户自定义
    assert not _is_legacy_default_binding("CTRL+A:short,CTRL+B:short", "CTRL+A")
    assert not _is_legacy_default_binding("CTRL+A:long", "CTRL+A")
    assert not _is_legacy_default_binding("CTRL+SHIFT+A:long", "CTRL+SHIFT+A")


def test_provider_migrates_unchanged_defaults_in_both_modes():
    provider = _MemProvider({"shortcuts": _legacy_shortcuts()})
    settings = AppSettings(provider=provider)

    for mode in ("timing_mode", "edit_mode"):
        assert settings.get(f"shortcuts.{mode}.analyze_rubies_selected") == _SELECTED
        assert settings.get(f"shortcuts.{mode}.analyze_rubies_by_line") == ""
        # 已写回宿主存储
        assert provider.main["shortcuts"][mode]["analyze_rubies_selected"] == _SELECTED
        assert provider.main["shortcuts"][mode]["analyze_rubies_by_line"] == ""
    assert provider.main["shortcut_defaults_rev"] == SHORTCUT_DEFAULTS_REV


def test_provider_keeps_customized_shortcuts():
    custom = {
        "analyze_rubies_selected": "CTRL+SHIFT+X:short",
        "analyze_rubies_by_line": "CTRL+SHIFT+A:short,CTRL+B:short",
    }
    provider = _MemProvider({
        "shortcuts": {"timing_mode": custom.copy(), "edit_mode": custom.copy()}
    })
    settings = AppSettings(provider=provider)

    for mode in ("timing_mode", "edit_mode"):
        for action, value in custom.items():
            assert settings.get(f"shortcuts.{mode}.{action}") == value


def test_provider_keeps_long_press_bindings():
    """只改了触发方式（:long）也是用户自定义，不能当作旧默认迁移。"""
    provider = _MemProvider(
        {
            "shortcuts": {
                "timing_mode": {
                    "analyze_rubies_selected": "CTRL+A:long",
                    "analyze_rubies_by_line": "CTRL+SHIFT+A:long",
                },
                "edit_mode": {
                    "analyze_rubies_selected": "CTRL+A:long",
                    "analyze_rubies_by_line": "CTRL+SHIFT+A:long",
                },
            }
        }
    )
    settings = AppSettings(provider=provider)

    for mode in ("timing_mode", "edit_mode"):
        assert settings.get(f"shortcuts.{mode}.analyze_rubies_selected") == "CTRL+A:long"
        assert (
            settings.get(f"shortcuts.{mode}.analyze_rubies_by_line")
            == "CTRL+SHIFT+A:long"
        )


def test_provider_migrates_legacy_flat_schema():
    provider = _MemProvider(
        {
            "shortcuts": {
                "analyze_rubies_selected": "CTRL+A:short",
                "analyze_rubies_by_line": "CTRL+SHIFT+A:short",
            }
        }
    )
    settings = AppSettings(provider=provider)

    for mode in ("timing_mode", "edit_mode"):
        assert settings.get(f"shortcuts.{mode}.analyze_rubies_selected") == _SELECTED
        assert settings.get(f"shortcuts.{mode}.analyze_rubies_by_line") == ""
    # 通用迁移仍会同步旧扁平键，平台迁移只处理分模式的键位。
    assert provider.main["shortcuts"]["analyze_rubies_selected"] == "CTRL+SHIFT+3:short"
    assert provider.main["shortcuts"]["analyze_rubies_by_line"] == ""


def test_provider_with_current_rev_does_not_write():
    """已迁移过（有 rev 标记）且值为新默认时，加载不产生写。"""
    provider = _MemProvider(
        {
            "shortcuts": {
                "timing_mode": {
                    "analyze_rubies_selected": "CTRL+SHIFT+3:short",
                    "analyze_rubies_by_line": "",
                },
                "edit_mode": {
                    "analyze_rubies_selected": "CTRL+SHIFT+3:short",
                    "analyze_rubies_by_line": "",
                },
            },
            "shortcut_defaults_rev": SHORTCUT_DEFAULTS_REV,
            "shortcut_defaults_mac_rev": SHORTCUT_DEFAULTS_MAC_REV,
            # 跳过词典版本引导写入（既有行为），只观察快捷键迁移
            "applied_dictionary_version": 999,
        }
    )
    AppSettings(provider=provider)
    assert provider.save_calls == 0


def test_migration_is_one_time_after_user_reselects_old_default():
    """迁移后用户主动改回旧默认键，reload 不应再次改掉。"""
    provider = _MemProvider({"shortcuts": _legacy_shortcuts()})
    settings = AppSettings(provider=provider)
    assert provider.main["shortcut_defaults_rev"] == SHORTCUT_DEFAULTS_REV

    # 模拟用户后来把「按行注音分析」重新绑回 CTRL+SHIFT+A
    settings.set("shortcuts.edit_mode.analyze_rubies_by_line", "CTRL+SHIFT+A:short")
    settings.save()
    settings.reload()

    assert (
        settings.get("shortcuts.edit_mode.analyze_rubies_by_line")
        == "CTRL+SHIFT+A:short"
    )


def test_standalone_file_migrates_and_persists(tmp_path):
    import json

    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"shortcuts": _legacy_shortcuts()}, ensure_ascii=False),
        encoding="utf-8",
    )

    settings = AppSettings(config_path=str(cfg))

    assert settings.get("shortcuts.timing_mode.analyze_rubies_selected") == _SELECTED
    assert settings.get("shortcuts.edit_mode.analyze_rubies_by_line") == ""

    disk = json.loads(cfg.read_text(encoding="utf-8"))
    for mode in ("timing_mode", "edit_mode"):
        assert disk["shortcuts"][mode]["analyze_rubies_selected"] == _SELECTED
        assert disk["shortcuts"][mode]["analyze_rubies_by_line"] == ""
    assert disk["shortcut_defaults_rev"] == SHORTCUT_DEFAULTS_REV


def test_standalone_one_time_after_user_reselects_old_default(tmp_path):
    """独立版同样是一次性迁移：用户改回旧默认键后重启保持不变。"""
    import json

    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"shortcuts": _legacy_shortcuts()}, ensure_ascii=False),
        encoding="utf-8",
    )
    AppSettings(config_path=str(cfg))

    disk = json.loads(cfg.read_text(encoding="utf-8"))
    disk["shortcuts"]["timing_mode"]["analyze_rubies_by_line"] = "CTRL+SHIFT+A:short"
    cfg.write_text(json.dumps(disk, ensure_ascii=False), encoding="utf-8")

    # 清共享实例缓存，模拟重启后重新加载
    AppSettings.reset_shared_instances()
    settings = AppSettings(config_path=str(cfg))

    assert (
        settings.get("shortcuts.timing_mode.analyze_rubies_by_line")
        == "CTRL+SHIFT+A:short"
    )


# ── rev 2：跳到首行 / 末行的新默认键不抢用户已占用的按键 ──


def test_new_jump_defaults_yield_to_keys_the_user_already_bound():
    provider = _MemProvider(
        {
            "shortcuts": {
                "timing_mode": {"tag_now": f"{_FIRST}:short"},
                "edit_mode": {"tag_now_editor": f"F9:short,{_LAST}"},
            },
            "shortcut_defaults_rev": 1,
        }
    )
    settings = AppSettings(provider=provider)

    assert settings.get("shortcuts.timing_mode.nav_first_line") == ""
    if sys.platform == "darwin":
        assert settings.get("shortcuts.timing_mode.nav_last_line") == ""
        assert settings.get("shortcuts.edit_mode.nav_first_line") == ""
    else:
        assert settings.get("shortcuts.timing_mode.nav_last_line") == f"{_LAST}:short"
        assert settings.get("shortcuts.edit_mode.nav_first_line") == f"{_FIRST}:short"
    assert settings.get("shortcuts.edit_mode.nav_last_line") == ""
    assert provider.main["shortcuts"]["timing_mode"]["nav_first_line"] == ""
    assert provider.main["shortcuts"]["edit_mode"]["nav_last_line"] == ""
    assert provider.main["shortcut_defaults_rev"] == SHORTCUT_DEFAULTS_REV == 3


def test_new_jump_defaults_keep_long_press_and_saved_choices():
    provider = _MemProvider(
        {
            "shortcuts": {
                # 长按与短按不冲突；用户已保存过新动作时不再改动
                "timing_mode": {"romanize_all": f"{_FIRST}:long"},
                "edit_mode": {
                    "romanize_all": f"{_FIRST}:short",
                    "nav_first_line": f"{_FIRST}:short",
                },
            },
            "shortcut_defaults_rev": 1,
        }
    )
    settings = AppSettings(provider=provider)

    assert settings.get("shortcuts.timing_mode.nav_first_line") == f"{_FIRST}:short"
    assert settings.get("shortcuts.edit_mode.nav_first_line") == f"{_FIRST}:short"


def test_rev_one_users_do_not_rerun_the_ctrl_a_migration():
    """rev 1 已迁移过 Ctrl+A；升到 rev 2 时用户后来绑回的旧键保持原样。"""
    provider = _MemProvider(
        {
            "shortcuts": {
                "edit_mode": {"analyze_rubies_by_line": "CTRL+SHIFT+A:short"},
            },
            "shortcut_defaults_rev": 1,
        }
    )
    settings = AppSettings(provider=provider)

    assert (
        settings.get("shortcuts.edit_mode.analyze_rubies_by_line")
        == "CTRL+SHIFT+A:short"
    )
    assert provider.main["shortcut_defaults_rev"] == SHORTCUT_DEFAULTS_REV


def test_rev3_clears_old_defaults_without_replaying_rev1():
    provider = _MemProvider({
        "shortcut_defaults_rev": 2,
        "shortcut_defaults_mac_rev": SHORTCUT_DEFAULTS_MAC_REV,
        "shortcuts": {"edit_mode": {
            "undo": "CTRL+Z:short",
            "clear_all_checkpoints": r"CTRL+\:short",
            "save": "CTRL+S:long",
            "analyze_rubies_selected": "CTRL+A:short",
        }},
    })
    settings = AppSettings(provider=provider)
    assert settings.get("shortcuts.edit_mode.undo") == "CTRL+Z:short"
    assert settings.get("shortcuts.edit_mode.clear_all_checkpoints") == ""
    assert settings.get("shortcuts.edit_mode.save") == "CTRL+S:long"
    assert settings.get("shortcuts.edit_mode.analyze_rubies_selected") == "CTRL+A:short"
    settings.set("shortcuts.edit_mode.clear_all_checkpoints", r"CTRL+\:short")
    settings.save()
    assert AppSettings(provider=provider).get("shortcuts.edit_mode.clear_all_checkpoints") == r"CTRL+\:short"


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_platform_migration_respects_custom_shortcuts_and_global_version(platform):
    current = {
        "timing_mode": {
            "bulk_change": "CTRL+H:short",
            "nav_first_line": "CTRL+HOME",
            "nav_last_line": "CTRL+END:short",
            "analyze_rubies_selected": "F7:short",
            "redo": "CTRL+Y:short",
        },
        "edit_mode": {
            "bulk_change": "CTRL+H:long",
            "nav_first_line": "",
            "nav_last_line": "CTRL+END:short,F9:short",
            "analyze_rubies_selected": "CTRL+SHIFT+3:short",
            "redo": "CTRL+Y:short",
        },
    }
    raw = {
        "shortcut_defaults_rev": 3,
        "shortcuts": {**current, "play_pause": "P:short", "bulk_change": "F8:short"},
    }
    changes = platform_shortcut_updates(platform, raw, current)
    if platform == "win32":
        assert changes == {}
        return

    assert changes == {
        "shortcut_defaults_mac_rev": SHORTCUT_DEFAULTS_MAC_REV,
        "shortcuts.timing_mode.bulk_change": "CTRL+H:long",
        "shortcuts.timing_mode.nav_first_line": "",
        "shortcuts.timing_mode.nav_last_line": "CTRL+END:short,F9:short",
        "shortcuts.timing_mode.analyze_rubies_selected": "CTRL+ALT+3:short",
        "shortcuts.edit_mode.analyze_rubies_selected": "CTRL+ALT+3:short",
    }
    raw["shortcut_defaults_mac_rev"] = SHORTCUT_DEFAULTS_MAC_REV
    assert platform_shortcut_updates(platform, raw, current) == {}


def test_mac_shared_shortcut_conflicts_cover_timing_and_edit_bindings():
    """通用快捷键的冲突检查覆盖打轴和编辑模式的绑定。"""
    defaults = {
        "bulk_change": "CTRL+H:short",
        "analyze_rubies_selected": "CTRL+SHIFT+3:short",
        "nav_first_line": "CTRL+HOME",
        "nav_last_line": "CTRL+END:short",
    }
    shortcuts = {
        "timing_mode": {**defaults, "tag_now": "D:short,CTRL+SHIFT+H:short"},
        "edit_mode": {**defaults, "tag_now_editor": "CTRL+UP:short,CTRL+DOWN:long"},
    }
    provider = _MemProvider({"shortcut_defaults_rev": 3, "shortcuts": shortcuts})
    provider.save_partial(platform_shortcut_updates("darwin", provider.load(), shortcuts))

    expected = {
        "bulk_change": "",
        "analyze_rubies_selected": "CTRL+ALT+3:short",
        "nav_first_line": "",
        "nav_last_line": "CTRL+DOWN:short",
    }
    for mode, action in (("timing_mode", "tag_now"), ("edit_mode", "tag_now_editor")):
        saved = provider.main["shortcuts"][mode]
        assert {key: saved[key] for key in defaults} == expected
        assert saved[action] == shortcuts[mode][action]


def test_first_launch_preserves_global_revision_and_saves_platform_defaults(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(AppSettings, "get_config_dir", staticmethod(lambda: tmp_path))
    settings = AppSettings()
    assert settings.get("shortcut_defaults_rev") == SHORTCUT_DEFAULTS_REV
    assert settings.get("shortcuts.timing_mode.analyze_rubies_selected") == _SELECTED
    if sys.platform == "darwin":
        assert settings.get("shortcut_defaults_mac_rev") == SHORTCUT_DEFAULTS_MAC_REV
    else:
        assert settings.get("shortcut_defaults_mac_rev") is None

    settings.set("shortcuts.edit_mode.bulk_change", "CTRL+H:short")
    settings.save()
    settings.reload()
    assert settings.get("shortcuts.edit_mode.bulk_change") == "CTRL+H:short"
