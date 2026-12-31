"""Main application window coordinating games, vector board, move tree, and engine."""

from __future__ import annotations

from pathlib import Path

import chess
import chess.pgn
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import QAction, QCloseEvent, QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QStatusBar,
    QTextEdit,
    QToolBar,
)

from chess_study.core.annotations import NodeAnnotations
from chess_study.core.models import StudyDocument, resolve_variation_choice
from chess_study.core.pgn_io import read_pgn_file, write_pgn_file
from chess_study.ui.board_widget import BoardWidget
from chess_study.ui.engine_panel import EnginePanel
from chess_study.ui.game_list import GameListWidget
from chess_study.ui.move_tree import MoveTreeWidget
from chess_study.ui.setup_dialog import SetupBoardDialog
from chess_study.ui.variation_chooser import VariationChooserPopup


def _is_text_or_modal_focused() -> bool:
    """Return whether a text-entry control or modal dialog currently holds focus."""
    if QApplication.activeModalWidget() is not None:
        return True
    focus = QApplication.focusWidget()
    if isinstance(focus, (QLineEdit, QPlainTextEdit, QAbstractSpinBox)):
        return True
    return isinstance(focus, QTextEdit) and not focus.isReadOnly()


class MainWindow(QMainWindow):
    """Primary desktop window arranging game list, board, move tree, and engine panel."""

    def __init__(
        self,
        initial_pgn: Path | None = None,
        *,
        config_path: Path | None = None,
    ) -> None:
        """Initialize the study window, splitter layout, actions, menus, and toolbar.

        :param initial_pgn: Optional PGN file path to open immediately on startup.
        :param config_path: Optional override path for engine JSON settings.
        """
        super().__init__()
        self._document = StudyDocument()
        self._last_dir = ""

        self.setWindowTitle("Local Chess Study")
        self.resize(1240, 780)

        self._game_list = GameListWidget(self)
        self._board = BoardWidget(self)
        self._move_tree = MoveTreeWidget(self)
        self._engine_panel = EnginePanel(self, config_path=config_path)
        self._variation_chooser = VariationChooserPopup(self)

        self._right_splitter = QSplitter(Qt.Orientation.Vertical, self)
        self._right_splitter.setChildrenCollapsible(True)
        self._right_splitter.addWidget(self._move_tree)
        self._right_splitter.addWidget(self._engine_panel)
        self._right_splitter.setStretchFactor(0, 3)
        self._right_splitter.setStretchFactor(1, 2)
        self._right_splitter.setSizes([430, 290])

        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._splitter.setChildrenCollapsible(True)
        self._splitter.addWidget(self._game_list)
        self._splitter.addWidget(self._board)
        self._splitter.addWidget(self._right_splitter)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 3)
        self._splitter.setStretchFactor(2, 2)
        self._splitter.setSizes([230, 590, 420])
        self.setCentralWidget(self._splitter)

        self._status_label = QLabel("", self)
        self._warning_label = QLabel("", self)
        self._fen_label = QLabel("", self)
        status_bar = QStatusBar(self)
        status_bar.addWidget(self._status_label, 1)
        status_bar.addPermanentWidget(self._warning_label)
        status_bar.addPermanentWidget(self._fen_label)
        self.setStatusBar(status_bar)

        self._create_actions()
        self._create_menus_and_toolbar()

        self._game_list.game_selected.connect(self._on_game_selected)
        self._board.move_requested.connect(self._on_move_requested)
        self._board.annotations_changed.connect(self._on_annotations_changed)
        self._board.flipped_changed.connect(self._engine_panel.set_board_flipped)
        self._board.flipped_changed.connect(self._move_tree.set_board_flipped)
        self._board.flipped_changed.connect(self._variation_chooser.set_board_flipped)
        self._move_tree.node_selected.connect(self._on_node_selected)
        self._move_tree.comment_edited.connect(self._on_comment_edited)
        self._move_tree.nag_toggled.connect(self._on_nag_toggled)
        self._move_tree.promote_requested.connect(self._on_promote_requested)
        self._move_tree.delete_requested.connect(self._on_delete_requested)
        self._engine_panel.insert_pv_prefix_requested.connect(self._on_insert_pv_prefix_requested)
        self._engine_panel.best_move_arrow_changed.connect(self._on_best_move_arrow_changed)
        self._engine_panel.threat_arrow_changed.connect(self._on_threat_arrow_changed)
        self._variation_chooser.variation_chosen.connect(self._on_variation_chosen)
        self._engine_panel.set_board_flipped(self._board.is_flipped)
        self._move_tree.set_board_flipped(self._board.is_flipped)
        self._variation_chooser.set_board_flipped(self._board.is_flipped)

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self._refresh_all(rebuild_tree=True)

        if initial_pgn is not None:
            self.load_pgn_path(initial_pgn)

    def _create_actions(self) -> None:
        self._act_new_study = QAction("&New Study", self)
        self._act_new_study.setShortcut(QKeySequence.StandardKey.New)
        self._act_new_study.triggered.connect(self._on_new_study)

        self._act_new_game = QAction("New &Game in Study", self)
        self._act_new_game.triggered.connect(self._on_new_game_in_study)

        self._act_setup_board = QAction("Set &Up Position...", self)
        self._act_setup_board.setToolTip("Open position editor with FEN import/export (Ctrl+E)")
        self._act_setup_board.setShortcut(QKeySequence("Ctrl+E"))
        self._act_setup_board.triggered.connect(self._on_setup_position)

        self._act_open = QAction("&Open PGN...", self)
        self._act_open.setShortcut(QKeySequence.StandardKey.Open)
        self._act_open.triggered.connect(self._on_open_pgn)

        self._act_save = QAction("&Save", self)
        self._act_save.setShortcut(QKeySequence.StandardKey.Save)
        self._act_save.triggered.connect(self._on_save)

        self._act_save_as = QAction("Save &As...", self)
        self._act_save_as.setShortcut(QKeySequence.StandardKey.SaveAs)
        self._act_save_as.triggered.connect(self._on_save_as)

        self._act_exit = QAction("E&xit", self)
        self._act_exit.setShortcut(QKeySequence.StandardKey.Quit)
        self._act_exit.triggered.connect(self.close)

        self._act_promote = QAction("&Promote Variation", self)
        self._act_promote.triggered.connect(lambda: self._on_promote_requested(None, False))

        self._act_promote_main = QAction("Promote to &Mainline", self)
        self._act_promote_main.triggered.connect(lambda: self._on_promote_requested(None, True))

        self._act_delete_var = QAction("&Delete Variation", self)
        self._act_delete_var.triggered.connect(lambda: self._on_delete_requested(None))

        self._act_clear_shapes = QAction("&Clear Board Annotations", self)
        self._act_clear_shapes.setToolTip(
            "Remove all arrows/highlights on this move "
            "(Right-drag: Green, Shift: Red, Ctrl: Blue, Alt: Yellow)"
        )
        self._act_clear_shapes.triggered.connect(self._on_clear_annotations)

        self._act_start = QAction("|<", self)
        self._act_start.setToolTip("Start of game (Home)")
        self._act_start.setShortcut(QKeySequence(Qt.Key.Key_Home))
        self._act_start.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._act_start.triggered.connect(self._on_go_start)

        self._act_prev = QAction("<", self)
        self._act_prev.setToolTip("Previous move (Left Arrow)")
        self._act_prev.setShortcut(QKeySequence(Qt.Key.Key_Left))
        self._act_prev.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._act_prev.triggered.connect(self._on_go_prev)

        self._act_next = QAction(">", self)
        self._act_next.setToolTip("Next move (Right Arrow)")
        self._act_next.setShortcut(QKeySequence(Qt.Key.Key_Right))
        self._act_next.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._act_next.triggered.connect(self._on_go_next)

        self._act_end = QAction(">|", self)
        self._act_end.setToolTip("End of mainline (End)")
        self._act_end.setShortcut(QKeySequence(Qt.Key.Key_End))
        self._act_end.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._act_end.triggered.connect(self._on_go_end)

        self._act_flip = QAction("&Flip Board", self)
        self._act_flip.setToolTip("Flip board orientation (F)")
        self._act_flip.setShortcut(QKeySequence(Qt.Key.Key_F))
        self._act_flip.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._act_flip.triggered.connect(self._board.toggle_flip)

        self._act_toggle_engine = QAction("Toggle &Engine", self)
        self._act_toggle_engine.setToolTip("Start or stop local UCI engine analysis (Space)")
        self._act_toggle_engine.setShortcut(QKeySequence(Qt.Key.Key_Space))
        self._act_toggle_engine.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._act_toggle_engine.triggered.connect(self._engine_panel.toggle_engine)

        self._act_toggle_threat = QAction("Show &Threat", self)
        self._act_toggle_threat.setToolTip("Toggle turn-flipped threat analysis (T)")
        self._act_toggle_threat.setShortcut(QKeySequence(Qt.Key.Key_T))
        self._act_toggle_threat.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._act_toggle_threat.triggered.connect(self._engine_panel.toggle_threat)

        self._act_toggle_games = QAction("Show &Games Panel", self)
        self._act_toggle_games.setCheckable(True)
        self._act_toggle_games.setChecked(True)
        self._act_toggle_games.toggled.connect(self._game_list.setVisible)

        self._act_toggle_engine_panel = QAction("Show E&ngine Panel", self)
        self._act_toggle_engine_panel.setCheckable(True)
        self._act_toggle_engine_panel.setChecked(True)
        self._act_toggle_engine_panel.toggled.connect(self._engine_panel.setVisible)

    def _create_menus_and_toolbar(self) -> None:
        menu_bar = self.menuBar()

        file_menu = menu_bar.addMenu("&File")
        file_menu.addAction(self._act_new_study)
        file_menu.addAction(self._act_new_game)
        file_menu.addAction(self._act_open)
        file_menu.addSeparator()
        file_menu.addAction(self._act_save)
        file_menu.addAction(self._act_save_as)
        file_menu.addSeparator()
        file_menu.addAction(self._act_exit)

        edit_menu = menu_bar.addMenu("&Edit")
        edit_menu.addAction(self._act_setup_board)
        edit_menu.addSeparator()
        edit_menu.addAction(self._act_promote)
        edit_menu.addAction(self._act_promote_main)
        edit_menu.addAction(self._act_delete_var)
        edit_menu.addSeparator()
        edit_menu.addAction(self._act_clear_shapes)

        nav_menu = menu_bar.addMenu("&Navigate")
        nav_menu.addAction(self._act_start)
        nav_menu.addAction(self._act_prev)
        nav_menu.addAction(self._act_next)
        nav_menu.addAction(self._act_end)

        engine_menu = menu_bar.addMenu("En&gine")
        engine_menu.addAction(self._act_toggle_engine)
        engine_menu.addAction(self._act_toggle_threat)

        view_menu = menu_bar.addMenu("&View")
        view_menu.addAction(self._act_flip)
        view_menu.addSeparator()
        view_menu.addAction(self._act_toggle_games)
        view_menu.addAction(self._act_toggle_engine_panel)

        toolbar = QToolBar("Navigation", self)
        toolbar.setMovable(False)
        toolbar.addAction(self._act_new_study)
        toolbar.addAction(self._act_open)
        toolbar.addAction(self._act_save)
        toolbar.addSeparator()
        toolbar.addAction(self._act_start)
        toolbar.addAction(self._act_prev)
        toolbar.addAction(self._act_next)
        toolbar.addAction(self._act_end)
        toolbar.addSeparator()
        toolbar.addAction(self._act_setup_board)
        toolbar.addAction(self._act_flip)
        self.addToolBar(toolbar)

    def _confirm_discard_changes(self) -> bool:
        """Prompt user to save/discard unsaved edits. Returns True if safe to proceed."""
        if not self._document.is_dirty:
            return True
        name = (
            self._document.source_path.name
            if self._document.source_path is not None
            else "Untitled Study"
        )
        choice = QMessageBox.warning(
            self,
            "Unsaved Changes",
            f"You have unsaved changes in '{name}'.\n\nDo you want to save before continuing?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if choice == QMessageBox.StandardButton.Save:
            return self._on_save()
        return choice == QMessageBox.StandardButton.Discard

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Handle outside clicks and keyboard shortcuts while the variation chooser is open.

        Leaves all keys untouched when a text-entry widget or modal dialog has focus.

        :param watched: Target ``QObject`` receiving the event.
        :param event: Incoming Qt event.
        :returns: ``True`` if the event was consumed, else parent filter result.
        """
        if not self._variation_chooser.isVisible():
            return super().eventFilter(watched, event)

        ev_type = event.type()
        if ev_type == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
            global_pt = event.globalPosition().toPoint()
            if not self._variation_chooser.contains_global_pos(global_pt):
                self._variation_chooser.hide_chooser()
            return False

        if ev_type in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and isinstance(
            event, QKeyEvent
        ):
            if not self.isActiveWindow() or _is_text_or_modal_focused():
                return False
            mods = event.modifiers()
            if mods & (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.MetaModifier
            ):
                return False

            key = event.key()
            handled_keys = (
                Qt.Key.Key_Right,
                Qt.Key.Key_Left,
                Qt.Key.Key_Up,
                Qt.Key.Key_Down,
                Qt.Key.Key_Return,
                Qt.Key.Key_Enter,
                Qt.Key.Key_Escape,
                Qt.Key.Key_Home,
                Qt.Key.Key_End,
            )
            is_digit = Qt.Key.Key_1 <= key <= Qt.Key.Key_9
            if key not in handled_keys and not is_digit:
                return False

            if ev_type == QEvent.Type.ShortcutOverride:
                event.accept()
                return True

            if key in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._on_variation_chosen(self._variation_chooser.selected_node())
            elif key == Qt.Key.Key_Up:
                self._variation_chooser.move_selection(-1)
            elif key == Qt.Key.Key_Down:
                self._variation_chooser.move_selection(1)
            elif key == Qt.Key.Key_Escape:
                self._variation_chooser.hide_chooser()
            elif key == Qt.Key.Key_Left:
                self._variation_chooser.hide_chooser()
                self._on_go_prev()
            elif key == Qt.Key.Key_Home:
                self._variation_chooser.hide_chooser()
                self._on_go_start()
            elif key == Qt.Key.Key_End:
                self._variation_chooser.hide_chooser()
                self._on_go_end()
            elif is_digit:
                choice_num = key - Qt.Key.Key_0
                chosen = resolve_variation_choice(
                    self._document.active_session.current_node,
                    choice_num,
                )
                self._on_variation_chosen(chosen)
            return True

        return super().eventFilter(watched, event)

    def changeEvent(self, event: QEvent) -> None:
        """Dismiss floating popups when the main window loses focus.

        :param event: Incoming Qt change event.
        """
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self._move_tree.hide_preview()
            self._engine_panel.hide_preview()
            self._variation_chooser.hide_chooser()
        super().changeEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Prompt to save dirty edits and cleanly stop engine processes before exit.

        :param event: Qt close event.
        """
        if self._confirm_discard_changes():
            self._variation_chooser.hide_chooser()
            self._move_tree.hide_preview()
            self._engine_panel.hide_preview()
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._engine_panel.shutdown()
            event.accept()
        else:
            event.ignore()

    def load_pgn_path(self, path: Path) -> bool:
        """Load a PGN file from disk into the study view.

        :param path: Filesystem path to the PGN file.
        :returns: ``True`` if loading succeeded (even with warnings), else ``False``.
        """
        try:
            result = read_pgn_file(path)
        except OSError as exc:
            QMessageBox.critical(self, "Open PGN Failed", f"Could not read file:\n{path}\n\n{exc}")
            return False

        self._document = StudyDocument.from_pgn_result(result)
        self._last_dir = str(path.parent)
        self._refresh_all(rebuild_tree=True)

        if result.warnings:
            shown = "\n".join(result.warnings[:10])
            if len(result.warnings) > 10:
                shown += f"\n... (+{len(result.warnings) - 10} more)"
            QMessageBox.warning(
                self,
                "PGN Warnings",
                f"Loaded with {len(result.warnings)} warning(s):\n\n{shown}",
            )
        elif not result.games:
            QMessageBox.information(
                self,
                "No Games Found",
                f"No playable games were found in:\n{path}",
            )
        return True

    def save_pgn_path(self, path: Path) -> bool:
        """Atomically write all games in the current study to *path*.

        :param path: Destination PGN file path.
        :returns: ``True`` on success, else ``False`` after displaying an error dialog.
        """
        try:
            write_pgn_file(path, [session.game for session in self._document.games])
        except OSError as exc:
            QMessageBox.critical(self, "Save PGN Failed", f"Could not save file:\n{path}\n\n{exc}")
            return False

        self._document.source_path = path
        self._document.clear_all_dirty()
        self._last_dir = str(path.parent)
        self._update_window_title()
        self.statusBar().showMessage(f"Saved {path.name}", 4000)
        return True

    def _on_new_study(self) -> None:
        self._variation_chooser.hide_chooser()
        if not self._confirm_discard_changes():
            return
        self._document.reset()
        self._refresh_all(rebuild_tree=True)

    def _on_new_game_in_study(self) -> None:
        self._variation_chooser.hide_chooser()
        self._document.add_new_game()
        self._refresh_all(rebuild_tree=True)

    def _on_setup_position(self) -> None:
        self._variation_chooser.hide_chooser()
        dialog = SetupBoardDialog(self._document.active_session.board(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        board = dialog.result_board()
        self._document.add_new_game(
            headers={
                "Event": "Custom Position",
                "White": "Setup",
                "Black": "Analysis",
            },
            board=board,
        )
        self._refresh_all(rebuild_tree=True)
        self.statusBar().showMessage("Loaded custom position as a new game in study.", 4000)

    def _on_open_pgn(self) -> None:
        self._variation_chooser.hide_chooser()
        if not self._confirm_discard_changes():
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open PGN File",
            self._last_dir,
            "PGN Files (*.pgn);;All Files (*)",
        )
        if file_path:
            self.load_pgn_path(Path(file_path))

    def _on_save(self) -> bool:
        if self._document.source_path is not None:
            return self.save_pgn_path(self._document.source_path)
        return self._on_save_as()

    def _on_save_as(self) -> bool:
        default_path = (
            str(self._document.source_path)
            if self._document.source_path is not None
            else str(Path(self._last_dir) / "study.pgn")
            if self._last_dir
            else "study.pgn"
        )
        file_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Save PGN File",
            default_path,
            "PGN Files (*.pgn);;All Files (*)",
        )
        if not file_path:
            return False
        target = Path(file_path)
        if not target.suffix and "PGN" in selected_filter:
            target = target.with_suffix(".pgn")
        return self.save_pgn_path(target)

    def _on_game_selected(self, index: int) -> None:
        if index == self._document.active_index:
            return
        self._variation_chooser.hide_chooser()
        self._document.select_game(index)
        self._refresh_position(rebuild_tree=True)
        self._update_window_title()

    def _on_node_selected(self, node: object) -> None:
        self._variation_chooser.hide_chooser()
        if not isinstance(node, chess.pgn.GameNode):
            return
        if self._document.active_session.go_to_node(node):
            self._refresh_position(rebuild_tree=False)

    def _on_move_requested(self, move: object) -> None:
        self._variation_chooser.hide_chooser()
        if not isinstance(move, chess.Move):
            return
        session = self._document.active_session
        try:
            changed, tree_modified = session.play_move(move)
        except ValueError:
            return
        if tree_modified:
            self._refresh_all(rebuild_tree=True)
        elif changed:
            self._refresh_position(rebuild_tree=False)

    def _on_annotations_changed(self, annotations: object) -> None:
        if not isinstance(annotations, NodeAnnotations):
            return
        session = self._document.active_session
        if session.set_annotations(annotations):
            self._move_tree.set_game_state(
                session.game,
                session.current_node,
                session.comment_text(),
                session.current_nags(),
                rebuild_tree=True,
                scroll_to_active=False,
            )
            self._act_clear_shapes.setEnabled(not annotations.is_empty)
            self._update_window_title()

    def _on_clear_annotations(self) -> None:
        session = self._document.active_session
        if session.clear_annotations():
            self._board.set_annotations(NodeAnnotations())
            self._move_tree.set_game_state(
                session.game,
                session.current_node,
                session.comment_text(),
                session.current_nags(),
                rebuild_tree=True,
                scroll_to_active=False,
            )
            self._act_clear_shapes.setEnabled(False)
            self._update_window_title()

    def _on_comment_edited(self, text: str) -> None:
        session = self._document.active_session
        if session.set_comment_text(text):
            self._update_window_title()

    def _on_nag_toggled(self, nag: int) -> None:
        session = self._document.active_session
        if session.toggle_nag(nag):
            self._move_tree.set_game_state(
                session.game,
                session.current_node,
                session.comment_text(),
                session.current_nags(),
                rebuild_tree=True,
                scroll_to_active=False,
            )
            self._update_window_title()

    def _on_promote_requested(self, node: object, to_mainline: bool) -> None:
        target = node if isinstance(node, chess.pgn.GameNode) else None
        if self._document.active_session.promote_variation(target, to_mainline=to_mainline):
            self._refresh_all(rebuild_tree=True)

    def _on_delete_requested(self, node: object) -> None:
        target = node if isinstance(node, chess.pgn.GameNode) else None
        if self._document.active_session.delete_variation(target):
            self._refresh_all(rebuild_tree=True)

    def _on_best_move_arrow_changed(self, move: object) -> None:
        self._board.set_best_move_arrow(move if isinstance(move, chess.Move) else None)

    def _on_threat_arrow_changed(self, move: object) -> None:
        self._board.set_threat_arrow(move if isinstance(move, chess.Move) else None)

    def _on_insert_pv_prefix_requested(self, payload: object) -> None:
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        raw_moves, move_index = payload
        if not isinstance(raw_moves, list) or not isinstance(move_index, int):
            return
        typed_moves = [m for m in raw_moves if isinstance(m, chess.Move)]
        if not typed_moves:
            return
        session = self._document.active_session
        pos_changed, tree_modified = session.insert_pv_prefix(typed_moves, move_index)
        if tree_modified:
            self._refresh_all(rebuild_tree=True)
            self.statusBar().showMessage(
                f"Inserted {move_index + 1} move(s) from PV and navigated.",
                3500,
            )
        elif pos_changed:
            self._refresh_position(rebuild_tree=False)

    def _open_variation_chooser_for_current(self) -> None:
        """Anchor and show the non-intrusive variation chooser for the active branch."""
        session = self._document.active_session
        top_left = self._move_tree.mapToGlobal(QPoint(0, 0))
        anchor_rect = QRect(top_left, self._move_tree.size())
        self._variation_chooser.show_for_node(
            session.current_node,
            anchor_rect=anchor_rect,
            flipped=self._board.is_flipped,
        )

    def _on_variation_chosen(self, node: object) -> None:
        """Navigate into the chosen variation and refresh/close the chooser."""
        if not isinstance(node, chess.pgn.GameNode):
            self._variation_chooser.hide_chooser()
            return
        session = self._document.active_session
        if session.go_to_node(node):
            self._refresh_position(rebuild_tree=False)
        if len(session.current_node.variations) > 1:
            self._open_variation_chooser_for_current()
        else:
            self._variation_chooser.hide_chooser()

    def _on_go_start(self) -> None:
        self._variation_chooser.hide_chooser()
        if self._document.active_session.go_start():
            self._refresh_position(rebuild_tree=False)

    def _on_go_prev(self) -> None:
        self._variation_chooser.hide_chooser()
        if self._document.active_session.go_backward():
            self._refresh_position(rebuild_tree=False)

    def _on_go_next(self) -> None:
        if self._variation_chooser.isVisible():
            self._on_variation_chosen(self._variation_chooser.selected_node())
            return
        session = self._document.active_session
        if len(session.current_node.variations) > 1:
            self._open_variation_chooser_for_current()
            return
        if session.go_forward():
            self._refresh_position(rebuild_tree=False)
            if len(session.current_node.variations) > 1:
                self._open_variation_chooser_for_current()

    def _on_go_end(self) -> None:
        self._variation_chooser.hide_chooser()
        if self._document.active_session.go_end():
            self._refresh_position(rebuild_tree=False)

    def _refresh_all(self, *, rebuild_tree: bool) -> None:
        summaries = self._document.summaries()
        self._game_list.set_summaries(summaries, self._document.active_index)
        self._refresh_position(rebuild_tree=rebuild_tree)
        self._update_window_title()

        warnings = self._document.load_warnings
        if warnings:
            self._warning_label.setText(f"Warnings: {len(warnings)}")
            self._warning_label.setToolTip("\n".join(warnings))
        else:
            self._warning_label.setText("")
            self._warning_label.setToolTip("")

    def _refresh_position(self, *, rebuild_tree: bool) -> None:
        session = self._document.active_session
        board = session.board()
        annotations = session.annotations()
        self._board.set_state(
            board,
            last_move=session.last_move(),
            annotations=annotations,
            checked_king=session.checked_king_square(),
        )
        self._move_tree.set_game_state(
            session.game,
            session.current_node,
            session.comment_text(),
            session.current_nags(),
            rebuild_tree=rebuild_tree,
        )
        self._act_start.setEnabled(session.can_go_back())
        self._act_prev.setEnabled(session.can_go_back())
        self._act_next.setEnabled(session.can_go_forward())
        self._act_end.setEnabled(session.can_go_forward())

        promotable = session.find_promotable_node() is not None
        self._act_promote.setEnabled(promotable)
        self._act_promote_main.setEnabled(promotable)
        self._act_delete_var.setEnabled(session.can_go_back())
        self._act_clear_shapes.setEnabled(not annotations.is_empty)

        self._status_label.setText(session.status_summary())
        fen = board.fen()
        self._fen_label.setText(f"FEN: {fen}")
        self._fen_label.setToolTip(fen)
        self._engine_panel.set_position(board)

    def _update_window_title(self) -> None:
        name = (
            self._document.source_path.name
            if self._document.source_path is not None
            else "Untitled Study"
        )
        dirty_marker = " *" if self._document.is_dirty else ""
        self.setWindowTitle(f"{name}{dirty_marker} — Local Chess Study")
