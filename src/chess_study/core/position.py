"""Pure-Python position validation and safe threat-position builder.

Validates chess positions for the Setup Board dialog and constructs legal
turn-flipped boards for threat analysis without ever sending raw UCI null moves
(``0000``) to an engine. This module has zero Qt imports.
"""

from __future__ import annotations

from dataclasses import dataclass

import chess


@dataclass(frozen=True, slots=True)
class ThreatPositionResult:
    """Outcome of constructing a safe turn-flipped threat-analysis position.

    :param board: Validated turn-flipped board, or ``None`` if unavailable.
    :param reason: Human-readable explanation when :attr:`board` is ``None``.
    """

    board: chess.Board | None
    reason: str = ""

    @property
    def available(self) -> bool:
        """Whether a legal threat-analysis position was constructed.

        :returns: ``True`` if :attr:`board` is not ``None``.
        """
        return self.board is not None


def _describe_status(status: chess.Status) -> list[str]:
    """Translate ``chess.Status`` bitflags into user-facing validation messages."""
    messages: list[str] = []
    if status & chess.STATUS_NO_WHITE_KING:
        messages.append("Position must have a White king.")
    if status & chess.STATUS_NO_BLACK_KING:
        messages.append("Position must have a Black king.")
    if status & chess.STATUS_TOO_MANY_KINGS:
        messages.append("Position must have exactly one White king and one Black king.")
    if status & chess.STATUS_OPPOSITE_CHECK:
        messages.append("The side not to move cannot already be in check.")
    if status & chess.STATUS_PAWNS_ON_BACKRANK:
        messages.append("Pawns cannot be placed on ranks 1 or 8.")
    if status & chess.STATUS_BAD_CASTLING_RIGHTS:
        messages.append("Castling rights do not match king and rook placement.")
    if status & chess.STATUS_INVALID_EP_SQUARE:
        messages.append("En passant target square does not match pawn placement or turn.")
    if status & chess.STATUS_TOO_MANY_WHITE_PAWNS:
        messages.append("White cannot have more than 8 pawns.")
    if status & chess.STATUS_TOO_MANY_BLACK_PAWNS:
        messages.append("Black cannot have more than 8 pawns.")
    if status & chess.STATUS_TOO_MANY_WHITE_PIECES:
        messages.append("White cannot have more than 16 pieces.")
    if status & chess.STATUS_TOO_MANY_BLACK_PIECES:
        messages.append("Black cannot have more than 16 pieces.")
    if status & chess.STATUS_IMPOSSIBLE_CHECK:
        messages.append("The current check state is impossible.")
    if not messages and status != chess.STATUS_VALID:
        messages.append("Position is illegal.")
    return messages


def validate_position(board: chess.Board) -> list[str]:
    """Validate a chess position and return specific human-readable error strings.

    Checks king counts, back-rank pawns, opposite-side check, castling rights
    against king/rook placement, en passant target legality, and any remaining
    ``python-chess`` validity flags.

    :param board: Position to validate.
    :returns: List of error messages; empty when the position is legal.
    """
    errors: list[str] = []

    white_kings = len(board.pieces(chess.KING, chess.WHITE))
    black_kings = len(board.pieces(chess.KING, chess.BLACK))
    if white_kings != 1:
        errors.append(f"Expected exactly 1 White king, found {white_kings}.")
    if black_kings != 1:
        errors.append(f"Expected exactly 1 Black king, found {black_kings}.")

    backrank_pawns = board.pawns & (chess.BB_RANK_1 | chess.BB_RANK_8)
    if backrank_pawns:
        squares = ", ".join(chess.square_name(sq) for sq in chess.SquareSet(backrank_pawns))
        errors.append(f"Pawns cannot occupy ranks 1 or 8 ({squares}).")

    if white_kings == 1 and black_kings == 1 and board.was_into_check():
        non_mover = "Black" if board.turn == chess.WHITE else "White"
        errors.append(f"The side not to move ({non_mover}) cannot be left in check.")

    castling_checks: tuple[tuple[int, chess.Color, chess.Square, chess.Square, str], ...] = (
        (chess.BB_H1, chess.WHITE, chess.E1, chess.H1, "White kingside (K)"),
        (chess.BB_A1, chess.WHITE, chess.E1, chess.A1, "White queenside (Q)"),
        (chess.BB_H8, chess.BLACK, chess.E8, chess.H8, "Black kingside (k)"),
        (chess.BB_A8, chess.BLACK, chess.E8, chess.A8, "Black queenside (q)"),
    )
    for rook_bb, color, king_sq, rook_sq, label in castling_checks:
        if board.castling_rights & rook_bb:
            king = board.piece_at(king_sq)
            rook = board.piece_at(rook_sq)
            if (
                king is None
                or king.piece_type != chess.KING
                or king.color != color
                or rook is None
                or rook.piece_type != chess.ROOK
                or rook.color != color
            ):
                errors.append(
                    f"Castling right {label} requires king on {chess.square_name(king_sq)} "
                    f"and rook on {chess.square_name(rook_sq)}."
                )

    if board.ep_square is not None:
        ep_rank = chess.square_rank(board.ep_square)
        ep_file = chess.square_file(board.ep_square)
        expected_rank = 5 if board.turn == chess.WHITE else 2
        if ep_rank != expected_rank:
            side = "White" if board.turn == chess.WHITE else "Black"
            rank_num = expected_rank + 1
            errors.append(
                f"En passant square {chess.square_name(board.ep_square)} must be on "
                f"rank {rank_num} when {side} is to move."
            )
        else:
            origin_rank = 6 if board.turn == chess.WHITE else 1
            pushed_rank = 4 if board.turn == chess.WHITE else 3
            origin_sq = chess.square(ep_file, origin_rank)
            pushed_sq = chess.square(ep_file, pushed_rank)
            mover_pawn = board.piece_at(pushed_sq)
            if (
                board.piece_at(board.ep_square) is not None
                or board.piece_at(origin_sq) is not None
                or mover_pawn is None
                or mover_pawn.piece_type != chess.PAWN
                or mover_pawn.color == board.turn
            ):
                errors.append(
                    f"En passant square {chess.square_name(board.ep_square)} does not match "
                    "a double pawn advance."
                )

    status = board.status()
    if status != chess.STATUS_VALID and not errors:
        errors.extend(_describe_status(status))
    elif status & (
        chess.STATUS_TOO_MANY_WHITE_PAWNS
        | chess.STATUS_TOO_MANY_BLACK_PAWNS
        | chess.STATUS_TOO_MANY_WHITE_PIECES
        | chess.STATUS_TOO_MANY_BLACK_PIECES
        | chess.STATUS_IMPOSSIBLE_CHECK
    ):
        for msg in _describe_status(
            status
            & (
                chess.STATUS_TOO_MANY_WHITE_PAWNS
                | chess.STATUS_TOO_MANY_BLACK_PAWNS
                | chess.STATUS_TOO_MANY_WHITE_PIECES
                | chess.STATUS_TOO_MANY_BLACK_PIECES
                | chess.STATUS_IMPOSSIBLE_CHECK
            )
        ):
            if msg not in errors:
                errors.append(msg)

    return errors


def build_threat_position(board: chess.Board) -> ThreatPositionResult:
    """Build a legal turn-flipped board for threat analysis without UCI null moves.

    Refuses positions that are already invalid or where the side to move is in
    check. Otherwise clones *board*, flips ``turn``, clears ``ep_square``,
    advances move clocks, and re-validates legality.

    :param board: Current position to inspect for opponent threats.
    :returns: :class:`ThreatPositionResult` containing the flipped board or reason.
    """
    source_errors = validate_position(board)
    if source_errors:
        return ThreatPositionResult(
            board=None,
            reason=f"Threat analysis unavailable: {source_errors[0]}",
        )

    candidate = board.copy(stack=False)
    if candidate.is_check():
        return ThreatPositionResult(
            board=None,
            reason="Threat analysis is unavailable while the side to move is in check.",
        )

    original_turn = candidate.turn
    candidate.turn = not original_turn
    candidate.ep_square = None
    candidate.halfmove_clock += 1
    if original_turn == chess.BLACK:
        candidate.fullmove_number += 1

    if not candidate.is_valid() or candidate.was_into_check():
        status_msgs = _describe_status(candidate.status())
        detail = status_msgs[0] if status_msgs else "flipped position is illegal."
        return ThreatPositionResult(
            board=None,
            reason=f"Threat analysis unavailable: {detail}",
        )

    return ThreatPositionResult(board=candidate)
