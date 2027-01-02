"""批量变更对话框 (Ctrl+H)。

以"修改所选字符"对话框为模板的批量版：顶部加一个"搜索词"字段，
对项目中所有匹配该词的字符区间应用同一份字符级编辑。

行为契约：
- 搜索词空 → 禁用执行
- 新字符长度 == 搜索词长度 → 每处匹配原地修改，保留 timestamps
- 新字符长度 != 搜索词长度 → 弹确认，确认后逐处替换 slice（丢所有匹配处 timestamps）
- 执行后不关闭对话框，显示"已修改 N 处"
"""

from copy import deepcopy
from typing import List, Optional, Tuple

from PyQt6.QtCore import QCoreApplication, QSignalBlocker
from PyQt6.QtWidgets import QDialog

from strange_uta_game.backend.domain import Project
from strange_uta_game.backend.domain.graphemes import (
    chars_to_offsets,
    grapheme_count,
    offset_to_index,
    split_graphemes,
)
from strange_uta_game.backend.domain.models import Character, Ruby, RubyPart
from strange_uta_game.frontend.fluent_widgets import message_info, message_question

from .character_editor import CharacterEditorDialog


class BulkChangeDialog(CharacterEditorDialog):
    """批量变更对话框 — 搜索词 + 字符级编辑，批量应用到所有匹配处。

    构造参数：
        project: 当前项目（None 时执行按钮不起作用）
        parent: 父窗口（期望具备 _store / _timing_service / refresh_lyric_display 等）
        initial_word: 初始搜索词
        initial_reading: 初始注音（逗号分隔，对应每个字符）
    """

    def __init__(
        self,
        project: Optional[Project],
        parent=None,
        initial_word: str = "",
        initial_reading: str = "",
        initial_state: Optional[dict] = None,
    ):
        from .dialogs import _get_ruby_split_mode, apply_char_dialog_state

        super().__init__(
            parent, QCoreApplication.translate("BulkChangeDialog", "批量变更"),
            initial_word, _get_ruby_split_mode(), bulk=True,
        )
        self._project = project
        self._linked_failures: List[Tuple[int, int, str, str]] = []
        self._switch_to_normal = False
        self.btn_switch_normal.clicked.connect(self._on_switch_to_normal)
        self.btn_exec.clicked.connect(self._on_execute)
        self.btn_query.clicked.connect(self._on_query_dict_candidates)
        self.edit_word.textChanged.connect(self._on_word_changed)

        self._refresh_match_count()
        self._refill_from_first_match(initial_reading)
        if initial_state:
            apply_char_dialog_state(self, initial_state)
        self._finish_setup(self.edit_word)

    def _on_switch_to_normal(self) -> None:
        self._switch_to_normal = True
        self.reject()

    def switch_to_normal_requested(self) -> bool:
        return self._switch_to_normal

    def get_switch_state(self) -> dict:
        from strange_uta_game.frontend.editor.timing.dialogs import (
            collect_char_dialog_state,
        )
        return collect_char_dialog_state(self, self.edit_word.text().strip())

    def _on_query_dict_candidates(self):
        """查询候补字典：以搜索词为 word，选中条目后按其格式填充并执行+关闭两窗口。"""
        from strange_uta_game.frontend.editor.timing.dict_candidate_dialog import (
            DictCandidateDialog,
            apply_entry_to_dialog_rows,
        )

        word = self.edit_word.text().strip()
        dlg = DictCandidateDialog(word, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        entry = dlg.get_selected_entry()
        if not entry:
            return
        # 标记 rows 已被外部填充，避免后续搜索词变化覆盖
        self._draft_edited = True
        if apply_entry_to_dialog_rows(self, entry["word"], entry["reading"]):
            # 批量执行（_on_execute 不关闭对话框）后，主动关闭本窗口
            self._on_execute()
            self.accept()

    def _on_word_changed(self, _word: str):
        self._refresh_match_count()
        # 只在用户尚未编辑替换文本或逐字内容时，跟随首个匹配自动填充。
        if not self._draft_edited:
            self._refill_from_first_match("")
        else:
            self._update_actions()

    # ---------- 匹配扫描 ----------

    def _iter_matches(self, word: str):
        """生成 ``(sentence, char_idx, n_chars)`` 非重叠匹配；空词返回空。

        仅匹配完整的 Character，避免搜索基字时改到带附加符的字符。
        """
        if not self._project or not word:
            return
        for sentence in self._project.sentences:
            text = sentence.text
            offsets = chars_to_offsets([c.char for c in sentence.characters])
            idx = 0
            while idx < len(sentence.characters):
                start = offsets[idx]
                end = start + len(word)
                if text.startswith(word, start):
                    stop = offset_to_index(offsets, end)
                    if offsets[stop] == end:
                        yield sentence, idx, stop - idx
                        idx = stop
                        continue
                idx += 1

    def _refresh_match_count(self):
        word = self.edit_word.text().strip()
        self._source_count = grapheme_count(word)
        self._match_count = sum(1 for _ in self._iter_matches(word))
        self.lbl_match.setText(self.tr("找到 {n} 处").format(n=self._match_count) if word else "")

    def _refill_from_first_match(self, fallback_reading: str):
        """自动填入首个匹配；未命中时保留调用方提供的逐字读音。"""
        word = self.edit_word.text().strip()
        with QSignalBlocker(self.edit_new_chars):
            self.edit_new_chars.setText(word)
        first = next(self._iter_matches(word), None) if self._match_count else None
        if first is not None:
            sentence, pos, n_chars = first
            self._fill_from_characters(sentence.characters[pos : pos + n_chars])
        else:
            parts = fallback_reading.split(",") if fallback_reading else []
            glyphs = split_graphemes(word)
            self._set_rows(glyphs, [
                (parts[i] if i < len(parts) else "", "1", False) for i in range(len(glyphs))
            ])

    # ---------- 解析 ----------

    def _parse_ruby(self, raw: str, check_count: int = 1) -> Optional[Ruby]:
        """解析 ruby 文本，根据 check_count 自动分段（用 radio 实时模式）"""
        from strange_uta_game.frontend.editor.timing.dialogs import (
            _radio_split_mode,
            parse_ruby_text,
        )
        return parse_ruby_text(
            raw, check_count, _radio_split_mode(self._radio_direct, self._radio_by_char)
        )

    def _collect_per_char(
        self, new_text: str
    ) -> Tuple[List[Optional[Ruby]], List[int], List[bool]]:
        per_char_ruby: List[Optional[Ruby]] = []
        per_char_check: List[int] = []
        per_char_linked: List[bool] = []
        for i in range(grapheme_count(new_text)):
            if i >= len(self._char_rows):
                per_char_ruby.append(None)
                per_char_check.append(1)
                per_char_linked.append(False)
                continue
            _, edit_ruby, edit_check, chk_linked = self._char_rows[i]
            try:
                check_count = max(0, int(edit_check.text().strip()))
            except ValueError:
                check_count = 1
            per_char_check.append(check_count)
            per_char_ruby.append(self._parse_ruby(edit_ruby.text(), check_count))
            per_char_linked.append(bool(chk_linked.isChecked()))
        return per_char_ruby, per_char_check, per_char_linked

    # ---------- 执行 ----------

    def _on_execute(self):
        if not self._project:
            return
        word = self.edit_word.text().strip()
        if not word:
            return
        # 搜索词仅用于匹配，可 strip；替换文本写回保留原文：
        # .strip() 会吞掉有义空格，且把同长度原地改误判成换长度
        new_text = self.edit_new_chars.text()
        if not new_text.strip():
            return

        per_char_ruby, per_char_check, per_char_linked_req = self._collect_per_char(
            new_text
        )

        # 收集所有匹配（按 sentence 分组，位置升序）
        matches_by_sentence: dict = {}
        for sentence, idx, n_hit in self._iter_matches(word):
            matches_by_sentence.setdefault(id(sentence), (sentence, []))[1].append(
                (idx, n_hit)
            )
        total_matches = sum(len(v[1]) for v in matches_by_sentence.values())
        if total_matches == 0:
            self._match_count = 0
            self._update_actions()
            self.lbl_match.setText(self.tr("找到 0 处（无改动）"))
            return

        same_len = grapheme_count(new_text) == grapheme_count(word)
        if not same_len:
            # 丢时间戳确认
            if not message_question(
                self,
                self.tr("确认批量替换"),
                self.tr(
                    "替换后字符数 ({new}) 与搜索词 ({word}) 不同，\n"
                    "将丢失全部 {n} 处匹配的时间戳。是否继续？"
                ).format(
                    new=grapheme_count(new_text),
                    word=grapheme_count(word),
                    n=total_matches,
                ),
                yes_text=self.tr("是"),
                no_text=self.tr("否"),
            ):
                return

        # 执行前快照（用于 CommandManager 的 undo/redo）
        before_sentences = deepcopy(self._project.sentences)

        self._linked_failures = []
        changed = 0
        new_units = split_graphemes(new_text)

        # 以 project.sentences 的索引记录失败位置，便于 UI 定位
        sentence_idx_map = {id(s): i for i, s in enumerate(self._project.sentences)}

        for sentence, positions in matches_by_sentence.values():
            s_idx = sentence_idx_map.get(id(sentence), -1)
            if same_len:
                # 原地修改，正向遍历即可（长度不变，索引稳定）
                for pos, n_hit in positions:
                    for i, ch_str in enumerate(new_units[:n_hit]):
                        ci = pos + i
                        if ci >= len(sentence.characters):
                            break
                        tgt = sentence.characters[ci]
                        tgt.char = ch_str
                        # 已配套 set_ruby 替换，force=True 安全（无 mora 退化）
                        tgt.set_ruby(per_char_ruby[i])
                        tgt.set_check_count(per_char_check[i], force=True)
                        tgt.push_to_ruby()
                        # linked_to_next 校验：末字/行尾禁止连词（停顿点=语气停顿点，允许连词）
                        req_linked = per_char_linked_req[i]
                        sentence_len = len(sentence.characters)
                        is_last_in_sentence = ci >= sentence_len - 1
                        if req_linked and (
                            is_last_in_sentence
                            or tgt.is_line_end
                        ):
                            reason = (
                                self.tr("最后一个字符")
                                if is_last_in_sentence
                                else self.tr("行尾")
                            )
                            self._linked_failures.append(
                                (s_idx, ci, ch_str, reason)
                            )
                            tgt.linked_to_next = False
                        else:
                            tgt.linked_to_next = req_linked
                    changed += 1
            else:
                # 替换 slice，必须倒序以保持前序位置稳定
                for pos, n_hit in sorted(positions, reverse=True):
                    old_chars = sentence.characters[pos : pos + n_hit]
                    if not old_chars:
                        continue
                    old_last_is_sentence_end = old_chars[-1].is_sentence_end
                    old_last_is_line_end = old_chars[-1].is_line_end
                    singer_id = old_chars[0].singer_id
                    new_chars = []
                    for i, ch_str in enumerate(new_units):
                        # per_char_ruby 每次新建独立 Ruby 对象避免共享
                        src_ruby = per_char_ruby[i]
                        ruby_copy = (
                            Ruby(parts=[RubyPart(text=p.text) for p in src_ruby.parts])
                            if src_ruby is not None
                            else None
                        )
                        new_ch = Character(
                            char=ch_str,
                            ruby=ruby_copy,
                            check_count=per_char_check[i],
                            singer_id=singer_id,
                            linked_to_next=False,
                            is_line_end=False,
                            is_sentence_end=False,
                        )
                        new_chars.append(new_ch)
                    if old_last_is_sentence_end:
                        new_chars[-1].is_sentence_end = True
                    if old_last_is_line_end:
                        new_chars[-1].is_line_end = True
                    # 应用 linked_to_next（需考虑该匹配点处的新末字状态）
                    new_total_len = (
                        len(sentence.characters) - len(old_chars) + len(new_chars)
                    )
                    for i, new_ch in enumerate(new_chars):
                        req_linked = per_char_linked_req[i]
                        abs_idx = pos + i
                        is_last_in_sentence = abs_idx >= new_total_len - 1
                        if req_linked and (
                            is_last_in_sentence
                            or new_ch.is_line_end
                        ):
                            reason = (
                                self.tr("最后一个字符")
                                if is_last_in_sentence
                                else self.tr("行尾")
                            )
                            self._linked_failures.append(
                                (s_idx, abs_idx, new_ch.char, reason)
                            )
                            new_ch.linked_to_next = False
                        else:
                            new_ch.linked_to_next = req_linked
                    sentence.characters[pos : pos + n_hit] = new_chars
                    changed += 1

        # 注册到词典（传入连词信息，保留连词块结构）
        if self.chk_register.isChecked():
            self._register_to_dictionary(new_text, per_char_ruby, per_char_linked_req)

        # 保存注音分段方式配置
        from strange_uta_game.frontend.editor.timing.dialogs import (
            _save_ruby_split_mode,
        )
        _save_ruby_split_mode(self._radio_direct, self._radio_by_char, self._radio_by_mora)

        # 将本次批量变更登记为一次 CommandManager 快照命令（支持撤销/重做）
        self._register_snapshot_command(before_sentences, changed)

        # 通知父窗口刷新
        parent = self.parent()
        timing_service = getattr(parent, "_timing_service", None)
        if timing_service is not None:
            try:
                timing_service.rebuild_global_checkpoints()
            except Exception:
                pass
        reapply_offset = getattr(parent, "_reapply_global_offset", None)
        if callable(reapply_offset):
            reapply_offset()
        refresh = getattr(parent, "refresh_lyric_display", None)
        if callable(refresh):
            refresh()
        update_time_tags = getattr(parent, "_update_time_tags_display", None)
        if callable(update_time_tags):
            update_time_tags()
        update_status = getattr(parent, "_update_status", None)
        if callable(update_status):
            update_status()
        store = getattr(parent, "_store", None)
        if store is not None:
            store.notify("rubies")
            store.notify("checkpoints")
            store.notify("lyrics")
            store.notify("timetags")

        # 弹窗汇总连词失败项
        if self._linked_failures:
            self._show_linked_failures_popup()

        self._refresh_match_count()
        self._update_actions()
        self.lbl_match.setText(self.tr("已修改 {n} 处").format(n=changed))
        # 一次执行后，后续搜索词变化不应再覆盖 rows（用户已 commit 过）
        self._draft_edited = True

    def _register_snapshot_command(self, before_sentences, changed: int) -> None:
        """将批量变更包成 SentenceSnapshotCommand 放进 CommandManager。"""
        if not self._project or changed == 0:
            return
        parent = self.parent()
        timing_service = getattr(parent, "_timing_service", None)
        if timing_service is None:
            return
        command_manager = getattr(timing_service, "command_manager", None)
        if command_manager is None:
            return
        try:
            # 延迟导入避免循环依赖
            from strange_uta_game.backend.application.commands import (
                SentenceSnapshotCommand,
            )
        except Exception:
            return
        after_sentences = deepcopy(self._project.sentences)
        word = self.edit_word.text().strip()
        description = self.tr("批量变更「{word}」（{n} 处）").format(word=word, n=changed)
        command = SentenceSnapshotCommand(
            self._project, before_sentences, after_sentences, description
        )
        command_manager.execute(command)

    def _show_linked_failures_popup(self) -> None:
        """弹窗列出连词失败项。"""
        if not self._linked_failures:
            return
        lines = []
        for s_idx, c_idx, ch, reason in self._linked_failures[:20]:
            lines.append(self.tr("  第 {s} 句 第 {c} 字「{ch}」：{reason}").format(
                s=s_idx + 1, c=c_idx + 1, ch=ch, reason=reason))
        more = ""
        if len(self._linked_failures) > 20:
            more = self.tr("\n...（还有 {n} 项未显示）").format(
                n=len(self._linked_failures) - 20)
        message_info(
            self,
            self.tr("部分连词设置未应用"),
            self.tr("以下位置为末字/行尾，不能设置连词，已自动跳过：\n\n")
            + "\n".join(lines)
            + more,
        )

    def _register_to_dictionary(
        self,
        word: str,
        per_char_ruby: List[Optional[Ruby]],
        per_char_linked: "List[bool] | None" = None,
    ):
        """将词注册到用户词典，完整保留用户设定的 Ruby parts（mora）与连词信息。"""
        try:
            from strange_uta_game.frontend.settings.app_settings import (
                build_annotated_reading,
            )
            from strange_uta_game.frontend.settings.settings_interface import (
                AppSettings,
            )

            reading = build_annotated_reading(word, per_char_ruby, per_char_linked)
            AppSettings().register_dictionary_word(word, reading)
        except Exception:
            pass
