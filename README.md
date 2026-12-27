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
Engine binaries are excluded from Git. Download your preferred UCI chess engine(s) (for example, **Stockfish** from <https://stockfishchess.org/>) and extract them into `Engines/` (e.g., `Engines/stockfish/stockfish-windows-x86-64-universal.exe`). On startup (or when clicking **Rescan** in the Engine panel), the app recursively scans `Engines/`, verifies new binaries with a bounded `uci` → `uciok` handshake, skips non-engine files (`.md`, `.txt`, `.nnue`, `.dll`, scripts, etc.), and auto-registers them without overwriting existing names or settings. Engine preferences (`Threads`, `Hash`, `MultiPV`, `Best Move Arrow`) persist in `%APPDATA%\LocalChessStudy\settings.json`.

If `Engines/` is empty and no engines are configured, the app still launches cleanly with a non-blocking prompt in the Engine panel.

## Keyboard Shortcuts & Annotations
| Input | Action |
|---|---|
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` / `Ctrl+Shift+S` | New study / Open PGN / Save / Save As |
| `Ctrl+E` | Set up position (Position Editor) |
| `F` | Flip board |
| `Home` / `Left` / `Right` / `End` | Start / Previous / Next / End of mainline |
| `Space` | Toggle engine Start / Stop |
| `T` | Toggle non-destructive Show Threat (red arrow overlay) |
| Right-click / Right-drag | Green circle / arrow (`Shift`: Red, `Ctrl`: Blue, `Alt`: Yellow) |

Single-key shortcuts (`F`, `T`, `Space`, arrow keys) are bypassed while typing in the move comment editor.
