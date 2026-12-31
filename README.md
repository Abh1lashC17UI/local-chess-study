# Local Chess Study

Lightweight, offline desktop chess PGN study and local UCI engine app built with **PySide6** and **python-chess**. Zero network calls, zero telemetry, zero external image assets.

## Quick Start

### Setup (Windows PowerShell)
```powershell
cd local-chess-study
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,docs]"
```

### Launch
- **Double-click `launch.bat`** (or create a Desktop shortcut to it) to launch the GUI cleanly via `.venv\Scripts\pythonw.exe` with no lingering Command Prompt window. Dragging a `.pgn` file onto `launch.bat` opens it directly.
- **From CLI:**
  ```powershell
  .\.venv\Scripts\python.exe -m chess_study
  .\.venv\Scripts\python.exe -m chess_study path\to\study.pgn
  ```

### Adding a UCI Engine (`Engines/`)
Engine binaries are excluded from Git. Download your preferred UCI chess engine(s) (for example, **Stockfish** from <https://stockfishchess.org/>) and extract them into `Engines/` (e.g., `Engines/stockfish/stockfish-windows-x86-64-universal.exe`). On startup (or when clicking **Rescan** in the Engine panel), the app recursively scans `Engines/`, verifies new binaries with a bounded `uci` -> `uciok` handshake, skips non-engine files (`.md`, `.txt`, `.nnue`, `.dll`, scripts, etc.), and auto-registers them without overwriting existing names or settings. Engine preferences (`Threads`, `Hash`, `MultiPV`, `Best Move Arrow`) persist in `%APPDATA%\LocalChessStudy\settings.json`.

If `Engines/` is empty and no engines are configured, the app still launches cleanly with a non-blocking prompt in the Engine panel.

## Keyboard Shortcuts, Previews & Annotations
| Input | Action |
|---|---|
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` / `Ctrl+Shift+S` | New study / Open PGN / Save / Save As |
| `Ctrl+E` | Set up position (Position Editor) |
| `F` | Flip board (also flips hover preview mini-boards) |
| `Home` / `Left` / `Right` / `End` | Start / Previous / Next / End of mainline |
| Variation chooser (auto-opens on `Right` at branches) | `Right` / `Enter`: enter highlighted (default `1` Main), `Up` / `Down`: move highlight, `1`-`9`: pick variation (out-of-range defaults to `1`), click: play immediately, `Esc` / `Left` / outside click: close |
| Hover any PGN move, engine PV move, or variation row | Shows shared non-activating mini-board preview with `from`/`to` highlight |
| `Space` | Toggle engine Start / Stop |
| `T` | Toggle non-destructive Show Threat (red arrow overlay) |
| Right-click / Right-drag | Green circle / arrow (`Shift`: Red, `Ctrl`: Blue, `Alt`: Yellow) |

Single-key shortcuts and variation-chooser keys are bypassed whenever a text-entry widget or modal dialog has focus.

## Tests, Checks & Docs
```powershell
.\.venv\Scripts\pytest.exe
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\mypy.exe
.\.venv\Scripts\sphinx-build.exe -W -b html docs docs\_build\html
```

## File Map

### Root
- `pyproject.toml` — Package metadata, dependencies (`dev` and `docs` extras), `pytest`, `ruff`, and strict `mypy` settings.
- `.gitignore` — Excludes `Engines/*` (keeping `Engines/README.md`), `stockfish/`, `docs/_build/`, virtual environments, caches, build artifacts, logs, and local config JSON files.
- `launch.bat` — Relative-path (`%~dp0`) Windows launcher using `.venv\Scripts\pythonw.exe -m chess_study`.
- `README.md` — Project overview, quick-start commands, shortcuts, and file-by-file map.
- `Engines/README.md` — Setup instructions for third-party users placing UCI engine binaries in `Engines/`.

### `src/chess_study/`
- `__init__.py` — Package metadata and version string.
- `__main__.py` — Module entry point supporting `python -m chess_study`.
- `main.py` — `QApplication` bootstrap and optional CLI PGN argument handling.
- `config.py` — Atomic JSON settings persistence, clamping, and default engine discovery (zero Qt imports).

### `src/chess_study/core/` (pure Python, zero Qt imports)
- `__init__.py` — Core domain package marker.
- `annotations.py` — Safe parsing, stripping, toggling, and serialization of PGN `[%cal]` / `[%csl]` shapes.
- `pgn_io.py` — Multi-game PGN decoding (`utf-8-sig` / `utf-8` / `cp1252` / `latin-1`), error collection, and atomic saves.
- `models.py` — `GameSession`, `StudyDocument`, variation editing, comments/NAGs, PV prefix insertion, `get_node_preview_state()`, variation selection helpers (`list_variation_options()`, `resolve_variation_choice()`), and O(N) move-tree flattening.
- `position.py` — Position legality validation and safe turn-flipped threat-position builder (no raw `0000` null moves).
- `engine.py` — Dedicated `asyncio` UCI engine controller with debouncing, cancellation, MultiPV streaming, non-destructive bounded threat search, and Windows `CREATE_NO_WINDOW` handling.
- `engine_discovery.py` — Recursive `Engines/` scanner, extension/hidden-file filter, bounded `uci` -> `uciok` handshake validator, and non-duplicating auto-registration.

### `src/chess_study/ui/` (PySide6 widgets)
- `__init__.py` — UI package marker.
- `main_window.py` — `QMainWindow` splitter layout, menus, toolbar, focus-safe shortcuts, variation chooser wiring, dirty-flag prompts, and engine shutdown.
- `board_widget.py` — Aspect-locked `QPainter` board, shared `QSvgRenderer` piece cache, move entry, promotion dialog, right-click shapes, and transient engine overlay arrows.
- `board_preview.py` — Shared non-activating, mouse-transparent floating mini-board preview and hover helpers reused by the engine PV table, move tree, and variation chooser.
- `variation_chooser.py` — Non-intrusive, scrollable variation chooser popup with hover previews separated from keyboard selection.
- `engine_panel.py` — Engine manager dialog, Rescan/Start/Stop/Threat/Best-Move-Arrow controls, adjustable 4-column MultiPV table with max 3-line wrapped clickable PV cells.
- `move_tree.py` — Interactive nested variation browser with move hover previews, NAG toggle bar, context menu, editable comments, and single-key shortcut guard.
- `game_list.py` — Multi-game switcher listing parsed PGN games and metadata tooltips.
- `setup_dialog.py` — Position editor dialog with 12-piece palette, erase mode, castling/EP/turn controls, bidirectional FEN sync, and inline validation.

### `tests/`
- `test_annotations.py` — Unit tests for `[%cal]` / `[%csl]` parsing, stripping, malformed tokens, and toggling.
- `test_pgn_io.py` — Tests for multi-game PGN decoding, fallbacks, malformed-game handling, full round-trips, and atomic writes.
- `test_models_and_board.py` — Tests for sessions, variations, PV prefix insertion, node preview helper, move-tree hover preview, zero-Qt-import isolation, board geometry, interactions, and transient overlay arrows.
- `test_position.py` — Tests for position legality checks and turn-flipped threat-position building.
- `test_engine.py` — Tests for config persistence, Stockfish discovery, mocked UCI lifecycle/MultiPV/threat/debouncing, adjustable columns, hover preview, overlay arrows, and live Stockfish integration.
- `test_engine_discovery.py` — Tests for `Engines/` recursive scanning, duplicate skipping, non-engine file filtering, empty/missing folder handling, active-engine fallback, and UCI probing.
- `test_setup_dialog.py` — Offscreen Qt tests for `SetupBoardDialog` validation, FEN sync, clipboard copy, and registered shortcuts.
- `test_variation_chooser.py` — Unit tests for variation selection resolution and offscreen Qt tests for `VariationChooserPopup` and `MainWindow` branching navigation and focus safety.

### `docs/`
- `conf.py` — Sphinx configuration (`autodoc`, `viewcode`, `alabaster` theme, offscreen Qt setup).
- `index.rst` — Documentation landing page and table of contents.
- `modules.rst` — API docs for top-level package, `config`, `main`, and `__main__`.
- `core.rst` — API docs for `chess_study.core.*`.
- `ui.rst` — API docs for `chess_study.ui.*`.
