"""Pure-Python document, game session, and move-tree state models.

Provides navigation, variation creation/promotion/deletion, comment and NAG
editing, PV prefix insertion, dirty-state tracking, and O(N) move-tree
linearization. This module has zero Qt imports.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import chess
import chess.pgn

from chess_study.core.annotations import (
    NodeAnnotations,
    apply_annotations,
    parse_annotations,
    strip_annotations,
)
from chess_study.core.pgn_io import GameSummary, PgnLoadResult, summarize_game

MOVE_QUALITY_NAGS: frozenset[int] = frozenset(
    {
        chess.pgn.NAG_GOOD_MOVE,
        chess.pgn.NAG_MISTAKE,
        chess.pgn.NAG_BRILLIANT_MOVE,
        chess.pgn.NAG_BLUNDER,
        chess.pgn.NAG_SPECULATIVE_MOVE,
        chess.pgn.NAG_DUBIOUS_MOVE,
    }
)

EVALUATION_NAGS: frozenset[int] = frozenset(
    {
        chess.pgn.NAG_DRAWISH_POSITION,
        chess.pgn.NAG_UNCLEAR_POSITION,
        chess.pgn.NAG_WHITE_SLIGHT_ADVANTAGE,
        chess.pgn.NAG_BLACK_SLIGHT_ADVANTAGE,
        chess.pgn.NAG_WHITE_MODERATE_ADVANTAGE,
        chess.pgn.NAG_BLACK_MODERATE_ADVANTAGE,
        chess.pgn.NAG_WHITE_DECISIVE_ADVANTAGE,
        chess.pgn.NAG_BLACK_DECISIVE_ADVANTAGE,
    }
)

COMMON_NAG_BUTTONS: tuple[tuple[int, str, str], ...] = (
    (chess.pgn.NAG_GOOD_MOVE, "!", "Good move (!)"),
    (chess.pgn.NAG_MISTAKE, "?", "Mistake (?)"),
    (chess.pgn.NAG_BRILLIANT_MOVE, "!!", "Brilliant move (!!)"),
    (chess.pgn.NAG_BLUNDER, "??", "Blunder (??)"),
    (chess.pgn.NAG_SPECULATIVE_MOVE, "!?", "Interesting move (!?)"),
    (chess.pgn.NAG_DUBIOUS_MOVE, "?!", "Dubious move (?!)"),
    (chess.pgn.NAG_WHITE_DECISIVE_ADVANTAGE, "+-", "White is winning (+-)"),
    (chess.pgn.NAG_DRAWISH_POSITION, "=", "Equal position (=)"),
    (chess.pgn.NAG_BLACK_DECISIVE_ADVANTAGE, "-+", "Black is winning (-+)"),
)

NAG_SYMBOLS: dict[int, str] = {
    chess.pgn.NAG_GOOD_MOVE: "!",
    chess.pgn.NAG_MISTAKE: "?",
    chess.pgn.NAG_BRILLIANT_MOVE: "!!",
    chess.pgn.NAG_BLUNDER: "??",
    chess.pgn.NAG_SPECULATIVE_MOVE: "!?",
    chess.pgn.NAG_DUBIOUS_MOVE: "?!",
    chess.pgn.NAG_FORCED_MOVE: "□",
    chess.pgn.NAG_DRAWISH_POSITION: "=",
    chess.pgn.NAG_UNCLEAR_POSITION: "∞",
    chess.pgn.NAG_WHITE_SLIGHT_ADVANTAGE: "⩲",
    chess.pgn.NAG_BLACK_SLIGHT_ADVANTAGE: "⩱",
    chess.pgn.NAG_WHITE_MODERATE_ADVANTAGE: "±",
    chess.pgn.NAG_BLACK_MODERATE_ADVANTAGE: "∓",
    chess.pgn.NAG_WHITE_DECISIVE_ADVANTAGE: "+-",
    chess.pgn.NAG_BLACK_DECISIVE_ADVANTAGE: "-+",
    chess.pgn.NAG_WHITE_ZUGZWANG: "⨀",
    chess.pgn.NAG_BLACK_ZUGZWANG: "⨀",
    chess.pgn.NAG_NOVELTY: "N",
}


def format_nag(nag: int) -> str:
    """Format a single PGN Numeric Annotation Glyph for display.

    :param nag: Numeric PGN glyph code.
    :returns: Symbolic representation (e.g. ``"!"``) or ``"$<code>"`` if unknown.
    """
    return NAG_SYMBOLS.get(nag, f"${nag}")


def format_nags(nags: Iterable[int]) -> str:
    """Format a collection of NAG codes into a compact display string.

    :param nags: Iterable of numeric PGN glyph codes.
    :returns: Concatenated symbols sorted by ascending numeric code.
    """
    ordered = sorted(set(nags))
    return "".join(format_nag(nag) for nag in ordered)


def format_move_token(board: chess.Board, move: chess.Move, *, force_number: bool = False) -> str:
    """Format *move* played from *board* as SAN with move-number prefix when appropriate.

    :param board: Position immediately before *move* is played.
    :param move: Legal move to format.
    :param force_number: If ``True``, include ``"<move>... "`` even for Black moves.
    :returns: Display move token such as ``"1. e4"``, ``"1... c5"``, or ``"Nc6"``.
    """
    san = board.san(move)
    if board.turn == chess.WHITE:
        return f"{board.fullmove_number}. {san}"
    if force_number:
        return f"{board.fullmove_number}... {san}"
    return san


@dataclass(frozen=True, slots=True)
class NodePreviewState:
    """Board snapshot and highlight metadata for previewing a PGN move node.

    :param board: Fresh ``chess.Board`` copy at the node position.
    :param last_move: Move leading into the node, or ``None`` at the root node.
    :param label: Short display caption (e.g. ``"2. Nf3"``, ``"1... c5"``, or ``"Start"``).
    :param is_root: ``True`` when the node is the starting root node.
    """

    board: chess.Board
    last_move: chess.Move | None
    label: str
    is_root: bool


def get_node_preview_state(node: chess.pgn.GameNode) -> NodePreviewState:
    """Build a non-mutating preview snapshot for *node*.

    Computes the position *after* *node*'s move without modifying any active
    :class:`GameSession` or game tree.

    :param node: PGN node to preview.
    :returns: :class:`NodePreviewState` holding board copy, move highlight, and label.
    """
    board_after = node.board()
    if node.parent is None or node.move is None:
        return NodePreviewState(
            board=board_after,
            last_move=None,
            label="Start",
            is_root=True,
        )
    parent_board = node.parent.board()
    label = format_move_token(parent_board, node.move, force_number=True)
    return NodePreviewState(
        board=board_after,
        last_move=node.move,
        label=label,
        is_root=False,
    )


@dataclass(frozen=True, slots=True)
class VariationOption:
    """Display metadata for a single candidate continuation at a branch node.

    :param index: Zero-based index inside ``parent.variations``.
    :param choice_number: One-based shortcut number (``1`` = main variation).
    :param node: Target child node reached by selecting this variation.
    :param move_label: Formatted move number and SAN token (e.g. ``"1... c5"``).
    :param nags_text: Concatenated NAG glyphs attached to *node*.
    :param is_main: ``True`` for index ``0`` (main variation).
    :param comment_snippet: Single-line truncated comment text with shape tags stripped.
    """

    index: int
    choice_number: int
    node: chess.pgn.ChildNode
    move_label: str
    nags_text: str
    is_main: bool
    comment_snippet: str


def _truncate_comment_snippet(comment: str, max_chars: int = 56) -> str:
    """Strip PGN shape tags, collapse whitespace to one line, and truncate cleanly."""
    plain = " ".join(strip_annotations(comment).split())
    if not plain:
        return ""
    if len(plain) <= max_chars:
        return plain
    if max_chars <= 3:
        return plain[:max_chars]
    return plain[: max_chars - 3].rstrip() + "..."


def list_variation_options(
    node: chess.pgn.GameNode,
    *,
    max_comment_chars: int = 56,
) -> tuple[VariationOption, ...]:
    """Enumerate all candidate child moves branching from *node* in order.

    :param node: Parent game node whose child variations are inspected.
    :param max_comment_chars: Maximum length for each variation's comment snippet.
    :returns: Ordered tuple of :class:`VariationOption` objects.
    """
    if not node.variations:
        return ()
    board = node.board()
    options: list[VariationOption] = []
    for idx, child in enumerate(node.variations):
        options.append(
            VariationOption(
                index=idx,
                choice_number=idx + 1,
                node=child,
                move_label=format_move_token(board, child.move, force_number=True),
                nags_text=format_nags(child.nags),
                is_main=(idx == 0),
                comment_snippet=_truncate_comment_snippet(child.comment, max_comment_chars),
            )
        )
    return tuple(options)


def resolve_variation_choice(
    node: chess.pgn.GameNode,
    choice_number: int | None = None,
) -> chess.pgn.ChildNode | None:
    """Resolve a 1-based variation choice from *node* to its target child node.

    - Returns ``None`` when *node* has no child variations.
    - Returns ``node.variations[choice_number - 1]`` when ``1 <= choice_number <= N``.
    - Falls back to the main variation (``node.variations[0]``) when *choice_number*
      is ``None`` or outside ``1..N`` (for example, pressing ``4`` when 3 exist).

    :param node: Current branching or non-branching game node.
    :param choice_number: Optional 1-based user shortcut index.
    :returns: Selected ``chess.pgn.ChildNode``, or ``None`` for a leaf node.
    """
    if not node.variations:
        return None
    if choice_number is not None and 1 <= choice_number <= len(node.variations):
        return node.variations[choice_number - 1]
    return node.variations[0]


@dataclass(frozen=True, slots=True)
class MoveTreeEntry:
    """Single row in a linearized, UI-ready variation tree representation.

    :param node: Underlying ``chess.pgn.GameNode`` instance.
    :param depth: Nesting depth (``0`` for mainline).
    :param label: Formatted move token or ``"Start"`` for the root node.
    :param nags_text: Concatenated NAG symbols attached to *node*.
    :param comment_text: Human-readable comment with ``[%cal]``/``[%csl]`` stripped.
    :param is_root: ``True`` only for the game root node.
    :param is_mainline: ``True`` for moves on the top-level main line.
    :param starts_variation: ``True`` for the first move of a sideline branch.
    :param has_annotations: ``True`` if the node contains visual board shapes.
    :param ply: Half-move index of *node*.
    """

    node: chess.pgn.GameNode
    depth: int
    label: str
    nags_text: str
    comment_text: str
    is_root: bool
    is_mainline: bool
    starts_variation: bool
    has_annotations: bool
    ply: int


def build_move_tree_entries(game: chess.pgn.Game) -> list[MoveTreeEntry]:
    """Flatten *game* into ordered display entries via push/pop traversal (O(N)).

    :param game: Root PGN game node to traverse.
    :returns: Linearized list of :class:`MoveTreeEntry` objects in reading order.
    """
    entries: list[MoveTreeEntry] = []
    root_annotations = parse_annotations(game.comment)
    root_comment = strip_annotations(game.comment)
    entries.append(
        MoveTreeEntry(
            node=game,
            depth=0,
            label="Start",
            nags_text=format_nags(game.nags),
            comment_text=root_comment,
            is_root=True,
            is_mainline=True,
            starts_variation=False,
            has_annotations=not root_annotations.is_empty,
            ply=game.ply(),
        )
    )

    board = game.board()

    def _visit(parent: chess.pgn.GameNode, depth: int, in_mainline: bool, force_num: bool) -> None:
        if not parent.variations:
            return

        main_child = parent.variations[0]
        alt_children = parent.variations[1:]

        # Compute SAN and label for mainline move before pushing.
        main_label = format_move_token(board, main_child.move, force_number=force_num)
        main_ann = parse_annotations(main_child.comment)
        main_comment = strip_annotations(main_child.comment)
        entries.append(
            MoveTreeEntry(
                node=main_child,
                depth=depth,
                label=main_label,
                nags_text=format_nags(main_child.nags),
                comment_text=main_comment,
                is_root=False,
                is_mainline=in_mainline,
                starts_variation=False,
                has_annotations=not main_ann.is_empty,
                ply=main_child.ply(),
            )
        )

        # Render alternative variations branching from this same parent position.
        for alt in alt_children:
            alt_label = format_move_token(board, alt.move, force_number=True)
            alt_ann = parse_annotations(alt.comment)
            alt_comment = strip_annotations(alt.comment)
            entries.append(
                MoveTreeEntry(
                    node=alt,
                    depth=depth + 1,
                    label=alt_label,
                    nags_text=format_nags(alt.nags),
                    comment_text=alt_comment,
                    is_root=False,
                    is_mainline=False,
                    starts_variation=True,
                    has_annotations=not alt_ann.is_empty,
                    ply=alt.ply(),
                )
            )
            board.push(alt.move)
            _visit(alt, depth + 1, False, bool(alt_comment))
            board.pop()

        # Continue along the main continuation of this branch.
        board.push(main_child.move)
        next_force_num = bool(alt_children) or bool(main_comment)
        _visit(main_child, depth, in_mainline, next_force_num)
        board.pop()

    _visit(game, depth=0, in_mainline=True, force_num=True)
    return entries


def _is_ancestor_or_same(ancestor: chess.pgn.GameNode, node: chess.pgn.GameNode) -> bool:
    cur: chess.pgn.GameNode | None = node
    while cur is not None:
        if cur is ancestor:
            return True
        cur = cur.parent
    return False


@dataclass
class GameSession:
    """Active navigation and edit state for a single PGN game.

    :param game: Underlying PGN game tree.
    :param dirty: Whether this game has unsaved modifications.
    """

    game: chess.pgn.Game
    current_node: chess.pgn.GameNode = field(init=False)
    dirty: bool = False

    def __post_init__(self) -> None:
        """Initialize :attr:`current_node` at the game root."""
        self.current_node = self.game

    def board(self) -> chess.Board:
        """Return a fresh ``chess.Board`` copy at the current node.

        :returns: Board position corresponding to :attr:`current_node`.
        """
        return self.current_node.board()

    def fen(self) -> str:
        """Return the FEN string for the current node.

        :returns: Standard Forsyth-Edwards Notation string.
        """
        return self.board().fen()

    def turn(self) -> chess.Color:
        """Return the side to move at the current node.

        :returns: ``chess.WHITE`` or ``chess.BLACK``.
        """
        return self.current_node.turn()

    def ply(self) -> int:
        """Return the ply count at the current node.

        :returns: Half-move count from the start position.
        """
        return self.current_node.ply()

    def last_move(self) -> chess.Move | None:
        """Return the move leading to the current node, or ``None`` at the root.

        :returns: Last ``chess.Move`` played, or ``None`` at the starting node.
        """
        return self.current_node.move

    def checked_king_square(self) -> chess.Square | None:
        """Return the king square if the side to move is in check.

        :returns: Checked king square index, or ``None`` when not in check.
        """
        board = self.board()
        if board.is_check():
            return board.king(board.turn)
        return None

    def raw_comment(self) -> str:
        """Return the unstripped raw PGN comment for the current node.

        :returns: Raw comment string including ``[%cal]``/``[%csl]`` directives.
        """
        return self.current_node.comment

    def comment_text(self) -> str:
        """Return the comment text with ``[%cal]``/``[%csl]`` directives stripped.

        :returns: Human-readable comment text preserving unrelated directives.
        """
        return strip_annotations(self.current_node.comment)

    def annotations(self) -> NodeAnnotations:
        """Return parsed ``[%cal]``/``[%csl]`` shapes for the current node.

        :returns: :class:`NodeAnnotations` extracted from the current node comment.
        """
        return parse_annotations(self.current_node.comment)

    def can_go_back(self) -> bool:
        """Return whether a parent node exists before :attr:`current_node`.

        :returns: ``True`` if navigating backward is possible.
        """
        return self.current_node.parent is not None

    def can_go_forward(self) -> bool:
        """Return whether a child variation exists after :attr:`current_node`.

        :returns: ``True`` if navigating forward is possible.
        """
        return bool(self.current_node.variations)

    def go_to_node(self, node: chess.pgn.GameNode) -> bool:
        """Jump to *node* if it belongs to this game session.

        :param node: Target node belonging to :attr:`game`.
        :returns: ``True`` if :attr:`current_node` changed, else ``False``.
        :raises ValueError: If *node* belongs to a different game tree.
        """
        if node.root() is not self.game:
            raise ValueError("Target node does not belong to this game session.")
        if node is self.current_node:
            return False
        self.current_node = node
        return True

    def go_forward(self) -> bool:
        """Step forward along the main continuation of :attr:`current_node`.

        :returns: ``True`` if navigation advanced, else ``False``.
        """
        if not self.current_node.variations:
            return False
        self.current_node = self.current_node.variations[0]
        return True

    def go_backward(self) -> bool:
        """Step back to the parent of :attr:`current_node`.

        :returns: ``True`` if navigation moved back, else ``False``.
        """
        parent = self.current_node.parent
        if parent is None:
            return False
        self.current_node = parent
        return True

    def go_start(self) -> bool:
        """Jump to the starting position (root node).

        :returns: ``True`` if :attr:`current_node` changed, else ``False``.
        """
        if self.current_node is self.game:
            return False
        self.current_node = self.game
        return True

    def go_end(self) -> bool:
        """Follow the main continuation from :attr:`current_node` to the end.

        :returns: ``True`` if :attr:`current_node` changed, else ``False``.
        """
        node = self.current_node
        while node.variations:
            node = node.variations[0]
        if node is self.current_node:
            return False
        self.current_node = node
        return True

    def status_summary(self) -> str:
        """Format a concise status string describing the current position.

        :returns: Status line including move number, ply, and check/game-end state.
        """
        board = self.board()
        side = "White" if board.turn == chess.WHITE else "Black"
        move_no = board.fullmove_number
        if board.is_checkmate():
            state = "Checkmate"
        elif board.is_stalemate():
            state = "Stalemate"
        elif board.is_insufficient_material():
            state = "Insufficient material"
        elif board.is_check():
            state = f"{side} in check"
        else:
            state = f"{side} to move"
        return f"Move {move_no} · Ply {self.ply()} · {state}"

    def current_nags(self) -> frozenset[int]:
        """Return the set of NAG codes attached to the current node.

        :returns: Frozen set of numeric PGN glyph codes.
        """
        return frozenset(self.current_node.nags)

    def play_move(self, move: chess.Move) -> tuple[bool, bool]:
        """Play a legal move from the current node.

        Navigates to an existing matching child without dirtying, appends at the
        end of a line, or creates a new sideline variation without overwriting
        existing moves.

        :param move: Legal move in the current position.
        :returns: Tuple ``(position_changed, tree_modified)``.
        :raises ValueError: If *move* is not legal in the current position.
        """
        board = self.board()
        if move not in board.legal_moves:
            raise ValueError(f"Illegal move {move.uci()} in position {board.fen()}")

        if self.current_node.has_variation(move):
            self.current_node = self.current_node.variation(move)
            return (True, False)

        if self.current_node.is_end():
            self.current_node = self.current_node.add_main_variation(move)
        else:
            self.current_node = self.current_node.add_variation(move)
        self.dirty = True
        return (True, True)

    def find_promotable_node(
        self,
        node: chess.pgn.GameNode | None = None,
    ) -> chess.pgn.ChildNode | None:
        """Return *node* or its nearest enclosing sideline root that can be promoted.

        :param node: Starting node (defaults to :attr:`current_node`).
        :returns: First promotable ``ChildNode``, or ``None`` if on the mainline.
        :raises ValueError: If *node* belongs to a different game tree.
        """
        target = self.current_node if node is None else node
        if target.root() is not self.game:
            raise ValueError("Target node does not belong to this game session.")
        cur: chess.pgn.GameNode = target
        while isinstance(cur, chess.pgn.ChildNode):
            parent = cur.parent
            if parent.variations.index(cur) > 0:
                return cur
            cur = parent
        return None

    def promote_variation(
        self,
        node: chess.pgn.GameNode | None = None,
        *,
        to_mainline: bool = False,
    ) -> bool:
        """Promote the target variation one step up or directly to mainline.

        :param node: Target node inside a variation (defaults to :attr:`current_node`).
        :param to_mainline: If ``True``, move the branch directly to index ``0``.
        :returns: ``True`` if a variation was promoted, else ``False``.
        """
        promotable = self.find_promotable_node(node)
        if promotable is None:
            return False
        parent = promotable.parent
        if to_mainline:
            parent.promote_to_main(promotable)
        else:
            parent.promote(promotable)
        self.dirty = True
        return True

    def delete_variation(self, node: chess.pgn.GameNode | None = None) -> bool:
        """Delete *node* and its subtree, retreating selection to its parent if needed.

        :param node: Node to delete (defaults to :attr:`current_node`).
        :returns: ``True`` if a node was deleted, else ``False`` for the root node.
        :raises ValueError: If *node* belongs to a different game tree.
        """
        target = self.current_node if node is None else node
        if target.root() is not self.game:
            raise ValueError("Target node does not belong to this game session.")
        if not isinstance(target, chess.pgn.ChildNode):
            return False
        parent = target.parent
        if _is_ancestor_or_same(target, self.current_node):
            self.current_node = parent
        parent.remove_variation(target)
        self.dirty = True
        return True

    def set_comment_text(self, text: str) -> bool:
        """Update human-readable comment text while preserving ``[%cal]``/``[%csl]`` tags.

        :param text: Updated comment prose (may contain non-shape directives).
        :returns: ``True`` if the stored comment changed, else ``False``.
        """
        updated = apply_annotations(text, self.annotations())
        if updated == self.current_node.comment:
            return False
        self.current_node.comment = updated
        self.dirty = True
        return True

    def set_annotations(self, annotations: NodeAnnotations) -> bool:
        """Replace ``[%cal]``/``[%csl]`` tags on the current node, preserving comment text.

        :param annotations: New visual shapes to persist on :attr:`current_node`.
        :returns: ``True`` if the stored comment changed, else ``False``.
        """
        updated = apply_annotations(self.current_node.comment, annotations)
        if updated == self.current_node.comment:
            return False
        self.current_node.comment = updated
        self.dirty = True
        return True

    def clear_annotations(self) -> bool:
        """Remove all ``[%cal]``/``[%csl]`` annotations from the current node.

        :returns: ``True`` if annotations were removed, else ``False``.
        """
        return self.set_annotations(NodeAnnotations())

    def toggle_nag(self, nag: int) -> bool:
        """Toggle a NAG on the current node.

        Move-quality NAGs and evaluation NAGs are mutually exclusive within
        their respective groups.

        :param nag: Numeric PGN glyph code.
        :returns: ``True`` if the node's NAG set changed, else ``False``.
        """
        if self.current_node.parent is None:
            return False
        existing = set(self.current_node.nags)
        if nag in existing:
            existing.remove(nag)
        else:
            if nag in MOVE_QUALITY_NAGS:
                existing -= MOVE_QUALITY_NAGS
            elif nag in EVALUATION_NAGS:
                existing -= EVALUATION_NAGS
            existing.add(nag)
        if existing == self.current_node.nags:
            return False
        self.current_node.nags = existing
        self.dirty = True
        return True

    def insert_variation_line(self, moves: Sequence[chess.Move]) -> tuple[chess.pgn.GameNode, bool]:
        """Insert a PV move sequence branching from the current node without moving focus.

        Stops gracefully at the first illegal move. Existing child moves are reused.

        :param moves: Candidate legal move sequence starting from :attr:`current_node`.
        :returns: Tuple ``(end_node, tree_modified)``.
        """
        node: chess.pgn.GameNode = self.current_node
        board = self.board()
        modified = False
        for move in moves:
            if move not in board.legal_moves:
                break
            if node.has_variation(move):
                node = node.variation(move)
            elif node.is_end():
                node = node.add_main_variation(move)
                modified = True
            else:
                node = node.add_variation(move)
                modified = True
            board.push(move)
        if modified:
            self.dirty = True
        return (node, modified)

    def insert_pv_prefix(
        self,
        moves: Sequence[chess.Move],
        move_index: int,
    ) -> tuple[bool, bool]:
        """Insert ``moves[: move_index + 1]`` from the current node and navigate to the result.

        Walks existing matching child moves before branching or appending so duplicate
        sibling variations are never created. Marks the session dirty only if the
        tree actually changed.

        :param moves: Full engine PV move sequence starting at :attr:`current_node`.
        :param move_index: Zero-based index of the clicked move inside *moves*.
        :returns: Tuple ``(position_changed, tree_modified)``.
        """
        if move_index < 0 or move_index >= len(moves):
            return (False, False)
        prefix = moves[: move_index + 1]
        target_node, modified = self.insert_variation_line(prefix)
        changed = target_node is not self.current_node
        if changed:
            self.current_node = target_node
        return (changed, modified)

    def mark_dirty(self) -> None:
        """Mark this game session as having unsaved changes."""
        self.dirty = True

    def clear_dirty(self) -> None:
        """Clear the unsaved-changes flag for this game session."""
        self.dirty = False


@dataclass
class StudyDocument:
    """In-memory multi-game PGN study container.

    :param games: Ordered list of open :class:`GameSession` entries.
    :param active_index: Index of the currently selected game.
    :param source_path: Backing PGN file path, or ``None`` for an untitled study.
    :param load_warnings: Warnings generated when the study was opened.
    :param document_dirty: Whether study-level structure changed (e.g. added game).
    """

    games: list[GameSession] = field(default_factory=lambda: [GameSession(chess.pgn.Game())])
    active_index: int = 0
    source_path: Path | None = None
    load_warnings: tuple[str, ...] = ()
    document_dirty: bool = False

    @classmethod
    def from_pgn_result(cls, result: PgnLoadResult) -> StudyDocument:
        """Construct a document from a :class:`PgnLoadResult`.

        Creates a single empty default game when *result.games* is empty so the
        UI always holds a valid active session.

        :param result: Output of :func:`chess_study.core.pgn_io.read_pgn_file` or text load.
        :returns: Populated :class:`StudyDocument`.
        """
        sessions = (
            [GameSession(game) for game in result.games]
            if result.games
            else [GameSession(chess.pgn.Game())]
        )
        return cls(
            games=sessions,
            active_index=0,
            source_path=result.source_path,
            load_warnings=result.warnings,
            document_dirty=False,
        )

    @property
    def active_session(self) -> GameSession:
        """Return the currently selected :class:`GameSession`.

        :returns: Session at :attr:`active_index`.
        """
        return self.games[self.active_index]

    @property
    def is_dirty(self) -> bool:
        """Return whether the study or any game inside it has unsaved edits.

        :returns: ``True`` if :attr:`document_dirty` or any game's ``dirty`` flag is set.
        """
        return self.document_dirty or any(session.dirty for session in self.games)

    def add_new_game(
        self,
        *,
        headers: dict[str, str] | None = None,
        board: chess.Board | None = None,
    ) -> GameSession:
        """Append a new game (optionally initialized from *board*) and make it active.

        :param headers: Optional PGN tag pairs to assign to the new game.
        :param board: Optional custom starting position applied via ``game.setup()``.
        :returns: Newly created and activated :class:`GameSession`.
        """
        game = chess.pgn.Game()
        if headers:
            for key, value in headers.items():
                game.headers[key] = value
        if board is not None:
            game.setup(board)
        session = GameSession(game)
        self.games.append(session)
        self.active_index = len(self.games) - 1
        self.document_dirty = True
        return session

    def reset(self) -> GameSession:
        """Reset the study to a single clean blank game.

        :returns: The fresh active :class:`GameSession`.
        """
        self.games = [GameSession(chess.pgn.Game())]
        self.active_index = 0
        self.source_path = None
        self.load_warnings = ()
        self.document_dirty = False
        return self.games[0]

    def select_game(self, index: int) -> GameSession:
        """Switch :attr:`active_index` to *index*.

        :param index: Zero-based game index in :attr:`games`.
        :returns: Newly selected :class:`GameSession`.
        :raises IndexError: If *index* is out of range.
        """
        if not 0 <= index < len(self.games):
            raise IndexError(f"Game index {index} out of range (0..{len(self.games) - 1}).")
        self.active_index = index
        return self.games[index]

    def summaries(self) -> list[GameSummary]:
        """Build display summaries for all games in the study.

        :returns: List of :class:`GameSummary` instances in study order.
        """
        return [summarize_game(session.game, idx) for idx, session in enumerate(self.games)]

    def clear_all_dirty(self) -> None:
        """Clear both document-level and per-game unsaved-changes flags."""
        self.document_dirty = False
        for session in self.games:
            session.clear_dirty()
