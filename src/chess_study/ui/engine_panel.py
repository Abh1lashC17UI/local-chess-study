"""Local UCI engine management dialog, MultiPV table with clickable PVs, and overlay controls."""

from __future__ import annotations

import copy
import html
import math
import sys
from collections.abc import Callable
from pathlib import Path

import chess
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QHideEvent, QResizeEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from chess_study.config import (
    MAX_HASH_MB,
    MAX_MULTIPV,
    MIN_HASH_MB,
    MIN_MULTIPV,
    AppConfig,
    EngineConfig,
    default_threads,
    load_config,
    save_config,
    total_cpu_cores,
)
from chess_study.core.engine import (
    AnalysisSnapshot,
    EngineService,
    PvLine,
    ThreatInfo,
    format_pv_tokens,
)
from chess_study.core.engine_discovery import (
    default_engines_dir,
    discover_and_register_engines,
)
from chess_study.ui.pv_preview import PvPreviewPopup, compute_pv_prefix_board

MAX_PV_WRAPPED_LINES = 3
_PV_CELL_VPAD = 6


def _format_nps(nps: int | None) -> str:
    if nps is None or nps <= 0:
        return ""
    if nps >= 1_000_000:
        return f"{nps / 1_000_000:.2f} Mn/s"
    if nps >= 1_000:
        return f"{nps / 1_000:.0f} kn/s"
    return f"{nps} n/s"


def _resolve_line_tokens(line: PvLine, board: chess.Board | None) -> tuple[str, ...]:
    if len(line.pv_tokens) == len(line.pv_moves) and line.pv_tokens:
        return line.pv_tokens
    if board is not None and line.pv_moves:
        _valid, tokens = format_pv_tokens(board, line.pv_moves)
        if len(tokens) == len(line.pv_moves):
            return tokens
    return tuple(move.uci() for move in line.pv_moves)


def render_pv_cell_html(
    line_idx: int,
    tokens: tuple[str, ...],
    *,
    dark_mode: bool = False,
) -> str:
    """Render a single PV move sequence as wrapping HTML with per-move anchor links.

    :param line_idx: Zero-based row index embedded in each ``pv:<line>:<move>`` link.
    :param tokens: Numbered SAN move strings aligned with the line's move sequence.
    :param dark_mode: If ``True``, use light foreground colors suited for dark palettes.
    :returns: HTML fragment suitable for ``QTextBrowser.setHtml()``.
    """
    fg = "#e6e6e6" if dark_mode else "#1f2328"
    links = " ".join(
        f'<a class="mv" href="pv:{line_idx}:{move_idx}">{html.escape(token)}</a>'
        for move_idx, token in enumerate(tokens)
    )
    return (
        "<html><head><style>"
        f"body {{ background: transparent; color: {fg}; font-family: 'Segoe UI', sans-serif; "
        "font-size: 9.5pt; margin: 0px; padding: 0px; }}"
        f"a.mv {{ color: {fg}; text-decoration: none; }}"
        "</style></head><body>"
        f"{links}"
        "</body></html>"
    )


def parse_pv_href(raw: str) -> tuple[int, int] | None:
    """Parse ``pv:<line_idx>:<move_idx>`` into non-negative integer indices.

    :param raw: Raw anchor ``href`` string.
    :returns: Tuple ``(line_idx, move_idx)``, or ``None`` if *raw* is malformed.
    """
    if not raw.startswith("pv:"):
        return None
    parts = raw.split(":")
    if len(parts) != 3:
        return None
    try:
        line_idx = int(parts[1])
        move_idx = int(parts[2])
    except ValueError:
        return None
    if line_idx < 0 or move_idx < 0:
        return None
    return (line_idx, move_idx)


def _index_anchor_spans(browser: QTextBrowser) -> dict[str, tuple[int, int]]:
    """Collect document character spans for all ``pv:`` anchor links inside *browser*."""
    spans: dict[str, tuple[int, int]] = {}
    doc = browser.document()
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            if fragment.isValid():
                href = fragment.charFormat().anchorHref()
                if href.startswith("pv:"):
                    start = fragment.position()
                    end = start + fragment.length()
                    if href in spans:
                        spans[href] = (spans[href][0], end)
                    else:
                        spans[href] = (start, end)
            it += 1
        block = block.next()
    return spans


class _ViewportLeaveFilter(QObject):
    """Hide floating preview immediately when cursor leaves a PV cell viewport."""

    def __init__(self, on_leave: Callable[[], None], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._on_leave = on_leave

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Leave:
            self._on_leave()
        return super().eventFilter(watched, event)


class EngineManagerDialog(QDialog):
    """Dialog for adding, editing, and removing local UCI engine configurations."""

    def __init__(
        self,
        config: AppConfig,
        parent: QWidget | None = None,
        *,
        engines_dir: Path | None = None,
    ) -> None:
        """Initialize the engine manager dialog from a deep copy of *config*.

        :param config: Existing application configuration to edit.
        :param parent: Optional parent Qt widget.
        :param engines_dir: Default directory opened by the binary browser.
        """
        super().__init__(parent)
        self.setWindowTitle("Manage Local UCI Engines")
        self.resize(620, 360)

        self._engines_dir = default_engines_dir() if engines_dir is None else engines_dir
        self._config = copy.deepcopy(config).sanitized()
        self._loading_form = False

        self._list = QListWidget(self)
        self._list.currentRowChanged.connect(self._on_row_changed)

        self._btn_add = QPushButton("Add", self)
        self._btn_remove = QPushButton("Remove", self)
        self._btn_add.clicked.connect(self._on_add)
        self._btn_remove.clicked.connect(self._on_remove)

        list_btns = QHBoxLayout()
        list_btns.addWidget(self._btn_add)
        list_btns.addWidget(self._btn_remove)

        left_layout = QVBoxLayout()
        left_layout.addWidget(self._list, 1)
        left_layout.addLayout(list_btns)

        self._name_edit = QLineEdit(self)
        self._path_edit = QLineEdit(self)
        self._btn_browse = QPushButton("Browse...", self)
        self._btn_browse.clicked.connect(self._on_browse)

        path_row = QHBoxLayout()
        path_row.addWidget(self._path_edit, 1)
        path_row.addWidget(self._btn_browse)

        self._threads_spin = QSpinBox(self)
        self._threads_spin.setRange(1, total_cpu_cores())
        self._threads_spin.setToolTip(
            f"Detected {total_cpu_cores()} logical core(s). "
            f"Default ({default_threads()}) leaves headroom for the UI."
        )

        self._hash_spin = QSpinBox(self)
        self._hash_spin.setRange(MIN_HASH_MB, MAX_HASH_MB)
        self._hash_spin.setSingleStep(64)
        self._hash_spin.setSuffix(" MB")

        self._multipv_spin = QSpinBox(self)
        self._multipv_spin.setRange(MIN_MULTIPV, MAX_MULTIPV)

        self._warning_label = QLabel("", self)
        self._warning_label.setWordWrap(True)
        self._warning_label.setStyleSheet("color: #b45309;")

        form = QFormLayout()
        form.addRow("Name:", self._name_edit)
        form.addRow("Binary:", path_row)
        form.addRow("Threads:", self._threads_spin)
        form.addRow("Hash:", self._hash_spin)
        form.addRow("MultiPV:", self._multipv_spin)
        form.addRow("", self._warning_label)

        self._name_edit.textChanged.connect(self._sync_current_from_form)
        self._path_edit.textChanged.connect(self._sync_current_from_form)
        self._threads_spin.valueChanged.connect(self._sync_current_from_form)
        self._hash_spin.valueChanged.connect(self._sync_current_from_form)
        self._multipv_spin.valueChanged.connect(self._sync_current_from_form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)

        body = QHBoxLayout()
        body.addLayout(left_layout, 1)
        body.addLayout(form, 2)

        root = QVBoxLayout(self)
        root.addLayout(body, 1)
        root.addWidget(buttons)

        self._populate_list()

    def result_config(self) -> AppConfig:
        """Return the sanitized edited configuration.

        :returns: Normalized :class:`AppConfig` ready for persistence.
        """
        return self._config.sanitized()

    def _populate_list(self, select_row: int = 0) -> None:
        self._list.blockSignals(True)
        try:
            self._list.clear()
            for engine in self._config.engines:
                label = engine.name or Path(engine.path).stem or "New Engine"
                self._list.addItem(label)
            if self._config.engines:
                clamped = max(0, min(select_row, len(self._config.engines) - 1))
                self._list.setCurrentRow(clamped)
        finally:
            self._list.blockSignals(False)
        self._on_row_changed(self._list.currentRow())

    def _set_form_enabled(self, enabled: bool) -> None:
        self._name_edit.setEnabled(enabled)
        self._path_edit.setEnabled(enabled)
        self._btn_browse.setEnabled(enabled)
        self._threads_spin.setEnabled(enabled)
        self._hash_spin.setEnabled(enabled)
        self._multipv_spin.setEnabled(enabled)
        self._btn_remove.setEnabled(enabled)

    def _on_row_changed(self, row: int) -> None:
        has_row = 0 <= row < len(self._config.engines)
        self._set_form_enabled(has_row)
        self._loading_form = True
        try:
            if has_row:
                eng = self._config.engines[row]
                self._name_edit.setText(eng.name)
                self._path_edit.setText(eng.path)
                self._threads_spin.setValue(eng.threads)
                self._hash_spin.setValue(eng.hash_mb)
                self._multipv_spin.setValue(eng.multipv)
                self._update_path_warning(eng.path)
            else:
                self._name_edit.clear()
                self._path_edit.clear()
                self._threads_spin.setValue(default_threads())
                self._hash_spin.setValue(128)
                self._multipv_spin.setValue(3)
                self._warning_label.clear()
        finally:
            self._loading_form = False

    def _update_path_warning(self, path_text: str) -> None:
        cleaned = path_text.strip()
        if not cleaned:
            self._warning_label.setText("Specify a local UCI executable path.")
        elif not Path(cleaned).exists():
            self._warning_label.setText("Path does not exist on disk yet.")
        else:
            self._warning_label.clear()

    def _sync_current_from_form(self) -> None:
        if self._loading_form:
            return
        row = self._list.currentRow()
        if not (0 <= row < len(self._config.engines)):
            return
        eng = self._config.engines[row]
        eng.name = self._name_edit.text().strip()
        eng.path = self._path_edit.text().strip()
        eng.threads = self._threads_spin.value()
        eng.hash_mb = self._hash_spin.value()
        eng.multipv = self._multipv_spin.value()
        self._update_path_warning(eng.path)
        item = self._list.item(row)
        if item is not None:
            item.setText(eng.name or Path(eng.path).stem or "New Engine")

    def _on_add(self) -> None:
        eng = EngineConfig(name="Stockfish", path="")
        self._config.engines.append(eng)
        if self._config.active_engine_id is None:
            self._config.active_engine_id = eng.id
        self._populate_list(select_row=len(self._config.engines) - 1)
        self._name_edit.setFocus()

    def _on_remove(self) -> None:
        row = self._list.currentRow()
        if not (0 <= row < len(self._config.engines)):
            return
        removed = self._config.engines[row]
        self._config.remove_engine(removed.id)
        self._populate_list(select_row=row)

    def _on_browse(self) -> None:
        flt = "Executables (*.exe);;All Files (*)" if sys.platform == "win32" else "All Files (*)"
        current = self._path_edit.text().strip()
        if current and Path(current).exists():
            start = str(Path(current).parent)
        elif self._engines_dir.is_dir():
            start = str(self._engines_dir)
        else:
            start = str(self._engines_dir.parent)
        file_path, _ = QFileDialog.getOpenFileName(self, "Select UCI Engine Binary", start, flt)
        if file_path:
            self._path_edit.setText(file_path)
            if not self._name_edit.text().strip() or self._name_edit.text().strip() == "Stockfish":
                self._name_edit.setText(Path(file_path).stem)

    def _on_accept(self) -> None:
        for idx, eng in enumerate(self._config.engines):
            if not eng.path.strip():
                self._list.setCurrentRow(idx)
                QMessageBox.warning(
                    self,
                    "Missing Binary Path",
                    "Each engine entry must specify a local executable path (or remove it).",
                )
                return
        self.accept()


class EnginePanel(QWidget):
    """UI panel controlling local UCI analysis, columnar clickable PVs, and overlay arrows.

    Emits :attr:`insert_pv_prefix_requested`, :attr:`best_move_arrow_changed`,
    and :attr:`threat_arrow_changed`.
    """

    insert_pv_prefix_requested = Signal(object)  # tuple[list[chess.Move], int]
    best_move_arrow_changed = Signal(object)  # chess.Move | None
    threat_arrow_changed = Signal(object)  # chess.Move | None
    _snapshot_received = Signal(object)
    _viewport_left = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        config_path: Path | None = None,
        service: EngineService | None = None,
        auto_discover_default: bool | None = None,
        engines_dir: Path | None = None,
        engine_probe: Callable[[Path], str | None] | None = None,
    ) -> None:
        """Initialize engine controls, MultiPV table, preview popup, and config.

        :param parent: Optional parent Qt widget.
        :param config_path: Optional override path for JSON settings (useful in tests).
        :param service: Optional pre-built :class:`EngineService` instance.
        :param auto_discover_default: Controls automatic ``Engines/`` scanning on startup.
            Defaults to ``True`` when *config_path* is ``None``.
        :param engines_dir: Optional directory overriding :func:`default_engines_dir`.
        :param engine_probe: Optional callable overriding the UCI handshake probe in tests.
        """
        super().__init__(parent)
        self._config_path = config_path
        self._engines_dir = default_engines_dir() if engines_dir is None else engines_dir
        self._engine_probe = engine_probe
        self._config = load_config(config_path)
        should_discover = (
            (config_path is None) if auto_discover_default is None else auto_discover_default
        )
        self._service = (
            service if service is not None else EngineService(self._snapshot_received.emit)
        )
        self._snapshot_received.connect(self._on_snapshot)
        self._viewport_left.connect(self._hide_preview)

        self._current_board = chess.Board()
        self._snapshot_board: chess.Board | None = None
        self._is_running = False
        self._board_flipped = False
        self._latest_lines: list[PvLine] = []
        self._latest_engine_name = ""
        self._latest_request_id = 0
        self._threat_info = ThreatInfo(status="off")
        self._pv_browsers: list[QTextBrowser] = []
        self._anchor_spans_by_row: list[dict[str, tuple[int, int]]] = []
        self._leave_filters: list[_ViewportLeaveFilter] = []
        self._hovered_row = -1
        self._hovered_href = ""

        self._last_emitted_best: chess.Move | None = None
        self._last_emitted_threat: chess.Move | None = None

        self._preview = PvPreviewPopup(self)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(6)
        title = QLabel("Engine", self)
        title_font = title.font()
        title_font.setBold(True)
        title.setFont(title_font)

        self._engine_combo = QComboBox(self)
        self._engine_combo.currentIndexChanged.connect(self._on_engine_combo_changed)
        self._btn_rescan = QPushButton("Rescan", self)
        self._btn_rescan.setToolTip("Scan Engines/ folder for newly added UCI engines")
        self._btn_rescan.clicked.connect(self.rescan_engines)
        self._btn_manage = QPushButton("Manage...", self)
        self._btn_manage.clicked.connect(self._on_manage_engines)

        header_row.addWidget(title)
        header_row.addWidget(self._engine_combo, 1)
        header_row.addWidget(self._btn_rescan)
        header_row.addWidget(self._btn_manage)

        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(6)

        self._btn_toggle = QPushButton("Start", self)
        self._btn_toggle.setCheckable(True)
        self._btn_toggle.setToolTip("Start or stop engine analysis (Space)")
        self._btn_toggle.clicked.connect(self._on_toggle_clicked)

        mpv_label = QLabel("Lines:", self)
        self._multipv_spin = QSpinBox(self)
        self._multipv_spin.setRange(MIN_MULTIPV, MAX_MULTIPV)
        self._multipv_spin.setToolTip("Number of MultiPV lines (1-5)")
        self._multipv_spin.valueChanged.connect(self._on_multipv_changed)

        self._btn_threat = QPushButton("Threat", self)
        self._btn_threat.setCheckable(True)
        self._btn_threat.setToolTip(
            "Show opponent's top threat as a red arrow without replacing main lines (T)"
        )
        self._btn_threat.toggled.connect(self._on_threat_toggled)

        self._cb_best_arrow = QCheckBox("Best Move Arrow", self)
        self._cb_best_arrow.setChecked(self._config.show_best_move_arrow)
        self._cb_best_arrow.setToolTip("Draw a dark-green arrow for the top engine move")
        self._cb_best_arrow.toggled.connect(self._on_best_arrow_toggled)

        self._perspective_combo = QComboBox(self)
        self._perspective_combo.addItem("White POV", True)
        self._perspective_combo.addItem("Side POV", False)
        self._perspective_combo.setToolTip("Evaluation score perspective")
        self._perspective_combo.setCurrentIndex(0 if self._config.score_from_white else 1)
        self._perspective_combo.currentIndexChanged.connect(self._on_perspective_changed)

        controls_row.addWidget(self._btn_toggle)
        controls_row.addWidget(mpv_label)
        controls_row.addWidget(self._multipv_spin)
        controls_row.addWidget(self._btn_threat)
        controls_row.addWidget(self._cb_best_arrow)
        controls_row.addWidget(self._perspective_combo)
        controls_row.addStretch(1)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)
        self._banner = QLabel("Idle — configure a local UCI engine to begin.", self)
        self._banner.setWordWrap(True)
        self._threat_label = QLabel("", self)
        self._threat_label.setVisible(False)
        status_row.addWidget(self._banner, 1)
        status_row.addWidget(self._threat_label)

        self._table = QTableWidget(0, 4, self)
        self._table.setHorizontalHeaderLabels(["#", "Score", "Depth", "Principal Variation"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.verticalHeader().setVisible(False)
        self._table.setAlternatingRowColors(True)
        self._table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._table.verticalScrollBar().valueChanged.connect(self._hide_preview)
        header = self._table.horizontalHeader()
        header.setMinimumSectionSize(32)
        for col in range(4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        self._table.setColumnWidth(0, 36)
        self._table.setColumnWidth(1, 76)
        self._table.setColumnWidth(2, 54)
        self._table.setColumnWidth(3, 300)
        header.sectionResized.connect(self._on_header_resized)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(5)
        layout.addLayout(header_row)
        layout.addLayout(controls_row)
        layout.addLayout(status_row)
        layout.addWidget(self._table, 1)

        if should_discover:
            result = discover_and_register_engines(
                self._config,
                engines_dir=self._engines_dir,
                probe=self._engine_probe,
            )
            if result.changed:
                self._save_config_safely()
        self._refresh_engine_combo()

    @property
    def is_running(self) -> bool:
        """Whether engine analysis is currently enabled.

        :returns: ``True`` while an engine session is active.
        """
        return self._is_running

    @property
    def is_threat_mode(self) -> bool:
        """Whether non-destructive Show Threat mode is toggled on.

        :returns: ``True`` if the Threat button is checked.
        """
        return self._btn_threat.isChecked()

    @property
    def show_best_move_arrow(self) -> bool:
        """Whether the dark-green best-move overlay arrow is enabled.

        :returns: ``True`` if the Best Move Arrow checkbox is checked.
        """
        return self._cb_best_arrow.isChecked()

    def set_board_flipped(self, flipped: bool) -> None:
        """Keep the floating hover preview mini-board oriented with the main board.

        :param flipped: ``True`` when Black is at the bottom.
        """
        self._board_flipped = flipped
        self._preview.set_flipped(flipped)

    def set_position(self, board: chess.Board) -> None:
        """Update the target position analyzed by the engine.

        Clears hover preview and transient overlay arrows immediately when the
        FEN changes, then schedules debounced analysis if the engine is running.

        :param board: Current study position.
        """
        previous_fen = self._current_board.fen()
        self._current_board = board.copy(stack=False)
        if self._current_board.fen() != previous_fen:
            self._hide_preview()
            # Clear transient overlay arrows immediately until fresh analysis arrives.
            self._emit_best_arrow(None)
            self._emit_threat_arrow(None)
            self._threat_info = ThreatInfo(status="off")
            self._update_threat_label()
            self._snapshot_board = None
        if self._is_running:
            self._submit_current_target()

    def toggle_engine(self) -> None:
        """Toggle engine analysis on or off."""
        if self._is_running:
            self._stop_analysis()
        else:
            self._start_analysis()

    def toggle_threat(self) -> None:
        """Toggle non-destructive Show Threat mode."""
        self._btn_threat.setChecked(not self._btn_threat.isChecked())

    def shutdown(self) -> None:
        """Cleanly terminate any active engine subprocess and worker thread."""
        self._hide_preview()
        self._emit_best_arrow(None)
        self._emit_threat_arrow(None)
        self._is_running = False
        self._service.shutdown()

    def hideEvent(self, event: QHideEvent) -> None:
        self._hide_preview()
        super().hideEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._refit_all_row_heights()

    def _is_dark_palette(self) -> bool:
        return self.palette().base().color().lightness() < 128

    def _save_config_safely(self) -> None:
        try:
            save_config(self._config, self._config_path)
        except OSError as exc:
            self._set_banner(f"Could not save settings: {exc}", kind="error")

    def _emit_best_arrow(self, move: chess.Move | None) -> None:
        if move == self._last_emitted_best:
            return
        self._last_emitted_best = move
        self.best_move_arrow_changed.emit(move)

    def _emit_threat_arrow(self, move: chess.Move | None) -> None:
        if move == self._last_emitted_threat:
            return
        self._last_emitted_threat = move
        self.threat_arrow_changed.emit(move)

    def _sync_best_arrow(self) -> None:
        if (
            not self._is_running
            or not self._cb_best_arrow.isChecked()
            or not self._latest_lines
            or self._snapshot_board is None
            or self._snapshot_board.fen() != self._current_board.fen()
        ):
            self._emit_best_arrow(None)
            return
        top = self._latest_lines[0]
        if top.pv_moves and top.pv_moves[0] in self._current_board.legal_moves:
            self._emit_best_arrow(top.pv_moves[0])
        else:
            self._emit_best_arrow(None)

    def _sync_threat_arrow(self) -> None:
        if (
            not self._is_running
            or not self._btn_threat.isChecked()
            or self._threat_info.status != "ready"
            or self._threat_info.move is None
        ):
            self._emit_threat_arrow(None)
            return
        self._emit_threat_arrow(self._threat_info.move)

    def _update_threat_label(self) -> None:
        if not self._btn_threat.isChecked() or self._threat_info.status == "off":
            self._threat_label.setText("")
            self._threat_label.setVisible(False)
            return

        info = self._threat_info
        if info.status == "ready" and info.san:
            score_part = f" ({info.score_text})" if info.score_text else ""
            text = f"Threat: {info.san}{score_part}"
            style = (
                "background-color: #fee2e2; color: #991b1b; font-weight: 600; "
                "padding: 2px 6px; border: 1px solid #ef4444; border-radius: 3px;"
            )
        elif info.status == "pending":
            text = "Checking threat..."
            style = (
                "background-color: #fff3cd; color: #7c2d12; font-weight: 500; "
                "padding: 2px 6px; border: 1px solid #f59e0b; border-radius: 3px;"
            )
        elif info.status in ("unavailable", "error"):
            text = info.message or "Threat N/A"
            style = (
                "background-color: #fff3cd; color: #7c2d12; font-weight: 500; "
                "padding: 2px 6px; border: 1px solid #f59e0b; border-radius: 3px;"
            )
        else:
            text = "Threat ON"
            style = "padding: 2px 4px; color: #7c2d12;"

        self._threat_label.setText(text)
        self._threat_label.setStyleSheet(style)
        self._threat_label.setVisible(True)

    def rescan_engines(self) -> int:
        """Rescan ``Engines/`` for new UCI binaries and refresh the engine picker.

        :returns: Number of newly registered engines.
        """
        result = discover_and_register_engines(
            self._config,
            engines_dir=self._engines_dir,
            probe=self._engine_probe,
        )
        if result.changed:
            self._save_config_safely()
        self._refresh_engine_combo()
        if result.added:
            names = ", ".join(eng.name for eng in result.added)
            self._set_banner(f"Found {len(result.added)} new engine(s): {names}", kind="idle")
        elif not self._config.engines:
            self._set_banner(
                "No UCI engine configured — place one in Engines/ or click Manage... to add one.",
                kind="idle",
            )
        return len(result.added)

    def _refresh_engine_combo(self) -> None:
        self._engine_combo.blockSignals(True)
        try:
            self._engine_combo.clear()
            if not self._config.engines:
                self._engine_combo.addItem("No engines configured", None)
                self._engine_combo.setEnabled(False)
                self._multipv_spin.blockSignals(True)
                self._multipv_spin.setValue(3)
                self._multipv_spin.blockSignals(False)
                self._set_banner(
                    "No UCI engine configured — place one in Engines/ or click Manage... "
                    "to add one.",
                    kind="idle",
                )
                return

            self._engine_combo.setEnabled(True)
            active = self._config.active_engine()
            selected_idx = 0
            for idx, engine in enumerate(self._config.engines):
                self._engine_combo.addItem(engine.name, engine.id)
                if active is not None and engine.id == active.id:
                    selected_idx = idx
            self._engine_combo.setCurrentIndex(selected_idx)
            if active is not None:
                self._multipv_spin.blockSignals(True)
                self._multipv_spin.setValue(active.multipv)
                self._multipv_spin.blockSignals(False)
                if not self._is_running:
                    self._set_banner(f"Ready — {active.name}", kind="idle")
        finally:
            self._engine_combo.blockSignals(False)

    def _on_manage_engines(self) -> None:
        self._hide_preview()
        dialog = EngineManagerDialog(self._config, self, engines_dir=self._engines_dir)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        previous_id = self._config.active_engine_id
        self._config = dialog.result_config()
        self._save_config_safely()
        self._refresh_engine_combo()

        active = self._config.active_engine()
        if self._is_running:
            if active is None:
                self._stop_analysis()
            elif active.id != previous_id:
                self._service.start_engine(active)
                self._submit_current_target()
            else:
                self._service.reconfigure(active)

    def _on_engine_combo_changed(self, index: int) -> None:
        engine_id = self._engine_combo.itemData(index)
        if not isinstance(engine_id, str):
            return
        self._hide_preview()
        self._config.active_engine_id = engine_id
        self._save_config_safely()
        active = self._config.active_engine()
        if active is not None:
            self._multipv_spin.blockSignals(True)
            self._multipv_spin.setValue(active.multipv)
            self._multipv_spin.blockSignals(False)
            if self._is_running:
                self._service.start_engine(active)
                self._submit_current_target()
            else:
                self._set_banner(f"Ready — {active.name}", kind="idle")

    def _on_toggle_clicked(self, checked: bool) -> None:
        if checked:
            self._start_analysis()
        else:
            self._stop_analysis()

    def _start_analysis(self) -> None:
        active = self._config.active_engine()
        if active is None:
            self._btn_toggle.setChecked(False)
            self._on_manage_engines()
            active = self._config.active_engine()
            if active is None:
                return
        self._is_running = True
        self._btn_toggle.setChecked(True)
        self._btn_toggle.setText("Stop")
        self._clear_lines()
        self._service.start_engine(active)
        self._submit_current_target()

    def _stop_analysis(self) -> None:
        self._is_running = False
        self._btn_toggle.setChecked(False)
        self._btn_toggle.setText("Start")
        self._latest_request_id = 0
        self._threat_info = ThreatInfo(status="off")
        self._clear_lines()
        self._emit_best_arrow(None)
        self._emit_threat_arrow(None)
        self._update_threat_label()
        self._service.stop_engine()

    def _on_multipv_changed(self, value: int) -> None:
        active = self._config.active_engine()
        if active is not None:
            active.multipv = value
            self._save_config_safely()
        if self._is_running:
            self._submit_current_target()

    def _on_best_arrow_toggled(self, checked: bool) -> None:
        self._config.show_best_move_arrow = checked
        self._save_config_safely()
        self._sync_best_arrow()

    def _on_threat_toggled(self, checked: bool) -> None:
        if not checked:
            self._threat_info = ThreatInfo(status="off")
            self._emit_threat_arrow(None)
            self._update_threat_label()
            if self._is_running:
                self._submit_current_target(debounce_ms=0)
            return

        if self._is_running:
            # Non-destructive: keep main PV lines visible while checking the threat.
            self._threat_info = ThreatInfo(status="pending", message="Checking threat...")
            self._update_threat_label()
            self._submit_current_target(debounce_ms=0)
        else:
            self._threat_info = ThreatInfo(status="pending", message="Threat ON (start engine)")
            self._update_threat_label()

    def _on_perspective_changed(self, _index: int) -> None:
        data = self._perspective_combo.currentData()
        self._config.score_from_white = bool(data)
        self._save_config_safely()
        if self._is_running:
            self._submit_current_target(debounce_ms=0)

    def _submit_current_target(self, *, debounce_ms: int | None = None) -> None:
        delay = self._config.debounce_ms if debounce_ms is None else debounce_ms
        req_id = self._service.set_analysis_target(
            self._current_board,
            show_threat=self._btn_threat.isChecked(),
            multipv=self._multipv_spin.value(),
            score_from_white=bool(self._perspective_combo.currentData()),
            debounce_ms=delay,
        )
        self._latest_request_id = req_id

    def _clear_lines(self) -> None:
        self._hide_preview()
        self._latest_lines = []
        self._snapshot_board = None
        self._anchor_spans_by_row = []
        self._pv_browsers = []
        self._leave_filters = []
        self._table.setRowCount(0)
        self._emit_best_arrow(None)

    def _set_banner(self, text: str, *, kind: str) -> None:
        self._banner.setText(text)
        if kind == "error":
            self._banner.setStyleSheet(
                "background-color: #fee2e2; color: #991b1b; font-weight: 600; "
                "padding: 4px 6px; border: 1px solid #ef4444; border-radius: 3px;"
            )
        else:
            self._banner.setStyleSheet("padding: 2px 4px;")

    def _on_snapshot(self, snapshot: object) -> None:
        if not isinstance(snapshot, AnalysisSnapshot):
            return
        if self._latest_request_id and snapshot.request_id < self._latest_request_id:
            return

        if snapshot.status == "error":
            self._clear_lines()
            self._threat_info = ThreatInfo(status="off")
            self._emit_threat_arrow(None)
            self._update_threat_label()
            self._set_banner(snapshot.message, kind="error")
            self._is_running = False
            self._btn_toggle.setChecked(False)
            self._btn_toggle.setText("Start")
            return

        if snapshot.status == "threat":
            # Non-destructive threat-only update: never clears main MultiPV lines.
            if not self._btn_threat.isChecked():
                self._threat_info = ThreatInfo(status="off")
                self._emit_threat_arrow(None)
            elif snapshot.fen == self._current_board.fen():
                self._threat_info = snapshot.threat
                self._sync_threat_arrow()
            self._update_threat_label()
            return

        if snapshot.status == "unavailable":
            self._clear_lines()
            if self._btn_threat.isChecked():
                self._threat_info = snapshot.threat
                self._sync_threat_arrow()
            self._update_threat_label()
            self._set_banner(snapshot.message, kind="idle")
            return

        if snapshot.status in ("stopped", "idle", "starting"):
            if snapshot.status == "stopped":
                self._clear_lines()
                self._emit_threat_arrow(None)
            self._set_banner(snapshot.message or snapshot.status.capitalize(), kind="idle")
            return

        # Analyzing snapshot: ignore stale FEN lines.
        if snapshot.fen and snapshot.fen != self._current_board.fen():
            return

        try:
            snap_board = (
                chess.Board(snapshot.fen)
                if snapshot.fen
                else self._current_board.copy(stack=False)
            )
        except ValueError:
            snap_board = self._current_board.copy(stack=False)

        self._snapshot_board = snap_board
        self._latest_engine_name = snapshot.engine_name or self._latest_engine_name
        if self._btn_threat.isChecked() and snapshot.threat.status != "off":
            self._threat_info = snapshot.threat
            self._sync_threat_arrow()
            self._update_threat_label()

        self._populate_lines(snapshot.lines, snap_board)
        self._sync_best_arrow()

        pov_label = "White POV" if self._config.score_from_white else "Side POV"
        if snapshot.lines:
            top = snapshot.lines[0]
            stats = [f"Depth {top.depth}"]
            nps_str = _format_nps(top.nps)
            if nps_str:
                stats.append(nps_str)
            stats_text = " · ".join(stats)
        else:
            stats_text = "Analyzing..."
        name = self._latest_engine_name or "Engine"
        self._set_banner(f"{name} · {pov_label} · {stats_text}", kind="idle")

    def _create_pv_browser(self) -> QTextBrowser:
        browser = QTextBrowser(self._table)
        browser.setFrameShape(QFrame.Shape.NoFrame)
        browser.setOpenLinks(False)
        browser.setOpenExternalLinks(False)
        browser.setMouseTracking(True)
        browser.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        browser.setStyleSheet("QTextBrowser { background: transparent; padding: 1px 3px; }")
        browser.document().setDocumentMargin(1.0)
        browser.setToolTip(
            "Hover a move to preview its position; click a move to insert up to that move."
        )
        browser.anchorClicked.connect(self._on_anchor_clicked)
        browser.highlighted.connect(self._on_anchor_highlighted)
        leave_filter = _ViewportLeaveFilter(self._viewport_left.emit, browser)
        browser.viewport().installEventFilter(leave_filter)
        self._leave_filters.append(leave_filter)
        return browser

    def _fit_row_height(self, row: int) -> None:
        if not (0 <= row < len(self._pv_browsers)):
            return
        browser = self._pv_browsers[row]
        col_width = max(40, self._table.columnWidth(3) - 10)
        doc = browser.document()
        doc.setTextWidth(float(col_width))
        line_h = max(14, browser.fontMetrics().lineSpacing())
        min_h = line_h + _PV_CELL_VPAD
        max_h = line_h * MAX_PV_WRAPPED_LINES + _PV_CELL_VPAD
        doc_h = math.ceil(doc.size().height()) + _PV_CELL_VPAD
        self._table.setRowHeight(row, max(min_h, min(doc_h, max_h)))

    def _refit_all_row_heights(self) -> None:
        for row in range(len(self._pv_browsers)):
            self._fit_row_height(row)

    def _on_header_resized(self, logical_index: int, _old: int, _new: int) -> None:
        if logical_index == 3:
            self._refit_all_row_heights()

    def _ensure_row_count(self, count: int) -> None:
        current = self._table.rowCount()
        if count == current:
            return
        if count < current:
            self._table.setRowCount(count)
            self._pv_browsers = self._pv_browsers[:count]
            self._anchor_spans_by_row = self._anchor_spans_by_row[:count]
            self._leave_filters = self._leave_filters[:count]
            if self._hovered_row >= count:
                self._hide_preview()
            return

        self._table.setRowCount(count)
        for row in range(current, count):
            browser = self._create_pv_browser()
            self._table.setCellWidget(row, 3, browser)
            self._pv_browsers.append(browser)
            self._anchor_spans_by_row.append({})

    def _populate_lines(self, lines: tuple[PvLine, ...], snap_board: chess.Board) -> None:
        self._latest_lines = list(lines)
        self._ensure_row_count(len(lines))
        dark_mode = self._is_dark_palette()

        for row, line in enumerate(lines):
            idx_item = self._table.item(row, 0)
            if idx_item is None:
                idx_item = QTableWidgetItem()
                idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row, 0, idx_item)
            idx_item.setText(str(line.multipv))

            score_item = self._table.item(row, 1)
            if score_item is None:
                score_item = QTableWidgetItem()
                score_item.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                self._table.setItem(row, 1, score_item)
            score_item.setText(line.score_text)
            if (line.score_mate is not None and line.score_mate > 0) or (
                line.score_cp is not None and line.score_cp > 0
            ):
                score_item.setForeground(QColor("#6ee7b7" if dark_mode else "#116329"))
            elif (line.score_mate is not None and line.score_mate < 0) or (
                line.score_cp is not None and line.score_cp < 0
            ):
                score_item.setForeground(QColor("#fca5a5" if dark_mode else "#a40e26"))
            else:
                score_item.setForeground(self.palette().color(self.foregroundRole()))

            depth_item = self._table.item(row, 2)
            if depth_item is None:
                depth_item = QTableWidgetItem()
                depth_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row, 2, depth_item)
            depth_item.setText(str(line.depth))

            tokens = _resolve_line_tokens(line, snap_board)
            browser = self._pv_browsers[row]
            browser.setHtml(render_pv_cell_html(row, tokens, dark_mode=dark_mode))
            self._anchor_spans_by_row[row] = _index_anchor_spans(browser)
            self._fit_row_height(row)

        if self._hovered_href and not self._show_preview_for_href(self._hovered_href):
            self._hide_preview()

    def _clear_all_extra_selections(self) -> None:
        for browser in self._pv_browsers:
            browser.setExtraSelections([])

    def _apply_hover_highlight(self, row: int, href: str) -> None:
        self._clear_all_extra_selections()
        if not (0 <= row < len(self._pv_browsers)):
            return
        span = self._anchor_spans_by_row[row].get(href)
        if span is None:
            return
        browser = self._pv_browsers[row]
        start, end = span
        cursor = browser.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)

        fmt = QTextCharFormat()
        bg = QColor("#2d5a88") if self._is_dark_palette() else QColor("#cfe5ff")
        fg = QColor("#ffffff") if self._is_dark_palette() else QColor("#0b2e59")
        fmt.setBackground(bg)
        fmt.setForeground(fg)

        sel = QTextEdit.ExtraSelection()
        sel.cursor = cursor
        sel.format = fmt
        browser.setExtraSelections([sel])

    def _show_preview_for_href(self, href: str) -> bool:
        parsed = parse_pv_href(href)
        if parsed is None or self._snapshot_board is None:
            return False
        line_idx, move_idx = parsed
        if not (0 <= line_idx < len(self._latest_lines)):
            return False
        line = self._latest_lines[line_idx]
        result = compute_pv_prefix_board(self._snapshot_board, line.pv_moves, move_idx)
        if result is None:
            return False
        preview_board, last_move = result

        tokens = _resolve_line_tokens(line, self._snapshot_board)
        caption = tokens[move_idx] if move_idx < len(tokens) else last_move.uci()
        self._hovered_row = line_idx
        self._apply_hover_highlight(line_idx, href)

        cursor_pos = QCursor.pos()
        panel_left = self._table.mapToGlobal(QPoint(0, 0)).x()
        anchor_pos = QPoint(panel_left, cursor_pos.y())
        self._preview.show_position(
            preview_board,
            last_move=last_move,
            caption=f"PV #{line.multipv}: {caption}",
            flipped=self._board_flipped,
            anchor_pos=anchor_pos,
        )
        return True

    def _hide_preview(self) -> None:
        self._hovered_row = -1
        self._hovered_href = ""
        self._clear_all_extra_selections()
        if self._preview.isVisible():
            self._preview.hide()

    def _on_anchor_highlighted(self, url: QUrl) -> None:
        href = url.toString()
        if not href:
            self._hide_preview()
            return
        self._hovered_href = href
        if not self._show_preview_for_href(href):
            self._hide_preview()

    def _on_anchor_clicked(self, url: QUrl) -> None:
        href = url.toString()
        self._hide_preview()
        parsed = parse_pv_href(href)
        if parsed is None:
            return
        line_idx, move_idx = parsed
        if not (0 <= line_idx < len(self._latest_lines)):
            return
        line = self._latest_lines[line_idx]
        if move_idx < len(line.pv_moves):
            self.insert_pv_prefix_requested.emit((list(line.pv_moves), move_idx))
