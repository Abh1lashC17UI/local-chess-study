"""Unit tests for multi-game PGN reading, encoding fallback, and error recovery."""

from __future__ import annotations

from pathlib import Path

from chess_study.core.annotations import parse_annotations
from chess_study.core.pgn_io import (
    decode_pgn_bytes,
    export_games_pgn,
    read_pgn_file,
    read_pgn_text,
    summarize_game,
    write_pgn_file,
)

SAMPLE_MULTI_PGN = """\
[Event "Study One"]
[Site "Local"]
[Date "2026.01.01"]
[Round "1"]
[White "Alice"]
[Black "Bob"]
[Result "1-0"]
[ECO "C50"]

1. e4 e5 (1... c5 2. Nf3 d6) 2. Nf3 Nc6 3. Bc4! { [%csl Gf7] [%cal Bc4f7] Key target. } 1-0

[Event "Custom FEN"]
[White "Caro"]
[Black "Kann"]
[Result "*"]
[SetUp "1"]
[FEN "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"]

2. Nf3 Nc6 *
"""


def test_read_multi_game_pgn_with_variations_and_annotations() -> None:
    result = read_pgn_text(SAMPLE_MULTI_PGN)
    assert result.warnings == ()
    assert len(result.games) == 2

    s0 = summarize_game(result.games[0], 0)
    assert s0.white == "Alice"
    assert s0.black == "Bob"
    assert s0.eco == "C50"
    assert s0.has_variations is True
    assert s0.is_custom_start is False
    assert s0.mainline_plies == 5
    assert "3 moves" in s0.display_subtitle

    s1 = summarize_game(result.games[1], 1)
    assert s1.is_custom_start is True
    assert s1.has_variations is False
    assert s1.mainline_plies == 2


def test_read_utf8_bom_file(tmp_path: Path) -> None:
    pgn_file = tmp_path / "bom.pgn"
    pgn_file.write_bytes(b"\xef\xbb\xbf" + SAMPLE_MULTI_PGN.encode("utf-8"))
    result = read_pgn_file(pgn_file)
    assert result.encoding == "utf-8-sig"
    assert result.warnings == ()
    assert len(result.games) == 2


def test_cp1252_fallback_encoding(tmp_path: Path) -> None:
    content = '[White "M\xfcller"]\n[Black "Jos\xe9"]\n[Result "*"]\n\n1. e4 e5 *\n'
    pgn_file = tmp_path / "latin.pgn"
    pgn_file.write_bytes(content.encode("cp1252"))
    result = read_pgn_file(pgn_file)
    assert result.encoding == "cp1252"
    assert len(result.warnings) == 1
    assert "cp1252" in result.warnings[0]
    assert result.games[0].headers["White"] == "Müller"
    assert result.games[0].headers["Black"] == "José"


def test_latin1_fallback_when_cp1252_invalid() -> None:
    raw = b'[White "Test\x81"]\n[Black "B"]\n\n1. e4 e5 *\n'
    text, enc, warnings = decode_pgn_bytes(raw)
    assert enc == "latin-1"
    assert len(warnings) == 1
    assert "Test\x81" in text


def test_empty_pgn_returns_empty_without_warnings() -> None:
    result = read_pgn_text("   \n\t\n")
    assert result.games == ()
    assert result.warnings == ()


def test_malformed_move_warns_and_continues_to_next_game() -> None:
    pgn = """\
[Event "Bad Game"]
[White "X"]
[Black "Y"]
[Result "*"]

1. e4 e5 2. NotAMove e4 *

[Event "Good Game"]
[White "C"]
[Black "D"]
[Result "1/2-1/2"]

1. d4 d5 2. c4 e6 1/2-1/2
"""
    result = read_pgn_text(pgn)
    assert len(result.games) == 2
    assert len(result.warnings) == 1
    assert "Game 1" in result.warnings[0]
    assert result.games[0].errors
    assert result.games[1].headers["White"] == "C"
    assert summarize_game(result.games[1], 1).mainline_plies == 4


def test_pure_garbage_chunk_is_skipped_with_warning() -> None:
    pgn = '1. zzz *\n\n[White "Valid"]\n[Black "Player"]\n\n1. e4 c5 *\n'
    result = read_pgn_text(pgn)
    assert len(result.games) == 1
    assert result.games[0].headers["White"] == "Valid"
    assert len(result.warnings) >= 1


def test_leading_preamble_text_does_not_crash() -> None:
    pgn = 'Some preamble note\n\n[White "Valid"]\n[Black "Player"]\n\n1. e4 c5 *\n'
    result = read_pgn_text(pgn)
    assert len(result.games) == 1
    assert result.games[0].headers["White"] == "Valid"


def test_invalid_fen_game_is_skipped_with_warning() -> None:
    pgn = (
        '[White "Broken"]\n[Black "FEN"]\n[SetUp "1"]\n[FEN "not-a-fen"]\n\n1. e4 *\n\n'
        '[White "Ok"]\n[Black "Game"]\n\n1. d4 d5 *\n'
    )
    result = read_pgn_text(pgn)
    assert len(result.games) == 1
    assert result.games[0].headers["White"] == "Ok"
    assert len(result.warnings) == 1
    assert "Game 1" in result.warnings[0]


def test_full_multi_game_pgn_round_trip(tmp_path: Path) -> None:
    rich_pgn = """\
[Event "Annotated Study"]
[Site "Offline"]
[Date "2026.12.27"]
[Round "3"]
[White "Alpha"]
[Black "Beta"]
[Result "1-0"]
[ECO "B90"]
[WhiteElo "2500"]

{ Root overview [%eval 0.25] [%csl Gd4] }
1. e4! { [%eval 0.30] [%clk 0:05:00] [%cal Ge2e4,Rd7d5] Opening move. }
1... c5 (1... e5 2. Nf3 Nc6 (2... Nf6 3. Nxe5 $5) 3. Bb5 +- { Spanish line. })
(1... e6 2. d4 d5 =) 2. Nf3 d6 3. d4 cxd4 4. Nxd4 Nf6 5. Nc3 a6 ?? { [%emt 0:00:12] } 1-0

[Event "Endgame Fragment"]
[White "King"]
[Black "Rook"]
[Result "*"]
[SetUp "1"]
[FEN "4k3/8/8/8/8/8/4R3/4K3 w - - 0 1"]

1. Kd2+ Kd7 *
"""
    original = read_pgn_text(rich_pgn)
    assert original.warnings == ()
    assert len(original.games) == 2

    target = tmp_path / "roundtrip.pgn"
    write_pgn_file(target, original.games)
    # Atomic write must not leave stray temp files behind.
    assert [p.name for p in tmp_path.iterdir()] == ["roundtrip.pgn"]

    reloaded = read_pgn_file(target)
    assert reloaded.warnings == ()
    assert len(reloaded.games) == 2
    assert export_games_pgn(reloaded.games) == export_games_pgn(original.games)

    g0 = reloaded.games[0]
    assert g0.headers["WhiteElo"] == "2500"
    assert g0.headers["ECO"] == "B90"
    assert "[%eval 0.25]" in g0.comment
    assert parse_annotations(g0.comment).highlights

    e4 = g0.variations[0]
    assert 1 in e4.nags
    assert "[%clk 0:05:00]" in e4.comment
    assert "Opening move." in e4.comment
    assert len(parse_annotations(e4.comment).arrows) == 2
    # Mainline + 2 sibling variations after 1. e4.
    assert len(e4.variations) == 3
    e5 = e4.variations[1]
    assert len(e5.variations[0].variations) == 2
    assert 5 in e5.variations[0].variations[1].variations[0].nags

    g1 = reloaded.games[1]
    assert g1.headers["SetUp"] == "1"
    assert g1.headers["FEN"] == "4k3/8/8/8/8/8/4R3/4K3 w - - 0 1"
    assert g1.board().fen() == "4k3/8/8/8/8/8/4R3/4K3 w - - 0 1"


def test_atomic_overwrite_replaces_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "study.pgn"
    first = read_pgn_text('[White "First"]\n[Black "One"]\n\n1. e4 *\n').games
    second = read_pgn_text('[White "Second"]\n[Black "Two"]\n\n1. d4 d5 *\n').games

    write_pgn_file(target, first)
    write_pgn_file(target, second)

    reloaded = read_pgn_file(target)
    assert [p.name for p in tmp_path.iterdir()] == ["study.pgn"]
    assert len(reloaded.games) == 1
    assert reloaded.games[0].headers["White"] == "Second"
