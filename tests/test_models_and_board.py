"""Tests for core models, pure-Python isolation, and board geometry / UI smoke checks."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import chess
import pytest

from chess_study.core.annotations import BoardArrow, NodeAnnotations, SquareHighlight
from chess_study.core.models import (
    GameSession,
    StudyDocument,
    build_move_tree_entries,
    format_nag,
    format_nags,
    get_node_preview_state,
)
from chess_study.core.pgn_io import read_pgn_text


def test_core_modules_do_not_import_qt() -> None:
    code = (
        "import sys; "
        "import chess_study.config, chess_study.core.annotations, "
        "chess_study.core.pgn_io, chess_study.core.models, "
        "chess_study.core.position, chess_study.core.engine, "
        "chess_study.core.engine_discovery; "
        "assert not any(m.startswith('PySide6') for m in sys.modules), "
        "[m for m in sys.modules if m.startswith('PySide6')]"
    )
    proc = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_session_navigation_and_tree_entries() -> None:
    pgn = (
        '[White "A"]\n[Black "B"]\n\n'
        "1. e4 e5 (1... c5 2. Nf3 (2. Nc3 Nc6) 2... d6) (1... e6 2. d4) "
        "2. Nf3! Nc6 { [%csl Gf7] [%cal Bc4f7] } 3. Bb5 *\n"
    )
    doc = StudyDocument.from_pgn_result(read_pgn_text(pgn))
    session = doc.active_session

    assert session.ply() == 0
    assert session.can_go_back() is False
    assert session.can_go_forward() is True
    assert session.go_forward() is True
    assert session.last_move() == chess.Move.from_uci("e2e4")
    assert session.go_end() is True
    assert session.ply() == 5
    assert session.can_go_forward() is False
    assert session.go_start() is True
    assert session.ply() == 0

    entries = build_move_tree_entries(session.game)
    assert entries[0].is_root is True
    labels = [e.label for e in entries]
    assert "1. e4" in labels
    assert "1... c5" in labels
    assert "1... e6" in labels
    assert "2. Nc3" in labels
    assert "3. Bb5" in labels

    # Jump directly to variation node.
    c5_entry = next(e for e in entries if e.label == "1... c5")
    assert session.go_to_node(c5_entry.node) is True
    assert session.last_move() == chess.Move.from_uci("c7c5")
    assert session.go_to_node(c5_entry.node) is False

    # Dirty hooks.
    assert doc.is_dirty is False
    session.mark_dirty()
    assert doc.is_dirty is True
    doc.clear_all_dirty()
    assert doc.is_dirty is False


def test_session_rejects_foreign_node() -> None:
    s1 = GameSession(read_pgn_text("1. e4 e5 *").games[0])
    s2 = GameSession(read_pgn_text("1. d4 d5 *").games[0])
    foreign = s2.game.variations[0]
    with pytest.raises(ValueError, match="does not belong"):
        s1.go_to_node(foreign)


def test_nag_formatting() -> None:
    assert format_nag(1) == "!"
    assert format_nag(4) == "??"
    assert format_nag(18) == "+-"
    assert format_nag(99) == "$99"
    assert format_nags([14, 1]) == "!⩲"


def test_play_move_variations_promote_delete_comments_and_nags() -> None:
    session = GameSession(chess.pgn.Game())

    # Append moves at end of line.
    assert session.play_move(chess.Move.from_uci("e2e4")) == (True, True)
    assert session.play_move(chess.Move.from_uci("e7e5")) == (True, True)
    assert session.dirty is True
    session.clear_dirty()

    # Navigating an existing child must not duplicate or mark dirty.
    session.go_start()
    assert session.play_move(chess.Move.from_uci("e2e4")) == (True, False)
    assert session.dirty is False

    # Playing a different move branches into a new sideline variation.
    assert session.play_move(chess.Move.from_uci("c7c5")) == (True, True)
    assert session.dirty is True
    assert len(session.game.variations[0].variations) == 2

    # Add a third sideline so we can test step-up promote vs promote-to-mainline.
    session.go_backward()
    assert session.play_move(chess.Move.from_uci("e7e6")) == (True, True)
    assert session.play_move(chess.Move.from_uci("d2d4")) == (True, True)

    # Promoting from inside 1... e6 2. d4 promotes the enclosing 1... e6 branch up one slot.
    assert session.promote_variation(to_mainline=False) is True
    e4_node = session.game.variations[0]
    assert [v.move.uci() for v in e4_node.variations] == ["e7e5", "e7e6", "c7c5"]

    # Promoting directly to mainline puts 1... e6 first.
    assert session.promote_variation(to_mainline=True) is True
    assert [v.move.uci() for v in e4_node.variations] == ["e7e6", "e7e5", "c7c5"]

    # Illegal move raises ValueError.
    with pytest.raises(ValueError, match="Illegal move"):
        session.play_move(chess.Move.from_uci("e2e5"))

    # Comment editing preserves [%cal]/[%csl] and unrelated directives.
    ann = NodeAnnotations(
        arrows=(BoardArrow(chess.D4, chess.E5, "R"),),
        highlights=(SquareHighlight(chess.E6, "G"),),
    )
    assert session.set_annotations(ann) is True
    assert session.set_comment_text("[%eval 0.4] Solid French.") is True
    assert session.comment_text() == "[%eval 0.4] Solid French."
    assert session.annotations() == ann
    assert "[%eval 0.4]" in session.raw_comment()
    assert "[%csl Ge6]" in session.raw_comment()
    assert "[%cal Rd4e5]" in session.raw_comment()

    # NAGs: move-quality mutually exclusive, eval group mutually exclusive, toggle off works.
    assert session.toggle_nag(chess.pgn.NAG_GOOD_MOVE) is True
    assert session.toggle_nag(chess.pgn.NAG_BLUNDER) is True
    assert chess.pgn.NAG_GOOD_MOVE not in session.current_nags()
    assert chess.pgn.NAG_BLUNDER in session.current_nags()
    assert session.toggle_nag(chess.pgn.NAG_WHITE_DECISIVE_ADVANTAGE) is True
    assert session.current_nags() == {
        chess.pgn.NAG_BLUNDER,
        chess.pgn.NAG_WHITE_DECISIVE_ADVANTAGE,
    }
    assert session.toggle_nag(chess.pgn.NAG_BLUNDER) is True
    assert session.current_nags() == {chess.pgn.NAG_WHITE_DECISIVE_ADVANTAGE}

    # Deleting an enclosing ancestor resets current_node safely to parent (1. e4).
    e6_node = e4_node.variations[0]
    assert session.delete_variation(e6_node) is True
    assert session.current_node is e4_node
    assert [v.move.uci() for v in e4_node.variations] == ["e7e5", "c7c5"]

    # Root cannot be deleted or assigned NAGs.
    session.go_start()
    assert session.delete_variation() is False
    assert session.toggle_nag(chess.pgn.NAG_GOOD_MOVE) is False


def test_insert_pv_prefix_walks_existing_and_tracks_dirty() -> None:
    session = GameSession(chess.pgn.Game())
    # Pre-seed mainline: 1. e4 e5 2. Nf3 Nc6.
    for uci in ("e2e4", "e7e5", "g1f3", "b8c6"):
        session.play_move(chess.Move.from_uci(uci))
    session.go_start()
    session.clear_dirty()

    pv = [
        chess.Move.from_uci("e2e4"),
        chess.Move.from_uci("e7e5"),
        chess.Move.from_uci("f1c4"),
        chess.Move.from_uci("f8c5"),
    ]

    # Clicking index 1 (1... e5) walks existing moves without dirtying or duplicating.
    assert session.insert_pv_prefix(pv, 1) == (True, False)
    assert session.last_move() == chess.Move.from_uci("e7e5")
    assert session.dirty is False
    assert len(session.game.variations) == 1
    assert len(session.game.variations[0].variations) == 1

    # Clicking the already-current move index 1 does nothing and stays clean.
    session.go_start()
    session.insert_pv_prefix(pv, 0)
    assert session.dirty is False
    # Clicking index 2 (2. Bc4) from 1. e4 walks 1... e5, then branches ONLY 2. Bc4 (not 2... Bc5).
    pv_from_e4 = pv[1:]
    assert session.insert_pv_prefix(pv_from_e4, 1) == (True, True)
    assert session.dirty is True
    assert session.last_move() == chess.Move.from_uci("f1c4")
    e5_node = session.game.variations[0].variations[0]
    assert [v.move.uci() for v in e5_node.variations] == ["g1f3", "f1c4"]
    assert session.current_node.variations == []

    # Out-of-range index is ignored safely.
    assert session.insert_pv_prefix(pv_from_e4, -1) == (False, False)
    assert session.insert_pv_prefix(pv_from_e4, 99) == (False, False)

    # Repeating the exact same prefix reuses the branch without duplicating or dirtying.
    session.go_start()
    session.go_forward()  # 1. e4
    session.clear_dirty()
    assert session.insert_pv_prefix(pv_from_e4, 1) == (True, False)
    assert session.dirty is False
    assert [v.move.uci() for v in e5_node.variations] == ["g1f3", "f1c4"]

    # Clicking index 2 (2... Bc5) from 1. e4 appends onto the existing 2. Bc4 branch.
    session.go_backward()  # back to 1... e5
    session.go_backward()  # back to 1. e4
    assert session.insert_pv_prefix(pv_from_e4, 2) == (True, True)
    assert session.last_move() == chess.Move.from_uci("f8c5")
    assert [v.move.uci() for v in e5_node.variations] == ["g1f3", "f1c4"]


def test_get_node_preview_state_does_not_mutate_session() -> None:
    session = GameSession(chess.pgn.Game())
    session.play_move(chess.Move.from_uci("e2e4"))
    session.play_move(chess.Move.from_uci("c7c5"))
    c5_node = session.current_node
    session.go_start()
    session.clear_dirty()

    root_preview = get_node_preview_state(session.game)
    assert root_preview.is_root is True
    assert root_preview.last_move is None
    assert root_preview.label == "Start"

    c5_preview = get_node_preview_state(c5_node)
    assert c5_preview.is_root is False
    assert c5_preview.last_move == chess.Move.from_uci("c7c5")
    assert c5_preview.last_move.from_square == chess.C7
    assert c5_preview.last_move.to_square == chess.C5
    assert c5_preview.label == "1... c5"
    assert c5_preview.board.piece_at(chess.C5) == chess.Piece(chess.PAWN, chess.BLACK)
    # Active session remains untouched at root and clean.
    assert session.current_node is session.game
    assert session.dirty is False


def test_study_document_add_and_reset() -> None:
    doc = StudyDocument()
    assert doc.is_dirty is False
    doc.add_new_game(headers={"White": "Player A"})
    assert len(doc.games) == 2
    assert doc.active_index == 1
    assert doc.is_dirty is True
    doc.reset()
    assert len(doc.games) == 1
    assert doc.active_index == 0
    assert doc.is_dirty is False


def test_board_geometry_and_offscreen_render(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication

    from chess_study.core.annotations import BoardArrow, NodeAnnotations, SquareHighlight
    from chess_study.ui.board_widget import (
        COORD_MARGIN,
        BoardWidget,
        compute_board_geometry,
        grid_to_square,
        square_to_grid,
    )
    from chess_study.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Aspect-lock invariant across narrow, wide, and tiny viewports.
    for w, h in ((800, 400), (300, 700), (200, 200), (40, 40)):
        geom = compute_board_geometry(w, h)
        assert geom.board_rect.width() == pytest.approx(geom.board_rect.height())
        if geom.is_valid:
            assert geom.board_rect.left() >= COORD_MARGIN - 1e-6
            assert geom.board_rect.top() >= COORD_MARGIN - 1e-6
            assert geom.board_rect.right() <= w - COORD_MARGIN + 1e-6
            assert geom.board_rect.bottom() <= h - COORD_MARGIN + 1e-6

    # Round-trip square mapping in normal and flipped orientations.
    for flipped in (False, True):
        for sq in chess.SQUARES:
            col, row = square_to_grid(sq, flipped=flipped)
            assert grid_to_square(col, row, flipped=flipped) == sq

    board_widget = BoardWidget()
    board_widget.resize(420, 320)
    board_widget.set_state(
        chess.Board("rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"),
        last_move=chess.Move.from_uci("d8h4"),
        checked_king=chess.E1,
        annotations=NodeAnnotations(
            arrows=(BoardArrow(chess.H4, chess.E1, "R"),),
            highlights=(SquareHighlight(chess.E1, "Y"),),
        ),
    )
    assert len(board_widget._renderers) == 12
    assert all(r.isValid() for r in board_widget._renderers.values())
    pix = QPixmap(board_widget.size())
    board_widget.render(pix)
    assert not pix.isNull()

    # Hit testing matches square center.
    rect_e1 = board_widget.square_rect(chess.E1)
    assert board_widget.square_at(QPointF(rect_e1.center())) == chess.E1

    # Smoke-test MainWindow with a variation-heavy game.
    window = MainWindow(config_path=tmp_path / "settings.json")
    window.resize(960, 640)
    window.show()
    app.processEvents()
    window.close()


def test_board_engine_overlay_arrows_are_transient() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication

    from chess_study.core.annotations import BoardArrow, NodeAnnotations, SquareHighlight
    from chess_study.ui.board_widget import BoardWidget

    app = QApplication.instance() or QApplication([])
    assert app is not None

    board_widget = BoardWidget()
    board_widget.resize(400, 400)
    user_ann = NodeAnnotations(
        arrows=(BoardArrow(chess.D2, chess.D4, "Y"),),
        highlights=(SquareHighlight(chess.C3, "B"),),
    )
    board_widget.set_state(chess.Board(), annotations=user_ann)
    board_widget.set_best_move_arrow(chess.Move.from_uci("e2e4"))
    board_widget.set_threat_arrow(chess.Move.from_uci("e4e2"))  # opposite corridor

    # Rendering with both opposing arrows + user annotation succeeds cleanly.
    pix = QPixmap(board_widget.size())
    board_widget.render(pix)
    assert not pix.isNull()
    # User annotations remain untouched by engine overlay updates.
    assert board_widget._annotations == user_ann
    board_widget.clear_engine_arrows()
    assert board_widget._best_move_arrow is None
    assert board_widget._threat_arrow is None
    assert board_widget._annotations == user_ann


def test_move_tree_hover_preview_lifecycle_and_shared_cache() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPoint, QRect, QSize, Qt, QUrl
    from PySide6.QtWidgets import QApplication

    from chess_study.ui.board_preview import compute_popup_position
    from chess_study.ui.board_widget import get_piece_renderers
    from chess_study.ui.move_tree import MoveTreeWidget

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Popup respects avoid_rect without overlapping it.
    screen = QRect(0, 0, 1280, 720)
    avoid = QRect(900, 100, 260, 220)
    pos = compute_popup_position(
        QPoint(900, 180),
        QSize(224, 248),
        screen,
        offset=14,
        avoid_rect=avoid,
    )
    assert pos.x() + 224 <= avoid.left()

    game = read_pgn_text("1. e4 e5 (1... c5 2. Nf3) 2. Nf3 Nc6 *").games[0]
    widget = MoveTreeWidget()
    widget.set_game_state(game, game, "", frozenset(), rebuild_tree=True)
    widget.set_board_flipped(True)

    # Reuses shared SVG cache and non-activating tooltip flags.
    assert widget._preview._renderers is get_piece_renderers()
    flags = widget._preview.windowFlags()
    assert bool(flags & Qt.WindowType.ToolTip)
    assert bool(flags & Qt.WindowType.FramelessWindowHint)
    assert bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
    assert widget._preview.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert widget._preview.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    selected: list[object] = []
    widget.node_selected.connect(selected.append)

    # Hovering root hides preview.
    widget._on_anchor_highlighted(QUrl("node:0"))
    assert widget._preview.isVisible() is False

    # Hovering move node shows preview with matching orientation without selecting node.
    widget._on_anchor_highlighted(QUrl("node:1"))  # 1. e4
    assert widget._preview.isVisible() is True
    assert widget._preview._flipped is True
    assert widget._preview._last_move == chess.Move.from_uci("e2e4")
    assert selected == []
    assert widget._active_node is game

    # Empty URL (mouse left link) hides preview immediately.
    widget._on_anchor_highlighted(QUrl(""))
    assert widget._preview.isVisible() is False

    # Clicking hides preview and emits node_selected.
    widget._on_anchor_highlighted(QUrl("node:2"))
    assert widget._preview.isVisible() is True
    widget._on_anchor_clicked(QUrl("node:2"))
    assert widget._preview.isVisible() is False
    assert len(selected) == 1

    # Game change hides preview immediately.
    widget._on_anchor_highlighted(QUrl("node:1"))
    assert widget._preview.isVisible() is True
    other_game = read_pgn_text("1. d4 d5 *").games[0]
    widget.set_game_state(other_game, other_game, "", frozenset(), rebuild_tree=False)
    assert widget._preview.isVisible() is False


def test_board_click_drag_and_right_click_annotations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent
    from PySide6.QtWidgets import QApplication, QMessageBox

    from chess_study.ui.board_widget import BoardWidget, annotation_color_for_modifiers
    from chess_study.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    assert annotation_color_for_modifiers(Qt.KeyboardModifier.NoModifier) == "G"
    assert annotation_color_for_modifiers(Qt.KeyboardModifier.ShiftModifier) == "R"
    assert annotation_color_for_modifiers(Qt.KeyboardModifier.ControlModifier) == "B"
    assert annotation_color_for_modifiers(Qt.KeyboardModifier.AltModifier) == "Y"

    def _mouse_event(
        ev_type: QEvent.Type,
        pos: QPointF,
        button: Qt.MouseButton,
        buttons: Qt.MouseButton,
        mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    ) -> QMouseEvent:
        return QMouseEvent(ev_type, pos, pos, button, buttons, mods)

    board_widget = BoardWidget()
    board_widget.resize(440, 440)
    moves: list[chess.Move] = []
    anns: list[NodeAnnotations] = []
    board_widget.move_requested.connect(moves.append)
    board_widget.annotations_changed.connect(anns.append)

    # Click-to-move e2 -> e4.
    e2 = board_widget.square_rect(chess.E2).center()
    e4 = board_widget.square_rect(chess.E4).center()
    board_widget.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            e2,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
    )
    board_widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            e2,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
    )
    board_widget.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            e4,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
    )
    board_widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            e4,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
    )
    assert moves == [chess.Move.from_uci("e2e4")]

    # Drag-and-drop g1 -> f3.
    g1 = board_widget.square_rect(chess.G1).center()
    f3 = board_widget.square_rect(chess.F3).center()
    board_widget.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            g1,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
    )
    board_widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            f3,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
    )
    board_widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            f3,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
    )
    assert moves[-1] == chess.Move.from_uci("g1f3")

    # Right-click highlight (Shift -> red) and right-drag arrow (Ctrl -> blue).
    board_widget.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            e4,
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
    )
    board_widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            e4,
            Qt.MouseButton.RightButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
    )
    assert anns[-1].highlights == (SquareHighlight(chess.E4, "R"),)

    board_widget.mousePressEvent(
        _mouse_event(
            QEvent.Type.MouseButtonPress,
            e2,
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    board_widget.mouseMoveEvent(
        _mouse_event(
            QEvent.Type.MouseMove,
            e4,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    board_widget.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease,
            e4,
            Qt.MouseButton.RightButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    assert anns[-1].arrows == (BoardArrow(chess.E2, chess.E4, "B"),)

    # ShortcutOverride guard protects single keys inside the comment editor.
    window = MainWindow(config_path=tmp_path / "settings.json")
    ev_f = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_F, Qt.KeyboardModifier.NoModifier)
    assert window._move_tree._shortcut_guard.eventFilter(window._move_tree._comment_edit, ev_f)
    assert ev_f.isAccepted()
    ev_ctrl_s = QKeyEvent(
        QEvent.Type.ShortcutOverride,
        Qt.Key.Key_S,
        Qt.KeyboardModifier.ControlModifier,
    )
    assert not window._move_tree._shortcut_guard.eventFilter(
        window._move_tree._comment_edit,
        ev_ctrl_s,
    )

    # Dirty close prompt cancels when user clicks Cancel and closes when clicking Discard.
    window._document.active_session.play_move(chess.Move.from_uci("e2e4"))
    assert window._document.is_dirty is True
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Cancel,
    )
    assert window.close() is False
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Discard,
    )
    assert window.close() is True
