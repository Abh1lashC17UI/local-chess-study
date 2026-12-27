"""Floating non-activating mini-board preview popup for hovered engine PV moves."""

from __future__ import annotations

from collections.abc import Sequence

import chess
from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from chess_study.ui.board_widget import (
    BoardGeometry,
    compute_board_geometry,
    draw_board_position,
    get_piece_renderers,
)

_PREVIEW_MARGIN = 14.0
_CAPTION_HEIGHT = 24.0
_FRAME_WIDTH = 224
_FRAME_HEIGHT = 248


def compute_pv_prefix_board(
    base_board: chess.Board,
    moves: Sequence[chess.Move],
    move_index: int,
) -> tuple[chess.Board, chess.Move] | None:
    """Apply ``moves[: move_index + 1]`` on a copy of *base_board*.

    :param base_board: Starting position of the principal variation.
    :param moves: Legal UCI move sequence from the engine PV line.
    :param move_index: Zero-based index of the hovered move.
    :returns: ``(resulting_board, last_move)`` or ``None`` if out of range or illegal.
    """
    if move_index < 0 or move_index >= len(moves):
        return None
    temp = base_board.copy(stack=False)
    last_move: chess.Move | None = None
    for idx in range(move_index + 1):
        move = moves[idx]
        if move not in temp.legal_moves:
            return None
        temp.push(move)
        last_move = move
    if last_move is None:
        return None
    return (temp, last_move)


def compute_popup_position(
    anchor_pos: QPoint,
    popup_size: QSize,
    available_geom: QRect,
    *,
    offset: int = 14,
) -> QPoint:
    """Place a popup beside *anchor_pos* and clamp strictly within *available_geom*.

    Prefers appearing to the left of *anchor_pos* so the right-hand engine panel
    stays unobstructed; falls back to the right when space on the left is tight.

    :param anchor_pos: Global reference point (typically panel left edge + cursor Y).
    :param popup_size: Dimensions of the floating preview window.
    :param available_geom: Usable geometry of the target display screen.
    :param offset: Horizontal gap in pixels between anchor and popup.
    :returns: Clamped global top-left coordinate for the popup.
    """
    w = popup_size.width()
    h = popup_size.height()

    x = anchor_pos.x() - w - offset
    if x < available_geom.left():
        x = anchor_pos.x() + offset
    y = anchor_pos.y() - h // 2

    max_x = max(available_geom.left(), available_geom.right() - w + 1)
    max_y = max(available_geom.top(), available_geom.bottom() - h + 1)
    x = max(available_geom.left(), min(x, max_x))
    y = max(available_geom.top(), min(y, max_y))
    return QPoint(x, y)


class PvPreviewPopup(QWidget):
    """Borderless, mouse-transparent mini-board previewing a hovered engine PV move."""

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the non-activating tooltip popup using the shared SVG sprite cache.

        :param parent: Optional parent Qt widget.
        """
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedSize(_FRAME_WIDTH, _FRAME_HEIGHT)

        self._renderers = get_piece_renderers()
        self._board = chess.Board()
        self._last_move: chess.Move | None = None
        self._caption = ""
        self._flipped = False

    def set_flipped(self, flipped: bool) -> None:
        """Match the preview board orientation to the main board.

        :param flipped: ``True`` to show Black at the bottom, ``False`` for White.
        """
        if self._flipped == flipped:
            return
        self._flipped = flipped
        if self.isVisible():
            self.update()

    def show_position(
        self,
        board: chess.Board,
        *,
        last_move: chess.Move,
        caption: str,
        flipped: bool,
        anchor_pos: QPoint,
    ) -> None:
        """Display *board* after *last_move* near *anchor_pos* without stealing focus.

        :param board: Position reached after playing *last_move*.
        :param last_move: Move highlighted on the preview board.
        :param caption: Short header text (e.g. ``"PV #1: 2. Nf3"``).
        :param flipped: Board orientation matching the main board.
        :param anchor_pos: Global reference point used for screen-clamped placement.
        """
        self._board = board.copy(stack=False)
        self._last_move = last_move
        self._caption = caption
        self._flipped = flipped

        screen = QGuiApplication.screenAt(anchor_pos) or QGuiApplication.primaryScreen()
        if screen is not None:
            target = compute_popup_position(anchor_pos, self.size(), screen.availableGeometry())
            self.move(target)

        self.update()
        if not self.isVisible():
            self.show()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint the popup frame, move caption, and aspect-locked mini chessboard.

        :param event: Qt paint event.
        """
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        bg = QColor("#25282c")
        painter.setPen(QPen(QColor("#525860"), 1.0))
        painter.setBrush(bg)
        painter.drawRect(outer)

        caption_rect = QRectF(8.0, 2.0, self.width() - 16.0, _CAPTION_HEIGHT - 2.0)
        cap_font = QFont(self.font())
        cap_font.setPixelSize(12)
        cap_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(cap_font)
        painter.setPen(QColor("#f3f4f6"))
        painter.drawText(
            caption_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter,
            self._caption,
        )

        board_avail_h = float(self.height()) - _CAPTION_HEIGHT
        geom_local = compute_board_geometry(float(self.width()), board_avail_h, _PREVIEW_MARGIN)
        if not geom_local.is_valid:
            return
        geom = BoardGeometry(
            board_rect=geom_local.board_rect.translated(0.0, _CAPTION_HEIGHT),
            square_size=geom_local.square_size,
            margin=geom_local.margin,
        )
        checked_king = self._board.king(self._board.turn) if self._board.is_check() else None
        coord_font = QFont(self.font())
        coord_font.setPixelSize(9)
        coord_font.setWeight(QFont.Weight.Medium)
        draw_board_position(
            painter,
            self._board,
            geom,
            self._renderers,
            flipped=self._flipped,
            last_move=self._last_move,
            checked_king=checked_king,
            draw_coordinates=True,
            coord_font=coord_font,
            coord_color=QColor("#cbd5e1"),
        )
