"""Interactive custom ``QPainter`` chess board with cached ``QSvgRenderer`` sprites.

Provides process-wide piece-SVG caching, reusable board rendering, aspect-locked
geometry with zero clipping, click-to-move and drag-and-drop entry, promotion
chooser dialog, right-click PGN shape drawing, and a separate transient overlay
arrow layer for engine best-move and threat arrows.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import chess
import chess.svg
from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from chess_study.core.annotations import (
    AnnotationColor,
    NodeAnnotations,
    toggle_arrow,
    toggle_highlight,
)

COORD_MARGIN = 22.0
MIN_COORD_SQUARE_SIZE = 14.0

_LIGHT_SQUARE = QColor("#F0D9B5")
_DARK_SQUARE = QColor("#B58863")
_BORDER_COLOR = QColor("#5C432C")
_LAST_MOVE_LIGHT = QColor(205, 210, 106, 155)
_LAST_MOVE_DARK = QColor(170, 162, 58, 165)
_SELECTED_OVERLAY = QColor(32, 118, 72, 130)
_LEGAL_DOT_COLOR = QColor(20, 85, 30, 135)

_ANNOTATION_COLORS: dict[AnnotationColor, QColor] = {
    "G": QColor(21, 120, 27, 200),
    "R": QColor(180, 38, 38, 205),
    "Y": QColor(230, 143, 0, 210),
    "B": QColor(20, 82, 178, 205),
}

_ENGINE_BEST_ARROW_COLOR = QColor(20, 100, 45, 210)
_ENGINE_THREAT_ARROW_COLOR = QColor(205, 35, 35, 215)

_PROMOTION_ORDER: tuple[chess.PieceType, ...] = (
    chess.QUEEN,
    chess.ROOK,
    chess.BISHOP,
    chess.KNIGHT,
)


@dataclass(frozen=True, slots=True)
class BoardGeometry:
    """Computed aspect-locked square geometry inside a board viewport.

    :param board_rect: Centered square rectangle containing the 8x8 grid.
    :param square_size: Width and height of a single square in logical pixels.
    :param margin: Coordinate gutter reserved on each side of the board.
    """

    board_rect: QRectF
    square_size: float
    margin: float

    @property
    def is_valid(self) -> bool:
        """Whether the computed board has positive square size.

        :returns: ``True`` if :attr:`square_size` is greater than zero.
        """
        return self.square_size > 0.0


def compute_board_geometry(
    width: float,
    height: float,
    margin: float = COORD_MARGIN,
) -> BoardGeometry:
    """Compute a centered, aspect-locked square board reserving *margin* on all sides.

    :param width: Viewport width in logical pixels.
    :param height: Viewport height in logical pixels.
    :param margin: Fixed coordinate gutter subtracted from both edges.
    :returns: Computed :class:`BoardGeometry` instance.
    """
    board_size = max(0.0, min(width, height) - 2.0 * margin)
    left = (width - board_size) * 0.5
    top = (height - board_size) * 0.5
    return BoardGeometry(
        board_rect=QRectF(left, top, board_size, board_size),
        square_size=board_size / 8.0,
        margin=margin,
    )


def square_to_grid(square: chess.Square, *, flipped: bool) -> tuple[int, int]:
    """Map a chess square to display grid ``(col, row)`` with ``(0, 0)`` at top-left.

    :param square: Chess square index (``0`` = ``a1``, ``63`` = ``h8``).
    :param flipped: ``True`` when Black is at the bottom.
    :returns: Tuple of ``(col, row)`` in ``0..7``.
    """
    file_idx = chess.square_file(square)
    rank_idx = chess.square_rank(square)
    if flipped:
        return (7 - file_idx, rank_idx)
    return (file_idx, 7 - rank_idx)


def grid_to_square(col: int, row: int, *, flipped: bool) -> chess.Square | None:
    """Map display grid ``(col, row)`` back to a chess square.

    :param col: Display column in ``0..7``.
    :param row: Display row in ``0..7``.
    :param flipped: ``True`` when Black is at the bottom.
    :returns: Matching ``chess.Square`` index, or ``None`` if out of bounds.
    """
    if not (0 <= col < 8 and 0 <= row < 8):
        return None
    if flipped:
        file_idx = 7 - col
        rank_idx = row
    else:
        file_idx = col
        rank_idx = 7 - row
    return chess.square(file_idx, rank_idx)


def annotation_color_for_modifiers(modifiers: Qt.KeyboardModifier) -> AnnotationColor:
    """Map keyboard modifiers during right-click drawing to a PGN annotation color.

    Mapping: ``Shift`` → Red (``R``), ``Ctrl`` → Blue (``B``),
    ``Alt`` → Yellow (``Y``), default → Green (``G``).

    :param modifiers: Active Qt keyboard modifier flags.
    :returns: Single-letter PGN color code.
    """
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        return "R"
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        return "B"
    if modifiers & Qt.KeyboardModifier.AltModifier:
        return "Y"
    return "G"


_SHARED_RENDERERS: dict[str, QSvgRenderer] | None = None


def build_piece_renderers() -> dict[str, QSvgRenderer]:
    """Generate the 12 vector piece SVGs once via ``chess.svg.piece()``.

    :returns: Mapping from piece symbol (e.g. ``"K"``, ``"p"``) to ``QSvgRenderer``.
    """
    renderers: dict[str, QSvgRenderer] = {}
    for color in (chess.WHITE, chess.BLACK):
        for piece_type in (
            chess.PAWN,
            chess.KNIGHT,
            chess.BISHOP,
            chess.ROOK,
            chess.QUEEN,
            chess.KING,
        ):
            piece = chess.Piece(piece_type, color)
            svg_data = chess.svg.piece(piece).encode("utf-8")
            renderer = QSvgRenderer(QByteArray(svg_data))
            renderer.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            renderers[piece.symbol()] = renderer
    return renderers


def get_piece_renderers() -> dict[str, QSvgRenderer]:
    """Return the process-wide cached dict of 12 ``QSvgRenderer`` piece sprites.

    :returns: Shared mapping reused by the main board, setup dialog, and hover preview.
    """
    global _SHARED_RENDERERS
    if _SHARED_RENDERERS is None:
        _SHARED_RENDERERS = build_piece_renderers()
    return _SHARED_RENDERERS


def draw_board_position(
    painter: QPainter,
    board: chess.Board,
    geom: BoardGeometry,
    renderers: dict[str, QSvgRenderer],
    *,
    flipped: bool = False,
    last_move: chess.Move | None = None,
    checked_king: chess.Square | None = None,
    draw_coordinates: bool = False,
    coord_font: QFont | None = None,
    coord_color: QColor | None = None,
) -> None:
    """Render squares, last-move highlight, check marker, pieces, and border onto *painter*.

    :param painter: Active ``QPainter`` target.
    :param board: Position to render.
    :param geom: Precomputed :class:`BoardGeometry`.
    :param renderers: Cached mapping from piece symbols to ``QSvgRenderer`` instances.
    :param flipped: ``True`` to render Black at the bottom.
    :param last_move: Optional move whose origin and destination squares are highlighted.
    :param checked_king: Optional square receiving a radial red check gradient.
    :param draw_coordinates: Whether to paint ``a``-``h`` and ``1``-``8`` labels.
    :param coord_font: Font used when *draw_coordinates* is ``True``.
    :param coord_color: Text color used when *draw_coordinates* is ``True``.
    """
    sq_size = geom.square_size
    left = geom.board_rect.left()
    top = geom.board_rect.top()

    for row in range(8):
        for col in range(8):
            color = _LIGHT_SQUARE if (row + col) % 2 == 0 else _DARK_SQUARE
            painter.fillRect(
                QRectF(left + col * sq_size, top + row * sq_size, sq_size, sq_size),
                color,
            )

    def _sq_rect(square: chess.Square) -> QRectF:
        col, row = square_to_grid(square, flipped=flipped)
        return QRectF(left + col * sq_size, top + row * sq_size, sq_size, sq_size)

    if last_move is not None:
        for square in (last_move.from_square, last_move.to_square):
            col, row = square_to_grid(square, flipped=flipped)
            color = _LAST_MOVE_LIGHT if (row + col) % 2 == 0 else _LAST_MOVE_DARK
            painter.fillRect(_sq_rect(square), color)

    if checked_king is not None:
        rect = _sq_rect(checked_king)
        gradient = QRadialGradient(rect.center(), rect.width() * 0.52)
        gradient.setColorAt(0.0, QColor(235, 30, 30, 235))
        gradient.setColorAt(0.45, QColor(215, 30, 30, 175))
        gradient.setColorAt(1.0, QColor(200, 20, 20, 0))
        painter.fillRect(rect, QBrush(gradient))

    pad = sq_size * 0.03
    for square, piece in board.piece_map().items():
        renderer = renderers.get(piece.symbol())
        if renderer is None:
            continue
        target = _sq_rect(square)
        renderer.render(painter, target.adjusted(pad, pad, -pad, -pad))

    painter.setPen(QPen(_BORDER_COLOR, 1.2))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRect(geom.board_rect)

    if draw_coordinates and sq_size >= MIN_COORD_SQUARE_SIZE and coord_font is not None:
        painter.setFont(coord_font)
        if coord_color is not None:
            painter.setPen(coord_color)
        files = "hgfedcba" if flipped else "abcdefgh"
        ranks = "12345678" if flipped else "87654321"
        bottom = geom.board_rect.bottom()
        for idx, ch in enumerate(files):
            rect = QRectF(left + idx * sq_size, bottom + 2.0, sq_size, geom.margin - 2.0)
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                ch,
            )
        for idx, ch in enumerate(ranks):
            rect = QRectF(left - geom.margin, top + idx * sq_size, geom.margin - 4.0, sq_size)
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                ch,
            )


def render_piece_icon(renderer: QSvgRenderer, logical_size: int, dpr: float) -> QIcon:
    """Render a cached SVG piece sprite into a crisp HiDPI ``QIcon``.

    :param renderer: Piece ``QSvgRenderer`` instance.
    :param logical_size: Logical icon dimension in pixels.
    :param dpr: Device pixel ratio used for HiDPI scaling.
    :returns: Transparent-background ``QIcon`` containing the rendered piece.
    """
    px = max(1, round(logical_size * dpr))
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(2.0, 2.0, px - 4.0, px - 4.0))
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    return QIcon(pixmap)


class _PromotionDialog(QDialog):
    """Compact modal chooser for pawn promotion piece selection."""

    def __init__(
        self,
        color: chess.Color,
        renderers: dict[str, QSvgRenderer],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Promote Pawn")
        self.setModal(True)
        self.selected_piece: chess.PieceType | None = None

        dpr = self.devicePixelRatioF() if self.devicePixelRatioF() > 0 else 1.0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        for piece_type in _PROMOTION_ORDER:
            piece = chess.Piece(piece_type, color)
            renderer = renderers[piece.symbol()]
            btn = QToolButton(self)
            btn.setIcon(render_piece_icon(renderer, 48, dpr))
            btn.setIconSize(QSize(48, 48))
            btn.setToolTip(chess.piece_name(piece_type).capitalize())
            btn.clicked.connect(lambda _checked=False, pt=piece_type: self._choose(pt))
            layout.addWidget(btn)

    def _choose(self, piece_type: chess.PieceType) -> None:
        self.selected_piece = piece_type
        self.accept()


class BoardWidget(QWidget):
    """Aspect-locked vector chess board with move entry and right-click annotations.

    Emits :attr:`flipped_changed`, :attr:`move_requested`, and
    :attr:`annotations_changed`. Transient engine overlay arrows are stored
    separately from user PGN shapes so they are never serialized.
    """

    flipped_changed = Signal(bool)
    move_requested = Signal(object)
    annotations_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, interactive: bool = True) -> None:
        """Initialize the board widget using the shared SVG piece cache.

        :param parent: Optional parent Qt widget.
        :param interactive: When ``False``, disables mouse move entry and shape drawing.
        """
        super().__init__(parent)
        self._board = chess.Board()
        self._last_move: chess.Move | None = None
        self._annotations = NodeAnnotations()
        self._checked_king: chess.Square | None = None
        self._flipped = False
        self._interactive = interactive
        self._renderers = get_piece_renderers()

        # Left-click / drag move interaction state.
        self._selected_square: chess.Square | None = None
        self._legal_targets: set[chess.Square] = set()
        self._drag_origin: chess.Square | None = None
        self._drag_start_pos: QPointF | None = None
        self._drag_current_pos: QPointF | None = None
        self._is_dragging = False
        self._drag_kept_existing_selection = False

        # Right-click annotation drawing state.
        self._right_origin: chess.Square | None = None
        self._right_current: chess.Square | None = None
        self._right_color: AnnotationColor = "G"

        # Transient engine overlay arrows (never persisted into PGN annotations).
        self._best_move_arrow: chess.Move | None = None
        self._threat_arrow: chess.Move | None = None

        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setSizePolicy(policy)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def sizeHint(self) -> QSize:
        """Return the preferred board widget size.

        :returns: Default ``QSize(560, 560)``.
        """
        return QSize(560, 560)

    def minimumSizeHint(self) -> QSize:
        """Return the minimum shrinkable board widget size for splitters.

        :returns: Minimum ``QSize(200, 200)``.
        """
        return QSize(200, 200)

    @property
    def is_flipped(self) -> bool:
        """Whether Black is currently displayed at the bottom of the board.

        :returns: ``True`` if flipped, else ``False``.
        """
        return self._flipped

    def set_flipped(self, flipped: bool) -> None:
        """Set board orientation and emit :attr:`flipped_changed` if it changes.

        :param flipped: ``True`` to place Black at the bottom.
        """
        if self._flipped == flipped:
            return
        self._flipped = flipped
        self.flipped_changed.emit(self._flipped)
        self.update()

    def toggle_flip(self) -> None:
        """Invert the current board orientation."""
        self.set_flipped(not self._flipped)

    def set_state(
        self,
        board: chess.Board,
        *,
        last_move: chess.Move | None = None,
        annotations: NodeAnnotations | None = None,
        checked_king: chess.Square | None = None,
    ) -> None:
        """Update the displayed position, highlights, check marker, and user shapes.

        :param board: Position to display (copied without move stack).
        :param last_move: Optional last move to highlight.
        :param annotations: User ``[%cal]``/``[%csl]`` shapes for the current node.
        :param checked_king: Optional checked king square receiving a radial highlight.
        """
        self._board = board.copy(stack=False)
        self._last_move = last_move
        self._annotations = annotations if annotations is not None else NodeAnnotations()
        self._checked_king = checked_king
        self._clear_interaction_state()
        self.update()

    def set_annotations(self, annotations: NodeAnnotations) -> None:
        """Update displayed user annotations without clearing active piece selection.

        :param annotations: Updated :class:`NodeAnnotations`.
        """
        self._annotations = annotations
        self.update()

    def set_engine_arrows(
        self,
        *,
        best_move: chess.Move | None = None,
        threat_move: chess.Move | None = None,
    ) -> None:
        """Set transient engine overlay arrows without touching user PGN annotations.

        :param best_move: Top engine move drawn in dark green, or ``None``.
        :param threat_move: Opponent threat move drawn in crimson, or ``None``.
        """
        if self._best_move_arrow == best_move and self._threat_arrow == threat_move:
            return
        self._best_move_arrow = best_move
        self._threat_arrow = threat_move
        self.update()

    def set_best_move_arrow(self, move: chess.Move | None) -> None:
        """Update only the transient dark-green engine best-move arrow.

        :param move: Legal best move to draw, or ``None`` to clear.
        """
        if self._best_move_arrow == move:
            return
        self._best_move_arrow = move
        self.update()

    def set_threat_arrow(self, move: chess.Move | None) -> None:
        """Update only the transient red opponent-threat arrow.

        :param move: Opponent threat move to draw, or ``None`` to clear.
        """
        if self._threat_arrow == move:
            return
        self._threat_arrow = move
        self.update()

    def clear_engine_arrows(self) -> None:
        """Clear both transient engine overlay arrows."""
        self.set_engine_arrows(best_move=None, threat_move=None)

    def _clear_interaction_state(self) -> None:
        self._selected_square = None
        self._legal_targets.clear()
        self._drag_origin = None
        self._drag_start_pos = None
        self._drag_current_pos = None
        self._is_dragging = False
        self._drag_kept_existing_selection = False
        self._right_origin = None
        self._right_current = None

    def _select_square(self, square: chess.Square | None) -> None:
        self._selected_square = square
        self._legal_targets.clear()
        if square is None:
            return
        for move in self._board.legal_moves:
            if move.from_square == square:
                self._legal_targets.add(move.to_square)

    def _is_own_piece(self, square: chess.Square) -> bool:
        piece = self._board.piece_at(square)
        return piece is not None and piece.color == self._board.turn

    def _resolve_legal_move(
        self,
        origin: chess.Square,
        destination: chess.Square,
    ) -> chess.Move | None:
        matching = [
            move
            for move in self._board.legal_moves
            if move.from_square == origin and move.to_square == destination
        ]
        if not matching:
            return None
        if len(matching) == 1 and matching[0].promotion is None:
            return matching[0]
        dialog = _PromotionDialog(self._board.turn, self._renderers, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.selected_piece is None:
            return None
        for move in matching:
            if move.promotion == dialog.selected_piece:
                return move
        return None

    def _attempt_move(self, origin: chess.Square, destination: chess.Square) -> bool:
        move = self._resolve_legal_move(origin, destination)
        self._select_square(None)
        self.update()
        if move is None:
            return False
        self.move_requested.emit(move)
        return True

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._interactive:
            super().mousePressEvent(event)
            return

        pos = event.position()
        sq = self.square_at(pos)

        if event.button() == Qt.MouseButton.RightButton:
            self._right_origin = sq
            self._right_current = sq
            self._right_color = annotation_color_for_modifiers(event.modifiers())
            if sq is not None:
                self.update()
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            self._right_origin = None
            self._right_current = None
            if sq is None:
                self._select_square(None)
                self.update()
                event.accept()
                return

            if self._selected_square is not None and sq in self._legal_targets:
                self._attempt_move(self._selected_square, sq)
                event.accept()
                return

            if self._is_own_piece(sq):
                self._drag_kept_existing_selection = self._selected_square == sq
                self._select_square(sq)
                self._drag_origin = sq
                self._drag_start_pos = pos
                self._drag_current_pos = pos
                self._is_dragging = False
                self.update()
                event.accept()
                return

            self._select_square(None)
            self.update()
            event.accept()
            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._interactive:
            super().mouseMoveEvent(event)
            return

        pos = event.position()

        if self._right_origin is not None:
            new_sq = self.square_at(pos)
            if new_sq != self._right_current:
                self._right_current = new_sq
                self.update()
            event.accept()
            return

        if self._drag_origin is not None and self._drag_start_pos is not None:
            threshold = max(4, QApplication.startDragDistance())
            if not self._is_dragging:
                delta = pos - self._drag_start_pos
                if math.hypot(delta.x(), delta.y()) >= threshold:
                    self._is_dragging = True
            if self._is_dragging:
                self._drag_current_pos = pos
                self.update()
            event.accept()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._interactive:
            super().mouseReleaseEvent(event)
            return

        pos = event.position()
        sq = self.square_at(pos)

        if event.button() == Qt.MouseButton.RightButton and self._right_origin is not None:
            origin = self._right_origin
            color = self._right_color
            self._right_origin = None
            self._right_current = None
            if sq is not None:
                if sq == origin:
                    updated = toggle_highlight(self._annotations, origin, color)
                else:
                    updated = toggle_arrow(self._annotations, origin, sq, color)
                self._annotations = updated
                self.annotations_changed.emit(updated)
            self.update()
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton and self._drag_origin is not None:
            origin = self._drag_origin
            was_dragging = self._is_dragging
            kept_same = self._drag_kept_existing_selection
            self._drag_origin = None
            self._drag_start_pos = None
            self._drag_current_pos = None
            self._is_dragging = False
            self._drag_kept_existing_selection = False

            if was_dragging:
                if sq is not None and sq != origin and sq in self._legal_targets:
                    self._attempt_move(origin, sq)
                else:
                    self._select_square(origin)
                    self.update()
            elif kept_same:
                self._select_square(None)
                self.update()
            else:
                self.update()
            event.accept()
            return

        super().mouseReleaseEvent(event)

    def geometry_metrics(self) -> BoardGeometry:
        """Compute the current aspect-locked :class:`BoardGeometry` for this widget.

        :returns: Geometry derived from current widget width, height, and ``COORD_MARGIN``.
        """
        return compute_board_geometry(float(self.width()), float(self.height()), COORD_MARGIN)

    def square_rect(self, square: chess.Square, geom: BoardGeometry | None = None) -> QRectF:
        """Compute the display rectangle for *square* in widget coordinates.

        :param square: Target chess square index.
        :param geom: Optional precomputed :class:`BoardGeometry`.
        :returns: Rectangle covering *square*.
        """
        metrics = geom if geom is not None else self.geometry_metrics()
        col, row = square_to_grid(square, flipped=self._flipped)
        return QRectF(
            metrics.board_rect.left() + col * metrics.square_size,
            metrics.board_rect.top() + row * metrics.square_size,
            metrics.square_size,
            metrics.square_size,
        )

    def square_at(self, pos: QPointF) -> chess.Square | None:
        """Hit-test a widget position and return the chess square beneath it.

        :param pos: Position in widget-local logical coordinates.
        :returns: Matching ``chess.Square`` index, or ``None`` if outside the board.
        """
        metrics = self.geometry_metrics()
        if not metrics.is_valid or not metrics.board_rect.contains(pos):
            return None
        col = int((pos.x() - metrics.board_rect.left()) // metrics.square_size)
        row = int((pos.y() - metrics.board_rect.top()) // metrics.square_size)
        return grid_to_square(col, row, flipped=self._flipped)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        geom = self.geometry_metrics()
        if not geom.is_valid:
            return

        self._draw_squares(painter, geom)
        self._draw_last_move(painter, geom)
        self._draw_selected_square(painter, geom)
        self._draw_check_highlight(painter, geom)
        self._draw_pieces(painter, geom)
        self._draw_legal_targets(painter, geom)
        self._draw_highlights(painter, geom)
        self._draw_arrows(painter, geom)
        self._draw_engine_arrows(painter, geom)
        self._draw_right_preview(painter, geom)
        self._draw_dragged_piece(painter, geom)
        self._draw_border(painter, geom)
        if geom.square_size >= MIN_COORD_SQUARE_SIZE:
            self._draw_coordinates(painter, geom)

    def _draw_squares(self, painter: QPainter, geom: BoardGeometry) -> None:
        sq_size = geom.square_size
        left = geom.board_rect.left()
        top = geom.board_rect.top()
        for row in range(8):
            for col in range(8):
                is_light = (row + col) % 2 == 0
                color = _LIGHT_SQUARE if is_light else _DARK_SQUARE
                painter.fillRect(
                    QRectF(left + col * sq_size, top + row * sq_size, sq_size, sq_size),
                    color,
                )

    def _draw_last_move(self, painter: QPainter, geom: BoardGeometry) -> None:
        if self._last_move is None:
            return
        for square in (self._last_move.from_square, self._last_move.to_square):
            col, row = square_to_grid(square, flipped=self._flipped)
            is_light = (row + col) % 2 == 0
            color = _LAST_MOVE_LIGHT if is_light else _LAST_MOVE_DARK
            painter.fillRect(self.square_rect(square, geom), color)

    def _draw_selected_square(self, painter: QPainter, geom: BoardGeometry) -> None:
        if self._selected_square is None:
            return
        painter.fillRect(self.square_rect(self._selected_square, geom), _SELECTED_OVERLAY)

    def _draw_check_highlight(self, painter: QPainter, geom: BoardGeometry) -> None:
        if self._checked_king is None:
            return
        rect = self.square_rect(self._checked_king, geom)
        center = rect.center()
        radius = rect.width() * 0.52
        gradient = QRadialGradient(center, radius)
        gradient.setColorAt(0.0, QColor(235, 30, 30, 235))
        gradient.setColorAt(0.45, QColor(215, 30, 30, 175))
        gradient.setColorAt(1.0, QColor(200, 20, 20, 0))
        painter.fillRect(rect, QBrush(gradient))

    def _draw_pieces(self, painter: QPainter, geom: BoardGeometry) -> None:
        drag_sq = self._drag_origin if self._is_dragging else None
        for square, piece in self._board.piece_map().items():
            renderer = self._renderers.get(piece.symbol())
            if renderer is None:
                continue
            target = self.square_rect(square, geom)
            pad = geom.square_size * 0.03
            if square == drag_sq:
                painter.save()
                painter.setOpacity(0.32)
                renderer.render(painter, target.adjusted(pad, pad, -pad, -pad))
                painter.restore()
            else:
                renderer.render(painter, target.adjusted(pad, pad, -pad, -pad))

    def _draw_legal_targets(self, painter: QPainter, geom: BoardGeometry) -> None:
        if not self._legal_targets:
            return
        sq = geom.square_size
        for target_sq in self._legal_targets:
            rect = self.square_rect(target_sq, geom)
            has_piece = self._board.piece_at(target_sq) is not None
            is_ep_capture = (
                self._selected_square is not None
                and self._board.ep_square == target_sq
                and self._board.is_en_passant(chess.Move(self._selected_square, target_sq))
            )
            if has_piece or is_ep_capture:
                ring_width = max(2.5, sq * 0.085)
                painter.setPen(QPen(_LEGAL_DOT_COLOR, ring_width))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                inset = ring_width * 0.5 + sq * 0.02
                painter.drawEllipse(rect.adjusted(inset, inset, -inset, -inset))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(_LEGAL_DOT_COLOR))
                radius = max(3.5, sq * 0.14)
                painter.drawEllipse(rect.center(), radius, radius)

    def _draw_single_highlight(
        self,
        painter: QPainter,
        geom: BoardGeometry,
        square: chess.Square,
        color: QColor,
    ) -> None:
        stroke = max(2.0, geom.square_size * 0.08)
        rect = self.square_rect(square, geom)
        painter.setPen(QPen(color, stroke))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        inset = stroke * 0.5 + geom.square_size * 0.03
        painter.drawEllipse(rect.adjusted(inset, inset, -inset, -inset))

    def _draw_highlights(self, painter: QPainter, geom: BoardGeometry) -> None:
        for item in self._annotations.highlights:
            color = _ANNOTATION_COLORS.get(item.color, _ANNOTATION_COLORS["G"])
            self._draw_single_highlight(painter, geom, item.square, color)

    def _draw_single_arrow(
        self,
        painter: QPainter,
        geom: BoardGeometry,
        origin: chess.Square,
        destination: chess.Square,
        color: QColor,
        *,
        width_scale: float = 1.0,
        lateral_offset: float = 0.0,
    ) -> None:
        sq = geom.square_size
        shaft_width = max(2.5, sq * 0.16 * width_scale)
        head_length = max(7.0, sq * 0.36 * max(0.85, width_scale))
        head_half_width = max(5.0, sq * 0.25 * max(0.85, width_scale))
        start_offset = sq * 0.22

        p1 = self.square_rect(origin, geom).center()
        p2 = self.square_rect(destination, geom).center()
        dx = p2.x() - p1.x()
        dy = p2.y() - p1.y()
        length = math.hypot(dx, dy)
        if length <= 1e-3:
            return
        ux = dx / length
        uy = dy / length
        px = -uy
        py = ux

        if lateral_offset != 0.0:
            shift_x = px * lateral_offset * sq
            shift_y = py * lateral_offset * sq
            p1 = QPointF(p1.x() + shift_x, p1.y() + shift_y)
            p2 = QPointF(p2.x() + shift_x, p2.y() + shift_y)

        eff_start = min(start_offset, length * 0.2)
        eff_head = min(head_length, length * 0.55)
        tail = QPointF(p1.x() + ux * eff_start, p1.y() + uy * eff_start)
        neck = QPointF(p2.x() - ux * eff_head, p2.y() - uy * eff_head)

        pen = QPen(
            color,
            shaft_width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(tail, neck)

        head = QPolygonF(
            [
                p2,
                QPointF(neck.x() + px * head_half_width, neck.y() + py * head_half_width),
                QPointF(neck.x() - px * head_half_width, neck.y() - py * head_half_width),
            ]
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawPolygon(head)

    def _draw_arrows(self, painter: QPainter, geom: BoardGeometry) -> None:
        for arrow in self._annotations.arrows:
            color = _ANNOTATION_COLORS.get(arrow.color, _ANNOTATION_COLORS["G"])
            self._draw_single_arrow(painter, geom, arrow.origin, arrow.destination, color)

    def _draw_engine_arrows(self, painter: QPainter, geom: BoardGeometry) -> None:
        best = self._best_move_arrow
        threat = self._threat_arrow
        same_pair = (
            best is not None
            and threat is not None
            and best.from_square == threat.from_square
            and best.to_square == threat.to_square
        )
        opposite_pair = (
            best is not None
            and threat is not None
            and best.from_square == threat.to_square
            and best.to_square == threat.from_square
        )
        best_offset = -0.09 if same_pair else (0.09 if opposite_pair else 0.0)
        threat_offset = 0.09 if (same_pair or opposite_pair) else 0.0
        if best is not None and best.from_square != best.to_square:
            self._draw_single_arrow(
                painter,
                geom,
                best.from_square,
                best.to_square,
                _ENGINE_BEST_ARROW_COLOR,
                width_scale=0.95,
                lateral_offset=best_offset,
            )
        if threat is not None and threat.from_square != threat.to_square:
            self._draw_single_arrow(
                painter,
                geom,
                threat.from_square,
                threat.to_square,
                _ENGINE_THREAT_ARROW_COLOR,
                width_scale=0.82,
                lateral_offset=threat_offset,
            )

    def _draw_right_preview(self, painter: QPainter, geom: BoardGeometry) -> None:
        if self._right_origin is None or self._right_current is None:
            return
        base = _ANNOTATION_COLORS.get(self._right_color, _ANNOTATION_COLORS["G"])
        preview_color = QColor(base.red(), base.green(), base.blue(), 135)
        if self._right_current == self._right_origin:
            self._draw_single_highlight(painter, geom, self._right_origin, preview_color)
        else:
            self._draw_single_arrow(
                painter,
                geom,
                self._right_origin,
                self._right_current,
                preview_color,
            )

    def _draw_dragged_piece(self, painter: QPainter, geom: BoardGeometry) -> None:
        if not self._is_dragging or self._drag_origin is None or self._drag_current_pos is None:
            return
        piece = self._board.piece_at(self._drag_origin)
        if piece is None:
            return
        renderer = self._renderers.get(piece.symbol())
        if renderer is None:
            return
        size = geom.square_size * 1.04
        target = QRectF(
            self._drag_current_pos.x() - size * 0.5,
            self._drag_current_pos.y() - size * 0.5,
            size,
            size,
        )
        renderer.render(painter, target)

    def _draw_border(self, painter: QPainter, geom: BoardGeometry) -> None:
        pen = QPen(_BORDER_COLOR, 1.2)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(geom.board_rect)

    def _draw_coordinates(self, painter: QPainter, geom: BoardGeometry) -> None:
        font = QFont(self.font())
        pixel_size = max(8, min(13, int(geom.margin * 0.56)))
        font.setPixelSize(pixel_size)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        text_color = self.palette().color(self.foregroundRole())
        painter.setPen(text_color)

        sq = geom.square_size
        left = geom.board_rect.left()
        top = geom.board_rect.top()
        bottom = geom.board_rect.bottom()

        files = "hgfedcba" if self._flipped else "abcdefgh"
        ranks = "12345678" if self._flipped else "87654321"

        for idx, file_ch in enumerate(files):
            rect = QRectF(left + idx * sq, bottom + 2.0, sq, geom.margin - 2.0)
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                file_ch,
            )

        for idx, rank_ch in enumerate(ranks):
            rect = QRectF(left - geom.margin, top + idx * sq, geom.margin - 4.0, sq)
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                rank_ch,
            )
