"""Tests for JSON config persistence, mocked UCI engine lifecycle, threats, and EnginePanel."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import chess
import chess.engine
import pytest

from chess_study.config import (
    AppConfig,
    EngineConfig,
    default_threads,
    discover_default_engine_binary,
    ensure_default_engine,
    load_config,
    save_config,
    total_cpu_cores,
)
from chess_study.core.engine import (
    AnalysisSnapshot,
    EngineService,
    PvLine,
    ThreatInfo,
    format_pv_san,
    format_score,
    windows_popen_args,
)


class _FakeTransport:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeAnalysisResult:
    def __init__(
        self,
        infos: list[chess.engine.InfoDict],
        *,
        bounded: bool = False,
        on_stop: Any = None,
    ) -> None:
        self._infos = list(infos)
        self._idx = 0
        self._bounded = bounded
        self.stopped = False
        self._on_stop = on_stop

    def __enter__(self) -> _FakeAnalysisResult:
        return self

    def __exit__(self, *_args: Any) -> None:
        self.stop()

    def stop(self) -> None:
        if not self.stopped:
            self.stopped = True
            if self._on_stop is not None:
                self._on_stop()

    def __aiter__(self) -> _FakeAnalysisResult:
        return self

    async def __anext__(self) -> chess.engine.InfoDict:
        if self.stopped:
            raise StopAsyncIteration
        if self._idx < len(self._infos):
            info = self._infos[self._idx]
            self._idx += 1
            return info
        if self._bounded:
            raise StopAsyncIteration
        # Hold open until cancelled/stopped, just like an infinite UCI search.
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            raise
        raise StopAsyncIteration


class _FakeUciProtocol:
    def __init__(self, infos_by_fen: dict[str, list[chess.engine.InfoDict]] | None = None) -> None:
        self.options = {"Threads": object(), "Hash": object(), "MultiPV": object()}
        self.id = {"name": "MockFish 1.0"}
        self.configured: list[dict[str, Any]] = []
        self.analysis_calls: list[tuple[str, int | None, chess.engine.Limit | None]] = []
        self.stopped_count = 0
        self.quit_called = False
        self._infos_by_fen = infos_by_fen or {}

    async def configure(self, options: dict[str, Any]) -> None:
        self.configured.append(dict(options))

    async def analysis(
        self,
        board: chess.Board,
        limit: chess.engine.Limit | None = None,
        *,
        multipv: int | None = None,
        info: chess.engine.Info = chess.engine.INFO_ALL,
    ) -> _FakeAnalysisResult:
        del info
        fen = board.fen()
        self.analysis_calls.append((fen, multipv, limit))
        infos = self._infos_by_fen.get(fen, [])

        def _mark_stopped() -> None:
            self.stopped_count += 1

        return _FakeAnalysisResult(infos, bounded=(limit is not None), on_stop=_mark_stopped)

    async def quit(self) -> None:
        self.quit_called = True


def _wait_for(predicate: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_config_round_trip_clamping_and_corruption(tmp_path: Path) -> None:
    cores = total_cpu_cores()
    if cores >= 2:
        assert default_threads() < cores
    else:
        assert default_threads() == 1

    cfg_path = tmp_path / "settings.json"
    assert load_config(cfg_path) == AppConfig()
    assert load_config(cfg_path).show_best_move_arrow is True

    cfg = AppConfig(score_from_white=False, debounce_ms=10, show_best_move_arrow=False)
    eng = EngineConfig(
        name="SF",
        path="C:/engines/stockfish.exe",
        threads=999,
        hash_mb=4,
        multipv=9,
    )
    cfg.upsert_engine(eng, make_active=True)
    save_config(cfg, cfg_path)
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]

    loaded = load_config(cfg_path)
    assert loaded.score_from_white is False
    assert loaded.show_best_move_arrow is False
    assert loaded.debounce_ms == 50
    active = loaded.active_engine()
    assert active is not None
    assert active.threads == cores
    assert active.hash_mb == 16
    assert active.multipv == 5

    assert loaded.remove_engine(active.id) is True
    assert loaded.active_engine() is None

    cfg_path.write_text("{not valid json", encoding="utf-8")
    assert load_config(cfg_path) == AppConfig()


def test_discover_and_ensure_default_stockfish(tmp_path: Path) -> None:
    sf_dir = tmp_path / "stockfish"
    sf_dir.mkdir()
    exe = sf_dir / "stockfish-windows-x86-64-universal.exe"
    exe.write_bytes(b"fake")
    if os.name != "nt":
        exe.chmod(0o755)

    found = discover_default_engine_binary(base_dir=tmp_path)
    assert found == exe.resolve()

    cfg = AppConfig()
    assert ensure_default_engine(cfg, base_dir=tmp_path) is True
    active = cfg.active_engine()
    assert active is not None
    assert active.name == "Stockfish"
    assert Path(active.path) == exe.resolve()

    assert ensure_default_engine(cfg, base_dir=tmp_path) is False
    assert len(cfg.engines) == 1

    stale_cfg = AppConfig(
        engines=[EngineConfig(id="sf1", name="Stockfish", path=str(tmp_path / "old/sf.exe"))],
        active_engine_id="sf1",
    )
    assert ensure_default_engine(stale_cfg, base_dir=tmp_path) is True
    assert Path(stale_cfg.engines[0].path) == exe.resolve()


def test_windows_popen_args_platform_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("chess_study.core.engine.sys.platform", "linux")
    assert windows_popen_args() == {}

    monkeypatch.setattr("chess_study.core.engine.sys.platform", "win32")
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", create_no_window, raising=False)
    assert windows_popen_args() == {"creationflags": create_no_window}


def test_format_score_and_pv_san() -> None:
    cp_score = chess.engine.PovScore(chess.engine.Cp(45), chess.WHITE)
    assert format_score(cp_score, score_from_white=True, turn=chess.BLACK) == (45, None, "+0.45")
    assert format_score(cp_score, score_from_white=False, turn=chess.BLACK) == (-45, None, "-0.45")

    zero = chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE)
    assert format_score(zero, score_from_white=True, turn=chess.WHITE) == (0, None, "0.00")

    mate = chess.engine.PovScore(chess.engine.Mate(3), chess.BLACK)
    assert format_score(mate, score_from_white=True, turn=chess.BLACK) == (None, -3, "-M3")
    assert format_score(mate, score_from_white=False, turn=chess.BLACK) == (None, 3, "M3")

    board = chess.Board()
    pv = [
        chess.Move.from_uci("e2e4"),
        chess.Move.from_uci("e7e5"),
        chess.Move.from_uci("g1f3"),
    ]
    assert format_pv_san(board, pv) == "1. e4 e5 2. Nf3"
    assert format_pv_san(board, [pv[0], chess.Move.from_uci("e2e5")]) == "1. e4"


def test_mocked_engine_multipv_debounce_cancel_and_shutdown() -> None:
    start_board = chess.Board()
    b1 = start_board.copy()
    b1.push_san("e4")
    b2 = b1.copy()
    b2.push_san("c5")

    infos_b2: list[chess.engine.InfoDict] = [
        {
            "multipv": 1,
            "depth": 18,
            "nps": 1_200_000,
            "score": chess.engine.PovScore(chess.engine.Cp(32), chess.WHITE),
            "pv": [chess.Move.from_uci("g1f3"), chess.Move.from_uci("d7d6")],
        },
        {
            "multipv": 2,
            "depth": 18,
            "nps": 1_200_000,
            "score": chess.engine.PovScore(chess.engine.Cp(18), chess.WHITE),
            "pv": [chess.Move.from_uci("b1c3"), chess.Move.from_uci("b8c6")],
        },
    ]

    transport = _FakeTransport()
    protocol = _FakeUciProtocol({b2.fen(): infos_b2})
    lock = threading.Lock()
    snapshots: list[AnalysisSnapshot] = []

    async def fake_opener(_path: str, **_kwargs: Any) -> tuple[_FakeTransport, _FakeUciProtocol]:
        return transport, protocol

    def record(snap: AnalysisSnapshot) -> None:
        with lock:
            snapshots.append(snap)

    service = EngineService(record, opener=fake_opener)
    try:
        cfg = EngineConfig(name="MockFish", path="mock.exe", threads=2, hash_mb=64, multipv=2)
        service.start_engine(cfg)
        assert _wait_for(lambda: any(s.status == "idle" for s in snapshots))
        assert protocol.configured == [{"Threads": 2, "Hash": 64}]

        service.set_analysis_target(start_board, multipv=2, debounce_ms=100)
        service.set_analysis_target(b1, multipv=2, debounce_ms=100)
        service.set_analysis_target(b2, multipv=2, debounce_ms=100)

        assert _wait_for(
            lambda: any(
                s.status == "analyzing" and len(s.lines) == 2 and s.fen == b2.fen()
                for s in snapshots
            )
        )
        assert len(protocol.analysis_calls) == 1
        assert protocol.analysis_calls[0][:2] == (b2.fen(), 2)
        assert protocol.analysis_calls[0][2] is None

        final_snap = next(s for s in reversed(snapshots) if s.status == "analyzing")
        assert [line.multipv for line in final_snap.lines] == [1, 2]
        assert final_snap.lines[0].score_text == "+0.32"
        assert final_snap.lines[0].pv_text == "2. Nf3 d6"
    finally:
        service.shutdown()

    assert protocol.quit_called is True
    assert transport.closed is True
    assert protocol.stopped_count >= 1


def test_mocked_engine_non_destructive_threat_and_check_guard() -> None:
    after_e4 = chess.Board()
    after_e4.push_san("e4")

    threat_board = after_e4.copy(stack=False)
    threat_board.turn = chess.WHITE
    threat_board.ep_square = None
    threat_board.halfmove_clock += 1
    threat_board.fullmove_number += 1

    infos_threat: list[chess.engine.InfoDict] = [
        {
            "multipv": 1,
            "depth": 14,
            "score": chess.engine.PovScore(chess.engine.Cp(120), chess.WHITE),
            "pv": [chess.Move.from_uci("d2d4")],
        }
    ]
    infos_main: list[chess.engine.InfoDict] = [
        {
            "multipv": 1,
            "depth": 20,
            "score": chess.engine.PovScore(chess.engine.Cp(25), chess.WHITE),
            "pv": [chess.Move.from_uci("c7c5"), chess.Move.from_uci("g1f3")],
        }
    ]

    transport = _FakeTransport()
    protocol = _FakeUciProtocol({threat_board.fen(): infos_threat, after_e4.fen(): infos_main})
    snapshots: list[AnalysisSnapshot] = []

    async def fake_opener(_path: str, **_kwargs: Any) -> tuple[_FakeTransport, _FakeUciProtocol]:
        return transport, protocol

    service = EngineService(snapshots.append, opener=fake_opener)
    try:
        service.start_engine(EngineConfig(name="MockFish", path="mock.exe"))
        assert _wait_for(lambda: any(s.status == "idle" for s in snapshots))

        # Bounded threat search runs first, then normal infinite MultiPV resumes on real position.
        service.set_analysis_target(after_e4, show_threat=True, multipv=2, debounce_ms=0)
        assert _wait_for(
            lambda: any(s.status == "analyzing" and s.fen == after_e4.fen() for s in snapshots)
        )

        assert len(protocol.analysis_calls) == 2
        threat_fen, threat_mpv, threat_limit = protocol.analysis_calls[0]
        assert threat_mpv == 1
        assert threat_limit is not None
        parsed_threat = chess.Board(threat_fen)
        assert parsed_threat.turn == chess.WHITE
        assert parsed_threat.ep_square is None

        main_fen, main_mpv, main_limit = protocol.analysis_calls[1]
        assert main_fen == after_e4.fen()
        assert main_mpv == 2
        assert main_limit is None

        threat_snap = next(
            s for s in snapshots if s.status == "threat" and s.threat.status == "ready"
        )
        assert threat_snap.threat.move == chess.Move.from_uci("d2d4")
        assert threat_snap.threat.score_text == "+1.20"

        main_snap = next(s for s in snapshots if s.status == "analyzing")
        assert main_snap.lines[0].pv_moves[0] == chess.Move.from_uci("c7c5")
        assert main_snap.threat.move == chess.Move.from_uci("d2d4")

        # When side to move is in check, threat reports unavailable while main analysis still runs.
        in_check = chess.Board("4r2k/8/8/8/8/8/8/4K3 w - - 0 1")
        protocol.analysis_calls.clear()
        service.set_analysis_target(in_check, show_threat=True, multipv=1, debounce_ms=0)
        assert _wait_for(
            lambda: any(
                s.status == "threat"
                and s.fen == in_check.fen()
                and s.threat.status == "unavailable"
                for s in snapshots
            )
        )
        assert _wait_for(lambda: len(protocol.analysis_calls) == 1)
        assert protocol.analysis_calls[0][0] == in_check.fen()
    finally:
        service.shutdown()


def test_mocked_engine_launch_error_emits_error_snapshot() -> None:
    snapshots: list[AnalysisSnapshot] = []

    async def failing_opener(_path: str, **_kwargs: Any) -> Any:
        raise FileNotFoundError("binary missing")

    service = EngineService(snapshots.append, opener=failing_opener)
    try:
        service.start_engine(EngineConfig(name="Ghost", path="missing.exe"))
        assert _wait_for(lambda: any(s.status == "error" for s in snapshots))
        err = next(s for s in snapshots if s.status == "error")
        assert "Ghost" in err.message
    finally:
        service.shutdown()


def test_engine_panel_columns_clickable_pv_hover_and_overlays(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPoint, QRect, QSize, Qt, QUrl
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication, QHeaderView

    from chess_study.ui.board_preview import compute_popup_position, compute_pv_prefix_board
    from chess_study.ui.board_widget import get_piece_renderers
    from chess_study.ui.engine_panel import MAX_PV_WRAPPED_LINES, EnginePanel, parse_pv_href

    app = QApplication.instance() or QApplication([])
    assert app is not None

    assert parse_pv_href("pv:0:3") == (0, 3)
    assert parse_pv_href("pv:-1:0") is None
    assert parse_pv_href("bad") is None

    screen = QRect(0, 0, 1000, 700)
    pos_left = compute_popup_position(QPoint(700, 350), QSize(224, 248), screen, offset=14)
    assert pos_left.x() == 700 - 224 - 14
    assert pos_left.y() == 350 - 124
    pos_right = compute_popup_position(QPoint(50, 10), QSize(224, 248), screen, offset=14)
    assert pos_right.x() == 64
    assert pos_right.y() == 0
    pos_bottom = compute_popup_position(QPoint(950, 690), QSize(224, 248), screen, offset=14)
    assert pos_bottom.y() == 700 - 248

    pv_moves = (
        chess.Move.from_uci("e2e4"),
        chess.Move.from_uci("e7e5"),
        chess.Move.from_uci("g1f3"),
    )
    prefix_result = compute_pv_prefix_board(chess.Board(), pv_moves, 1)
    assert prefix_result is not None
    prefix_board, prefix_last = prefix_result
    assert prefix_last == chess.Move.from_uci("e7e5")
    assert prefix_board.piece_at(chess.E5) == chess.Piece(chess.PAWN, chess.BLACK)
    assert compute_pv_prefix_board(chess.Board(), pv_moves, 5) is None

    cfg_path = tmp_path / "settings.json"
    panel = EnginePanel(config_path=cfg_path)

    # All 4 dedicated columns are user-adjustable; score column starts wide enough.
    header = panel._table.horizontalHeader()
    for col in range(4):
        assert header.sectionResizeMode(col) == QHeaderView.ResizeMode.Interactive
    assert panel._table.columnWidth(1) >= 70
    assert header.stretchLastSection() is True
    assert panel.show_best_move_arrow is True

    # Preview shares the exact same cached QSvgRenderer instances as BoardWidget.
    assert panel._preview._renderers is get_piece_renderers()
    flags = panel._preview.windowFlags()
    assert bool(flags & Qt.WindowType.ToolTip)
    assert bool(flags & Qt.WindowType.FramelessWindowHint)
    assert bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
    assert panel._preview.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert panel._preview.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    inserted: list[tuple[list[chess.Move], int]] = []
    best_arrows: list[chess.Move | None] = []
    threat_arrows: list[chess.Move | None] = []
    panel.insert_pv_prefix_requested.connect(inserted.append)
    panel.best_move_arrow_changed.connect(best_arrows.append)
    panel.threat_arrow_changed.connect(threat_arrows.append)

    # Simulate running state to verify overlay arrow emission.
    panel._is_running = True
    long_board = chess.Board()
    long_moves: list[chess.Move] = []
    long_tokens: list[str] = []
    for _ in range(18):
        mv = next(iter(long_board.legal_moves))
        long_moves.append(mv)
        long_tokens.append(f"{long_board.fullmove_number}. {long_board.san(mv)}")
        long_board.push(mv)

    sample_line = PvLine(
        multipv=1,
        depth=16,
        seldepth=22,
        nps=850_000,
        nodes=1_000_000,
        time_s=1.2,
        score_cp=40,
        score_mate=None,
        score_text="+0.40",
        pv_moves=pv_moves,
        pv_text="1. e4 e5 2. Nf3",
        pv_tokens=("1. e4", "e5", "2. Nf3"),
    )
    long_line = PvLine(
        multipv=2,
        depth=15,
        seldepth=20,
        nps=850_000,
        nodes=1_000_000,
        time_s=1.2,
        score_cp=-15,
        score_mate=None,
        score_text="-0.15",
        pv_moves=tuple(long_moves),
        pv_text=" ".join(long_tokens),
        pv_tokens=tuple(long_tokens),
    )

    panel.set_board_flipped(True)
    panel._on_snapshot(
        AnalysisSnapshot(
            request_id=0,
            fen=chess.STARTING_FEN,
            lines=(sample_line, long_line),
            status="analyzing",
            engine_name="MockFish",
        )
    )
    assert panel._table.rowCount() == 2
    assert panel._table.item(0, 0).text() == "1"  # type: ignore[union-attr]
    assert panel._table.item(0, 1).text() == "+0.40"  # type: ignore[union-attr]
    assert panel._table.item(0, 2).text() == "16"  # type: ignore[union-attr]
    # Long PV row height is capped at 3 wrapped lines.
    row1_browser = panel._pv_browsers[1]
    max_allowed = row1_browser.fontMetrics().lineSpacing() * MAX_PV_WRAPPED_LINES + 10
    assert panel._table.rowHeight(1) <= max_allowed
    assert best_arrows[-1] == chess.Move.from_uci("e2e4")

    # Toggling Best Move Arrow off clears arrow and persists preference.
    panel._cb_best_arrow.setChecked(False)
    assert best_arrows[-1] is None
    assert load_config(cfg_path).show_best_move_arrow is False
    panel._cb_best_arrow.setChecked(True)
    assert best_arrows[-1] == chess.Move.from_uci("e2e4")

    # Non-destructive Threat update lights up red arrow without clearing MultiPV lines.
    panel._btn_threat.blockSignals(True)
    panel._btn_threat.setChecked(True)
    panel._btn_threat.blockSignals(False)
    panel._on_snapshot(
        AnalysisSnapshot(
            request_id=0,
            fen=chess.STARTING_FEN,
            status="threat",
            engine_name="MockFish",
            threat=ThreatInfo(
                status="ready",
                move=chess.Move.from_uci("d7d5"),
                san="1... d5",
                score_text="-0.80",
            ),
        )
    )
    assert panel._table.rowCount() == 2
    assert threat_arrows[-1] == chess.Move.from_uci("d7d5")
    assert "Threat: 1... d5" in panel._threat_label.text()

    # Main PV moves stay hoverable and clickable even while Show Threat is ON.
    panel._on_anchor_highlighted(QUrl("pv:0:1"))
    assert panel._preview.isVisible() is True
    assert panel._preview._flipped is True
    assert panel._preview._last_move == chess.Move.from_uci("e7e5")
    pix = QPixmap(panel._preview.size())
    panel._preview.render(pix)
    assert not pix.isNull()

    panel._on_anchor_clicked(QUrl("pv:0:1"))
    assert panel._preview.isVisible() is False
    assert inserted == [(list(pv_moves), 1)]

    # Changing position immediately clears preview AND both engine overlay arrows.
    panel._on_anchor_highlighted(QUrl("pv:0:0"))
    after_e4 = chess.Board()
    after_e4.push_san("e4")
    panel.set_position(after_e4)
    assert panel._preview.isVisible() is False
    assert best_arrows[-1] is None
    assert threat_arrows[-1] is None

    # Toggling Threat OFF clears red arrow immediately.
    panel._btn_threat.setChecked(False)
    assert threat_arrows[-1] is None
    panel.shutdown()


@pytest.mark.skipif(
    discover_default_engine_binary() is None and shutil.which("stockfish") is None,
    reason="No local stockfish binary found",
)
def test_stockfish_integration_smoke() -> None:
    binary_path = discover_default_engine_binary()
    binary = str(binary_path) if binary_path is not None else shutil.which("stockfish")
    assert binary is not None
    snapshots: list[AnalysisSnapshot] = []
    service = EngineService(snapshots.append)
    try:
        service.start_engine(EngineConfig(name="Stockfish", path=binary, threads=1, multipv=2))
        service.set_analysis_target(chess.Board(), show_threat=True, multipv=2, debounce_ms=0)
        assert _wait_for(
            lambda: any(s.status == "analyzing" and len(s.lines) >= 2 for s in snapshots),
            timeout=15.0,
        )
        assert any(s.threat.status in ("ready", "unavailable") for s in snapshots)
    finally:
        service.shutdown()
