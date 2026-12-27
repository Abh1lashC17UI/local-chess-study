"""Position editor dialog with 12-piece palette, FEN import/export, and inline validation."""

from __future__ import annotations

import chess
from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chess_study.core.position import validate_position
from chess_study.ui.board_widget import (
    COORD_MARGIN,
    MIN_COORD_SQUARE_SIZE,
    compute_board_geometry,
    draw_board_position,
    get_piece_renderers,
    grid_to_square,
    render_piece_icon,
)

_PALETTE_ORDER: tuple[chess.PieceType, ...] = (
    chess.KING,
    chess.QUEEN,
    chess.ROOK,
    chess.BISHOP,
    chess.KNIGHT,
    chess.PAWN,
)


class _SetupBoardCanvas(QWidget):
    """Aspect-locked editable board canvas supporting click/drag placement and right-click erase."""

    square_edited = Signal(int, bool)  # (chess.Square, force_erase)

    def __init__(
        self,
        renderers: dict[str, QSvgRenderer],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._renderers = renderers
        self._board = chess.Board()
        self._flipped = False
        self._active_button: Qt.MouseButton | None = None
        self._last_drag_sq: chess.Square | None = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self) -> QSize:
        """Return the preferred square editor canvas size.

        :returns: Default ``QSize(420, 420)``.
        """
        return QSize(420, 420)

    def minimumSizeHint(self) -> QSize:
        """Return the minimum usable editor canvas size.

        :returns: Minimum ``QSize(240, 240)``.
        """
        return QSize(240, 240)

    def set_board(self, board: chess.Board) -> None:
        """Update the displayed position copy and trigger a repaint.

        :param board: Position to render on the canvas.
        """
        self._board = board.copy(stack=False)
        self.update()

    def set_flipped(self, flipped: bool) -> None:
        """Set whether Black is displayed at the bottom of the canvas.

        :param flipped: ``True`` for Black at bottom, ``False`` for White.
        """
        self._flipped = flipped
        self.update()

    def _geometry(self) -> tuple[QRectF, float]:
        """Compute board rectangle and square size in widget coordinates."""
        geom = compute_board_geometry(float(self.width()), float(self.height()), COORD_MARGIN)
        return geom.board_rect, geom.square_size

    def square_at(self, x: float, y: float) -> chess.Square | None:
        """Map local widget coordinates ``(x, y)`` to a chess square.

        :param x: Horizontal pixel coordinate relative to the canvas.
        :param y: Vertical pixel coordinate relative to the canvas.
        :returns: Matching ``chess.Square`` index, or ``None`` if outside the board.
        """
        board_rect, sq_size = self._geometry()
        if sq_size <= 0.0 or not board_rect.contains(x, y):
            return None
        col = int((x - board_rect.left()) // sq_size)
        row = int((y - board_rect.top()) // sq_size)
        return grid_to_square(col, row, flipped=self._flipped)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self._active_button = event.button()
            sq = self.square_at(event.position().x(), event.position().y())
            self._last_drag_sq = sq
            if sq is not None:
                self.square_edited.emit(sq, event.button() == Qt.MouseButton.RightButton)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._active_button is not None:
            sq = self.square_at(event.position().x(), event.position().y())
            if sq is not None and sq != self._last_drag_sq:
                self._last_drag_sq = sq
                self.square_edited.emit(sq, self._active_button == Qt.MouseButton.RightButton)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == self._active_button:
            self._active_button = None
            self._last_drag_sq = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        geom = compute_board_geometry(float(self.width()), float(self.height()), COORD_MARGIN)
        if not geom.is_valid:
            return
        font = QFont(self.font())
        font.setPixelSize(max(8, min(13, int(COORD_MARGIN * 0.56))))
        font.setWeight(QFont.Weight.DemiBold)
        draw_board_position(
            painter,
            self._board,
            geom,
            self._renderers,
            flipped=self._flipped,
            draw_coordinates=geom.square_size >= MIN_COORD_SQUARE_SIZE,
            coord_font=font,
            coord_color=self.palette().color(self.foregroundRole()),
        )


class SetupBoardDialog(QDialog):
    """Modal position editor with piece palette, metadata, FEN sync, and validation.

    Uses :func:`chess_study.core.position.validate_position` to block invalid
    positions inline before accepting.
    """

    def __init__(
        self,
        initial_board: chess.Board | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the setup dialog from *initial_board*.

        :param initial_board: Starting position to edit; defaults to standard chess start.
        :param parent: Optional parent Qt widget.
        """
        super().__init__(parent)
        self.setWindowTitle("Set Up Position")
        self.resize(840, 520)

        self._renderers = get_piece_renderers()
        self._board = (
            initial_board.copy(stack=False) if initial_board is not None else chess.Board()
        )
        self._syncing = False
        self._fen_syntax_error: str | None = None
        self._selected_piece: chess.Piece | None = chess.Piece(chess.PAWN, chess.WHITE)

        self._canvas = _SetupBoardCanvas(self._renderers, self)
        self._canvas.square_edited.connect(self._on_square_edited)

        # Piece palette + Erase mode.
        palette_box = QGroupBox("Pieces (Right-click board to erase)", self)
        palette_grid = QGridLayout(palette_box)
        palette_grid.setSpacing(4)
        self._palette_group = QButtonGroup(self)
        self._palette_group.setExclusive(True)
        dpr = self.devicePixelRatioF() if self.devicePixelRatioF() > 0 else 1.0

        for row, color in enumerate((chess.WHITE, chess.BLACK)):
            for col, piece_type in enumerate(_PALETTE_ORDER):
                piece = chess.Piece(piece_type, color)
                btn = QToolButton(self)
                btn.setCheckable(True)
                btn.setIcon(render_piece_icon(self._renderers[piece.symbol()], 32, dpr))
                btn.setIconSize(QSize(32, 32))
                color_name = "White" if color == chess.WHITE else "Black"
                btn.setToolTip(f"{color_name} {chess.piece_name(piece_type)}")
                btn.clicked.connect(
                    lambda _checked=False, p=piece: self._select_piece(p)
                )
                self._palette_group.addButton(btn)
                palette_grid.addWidget(btn, row, col)
                if piece == self._selected_piece:
                    btn.setChecked(True)

        self._btn_erase = QToolButton(self)
        self._btn_erase.setCheckable(True)
        self._btn_erase.setText("Erase")
        self._btn_erase.setToolTip("Click or drag squares to remove pieces")
        self._btn_erase.clicked.connect(lambda: self._select_piece(None))
        self._palette_group.addButton(self._btn_erase)
        palette_grid.addWidget(self._btn_erase, 2, 0, 1, 6)

        # Quick actions.
        quick_row = QHBoxLayout()
        btn_start = QPushButton("Starting Position", self)
        btn_clear = QPushButton("Clear Board", self)
        btn_flip = QPushButton("Flip", self)
        btn_start.clicked.connect(self._on_starting_position)
        btn_clear.clicked.connect(self._on_clear_board)
        btn_flip.clicked.connect(self._on_flip)
        quick_row.addWidget(btn_start)
        quick_row.addWidget(btn_clear)
        quick_row.addWidget(btn_flip)

        # Side to move.
        turn_box = QGroupBox("Side to Move", self)
        turn_row = QHBoxLayout(turn_box)
        self._radio_white = QRadioButton("White", self)
        self._radio_black = QRadioButton("Black", self)
        self._radio_white.toggled.connect(self._on_metadata_changed)
        turn_row.addWidget(self._radio_white)
        turn_row.addWidget(self._radio_black)

        # Castling rights.
        castle_box = QGroupBox("Castling Rights", self)
        castle_row = QHBoxLayout(castle_box)
        self._cb_wk = QCheckBox("K (White O-O)", self)
        self._cb_wq = QCheckBox("Q (White O-O-O)", self)
        self._cb_bk = QCheckBox("k (Black O-O)", self)
        self._cb_bq = QCheckBox("q (Black O-O-O)", self)
        for cb in (self._cb_wk, self._cb_wq, self._cb_bk, self._cb_bq):
            cb.toggled.connect(self._on_metadata_changed)
            castle_row.addWidget(cb)

        # En passant target square.
        ep_row = QHBoxLayout()
        ep_label = QLabel("En Passant Target:", self)
        self._ep_combo = QComboBox(self)
        self._ep_combo.currentIndexChanged.connect(self._on_metadata_changed)
        ep_row.addWidget(ep_label)
        ep_row.addWidget(self._ep_combo, 1)

        # Inline validation status.
        self._validation_label = QLabel("", self)
        self._validation_label.setWordWrap(True)

        right_layout = QVBoxLayout()
        right_layout.addWidget(palette_box)
        right_layout.addLayout(quick_row)
        right_layout.addWidget(turn_box)
        right_layout.addWidget(castle_box)
        right_layout.addLayout(ep_row)
        right_layout.addWidget(self._validation_label, 1)

        # Bidirectional FEN bar.
        fen_row = QHBoxLayout()
        fen_label = QLabel("FEN:", self)
        self._fen_edit = QLineEdit(self)
        self._fen_edit.textEdited.connect(self._on_fen_edited)
        self._btn_copy_fen = QPushButton("Copy FEN", self)
        self._btn_copy_fen.clicked.connect(self._on_copy_fen)
        fen_row.addWidget(fen_label)
        fen_row.addWidget(self._fen_edit, 1)
        fen_row.addWidget(self._btn_copy_fen)

        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self._ok_button = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._buttons.accepted.connect(self._on_accept)
        self._buttons.rejected.connect(self.reject)

        body = QHBoxLayout()
        body.addWidget(self._canvas, 3)
        body.addLayout(right_layout, 2)

        root = QVBoxLayout(self)
        root.addLayout(body, 1)
        root.addLayout(fen_row)
        root.addWidget(self._buttons)

        self._sync_controls_from_board(update_fen=True)

    def result_board(self) -> chess.Board:
        """Return a fresh copy of the validated board configuration.

        :returns: Copy of the edited ``chess.Board``.
        """
        return self._board.copy(stack=False)

    def _select_piece(self, piece: chess.Piece | None) -> None:
        self._selected_piece = piece

    def _on_flip(self) -> None:
        self._canvas.set_flipped(not self._canvas._flipped)

    def _on_starting_position(self) -> None:
        self._board = chess.Board()
        self._fen_syntax_error = None
        self._sync_controls_from_board(update_fen=True)

    def _on_clear_board(self) -> None:
        self._board = chess.Board(None)
        self._board.clear_board()
        self._board.castling_rights = 0
        self._board.ep_square = None
        self._board.turn = chess.WHITE
        self._fen_syntax_error = None
        self._sync_controls_from_board(update_fen=True)

    def _on_square_edited(self, square: int, force_erase: bool) -> None:
        if force_erase or self._selected_piece is None:
            self._board.remove_piece_at(square)
        else:
            self._board.set_piece_at(square, self._selected_piece)
        self._fen_syntax_error = None
        self._canvas.set_board(self._board)
        self._update_fen_and_validation()

    def _populate_ep_combo(self, turn: chess.Color, current_ep: chess.Square | None) -> None:
        self._ep_combo.blockSignals(True)
        try:
            self._ep_combo.clear()
            self._ep_combo.addItem("None", None)
            rank_char = "6" if turn == chess.WHITE else "3"
            added: set[chess.Square] = set()
            for file_ch in "abcdefgh":
                sq = chess.parse_square(f"{file_ch}{rank_char}")
                self._ep_combo.addItem(f"{file_ch}{rank_char}", sq)
                added.add(sq)
            if current_ep is not None and current_ep not in added:
                self._ep_combo.addItem(chess.square_name(current_ep), current_ep)
            if current_ep is None:
                self._ep_combo.setCurrentIndex(0)
            else:
                idx = self._ep_combo.findData(current_ep)
                self._ep_combo.setCurrentIndex(max(0, idx))
        finally:
            self._ep_combo.blockSignals(False)

    def _sync_controls_from_board(self, *, update_fen: bool) -> None:
        self._syncing = True
        try:
            self._canvas.set_board(self._board)
            self._radio_white.setChecked(self._board.turn == chess.WHITE)
            self._radio_black.setChecked(self._board.turn == chess.BLACK)
            self._cb_wk.setChecked(bool(self._board.castling_rights & chess.BB_H1))
            self._cb_wq.setChecked(bool(self._board.castling_rights & chess.BB_A1))
            self._cb_bk.setChecked(bool(self._board.castling_rights & chess.BB_H8))
            self._cb_bq.setChecked(bool(self._board.castling_rights & chess.BB_A8))
            self._populate_ep_combo(self._board.turn, self._board.ep_square)
            if update_fen:
                self._fen_edit.setText(self._board.fen())
        finally:
            self._syncing = False
        self._update_validation()

    def _on_metadata_changed(self) -> None:
        if self._syncing:
            return
        new_turn = chess.WHITE if self._radio_white.isChecked() else chess.BLACK
        turn_changed = new_turn != self._board.turn
        self._board.turn = new_turn

        mask = 0
        if self._cb_wk.isChecked():
            mask |= chess.BB_H1
        if self._cb_wq.isChecked():
            mask |= chess.BB_A1
        if self._cb_bk.isChecked():
            mask |= chess.BB_H8
        if self._cb_bq.isChecked():
            mask |= chess.BB_A8
        self._board.castling_rights = mask

        if turn_changed:
            # Clear EP when switching turn so dropdown aligns with the new side to move.
            self._board.ep_square = None
            self._populate_ep_combo(new_turn, None)
        else:
            ep_data = self._ep_combo.currentData()
            self._board.ep_square = ep_data if isinstance(ep_data, int) else None

        self._fen_syntax_error = None
        self._update_fen_and_validation()

    def _on_fen_edited(self, text: str) -> None:
        if self._syncing:
            return
        cleaned = text.strip()
        if not cleaned:
            self._fen_syntax_error = "FEN string cannot be empty."
            self._update_validation()
            return
        try:
            parsed = chess.Board(cleaned)
        except ValueError as exc:
            self._fen_syntax_error = f"Invalid FEN syntax: {exc}"
            self._update_validation()
            return

        self._fen_syntax_error = None
        self._board = parsed
        self._sync_controls_from_board(update_fen=False)

    def _on_copy_fen(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._board.fen())

    def _update_fen_and_validation(self) -> None:
        self._syncing = True
        try:
            self._fen_edit.setText(self._board.fen())
        finally:
            self._syncing = False
        self._update_validation()

    def _update_validation(self) -> None:
        if self._fen_syntax_error is not None:
            errors = [self._fen_syntax_error]
        else:
            errors = validate_position(self._board)

        if not errors:
            self._validation_label.setText("Position is valid.")
            self._validation_label.setStyleSheet(
                "background-color: #dcfce7; color: #166534; font-weight: 600; "
                "padding: 6px; border: 1px solid #22c55e; border-radius: 4px;"
            )
            if self._ok_button is not None:
                self._ok_button.setEnabled(True)
        else:
            bullet_text = "\n".join(f"• {err}" for err in errors)
            self._validation_label.setText(bullet_text)
            self._validation_label.setStyleSheet(
                "background-color: #fee2e2; color: #991b1b; font-weight: 600; "
                "padding: 6px; border: 1px solid #ef4444; border-radius: 4px;"
            )
            if self._ok_button is not None:
                self._ok_button.setEnabled(False)

    def _on_accept(self) -> None:
        if self._fen_syntax_error is not None or validate_position(self._board):
            self._update_validation()
            return
        self.accept()
