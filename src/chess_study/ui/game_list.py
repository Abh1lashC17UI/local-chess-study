"""Switcher widget for selecting games inside a loaded multi-game PGN."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from chess_study.core.pgn_io import GameSummary


class GameListWidget(QWidget):
    """Displays parsed games from the active study and emits selection changes.

    Emits :attr:`game_selected` with the zero-based game index when the user
    chooses a different entry in the list.
    """

    game_selected = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the game switcher list widget.

        :param parent: Optional parent Qt widget.
        """
        super().__init__(parent)
        self._header = QLabel("Games (0)", self)
        header_font = self._header.font()
        header_font.setBold(True)
        self._header.setFont(header_font)

        self._list = QListWidget(self)
        self._list.setAlternatingRowColors(True)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list.setWordWrap(False)
        self._list.currentRowChanged.connect(self._on_row_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        layout.addWidget(self._header)
        layout.addWidget(self._list, 1)

    def set_summaries(self, summaries: list[GameSummary], active_index: int) -> None:
        """Repopulate the game list and select *active_index* without emitting signals.

        :param summaries: Display metadata entries for all games in the study.
        :param active_index: Zero-based row to mark selected after refresh.
        """
        self._list.blockSignals(True)
        try:
            self._list.clear()
            self._header.setText(f"Games ({len(summaries)})")
            for summary in summaries:
                text = f"{summary.display_title}\n{summary.display_subtitle}"
                item = QListWidgetItem(text)
                tooltip_lines = [
                    f"{summary.white} vs {summary.black} ({summary.result})",
                    f"Event: {summary.event}",
                    f"Site: {summary.site} | Date: {summary.date} | Round: {summary.round_num}",
                    f"Length: {summary.move_count_label}",
                ]
                if summary.eco:
                    tooltip_lines.append(f"ECO: {summary.eco}")
                if summary.is_custom_start:
                    tooltip_lines.append("Starts from custom FEN")
                if summary.has_variations:
                    tooltip_lines.append("Contains variations")
                if summary.has_errors:
                    tooltip_lines.append("Parsed with PGN warnings")
                item.setToolTip("\n".join(tooltip_lines))
                item.setData(Qt.ItemDataRole.UserRole, summary.index)
                self._list.addItem(item)

            if 0 <= active_index < self._list.count():
                self._list.setCurrentRow(active_index)
        finally:
            self._list.blockSignals(False)

    def set_active_index(self, index: int) -> None:
        """Highlight *index* in the list without emitting :attr:`game_selected`.

        :param index: Zero-based game row index.
        """
        self._list.blockSignals(True)
        try:
            if 0 <= index < self._list.count():
                self._list.setCurrentRow(index)
        finally:
            self._list.blockSignals(False)

    def _on_row_changed(self, row: int) -> None:
        """Emit :attr:`game_selected` when the user selects a valid game row."""
        if row < 0:
            return
        item = self._list.item(row)
        if item is None:
            return
        idx = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(idx, int):
            self.game_selected.emit(idx)
