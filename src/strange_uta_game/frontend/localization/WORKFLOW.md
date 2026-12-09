# 本地化工作流（i18n workflow）

新增/改动 UI 时按本文档操作，三种语言（zh_CN / ja_JP / en_US）保持同步。

---

## 一、约束（写代码时遵守）

### 1. 用 `tr` 包裹所有用户可见字符串

| 场景 | 写法 |
| --- | --- |
| QWidget 子类（`self.tr` 可用） | `self.tr("中文源串")` |
| 别名（频繁调用） | 函数顶部 `tr = self.tr` 然后 `tr("...")` |
| 模块函数 / 非 QObject | `QCoreApplication.translate("Ctx", "...")` |
| 后端产生的用户提示 | 从 `strange_uta_game.messages` 导入 `ui_text`，使用 `ui_text("无法读取歌词文件: {e}").format(e=exc)`。命令行独立运行时使用源文，界面启动后按当前语言翻译。 |
| 静态选项和持久化标识 | 用 `translate_noop("上下文", "源串")` 标记可抽取的文本，界面显示时再翻译。 |
| 一组工具函数共用同一上下文 | 定义 `def _tr(s): return QCoreApplication.translate("Ctx", s)`，后续 `_tr("...")` |

**只有字符串字面量被自动抽取**。`self.tr(variable)` / `self.tr(some_dict[key])` 抽取器拿不到。
解决：在同类同 scope 内显式哑调用每个字面量（参见 `ShortcutSubInterface._register_action_strings_for_extractor`、`SettingsInterface._tab_display_text`）。

### 2. format-string 时把变量换成 `{name}`

UI 文案禁止用 f-string 拼接。否则不同语言无法重排词序。

```python
# ❌
self.tr(f"已删除 {n} 条")
# ✅
self.tr("已删除 {n} 条").format(n=n)
```

### 3. 持久化 key 不要 tr

config.json 中的 key、格式枚举值（如 `"Nicokara (带注音)"` 用作 `_FMT_TO_IDX` key）保持源串；仅在 UI **显示**那一刻 tr 翻译。模式：

```python
items=[tr("LRC (增强型)"), tr("LRC (逐行)"), ...]   # 显示
# 保存读取仍按索引 ↔ 原 key 映射
```

### 4. 多语言下的 UI 大小

英文/日文长度可能比中文长 1.5~2 倍。对窗口/按钮：

- `setMinimumWidth(N)`：保证不被裁断（参考 timing/toolbar.py 的 `setMinimumWidth(110)`）
- 避免 `setFixedWidth`，用 `setMaximumWidth` 设上限即可
- 长 ComboBox 选项 → `combo.setMinimumWidth(180)`

---

## 二、SettingCard 子类的热更新

`SubSettingInterface` 提供两套登记 API（见 `sub_interfaces/base.py`）：

```python
self._tr_register(card, title_source="…", content_source="…", suffix_source="…")
self._tr_register_text(widget, "setText" | "setToolTip" | "setPlaceholderText", "源串")
```

登记后 base 类的 `_rebuild_for_language_change()` 自动遍历刷新——子页面通常不需要再写 changeEvent。

**特殊场景**：

- `ComboSettingCard` items 热更新：构造后调用 `card.set_item_sources(["源1","源2",...])`。
- 自定义 SettingCard（如 updater 模块 `_ProxyModeCard`）：自己写 `changeEvent`，按 `_tr(源)` 重设 titleLabel/contentLabel + 内部控件。

---

## 三、新增字符串后的发布步骤

```bash
# 一条命令跑完：AST 抽取 ja/en .ts → 灌 JSON 译文 → 派生 zh_CN → 编译 .qm
pip install pyside6                        # 仅开发期需要 lrelease
python scripts/update_translations.py
pip uninstall pyside6 PySide6_Essentials PySide6_Addons shiboken6 -y   # 运行时不需要
```

补充：

- 新串要同时补进 `scripts/translations_ja_JP.json` 与 `scripts/translations_en_US.json`；
  没补的会以 `type="unfinished"` 落盘（运行时回落到中文源串）。
- 查漏翻（两种语言分别查；该命令会顺带重写对应 `.ts`，不是只读检查）：
  `python scripts/apply_translations.py --lang ja_JP --show-unmatched`
  `python scripts/apply_translations.py --lang en_US --show-unmatched`
- 需要只改单一语言/调试时才手动逐步跑（注意 `--ts` 要给完整仓库内路径，
  `apply_translations` 只认 `src/strange_uta_game/frontend/localization/translations/` 下的文件）：
  `python scripts/extract_ts.py --ts src/strange_uta_game/frontend/localization/translations/app.<lang>.ts --language <lang>`
  → `python scripts/apply_translations.py --lang <lang>` → `pyside6-lrelease <ts>`；
  zh_CN 用 `build_zh_CN.py` 从 ja_JP 派生。
- **三种语言必须同源（同一 AST 抽取器）**。不要对 zh/en 改用 pylupdate6：它只扫
  `frontend/**/*.py`，抽不到后端 `ui_text` / `worker_text` 与 `updater_app` 的条目
  （这些条目会直接从 `.ts` 里缺失），已写进 `.ts` 却抽不到的还会被标成
  `type="vanished"`、被 lrelease 跳过（详见 `translations/README.md` 的历史事故说明）。
- **译文的唯一真源是 `scripts/translations_*.json`**；流水线会用 JSON 覆盖 `.ts`
  里命中的译文，所以别直接手改 `.ts`。

---

## 四、新增一门语言（如 en_US 之后加 ko_KR）

1. `manager.py` `AVAILABLE_LANGUAGES` 加：
   ```python
   Language(code="ko_KR", native_name="한국어", qlocale_name="ko_KR"),
   ```
2. 把 `ko_KR` 加进 `scripts/update_translations.py` 的 `TS_FILES`（该列表是硬编码的，
   一键流水线只刷新列表里的语言），并确认它排在 `app.ja_JP.ts` 之后。
3. 新建 `scripts/translations_ko_KR.json`（空字典即可），然后跑
   `python scripts/update_translations.py` —— `extract_ts` 会按 `--ts` / `--language`
   新建 `app.ko_KR.ts`，`apply_translations --lang ko_KR` 再从 JSON 灌译文；
   没译的条目留 `type="unfinished"`，可分批补 JSON 后重跑。

---

## 五、自检（pseudo 模式）

切到「⟦pseudo⟧」可一眼看出哪些字符串没 tr 包裹（普通文字被 `⟦⟧` 包起，未包裹的中文保持原样）。

```bash
# 跑一次未包裹中文扫描（自动启发式）
python scripts/find_unwrapped.py
```

结果中可能有 logging / config sentinel 等非 UI 字符串，是预期的；要看的是 UI 控件构造期的字面量。

---

## 六、典型陷阱

| 现象 | 根因 | 解决 |
| --- | --- | --- |
| 切语言后某文字没刷 | 用 `self.tr(变量)` 或类常量字面量 | 加显式 `self.tr("字面")` 哑调用，或重写 changeEvent 主动 setText |
| 切语言后某下拉项没刷 | ComboBox items 仅在构造时填一次 | `set_item_sources([源串...])` 或 changeEvent 内 clear+addItems |
| en_US 翻译后某条仍是中文 | translations_en_US.json 缺这条 | apply_translations 输出会列出，补 JSON 即可 |
| 按钮文字被裁断 | 翻译变长 | `setMinimumWidth` 或缩短英文标签 |
| pseudo 模式 ⟦字符⟧ 没出现 | 字面量没走 tr | grep 源码定位、补 tr |
| 状态/动态文本切语言后停在旧语种 | 文本由事件回调设置（如 lbl_status / lbl_audio_name），自然没在 changeEvent 中复跑 | 用**状态码**（如 `_status_state = "playing"`）+ `_tr_xxx(state)` 渲染；changeEvent 时按当前状态重渲染 |
| 自定义 SettingCard 子类（带内部按钮 / LineEdit / 多选）切语言不刷 | 内部子控件没在父类的 _tr_register 注册表里 | 在该 SettingCard 子类自己写 changeEvent，主动 setText/setPlaceholderText |
| InfoBar 显示 ctx 与抽取 ctx 错位（如 FileLoader 用 self._editor.tr） | Qt 按 self._editor.class 查上下文，抽取器按 enclosing class 归类 | 已由 `_FallbackTranslator` 处理（source-only 兜底）；无需额外动作 |

---

## 七、文件清单

| 路径 | 角色 |
| --- | --- |
| `scripts/extract_ts.py` | UTF-8 安全 AST 抽取器（自识别 `def _tr / lambda` 别名上下文） |
| `scripts/apply_translations.py` | JSON → .ts 灌入（`--lang` 切换语言） |
| `scripts/build_zh_CN.py` | 由 ja_JP.ts 派生恒等 zh_CN.ts |
| `scripts/find_unwrapped.py` | 启发式扫描未包裹中文，限 UI 上下文 |
| `scripts/translations_*.json` | 各语言的 source → translation 字典 |
| `src/strange_uta_game/frontend/localization/translations/app.<lang>.ts` | Qt Linguist 源文件（提交，便于审阅 diff） |
| `src/strange_uta_game/frontend/localization/translations/app.<lang>.qm` | 运行时加载的二进制（提交，避免发布时再编译） |
| `src/strange_uta_game/frontend/localization/manager.py` | `install_translators` / `apply_language` / `AVAILABLE_LANGUAGES` |
| `src/strange_uta_game/frontend/settings/sub_interfaces/base.py` | `_tr_register` 注册中心 + `_rebuild_for_language_change` |
