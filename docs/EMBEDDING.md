# 嵌入契约（Embedding Contract）

本文件描述 StrangeUtaGame（以下简称 SUG）作为**子模块嵌入宿主程序**（当前为 karaoke-studio 工作台）时的接口契约。

> **为什么有这份文档**：SUG 既能 standalone 独立运行，也能被宿主嵌入。嵌入相关的代码（"embedded hook"）住在 SUG 自己的源文件里。当 SUG 未来分离成独立仓库 / submodule 时，**这份文档就是 SUG 与宿主之间的边界合同** —— 改动这些接口前，双方都应知道契约，避免破坏嵌入。
>
> 配套的回归测试见 [`tests/unit/test_embedded_contract.py`](../tests/unit/test_embedded_contract.py)。改 embedded 代码后跑它，确认契约没破。
>
> **Karaoke Studio 多轴适配请看 [§2.3 多编辑轴交接](#sug-multitrack)**。SUG 提供多轴工程文件和同一份工程的内存快照。§2.1、§2.2 说明单编辑轴接口。

---

## 两种运行模式

| | standalone（默认） | embedded |
|---|---|---|
| 触发 | `MainWindow()` / `python main.py` | `MainWindow(embedded=True)` / `MainWindow.for_embedding(...)` |
| 窗口 | 顶层 `MSFluentWindow` | 降级为子 widget（`Qt.WindowType.Widget`），由宿主放进自己的 layout |
| 配置 | 文件（`config.json` 等） | 宿主注入的 `SettingsProvider` |
| 缓存 | `程序目录/.cache` | `SUG_CACHE_DIR` 环境变量指向的目录 |
| 日志 | `程序目录/logs`（不可写时 `~/.strange_uta_game/logs`） | `SUG_LOGS_DIR` 环境变量指向的目录 |
| 顶层行为 | 全部自管 | 跳过（见下），由宿主管 |

**核心不变量：embedded 的一切惰性化 —— 当 `embedded=False` 且 provider 为 None 且 `SUG_CACHE_DIR` 未设时，SUG 行为必须跟没有嵌入支持时逐字节一致。** 这是 SUG 能独立分发的前提。

---

## 1. 构造接口

`frontend/main_window.py`：

```python
class MainWindow(MSFluentWindow):
    _embedded: bool = False  # 类级 fallback

    def __init__(self, embedded: bool = False, settings_provider=None, ai_timing_host=None):
        # ⚠ _embedded / _settings_provider 必须在 super().__init__() 之前赋值。
        #   MSFluentWindow init 会触发 resizeEvent/changeEvent，那些 handler
        #   读 self._embedded；未赋值会 AttributeError，Qt C++ 事件分发无法
        #   捕获 Python 异常，进程直接 0xC0000409 崩溃。
        self._embedded = embedded
        self._settings_provider = settings_provider
        super().__init__()

    @staticmethod
    def for_embedding(parent=None, settings_provider=None, ai_timing_host=None,
                      host_dir_provider=None) -> "MainWindow":
        # 构造 embedded 实例，剥离顶层窗口装饰，挂到 parent。宿主拿去 addWidget。
```

**契约**：宿主用 `for_embedding(parent, settings_provider, ai_timing_host=..., host_dir_provider=...)` 创建，得到一个可直接 `addWidget` 到任意 layout 的 widget。`host_dir_provider` 可选，见 §4.1。

## 2. 宿主调用的公开方法

| 方法 | 用途 |
|---|---|
| `trigger_save() -> bool` | 宿主把自己顶层的 Ctrl+S 转发到这里；返回是否成功发起异步保存 |
| `has_unsaved_changes() -> bool` | 宿主 closeEvent 用，判断是否有脏数据 |
| `flush_unsaved()` | 宿主销毁 widget 前调用，把脏数据兜底写到崩溃恢复临时文件 |
| `export_to_next_payload() -> dict \| None` | 获取工程、歌手、Nicokara 标签和媒体路径的隔离快照。多轴读取 `project.tracks` 和 `track_plan`（§2.3）。单轴可继续读取 `axis_plan`（§2.1）与 `ttml`（§2.2） |
| `import_lyrics_from_text(content) -> bool` | 导入一份歌词文本，保留原有单文本调用方式 |
| `import_lyric_tracks(main=None, *, translation=None, extra_tracks=None, main_name="主轴", mode="create", copy_translation_times=False, split_by_singer=False, switch_to_editor=True) -> bool` | 从原文、中文翻译和其他命名歌词直接创建或追加编辑轴（§2.3.5） |
| `lyric_tracks_import_finished(success, message, track_ids)` | 一次多轴导入的最终结果，含按传入顺序排列的新增编辑轴 ID |
| `jump_to_lyric_line(track_index, line_index, *, switch_to_editor=True) -> bool` | 激活并显示目标轴，定位到指定行开头并居中。传 `False` 可保留当前页面。无工程、索引无效、歌词解析或注音分析阻止切轴时返回 `False`。导入完成后自动注音可能仍在运行。 |
| `current_lyric_focus() -> tuple[int, int] \| None` | 读取编辑焦点 `(track_index, line_index)`，无有效焦点时返回 `None`。轴号按 `project.tracks` 顺序（含隐藏轴），行号按该轴 `sentences` 顺序（含空白行），跳转和回传均从 0 开始。 |
| `report_lyric_focus() -> bool` | 主动发送一次 `lyric_focus_reported(track_index, line_index)` 信号。无有效焦点时返回 `False` 且不发送。跳转和移动光标不会自动回传。 |
| `import_ttml_from_text(content, switch_to_editor=True, force=False) -> bool` | 接收宿主传入的 AMLL TTML 文本；同步校验后交给既有异步歌词导入（§2.2） |
| `import_ttml_from_file(file_path, switch_to_editor=True, force=False) -> bool` | 读取宿主下载/缓存的 `.ttml` 文件并走同一导入流程（§2.2） |
| `ttml_import_finished(success: bool, message: str)` | 已受理的 TTML 异步导入完成/失败信号（§2.2） |
| `export_ttml_text() -> str \| None` | 不落盘返回当前项目的 AMLL TTML 字符串；空项目/失败返回 `None`（§2.2） |
| `set_host_dir_provider(provider)` / `notify_host_dirs_changed()` | 注册宿主提供的默认目录（作品文件夹），以及宿主目录变化后通知 SUG 刷新导出页预填路径（§4.1） |
| `on_host_visibility_changed(visible: bool)` | 宿主切入/切出整个 SUG 控件时调用；切出时只要音频仍在播放就立即暂停（不受“离开打轴界面时暂停”设置约束），并从音频实际状态同步快捷键模式；同时转发给前后台节流器——宿主隐藏 SUG 区域而宿主窗口仍可见时，只有这条显式通知能让非音频服务（UI 轮询/主题轮询等）降频 |

embedded 实例还公开 `export_to_next_requested` 信号。SUG 的导出页仅在
embedded 模式显示“进入下一步”按钮；点击后直接发出该信号（分组编辑在
「导出字幕分组」小窗完成，见 §2.1），宿主收到后调用
`export_to_next_payload()`。standalone 模式不创建这个按钮，原导出流程
不变。

### 2.1 分色分轴计划（axis_plan）

同一 SUG 项目可按演唱者（分色）拆成宿主侧的多个轴文件。编辑入口是导出页
的**「导出字幕分组」小窗**。所有格式都显示同一份分组摘要，每组一行，列出组名和成员色点，
主分组带星标。未分组和未入组的演唱者会单独提示。点「修改分组...」可在对话框中
添加或删除分组（至少保留 1 组），
每组独立勾选演唱者、组名必填且不得重复；必须且只能有一个「主分组」。
**组内不勾选任何演唱者 = 该轴包含全部演唱者**（沿用过滤器「不勾选则导
出全部」的口径；payload 中物化为当前全部歌手 id）。确认后写回
`project.axis_groups` 并标脏。「清除分组」经确认后将其重置为空列表。

小窗与对话框的自绘部分（胶囊行底色/主分组徽标/成员色点/幽灵「添加分组」
按钮）全部纳入 SUG 主题单例管理：色值取自 `theme`，切主题时整行/整卡重
建或重涂；演唱者原色做 `theme.ensure_contrast` 对比度校正（浅色主题下亮
色自动加深），保证深浅两套下可读。

embedded「进入下一步」**不再自动弹窗**：分组编辑统一在小窗完成，按钮点
击直接发 `export_to_next_requested` 信号，宿主随后的
`export_to_next_payload()` 读取当前 `project.axis_groups`（空 = 单轴）。

导出页「导出」与快捷导出（`Ctrl+E`）共用以下规则。宿主的「进入下一步」仍使用上面的信号交接。

- **所有格式**都按项目分组导出。未分组时导出全部演唱者，单组时只导出组内歌词，
  两者都保留原文件名。两组及以上时每组导出一个文件，在扩展名前追加 `_分组名`。
- 导出 **Nicokara（带注音）** 时，每组文件的 @Emoji 标签按**本组实际使用的演唱者**解析触发词
  （【演唱者名】或裸名），只保留能对应上的行。
  **主分组**的文件携带完整标签信息（@Title/@Artist/@Album/@TaggingBy +
  非 @Emoji 的 custom 行）；非主分组只带本组 @Emoji；计时字段
  （@Offset/@HeadOffset/@SilencemSec）所有文件保留。

`export_to_next_payload()` 返回值中的 `axis_plan` 为纯 dict 快照：

```python
{
    "mode": "single" | "split",   # split = axis_groups 非空
    "groups": [
        {
            "name": "轴1",
            "singer_ids": ["uuid-a", "uuid-b"],
            "is_primary": True,    # 有且仅有一个主分组
            "singers": [  # 冗余快照（宿主免反查 project）
                {"id": "...", "name": "初音ミク", "color": "#FF6B6B",
                 "color_mode": "solid", "split_colors": [...]},
            ],
        },
    ],
    "unassigned": ["uuid-c"],  # 未进入任何组的启用演唱者 ID
}
```

**每组的内容口径**（与 Nicokara 导出的演唱者过滤一致，见
`nicokara_exporter.py`）：行内任一字符属于组内演唱者则保留整行（空行无
条件保留），行内组外字符剔除。同一演唱者可同时属于多组；未入组演唱者
的文本不进入任何轴。TTML 的副轴行按自身 Singer 是否在组内决定去留；
副轴父行也在同组时，副轴内容合并回父行的 `x-*` span。

分组随 `.sug` 持久化（`axis_groups` 键，仅非空时写入；旧文件缺省 = 单
轴）。宿主从磁盘加载 `.sug` 时可读到同一份数据，与 payload 快照同源。

### 2.2 TTML 交接接口（AMLL TTML 前置，Beta）

宿主与 SUG 之间可以用 TTML 作为**不依赖 SUG Project 对象**的歌词交换快照。
当前实现覆盖 AMLL TTML DB 的核心子集：逐词 `<span begin/end>`、TTML2 ruby、
`ttm:agent` 演唱者、`amll:meta` 曲名/艺人/专辑、根元素 `xml:lang` 语言，
`itunes:song-part` 段落、翻译/音译/背景人声（导入为角色 Singer + 独立 Sentence），以及 SUG 自己追加的
`x-sug-checkpoint` / `x-sug-release` / `x-sug-link` / `x-sug-no-cp` /
`x-sug-untimed` / `x-sug-empty` role（第三方可忽略）。

| 方向 | 接口 | 说明 |
|---|---|---|
| 宿主 → SUG | `import_ttml_from_text(...)` / `import_ttml_from_file(...)` | 先同步校验 XML/根元素/歌词行，再调用既有歌词解析 worker。返回 `True` 仅表示**已受理**；异步完成/失败通过 `ttml_import_finished(bool, message)` 发出。`switch_to_editor=False` 时宿主可留在自己的页面。**语义**：替换当前项目的歌词行，不创建新项目；当前项目有未保存歌词时默认拒绝并返回 `False`，宿主确认丢弃后传 `force=True`。 |
| 丢弃内容提示 | `ttml_import_warnings(list)` | 导入完成时发出 SUG 无法编辑、TTML 导出会丢弃的内容类别（如 `tts` 样式、Apple Music sidecar 翻译、布局/图片等）。即使 SUG 用户勾选了“不再提示”，信号仍会发出；宿主可自行展示或记录。 |
| SUG → 宿主 | `export_ttml_text() -> str \| None` | 纯内存序列化，不写文件、不改项目。空项目、无歌词或异常时返回 `None`。 |
| 元数据 | `ProjectMetadata.extra` | AMLL 平台 ID（ncmMusicId / qqMusicId / spotifyId / appleMusicId）、ISRC、ttmlAuthor 等原样保留，随 `.sug` 持久化并随 `export_to_next_payload()` 的 `project` 快照交给宿主；导出 TTML 时回写为 `amll:meta`。保留键 `_ttmlSourceMeta` 保存多艺人/多专辑/多曲名的源顺序快照，`_ttmlTimeStyle` 保存源时间书写风格（分钟制/时分秒/秒等），宿主无需消费。 |
| 「进入下一步」 | `export_to_next_payload()["ttml"]` / `["ttml_meta"]` | `ttml` 为字符串快照；`ttml_meta` 为纯 dict（title/artist/album/language/extra）。与 `axis_plan` 并列的加法键；既有键（`project` / `nicokara_tags` / `source_path` / `media_path` / `media_kind` / `audio_path` / `axis_plan`）保持不变。 |

典型嵌入顺序：

```python
sug = MainWindow.for_embedding(parent, settings_provider=provider)

# 歌词站/宿主文件检索 → SUG 打轴
sug.ttml_import_finished.connect(on_ttml_import_finished)
sug.ttml_import_warnings.connect(on_ttml_warnings)

if ttml_from_db:
    # 文本或宿主已下载到本地的文件均可；默认保护未保存歌词
    sug.import_ttml_from_text(ttml_from_db)
    # 或：sug.import_ttml_from_file(cached_ttml_path)

# 用户完成打轴 → 下游渲染
sug.export_to_next_requested.connect(on_next)
payload = sug.export_to_next_payload()
ttml = payload["ttml"]
if ttml:
    renderer.load_ttml(ttml)  # 也可单独调用 sug.export_ttml_text()
```

**边界**：

- 导入后 `project.singers` 会包含「翻译 (语言)」「音译」「和声」等角色
  Singer；它们与普通演唱者一样进入 `axis_plan`，可作为独立副轴分组。
- 辅助角色（`x-translation` 翻译、`x-roman` 音译、`x-bg` 背景人声，以及未知
  `x-*` role）导入时转成独立 `Sentence` 行，并分配「翻译 (语言)」「音译」
  「和声」等角色 Singer；`aux_parent_id` 关联主行，时间戳允许与主行重叠/
  逆序。导出时由轴分组决定内容，不再提供独立的「TTML 辅助轨」勾选。
- `ttm:agent` 的源 `xml:id` / `type` / 是否有 `ttm:name` 会保留：未命名 agent
  导出时不写 `ttm:name`，用户重命名后才写新名字；同名 agent 展示名加 id
  后缀，但导出回写源 `ttm:name`。
- 导出页轴分组对 TTML 生效：配置多个分组时按 Singer 拆成多个 `.ttml`，文件
  名追加 `_分组名`。副轴行与父行同组时合并回父行的 `x-*` span；父行不在
  组内时副轴单独成 `p`。
- `itunes:song-part` 落到 `Sentence.song_part`（同名属性 `songPart` / `song-part`
  都接受），导出按连续相同段落分组的 `<div>` 回写；行详情对话框可编辑。
- 源文件时间书写风格（分钟制 / 时分秒 / 秒 / 秒后缀、精度、补零）记录在
  `ProjectMetadata.extra["_ttmlTimeStyle"]`，导出按该风格归一化回写；若用户
  在 SUG 里打了超出该精度的毫秒时间，自动回退到完整 `HH:MM:SS.mmm` 避免截断。
  同一文件混用多种风格时无法逐值保留原字符串。
- SUG 无法承载/修改的 `tts` 样式、Apple Music sidecar 翻译/音译、布局/图片、
  `amll:obscene` 等会在导入完成时通过 `ttml_import_warnings(list)` 通知；
  SUG 自己的提示弹窗有「不再提示」（`import.ttml_dropped_features_suppressed`），
  但宿主信号始终会发出。
- 翻译/音译/和声是普通 Sentence + 角色 Singer；其他导出格式按各自规则/轴分组
  处理，不做 TTML 专用过滤。
- 样式/字体/图片不进入 SUG 数据模型，导出时不会保留；`itunes:song-part`
  已由 `Sentence.song_part` 承载并保留；平台 ID / ISRC / 作者等元数据进入
  `ProjectMetadata.extra` 并保留。多值
  artists/album/musicName 源值在用户未改字段时按原顺序回写。
- `import_ttml_from_text()` / `import_ttml_from_file()` 的 `True` 只表示
  **已受理**；异步结果以 `ttml_import_finished(success, message)` 为准。
  同步校验失败直接返回 `False`，不发信号。解析期间再次提交歌词会返回
  `False`，原请求仍会独立发出完成信号。整批替换歌词成功后会清空旧歌词的
  撤销和重做记录，避免恢复旧行覆盖新歌词。
- `ttml` 键是**加法**，旧宿主即使不读取也不影响既有流程；新宿主必须容忍
  它是 `None`（空项目/序列化失败）。
- 接口稳定性的破坏性变更仍按 §9 处理：先改本文档，再跑
  `tests/unit/test_embedded_contract.py` 与
  `tests/unit/test_ttml_embedded_handoff.py`。

异步保存完成后发出 `project_save_finished(str)`，失败时发出
`project_save_failed(str)`。宿主需要“保存后继续”的流程时，应等待对应信号，
不能把 `trigger_save()` 返回 `True` 当作已经写入磁盘。

宿主的外层页面切换不会进入 SUG 的 `switchTo()`。因此宿主应在隐藏 SUG 前调用
`on_host_visibility_changed(False)`，并在重新显示后调用
`on_host_visibility_changed(True)`。SUG 的 embedded `hideEvent/showEvent` 也会执行相同
同步作为兜底；接口是幂等的，显式通知与 Qt 事件重复到达不会重复暂停。

上述通知同时驱动前后台性能节流（`frontend/background_throttle.py`）：不可见时
非音频服务降频（编辑页播放头轮询降到 200ms、Win10 主题轮询暂停等），音频
播放不受影响。不走 `MainWindow` 嵌入路径的宿主也可以直接调用模块级
`strange_uta_game.frontend.background_throttle.set_visibility_override(visible)`：
`False` 强制按隐藏处理，`True`/`None` 恢复自动判定（窗口最小化等自动检测仍生效）。

<a id="sug-multitrack"></a>

### 2.3 多编辑轴交接

**适用范围**　Karaoke Studio 歌词检索页 → SUG 打轴页 → 字幕渲染页，以及宿主直接打开、追加或重新加载同一份 `.sug`。
宿主向 SUG 传入原文和中文翻译时，直接使用 [§2.3.5](#sug-create-tracks)。
SUG 已提供下列文件结构和内存快照。宿主侧的接入步骤见 §2.3.4。

#### 2.3.1 交接入口

1. 沿用 `export_to_next_requested` 和 `export_to_next_payload()`。「进入下一步」默认交接全部编辑轴，
   每个输出独立成为字幕源。编辑焦点、眼睛开关、字号和普通文件导出的勾选范围都不参与筛选。
2. **文件交接**沿用 `source_path`。未保存、已修改或需另存时，等待 `project_save_finished(str)`，
   使用本次成功保存的路径读取完整工程。取消或失败则终止本次交接，保留宿主原有字幕源。
   每个工程通过一份 `.sug` 交接全部字幕源。
3. **内存交接**使用同一次快照里的 `payload["project"]`，从 `project.tracks` 展开，媒体路径、标签等仍取该快照。
   文件和内存必须得到相同的来源标识、分组、主输出和时间。不要将保存前的计划套用到保存后的文件上。
4. **兼容判断**以是否存在 `tracks` 为准。文件与内存的读取规则见下表。旧解析器遇到多轴文件时应提示升级，避免静默丢轴。

| 数据来源 | 歌词和分组的读取方式 |
|---|---|
| 多轴文件（`0.4.0`） | 展开 `tracks`，只读取各轴内部的 `sentences` 和 `axis_groups`。主输出由 `primary_track_id` 指定 |
| 单轴文件（`0.3.0`） | 保留顶层 `sentences` 和可选 `axis_groups`，用顶层 `track_id`、`track_name` 识别这条轴。删至一条轴再保存时仍保留该轴的 ID |
| 缺少轴 ID 的旧文件 | 用 SUG 的 `SugProjectParser.load()` 迁移。对已有工程 ID 的文件，按工程 ID 派生稳定的主轴 ID，再按该轴 ID 和旧分组序号派生缺失的组 ID。重新保存时写入文件 |
| SUG 内存快照 | `payload["project"].tracks` 始终有至少一条轴。`payload["track_plan"]["outputs"]` 已按交接顺序列好全部来源。兼容字段 `project.sentences`、`project.axis_groups`、`axis_plan`、`ttml` 仅描述当前编辑轴 |

#### 2.3.2 数据与身份

下表给出宿主需要的字段。文件中按 JSON 键读取，内存中读取同名对象属性。

| 位置 | 字段 | 约定 |
|---|---|---|
| 工程 | `id`、`singers`、`metadata`、`global_offset_ms` | 各编辑轴共用工程、演唱者库、歌曲信息、音频和全局偏移 |
| 工程 | `tracks`、`primary_track_id` | 有序编辑轴列表，以及负责主输出的编辑轴 ID |
| 编辑轴 | `id`、`name`、`sentences` | 持久化 UUID、显示名、独立的完整歌词行。行和字符结构沿用现有 SUG 模型 |
| 编辑轴 | `axis_groups` | 本轴独立的有序分组列表，缺省或空列表表示整轴输出 |
| 编辑轴 | `show_singer_labels` | 可选的 SUG 预览偏好（`true`/`false`）；缺省时跟随软件设置，不影响导出，宿主可忽略 |
| 分组 | `id`、`name`、`singer_ids`、`is_primary` | 持久化 UUID、组名、本组演唱者 ID 列表、本轴内的主分组标记 |

- **编辑状态**　文件顶层的 `editor_state` 保存 `active_track_id`、`visible_track_ids` 和按轴 ID 索引的 `cursors`。游标值是从 0 开始的行、字、节奏点序号。宿主按输出计划取源，忽略编辑状态。
- **空行**　行结构模板可以有空的 `characters` 和可选的 `template_start_ms`、`template_end_ms`。保留行序，空行不产生可见字幕。填写歌词后，SUG 将预留时间写入实际字符。
- **时间**　宿主对各轴的原始时间戳应用一次工程级 `global_offset_ms`（缺省或 `None` 按 0 处理），
  再沿用已有的软件补偿和 Nicokara 标签处理。行号对齐仅用于 SUG 预览，串烧中的各首歌曲按各自的时间戳渲染。
- **分组**　各轴默认独立。SUG 提供「按演唱者自动拆分」和「应用分组到其他勾选轴」。
  前者只依据各轴实际使用且启用的演唱者建组，后者复制规则并给新组分配新 ID。复制后各轴互不联动。
  宿主只读取保存结果，不根据共享的演唱者库再次自动拆分。
- **身份**　每个输出使用 `(project.id, track.id, group.id)`，整轴输出的第三项为 `null`。
  改名、拖动排序、编辑歌词或修改已有组的成员时保持 ID。将其他 `.sug` 作为新轴导入或复制轴时，
  新轴及其新分组使用新 ID，演唱者引用映射到目标工程。旧工程迁移时由 SUG 生成并持久化缺失的 ID。

#### 2.3.3 从编辑轴展开为字幕源

逐轴处理，先取该轴完整的 `sentences`，再在轴内应用 §2.1 的演唱者过滤。保留共用的工程信息和演唱者库。
各轴分别计算时间锚点和注音范围，组外字符的过滤不改变保留字符的时间。

| 本轴配置 | 输出结果 |
|---|---|
| 未配置分组 | 1 个整轴源，不过滤演唱者，名称为轴名 |
| 配置了 N 个分组（N ≥ 1） | 每组 1 个源，名称建议为 `轴名_组名`，不再额外输出整轴 |
| 已配置的组内 `singer_ids=[]` | 按 §2.1 展开为全部启用演唱者，仍保留该组 ID。显式名单过滤后无人匹配时不能扩大为全部 |

同一演唱者可以同时进入多条轴或多个组。**全工程输出数为各轴输出数之和**，不得按演唱者、组名、文本或时间去重。

**主输出**　`primary_track_id` 指定的轴中，取其 `is_primary=true` 的分组，未分组则取整轴。
每轴的主分组只在本轴内有效，全工程只有一个主输出。首次未指定或原主轴被删除时取首轴，
将选定 ID 持久化，后续调整轴顺序不改变主输出。组内主标记缺失时取首组，重复时取首个标记者。
主输出排第一，其余按编辑轴顺序、轴内分组顺序排列。

内存的 `track_plan` 包含 `project_id` 和有序列表 `outputs`。每项的 `track_id` 和 `group_id` 用于关联工程对象，`name` 用于显示，`is_primary` 是整个输出集的主标记。整轴项的 `group_id` 和 `singer_ids` 都为 `None`。分组项的 `singer_ids` 为实际筛选名单，空列表表示没有匹配者。读取示例使用同一次调用返回的快照。

```python
payload = sug.export_to_next_payload()
if payload is not None:
    project = payload["project"]
    plan = payload["track_plan"]
    for item in plan["outputs"]:
        source_id = (plan["project_id"], item["track_id"], item["group_id"])
        rows = project.track_by_id(item["track_id"]).sentences
        singer_ids = item["singer_ids"]  # None 表示整轴，列表按 §2.1 过滤
        primary = item["is_primary"]
```

**六源示例**　以下为字段节选，省略歌词与公共字段，短 ID 代替 UUID。A、B 引用同一批演唱者。

```json
{
  "id": "P",
  "primary_track_id": "A",
  "tracks": [
    {"id": "A", "name": "A轴", "axis_groups": [
      {"id": "a1", "name": "主歌",  "singer_ids": ["s1"], "is_primary": true},
      {"id": "a2", "name": "和声1", "singer_ids": ["s2"], "is_primary": false},
      {"id": "a3", "name": "和声2", "singer_ids": ["s3"], "is_primary": false}
    ]},
    {"id": "B", "name": "B轴", "axis_groups": [
      {"id": "b1", "name": "主歌",  "singer_ids": ["s1"], "is_primary": true},
      {"id": "b2", "name": "和声1", "singer_ids": ["s2"], "is_primary": false},
      {"id": "b3", "name": "和声2", "singer_ids": ["s3"], "is_primary": false}
    ]}
  ]
}
```

正常交接得到 **1 主 + 5 副**。主字幕为 `A轴_主歌`，副字幕依次为 `A轴_和声1`、`A轴_和声2`、
`B轴_主歌`、`B轴_和声1`、`B轴_和声2`。`(P,A,a2)` 与 `(P,B,b2)` 都使用 `s2`，但必须分别取 A、B 的歌词。

#### 2.3.4 Karaoke Studio 适配与验收

| 宿主位置（相对 karaoke-studio 仓库） | 适配要点 |
|---|---|
| `krok_helper/lyrics_search/page.py`、`krok_helper/lyrics.py` | 从同一个候选分别取得原文和中文译文，保留预览的去介绍行、逐字或逐行选项。见 §2.3.5 |
| `krok_helper/gui_qt.py` | 保留保存后交接以及已有工程冲突时的安置选择。安置方式不改变展开数量 |
| `krok_helper/subtitle_render/sources/sug.py`、`sources/loader.py` | 文件与内存共用展开逻辑。每个输出携带来源标识，并将工程级主输出放首位 |
| `krok_helper/subtitle_render/frontend/main_window.py` | 新建或直接导入时安装 1 主和其余副源。「新建字幕轨道」追加时保留已有主字幕，全部展开结果作为独立副源 |
| `krok_helper/subtitle_render/sources/sug_axes.py` 和宿主工程持久化 | 主、副槽位均保存来源路径及三项 ID，工程重开和热重载按 ID 迁移样式与本地编辑 |

同一路径的一次重载应同时比较全部来源。保留匹配项，追加新增项，移除消失项前沿用宿主的本地修改冲突处理。
不影响其他文件的字幕源。已知 ID 不匹配时不可回退到同名或相同歌手集合。只有缺少身份信息的旧记录
才允许按原有名称、歌手集合匹配，候选不唯一时不得猜测。无有效编辑轴、来源 ID 缺失或重复等异常应报告，
避免部分替换已打开的字幕工程。

验收时至少覆盖以下场景：

- 上例正常交接 6 源，作为副字幕追加得到 6 个副源。相同文件重复加载不重复追加。B 清除分组后共 4 源，A 也清除后共 2 源。
- 给 A、B 的「和声1」设置不同样式，交换轴顺序并改名后重载，样式和本地修改仍归各自的 ID。切换编辑轴或隐藏 B 不改变结果。
- 同一演唱者在 A、B 各有一行，原始起点分别为 1000、91000 ms。仅设置全局偏移 −80 ms，其他补偿为零时，
  文件和内存两条路径的起点均为 920、90920 ms。
- 旧版单轴文件分别覆盖无分组、已有分组两种情况。重复导入同一份外部 SUG 为新轴时，新旧来源互不覆盖。

<a id="sug-create-tracks"></a>

#### 2.3.5 宿主向 SUG 创建主轴和分轴

在 Qt 主线程调用 `MainWindow.import_lyric_tracks`。宿主可以直接传歌词检索页的原文预览和译文预览，
或传已拆好的行。每份歌词成为一条可独立编辑的轴，共用当前工程的媒体、歌曲信息和演唱者库。

```python
def imported(success, message, track_ids):
    if not success:
        show_error(message)
        return
    snapshot = sug.export_to_next_payload()
    project = snapshot["project"]
    added = [project.track_by_id(tid) for tid in track_ids]
    refresh_track_list(added)

# 初始化页面时连接一次。提交前可用 hasattr(sug, "import_lyric_tracks") 检测版本。
sug.lyric_tracks_import_finished.connect(imported)

# 从同一候选构造两份预览。先判断 has_translation，避免无译文时翻译预览回退到原文。
from krok_helper.lyrics import (
    build_lyrics_preview, LYRICS_LANGUAGE_ORIGINAL, LYRICS_LANGUAGE_TRANSLATION,
)

def preview_text(language):
    return build_lyrics_preview(
        candidate, preview_mode, strip_intro_lines=strip_intro_lines, language=language
    ).text

accepted = sug.import_lyric_tracks(
    main=preview_text(LYRICS_LANGUAGE_ORIGINAL),
    translation=preview_text(LYRICS_LANGUAGE_TRANSLATION) if candidate.has_translation else None,
    mode="create",
)
if not accepted:
    show_error(sug.last_lyric_tracks_import_error)
```

- `main` 生成主轴，`main_name` 可指定名字。`translation` 生成「中文翻译」，传 `None` 或空白字符串时略过。其他轴用 `extra_tracks={轴名: 歌词}`，按字典插入顺序追加。每次创建都分配新 ID。
- `mode="create"` 用于未建工程或只有一条空轴的工程。已有歌词、分组或多条轴时会拒绝。成功后第一条为当前编辑轴和主输出轴。
- `mode="append"` 给当前工程追加轴。可只传译文或其他命名轴。原主输出和已打好的轴保留，第一条新增轴进入编辑状态，同名时自动加序号。
- `mode="replace"` 在宿主已确认覆盖时使用，整体替换当前工程的歌词轴和分组。保留工程身份、保存位置、音频和歌曲信息。若要另建作品，沿用宿主的保存后新建流程，再用 `create`。
- `copy_translation_times=True` 按行号为中文翻译补齐缺失的行首和行尾，保留已有时间，跳过时间冲突行。来源为本次传入的主轴，单独追加译文时使用工程的主输出轴。默认各轴独立。
- `split_by_singer=True` 为每条新增轴按实际出现的演唱者建立独立输出分组。A、B 两轴都含「主歌」「和声1」「和声2」时得到 6 个输出源。返回的 `track_ids` 仍为 2 个，输出源见 `track_plan.outputs`。
- `switch_to_editor` 控制导入成功后是否切到打轴页，默认为 `True`。
- 传入 `main` 时，这条原文轴与普通歌词导入一样会自动触发注音分析：仅补未注音字符，保留已有注音，按设置识别中文 / 韩文并重算节奏点。`translation` 和 `extra_tracks` 不会自动注音。自动注音在后台异步执行，完成后作为独立的「注音分析」撤销步骤；`lyric_tracks_import_finished` 只表示歌词轴已装入，不等待分析结束。宿主如需带注音的交接结果，应等 SUG 的注音分析结束后再保存或导出。

**歌词内容**可以是纯文本、逐行或逐字 LRC 等 SUG 支持的歌词文本。原文和译文各自解析，保留各自的时间。
LRC 沿用文件导入时的软件补偿设置。多轴入口保留显式空行，只有时间标签的行可以作为待填译文的模板。
若歌词源省略了整行，宿主可以用列表显式标出缺行位置。
宿主知道精确行号、时间或演唱者时，推荐直接传列表。列表的每一项对应一个行号，支持纯文本字符串、`None` 空行或行字典。
字典中的 `text` 是原样正文，`start_ms`、`end_ms` 是可选的非负整数毫秒，直接用作工程原始时间。
`singer` 是可选的演唱者名。同名演唱者跨轴共用。
宿主可用空行保留缺译的位置，两条轴允许长度不同。若已有原文且还要逐行填写译文，可显式传
`translation=[None] * len(original_rows)` 并开启 `copy_translation_times` 创建带行时间的空译文轴。

```python
# 原文打好轴后单独追加译文，保留第 2 行空位。
sug.import_lyric_tracks(
    translation=["在风之中", None, "远远回响"],
    mode="append",
    copy_translation_times=True,
)

# 检索页已拆好行时，直接传原始毫秒和歌手。
sug.import_lyric_tracks(
    main=[
        {"text": "風の中で", "start_ms": 0, "end_ms": 1200, "singer": "主歌"},
        {"text": "君の声が", "start_ms": 1500, "end_ms": 2800, "singer": "和声1"},
    ],
    translation=["在风之中", "你的声音"],
    extra_tracks={"读音": ["かぜのなかで", "きみのこえが"]},
    copy_translation_times=True,
)
```

**完成与错误处理**　返回 `False` 表示请求未受理，读取 `last_lyric_tracks_import_error` 即可取得原因。
返回 `True` 表示已受理，待 `lyric_tracks_import_finished(bool, str, object)` 发出后再保存或交接。
成功时第三个参数是按「主轴、中文翻译、其他轴」顺序排列的 `list[str]`，略过未传的项。失败时是空列表。
所有轴解析完成后一起写入，可一次撤销和重做。任一轴解析失败、期间切换工程或修改歌词时整批取消，原内容保留。

## 3. 设置后端：SettingsProvider

`frontend/settings/app_settings.py`：

```python
@runtime_checkable
class SettingsProvider(Protocol):
    def load(self) -> dict: ...                       # 主 config（config.json 等价）
    def save(self, data: dict) -> None: ...
    def load_extra(self, key: str, default): ...      # key ∈ {"dictionary","singers","network"}
    def save_extra(self, key: str, data) -> None: ...
```

- `AppSettings(provider=<obj>)`：provider 模式 —— 不碰文件系统，主 config 走 `provider.load/save`，词典/演唱者/网络走 `provider.load_extra/save_extra`。
- `AppSettings.set_default_provider(provider)`：**进程级全局默认**。SUG 代码里散落大量裸 `AppSettings()` 调用，靠这个让它们自动走宿主存储。`for_embedding` 内部会调它。优先级：显式 `provider=` 参数 > `_default_provider` > 文件模式。
- **边界 deepcopy**：进出 provider 的数据都 deepcopy，防止宿主与 SUG 共享嵌套引用导致互相污染。
- **加载期自动迁移（宿主可观察）**：宿主存储里若存在旧扁平键位
  `shortcuts.<action>`，SUG 在首次加载时会把它转化进双模式
  `shortcuts.timing_mode.<action>` / `shortcuts.edit_mode.<action>` 并**立即
  写回宿主**（不覆盖宿主已显式存储的模式键；旧扁平键保留不删——增量
  save_partial 无法表达删除）。此前打包默认的模式键会在深度合并后遮蔽
  旧扁平键，老嵌入用户的自定义键位会静默失效。此外词典引导等既有迁移
  也会在宿主存储为空时首次写入。
- **快捷键默认值迁移（宿主可观察）**：`Ctrl+A` 改为固定「全选」后，SUG
  加载设置时会把仍是旧默认**短按**键位的两个注音动作迁移到新默认值：
  `analyze_rubies_selected` 的 `CTRL+A` → `CTRL+SHIFT+3`，
  `analyze_rubies_by_line` 的 `CTRL+SHIFT+A` → 空（不绑定）。只有存值恰好
  等于旧默认单键值（无后缀或 `:short`）时才迁移；用户改过的值、多键绑定、
  `:long` 长按绑定保持原样。迁移是一次性的：完成后写回
  `shortcut_defaults_rev`（顶层整数），后续加载据此跳过，所以用户事后主动
  把动作重新绑回旧默认键不会被再次改掉。embedded 下经 `provider.save_partial`
  只写迁移路径与 `shortcut_defaults_rev`；宿主未实现 `save_partial` 时按既有
  规则回退全量 `provider.save`。宿主按白名单复制 SUG 设置字段时**必须保留**
  `shortcut_defaults_rev` 与这两个快捷键键，否则每次加载都会重新判断迁移。
- **新增设置键（宿主桥接需保留）**：`import.singer_preset_replace_placeholder`
  （布尔，默认 `true`）。「从软件预设加载演唱者」弹窗按钮行里的「替换默认
  「未命名」」开关会写入该键：勾选时，导入的第一位演唱者会替换项目里默认的
  「未命名」占位演唱者（其名下歌词一并转移），未勾选则只追加、保留占位演唱者。
  embedded 下经 `provider.save_partial` 以点路径
  `{"import.singer_preset_replace_placeholder": bool}` 送达宿主；宿主若按白名单
  复制配置字段，需要带上这个键，否则该开关在宿主环境里只在本次会话内生效。
- **新增设置：`auto_chorus` 顶层 namespace**（`begin_chars` / `end_chars` /
  `target_name`，均为字符串）。这是「演唱者管理 → 按符号自动识别和声」的
  识别符号与上次目标：
  - `begin_chars` / `end_chars` 默认 `（(` / `）)`（同时认全角与半角圆括号），
    可在「设置 → 打轴 → 和声识别」或演唱者管理界面的齿轮弹窗修改；读取与
    保存时都会去掉空白字符。
  - `target_name` 默认空串 = 自动按关键词（和声 / コーラス / chorus /
    harmony）挑选目标演唱者；用户手动选择或执行成功后写入演唱者名，跨工程
    与重启记忆。改名/删除后按名字找不到时自动回落到关键词挑选。
  - embedded 下经 `provider.save_partial` 以点路径送达宿主，例如
    `{"auto_chorus.begin_chars": str, "auto_chorus.end_chars": str,
    "auto_chorus.target_name": str}`；宿主若按白名单复制配置字段，需要带上
    这个顶层 namespace，否则这三项在宿主环境里只在本次会话内生效。宿主旧版
    配置导入的白名单来自其内置 SUG 的 `DEFAULT_SETTINGS`，因此需要内置 SUG
    已包含该 namespace（本次改动未 bump 工作台子模块，旧宿主导入会丢弃它）。
  - 本功能不新增宿主 API / 信号，UI 完全在 SUG 内；嵌入工作台的迷你演唱者
    浮窗与独立版侧边栏共用同一页面，窗口窄时用按需滚动条查看超宽的操作排。

## 4. 运行时路径注入

| 注入项 | 形式 | SUG 侧读取点 |
|---|---|---|
| 缓存目录 | `SUG_CACHE_DIR` **环境变量** | 三处 `_get_cache_dir()`（`frontend/project_store.py`、`backend/infrastructure/audio/tsm_cache.py`、`.../video_converter.py`）优先读它。`project_store` 的缓存路径已**惰性化**（`_cache_dir()`/`_untitled_temp_path()` 函数，非 import 期常量），避免 import 时机固化错路径。 |
| 日志目录 | `SUG_LOGS_DIR` **环境变量** | `app_dirs.logs_dir()` 优先读它。`logs/` 下两类文件都跟随：`ai_timing.log`（AI 打轴模块统一日志，`backend/application/ai_timing/ailog.py`，弹窗「日志」按钮可一键定位）与 `crash.log`（`frontend/crash_guard.py` 全局异常兜底）。宿主不设时两者落在宿主 exe 旁的 `logs/`（不可写时回退 `~/.strange_uta_game/logs`）。 |
| ffmpeg 路径 | 配置键 `tools.ffmpeg_path`（主 config namespace） | `video_converter.get_ffmpeg_path()` |

**注意**：`SUG_CACHE_DIR` 必须在 import SUG 任何模块**之前**设置（虽已惰性化降低风险，但宿主仍应尽早设）。`SUG_LOGS_DIR` 同理尽早设置——`logs_dir()` 惰性解析，但 AI 打轴的 worker 子进程由宿主侧 SUG 进程经 `SUG_AI_TIMING_LOG`（内部机制，宿主无需关心）传递最终路径，两进程写同一份文件。

另有一份日志**不**跟随 `SUG_LOGS_DIR`：AI 打轴的安装流水 `install.log` 始终写在运行环境目录（`<ai_runtime>/install.log`，嵌入模式即宿主托管 runtime 所在处），因为它与运行环境共存亡、随环境重建。

### 4.1 宿主默认目录（作品文件夹）

宿主可以通过 `for_embedding(..., host_dir_provider=...)` 或 `set_host_dir_provider(provider)` 提供打开 / 保存 / 导出的默认目录。`provider(purpose)` 的 `purpose` 为 `"open"` / `"save"` / `"export"`（`project_store.HOST_DIR_*`），返回目录字符串；返回 `None` / `""`、目录不存在或调用抛异常时，按未提供处理。宿主目录只叠加在 `ProjectStore` 原有优先级链的最前面，SUG 自己的设置不被改写：

| 派生目录 | 优先级 | 使用处 |
|---|---|---|
| `working_dir` | 已保存项目 > 宿主 `open` > 音频 > 歌词 > `export.last_export_dir` | 在打轴界面打开歌词 / 音频 / 项目 |
| `save_dir` | 宿主 `save` > `auto_save.default_save_dir` > `working_dir` | 未命名项目保存、另存为 |
| `export_dir` | 宿主 `export` > `export.default_export_dir` > `working_dir` | 导出页预填路径、快捷导出 |

宿主目录变化（切换 / 关闭作品文件夹）后调用 `notify_host_dirs_changed()`：`ProjectStore.host_dirs_changed` 触发导出页重新预填，并放弃上一个作品里「浏览」选过的路径。standalone 模式不注册提供者，行为不变。

## 5. embedded 模式下 SUG 内部的行为契约

`embedded=True` 时，SUG **跳过 / 隐藏 / noop** 以下（全部由宿主接管）：

**跳过**（`if not self._embedded`）：
- 窗口几何持久化（`_win_settings`、几何定时器、resize/change 存盘）
- 全局 Ctrl+S 快捷键注册（改由宿主转发 `trigger_save`）
- 启动期定时器：崩溃恢复弹窗、应用 updater 自检
- `_init_window` 的全局主题 / 标题 / 尺寸 / 居中（只保留 widget 本地背景兜底）
- macOS 原生标题栏、系统按钮和导入后的无边框刷新：嵌入后 `NSView.window()`
  指向宿主窗口，SUG 不修改它的装饰、按钮位置或拖动状态。正常的显示、重绘和
  可见性通知仍保留；standalone 与 Windows 的窗口初始化保持原有行为。
- `closeEvent` 的 `QApplication.quit()`（embedded 下会杀掉宿主进程）
- **全局主题写入**：`SettingsInterface._apply_theme_setting` 在 embedded 下直接
  return —— 不能 set `theme.mode`，否则会通过 `_sync_app_palette()` 掀翻
  宿主 `QApplication.palette()` 并调 `qfluentwidgets.setTheme`，导致工作台
  出现"半亮半暗"崩坏画面。主题归宿主独占（host 通过 `theme_workbench`
  adapter 驱动同一个 SUG `theme` 单例）。

**隐藏 UI**：
- `tools_group`：ffmpeg 路径选择入口（宿主统一管理 ffmpeg；由 provider 判定）
- `_path_card`：配置文件位置卡片（embedded 下配置走宿主，无文件目录概念；由 provider 判定）
- `card_theme`：主题选择卡（embedded 下主题归宿主"界面"设置独占；由 provider 判定）
- `card_high_dpi_scaling`：由显式 `embedded=True` 判定（旧调用兼容 provider
  判定）。进程 DPI awareness 必须由宿主在创建 `QApplication` 前决定，
  嵌入后的 SUG 不能独立切换

**改走 provider**（不访问 standalone 文件）：
- `load/save_dictionary`、`load/save_singer_presets`、`load/save_network_dictionary`（走 `load_extra/save_extra`）
- 网络词典启动自动更新仍会调度；`maybe_auto_update_network_dictionary` 通过
  provider 读取源配置并写回 cache namespace 与更新时间戳。

## 6. AI 打轴宿主能力：ai_timing_host（可选注入）

`for_embedding(..., ai_timing_host=...)` 接受一个满足
`backend/application/ai_timing/host.py::AiTimingHost` 协议的对象（鸭子类型，
宿主不导入 SUG 代码）。传入后 SUG 的「AI 打轴」使用宿主能力；传 `None`
（或省略）时回落 standalone 默认配置，两种模式共用同一弹窗与核心逻辑。

| 方法 | 语义 |
|---|---|
| `separation_status() -> dict` | 工作台分离环境状态 `{available, model, message}`；`available` 涵盖「已配置但服务未运行」（INSTALLED_STOPPED/STARTING）——`separate_vocal` 执行前会自动拉起/等待服务 |
| `effective_identity() -> dict` | 当前生效分离身份 `{model, stem, params}`（人声缓存键组成） |
| `find_session_vocal(source_path, media_sha256) -> Path \| None` | 本次会话已分离、与原音频匹配的人声（零分离复用） |
| `separate_vocal(source_path, on_progress, is_cancelled) -> Path` | 阻塞执行一次工作台人声分离，返回产物路径；取消/失败抛中文异常 |
| `ai_cache_dir() -> Path` | SUG AI 缓存根目录（宿主 `.cache` 范围，§7.2） |
| `model_root() -> Path`（可选） | 统一 AI 模型根目录（对齐模型与分离模型同源管理，嵌入模式复用工作台目录）；缺省 = SUG 自身默认目录 |
| `http_proxy() -> str`（可选） | 当前生效的下载代理 URL；空串/缺省 = 不显式代理（SUG 模型下载默认跟随宿主网络设置，standalone 则用 SUG 自身的「网络与代理」设置） |
| `runtime_python() -> str \| None`（可选，方案 B） | 宿主托管 PyMSS Runtime 的 `python.exe`。路径存在时：SUG 的「安装/修复」向该解释器**增量**安装 AI 依赖（`install_shared`：不建 venv、不重装 torch，torchaudio 按其 torch 版本/变体自动配对），embedded 的对齐 worker 与分离共享同一份 torch（含 CUDA）；**例外**：宿主 torch 比最新的 torchaudio 还新（PyPI 的 torch 常领先官方索引，实测 torch 2.13.0+cpu 时 torchaudio 最高 2.11.0）时精确钉子无候选——torchaudio 2.11 起已与 torch 解耦（wheel 不再声明 torch 依赖），SUG 只补最新 torchaudio、**保留宿主 torch**；仅当回退到 2.11 以前的版本时才需要把 torch/torchaudio 一起对齐（共享 torch 被替换，装完仍经 `note_runtime_changed` 重登记）；返回 None / 路径不存在 = 嵌入模式引导去宿主分离页安装，或经用户确认后独立安装兜底（用户自选/自装解释器优先于托管值）。能力发现用 `getattr`，不实现不影响其余协议 |
| `note_runtime_changed() -> bool`（可选，方案 B 配套） | SUG 增量安装完成后的通知：pip 会升级/降级宿主清单登记在案的共用包（如 audio-separator 需要的 librosa 降级），宿主据此按磁盘现状重登记 installed manifest，否则其下次启动的完整性校验报「文件缺失或损坏」。返回 False / 未实现时 SUG 静默跳过；standalone 无宿主不触发 |
| `stop_separation_service(timeout_s=30) -> dict`（可选，方案 B 配套） | SUG 增量安装（`install_shared`）**开 pip 前**调用：宿主分离服务进程已加载的 torch 等 `.pyd` 锁住 runtime 的 site-packages，pip 覆盖被锁文件可能半失败、留下新旧混杂的安装。宿主应**阻塞等到服务真正停止**（穿过 `SERVICE_STOPPING` 等异步中间态）才返回 `{"stopped": bool, "message": str}`，保证 pip 启动时文件锁已释放；有分离任务在执行时拒绝（`stopped=False` + 中文原因，不打断任务）；服务本就没跑时幂等返回 `stopped=True`。装完由 `note_runtime_changed` 重登记并重启服务；装前没跑则无需显式恢复——`separate_vocal` 执行时自动拉起。未实现时 SUG 静默跳过 |
| `open_separation_page() -> bool`（可选） | 跳转到宿主分离环境页（工作台第 2 步「分离人声」）；返回 False / 未实现时 SUG 回落为文字提示 |

embedded 语义（对应主仓库 AI 打轴计划 §6.2）：跟随工作台当前「分离人声」
设置，不安装第二份 PyMSS Runtime、不复制模型、不在 SUG 设置中保存另一套
分离参数。宿主实现见工作台
`krok_helper/audio_processing/separation/ai_timing_host.py`。

### 6.1 内置数据文件（随 SUG 包分发）

SUG 的 `config/` 目录随包携带 AI 打轴的词典数据，嵌入（冻结）形态经
`sys._MEIPASS/strange_uta_game/config/` 解析，源码形态经包内相对路径解析；
宿主无需复制、注入或另行配置这些文件：

- `e2k.txt` / `cmudict-0.7b`：英文词 → 片假名 / CMU 音素（英文 token
  转写的主进程数据源；`cmudict-0.7b` 亦为英文发音音节节奏点的音素来源）；
- `g2p_en_checkpoint20.npz`（随附 `g2p_en_LICENSE.txt`）：g2p-en（Apache-2.0）
  GRU 权重——CMU 未收录英文生词的离线发音预测，驱动英文发音音节节奏点，
  不用于 AI 打轴、不联网补下；文件缺席或损坏（含截断 npz）时英文生词
  退化为整词一个节奏点，不崩溃。来源与 SHA-256 见 `docs/english_syllables.md`；
- `kanji_readings.json`：日语汉字读音；
- `hanja_korean.json`：汉字 → 韩音谚文映射（8,525 字，Unihan kHangul
  派生，词典词目形优先，词首두음법칙由运行时应用）——韩文歌词的汉字
  缺口注音查表，纯 SUG 内部行为，不涉及 worker 协议与宿主接口；文件
  缺席时韩文汉字保持缺口并在执行前明确报「缺少读音」，不静默注错音。

宿主若维护构建产物校验清单（例如对 `_internal/strange_uta_game/config/`
做文件存在性检查），可自行决定是否纳入上述文件——这不是契约要求，
仅信息同步。

## 7. 宿主侧职责（工作台，分离后**不**跟 SUG 走）

以下在宿主仓库实现，仅列出供理解契约全貌：
- `KrokHelperSettingsBridge`（实现 `SettingsProvider`，桥到工作台 settings.json 的 `lyrics_timing*` 字段）
- `_sync_lyrics_timing_host_paths`（注入 `SUG_CACHE_DIR` + `tools.ffmpeg_path`）
- 启动时一次性迁移老 SUG 配置（`migrate_strange_uta_game_settings`）
- `KaraokeAiTimingHost`（实现 §6 的 `AiTimingHost` 协议，注入给 SUG AI 打轴）

### 7.1 更新器集成点（宿主包装 SUG 更新器内部函数 —— 契约面）

SUG 的独立更新器（`updater_app/`，冻结为 Updater.exe）在宿主形态下由宿主
负责启动、锁定与 handoff。工作台通过 monkey-patch 包装其内部函数注入宿主
语义——**被包装的内部函数因此进入嵌入契约面**：

| 被包装函数（`updater_app/main.py`） | 宿主包装语义（工作台 `krok_helper/updater_app/main.py`） |
|---|---|
| `_cleanup_temp_workdir(work_dir, keep_parts_version="")` | 包装为 `_cleanup_workbench_temp_workdir`：保留主程序 handoff 交接的 `parts/`（增量分包） |

- **签名演进约定**：SUG 侧该函数 2026-10 起增加 `keep_parts_version`
  关键字参数——启动期清理保留**当前运行版本**（`--target-version`）的
  part zip，否则约 100 MB 的增量复用永远失效。宿主包装**必须接受并透传
  新增关键字参数**（建议统一用 `def wrap(work_dir, **kwargs)` 转发形参，
  防同类破坏），不能假定签名冻结。
- **事故实例（2026-10，已修复）**：只收 `work_dir` 一个位置参数的旧包装
  使更新器启动即 `TypeError` 崩溃（退出码 99），全量/增量路径全部不可达
  （`%TEMP%\KaraokeStudioUpdater\updater.log` 可见 traceback）。
- handoff 保住/保留的 part zip **不按版本白名单免检**：`_download_part`
  复用前仍逐个校验内容哈希，过期或损坏缓存校验失败即删——保留不等于免检。

### 7.2 更新分发的 fail-closed 校验（宿主镜像需跟随）

- 每个发布 zip 的同目录必须存在 `.sha256` sidecar（格式
  `<64位hex>  文件名`，coreutils `sha256sum` 兼容）；更新器按
  「成功的 zip URL + `".sha256"`」拼出校验地址（适配 GitHub Release 的
  重定向域名差异）。**缺失 / 拉取失败 / 解析失败 / 不匹配一律拒绝安装**
  （旧行为是跳过校验继续装）。
- 宿主若镜像或代理 SUG 发布资产，**必须连同 `.sha256` 一起镜像**，
  否则该源的全部更新会被拒装。
- 主程序侧 `LaunchPlan.expected_sha256` 经 `--sha256` 参数传给更新器，
  与 sidecar 两条校验任一失败都拒装。

## 8. 字体缓存与预热（宿主可选复用）

`frontend/font_cache.py` —— SUG 所有字体枚举的进程级缓存。宿主进程同样可能携带庞大字体库（数百上千族），可直接复用：

| 接口 | 语义 |
|---|---|
| `prewarm(include_picker_entries=True)` | 同步预热：字体族快照 + 字体选择器条目。适合放在宿主启动的空闲阶段（如闪屏/加载页）。**Qt 侧调用须在主线程。** |
| `prewarm_async(qt_delay_ms=1500, include_picker_entries=True)` | 后台预热：本地化字体名磁盘扫描（纯 stdlib）进后台线程；Qt 侧枚举经 `QTimer.singleShot` 排回主线程。幂等，重复调用不会重建缓存。SUG standalone 启动即自行调用，嵌入时宿主可再调一次（成本为零）。 |
| `invalidate(clear_alias_map=True)` | 清空缓存。宿主运行期安装/卸载系统字体、或调用 `QFontDatabase.addApplicationFont` 之后必须调用，否则 SUG 界面看不到新字体。`clear_alias_map=False` 可保留昂贵的字体文件名扫描结果（确认字体文件未变时）。 |
| `installed_families()` / `installed_family_map()` / `has_installed_family(family)` | 缓存的字体族枚举（供宿主自己的字体 UI 复用，避免各自重复枚举）。 |
| `font_picker_entries()` | 缓存的 `[(族名, 显示名, 搜索文本)]` 条目（含本地化名，已过滤位图字体）。 |

不调用任何接口也安全：缓存全部懒加载，首次访问自动构建——预热只是把成本从"用户首次打开字体选择器"挪到启动空闲期。

## 9. 契约稳定性约定

改动 §1–§6 及 §8 的任何签名 / 行为，视为**破坏性变更**，需：
1. 先更新本文档
2. 跑 `tests/unit/test_embedded_contract.py` 确认（或同步更新测试）
3. 通知宿主维护方

§7.1 列出的**被宿主包装的更新器内部函数**同属契约面：SUG 侧改动其
签名 / 行为（如新增 `keep_parts_version` 这类关键参数）同样视为破坏性
变更，须先更新本文档并通知宿主——宿主包装层在 SUG 更新器冻结之后运行，
签名不匹配会让更新器启动即崩且 standalone 侧无任何先兆。

standalone 行为（`embedded=False` 路径）**绝不能**因 embedded 改动而回退 —— 这是 SUG 独立分发的红线。

## 10. 国际音标（IPA）与字素簇支持（数据契约）

SUG 现已**完整支持国际音标**（[IPA](https://en.wikipedia.org/wiki/International_Phonetic_Alphabet)）
作为主文字与注音文本。宿主若直接消费 `Character` / ruby / 导出文本，请阅读以下契约变化。

### 10.1 核心数据契约：`Character.char` 不再保证单码点

`Character.char` 的语义从「一个 Unicode 码点」升级为「**一个字素簇**（UAX #29 扩展字素簇 + SUG 裁剪）」：

- 组合附加符与其基字是**同一个字符**：`ɛ̃`（U+025B U+0303）、`n̩`、`d̥`、`ŋ̊`、`ẽ`（`e`+U+0301+U+0303，多重叠加）各占一个 `Character`；
- **连结线裁剪（IPA 专属）**：`t͡ʃ`、`k͜p` 等双基字附加符（U+035C–0362、U+1DCD、U+1DFC）把前后两个基字并成**一个** `Character`（塞擦音/双重调音是一个音段、一个节奏点单位）；
- **兼容裁剪**：半角片假名浊点（U+FF9E/FF9F）保持独立字符（既有日文流程行为不变）；
- emoji 序列（ZWJ 家庭、旗帜 RI 对、变体选择符、肤色修饰符）是一个 `Character`；
- 常规日/中/英/韩歌词（不含上述可并簇码点）**逐字符不变**——`split_graphemes(text) == list(text)`。

**宿主必须遵守的规则**：

1. **不要假设 `len(char.char) == 1`**。以 `strange_uta_game.backend.domain.graphemes` 的
   `grapheme_count(text)` / `chars_to_offsets(chars)` / `offset_to_index(offsets, offset)` 做
   「文本偏移 ↔ 字符下标」换算；
2. `sentence.text` 的**码点偏移不等于** `sentence.characters` 下标；
3. `.sug` 存档格式不变（`char` 仍是字符串），旧版 SUG 读取含多码点簇的新文件时按码点拆分显示（可接受降级）；新版打开旧文件时自动把孤立附加符残段（如 `['ɛ','̃']`）**自愈合并**回基字（`Sentence.normalize_graphemes()`，加载时执行）。

### 10.2 自动注音行为（IPA 词）

含「IPA 特有字符」（IPA Extensions U+0250–02AF、间隔修饰字母中的超音段 ˈ ˌ ː ˑ ˞、语音扩展 U+1D00–1DBF、声调字母 U+A700–A71F、连结线、成音节/非成音节等 IPA 专属附加符、上标 4–9 声调数字）的连续语音段按 **IPA 词**处理：

- 整词连词、**音节首**一个节奏点（显式 `.` 音节点 / 重音号优先，否则元音核心 + 最大音节首启发式：`V.CV`、`VC.CCV`；连结线塞擦音是一个辅音单位）；
- 修饰符（`ʰ ʷ ː ˥ ⁿ …`）与重音号 `ˈ ˌ` **永不**自动获得节奏点；
- IPA 词内的 ASCII 字母片段（如 `wɜːld` 的 `ld`）不再被当英文词处理（修复：不再注字母名片假名、不再误加词尾停顿点）；
- 法文/西班牙文等**正字法变音符**（café、naïve、señor、预组合 ã）不触发 IPA 路径，行为与旧版一致；
- 注音分段：`split_into_moras` 对含 IPA 特有字符的读音按**音节**拆分（`həˈləʊ` → `['hə','ˈləʊ']`），假名按拍、英文按字符——基字与附加符永不被拆开。

### 10.3 字体与渲染契约

- **问题背景**：CJK 主字体（微软雅黑等）缺 IPA 字形时逐字回退，附加符与基字分属不同字体、无法 GPOS 锚定——附加符漂移、重音符 `ˈ ˌ`（Tahoma 中是零宽字形）与后字重叠。Qt 的 `tightBoundingRect` 还不计 GPOS 定位的附加符，连词框几何失真。
- **方案**：检测为 IPA 的文本段（IPA 词内的字符、多码点簇）整段改用 **IPA 字体**排版（基字与附加符同字体、带 mark 锚定）。候选链按平台：
  - Windows：Charis SIL → Doulos SIL → Gentium Plus → Andika → **Segoe UI** → Arial → Times New Roman → Cambria → Calibri → Noto Sans → DejaVu Sans（**不含 Tahoma**——其 IPA 重音/长音符零宽）；
  - macOS：SIL 系 → Lucida Grande → Arial Unicode MS → Arial/Times → Menlo → Noto/DejaVu；
  - 其他（Linux 等）：SIL 系 → Noto Sans → DejaVu Sans → FreeSans → Liberation Sans。
- 配置键 `ui.ipa_font`（`"auto"` 默认，走候选链；可填已安装字体名覆盖）。读取点在
  `frontend/font_utils.py::set_ipa_font_override / ipa_font_family / phonetic_lyrics_font`。
- 渲染几何：IPA/多码点簇改用**矢量轮廓墨水**（`QPainterPath.addText` 包围盒，含上下附加符），IPA 文本段的连词框 / wipe 裁剪 / 行墨水上下界按真实墨水计算；不含 IPA / 多码点簇的普通文本继续沿用 `tightBoundingRect` 像素口径，保证这类行与历史逐像素一致；孤立零 advance 附加符仍走矢量墨水兜底。无字形码点的空矩形哨兵值（x≈100000）已归零防护。
- 注音整串单次排版（整簇同字体），分拍宽度按前缀 advance 累计测量（与绘制同源）。

### 10.4 保留字符与已知限制

- 注音行内格式中 `|` `,` `{` `}` `＋` 是结构字符：IPA 音节群 minor break `|` 请用 `‖`（U+2016）或 `.`（U+002E）替代，或以 `，`全角逗号替代分隔语义；
- 上标 0–3（⁰¹²³常见序号）不触发 IPA 判定；上标 4–9（粤语声调）触发；
- **字符分类兼容**（审查后收紧）：`² ³ 1 ⁿ` 与正字法撇号（夏威夷 ʻokina 等）保持历史分类（NUMBER/ALPHABET，保留节奏点资格）；只有无歧义的 IPA 超音段/修饰字母（ˈ ˌ ː ˑ ˞ ʰ ʲ ʷ ˠ ˤ ˥–˩ ˬ ˭）归 `MODIFIER`（永不自动获得节奏点）；
- 纯修饰符串（`˥˥`、孤立 `ˈ`）不构成 IPA 词，不产生词级节奏点/停顿点；
- 半角浊点 `ｶﾞ` 仍按两字符处理（兼容既有日文词典/节奏点规则）；
- AI 打轴对 IPA 主文字按音节首节奏点对齐——`MODIFIER` 字符因 cc=0 不生成对齐单元，多码点簇按基字归 LATIN script 桶（`ai_timing/pronunciation.py::_SCRIPT_BY_CHAR_TYPE`）。

### 10.4.1 导出面与互操作（宿主注意）

- **`export_to_next_payload()["project"]`**：是 Project 域对象的 `deepcopy`（非 dict）——`Character.char` 的多码点字符串原样透传，宿主遍历需 import SUG 类；
- **TTML**：逐字 `<span>` 文本按 `Character.char` 原样写出，`t͡ʃ`/`ɛ̃` 整簇落在 span 内；下游渲染器需正确处理组合附加符；
- **Nicokara**：导出时 `strip_variation_selectors` 会剥离 emoji 变体选择符（`⛰️`→`⛰`）——这是历史行为，与 §10.1 的「emoji 簇不拆散」在**导出面**存在宿主可见差异；
- **版本标记**：`.sug` `CURRENT_VERSION` 维持 `"0.3.0"` 不变（簇字符与旧格式同构、无 schema 变化）；宿主无法从版本号判断文件是否含簇字符，请按 §10.1 规则宽容处理任意 `char` 字符串；
- **自愈边界**：旧存档合并时 leader 的 ruby parts 会以停顿符补齐到 `check_count`；行首孤立附加符（无前驱）保留原样不合并。

### 10.5 测试歌词及注音（覆盖全部情况，已逐行自动验收 20/20）

「正文」输入主文字编辑器/全文本编辑；「注音」列为逐字或整词注音（`{原文||读音}` 或 F2 弹窗）；
「期望」列为自动注音管线（`analyze_and_apply_sentence_pipeline`）+ 预览渲染的正确行为。
CJK 基准行验证旧行为零回归。

| # | 正文 | 注音（IPA） | 期望 |
|---|------|------------|------|
| 1 | `hello world` | `həˈləʊ` `wɜːld` | （基准）英文行为不变：e2k 片假名或用户注音，音节首节奏点 |
| 2 | `赤い花咲く` | （无） | （基准）日文行为不变：汉字注假名（赤=あか 2 拍）、假名 1 拍 |
| 3 | `ˈhɛləʊ wɜːld` | — | IPA 主文字：`h`、`l`、`w` 各 1 节奏点（音节首），`ˈ ː` 0 节奏点，重音号渲染在音节前不重叠 |
| 4 | `ˈt͡ʃaɪnə ˈtʃiːnz` | — | `t͡ʃ` 是**一个**字符（连结线并簇）、载节奏点；`n`（第二音节首）1 节奏点 |
| 5 | `tʰɪŋ kʷɔɪ̯t` | — | 修饰符 `ʰ ʷ` 与非成音节 `ɪ̯` 不占独立节奏点；每词 1 音节 1 节奏点（`t`、`k`） |
| 6 | `n̩d̥ tɑ̃` | — | 成音节 `n̩` 为音节核心；鼻化 `ɑ̃`（IPA 元音+附加符）正常渲染于基字上方；预组合 `ã`（正字法）不触发 IPA |
| 7 | `ɕjɛn˥˥ ʈʂʂ̩˥˥` | — | 声调字母依附前一音段、不占节奏点；每词 1 节奏点；声调条正确渲染 |
| 8 | `ma⁵⁵ si²²` | — | 上标 4–9 触发 IPA（粤语声调数字），上标 1–3 不触发（`si²²` 按普通正字法） |
| 9 | `k̚t̚ ɑ̃ː` | — | extIPA 未爆破 `̚` 依附基字；长音符 `ː` 不占节奏点 |
| 10 | `zəˌdɛnˈtɛst` | — | 次重音 `ˌ`、主重音 `ˈ` 开新音节：`z`、`d`、`t` 各 1 节奏点 |
| 11 | `æk.tʃən` | — | 显式音节点 `.`：`æ`、`t` 各 1 节奏点 |
| 12 | `café naïve señor` | — | （基准）正字法变音符不触发 IPA，行为同旧版 |
| 13 | `hello`（连词组） | `həˈləʊ` | 连词框按**矢量墨水**框住整词注音（含声调/附加符上下越界），重音 `ˈ` 在 `l` 前正常间距 |
| 14 | `大冒険`（连词组） | `da͡iˑbōˌken` | 汉字主文字 + IPA 注音：3 拍按音节分段 `da͡iˑ`/`bō`/`ˌken`，连结线 `a͡i` 与次重音 `ˌ` 正常分段 |
| 15 | `你好` | `nɨ˥ xau˨˩˦` | 每字 1 拍承载整段 IPA 注音（声调字母渲染正确） |
| 16 | `天` | `tʰiɛn˥` | 单字 1 拍：注音整段不拆；2 拍时按音节拆为 `tʰi`/`ɛn˥` |
| 17 | `[2|00:10:00]ɛ̃[00:10:50]`（RL 内联） | — | 旧码点写法：`ɛ̃` 合并 1 字符保留 2 时间戳；簇写法 `{ɛ̃l|[1|ts]hə＋[1]ləʊ}` 往返无损 |
| 18 | `p ɛ ̃ t`（旧 .sug 码点切分） | `p,e,,t` | 加载时 `̃` 并回 `ɛ` 成 `ɛ̃`（leader 优先：保留 ɛ 的时间戳与注音） |
| 19 | `⛰️ ♪ 👨‍👩‍👧 行く` | — | emoji 序列各为一个字符（变体选择符/ZWJ 不拆散），日文行为不变 |
| 20 | `wɜːldx` | — | IPA 词内 `d` 不再误标英文词尾停顿点（`is_sentence_end=False`） |

配套回归测试：`tests/unit/domain/test_graphemes.py`（UAX#29 + 与 Qt `QTextBoundaryFinder`
全 U+0300–036F 交叉验证）、`tests/unit/infrastructure/test_ipa.py`（触发/单位/音节）、
`tests/unit/domain/test_sentence_graphemes.py`（normalize/explode 往返）、
`tests/unit/application/test_auto_check_ipa.py`（自动注音 + 格式往返 + .sug 自愈）、
`tests/unit/frontend/test_karaoke_preview_ipa.py`（渲染几何：哨兵防护/IPA 字体标记/墨水 4 元组）、
`tests/unit/frontend/test_karaoke_preview_legacy_geometry.py`（非 IPA 走字/注音 tight 像素口径、
marker/hitbox 几何）、
`tests/unit/application/test_ipa_review_fixes.py`（subagent 审查反馈的回归：纯修饰符串、
正字法上标兼容、CJK 热路径、音节点×修饰符、查找簇映射）。

本节内容经三个独立 subagent 审查（后端正确性 / 前端渲染与编辑入口 / 文档逐行验收），
审查发现的问题已全部修复并以上述测试锁定。
