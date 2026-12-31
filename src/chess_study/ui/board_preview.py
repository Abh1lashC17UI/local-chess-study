"""Shared floating non-activating mini-board preview popup and hover helpers.

Reused across the engine PV table, PGN move tree, and variation chooser so all
hover previews share a single widget implementation and the process-wide
``QSvgRenderer`` piece-SVG cache from :mod:`chess_study.ui.board_widget`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import chess
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QTextBrowser, QWidget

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
    avoid_rect: QRect | None = None,
) -> QPoint:
    """Place a popup beside *anchor_pos* and clamp strictly within *available_geom*.

    Prefers appearing to the left of *anchor_pos* (or *avoid_rect* when provided)
    so right-hand panes and chooser lists stay unobstructed; falls back to the
    right side when space on the left is insufficient.

    :param anchor_pos: Global reference point (typically panel left edge + cursor Y).
    :param popup_size: Dimensions of the floating preview window.
    :param available_geom: Usable geometry of the target display screen.
    :param offset: Horizontal gap in pixels between anchor/avoid rect and popup.
    :param avoid_rect: Optional global rectangle the popup should not overlap.
    :returns: Clamped global top-left coordinate for the popup.
    """
    w = popup_size.width()
    h = popup_size.height()

    left_edge = avoid_rect.left() if avoid_rect is not None else anchor_pos.x()
    right_edge = avoid_rect.right() + 1 if avoid_rect is not None else anchor_pos.x()

    x = left_edge - w - offset
    if x < available_geom.left():
        x = right_edge + offset
    y = anchor_pos.y() - h // 2

    max_x = max(available_geom.left(), available_geom.right() - w + 1)
    max_y = max(available_geom.top(), available_geom.bottom() - h + 1)
    x = max(available_geom.left(), min(x, max_x))
    y = max(available_geom.top(), min(y, max_y))
    return QPoint(x, y)


def index_anchor_spans(
    browser: QTextBrowser,
    href_prefix: str,
) -> dict[str, tuple[int, int]]:
    """Collect document character spans for all anchor links matching *href_prefix*.

    :param browser: Populated ``QTextBrowser`` widget whose document is scanned.
    :param href_prefix: Link prefix to index (for example ``"pv:"`` or ``"node:"``).
    :returns: Mapping from full anchor ``href`` string to ``(start_pos, end_pos)``.
    """
    spans: dict[str, tuple[int, int]] = {}
    doc = browser.document()
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            if fragment.isValid():
                href = fragment.charFormat().anchorHref()
                if href.startswith(href_prefix):
                    start = fragment.position()
                    end = start + fragment.length()
                    if href in spans:
                        spans[href] = (spans[href][0], end)
                    else:
                        spans[href] = (start, end)
            it += 1
        block = block.next()
    return spans


class ViewportLeaveFilter(QObject):
    """Invoke a callback immediately when the mouse leaves a watched viewport.

    :param on_leave: Zero-argument callback triggered on ``QEvent.Type.Leave``.
    :param parent: Optional parent ``QObject``.
    """

    def __init__(self, on_leave: Callable[[], None], parent: QObject | None = None) -> None:
        """Initialize the viewport leave filter.

        :param on_leave: Callback executed when a ``Leave`` event arrives.
        :param parent: Optional parent ``QObject``.
        """
        super().__init__(parent)
        self._on_leave = on_leave

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Trigger :attr:`_on_leave` on ``QEvent.Type.Leave``.

        :param watched: Watched viewport object.
        :param event: Incoming Qt event.
        :returns: Result from ``super().eventFilter(watched, event)``.
        """
        if event.type() == QEvent.Type.Leave:
            self._on_leave()
        return super().eventFilter(watched, event)


class BoardPreviewPopup(QWidget):
    """Borderless, mouse-transparent mini-board previewing a hovered chess move."""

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
        last_move: chess.Move | None,
        caption: str,
        flipped: bool,
        anchor_pos: QPoint,
        avoid_rect: QRect | None = None,
    ) -> None:
        """Display *board* near *anchor_pos* without stealing focus or blocking input.

        :param board: Position reached after playing *last_move*.
        :param last_move: Optional move highlighted on the preview board.
        :param caption: Short header text (e.g. ``"PV #1: 2. Nf3"`` or ``"2. Nf3"``).
        :param flipped: Board orientation matching the main board.
        :param anchor_pos: Global reference point used for screen-clamped placement.
        :param avoid_rect: Optional global rectangle the popup should not overlap.
        """
        self._board = board.copy(stack=False)
        self._last_move = last_move
        self._caption = caption
        self._flipped = flipped

        screen = QGuiApplication.screenAt(anchor_pos) or QGuiApplication.primaryScreen()
        if screen is not None:
            target = compute_popup_position(
                anchor_pos,
                self.size(),
                screen.availableGeometry(),
                avoid_rect=avoid_rect,
            )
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
