"""Offscreen Qt tests for SetupBoardDialog validation, FEN sync, and shortcuts."""

from __future__ import annotations

import os
from pathlib import Path

import chess


def test_setup_board_dialog_validation_fen_and_editing() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from chess_study.ui.setup_dialog import SetupBoardDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    dlg = SetupBoardDialog(chess.Board())
    assert dlg._ok_button is not None
    assert dlg._ok_button.isEnabled() is True
    assert "valid" in dlg._validation_label.text().lower()

    # Clear board -> missing both kings blocks OK with specific inline messages.
    dlg._on_clear_board()
    assert dlg._ok_button.isEnabled() is False
    msg = dlg._validation_label.text()
    assert "White king" in msg
    assert "Black king" in msg

    # Place valid White/Black kings and a White pawn on rank 8 via edit hooks.
    dlg._select_piece(chess.Piece(chess.KING, chess.WHITE))
    dlg._on_square_edited(chess.E1, False)
    dlg._select_piece(chess.Piece(chess.KING, chess.BLACK))
    dlg._on_square_edited(chess.E8, False)
    assert dlg._ok_button.isEnabled() is True

    dlg._select_piece(chess.Piece(chess.PAWN, chess.WHITE))
    dlg._on_square_edited(chess.A8, False)
    assert dlg._ok_button.isEnabled() is False
    assert "ranks 1 or 8" in dlg._validation_label.text()

    # Right-click erase fixes it immediately.
    dlg._on_square_edited(chess.A8, True)
    assert dlg._ok_button.isEnabled() is True

    # Invalid FEN syntax disables OK inline.
    dlg._on_fen_edited("not-a-valid-fen")
    assert dlg._ok_button.isEnabled() is False
    assert "syntax" in dlg._validation_label.text().lower()

    # Opposite king left in check disables OK.
    dlg._on_fen_edited("4r2k/8/8/8/8/8/8/4K3 b - - 0 1")
    assert dlg._ok_button.isEnabled() is False
    assert "not to move" in dlg._validation_label.text().lower()

    # Valid custom FEN syncs board, metadata, and enables Copy FEN + OK.
    custom_fen = "r3k2r/8/8/8/4P3/8/8/R3K2R b KQq e3 0 1"
    dlg._on_fen_edited(custom_fen)
    assert dlg._ok_button.isEnabled() is True
    assert dlg._radio_black.isChecked() is True
    assert dlg._cb_wk.isChecked() is True
    assert dlg._cb_wq.isChecked() is True
    assert dlg._cb_bk.isChecked() is False
    assert dlg._cb_bq.isChecked() is True
    assert dlg._ep_combo.currentData() == chess.E3

    dlg._on_copy_fen()
    clipboard = QApplication.clipboard()
    assert clipboard is not None
    assert clipboard.text() == dlg.result_board().fen()


def test_main_window_shortcuts_registered(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from chess_study.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    window = MainWindow(config_path=tmp_path / "settings.json")
    try:
        assert window._act_open.shortcut().toString() == "Ctrl+O"
        assert window._act_save.shortcut().toString() == "Ctrl+S"
        assert window._act_setup_board.shortcut().toString() == "Ctrl+E"
        assert window._act_flip.shortcut().toString() == "F"
        assert window._act_prev.shortcut().toString() == "Left"
        assert window._act_next.shortcut().toString() == "Right"
        assert window._act_start.shortcut().toString() == "Home"
        assert window._act_end.shortcut().toString() == "End"
        assert window._act_toggle_engine.shortcut().toString() == "Space"
        assert window._act_toggle_threat.shortcut().toString() == "T"
    finally:
        window._engine_panel.shutdown()
        window.close()
