"""Compact, non-intrusive variation chooser popup with hover mini-board previews."""

from __future__ import annotations

import chess.pgn
from PySide6.QtCore import QModelIndex, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication, QHideEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_study.core.models import (
    VariationOption,
    get_node_preview_state,
    list_variation_options,
)
from chess_study.ui.board_preview import BoardPreviewPopup, ViewportLeaveFilter

_CHOOSER_WIDTH = 330
_MAX_VISIBLE_ROWS = 7
_ROW_HEIGHT = 28
_MIN_LIST_HEIGHT = 56


def format_variation_row_text(option: VariationOption) -> str:
    """Format a single :class:`VariationOption` row label for display.

    :param option: Candidate variation metadata.
    :returns: Single-line label with number, move, NAGs, ``(Main)`` tag, and snippet.
    """
    head = f"{option.choice_number}. {option.move_label}{option.nags_text}"
    if option.is_main:
        head += " (Main)"
    if option.comment_snippet:
        return f"{head} - {option.comment_snippet}"
    return head


class VariationChooserPopup(QWidget):
    """Non-activating, scrollable popup listing variations at a branch point.

    Keyboard highlight (:attr:`_selected_index`) always defaults to item ``1``
    (main variation). Mouse hover displays the shared :class:`BoardPreviewPopup`
    without altering the keyboard selection unless the user clicks the row.
    """

    variation_chosen = Signal(object)  # chess.pgn.ChildNode
    _viewport_left = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the non-activating variation chooser and shared preview popup.

        :param parent: Optional parent Qt widget.
        """
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedWidth(_CHOOSER_WIDTH)

        self._options: list[VariationOption] = []
        self._selected_index = 0
        self._board_flipped = False
        self._branch_node: chess.pgn.GameNode | None = None

        self._preview = BoardPreviewPopup(self)
        self._viewport_left.connect(self._hide_preview)

        frame = QFrame(self)
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        frame.setFrameShadow(QFrame.Shadow.Raised)

        self._header = QLabel("Variations", frame)
        header_font = self._header.font()
        header_font.setBold(True)
        self._header.setFont(header_font)

        self._list = QListWidget(frame)
        self._list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list.setMouseTracking(True)
        self._list.setAlternatingRowColors(True)
        self._list.setUniformItemSizes(True)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.entered.connect(self._on_row_hovered)
        self._list.itemClicked.connect(self._on_item_clicked)
        self._list.verticalScrollBar().valueChanged.connect(self._hide_preview)
        self._leave_filter = ViewportLeaveFilter(self._viewport_left.emit, self._list)
        self._list.viewport().installEventFilter(self._leave_filter)

        self._hint = QLabel("Right/Enter: go | 1-9: pick | Up/Down: move | Esc: close", frame)
        hint_font = self._hint.font()
        hint_font.setPointSize(max(7, hint_font.pointSize() - 1))
        self._hint.setFont(hint_font)
        self._hint.setStyleSheet("color: #6b7280;")

        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(8, 6, 8, 6)
        frame_layout.setSpacing(4)
        frame_layout.addWidget(self._header)
        frame_layout.addWidget(self._list, 1)
        frame_layout.addWidget(self._hint)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(frame)

    @property
    def branch_node(self) -> chess.pgn.GameNode | None:
        """Node whose variations are currently displayed.

        :returns: Branching ``GameNode``, or ``None`` when hidden.
        """
        return self._branch_node

    @property
    def selected_index(self) -> int:
        """Zero-based keyboard-highlighted variation index.

        :returns: Active index in ``0..len(options)-1``.
        """
        return self._selected_index

    def selected_node(self) -> chess.pgn.ChildNode | None:
        """Return the child node corresponding to the keyboard-highlighted row.

        :returns: Highlighted ``ChildNode``, or ``None`` if no options are loaded.
        """
        if not (0 <= self._selected_index < len(self._options)):
            return None
        return self._options[self._selected_index].node

    def set_board_flipped(self, flipped: bool) -> None:
        """Match the hover preview mini-board orientation to the main board.

        :param flipped: ``True`` when Black is at the bottom.
        """
        self._board_flipped = flipped
        self._preview.set_flipped(flipped)

    def show_for_node(
        self,
        node: chess.pgn.GameNode,
        *,
        anchor_rect: QRect,
        flipped: bool,
    ) -> bool:
        """Populate and show the chooser for *node*'s child variations.

        Anchors beside the right edge of *anchor_rect* (typically the right pane
        or move tree) and clamps strictly within the screen's available geometry
        so the main chessboard remains uncovered.

        :param node: Branching PGN node with more than one child variation.
        :param anchor_rect: Global widget rectangle used to anchor the popup.
        :param flipped: Current main board orientation.
        :returns: ``True`` if shown, else ``False`` when *node* has fewer than 2 children.
        """
        options = list_variation_options(node)
        if len(options) <= 1:
            self.hide_chooser()
            return False

        self._hide_preview()
        self._options = list(options)
        self._branch_node = node
        self._board_flipped = flipped
        self._selected_index = 0
        self._header.setText(f"Choose Variation ({len(options)} options)")

        self._list.blockSignals(True)
        try:
            self._list.clear()
            for option in self._options:
                label = format_variation_row_text(option)
                item = QListWidgetItem(label)
                item.setToolTip(label)
                self._list.addItem(item)
            self._list.setCurrentRow(0)
        finally:
            self._list.blockSignals(False)

        visible_rows = min(len(self._options), _MAX_VISIBLE_ROWS)
        row_h = max(_ROW_HEIGHT, self._list.sizeHintForRow(0)) if self._options else _ROW_HEIGHT
        list_h = max(_MIN_LIST_HEIGHT, visible_rows * row_h + 6)
        self._list.setFixedHeight(list_h)
        self.adjustSize()

        center_pt = anchor_rect.topRight()
        screen = QGuiApplication.screenAt(center_pt) or QGuiApplication.primaryScreen()
        x = anchor_rect.right() - self.width() + 1
        y = anchor_rect.top() + 8
        if screen is not None:
            avail = screen.availableGeometry()
            max_x = max(avail.left(), avail.right() - self.width() + 1)
            max_y = max(avail.top(), avail.bottom() - self.height() + 1)
            x = max(avail.left(), min(x, max_x))
            y = max(avail.top(), min(y, max_y))
        self.move(QPoint(x, y))

        if not self.isVisible():
            self.show()
        return True

    def hide_chooser(self) -> None:
        """Dismiss the chooser popup and any open hover preview mini-board."""
        self._hide_preview()
        self._branch_node = None
        self._options = []
        self._selected_index = 0
        if self.isVisible():
            self.hide()

    def move_selection(self, delta: int) -> None:
        """Move the keyboard highlight by *delta* rows and preview the highlighted move.

        :param delta: Relative row offset (for example ``-1`` for Up, ``+1`` for Down).
        """
        if not self._options:
            return
        new_idx = max(0, min(len(self._options) - 1, self._selected_index + delta))
        if new_idx == self._selected_index:
            return
        self._selected_index = new_idx
        self._list.setCurrentRow(new_idx)
        item = self._list.item(new_idx)
        if item is not None:
            self._list.scrollToItem(item)
        self._show_preview_for_row(new_idx)

    def contains_global_pos(self, global_pos: QPoint) -> bool:
        """Return whether *global_pos* falls inside the visible chooser popup.

        :param global_pos: Screen-space pointer coordinate.
        :returns: ``True`` if visible and *global_pos* lies inside frame geometry.
        """
        return self.isVisible() and self.frameGeometry().contains(global_pos)

    def hideEvent(self, event: QHideEvent) -> None:
        """Hide the preview popup whenever the chooser closes.

        :param event: Qt hide event.
        """
        self._hide_preview()
        super().hideEvent(event)

    def _hide_preview(self) -> None:
        """Close the floating mini-board preview without altering keyboard selection."""
        if self._preview.isVisible():
            self._preview.hide()

    def _show_preview_for_row(self, row: int) -> None:
        """Display the shared preview mini-board beside the chooser for *row*."""
        if not (0 <= row < len(self._options)):
            self._hide_preview()
            return
        option = self._options[row]
        preview = get_node_preview_state(option.node)
        if preview.last_move is None:
            self._hide_preview()
            return

        item = self._list.item(row)
        if item is None:
            self._hide_preview()
            return
        avoid = self.frameGeometry()
        rect = self._list.visualItemRect(item)
        row_center_y = self._list.viewport().mapToGlobal(rect.center()).y()
        anchor_pos = QPoint(avoid.left(), row_center_y)
        self._preview.show_position(
            preview.board,
            last_move=preview.last_move,
            caption=f"{option.choice_number}. {preview.label}",
            flipped=self._board_flipped,
            anchor_pos=anchor_pos,
            avoid_rect=avoid,
        )

    def _on_row_hovered(self, model_index: QModelIndex) -> None:
        """Preview the hovered variation row without changing keyboard selection."""
        row = model_index.row()
        if 0 <= row < len(self._options):
            self._show_preview_for_row(row)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        """Emit the clicked row's variation node immediately."""
        row = self._list.row(item)
        if 0 <= row < len(self._options):
            chosen = self._options[row].node
            self._hide_preview()
            self.variation_chosen.emit(chosen)
