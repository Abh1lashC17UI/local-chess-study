"""Safe parsing and serialization of PGN ``[%cal]`` and ``[%csl]`` annotations.

Handles green, red, yellow, and blue shapes while ignoring malformed tokens and
preserving unrelated comment prose and directives (such as ``[%eval]`` or
``[%clk]``). This module has zero Qt imports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, get_args

import chess

AnnotationColor = Literal["G", "R", "Y", "B"]

VALID_COLORS: frozenset[str] = frozenset(get_args(AnnotationColor))
COLOR_NAMES: dict[AnnotationColor, str] = {
    "G": "green",
    "R": "red",
    "Y": "yellow",
    "B": "blue",
}

_TAG_PATTERN = re.compile(
    r"\[%(?P<tag>cal|csl)(?:\s+(?P<body>[^\]]*))?\]",
    re.IGNORECASE,
)
_SQUARE_PATTERN = re.compile(r"^[a-h][1-8]$")
_ARROW_PATTERN = re.compile(r"^[a-h][1-8][a-h][1-8]$")


@dataclass(frozen=True, slots=True)
class SquareHighlight:
    """Colored circle/highlight on a single board square.

    :param square: Target chess square index.
    :param color: PGN single-letter color code (``G``, ``R``, ``Y``, or ``B``).
    """

    square: chess.Square
    color: AnnotationColor = "G"

    def to_pgn(self) -> str:
        """Serialize this highlight to PGN ``[%csl]`` entry format.

        :returns: String such as ``"Ge4"``.
        """
        return f"{self.color}{chess.SQUARE_NAMES[self.square]}"


@dataclass(frozen=True, slots=True)
class BoardArrow:
    """Colored directional arrow between two distinct board squares.

    :param origin: Starting square index.
    :param destination: Ending square index (must differ from *origin*).
    :param color: PGN single-letter color code (``G``, ``R``, ``Y``, or ``B``).
    :raises ValueError: If *origin* equals *destination*.
    """

    origin: chess.Square
    destination: chess.Square
    color: AnnotationColor = "G"

    def __post_init__(self) -> None:
        if self.origin == self.destination:
            raise ValueError("BoardArrow origin and destination must differ.")

    def to_pgn(self) -> str:
        """Serialize this arrow to PGN ``[%cal]`` entry format.

        :returns: String such as ``"Ge2e4"``.
        """
        return (
            f"{self.color}"
            f"{chess.SQUARE_NAMES[self.origin]}"
            f"{chess.SQUARE_NAMES[self.destination]}"
        )


@dataclass(frozen=True, slots=True)
class NodeAnnotations:
    """Immutable collection of arrows and square highlights for a PGN node.

    :param arrows: Directional arrows stored in ``[%cal]``.
    :param highlights: Square highlights stored in ``[%csl]``.
    """

    arrows: tuple[BoardArrow, ...] = ()
    highlights: tuple[SquareHighlight, ...] = ()

    @property
    def is_empty(self) -> bool:
        """Whether this collection contains neither arrows nor highlights.

        :returns: ``True`` if both :attr:`arrows` and :attr:`highlights` are empty.
        """
        return not self.arrows and not self.highlights


def _split_color_prefix(token: str) -> tuple[AnnotationColor, str] | None:
    """Split an optional uppercase ``G``/``R``/``Y``/``B`` prefix from coordinate text."""
    if not token:
        return None
    if len(token) in (3, 5) and token[0] in VALID_COLORS:
        color = token[0]
        if color == "G":
            return ("G", token[1:])
        if color == "R":
            return ("R", token[1:])
        if color == "Y":
            return ("Y", token[1:])
        if color == "B":
            return ("B", token[1:])
    if len(token) in (2, 4):
        return ("G", token)
    return None


def _upsert_highlight(
    highlights: dict[chess.Square, AnnotationColor],
    square: chess.Square,
    color: AnnotationColor,
) -> None:
    """Insert or overwrite a highlight color while preserving insertion order."""
    highlights[square] = color


def _upsert_arrow(
    arrows: dict[tuple[chess.Square, chess.Square], AnnotationColor],
    origin: chess.Square,
    destination: chess.Square,
    color: AnnotationColor,
) -> None:
    """Insert or overwrite an arrow color while preserving insertion order."""
    arrows[(origin, destination)] = color


def extract_annotations(comment: str) -> tuple[NodeAnnotations, tuple[str, ...]]:
    """Parse ``[%cal]`` and ``[%csl]`` directives, returning annotations and warnings.

    Malformed tokens are skipped safely without raising or affecting unrelated
    directives such as ``[%eval ...]`` or ``[%clk ...]``. Duplicate squares or
    arrows keep the latest color while preserving insertion order. Degenerate
    arrows where origin equals destination are converted into square highlights.

    :param comment: Raw PGN node comment string.
    :returns: Tuple of ``(parsed_annotations, warning_messages)``.
    """
    if not comment or "[%" not in comment:
        return NodeAnnotations(), ()

    highlights: dict[chess.Square, AnnotationColor] = {}
    arrows: dict[tuple[chess.Square, chess.Square], AnnotationColor] = {}
    warnings: list[str] = []

    for match in _TAG_PATTERN.finditer(comment):
        tag = match.group("tag").lower()
        body = (match.group("body") or "").strip()
        if not body:
            continue

        for raw_token in body.split(","):
            token = raw_token.strip()
            if not token:
                continue

            split = _split_color_prefix(token)
            if split is None:
                warnings.append(f"Ignored malformed [%{tag}] entry: {token!r}")
                continue
            color, coords = split

            if tag == "csl":
                if not _SQUARE_PATTERN.match(coords):
                    warnings.append(f"Ignored malformed [%csl] entry: {token!r}")
                    continue
                square = chess.parse_square(coords)
                _upsert_highlight(highlights, square, color)
            elif _ARROW_PATTERN.match(coords):
                origin = chess.parse_square(coords[:2])
                destination = chess.parse_square(coords[2:])
                if origin == destination:
                    _upsert_highlight(highlights, origin, color)
                else:
                    _upsert_arrow(arrows, origin, destination, color)
            else:
                warnings.append(f"Ignored malformed [%cal] entry: {token!r}")

    parsed = NodeAnnotations(
        arrows=tuple(
            BoardArrow(origin=orig, destination=dest, color=color)
            for (orig, dest), color in arrows.items()
        ),
        highlights=tuple(
            SquareHighlight(square=sq, color=color) for sq, color in highlights.items()
        ),
    )
    return parsed, tuple(warnings)


def parse_annotations(comment: str) -> NodeAnnotations:
    """Parse ``[%cal]`` and ``[%csl]`` directives from *comment* safely.

    :param comment: Raw PGN node comment string.
    :returns: Parsed :class:`NodeAnnotations` with malformed entries ignored.
    """
    annotations, _ = extract_annotations(comment)
    return annotations


def strip_annotations(comment: str) -> str:
    """Remove ``[%cal]`` and ``[%csl]`` tags while preserving text and other directives.

    :param comment: Raw PGN node comment string.
    :returns: Cleaned comment text with annotation tags removed and extra spaces collapsed.
    """
    if not comment or "[%" not in comment:
        return comment.strip()

    cleaned = _TAG_PATTERN.sub(" ", comment)
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip(" \t") for line in cleaned.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def serialize_annotations(annotations: NodeAnnotations) -> str:
    """Format highlights and arrows as PGN ``[%csl ...]`` / ``[%cal ...]`` tags.

    :param annotations: Collection of shapes to serialize.
    :returns: Space-separated directive string, or empty string if *annotations* is empty.
    """
    parts: list[str] = []
    if annotations.highlights:
        csl_body = ",".join(h.to_pgn() for h in annotations.highlights)
        parts.append(f"[%csl {csl_body}]")
    if annotations.arrows:
        cal_body = ",".join(a.to_pgn() for a in annotations.arrows)
        parts.append(f"[%cal {cal_body}]")
    return " ".join(parts)


def apply_annotations(comment: str, annotations: NodeAnnotations) -> str:
    """Replace ``[%cal]`` and ``[%csl]`` tags in *comment*, preserving all other content.

    :param comment: Existing raw comment text or human-readable comment prose.
    :param annotations: Replacement visual annotations.
    :returns: Combined comment string containing prose, unrelated directives, and new tags.
    """
    base = strip_annotations(comment)
    tags = serialize_annotations(annotations)
    if base and tags:
        return f"{base} {tags}"
    return tags or base


def toggle_highlight(
    annotations: NodeAnnotations,
    square: chess.Square,
    color: AnnotationColor,
) -> NodeAnnotations:
    """Toggle a square highlight on *square*.

    Removes the highlight if the same square and color already exist; otherwise
    inserts or recolors it.

    :param annotations: Existing annotation collection.
    :param square: Target square index.
    :param color: Desired color code.
    :returns: Updated :class:`NodeAnnotations` instance.
    """
    existing = {h.square: h.color for h in annotations.highlights}
    if existing.get(square) == color:
        del existing[square]
    else:
        existing[square] = color
    return NodeAnnotations(
        arrows=annotations.arrows,
        highlights=tuple(SquareHighlight(square=sq, color=col) for sq, col in existing.items()),
    )


def toggle_arrow(
    annotations: NodeAnnotations,
    origin: chess.Square,
    destination: chess.Square,
    color: AnnotationColor,
) -> NodeAnnotations:
    """Toggle a directional arrow from *origin* to *destination*.

    Delegates to :func:`toggle_highlight` when *origin* equals *destination*.
    Removes the arrow if the exact endpoints and color already exist; otherwise
    inserts or recolors it.

    :param annotations: Existing annotation collection.
    :param origin: Starting square index.
    :param destination: Ending square index.
    :param color: Desired color code.
    :returns: Updated :class:`NodeAnnotations` instance.
    """
    if origin == destination:
        return toggle_highlight(annotations, origin, color)
    key = (origin, destination)
    existing = {(a.origin, a.destination): a.color for a in annotations.arrows}
    if existing.get(key) == color:
        del existing[key]
    else:
        existing[key] = color
    return NodeAnnotations(
        arrows=tuple(
            BoardArrow(origin=orig, destination=dest, color=col)
            for (orig, dest), col in existing.items()
        ),
        highlights=annotations.highlights,
    )
