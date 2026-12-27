"""QApplication entry point for launching the Local Chess Study GUI."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtWidgets import QApplication

from chess_study.ui.main_window import MainWindow


def main(argv: Sequence[str] | None = None) -> int:
    """Create the Qt application, show :class:`MainWindow`, and run the event loop.

    :param argv: Optional argument sequence replacing ``sys.argv[1:]``. If a
        path argument is provided, it is opened as the initial PGN file.
    :returns: Process exit code returned by ``QApplication.exec()``.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    app = QApplication([sys.argv[0], *args])
    app.setApplicationName("Local Chess Study")
    app.setOrganizationName("LocalChessStudy")

    initial_pgn = Path(args[0]) if args else None
    window = MainWindow(initial_pgn=initial_pgn)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
