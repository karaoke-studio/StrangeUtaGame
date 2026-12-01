"""唤起独立 ``Updater.exe`` 接管更新流程。

设计要点：

1. **位置约定** —— ``Updater.exe`` 与主程序 ``StrangeUtaGame.exe`` 同目录。这是
   PyInstaller 单目录打包后最自然的位置；``build.py`` 会保证拷贝到位。
   开发环境下（直接 ``python main.py``）不应该出现 Updater.exe，因此本模块在
   未找到 Updater.exe 时返回 ``Result(launched=False, reason=...)``，由调用方
   决定如何提示。

2. **不被自身锁定** —— Updater.exe 也是 Windows 进程，正在运行时不能被替换。
   我们在调起前把 Updater.exe 复制到 ``%TEMP%/StrangeUtaGameUpdater/Updater.exe``
   再执行 temp 副本；安装完毕后由 Updater.exe 自己清理临时目录。

3. **主程序退出顺序** —— 主程序退出后 Updater.exe 才能解锁 ``StrangeUtaGame.exe``
   与 ``_internal/``。本模块在 ``launch_updater`` 中传入主程序 PID，由 Updater
   等待 PID 退出后再开始替换；调用方在调用本函数后应立刻 ``QApplication.quit``。

4. **自更新** —— 主程序在启动 Updater 之前，先尝试从远端 app part zip 中提取
   新的 Updater.exe 并替换本地版本，确保旧 updater 也能被更新。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from PyQt6.QtCore import QCoreApplication

log = logging.getLogger(__name__)


def _tr(s: str) -> str:
    return QCoreApplication.translate("Installer", s)

# 与主程序同目录下的 Updater.exe 名字。
UPDATER_EXE_NAME = "Updater.exe"
# onedir 版 Updater（v1.2.3+ 与主程序共享 _internal）。
UPDATER_EX_NAME = "UpdaterEx.exe"
# 临时目录名（在 %TEMP% 下）。
TMP_DIR_NAME = "StrangeUtaGameUpdater"


@dataclass
class LaunchPlan:
    """启动 Updater 的输入参数（供 :func:`launch_updater` 使用）。"""
    app_dir: Path                                   # 主程序所在目录
    app_exe_name: str                               # 主程序 EXE 文件名
    target_version: str                             # 目标版本号（纯版本号，非 tag）
    target_tag: str                                 # 远端 release tag
    asset_name: str                                 # 资产文件名（zip）
    download_urls: List[Tuple[str, str]]            # [(source_id, url), ...]
    proxy_url: str = ""                             # 例 ``http://127.0.0.1:7890``
    internal_dir_name: str = "_internal"            # PyInstaller 内部目录名
    expected_sha256: str = ""                       # 可选：发布方提供的 SHA256
    launch_after_update: bool = True                # 安装完是否自动启动主程序
    locale: str = ""                                # UI 语言（如 "ja_JP"），空=自动

    # 仅供 LaunchPlan.command_args 内部使用
    extras: List[str] = field(default_factory=list)

    def command_args(self, updater_exe: Path, current_pid: int) -> List[str]:
        """生成传给 Updater.exe 的命令行参数。"""
        args: List[str] = [str(updater_exe)]
        args += ["--app-dir", str(self.app_dir)]
        args += ["--app-exe", self.app_exe_name]
        args += ["--target-version", self.target_version]
        args += ["--target-tag", self.target_tag]
        args += ["--asset-name", self.asset_name]
        args += ["--internal-name", self.internal_dir_name]
        args += ["--pid", str(current_pid)]
        if self.proxy_url:
            args += ["--proxy", self.proxy_url]
        if self.expected_sha256:
            args += ["--sha256", self.expected_sha256]
        if not self.launch_after_update:
            args += ["--no-launch"]
        if self.locale:
            args += ["--locale", self.locale]
        # ``--url`` 允许重复，按用户配置的源排序提供
        for source_id, url in self.download_urls:
            args += ["--url", f"{source_id}|{url}"]
        args += self.extras
        return args


@dataclass
class LaunchResult:
    """:func:`launch_updater` 的返回。"""
    launched: bool
    updater_path: str = ""
    temp_copy_path: str = ""
    pid: int = 0
    reason: str = ""


class UpdateCancelledError(Exception):
    """用户在更新准备阶段主动取消时抛出。"""


# ───────────────────────── 工具 ─────────────────────────


def find_app_dir() -> Path:
    """返回主程序根目录（与 ``Updater.exe`` 同级）。

    PyInstaller 模式下，``sys.executable`` 指向 ``StrangeUtaGame.exe``，因此
    其父目录就是我们要的根。开发环境下回退到项目根（``main.py`` 所在）。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # 开发环境兜底
    return Path(sys.argv[0]).resolve().parent


def find_app_exe_name() -> str:
    """主程序 EXE 文件名。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).name
    return "StrangeUtaGame.exe"


def find_updater_exe(app_dir: Optional[Path] = None) -> Optional[Path]:
    """定位 Updater；优先 ``UpdaterEx.exe``，回退 ``Updater.exe``。"""
    app_dir = app_dir or find_app_dir()
    for name in (UPDATER_EX_NAME, UPDATER_EXE_NAME):
        p = app_dir / name
        if p.exists():
            return p
    # 兼容：放在 _internal/updater/ 下的版本
    p2 = app_dir / "_internal" / "updater" / UPDATER_EXE_NAME
    if p2.exists():
        return p2
    return None


def _read_pe_subsystem(exe_path: Path) -> int:
    """读取 PE 头的 Subsystem 字段：2=GUI, 3=Console。失败返回 0。"""
    try:
        with open(exe_path, "rb") as f:
            f.seek(0x3C)
            pe_offset = int.from_bytes(f.read(4), "little")
            f.seek(pe_offset + 0x5C)
            return int.from_bytes(f.read(2), "little")
    except Exception:
        return 0


def _remove_dir_link(link: Path) -> None:
    """安全移除 junction/symlink，不跟随删除目标内容。"""
    try:
        if sys.platform == "win32":
            os.rmdir(str(link))
        else:
            os.unlink(str(link))
    except OSError:
        pass


def _create_dir_link(target: Path, link: Path) -> bool:
    """创建目录 junction（Windows）或 symlink（其他平台）。成功返回 True。"""
    if sys.platform == "win32":
        try:
            result = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            )
            return result.returncode == 0
        except OSError:
            return False
    else:
        try:
            os.symlink(str(target), str(link), target_is_directory=True)
            return True
        except OSError:
            return False


def _copy_updater_to_temp(updater_exe: Path) -> Path:
    """把 Updater EXE 复制到临时目录，避免自身被锁。

    优先用 junction 避免复制 _internal（快），junction 失败时回退到物理复制。
    更新器启动后会自行检测运行位置，新版更新器在 _relaunch_from_temp 里完成
    选择性复制——因此这里不自己做选择性复制，保持简单可靠。
    """
    tmp_dir = Path(tempfile.gettempdir()) / TMP_DIR_NAME
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dest = tmp_dir / updater_exe.name
    try:
        shutil.copy2(str(updater_exe), str(dest))
    except PermissionError:
        import time
        dest = tmp_dir / f"Updater-{int(time.time())}.exe"
        shutil.copy2(str(updater_exe), str(dest))

    # 创建 _internal link（对 onefile 打包无害，onedir 必需它来定位运行时）
    # junction 可能因权限等原因失败，此时回退到物理复制
    app_internal = updater_exe.parent / "_internal"
    tmp_internal = tmp_dir / "_internal"
    if app_internal.is_dir():
        # 安全移除旧的 junction 或目录（不跟随删除内容）
        try:
            _remove_dir_link(tmp_internal)
        except OSError:
            shutil.rmtree(str(tmp_internal), ignore_errors=True)
        if not tmp_internal.exists():
            if not _create_dir_link(app_internal, tmp_internal):
                log.info("[updater] junction 创建失败，改用物理复制…")
                log.info("[updater] 正在复制运行依赖到临时目录（首次可能较慢）…")
                shutil.copytree(str(app_internal), str(tmp_internal))
                log.info("[updater] 运行依赖复制完成")

    return dest


# ───────────────────────── 主入口 ─────────────────────────


def _fetch_remote_manifest(
    plan: LaunchPlan,
    proxies_dict: Optional[dict],
) -> Optional[dict]:
    """从各下载源尝试拉取 ``manifest-vX.Y.Z.json``，返回解析后的 dict 或 None。

    manifest 是一个小 JSON 文件，包含各 part 的 sha256 内容哈希，用于在下载
    app.zip 之前先判断是否需要更新，避免不必要的大文件下载。

    manifest 文件名从 ``plan.asset_name`` 派生：
    ``StrangeUtaGame-noWinIME-v1.0.3.zip`` → ``manifest-noWinIME-v1.0.3.json``
    """
    import requests

    manifest_filename = plan.asset_name.replace("StrangeUtaGame", "manifest", 1).replace(".zip", ".json")

    for _source_id, url in plan.download_urls:
        prefix = url.rsplit("/", 1)[0]
        manifest_url = f"{prefix}/{manifest_filename}"
        try:
            resp = requests.get(
                manifest_url,
                headers={"User-Agent": "StrangeUtaGame-MainApp/self-update"},
                proxies=proxies_dict,
                timeout=(5, 15),
                allow_redirects=True,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data.get("parts"), dict):
                    log.info("[self-update] manifest 获取成功（version=%s）", data.get("version"))
                    return data
        except Exception as e:
            log.debug("[self-update] manifest 拉取失败（%s）: %s", _source_id, e)
    return None


def _read_local_manifest(plan: LaunchPlan) -> Optional[dict]:
    """读取本地 ``_internal/.installed_manifest.json``，不存在或解析失败返回 None。"""
    p = plan.app_dir / plan.internal_dir_name / ".installed_manifest.json"
    if not p.exists():
        return None
    try:
        import json
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _verify_zip_sha256(zip_path: str, url: str, proxies_dict: Optional[dict]) -> bool:
    """下载 ``{url}.sha256`` 并校验 zip 文件的 raw sha256。

    **fail-closed**：sha256 附属文件拉取失败 / 内容不可解析 / 哈希不匹配时
    一律返回 ``False``，由调用方放弃该源。放行未经校验的字节等于把更新链
    完整性交给出处不明的镜像；发布流程（scripts/release.py）保证每个 zip
    都有同名 ``.sha256`` 资产，正常情况下不会因此误拒。
    """
    import requests
    import hashlib
    import re

    sha_url = url + ".sha256"
    log.info("[self-update] 校验 app.zip sha256: %s", sha_url)
    try:
        resp = requests.get(
            sha_url,
            headers={"User-Agent": "StrangeUtaGame-MainApp/self-update"},
            proxies=proxies_dict,
            timeout=(5, 15),
            allow_redirects=True,
        )
        if resp.status_code != 200:
            log.warning("[self-update] 获取 sha256 文件失败 HTTP %s，拒绝此源", resp.status_code)
            return False
        m = re.search(r"\b([0-9a-fA-F]{64})\b", resp.text)
        if not m:
            log.warning("[self-update] sha256 文件内容无法解析，拒绝此源")
            return False
        expected = m.group(1).lower()
    except Exception as e:
        log.warning("[self-update] 获取 sha256 文件异常（拒绝此源）: %s", e)
        return False

    h = hashlib.sha256()
    try:
        with open(zip_path, "rb") as f:
            for chunk in iter(lambda: f.read(64 * 1024), b""):
                h.update(chunk)
    except OSError as e:
        log.warning("[self-update] 读取下载文件失败（拒绝此源）: %s", e)
        return False

    actual = h.hexdigest().lower()
    if actual != expected:
        log.error("[self-update] app.zip sha256 不匹配（期望 %s, 实际 %s）", expected, actual)
        return False
    log.info("[self-update] app.zip sha256 校验通过")
    return True


def fetch_asset_sha256(
    asset_name: str,
    download_urls: List[Tuple[str, str]],
    proxy_url: str = "",
) -> str:
    """按源顺序拉取与 ``asset_name`` 同目录的 ``.sha256`` 附属文件。

    发布流程为每个 zip 上传同名 ``.sha256``（coreutils ``sha256sum`` 兼容），
    与 :func:`_fetch_remote_manifest` 同样的 URL 推导规则。返回 64 位十六进制
    摘要；全部源失败返回 ``""`` —— 调用方把空串透传给 Updater（``--sha256``），
    Updater 侧会再尝试一次并在仍拿不到时拒绝安装（fail-closed）。
    """
    import requests
    import re

    proxies_dict = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    for _source_id, url in download_urls:
        prefix = url.rsplit("/", 1)[0]
        sha_url = f"{prefix}/{asset_name}.sha256"
        log.info("[self-update] 预取主包 sha256: %s", sha_url)
        try:
            resp = requests.get(
                sha_url,
                headers={"User-Agent": "StrangeUtaGame-MainApp/self-update"},
                proxies=proxies_dict,
                timeout=(5, 15),
                allow_redirects=True,
            )
            if resp.status_code != 200:
                continue
            m = re.search(r"\b([0-9a-fA-F]{64})\b", resp.text)
            if m:
                digest = m.group(1).lower()
                log.info("[self-update] 预取到主包 sha256: %s", digest)
                return digest
        except Exception as e:
            log.debug("[self-update] 预取 sha256 失败（%s）: %s", _source_id, e)
            continue
    log.warning("[self-update] 所有源均未能预取主包 sha256，交由 Updater 再次尝试")
    return ""


def _update_updater_from_remote(
    plan: LaunchPlan,
    proxies: Optional[dict] = None,
    progress_cb=None,  # Optional[Callable[[str], None]]
) -> bool:
    """尝试从远端 app part zip 提取并替换本地 Updater.exe。

    解决鸡生蛋问题：已分发的旧 Updater.exe 没有自更新逻辑，无法更新自身。
    主程序在启动 updater 之前调用本函数，先拉取 app part zip，提取新的
    Updater.exe 并替换本地版本。这样即使旧 updater 没有自更新代码，
    也能通过主程序间接触发更新。

    流程：
    1. 先拉取 manifest JSON（小文件），对比 ``parts.app.sha256`` 与本地
       ``.installed_manifest.json`` 中记录的值；一致则 Updater.exe 未变，
       直接返回，**不发起任何 zip 下载**。
    2. sha256 不一致（或本地无清单）时，才下载 app.zip，并验证其 sha256。
    3. 从 zip 中提取新 Updater.exe 并替换。

    返回 ``True`` 表示成功更新了 Updater.exe（或已是最新），``False`` 表示
    失败但不影响后续流程（降级使用旧 updater）。

    ``progress_cb`` 若提供，会在下载过程中以人类可读字符串回调（用于 UI 更新显示）。
    """
    import requests

    app_dir = plan.app_dir
    proxies_dict = {"http": plan.proxy_url, "https": plan.proxy_url} if plan.proxy_url else None

    # ── Step 1: 先用 manifest sha256 判断 Updater.exe 是否需要更新 ─────────────
    # 拉取远端 manifest（小 JSON），读取本地清单，对比 app part sha256。
    # 一致 → Updater.exe 未变化 → 直接返回，完全不下载 app.zip。
    if progress_cb:
        progress_cb(_tr("正在检查更新器版本…"))
    remote_manifest = _fetch_remote_manifest(plan, proxies_dict)
    local_manifest = _read_local_manifest(plan)

    remote_app_sha = ""
    local_app_sha = ""
    if remote_manifest:
        remote_app_sha = (remote_manifest.get("parts", {}).get("app") or {}).get("sha256", "")
    if local_manifest:
        local_app_sha = (local_manifest.get("parts", {}).get("app") or {}).get("sha256", "")

    if remote_app_sha and local_app_sha:
        if remote_app_sha == local_app_sha:
            log.info(
                "[self-update] app sha256 一致（%s…），Updater.exe 无需更新，跳过下载",
                remote_app_sha[:12],
            )
            if progress_cb:
                progress_cb(_tr("更新器已是最新，无需更新"))
            return True
        log.info(
            "[self-update] app sha256 不同（本地 %s…, 远端 %s…），需更新 Updater.exe",
            local_app_sha[:12],
            remote_app_sha[:12],
        )
    else:
        if not remote_app_sha:
            log.info("[self-update] 无法获取远端 manifest sha256，尝试下载 app.zip 兜底")
        else:
            log.info("[self-update] 本地无安装清单（首次升级），下载 app.zip 更新 Updater.exe")

    # ── Step 2: 下载 app.zip ─────────────────────────────────────────────────
    # 直接落到 Updater 的 parts 工作目录（%TEMP%/StrangeUtaGameUpdater/parts/），
    # 与 Updater 走增量更新时的落盘路径完全一致。
    # 成功下载并校验后不删除该文件——Updater 启动后发现文件已存在，会发 Range
    # 请求确认完整性（服务器返回 HTTP 416），然后直接走本地内容哈希校验，
    # 完全跳过重新下载，彻底消除对同一文件的二次下载浪费。
    # app part zip 名从全量 asset name 派生：
    # "StrangeUtaGame-noWinIME-v1.0.3.zip" → "StrangeUtaGame-noWinIME-v1.0.3-app.zip"
    app_zip_name = plan.asset_name.replace(
        f"-v{plan.target_version}.zip", f"-v{plan.target_version}-app.zip"
    )
    shared_parts_dir = Path(tempfile.gettempdir()) / TMP_DIR_NAME / "parts"
    try:
        shared_parts_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    canonical_zip = shared_parts_dir / app_zip_name

    candidates: List[Tuple[str, str]] = []
    for source_id, url in plan.download_urls:
        prefix = url.rsplit("/", 1)[0]
        candidates.append((source_id, f"{prefix}/{app_zip_name}"))

    _RETRY_COUNT = 3
    _RETRY_INTERVAL = 2.0
    _last_source_id: Optional[str] = None

    for source_id, url in candidates:
        log.info("[self-update] 尝试下载 app part: %s", url)
        try:
            import time as _time

            # 切换到新源时删除上一个源的残留文件，防止跨源数据混合导致 zip 损坏
            if _last_source_id is not None and canonical_zip.exists():
                log.info("[self-update] 切换源 [%s] → [%s]，删除残留部分文件",
                         _last_source_id, source_id)
                try:
                    canonical_zip.unlink()
                except OSError as _e:
                    log.warning("[self-update] 删除残留文件失败: %s", _e)
            _last_source_id = source_id

            last_err = ""
            downloaded = False
            for attempt in range(1, _RETRY_COUNT + 1):
                try:
                    with requests.get(
                        url,
                        headers={"User-Agent": "StrangeUtaGame-MainApp/self-update"},
                        proxies=proxies_dict,
                        timeout=(10, 60),
                        allow_redirects=True,
                        stream=True,
                    ) as resp:
                        if resp.status_code != 200:
                            last_err = f"HTTP {resp.status_code}"
                            log.warning("[self-update] %s from %s (attempt %d/%d)",
                                        last_err, source_id, attempt, _RETRY_COUNT)
                            if attempt < _RETRY_COUNT:
                                _time.sleep(_RETRY_INTERVAL)
                            continue
                        total = int(resp.headers.get("Content-Length") or 0)
                        done = 0
                        last_pct = -1
                        last_mb = -1
                        if progress_cb:
                            if total > 0:
                                progress_cb(
                                    _tr("正在下载更新器… {pct}%  ({done} / {total} MB)")
                                    .format(pct=0, done="0.0",
                                            total=f"{total / 1024 / 1024:.1f}")
                                )
                            else:
                                progress_cb(_tr("正在下载更新器…"))
                        with open(canonical_zip, "wb") as f:
                            for chunk in resp.iter_content(chunk_size=64 * 1024):
                                if chunk:
                                    f.write(chunk)
                                    done += len(chunk)
                                    if progress_cb is not None:
                                        if total > 0:
                                            pct = int(done * 100 / total)
                                            if pct != last_pct:
                                                last_pct = pct
                                                progress_cb(
                                                    _tr("正在下载更新器… {pct}%  ({done} / {total} MB)")
                                                    .format(
                                                        pct=pct,
                                                        done=f"{done / 1024 / 1024:.1f}",
                                                        total=f"{total / 1024 / 1024:.1f}",
                                                    )
                                                )
                                        else:
                                            cur_mb = int(done / 1024 / 1024 * 10)
                                            if cur_mb != last_mb:
                                                last_mb = cur_mb
                                                progress_cb(
                                                    _tr("正在下载更新器… (已下载 {done} MB)")
                                                    .format(done=f"{done / 1024 / 1024:.1f}")
                                                )
                    downloaded = True
                    break
                except requests.RequestException as e:
                    last_err = _tr("网络错误: {error}").format(error=e)
                    log.warning("[self-update] %s from %s (attempt %d/%d)",
                                last_err, source_id, attempt, _RETRY_COUNT)
                    if attempt < _RETRY_COUNT:
                        _time.sleep(_RETRY_INTERVAL)

            if not downloaded:
                log.warning("[self-update] 源 %s 全部重试失败: %s", source_id, last_err)
                # 删除可能损坏的部分文件
                try:
                    canonical_zip.unlink()
                except OSError:
                    pass
                continue

            # ── Step 3: 校验 app.zip sha256 ─────────────────────────────────
            if progress_cb:
                progress_cb(_tr("正在校验文件完整性…"))
            if not _verify_zip_sha256(str(canonical_zip), url, proxies_dict):
                log.warning("[self-update] app.zip sha256 校验失败，放弃此源")
                try:
                    canonical_zip.unlink()
                except OSError:
                    pass
                continue

            # ── Step 4: 提取 Updater.exe / UpdaterEx.exe ──────────────────
            if progress_cb:
                progress_cb(_tr("正在提取更新器…"))
            with zipfile.ZipFile(str(canonical_zip)) as zf:
                # 优先 UpdaterEx.exe，回退 Updater.exe
                updater_entry = None
                found_name = ""
                for target_name in (UPDATER_EX_NAME, UPDATER_EXE_NAME):
                    for name in zf.namelist():
                        if name.endswith(target_name) and not name.endswith("/"):
                            updater_entry = name
                            found_name = target_name
                            break
                    if updater_entry:
                        break
                if updater_entry is None:
                    log.warning("[self-update] app part zip 中未找到 Updater，放弃此源")
                    try:
                        canonical_zip.unlink()
                    except OSError:
                        pass
                    continue

                new_bytes = zf.read(updater_entry)

            local_target = app_dir / found_name
            # 双重保险：字节级对比（应对 manifest 不可用时的兜底路径）
            if local_target.exists() and local_target.read_bytes() == new_bytes:
                log.info(
                    "[self-update] %s 字节一致，无需替换；"
                    "app.zip 已保留在 %s 供 Updater 增量复用",
                    found_name, canonical_zip,
                )
                if progress_cb:
                    progress_cb(_tr("更新器已是最新，无需更新"))
                return True

            # 写入新 Updater（带重试：Windows 下句柄释放可能有短暂延迟）
            import time as _time
            for _attempt in range(3):
                try:
                    local_target.write_bytes(new_bytes)
                    break
                except PermissionError:
                    if _attempt < 2:
                        _time.sleep(1.0)
                    else:
                        raise
            log.info(
                "[self-update] 已更新 %s（%d bytes）；"
                "app.zip 保留在 %s，Updater 增量更新时将直接复用，无需重复下载",
                found_name, len(new_bytes), canonical_zip,
            )
            if progress_cb:
                progress_cb(_tr("更新器更新完毕"))
            return True

        except UpdateCancelledError:
            raise
        except Exception as e:
            log.warning("[self-update] 从 %s 下载/提取失败: %s", source_id, e)
            try:
                canonical_zip.unlink()
            except OSError:
                pass

    log.warning("[self-update] 所有源均失败，将使用旧版 Updater.exe")
    return False


def launch_updater(plan: LaunchPlan, progress_cb=None) -> LaunchResult:
    """根据 ``plan`` 启动独立 Updater.exe；调用后调用方应立刻退出 Qt 应用。

    返回 :class:`LaunchResult`；``launched=False`` 时由调用方提示用户。

    ``progress_cb`` 若提供（``Callable[[str], None]``），会在自更新 Updater 的
    下载阶段以人类可读的进度字符串回调，调用方可据此刷新 UI 提示。
    """
    updater = find_updater_exe(plan.app_dir)
    if updater is None:
        return LaunchResult(
            launched=False,
            reason=_tr(
                "未找到 Updater.exe。请重新下载完整安装包，或确保 "
                "Updater.exe 与主程序位于同一目录。"
            ),
        )

    # 先尝试从远端更新 Updater.exe 自身（解决旧 updater 无自更新逻辑的问题）
    try:
        _update_updater_from_remote(plan, progress_cb=progress_cb)
        # 重新定位（可能已被更新）
        updater = find_updater_exe(plan.app_dir) or updater
    except UpdateCancelledError:
        raise
    except Exception as e:
        log.warning("自更新 Updater.exe 失败（忽略，继续使用旧版）: %s", e)

    if progress_cb:
        progress_cb(_tr("正在启动更新器…"))

    try:
        temp_copy = _copy_updater_to_temp(updater)
    except OSError as e:
        return LaunchResult(
            launched=False,
            updater_path=str(updater),
            reason=_tr("无法复制 Updater.exe 到临时目录: {error}").format(error=e),
        )

    args = plan.command_args(temp_copy, os.getpid())

    # 根据 PE Subsystem 选择启动方式：
    #   GUI (Subsystem=2) → DETACHED_PROCESS，不弹控制台
    #   Console (Subsystem=3) → CREATE_NEW_CONSOLE，让用户能看到输出
    flags = 0
    if sys.platform == "win32":
        subsystem = _read_pe_subsystem(temp_copy)
        if subsystem == 2:  # IMAGE_SUBSYSTEM_WINDOWS_GUI
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            flags = 0x00000010 | 0x00000200  # CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(  # noqa: S603 — 受信任的本地 EXE
            args,
            close_fds=True,
            cwd=str(plan.app_dir),
            creationflags=flags,
            # 不接管 Updater 的 stdio —— 让它的新控制台自己管，否则即便有窗口也看不到内容。
            stdin=None,
            stdout=None,
            stderr=None,
        )
    except OSError as e:
        return LaunchResult(
            launched=False,
            updater_path=str(updater),
            temp_copy_path=str(temp_copy),
            reason=_tr("启动 Updater 失败: {error}").format(error=e),
        )

    return LaunchResult(
        launched=True,
        updater_path=str(updater),
        temp_copy_path=str(temp_copy),
        pid=proc.pid,
    )


def is_updater_available() -> bool:
    """便利方法：用于 UI 决定"立即更新"按钮是否可用。"""
    return find_updater_exe() is not None


def _get_current_locale() -> str:
    """获取当前生效的 UI 语言代号（如 ``"ja_JP"``），用于传给 Updater ``--locale``。"""
    try:
        from strange_uta_game.frontend.localization.manager import localization
        code = localization.effective_code
        if code and code not in ("auto", "pseudo"):
            return code
    except Exception:
        pass
    return ""