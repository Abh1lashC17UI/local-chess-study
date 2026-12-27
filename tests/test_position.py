"""Unit tests for position validation and safe turn-flipped threat-position building."""

from __future__ import annotations

import chess

from chess_study.core.position import build_threat_position, validate_position


def test_validate_starting_and_valid_middlegame() -> None:
    assert validate_position(chess.Board()) == []
    board = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3")
    assert validate_position(board) == []


def test_validate_king_counts_and_backrank_pawns() -> None:
    no_white_king = chess.Board(None)
    no_white_king.set_piece_at(chess.E8, chess.Piece(chess.KING, chess.BLACK))
    errs = validate_position(no_white_king)
    assert any("White king" in e for e in errs)

    two_black_kings = chess.Board("4k2k/8/8/8/8/8/8/4K3 w - - 0 1")
    errs = validate_position(two_black_kings)
    assert any("Black king" in e for e in errs)

    backrank_pawn = chess.Board("4k2P/8/8/8/8/8/p7/4K3 w - - 0 1")
    errs = validate_position(backrank_pawn)
    assert any("ranks 1 or 8" in e for e in errs)


def test_validate_opposite_check_castling_and_ep() -> None:
    # Black to move, White king on e1 is attacked by Black rook on e8.
    opp_check = chess.Board("4r2k/8/8/8/8/8/8/4K3 b - - 0 1")
    errs = validate_position(opp_check)
    assert any("not to move" in e for e in errs)

    # White claims K castling right without rook on h1.
    bad_castle = chess.Board("r3k2r/8/8/8/8/8/8/R3K3 w KQq - 0 1")
    errs = validate_position(bad_castle)
    assert any("White kingside (K)" in e for e in errs)

    # En passant square on wrong rank for White to move.
    bad_ep = chess.Board("4k3/8/8/8/4P3/8/8/4K3 w - e3 0 1")
    errs = validate_position(bad_ep)
    assert any("rank 6" in e for e in errs)

    # Valid en passant square after 1. e4 e5 2. d4 d5... Wait: after 1. e4:
    valid_ep = chess.Board()
    valid_ep.push_san("e4")
    assert valid_ep.ep_square == chess.E3
    assert validate_position(valid_ep) == []


def test_threat_position_flips_turn_and_clears_ep() -> None:
    board = chess.Board()
    board.push_san("e4")
    assert board.turn == chess.BLACK
    assert board.ep_square == chess.E3
    assert board.fullmove_number == 1

    threat = build_threat_position(board)
    assert threat.available is True
    assert threat.board is not None
    assert threat.board.turn == chess.WHITE
    assert threat.board.ep_square is None
    assert threat.board.fullmove_number == 2
    assert threat.board.is_valid()
    assert threat.board.fen().split(" ")[0] == board.fen().split(" ")[0]


def test_threat_position_unavailable_when_in_check() -> None:
    # White king on e1 is in check from Black rook on e8.
    board = chess.Board("4r2k/8/8/8/8/8/8/4K3 w - - 0 1")
    assert board.is_check()
    threat = build_threat_position(board)
    assert threat.available is False
    assert threat.board is None
    assert "check" in threat.reason.lower()


def test_threat_position_unavailable_for_invalid_board() -> None:
    board = chess.Board("4k3/8/8/8/8/8/8/8 w - - 0 1")
    threat = build_threat_position(board)
    assert threat.available is False
    assert threat.board is None
    assert "king" in threat.reason.lower()
