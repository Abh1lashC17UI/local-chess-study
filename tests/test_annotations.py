"""Unit tests for PGN [%cal] / [%csl] annotation parsing and serialization."""

from __future__ import annotations

import chess
import pytest

from chess_study.core.annotations import (
    BoardArrow,
    NodeAnnotations,
    SquareHighlight,
    apply_annotations,
    extract_annotations,
    parse_annotations,
    serialize_annotations,
    strip_annotations,
    toggle_arrow,
    toggle_highlight,
)


def test_parse_empty_and_plain_comment() -> None:
    assert parse_annotations("") == NodeAnnotations()
    assert parse_annotations("Strong central break.") == NodeAnnotations()


def test_parse_arrows_and_highlights_all_colors() -> None:
    comment = (
        "[%eval 0.45] Strong move [%csl Ge4,Rd5,Yb1,Ba8] "
        "controls the center [%cal Ge2e4,Re7e5,Yd2d4,Bb1c3] [%clk 0:05:00]"
    )
    parsed, warnings = extract_annotations(comment)
    assert warnings == ()
    assert parsed.highlights == (
        SquareHighlight(chess.E4, "G"),
        SquareHighlight(chess.D5, "R"),
        SquareHighlight(chess.B1, "Y"),
        SquareHighlight(chess.A8, "B"),
    )
    assert parsed.arrows == (
        BoardArrow(chess.E2, chess.E4, "G"),
        BoardArrow(chess.E7, chess.E5, "R"),
        BoardArrow(chess.D2, chess.D4, "Y"),
        BoardArrow(chess.B1, chess.C3, "B"),
    )


def test_default_green_when_color_prefix_omitted() -> None:
    # Lowercase 'b2' must not be confused with blue color prefix 'B'.
    parsed = parse_annotations("[%csl b2,e4] [%cal e2e4]")
    assert parsed.highlights == (
        SquareHighlight(chess.B2, "G"),
        SquareHighlight(chess.E4, "G"),
    )
    assert parsed.arrows == (BoardArrow(chess.E2, chess.E4, "G"),)


def test_malformed_tokens_ignored_safely() -> None:
    comment = (
        "Note [%cal ] [%csl Zz9,e9,bad,Ge4,Ge4e5] "
        "[%cal Re2e4,invalid,Qe1e2,Ga1a1] [%calendar 2026] keep me"
    )
    parsed, warnings = extract_annotations(comment)
    assert parsed.highlights == (
        SquareHighlight(chess.E4, "G"),
        SquareHighlight(chess.A1, "G"),
    )
    assert parsed.arrows == (BoardArrow(chess.E2, chess.E4, "R"),)
    assert len(warnings) >= 5
    stripped = strip_annotations(comment)
    assert "[%calendar 2026]" in stripped
    assert "Note" in stripped
    assert "keep me" in stripped
    assert "[%cal " not in stripped
    assert "[%cal]" not in stripped
    assert "[%csl" not in stripped


def test_duplicate_entries_last_color_wins() -> None:
    comment = "[%csl Ge4,Re4] [%cal Ge2e4,Be2e4]"
    parsed = parse_annotations(comment)
    assert parsed.highlights == (SquareHighlight(chess.E4, "R"),)
    assert parsed.arrows == (BoardArrow(chess.E2, chess.E4, "B"),)


def test_strip_and_apply_preserve_other_directives_and_newlines() -> None:
    original = "First line.\n[%eval +1.2] [%csl Ge4] Second line. [%clk 0:03:21]"
    assert strip_annotations(original) == "First line.\n[%eval +1.2] Second line. [%clk 0:03:21]"

    updated = NodeAnnotations(
        arrows=(BoardArrow(chess.G1, chess.F3, "Y"),),
        highlights=(SquareHighlight(chess.D4, "B"),),
    )
    applied = apply_annotations(original, updated)
    assert (
        applied == "First line.\n[%eval +1.2] Second line. [%clk 0:03:21] [%csl Bd4] [%cal Yg1f3]"
    )
    assert parse_annotations(applied) == updated


def test_apply_empty_annotations_removes_tags() -> None:
    original = "[%csl Ge4] [%cal Ge2e4] [%eval 0.00]"
    assert apply_annotations(original, NodeAnnotations()) == "[%eval 0.00]"
    assert serialize_annotations(NodeAnnotations()) == ""


def test_board_arrow_rejects_same_square() -> None:
    with pytest.raises(ValueError, match="must differ"):
        BoardArrow(chess.E4, chess.E4, "G")


def test_toggle_highlight_and_arrow() -> None:
    ann = NodeAnnotations()
    ann = toggle_highlight(ann, chess.E4, "G")
    assert ann.highlights == (SquareHighlight(chess.E4, "G"),)
    ann = toggle_highlight(ann, chess.E4, "R")
    assert ann.highlights == (SquareHighlight(chess.E4, "R"),)
    ann = toggle_highlight(ann, chess.E4, "R")
    assert ann.highlights == ()

    ann = toggle_arrow(ann, chess.E2, chess.E4, "G")
    assert ann.arrows == (BoardArrow(chess.E2, chess.E4, "G"),)
    ann = toggle_arrow(ann, chess.E2, chess.E4, "B")
    assert ann.arrows == (BoardArrow(chess.E2, chess.E4, "B"),)
    ann = toggle_arrow(ann, chess.E2, chess.E4, "B")
    assert ann.arrows == ()
    # Degenerate arrow toggles highlight.
    ann = toggle_arrow(ann, chess.D4, chess.D4, "Y")
    assert ann.highlights == (SquareHighlight(chess.D4, "Y"),)
