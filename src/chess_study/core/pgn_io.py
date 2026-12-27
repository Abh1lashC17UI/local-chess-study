"""Safe multi-game PGN reading, encoding fallback, and atomic PGN writing.

Supports UTF-8 (with or without BOM), CP1252, and Latin-1 decoding, collects
per-game parse warnings without aborting valid games, skips unparseable or
broken-FEN entries, and writes multi-game PGNs atomically via a same-directory
temporary file and :func:`os.replace`. This module has zero Qt imports.
"""

from __future__ import annotations

import io
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import chess.pgn

_DEFAULT_HEADERS: dict[str, str] = {
    "Event": "?",
    "Site": "?",
    "Date": "????.??.??",
    "Round": "?",
    "White": "?",
    "Black": "?",
    "Result": "*",
}


@dataclass(frozen=True, slots=True)
class PgnLoadResult:
    """Result of reading a single- or multi-game PGN source.

    :param games: Successfully parsed game objects with valid starting positions.
    :param warnings: Human-readable decode and parse warnings collected while loading.
    :param encoding: Name of the character encoding used to decode the source.
    :param source_path: Original file path, or ``None`` when parsed from memory.
    """

    games: tuple[chess.pgn.Game, ...]
    warnings: tuple[str, ...]
    encoding: str
    source_path: Path | None = None


@dataclass(frozen=True, slots=True)
class GameSummary:
    """Lightweight display summary of a parsed PGN game.

    :param index: Zero-based game index inside the loaded study.
    :param white: White player header (defaults to ``"?"``).
    :param black: Black player header (defaults to ``"?"``).
    :param result: PGN result tag (defaults to ``"*"``).
    :param event: Event header.
    :param date: Date header.
    :param site: Site header.
    :param round_num: Round header.
    :param eco: ECO opening code, if present.
    :param mainline_plies: Number of half-moves along the main line.
    :param has_variations: Whether the game contains any sideline branches.
    :param has_errors: Whether ``python-chess`` recorded parse errors for this game.
    :param is_custom_start: Whether ``SetUp "1"`` or ``FEN`` headers are present.
    """

    index: int
    white: str
    black: str
    result: str
    event: str
    date: str
    site: str
    round_num: str
    eco: str
    mainline_plies: int
    has_variations: bool
    has_errors: bool
    is_custom_start: bool

    @property
    def move_count_label(self) -> str:
        """Format the mainline length as a human-readable full-move label.

        :returns: String such as ``"0 moves"``, ``"1 move"``, or ``"42 moves"``.
        """
        full_moves = (self.mainline_plies + 1) // 2
        if self.mainline_plies == 0:
            return "0 moves"
        return f"{full_moves} move" if full_moves == 1 else f"{full_moves} moves"

    @property
    def display_title(self) -> str:
        """Format the primary list-item title for this game.

        :returns: String containing index, players, and result.
        """
        return f"{self.index + 1}. {self.white} vs {self.black} ({self.result})"

    @property
    def display_subtitle(self) -> str:
        """Format the compact metadata subtitle for this game.

        :returns: Dot-separated summary of event, date, length, ECO, and flags.
        """
        parts: list[str] = []
        if self.event and self.event != "?":
            parts.append(self.event)
        if self.date and self.date != "????.??.??":
            parts.append(self.date)
        parts.append(self.move_count_label)
        if self.eco:
            parts.append(self.eco)
        if self.has_variations:
            parts.append("vars")
        if self.has_errors:
            parts.append("warnings")
        return " · ".join(parts)


def decode_pgn_bytes(raw: bytes) -> tuple[str, str, tuple[str, ...]]:
    """Decode raw PGN bytes trying UTF-8 (BOM), UTF-8, CP1252, then Latin-1.

    :param raw: Unparsed file bytes.
    :returns: Tuple of ``(decoded_text, encoding_used, warnings)``.
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig", ()
        except UnicodeDecodeError:
            pass

    try:
        return raw.decode("utf-8"), "utf-8", ()
    except UnicodeDecodeError:
        pass

    for fallback in ("cp1252", "latin-1"):
        try:
            text = raw.decode(fallback)
            warning = f"File is not valid UTF-8; decoded using {fallback} fallback."
            return text, fallback, (warning,)
        except UnicodeDecodeError:
            continue

    # Latin-1 accepts every byte sequence, so this line is unreachable in practice.
    return raw.decode("latin-1", errors="replace"), "latin-1", (
        "File is not valid UTF-8; decoded using latin-1 replacement.",
    )


def _has_non_default_headers(game: chess.pgn.Game) -> bool:
    for key, value in game.headers.items():
        if key not in _DEFAULT_HEADERS:
            return True
        if value != _DEFAULT_HEADERS[key]:
            return True
    return False


def _has_variations(root: chess.pgn.Game) -> bool:
    stack: list[chess.pgn.GameNode] = [root]
    while stack:
        node = stack.pop()
        if len(node.variations) > 1:
            return True
        stack.extend(node.variations)
    return False


def _count_mainline_plies(root: chess.pgn.Game) -> int:
    plies = 0
    node: chess.pgn.GameNode = root
    while node.variations:
        node = node.variations[0]
        plies += 1
    return plies


class _QuietGameBuilder(chess.pgn.GameBuilder[chess.pgn.Game]):
    """GameBuilder that records parse errors on ``game.errors`` without stderr spam."""

    def handle_error(self, error: Exception) -> None:
        self.game.errors.append(error)


def _format_game_error(game_number: int, errors: list[Exception]) -> str:
    first = str(errors[0]).strip() or type(errors[0]).__name__
    if len(errors) == 1:
        return f"Game {game_number}: {first}"
    return f"Game {game_number}: {first} (+{len(errors) - 1} more)"


def read_pgn_text(
    text: str,
    *,
    source_path: Path | None = None,
    encoding: str = "utf-8",
    initial_warnings: tuple[str, ...] = (),
) -> PgnLoadResult:
    """Parse one or more PGN games from decoded text without aborting on bad games.

    Skips empty unrecognized chunks and games whose starting FEN fails validation,
    while retaining partially valid games that have headers or moves alongside a
    warning message.

    :param text: Decoded PGN document text.
    :param source_path: Optional file path associated with the input.
    :param encoding: Encoding name recorded on the returned result.
    :param initial_warnings: Warnings generated during byte decoding.
    :returns: :class:`PgnLoadResult` containing parsed games and warnings.
    """
    warnings = list(initial_warnings)
    games: list[chess.pgn.Game] = []

    if not text.strip():
        return PgnLoadResult(
            games=(),
            warnings=tuple(warnings),
            encoding=encoding,
            source_path=source_path,
        )

    handle = io.StringIO(text)
    parsed_count = 0

    while True:
        start_pos = handle.tell()
        try:
            game = chess.pgn.read_game(handle, Visitor=_QuietGameBuilder)
        except Exception as exc:
            parsed_count += 1
            warnings.append(f"Game {parsed_count}: failed to parse ({exc})")
            if handle.tell() <= start_pos and not handle.readline():
                # Advance past the offending line to guarantee termination.
                break
            continue

        if game is None:
            break

        consumed = text[start_pos : handle.tell()].strip()
        parsed_count += 1
        has_headers = _has_non_default_headers(game)
        has_moves = bool(game.variations)
        has_root_comment = bool(game.comment.strip())

        if game.errors:
            warnings.append(_format_game_error(parsed_count, game.errors))
            if not has_headers and not has_moves and not has_root_comment:
                continue

        if not has_headers and not has_moves and not has_root_comment:
            if consumed:
                warnings.append(f"Game {parsed_count}: skipped unrecognized or empty PGN chunk.")
            continue

        try:
            game.board()
        except ValueError as exc:
            if not game.errors:
                warnings.append(f"Game {parsed_count}: invalid starting position ({exc})")
            continue

        games.append(game)

    return PgnLoadResult(
        games=tuple(games),
        warnings=tuple(warnings),
        encoding=encoding,
        source_path=source_path,
    )


def read_pgn_file(path: Path) -> PgnLoadResult:
    """Read, decode, and parse a single- or multi-game PGN file safely.

    :param path: Filesystem path to the PGN file.
    :returns: :class:`PgnLoadResult` containing parsed games and any warnings.
    :raises OSError: If reading *path* fails.
    """
    raw = path.read_bytes()
    text, encoding, decode_warnings = decode_pgn_bytes(raw)
    return read_pgn_text(
        text,
        source_path=path,
        encoding=encoding,
        initial_warnings=decode_warnings,
    )


def export_game_pgn(game: chess.pgn.Game, *, columns: int | None = 80) -> str:
    """Serialize a single game including headers, variations, comments, and NAGs.

    :param game: PGN game tree to export.
    :param columns: Soft line-wrap width passed to ``StringExporter``, or ``None``.
    :returns: Formatted PGN string stripped of surrounding whitespace.
    """
    exporter = chess.pgn.StringExporter(
        columns=columns,
        headers=True,
        comments=True,
        variations=True,
    )
    return game.accept(exporter).strip()


def export_games_pgn(games: Iterable[chess.pgn.Game], *, columns: int | None = 80) -> str:
    """Serialize one or more games separated by blank lines with a trailing newline.

    :param games: Iterable of PGN games to serialize.
    :param columns: Soft line-wrap width passed to ``StringExporter``, or ``None``.
    :returns: Combined PGN document text, or empty string if no non-empty games exist.
    """
    chunks = [export_game_pgn(game, columns=columns) for game in games]
    non_empty = [chunk for chunk in chunks if chunk]
    if not non_empty:
        return ""
    return "\n\n".join(non_empty) + "\n"


def write_pgn_file(
    path: Path,
    games: Iterable[chess.pgn.Game],
    *,
    columns: int | None = 80,
) -> None:
    """Write PGN games atomically via a same-directory temp file and ``os.replace``.

    :param path: Destination PGN file path.
    :param games: Iterable of games to serialize in UTF-8 with ``\\n`` newlines.
    :param columns: Soft line-wrap width passed to ``StringExporter``, or ``None``.
    :raises OSError: If creating directories, writing, syncing, or replacing fails.
    """
    content = export_games_pgn(games, columns=columns)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def summarize_game(game: chess.pgn.Game, index: int) -> GameSummary:
    """Build a lightweight :class:`GameSummary` for a parsed PGN game.

    :param game: Parsed game instance.
    :param index: Zero-based index of *game* inside the study document.
    :returns: Display summary populated from headers and move-tree structure.
    """
    headers = game.headers
    is_custom_start = headers.get("SetUp") == "1" or "FEN" in headers
    return GameSummary(
        index=index,
        white=headers.get("White", "?") or "?",
        black=headers.get("Black", "?") or "?",
        result=headers.get("Result", "*") or "*",
        event=headers.get("Event", "?") or "?",
        date=headers.get("Date", "????.??.??") or "????.??.??",
        site=headers.get("Site", "?") or "?",
        round_num=headers.get("Round", "?") or "?",
        eco=headers.get("ECO", "") or "",
        mainline_plies=_count_mainline_plies(game),
        has_variations=_has_variations(game),
        has_errors=bool(game.errors),
        is_custom_start=is_custom_start,
    )
