"""Unit and offscreen Qt tests for variation selection helpers and VariationChooserPopup."""

from __future__ import annotations

import os
from pathlib import Path

import chess
import chess.pgn

from chess_study.core.models import list_variation_options, resolve_variation_choice
from chess_study.core.pgn_io import read_pgn_text


def test_resolve_variation_choice_all_cases() -> None:
    pgn = (
        "1. e4 e5! { [%csl Ge5] Solid classical reply with a very long commentary "
        "that should be cleanly truncated into a short single-line preview snippet. } "
        "(1... c5 { Sicilian }) (1... e6) 2. Nf3 *"
    )
    game = read_pgn_text(pgn).games[0]
    e4_node = game.variations[0]
    assert len(e4_node.variations) == 3

    # Valid 1-based selections.
    assert resolve_variation_choice(e4_node, 1) is e4_node.variations[0]
    assert resolve_variation_choice(e4_node, 2) is e4_node.variations[1]
    assert resolve_variation_choice(e4_node, 3) is e4_node.variations[2]

    # Out-of-range and None default cleanly to main variation (index 0).
    assert resolve_variation_choice(e4_node, None) is e4_node.variations[0]
    assert resolve_variation_choice(e4_node, 0) is e4_node.variations[0]
    assert resolve_variation_choice(e4_node, -2) is e4_node.variations[0]
    assert resolve_variation_choice(e4_node, 4) is e4_node.variations[0]
    assert resolve_variation_choice(e4_node, 9) is e4_node.variations[0]

    # Single-variation node.
    assert resolve_variation_choice(game, None) is e4_node
    assert resolve_variation_choice(game, 1) is e4_node
    assert resolve_variation_choice(game, 5) is e4_node

    # Leaf / empty node.
    leaf = e4_node.variations[0].variations[0]
    assert leaf.variations == []
    assert resolve_variation_choice(leaf, None) is None
    assert resolve_variation_choice(leaf, 1) is None

    # Option metadata formatting.
    options = list_variation_options(e4_node, max_comment_chars=36)
    assert len(options) == 3
    assert options[0].choice_number == 1
    assert options[0].is_main is True
    assert options[0].move_label == "1... e5"
    assert options[0].nags_text == "!"
    assert "[%csl" not in options[0].comment_snippet
    assert options[0].comment_snippet.endswith("...")
    assert len(options[0].comment_snippet) <= 36

    assert options[1].choice_number == 2
    assert options[1].is_main is False
    assert options[1].move_label == "1... c5"
    assert options[1].comment_snippet == "Sicilian"


def test_variation_chooser_popup_hover_scroll_and_selection() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication

    from chess_study.ui.board_widget import get_piece_renderers
    from chess_study.ui.variation_chooser import VariationChooserPopup, format_variation_row_text

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Build a node with 15 variations to test height cap + scrolling.
    game = chess.pgn.Game()
    board = game.board()
    for move in list(board.legal_moves)[:15]:
        game.add_variation(move)

    opts = list_variation_options(game)
    assert "(Main)" in format_variation_row_text(opts[0])
    assert "(Main)" not in format_variation_row_text(opts[1])

    chooser = VariationChooserPopup()
    assert chooser._preview._renderers is get_piece_renderers()
    shown = chooser.show_for_node(game, anchor_rect=QRect(800, 80, 360, 400), flipped=True)
    assert shown is True
    assert chooser.isVisible() is True
    assert chooser.selected_index == 0
    assert chooser._list.count() == 15
    assert chooser._list.height() <= 260

    # Hovering row 3 previews that move without overwriting keyboard selection (still 0).
    idx3 = chooser._list.model().index(3, 0)
    chooser._on_row_hovered(idx3)
    assert chooser.selected_index == 0
    assert chooser._preview.isVisible() is True
    assert chooser._preview._flipped is True
    assert chooser._preview._last_move == opts[3].node.move
    # Preview stays outside chooser horizontal bounds when screen allows.
    assert chooser._preview.geometry().intersects(chooser.frameGeometry()) is False

    # Keyboard Up/Down updates selection and preview.
    chooser.move_selection(1)
    assert chooser.selected_index == 1
    assert chooser._preview._last_move == opts[1].node.move
    chooser.move_selection(-1)
    assert chooser.selected_index == 0

    # Clicking row 2 emits chosen node.
    emitted: list[object] = []
    chooser.variation_chosen.connect(emitted.append)
    item2 = chooser._list.item(2)
    assert item2 is not None
    chooser._on_item_clicked(item2)
    assert emitted == [opts[2].node]

    chooser.hide_chooser()
    assert chooser.isVisible() is False
    assert chooser._preview.isVisible() is False


def test_main_window_variation_chooser_keyboard_and_focus_safety(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from chess_study.core.models import StudyDocument
    from chess_study.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Branch at root (3 first moves) AND chained branch after 1. e4 (2 replies).
    pgn = "1. e4 (1. d4 d5) (1. c4 e5) 1... e5 (1... c5 2. Nf3) 2. Nf3 *"
    parsed = read_pgn_text(pgn)
    assert parsed.warnings == ()
    window = MainWindow(config_path=tmp_path / "settings.json")
    window.show()
    app.processEvents()
    try:
        window._document = StudyDocument.from_pgn_result(parsed)
        window._refresh_all(rebuild_tree=True)

        # Pressing Right at a branching root opens chooser instead of skipping branches.
        window._on_go_next()
        assert window._variation_chooser.isVisible() is True
        assert window._document.active_session.ply() == 0
        assert window._variation_chooser.selected_index == 0

        # Pressing 4 (out of range for 3 options) defaults to main variation (1. e4),
        # and because 1. e4 also branches (2 replies), chooser refreshes smoothly!
        ev_4 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_4, Qt.KeyboardModifier.NoModifier, "4")
        assert window.eventFilter(window, ev_4) is True
        assert window._document.active_session.last_move() == chess.Move.from_uci("e2e4")
        assert window._variation_chooser.isVisible() is True
        assert window._variation_chooser.branch_node is window._document.active_session.current_node

        # Focus safety: when comment editor holds focus, eventFilter must NOT intercept keys.
        window._move_tree._comment_edit.setFocus()
        app.processEvents()
        ev_2_blocked = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_2,
            Qt.KeyboardModifier.NoModifier,
            "2",
        )
        assert window.eventFilter(window._move_tree._comment_edit, ev_2_blocked) is False
        assert window._document.active_session.last_move() == chess.Move.from_uci("e2e4")

        # Return focus to read-only move browser (QTextBrowser subclasses QTextEdit!):
        # chooser keys MUST still work.
        window._move_tree._browser.setFocus()
        app.processEvents()
        ev_numpad_2 = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_2,
            Qt.KeyboardModifier.KeypadModifier,
            "2",
        )
        assert window.eventFilter(window._move_tree._browser, ev_numpad_2) is True
        assert window._document.active_session.last_move() == chess.Move.from_uci("c7c5")
        assert window._variation_chooser.isVisible() is False

        # Left goes back to 1. e4; Right opens chooser; Escape dismisses without moving.
        window._on_go_prev()
        window._on_go_next()
        assert window._variation_chooser.isVisible() is True
        ev_esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        assert window.eventFilter(window, ev_esc) is True
        assert window._variation_chooser.isVisible() is False
        assert window._document.active_session.last_move() == chess.Move.from_uci("e2e4")

        # Right opens chooser, then Right enters default main variation (1... e5).
        window._on_go_next()
        assert window._variation_chooser.isVisible() is True
        ev_right = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
        assert window.eventFilter(window, ev_right) is True
        assert window._document.active_session.last_move() == chess.Move.from_uci("e7e5")
        assert window._variation_chooser.isVisible() is False

        # Left while chooser is open on a branch dismisses chooser and steps backward.
        window._on_go_prev()  # 1. e4
        window._on_go_next()  # chooser opens
        assert window._variation_chooser.isVisible() is True
        ev_left = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
        assert window.eventFilter(window, ev_left) is True
        assert window._variation_chooser.isVisible() is False
        assert window._document.active_session.ply() == 0
    finally:
        window.close()
