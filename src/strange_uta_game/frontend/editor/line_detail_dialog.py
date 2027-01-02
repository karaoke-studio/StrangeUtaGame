"""打轴界面的行详情对话框及字符表格转换。"""

import re
from copy import deepcopy
from typing import Optional

from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtGui import QKeyEvent, QKeySequence
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidgetItem,
    QVBoxLayout,
)
from qfluentwidgets import (
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    TableWidget,
)

from strange_uta_game.backend.domain import (
    Character,
    Ruby,
    Sentence,
)
from strange_uta_game.backend.domain.models import RubyPart
from strange_uta_game.frontend.dialog_title_bar import AppDialog
from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.window_sizing import fit_to_screen

# ─────────────────────────────────────────────────────────────────────────
# 行(连词组) ↔ 6 列单元格 的「扁平」互转
#
# 模型：一行 = 一段扁平 checkpoint 序列。
#   - Checkpoint 列：每字符一个计数，逗号分隔（如 "2,2,1"）；累加 = 全行 cp 总数 K
#   - 注音 列：每个 RubyPart(mora) 一段，逗号分隔，全行展平（共 K 段）；空段=无注音
#   - 时间标签 列：每个 checkpoint 一段时间戳，逗号分隔，按序对齐到 K 个 cp；
#     允许空段（缺省/未打轴）；停顿点点附在第 K 段之后
#   - 演唱者 列：每字符一个名字，逗号分隔
# 每个连词组保留原字符，只写回已编辑的字段。表格无法表示完整的导唱标志等属性。


def _row_cells_from_chars(
    chars: list[Character], singer_map: dict
) -> tuple[str, str, str, str, str, str]:
    """一行的 Character 列表 → 6 列单元格文本。"""
    char_str = "".join(c.char for c in chars)
    cp_str = ",".join(str(c.check_count) for c in chars)

    # 注音：每 cp 一段，全行展平；整行无注音则留空
    has_ruby = any(c.ruby for c in chars)
    ruby_segs: list[str] = []
    for c in chars:
        parts = c.ruby.parts if c.ruby else []
        for j in range(c.check_count):
            ruby_segs.append(parts[j].text if j < len(parts) else "")
    # cc=0 字符的注音：每字符一条目，parts 用 | 连接；无注音则为空串
    for c in chars:
        if c.check_count == 0:
            if c.ruby:
                ruby_segs.append("|".join(p.text for p in c.ruby.parts))
            else:
                ruby_segs.append("")
    ruby_str = ",".join(ruby_segs) if has_ruby else ""

    # 时间标签：每个节奏点一段全局时间戳，末尾追加停顿点。整行无时间戳则留空。
    time_segs: list[str] = []
    any_ts = False
    for c in chars:
        for j in range(c.check_count):
            if j < len(c.global_timestamps):
                time_segs.append(_fmt_time(c.global_timestamps[j]))
                any_ts = True
            else:
                time_segs.append("")
    last = chars[-1]
    if last.is_sentence_end:
        if last.global_sentence_end_ts is not None:
            time_segs.append(_fmt_time(last.global_sentence_end_ts))
            any_ts = True
        else:
            time_segs.append("")
    time_str = ",".join(time_segs) if any_ts else ""

    end_str = QCoreApplication.translate("LineDetailDialog", "是") if last.is_sentence_end else ""
    singer_str = ",".join(
        (singer_map.get(c.singer_id, "") if c.singer_id else "") for c in chars
    )
    return char_str, ruby_str, cp_str, end_str, time_str, singer_str


def _build_row_chars(data: dict, originals: list[Character]) -> list[Character]:
    """把已校验的表格编辑合并到草稿，保留未改字段及表格未展示的属性。"""
    glyphs = data["glyphs"]
    counts = data["check_counts"]
    changed = data["changed"]
    aligned = len(originals) == len(glyphs)
    if aligned:
        chars = deepcopy(originals)
    else:
        chars = [Character(char=g) for g in glyphs]
        for i, ch in enumerate(chars):
            ch.linked_to_next = i < len(chars) - 1
            ch.set_offset(originals[0]._global_offset_ms)

    total = sum(counts)
    offset = 0
    zero_idx = total  # 零节奏点字符的注音排在所有普通节奏点后
    for i, ch in enumerate(chars):
        count = counts[i]
        ch.char = glyphs[i]
        ch.check_count = count
        if not aligned or 5 in changed:
            ch.singer_id = data["singer_ids"][i]

        if 1 in changed or 2 in changed:
            mora = data["mora_flat"]
            if count:
                parts = mora[offset : offset + count]
            else:
                entry = mora[zero_idx] if zero_idx < len(mora) else ""
                parts = [part for part in entry.split("|") if part]
            ch.ruby = Ruby(parts=[RubyPart(p) for p in parts]) if any(parts) else None

        if 4 in changed or not aligned:
            # 负偏移可能把不同的原始时间截成同一个 0，未改的槽位保留原值。
            times = []
            for j, t in enumerate(data["ts_flat"][offset : offset + count]):
                if t is None:
                    break
                if j < len(ch.global_timestamps) and t == ch.global_timestamps[j]:
                    times.append(ch.timestamps[j])
                else:
                    times.append(max(0, t - ch._global_offset_ms))
            ch.timestamps = times
        elif 2 in changed:
            # 单改节奏点数时不重排原时间，尤其不能将释放点变成普通节奏点。
            ch.timestamps = ch.timestamps[:count]

        if i == len(chars) - 1 and (not aligned or changed.intersection((3, 4))):
            ch.is_sentence_end = data["is_sentence_end"]
            release = data["ts_flat"][total] if len(data["ts_flat"]) > total else None
            if not ch.is_sentence_end:
                ch.sentence_end_ts = None
            elif release != ch.global_sentence_end_ts:
                ch.sentence_end_ts = (
                    max(0, release - ch._global_offset_ms) if release is not None else None
                )
        if (
            ch.selected_checkpoint_idx is not None
            and ch.selected_checkpoint_idx >= ch.total_timing_points
        ):
            ch.selected_checkpoint_idx = None
        if not aligned or changed.intersection((1, 2, 3, 4, 5)):
            ch.set_offset(ch._global_offset_ms)
            ch.push_to_ruby()
        offset += count
        if count == 0:
            zero_idx += 1
    return chars


def _fmt_time(ms: int) -> str:
    seconds, millis = divmod(ms, 1000)
    fraction = f"{millis:03d}" if millis % 10 else f"{millis // 10:02d}"
    return f"{seconds // 60:02d}:{seconds % 60:02d}.{fraction}"


def _parse_time(text: str) -> Optional[int]:
    """兼容原有百分秒输入，同时支持三位毫秒。"""
    m = re.fullmatch(r"(\d+):(\d{1,2})\.(\d{1,3})", text.strip())
    if not m or int(m[2]) >= 60:
        return None
    millis = int(m[3]) * (1 if len(m[3]) == 3 else 10)
    return (int(m[1]) * 60 + int(m[2])) * 1000 + millis


class LineDetailDialog(AppDialog):
    """行详情对话框 - 允许编辑时间标签，连词合并显示，per-char 演唱者"""

    def __init__(self, sentence: Sentence, project=None, parent=None):
        super().__init__(parent)
        self.sentence = sentence
        self._project = project
        # 行操作只修改草稿。保存后仍可继续编辑，关闭时保留最后一次提交。
        self._rows = deepcopy([word.characters for word in sentence.words])
        self._char_clipboard: list[list[Character]] = []
        self._flags_dropped = False
        self._modified = False
        self._singer_map = {s.id: s.name for s in project.singers} if project else {}

        title_text = self.sentence.text[:30] + (
            "..." if len(self.sentence.text) > 30 else ""
        )
        self.setWindowTitle(self.tr("行详情 - {title}").format(title=title_text))
        fit_to_screen(self, 900, 500)
        self.setFont(ui_font(10))

        self.vbox = QVBoxLayout(self)

        # 提示
        hint = QLabel(self.tr(
            "连词合并为一行；除「字符」外各列均用逗号「,」分隔\n"
            "双击可编辑「字符」「注音」「Checkpoint数」「停顿点」「时间标签」「演唱者」列\n"
            "Checkpoint数：每字符一项（如 2,2,1），累加为本行节奏点总数 K\n"
            "注音：每个 mora 一段、全行展平，段数须等于 K；留空表示整行无注音，不再自动重切\n"
            "时间标签：每个节奏点一段、按序对齐到 K 个节奏点，允许空段(,,)留空；"
            "停顿点写在最后；总数不得超过 K(+停顿点1)\n"
            "停顿点列填写「是」标记为停顿点（独立记录释放时间），留空取消；演唱者每字符一项"
        ))
        self.vbox.addWidget(hint)

        # 段落（AMLL/Apple Music itunes:song-part）：行级属性，不占用字符表。
        part_row = QHBoxLayout()
        part_row.addWidget(QLabel(self.tr("段落："), self))
        self.edit_song_part = QLineEdit(getattr(self.sentence, "song_part", ""), self)
        self.edit_song_part.setPlaceholderText(
            self.tr("Verse / Chorus / PreChorus / Bridge / Intro / Outro ...")
        )
        self.edit_song_part.setToolTip(
            self.tr(
                "TTML 导出时写入 div 的 itunes:song-part；这是歌曲段落"
                "（Verse / Chorus 等），不是演唱者分配；留空表示不标段落"
            )
        )
        part_row.addWidget(self.edit_song_part, 1)
        self.vbox.addLayout(part_row)

        # Table
        char_toolbar = QHBoxLayout()
        self.btn_add_char = PushButton(self.tr("添加字符"), self)
        self.btn_add_char.clicked.connect(self._add_character)
        char_toolbar.addWidget(self.btn_add_char)
        self.btn_delete_char = PushButton(self.tr("删除字符"), self)
        self.btn_delete_char.clicked.connect(self._delete_characters)
        char_toolbar.addWidget(self.btn_delete_char)
        self.btn_copy_char = PushButton(self.tr("复制字符"), self)
        self.btn_copy_char.clicked.connect(self._copy_characters)
        char_toolbar.addWidget(self.btn_copy_char)
        self.btn_insert_char = PushButton(self.tr("插入字符"), self)
        self.btn_insert_char.clicked.connect(self._insert_characters)
        char_toolbar.addWidget(self.btn_insert_char)
        char_toolbar.addStretch()
        self.vbox.addLayout(char_toolbar)

        self.table = TableWidget(self)
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            self.tr("字符"), self.tr("注音"), self.tr("Checkpoint数"),
            self.tr("停顿点"), self.tr("时间标签"), self.tr("演唱者"),
        ])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        if header:
            header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.vbox.addWidget(self.table)
        self.table.installEventFilter(self)

        self._populate_table()

        # 保存/关闭按钮
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        self.btn_save = PrimaryPushButton(self.tr("保存修改"), self)
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self._on_save)
        btn_layout.addWidget(self.btn_save)
        self.btn_close = PushButton(self.tr("关闭"), self)
        self.btn_close.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_close)
        self.vbox.addLayout(btn_layout)

    def _populate_table(self):
        self.table.setRowCount(len(self._rows))
        for row, chars in enumerate(self._rows):
            cells = _row_cells_from_chars(chars, self._singer_map)
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))

    def _selected_detail_rows(self) -> list[int]:
        selection_model = self.table.selectionModel()
        if not selection_model:
            return []
        return sorted(index.row() for index in selection_model.selectedRows())

    def _notify_no_detail_selection(self, content: str):
        InfoBar.warning(
            title=self.tr("未选择字符"),
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=2000,
            parent=self,
        )

    def _insert_rows(self, rows: list[list[Character]]):
        if not self._sync_rows():
            return
        selected = self._selected_detail_rows()
        index = selected[-1] + 1 if selected else len(self._rows)
        self._rows[index:index] = rows
        self._populate_table()

    def _add_character(self):
        new_character = Character(char="　", check_count=0, singer_id=self.sentence.singer_id)
        offset = (
            self._rows[0][0]._global_offset_ms if self._rows
            else getattr(self._project, "global_offset_ms", 0) or 0
        )
        new_character.set_offset(offset)
        self._insert_rows([[new_character]])

    def _delete_characters(self):
        selected = self._selected_detail_rows()
        if not selected:
            self._notify_no_detail_selection(self.tr("请先选择要删除的字符"))
            return
        if len(selected) >= len(self._rows):
            InfoBar.warning(
                title=self.tr("无法删除"),
                content=self.tr("每行至少需要保留 1 个字符"),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2500,
                parent=self,
            )
            return

        if self._sync_rows():
            for row in reversed(selected):
                del self._rows[row]
            self._populate_table()

    def _copy_characters(self):
        selected = self._selected_detail_rows()
        if not selected:
            self._notify_no_detail_selection(self.tr("请先选择要复制的字符"))
            return
        if self._sync_rows():
            self._char_clipboard = deepcopy([self._rows[row] for row in selected])
            for group in self._char_clipboard:
                for ch in group:
                    ch.selected_checkpoint_idx = None

    def _insert_characters(self):
        if not self._char_clipboard:
            InfoBar.warning(
                title=self.tr("剪贴板为空"),
                content=self.tr("请先复制字符"),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2000,
                parent=self,
            )
            return

        self._insert_rows(deepcopy(self._char_clipboard))

    def _handle_shortcut(self, event: QKeyEvent) -> bool:
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_characters()
            return True
        if event.matches(QKeySequence.StandardKey.Paste):
            self._insert_characters()
            return True
        if event.key() == Qt.Key.Key_Delete:
            self._delete_characters()
            return True
        return False

    def eventFilter(self, a0, a1):  # noqa: N802 - Qt virtual method
        if a0 is self.table and a1 is not None and a1.type() == QEvent.Type.KeyPress:
            key_event = a1 if isinstance(a1, QKeyEvent) else None
            if key_event and self._handle_shortcut(key_event):
                return True
        return super().eventFilter(a0, a1)

    def keyPressEvent(self, a0: Optional[QKeyEvent]):  # noqa: N802 - Qt virtual method
        if a0 is not None and self._handle_shortcut(a0):
            a0.accept()
            return
        super().keyPressEvent(a0)

    def _sync_rows(self) -> bool:
        """先校验所有修改，成功后才整体更新草稿，避免刷新表格丢掉输入。"""
        name_to_id = {name: sid for sid, name in self._singer_map.items()}
        # 演唱者列以逗号分隔：名称含逗号会把序列切错位，使该字符的
        # singer_id 被静默清空。本行用到此类演唱者时中止保存并提示。
        used_singer_ids = {c.singer_id for group in self._rows for c in group if c.singer_id}
        dangerous_names = [
            name for sid, name in self._singer_map.items() if "," in name and sid in used_singer_ids
        ]
        if dangerous_names:
            InfoBar.error(
                title=self.tr("无法保存：演唱者名含逗号"),
                content=self.tr(
                    "以下演唱者名称包含分隔符「,」，会破坏演唱者列的逗号分隔，"
                    "请先在演唱者界面改名：\n{names}"
                ).format(names="\n".join(dangerous_names)),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=8000,
                parent=self,
            )
            return False

        errors: list[str] = []
        rows = []
        dropped = False
        for row_idx, original in enumerate(self._rows):
            cells = _row_cells_from_chars(original, self._singer_map)
            changed = {
                col for col, text in enumerate(cells)
                if self.table.item(row_idx, col).text() != text
            }
            if not changed:
                rows.append(original)
                continue
            data, row_errors = self._parse_row(row_idx, name_to_id, changed)
            errors.extend(row_errors)
            if data is None:
                continue
            chars = _build_row_chars(data, original)
            if len(chars) != len(original):
                dropped |= any(c.force_singer_tag or c.needs_guide or c.is_guide for c in original)
            rows.append(chars)

        if errors:
            InfoBar.warning(
                title=self.tr("数据校验失败，未保存"),
                content="\n".join(errors[:8]),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=6000,
                parent=self,
            )
            return False
        self._rows = rows
        self._flags_dropped |= dropped
        return True

    def _on_save(self):
        if not self._sync_rows():
            return
        characters = [ch for group in self._rows for ch in group]
        # Character.__eq__ 不比较导唱等标志；复制替换时这些标志也可能变化。
        if [vars(c) for c in characters] != [vars(c) for c in self.sentence.characters]:
            for i, ch in enumerate(characters):
                ch.is_line_end = i == len(characters) - 1
            if characters:
                characters[-1].linked_to_next = False
            self.sentence.characters = deepcopy(characters)
            self._modified = True

        song_part = self.edit_song_part.text().strip()
        if song_part != self.sentence.song_part:
            self.sentence.song_part = song_part
            self._modified = True
        self._populate_table()

        if self._flags_dropped:
            self._flags_dropped = False
            InfoBar.warning(
                title=self.tr("字符级标志已丢弃"),
                content=self.tr(
                    "本次保存增删了字符，原有字符上的强制演唱者标签/导唱标记"
                    "无法按位对齐，已被丢弃"
                ),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=5000,
                parent=self,
            )

        InfoBar.success(
            title=self.tr("已保存"),
            content=self.tr("数据已更新"),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=2000,
            parent=self,
        )

    def _parse_row(
        self, row_idx: int, name_to_id: dict, changed=None
    ) -> tuple[Optional[dict], list[str]]:
        """把一行 6 列解析为扁平数据并校验。

        返回 (data | None, errors)。data 字段：
          glyphs / check_counts / mora_flat / ts_flat(全局,允许None) /
          is_sentence_end / singer_ids。任一校验失败返回 (None, errors)。
        """
        errors: list[str] = []

        def cell(col: int) -> str:
            item = self.table.item(row_idx, col)
            return item.text() if item else ""

        # --- 字符 (col 0) —— 按字素簇拆分（ɛ̃/t͡ʃ 是一个字符）；旧码点行
        # （簇数与 cp 项数不齐但码点数齐）回退码点拆分保兼容 ---
        from strange_uta_game.backend.domain.graphemes import split_graphemes

        if changed is None:
            changed = set(range(6))
        glyphs = (
            split_graphemes(cell(0)) if 0 in changed
            else [c.char for c in self._rows[row_idx]]
        )
        if not glyphs:
            errors.append(self.tr("行 {row}: 字符不能为空").format(row=row_idx + 1))
            return None, errors
        n = len(glyphs)

        # --- Checkpoint (col 2) —— 每字符一项，累加得全行 cp 总数 K ---
        cp_text = cell(2).strip()
        cp_tokens = cp_text.split(",") if cp_text != "" else []
        if len(cp_tokens) != n:
            if len(cp_tokens) == len(cell(0)):
                # 旧码点行：按码点拆分（每码点一项 cp）
                glyphs = list(cell(0))
                n = len(glyphs)
            else:
                errors.append(
                    self.tr("行 {row}: 节奏点列需 {n} 项（与字符数一致），当前 {actual} 项").format(
                        row=row_idx + 1, n=n, actual=len(cp_tokens)
                    )
                )
                return None, errors
        check_counts: list[int] = []
        for token in cp_tokens:
            token = token.strip()
            try:
                check_counts.append(max(0, int(token)))
            except ValueError:
                errors.append(self.tr("行 {row}: 节奏点 '{token}' 不是整数").format(row=row_idx + 1, token=token))
        if errors:
            return None, errors
        total_cp = sum(check_counts)

        # --- 停顿点 (col 3) —— 末字 ---
        # 兼容中文界面复制的旧表格，同时接受当前界面提示的标记。
        is_sentence_end = cell(3).strip() in ("是", self.tr("是"))

        # --- 注音 (col 1) —— 全行展平，每段一个 mora；段数须 == K ---
        ruby_text = cell(1)
        cc0_count = sum(1 for c in check_counts if c == 0)
        if not changed.intersection((1, 2)) or not ruby_text.strip():
            mora_flat = [""] * total_cp
        else:
            mora_flat = [m.strip() for m in ruby_text.split(",")]
            expected_min = total_cp + cc0_count
            if len(mora_flat) < total_cp:
                errors.append(
                    self.tr("行 {row}: 注音段数 {count} 少于节奏点总数 {total}").format(
                        row=row_idx + 1, count=len(mora_flat), total=total_cp
                    )
                )
                return None, errors
            if len(mora_flat) > expected_min:
                errors.append(
                    self.tr("行 {row}: 注音段数 {count} 超过预期 {expected}（节奏点 {total} + cc=0 字符 {zero}）").format(
                        row=row_idx + 1, count=len(mora_flat), expected=expected_min,
                        total=total_cp, zero=cc0_count
                    )
                )
                return None, errors

        # --- 时间标签 (col 4) —— 全行展平，按序对齐 cp，允许空段(缺省) ---
        time_text = cell(4).strip()
        ts_flat: list[Optional[int]] = []
        if time_text and (4 in changed or len(glyphs) != len(self._rows[row_idx])):
            segs = time_text.split(",")
            if 4 not in changed:
                # 手动增删同组字符后，释放点仍在普通节奏点之后。
                old_release = segs.pop() if self._rows[row_idx][-1].is_sentence_end else ""
                segs = segs[:total_cp] + [""] * max(0, total_cp - len(segs))
                if is_sentence_end:
                    segs.append(old_release)
            max_allowed = total_cp + (1 if is_sentence_end else 0)
            if len(segs) > max_allowed:
                errors.append(
                    self.tr("行 {row}: 时间戳个数 {count} 超过上限 {limit}（节奏点 {total}{pause}）").format(
                        row=row_idx + 1, count=len(segs), limit=max_allowed, total=total_cp,
                        pause=self.tr("+停顿点1") if is_sentence_end else "",
                    )
                )
                return None, errors
            for seg in segs:
                seg = seg.strip()
                if seg == "":
                    ts_flat.append(None)
                else:
                    ms = _parse_time(seg)
                    if ms is None:
                        errors.append(self.tr("行 {row}: 无法解析时间 '{value}'").format(row=row_idx + 1, value=seg))
                    else:
                        ts_flat.append(ms)
            if errors:
                return None, errors

        # --- 演唱者 (col 5) —— 每字符一项 ---
        singer_text = cell(5)
        singer_tokens = singer_text.split(",") if singer_text.strip() != "" else []
        singer_ids: list[str] = []
        for i in range(n):
            sname = singer_tokens[i].strip() if i < len(singer_tokens) else ""
            singer_ids.append(name_to_id.get(sname, "") if sname else "")

        return {
            "changed": changed,
            "glyphs": glyphs,
            "check_counts": check_counts,
            "mora_flat": mora_flat,
            "ts_flat": ts_flat,
            "is_sentence_end": is_sentence_end,
            "singer_ids": singer_ids,
        }, errors

    def was_modified(self) -> bool:
        return self._modified
