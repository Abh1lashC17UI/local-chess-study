# Local UCI Engines Folder

Engine binaries are intentionally excluded from Git to keep this repository lightweight and respect engine distribution licenses.

## Adding Engines
1. Download your preferred UCI chess engine(s) — for example, **Stockfish** from <https://stockfishchess.org/>.
2. Extract or copy the engine folder or executable directly inside this `Engines/` directory (for example, `Engines/stockfish/stockfish-windows-x86-64-universal.exe`).
3. Launch **Local Chess Study** (or click **Rescan** in the Engine panel).

The app automatically scans `Engines/` recursively on startup, verifies each candidate executable with a quick UCI handshake (`uci` → `uciok`), skips helper/non-engine files (such as `.md`, `.txt`, `.nnue`, `.dll`, and scripts), and registers newly discovered engines without duplicating or overwriting your existing entries.
