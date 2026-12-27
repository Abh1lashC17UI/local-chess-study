"""Asynchronous local UCI engine lifecycle manager and threat runner.

Runs ``chess.engine.popen_uci`` on a dedicated background ``asyncio`` worker
thread with debounced requests, stale-search cancellation, throttled MultiPV
streaming, non-destructive bounded threat evaluation, Windows ``CREATE_NO_WINDOW``
handling, and clean process shutdown. This module has zero Qt imports.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import chess
import chess.engine

from chess_study.config import EngineConfig
from chess_study.core.models import format_move_token
from chess_study.core.position import build_threat_position

EngineStatus = Literal[
    "idle",
    "starting",
    "analyzing",
    "threat",
    "unavailable",
    "error",
    "stopped",
]
ThreatStatus = Literal["off", "pending", "ready", "unavailable", "error"]

INFO_FLAGS = chess.engine.INFO_BASIC | chess.engine.INFO_SCORE | chess.engine.INFO_PV
THREAT_SEARCH_LIMIT = chess.engine.Limit(depth=14, time=0.4)
_MIN_EMIT_INTERVAL_S = 0.06
_QUIT_TIMEOUT_S = 1.5


@dataclass(frozen=True, slots=True)
class PvLine:
    """Single formatted MultiPV line emitted by the engine.

    :param multipv: One-based principal variation rank.
    :param depth: Search depth reported by the engine.
    :param seldepth: Selective search depth, if reported.
    :param nps: Nodes per second, if reported.
    :param nodes: Total searched nodes, if reported.
    :param time_s: Elapsed search time in seconds, if reported.
    :param score_cp: Centipawn evaluation for the active perspective, or ``None``.
    :param score_mate: Mate-in-N distance for the active perspective, or ``None``.
    :param score_text: Formatted evaluation display string.
    :param pv_moves: Legal UCI moves along the principal variation.
    :param pv_text: Space-joined numbered SAN string for display.
    :param pv_tokens: Per-move numbered SAN tokens aligned 1:1 with :attr:`pv_moves`.
    """

    multipv: int
    depth: int
    seldepth: int | None
    nps: int | None
    nodes: int | None
    time_s: float | None
    score_cp: int | None
    score_mate: int | None
    score_text: str
    pv_moves: tuple[chess.Move, ...]
    pv_text: str
    pv_tokens: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ThreatInfo:
    """Result of a bounded turn-flipped opponent threat query.

    :param status: Threat state (``"off"``, ``"pending"``, ``"ready"``,
        ``"unavailable"``, or ``"error"``).
    :param move: Opponent's top legal move on the flipped board, if found.
    :param san: Numbered SAN representation of :attr:`move`.
    :param score_text: Formatted evaluation from the threat search.
    :param message: Non-blocking status cue when unavailable, pending, or failed.
    """

    status: ThreatStatus = "off"
    move: chess.Move | None = None
    san: str = ""
    score_text: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisSnapshot:
    """Immutable snapshot of engine analysis state delivered to observers.

    :param request_id: Monotonic identifier matching the originating analysis request.
    :param fen: FEN of the real position analyzed (or empty for lifecycle updates).
    :param lines: Ordered MultiPV lines for the real position.
    :param status: Lifecycle or update status string.
    :param message: Optional human-readable status or error message.
    :param engine_name: Reported UCI engine name or configured display name.
    :param threat: Associated :class:`ThreatInfo` for non-destructive Show Threat mode.
    """

    request_id: int
    fen: str
    lines: tuple[PvLine, ...] = ()
    status: EngineStatus = "idle"
    message: str = ""
    engine_name: str = ""
    threat: ThreatInfo = field(default_factory=ThreatInfo)


class UciProtocolLike(Protocol):
    """Subset of ``chess.engine.UciProtocol`` used by :class:`EngineService`."""

    @property
    def options(self) -> Any: ...

    @property
    def id(self) -> Any: ...

    async def configure(self, options: Any) -> None: ...

    async def analysis(
        self,
        board: chess.Board,
        limit: chess.engine.Limit | None = None,
        *,
        multipv: int | None = None,
        info: chess.engine.Info = ...,
    ) -> Any: ...

    async def quit(self) -> None: ...


class TransportLike(Protocol):
    """Minimal transport interface for subprocess cleanup."""

    def close(self) -> None: ...


UciOpener = Callable[..., Any]


def windows_popen_args() -> dict[str, Any]:
    """Return ``CREATE_NO_WINDOW`` subprocess arguments exclusively on Windows.

    :returns: ``{"creationflags": subprocess.CREATE_NO_WINDOW}`` on ``win32``,
        otherwise an empty dictionary.
    """
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def format_score(
    score: chess.engine.PovScore,
    *,
    score_from_white: bool,
    turn: chess.Color,
) -> tuple[int | None, int | None, str]:
    """Format a ``PovScore`` into ``(cp, mate, display_text)``.

    :param score: ``python-chess`` point-of-view score object.
    :param score_from_white: If ``True``, evaluate from White's perspective.
    :param turn: Side to move used when *score_from_white* is ``False``.
    :returns: Tuple of ``(centipawns_or_none, mate_or_none, formatted_text)``.
    """
    pov = score.white() if score_from_white else score.pov(turn)
    mate = pov.mate()
    if mate is not None:
        text = f"M{mate}" if mate > 0 else f"-M{abs(mate)}" if mate < 0 else "M0"
        return (None, mate, text)
    cp = pov.score()
    if cp is None:
        return (None, None, "?")
    if cp == 0:
        return (0, None, "0.00")
    return (cp, None, f"{cp / 100.0:+.2f}")


def format_pv_tokens(
    board: chess.Board,
    moves: Sequence[chess.Move],
) -> tuple[tuple[chess.Move, ...], tuple[str, ...]]:
    """Convert legal prefix of *moves* into aligned ``(valid_moves, numbered_san_tokens)``.

    Stops gracefully at the first move that is illegal on the running board copy.

    :param board: Starting position of the variation.
    :param moves: Sequence of UCI moves returned by the engine.
    :returns: Tuple ``(legal_prefix_moves, display_san_tokens)``.
    """
    temp = board.copy(stack=False)
    valid_moves: list[chess.Move] = []
    tokens: list[str] = []
    for idx, move in enumerate(moves):
        if move not in temp.legal_moves:
            break
        valid_moves.append(move)
        tokens.append(format_move_token(temp, move, force_number=(idx == 0)))
        temp.push(move)
    return (tuple(valid_moves), tuple(tokens))


def format_pv_san(board: chess.Board, moves: Sequence[chess.Move]) -> str:
    """Convert a sequence of UCI moves into numbered SAN text safely.

    :param board: Starting position of the variation.
    :param moves: Sequence of UCI moves.
    :returns: Space-separated SAN string covering the legal prefix of *moves*.
    """
    _valid, tokens = format_pv_tokens(board, moves)
    return " ".join(tokens)


def build_pv_line(
    board: chess.Board,
    info: chess.engine.InfoDict,
    *,
    score_from_white: bool,
) -> PvLine | None:
    """Convert a single ``python-chess`` ``InfoDict`` into a :class:`PvLine`.

    :param board: Position being searched.
    :param info: Raw UCI info dictionary from ``python-chess``.
    :param score_from_white: If ``True``, format evaluation from White's perspective.
    :returns: Constructed :class:`PvLine`, or ``None`` if neither score nor PV is present.
    """
    score_obj = info.get("score")
    pv_raw = info.get("pv")
    if score_obj is None and not pv_raw:
        return None

    multipv = int(info.get("multipv", 1))
    depth = int(info.get("depth", 0))
    seldepth_raw = info.get("seldepth")
    nps_raw = info.get("nps")
    nodes_raw = info.get("nodes")
    time_raw = info.get("time")

    if score_obj is not None:
        cp, mate, score_text = format_score(
            score_obj,
            score_from_white=score_from_white,
            turn=board.turn,
        )
    else:
        cp, mate, score_text = (None, None, "?")

    pv_raw_tuple = tuple(pv_raw) if pv_raw else ()
    pv_moves, pv_tokens = format_pv_tokens(board, pv_raw_tuple) if pv_raw_tuple else ((), ())
    pv_text = " ".join(pv_tokens)
    return PvLine(
        multipv=multipv,
        depth=depth,
        seldepth=int(seldepth_raw) if seldepth_raw is not None else None,
        nps=int(nps_raw) if nps_raw is not None else None,
        nodes=int(nodes_raw) if nodes_raw is not None else None,
        time_s=float(time_raw) if time_raw is not None else None,
        score_cp=cp,
        score_mate=mate,
        score_text=score_text,
        pv_moves=pv_moves,
        pv_text=pv_text,
        pv_tokens=pv_tokens,
    )


def _select_uci_options(protocol: UciProtocolLike, config: EngineConfig) -> dict[str, int]:
    """Select only supported non-managed UCI options from *config*."""
    opts: dict[str, int] = {}
    available = protocol.options
    if "Threads" in available:
        opts["Threads"] = config.threads
    if "Hash" in available:
        opts["Hash"] = config.hash_mb
    return opts


@dataclass
class _TargetRequest:
    request_id: int
    board: chess.Board | None
    show_threat: bool
    multipv: int
    score_from_white: bool
    debounce_ms: int


class EngineService:
    """Thread-safe controller running a local UCI engine on a dedicated asyncio thread.

    :param on_snapshot: Callback invoked from the worker thread with each
        :class:`AnalysisSnapshot`. UI consumers should marshal this via a Qt signal.
    :param opener: Optional async subprocess factory replacing
        :func:`chess.engine.popen_uci` (primarily for unit tests).
    """

    def __init__(
        self,
        on_snapshot: Callable[[AnalysisSnapshot], None],
        *,
        opener: UciOpener | None = None,
    ) -> None:
        self._on_snapshot = on_snapshot
        self._opener: UciOpener = chess.engine.popen_uci if opener is None else opener

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._loop_ready = threading.Event()
        self._lock = threading.Lock()
        self._request_counter = 0

        # Owned strictly by the worker asyncio thread:
        self._transport: TransportLike | None = None
        self._protocol: UciProtocolLike | None = None
        self._engine_name: str = ""
        self._active_config: EngineConfig | None = None
        self._analysis_task: asyncio.Task[None] | None = None
        self._active_request_id = 0
        self._last_target: _TargetRequest | None = None
        self._last_target_request_id = 0
        self._lifecycle_lock: asyncio.Lock | None = None

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            self._loop_ready.clear()
            loop = asyncio.new_event_loop()
            self._loop = loop
            thread = threading.Thread(
                target=self._run_loop,
                args=(loop,),
                name="chess-study-uci",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        self._loop_ready.wait(timeout=5.0)
        return loop

    def _run_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        self._loop_ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    def _next_request_id(self) -> int:
        with self._lock:
            self._request_counter += 1
            return self._request_counter

    def _emit(self, snapshot: AnalysisSnapshot) -> None:
        if snapshot.request_id < self._active_request_id:
            return
        self._on_snapshot(snapshot)

    def start_engine(self, config: EngineConfig) -> None:
        """Launch (or swap to) the configured local UCI engine asynchronously.

        :param config: Engine binary path and UCI option values.
        """
        clean = config.sanitized()
        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(self._async_start_engine(clean), loop)

    def stop_engine(self) -> None:
        """Stop active analysis and cleanly terminate the engine subprocess."""
        with self._lock:
            loop = self._loop
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._async_stop_engine(emit_stopped=True), loop)

    def reconfigure(self, config: EngineConfig) -> None:
        """Update non-managed UCI options (``Threads``/``Hash``) without restarting.

        :param config: Updated engine configuration.
        """
        clean = config.sanitized()
        with self._lock:
            loop = self._loop
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._async_reconfigure(clean), loop)

    def set_analysis_target(
        self,
        board: chess.Board | None,
        *,
        show_threat: bool = False,
        multipv: int = 3,
        score_from_white: bool = True,
        debounce_ms: int = 120,
    ) -> int:
        """Schedule debounced analysis for *board*, or cancel when ``board is None``.

        :param board: Position to analyze, or ``None`` to cancel the active search.
        :param show_threat: If ``True``, run a bounded threat search before infinite MultiPV.
        :param multipv: Requested number of MultiPV lines (clamped to ``1``-``5``).
        :param score_from_white: If ``True``, report evaluations from White's perspective.
        :param debounce_ms: Delay before dispatching search to coalesce rapid navigation.
        :returns: Monotonic request ID attached to resulting snapshots.
        """
        req_id = self._next_request_id()
        req = _TargetRequest(
            request_id=req_id,
            board=board.copy(stack=False) if board is not None else None,
            show_threat=show_threat,
            multipv=max(1, min(5, multipv)),
            score_from_white=score_from_white,
            debounce_ms=max(0, debounce_ms),
        )
        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(self._async_set_target(req), loop)
        return req_id

    def stop_analysis(self) -> int:
        """Cancel any active search while keeping the engine subprocess alive.

        :returns: Monotonic request ID of the cancellation request.
        """
        return self.set_analysis_target(None)

    def shutdown(self, timeout: float = 3.0) -> None:
        """Cleanly quit any running engine process and stop the worker thread.

        :param timeout: Maximum seconds to wait for graceful quit and thread join.
        """
        with self._lock:
            loop = self._loop
            thread = self._thread
            self._loop = None
            self._thread = None
        if loop is None or thread is None:
            return
        if not loop.is_closed():
            future = asyncio.run_coroutine_threadsafe(
                self._async_stop_engine(emit_stopped=False),
                loop,
            )
            with contextlib.suppress(Exception):
                future.result(timeout=timeout)
            loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=timeout)

    def _get_lifecycle_lock(self) -> asyncio.Lock:
        if self._lifecycle_lock is None:
            self._lifecycle_lock = asyncio.Lock()
        return self._lifecycle_lock

    async def _cancel_active_task(self) -> None:
        task = self._analysis_task
        self._analysis_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _async_stop_engine_unlocked(self, *, emit_stopped: bool) -> None:
        self._active_request_id = self._next_request_id()
        await self._cancel_active_task()

        protocol = self._protocol
        transport = self._transport
        old_name = self._engine_name
        self._protocol = None
        self._transport = None
        self._engine_name = ""
        self._active_config = None
        if emit_stopped:
            self._last_target = None

        if protocol is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(protocol.quit(), timeout=_QUIT_TIMEOUT_S)
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()

        if emit_stopped:
            self._emit(
                AnalysisSnapshot(
                    request_id=self._active_request_id,
                    fen="",
                    status="stopped",
                    message=f"Stopped {old_name}." if old_name else "Engine stopped.",
                    engine_name=old_name,
                )
            )

    async def _async_stop_engine(self, *, emit_stopped: bool) -> None:
        async with self._get_lifecycle_lock():
            await self._async_stop_engine_unlocked(emit_stopped=emit_stopped)

    async def _async_start_engine(self, config: EngineConfig) -> None:
        async with self._get_lifecycle_lock():
            await self._async_stop_engine_unlocked(emit_stopped=False)
            self._active_config = config
            req_id = self._next_request_id()
            self._active_request_id = req_id

            self._emit(
                AnalysisSnapshot(
                    request_id=req_id,
                    fen="",
                    status="starting",
                    message=f"Starting {config.name}...",
                    engine_name=config.name,
                )
            )

            try:
                transport, protocol = await self._opener(config.path, **windows_popen_args())
            except Exception as exc:
                self._emit(
                    AnalysisSnapshot(
                        request_id=req_id,
                        fen="",
                        status="error",
                        message=f"Failed to start engine '{config.name}': {exc}",
                        engine_name=config.name,
                    )
                )
                return

            self._transport = transport
            self._protocol = protocol
            raw_name = protocol.id.get("name") if hasattr(protocol, "id") else None
            self._engine_name = str(raw_name).strip() if raw_name else config.name

            opts = _select_uci_options(protocol, config)
            if opts:
                try:
                    await protocol.configure(opts)
                except Exception as exc:
                    self._emit(
                        AnalysisSnapshot(
                            request_id=req_id,
                            fen="",
                            status="error",
                            message=f"Engine started, but configuring options failed: {exc}",
                            engine_name=self._engine_name,
                        )
                    )
                    return

            if self._last_target is not None and self._last_target.board is not None:
                target = self._last_target
                replay = _TargetRequest(
                    request_id=self._next_request_id(),
                    board=target.board,
                    show_threat=target.show_threat,
                    multipv=target.multipv,
                    score_from_white=target.score_from_white,
                    debounce_ms=0,
                )
                await self._async_set_target(replay, update_seq=False)
            else:
                self._emit(
                    AnalysisSnapshot(
                        request_id=req_id,
                        fen="",
                        status="idle",
                        message=f"Ready: {self._engine_name}",
                        engine_name=self._engine_name,
                    )
                )

    async def _async_reconfigure(self, config: EngineConfig) -> None:
        async with self._get_lifecycle_lock():
            self._active_config = config
            if self._protocol is None:
                return
            opts = _select_uci_options(self._protocol, config)
            if not opts:
                return
            try:
                await self._cancel_active_task()
                await self._protocol.configure(opts)
            except Exception as exc:
                self._emit(
                    AnalysisSnapshot(
                        request_id=self._active_request_id,
                        fen="",
                        status="error",
                        message=f"Failed to update engine options: {exc}",
                        engine_name=self._engine_name,
                    )
                )
                return

            if self._last_target is not None and self._last_target.board is not None:
                replay = _TargetRequest(
                    request_id=self._next_request_id(),
                    board=self._last_target.board,
                    show_threat=self._last_target.show_threat,
                    multipv=config.multipv,
                    score_from_white=self._last_target.score_from_white,
                    debounce_ms=0,
                )
                await self._async_set_target(replay, update_seq=False)

    async def _async_set_target(self, req: _TargetRequest, *, update_seq: bool = True) -> None:
        if update_seq:
            if req.request_id < self._last_target_request_id:
                return
            self._last_target_request_id = req.request_id
            self._last_target = req
        # Ensure emitted analysis snapshots always pass request_id checks in both
        # EngineService and EnginePanel, even if lifecycle events bumped _active_request_id.
        if req.request_id < self._active_request_id:
            req = _TargetRequest(
                request_id=self._next_request_id(),
                board=req.board,
                show_threat=req.show_threat,
                multipv=req.multipv,
                score_from_white=req.score_from_white,
                debounce_ms=req.debounce_ms,
            )
            self._last_target = req
        self._active_request_id = req.request_id
        await self._cancel_active_task()

        if req.board is None:
            self._emit(
                AnalysisSnapshot(
                    request_id=req.request_id,
                    fen="",
                    status="idle",
                    message=f"Ready: {self._engine_name}" if self._engine_name else "Idle",
                    engine_name=self._engine_name,
                )
            )
            return

        if self._protocol is None:
            return

        self._analysis_task = asyncio.create_task(self._run_analysis(req))

    async def _evaluate_threat(self, req: _TargetRequest, board: chess.Board) -> ThreatInfo:
        """Run a fast bounded turn-flipped search for the opponent's top threat."""
        if board.is_check():
            return ThreatInfo(status="unavailable", message="Threat N/A (in check)")

        threat = build_threat_position(board)
        if not threat.available or threat.board is None:
            return ThreatInfo(status="unavailable", message=threat.reason)

        threat_board = threat.board
        if threat_board.is_game_over():
            return ThreatInfo(status="unavailable", message="Threat N/A (no moves)")
        if self._protocol is None:
            return ThreatInfo(status="off")

        best_line: PvLine | None = None
        try:
            with await self._protocol.analysis(
                threat_board,
                limit=THREAT_SEARCH_LIMIT,
                multipv=1,
                info=INFO_FLAGS,
            ) as analysis:
                async for info in analysis:
                    if req.request_id != self._active_request_id:
                        break
                    pv_line = build_pv_line(
                        threat_board,
                        info,
                        score_from_white=req.score_from_white,
                    )
                    if pv_line is not None and pv_line.multipv == 1 and pv_line.pv_moves:
                        best_line = pv_line
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return ThreatInfo(status="error", message=f"Threat check error: {exc}")

        if best_line is None or not best_line.pv_moves:
            return ThreatInfo(status="unavailable", message="Threat N/A")

        move = best_line.pv_moves[0]
        if move not in threat_board.legal_moves:
            return ThreatInfo(status="unavailable", message="Threat N/A")
        san = best_line.pv_tokens[0] if best_line.pv_tokens else threat_board.san(move)
        return ThreatInfo(
            status="ready",
            move=move,
            san=san,
            score_text=best_line.score_text,
        )

    async def _run_analysis(self, req: _TargetRequest) -> None:
        assert req.board is not None
        if req.debounce_ms > 0:
            await asyncio.sleep(req.debounce_ms / 1000.0)

        if req.request_id != self._active_request_id or self._protocol is None:
            return

        analysis_board = req.board
        fen = analysis_board.fen()

        threat_info = ThreatInfo(status="off")
        if req.show_threat:
            self._emit(
                AnalysisSnapshot(
                    request_id=req.request_id,
                    fen=fen,
                    status="threat",
                    engine_name=self._engine_name,
                    threat=ThreatInfo(status="pending", message="Checking threat..."),
                )
            )
            threat_info = await self._evaluate_threat(req, analysis_board)
            if req.request_id != self._active_request_id or self._protocol is None:
                return
            self._emit(
                AnalysisSnapshot(
                    request_id=req.request_id,
                    fen=fen,
                    status="threat",
                    engine_name=self._engine_name,
                    threat=threat_info,
                )
            )

        if analysis_board.is_game_over():
            if analysis_board.is_checkmate():
                msg = "Checkmate — no legal moves."
            elif analysis_board.is_stalemate():
                msg = "Stalemate — no legal moves."
            else:
                msg = "Game over — no legal moves."
            self._emit(
                AnalysisSnapshot(
                    request_id=req.request_id,
                    fen=fen,
                    status="unavailable",
                    message=msg,
                    engine_name=self._engine_name,
                    threat=threat_info,
                )
            )
            return

        lines_by_pv: dict[int, PvLine] = {}
        last_emit = 0.0
        dirty = False

        def _flush_snapshot() -> None:
            nonlocal last_emit, dirty
            last_emit = time.monotonic()
            dirty = False
            ordered = tuple(lines_by_pv[k] for k in sorted(lines_by_pv))
            self._emit(
                AnalysisSnapshot(
                    request_id=req.request_id,
                    fen=fen,
                    lines=ordered,
                    status="analyzing",
                    engine_name=self._engine_name,
                    threat=threat_info,
                )
            )

        next_task: asyncio.Task[chess.engine.InfoDict] | None = None
        try:
            with await self._protocol.analysis(
                analysis_board,
                limit=None,
                multipv=req.multipv,
                info=INFO_FLAGS,
            ) as analysis:
                anext_iter = analysis.__aiter__()
                while req.request_id == self._active_request_id:
                    if next_task is None:
                        next_task = asyncio.create_task(anext_iter.__anext__())

                    timeout: float | None = None
                    if dirty:
                        timeout = max(0.0, _MIN_EMIT_INTERVAL_S - (time.monotonic() - last_emit))

                    done, _ = await asyncio.wait({next_task}, timeout=timeout)
                    if not done:
                        if dirty and req.request_id == self._active_request_id:
                            _flush_snapshot()
                        continue

                    completed = next_task
                    next_task = None
                    try:
                        info = completed.result()
                    except StopAsyncIteration:
                        break

                    if req.request_id != self._active_request_id:
                        break
                    pv_line = build_pv_line(
                        analysis_board,
                        info,
                        score_from_white=req.score_from_white,
                    )
                    if pv_line is None or pv_line.multipv > req.multipv:
                        continue
                    lines_by_pv[pv_line.multipv] = pv_line
                    if last_emit == 0.0 or (time.monotonic() - last_emit) >= _MIN_EMIT_INTERVAL_S:
                        _flush_snapshot()
                    else:
                        dirty = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit(
                AnalysisSnapshot(
                    request_id=req.request_id,
                    fen=fen,
                    status="error",
                    message=f"Engine error: {exc}",
                    engine_name=self._engine_name,
                    threat=threat_info,
                )
            )
            return
        finally:
            if next_task is not None and not next_task.done():
                next_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration, Exception):
                    await next_task

        if req.request_id == self._active_request_id and lines_by_pv and dirty:
            _flush_snapshot()
