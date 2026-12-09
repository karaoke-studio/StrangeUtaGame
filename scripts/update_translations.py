"""翻译资源流水线：AST 抽取 .ts → 灌入 JSON 译文 → 编译 .qm。

用法（仓库根目录）::

    python scripts/update_translations.py

三种语言共用**同一套抽取器**（``scripts/extract_ts.py``，AST 实现）：

- 它能识别 ``self.tr`` / 裸 ``tr`` / ``_tr`` 别名、``ui_text`` /
  ``worker_text``（后端提示）、``translate_noop``（静态选项标记）以及
  更新器的 ``log.*`` 日志文案；
- 扫描范围覆盖 ``src/strange_uta_game`` 与 ``updater_app``；
- 因此「后端模板」「更新器日志」这类上下文也能进 ``.ts`` 并被翻译。

为什么不再用 pylupdate6：它只认 ``self.tr("字面量")`` 直呼形态，且只扫
``frontend/**/*.py``。后端 ``ui_text`` / ``worker_text``、``updater_app`` 的
``UpdaterUI`` / ``Installer`` / ``UpdateProgressWindow``、
``AiTimingSeparation`` 等条目它根本抽不到——它们不会写进 zh_CN / en_US 的
``.ts``，``.qm`` 里也就没有译文。以引入本脚本之前的状态为例：ja_JP 有 3171
条，zh_CN / en_US 各只有 2343 条，少 828 条，其中 ``BackendMessages`` 480 条
+ ``UpdaterLog`` 149 条整段缺失（ja_JP 因为一直走 AST 抽取才保住）。此外，
已经写进 ``.ts``、后来 pylupdate6 又没能重新抽到的条目会被标成
``type="vanished"``，``lrelease`` 不编译 vanished 条目。旧的「恢复误标
vanished」补救逻辑同样只扫 frontend 正则，救不回来；本脚本改用 AST 后该
补救逻辑已不再需要。

各语言的处理：

- ``ja_JP``：AST 抽取 → 用 ``scripts/translations_ja_JP.json`` 灌译文；
- ``en_US``：AST 抽取（保留该文件已有译文）→ 用
  ``scripts/translations_en_US.json`` 灌译文；
- ``zh_CN``：源串本身就是简体中文，由 ``app.ja_JP.ts`` 派生**恒等映射**
  （``source == translation``），所以必须在 ja_JP 之后执行。

译文真源是 ``scripts/translations_*.json``：抽取会按 ``(context, source)``
从目标 ``.ts`` 回读已有译文（JSON 未收录的条目因此不会丢），但随后的
``apply_translations`` 会把 JSON 命中的 source **无条件覆盖**成 JSON 的值并
去掉它的 ``type="unfinished"``。所以不要直接手改 ``.ts`` 里的译文——下次
流水线会覆盖它；要改就改 JSON。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TS_DIR = ROOT / "src/strange_uta_game/frontend/localization/translations"
# 顺序有意义：zh_CN 由 ja_JP 派生（恒等映射），必须排在 ja_JP 之后。
TS_FILES = ["app.ja_JP.ts", "app.en_US.ts", "app.zh_CN.ts"]


def _run(cmd: list) -> None:
    print("  $", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f"命令失败: {cmd}\n{proc.stdout}\n{proc.stderr}")
    tail = (proc.stdout or "").strip().splitlines()
    for line in tail[-4:]:
        print("   ", line)
    # 成功返回也可能带告警：extract_ts 遇到非 UTF-8 源码或语法错误只往 stderr
    # 打一行 skip 就 continue（返回码仍是 0），被吞掉就会静默少抽一些字符串，
    # 进而从三语 .ts / .qm 里消失。这里把它透传出来。
    err_tail = (proc.stderr or "").strip().splitlines()
    if err_tail:
        print("   [stderr]")
        for line in err_tail[-6:]:
            print("    ", line)


def _find_tool(*names: str) -> str:
    for name in names:
        if shutil.which(name):
            return name
    sys.exit(f"未找到工具（尝试过: {', '.join(names)}），请先安装 PySide6/PyQt6 工具链")


def main() -> int:
    lrelease = _find_tool("pyside6-lrelease", "lrelease", "lrelease6")

    for name in TS_FILES:
        ts_path = TS_DIR / name
        lang = Path(name).stem.split(".", 1)[1]  # app.zh_CN.ts -> zh_CN
        print(f"\n== {name} ==")
        if lang == "zh_CN":
            # 恒等映射：源串即简体中文，直接由 ja_JP.ts 派生（不单独扫源码，
            # 保证 zh_CN 与 ja_JP 的条目集合始终一致）。
            _run([sys.executable, "scripts/build_zh_CN.py"])
        else:
            _run(
                [
                    sys.executable,
                    "scripts/extract_ts.py",
                    "--ts",
                    str(ts_path),
                    "--language",
                    lang,
                ]
            )
            _run(
                [
                    sys.executable,
                    "scripts/apply_translations.py",
                    "--lang",
                    lang,
                ]
            )
        _run([lrelease, str(ts_path)])

    print("\n完成：.ts 已按 AST 抽取刷新（三种语言同源），.qm 已重新编译。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
