"""Interactive variation tree widget with editable comments, NAGs, and context menu."""

from __future__ import annotations

import html

import chess.pgn
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QHideEvent, QKeyEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QSplitter,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chess_study.core.models import (
    COMMON_NAG_BUTTONS,
    MoveTreeEntry,
    build_move_tree_entries,
    get_node_preview_state,
)
from chess_study.ui.board_preview import (
    BoardPreviewPopup,
    ViewportLeaveFilter,
    index_anchor_spans,
)

_EDITOR_PROTECTED_KEYS: frozenset[int] = frozenset(
    {
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_Up,
        Qt.Key.Key_Down,
        Qt.Key.Key_Home,
        Qt.Key.Key_End,
        Qt.Key.Key_F,
        Qt.Key.Key_T,
        Qt.Key.Key_Space,
    }
)


class _TextShortcutGuard(QObject):
    """Prevent single-key window shortcuts from hijacking keys while typing comments."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Accept ``ShortcutOverride`` events for plain text-editing keys.

        :param watched: Watched text editor widget.
        :param event: Incoming Qt event.
        :returns: ``True`` if the event was consumed, else parent filter result.
        """
        if event.type() == QEvent.Type.ShortcutOverride and isinstance(event, QKeyEvent):
            mods = event.modifiers()
            no_cmd_mods = not (
                mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)
            )
            if no_cmd_mods and event.key() in _EDITOR_PROTECTED_KEYS:
                event.accept()
                return True
        return super().eventFilter(watched, event)


def _node_is_promotable(node: chess.pgn.GameNode) -> bool:
    cur: chess.pgn.GameNode = node
    while isinstance(cur, chess.pgn.ChildNode):
        if cur.parent.variations.index(cur) > 0:
            return True
        cur = cur.parent
    return False


def render_move_tree_html(
    entries: list[MoveTreeEntry],
    active_node: chess.pgn.GameNode,
    *,
    dark_mode: bool = False,
) -> tuple[str, dict[int, chess.pgn.GameNode], str]:
    """Render linearized move entries as compact clickable HTML.

    :param entries: Ordered tree entries produced by
        :func:`chess_study.core.models.build_move_tree_entries`.
    :param active_node: Currently selected PGN node to highlight.
    :param dark_mode: If ``True``, render using dark-palette colors.
    :returns: Tuple of ``(html_source, id_to_node_map, active_anchor_name)``.
    """
    node_map: dict[int, chess.pgn.GameNode] = {}
    active_anchor = ""

    bg = "#1e1e1e" if dark_mode else "#ffffff"
    fg = "#e6e6e6" if dark_mode else "#1f2328"
    muted = "#9aa0a6" if dark_mode else "#57606a"
    active_bg = "#2d5a88" if dark_mode else "#cfe5ff"
    active_fg = "#ffffff" if dark_mode else "#0b2e59"
    nag_color = "#e0a96d" if dark_mode else "#8a4b08"
    var_border = "#4a4f55" if dark_mode else "#d0d7de"
    comment_fg = "#9fb3c8" if dark_mode else "#4a5d73"

    parts: list[str] = [
        "<html><head><style>",
        f"body {{ background-color: {bg}; color: {fg}; font-family: 'Segoe UI', sans-serif; "
        "font-size: 10.5pt; line-height: 1.55; margin: 6px; }}",
        f"a {{ color: {fg}; text-decoration: none; }}",
        f"a.main {{ font-weight: 600; color: {fg}; }}",
        f"a.var {{ font-weight: 400; color: {muted}; }}",
        f"a.active {{ background-color: {active_bg}; color: {active_fg}; font-weight: 700; }}",
        f"span.nag {{ color: {nag_color}; font-weight: 700; }}",
        f"span.comment {{ color: {comment_fg}; font-style: italic; }}",
        f"div.branch {{ margin-left: 14px; padding-left: 8px; "
        f"border-left: 2px solid {var_border}; margin-top: 2px; margin-bottom: 2px; }}",
        "div.rootline { margin-bottom: 4px; }",
        "</style></head><body>",
    ]

    open_depth = 0

    for idx, entry in enumerate(entries):
        node_map[idx] = entry.node
        anchor = f"node_{idx}"
        is_active = entry.node is active_node
        if is_active:
            active_anchor = anchor

        while open_depth > entry.depth:
            parts.append(f'<span style="color:{muted};">)</span></div>')
            open_depth -= 1

        if entry.starts_variation and open_depth == entry.depth and open_depth > 0:
            parts.append(f'<span style="color:{muted};">)</span></div>')
            open_depth -= 1

        while open_depth < entry.depth:
            parts.append('<div class="branch">')
            open_depth += 1

        css_class = "active" if is_active else ("main" if entry.is_mainline else "var")
        escaped_label = html.escape(entry.label)
        if entry.is_root:
            parts.append(
                f'<div class="rootline">'
                f'<a name="{anchor}" class="{css_class}" href="node:{idx}">'
                f"&nbsp;{escaped_label}&nbsp;</a>"
            )
            if entry.comment_text:
                snippet = html.escape(entry.comment_text)
                parts.append(f' <span class="comment">{snippet}</span>')
            parts.append("</div>")
            continue

        if entry.starts_variation:
            parts.append(f'<span style="color:{muted};">(</span> ')

        parts.append(
            f'<a name="{anchor}" class="{css_class}" href="node:{idx}">'
            f"&nbsp;{escaped_label}&nbsp;</a>"
        )
        if entry.nags_text:
            parts.append(f'<span class="nag">{html.escape(entry.nags_text)}</span>')
        if entry.has_annotations:
            parts.append(f'<span style="color:{muted};" title="Has board annotations"> •</span>')
        if entry.comment_text:
            snippet = html.escape(entry.comment_text)
            parts.append(f' <span class="comment">{"{"}{snippet}{"}"}</span>')
        parts.append(" ")

    while open_depth > 0:
        parts.append(f'<span style="color:{muted};">)</span></div>')
        open_depth -= 1

    parts.append("</body></html>")
    return "".join(parts), node_map, active_anchor


class MoveTreeWidget(QWidget):
    """Interactive variation tree with editable comment box, NAG toggles, and context menu.

    Emits :attr:`node_selected`, :attr:`comment_edited`, :attr:`nag_toggled`,
    :attr:`promote_requested`, and :attr:`delete_requested`.
    """

    node_selected = Signal(object)
    comment_edited = Signal(str)
    nag_toggled = Signal(int)
    promote_requested = Signal(object, bool)
    delete_requested = Signal(object)
    _viewport_left = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the variation browser, NAG toggle bar, and comment editor.

        :param parent: Optional parent Qt widget.
        """
        super().__init__(parent)
        self._node_map: dict[int, chess.pgn.GameNode] = {}
        self._entries: list[MoveTreeEntry] = []
        self._last_game: chess.pgn.Game | None = None
        self._active_node: chess.pgn.GameNode | None = None
        self._updating_comment = False
        self._board_flipped = False
        self._anchor_spans: dict[str, tuple[int, int]] = {}
        self._hovered_href = ""

        self._preview = BoardPreviewPopup(self)
        self._viewport_left.connect(self.hide_preview)

        self._tree_label = QLabel("Moves & Variations", self)
        label_font = self._tree_label.font()
        label_font.setBold(True)
        self._tree_label.setFont(label_font)

        self._browser = QTextBrowser(self)
        self._browser.setOpenLinks(False)
        self._browser.setOpenExternalLinks(False)
        self._browser.setMouseTracking(True)
        self._browser.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._browser.anchorClicked.connect(self._on_anchor_clicked)
        self._browser.highlighted.connect(self._on_anchor_highlighted)
        self._browser.verticalScrollBar().valueChanged.connect(self.hide_preview)
        self._browser.customContextMenuRequested.connect(self._on_context_menu)
        self._leave_filter = ViewportLeaveFilter(self._viewport_left.emit, self._browser)
        self._browser.viewport().installEventFilter(self._leave_filter)

        self._nag_buttons: dict[int, QToolButton] = {}
        nag_row = QHBoxLayout()
        nag_row.setContentsMargins(0, 0, 0, 0)
        nag_row.setSpacing(3)
        for nag_code, symbol, tooltip in COMMON_NAG_BUTTONS:
            btn = QToolButton(self)
            btn.setText(symbol)
            btn.setToolTip(tooltip)
            btn.setCheckable(True)
            btn.setAutoRaise(False)
            btn.clicked.connect(lambda _checked=False, code=nag_code: self.nag_toggled.emit(code))
            self._nag_buttons[nag_code] = btn
            nag_row.addWidget(btn)
        nag_row.addStretch(1)

        self._comment_label = QLabel("Comment", self)
        self._comment_edit = QPlainTextEdit(self)
        self._comment_edit.setPlaceholderText("Add a comment for this position or move...")
        self._shortcut_guard = _TextShortcutGuard(self._comment_edit)
        self._comment_edit.installEventFilter(self._shortcut_guard)
        self._comment_edit.textChanged.connect(self._on_comment_text_changed)

        self._tree_refresh_timer = QTimer(self)
        self._tree_refresh_timer.setSingleShot(True)
        self._tree_refresh_timer.setInterval(160)
        self._tree_refresh_timer.timeout.connect(self._refresh_tree_after_comment_edit)

        top_box = QWidget(self)
        top_layout = QVBoxLayout(top_box)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(4)
        top_layout.addWidget(self._tree_label)
        top_layout.addWidget(self._browser, 1)

        bottom_box = QWidget(self)
        bottom_layout = QVBoxLayout(bottom_box)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(4)
        bottom_layout.addLayout(nag_row)
        bottom_layout.addWidget(self._comment_label)
        bottom_layout.addWidget(self._comment_edit, 1)

        splitter = QSplitter(Qt.Orientation.Vertical, self)
        splitter.addWidget(top_box)
        splitter.addWidget(bottom_box)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([350, 140])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(splitter, 1)

    def set_board_flipped(self, flipped: bool) -> None:
        """Keep the move-hover preview mini-board oriented with the main board.

        :param flipped: ``True`` when Black is displayed at the bottom.
        """
        self._board_flipped = flipped
        self._preview.set_flipped(flipped)

    def hide_preview(self) -> None:
        """Immediately hide the floating hover preview and clear hover highlight."""
        self._hovered_href = ""
        self._browser.setExtraSelections([])
        if self._preview.isVisible():
            self._preview.hide()

    def hideEvent(self, event: QHideEvent) -> None:
        """Hide any open preview popup when this widget is hidden.

        :param event: Qt hide event.
        """
        self.hide_preview()
        super().hideEvent(event)

    def _is_dark_palette(self) -> bool:
        return self.palette().base().color().lightness() < 128

    def _render_browser(self, active_node: chess.pgn.GameNode, *, scroll_to_active: bool) -> None:
        scrollbar = self._browser.verticalScrollBar()
        prev_scroll = scrollbar.value()

        html_doc, node_map, active_anchor = render_move_tree_html(
            self._entries,
            active_node,
            dark_mode=self._is_dark_palette(),
        )
        self._node_map = node_map
        scrollbar.blockSignals(True)
        try:
            self._browser.setHtml(html_doc)
            if scroll_to_active and active_anchor:
                self._browser.scrollToAnchor(active_anchor)
            else:
                scrollbar.setValue(prev_scroll)
        finally:
            scrollbar.blockSignals(False)
        self._anchor_spans = index_anchor_spans(self._browser, "node:")

    def set_game_state(
        self,
        game: chess.pgn.Game,
        active_node: chess.pgn.GameNode,
        comment_text: str,
        nags: frozenset[int],
        *,
        rebuild_tree: bool = False,
        scroll_to_active: bool = True,
    ) -> None:
        """Update the rendered variation tree, NAG toggle states, and comment editor.

        :param game: Active PGN game tree.
        :param active_node: Currently selected node within *game*.
        :param comment_text: Stripped human-readable comment for *active_node*.
        :param nags: Frozen set of NAG codes attached to *active_node*.
        :param rebuild_tree: If ``True``, re-linearize *game* even if object identity matches.
        :param scroll_to_active: If ``True``, scroll the active move anchor into view.
        """
        self._tree_refresh_timer.stop()
        game_changed = game is not self._last_game
        if rebuild_tree or game_changed:
            self.hide_preview()
            self._entries = build_move_tree_entries(game)
            self._last_game = game
        self._active_node = active_node

        self._render_browser(active_node, scroll_to_active=scroll_to_active)

        is_move_node = active_node.parent is not None
        for nag_code, btn in self._nag_buttons.items():
            btn.blockSignals(True)
            btn.setEnabled(is_move_node)
            btn.setChecked(nag_code in nags)
            btn.blockSignals(False)

        if self._comment_edit.toPlainText() != comment_text:
            self._updating_comment = True
            try:
                self._comment_edit.setPlainText(comment_text)
            finally:
                self._updating_comment = False

    def _on_comment_text_changed(self) -> None:
        if self._updating_comment:
            return
        self.comment_edited.emit(self._comment_edit.toPlainText())
        self._tree_refresh_timer.start()

    def _refresh_tree_after_comment_edit(self) -> None:
        if self._last_game is None or self._active_node is None:
            return
        self._entries = build_move_tree_entries(self._last_game)
        self._render_browser(self._active_node, scroll_to_active=False)

    def _node_from_url_string(self, raw: str) -> chess.pgn.GameNode | None:
        if not raw.startswith("node:"):
            return None
        try:
            idx = int(raw.removeprefix("node:"))
        except ValueError:
            return None
        return self._node_map.get(idx)

    def _apply_hover_highlight(self, href: str) -> None:
        """Highlight the hovered move anchor using ``ExtraSelection`` without relayout."""
        span = self._anchor_spans.get(href)
        if span is None:
            self._browser.setExtraSelections([])
            return
        start, end = span
        cursor = self._browser.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)

        fmt = QTextCharFormat()
        bg = QColor("#2d5a88") if self._is_dark_palette() else QColor("#cfe5ff")
        fg = QColor("#ffffff") if self._is_dark_palette() else QColor("#0b2e59")
        fmt.setBackground(bg)
        fmt.setForeground(fg)

        sel = QTextEdit.ExtraSelection()
        sel.cursor = cursor
        sel.format = fmt
        self._browser.setExtraSelections([sel])

    def _on_anchor_highlighted(self, url: QUrl) -> None:
        """Show the non-mutating hover preview mini-board for a move anchor."""
        href = url.toString()
        if not href:
            self.hide_preview()
            return
        node = self._node_from_url_string(href)
        if node is None:
            self.hide_preview()
            return
        preview = get_node_preview_state(node)
        if preview.is_root or preview.last_move is None:
            self.hide_preview()
            return

        self._hovered_href = href
        self._apply_hover_highlight(href)

        cursor_pos = QCursor.pos()
        panel_left = self._browser.mapToGlobal(QPoint(0, 0)).x()
        anchor_pos = QPoint(panel_left, cursor_pos.y())
        self._preview.show_position(
            preview.board,
            last_move=preview.last_move,
            caption=preview.label,
            flipped=self._board_flipped,
            anchor_pos=anchor_pos,
        )

    def _on_anchor_clicked(self, url: QUrl) -> None:
        self.hide_preview()
        node = self._node_from_url_string(url.toString())
        if node is not None:
            self.node_selected.emit(node)

    def _on_context_menu(self, pos: QPoint) -> None:
        self.hide_preview()
        anchor = self._browser.anchorAt(pos)
        node = self._node_from_url_string(anchor)
        if node is None or node.parent is None:
            return

        promotable = _node_is_promotable(node)
        menu = QMenu(self)
        act_promote = menu.addAction("Promote Variation")
        act_promote.setEnabled(promotable)
        act_promote_main = menu.addAction("Promote to Mainline")
        act_promote_main.setEnabled(promotable)
        menu.addSeparator()
        act_delete = menu.addAction("Delete from Here")

        chosen = menu.exec(self._browser.viewport().mapToGlobal(pos))
        if chosen is act_promote:
            self.promote_requested.emit(node, False)
        elif chosen is act_promote_main:
            self.promote_requested.emit(node, True)
        elif chosen is act_delete:
            self.delete_requested.emit(node)
