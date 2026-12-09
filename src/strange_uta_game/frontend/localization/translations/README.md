# app translations

本目录存放 app 自己的 Qt 翻译文件（zh_CN / en_US / ja_JP）：

- `app.ja_JP.ts` / `app.en_US.ts` — 由 `scripts/extract_ts.py`（AST 抽取器）扫描源码生成，
  再按 `scripts/translations_ja_JP.json` / `scripts/translations_en_US.json` 灌入译文。
- `app.zh_CN.ts` — 源串本身即简体中文，由 `app.ja_JP.ts` 恒等派生
  （`source == translation`），因此与 ja_JP 的条目集合始终一致。
- `app.*.qm` — `lrelease` 编译产物，运行时实际加载的是它们。

注意：源字符串本身就是简体中文。`zh_CN` 的 `.qm` 即使为空或缺失，运行时 `tr()`
会回落到源字符串，行为正确。

qfluentwidgets 自己的翻译由其包内 `:/qfluentwidgets/i18n/qfluentwidgets.<locale>.qm`
提供，不需要我们维护——见 `manager.py::_build_fluent_translator`。

## 推荐流程（一键）

```bash
python scripts/update_translations.py
```

该脚本封装完整流水线：AST 抽取刷新 ja_JP / en_US 的 `.ts`（location 全自动）→
灌入 JSON 译文 → 由 ja_JP 派生 zh_CN 恒等映射 → `lrelease` 编译三份 `.qm`。

**为什么三种语言统一用 AST 抽取器，而不是 pylupdate6**：pylupdate6 只认
`self.tr("字面量")` 直呼形态，且只扫 `frontend/**/*.py`。后端 `ui_text` /
`worker_text`、`updater_app` 的 `UpdaterUI` / `Installer` /
`UpdateProgressWindow`、`AiTimingSeparation` 等条目它根本抽不到，不会写进
zh_CN / en_US 的 `.ts`（历史事故：ja_JP 3171 条，zh/en 各 2343 条，少 828 条，
其中 `BackendMessages` 480 条 + `UpdaterLog` 149 条整段缺失；ja 因为一直走
AST 抽取才保住）；已经写进 `.ts` 却没能被重新抽到的条目还会被标成
`type="vanished"`，`lrelease` 直接跳过。

`extract_ts.py` 覆盖 `tr` 族调用（`self.tr` / 裸 `tr` / `_tr` 别名）、
`ui_text` / `worker_text`（后端提示）、`translate_noop`（静态选项标记）
以及更新器的 `log.*` 文案，扫描范围含 `src/strange_uta_game` 与 `updater_app`。

**译文的唯一真源是 `scripts/translations_*.json`**。抽取会按
`(context, source)` 从目标 `.ts` 回读已有译文（JSON 未收录的条目因此保留），
但随后 `apply_translations.py` 会把 JSON 命中的 source 无条件覆盖成 JSON 的
值。所以不要直接手改 `.ts` 里的译文——下次流水线会把它们覆盖掉；要改就改
JSON，再用 `--show-unmatched` 检查缺口。
