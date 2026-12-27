"""JSON settings persistence for local UCI engines and analysis preferences.

Handles safe per-user configuration storage, parameter clamping, atomic JSON
writes, and automatic discovery of a local bundled ``stockfish/`` executable.
This module has zero Qt imports.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MIN_HASH_MB = 16
MAX_HASH_MB = 4096
MIN_MULTIPV = 1
MAX_MULTIPV = 5
MIN_DEBOUNCE_MS = 50
MAX_DEBOUNCE_MS = 1000


def total_cpu_cores() -> int:
    """Return the detected logical CPU core count.

    :returns: Logical CPU count from :func:`os.cpu_count`, clamped to at least ``1``.
    """
    return max(1, os.cpu_count() or 1)


def default_threads() -> int:
    """Compute a safe default UCI ``Threads`` count below total CPU cores.

    :returns: ``1`` on single-core hosts; otherwise ``min(4, cores - 1)``.
    """
    cores = total_cpu_cores()
    if cores <= 1:
        return 1
    return max(1, min(4, cores - 1))


def clamp_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    """Parse *value* as an integer and clamp it to ``[minimum, maximum]``.

    :param value: Raw value loaded from JSON or UI controls.
    :param default: Fallback value returned when *value* is a boolean or unparseable.
    :param minimum: Lower inclusive bound.
    :param maximum: Upper inclusive bound.
    :returns: Clamped integer value within ``[minimum, maximum]``.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return max(minimum, min(maximum, parsed))


@dataclass
class EngineConfig:
    """Configuration for a single local UCI engine binary.

    :param id: Stable unique identifier for the engine entry.
    :param name: Human-readable display label (defaults to executable stem).
    :param path: Local filesystem path to the UCI executable.
    :param threads: Requested UCI ``Threads`` value.
    :param hash_mb: Requested UCI ``Hash`` table size in megabytes.
    :param multipv: Requested number of MultiPV lines (``1``-``5``).
    """

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    path: str = ""
    threads: int = field(default_factory=default_threads)
    hash_mb: int = 128
    multipv: int = 3

    def sanitized(self) -> EngineConfig:
        """Return a normalized copy with trimmed strings and clamped numeric options.

        :returns: New :class:`EngineConfig` instance with valid bounded fields.
        """
        clean_id = self.id.strip() or uuid.uuid4().hex[:12]
        clean_path = self.path.strip()
        clean_name = self.name.strip() or (Path(clean_path).stem if clean_path else "UCI Engine")
        return EngineConfig(
            id=clean_id,
            name=clean_name,
            path=clean_path,
            threads=clamp_int(
                self.threads,
                default=default_threads(),
                minimum=1,
                maximum=total_cpu_cores(),
            ),
            hash_mb=clamp_int(
                self.hash_mb,
                default=128,
                minimum=MIN_HASH_MB,
                maximum=MAX_HASH_MB,
            ),
            multipv=clamp_int(
                self.multipv,
                default=3,
                minimum=MIN_MULTIPV,
                maximum=MAX_MULTIPV,
            ),
        )


@dataclass
class AppConfig:
    """Top-level persisted application configuration.

    :param engines: Configured local UCI engine entries.
    :param active_engine_id: Identifier of the currently selected engine, if any.
    :param score_from_white: If ``True``, format engine evaluations from White's POV.
    :param debounce_ms: Delay in milliseconds before dispatching rapid navigation updates.
    :param show_best_move_arrow: If ``True``, render the dark-green top-move overlay arrow.
    """

    engines: list[EngineConfig] = field(default_factory=list)
    active_engine_id: str | None = None
    score_from_white: bool = True
    debounce_ms: int = 120
    show_best_move_arrow: bool = True

    def active_engine(self) -> EngineConfig | None:
        """Return the currently active engine configuration.

        :returns: Matching :class:`EngineConfig`, the first configured engine if the
            active ID is stale, or ``None`` when no engines are configured.
        """
        if not self.engines:
            return None
        if self.active_engine_id is not None:
            for engine in self.engines:
                if engine.id == self.active_engine_id:
                    return engine
        return self.engines[0]

    def upsert_engine(self, engine: EngineConfig, *, make_active: bool = False) -> EngineConfig:
        """Insert or update an engine entry matched by :attr:`EngineConfig.id`.

        :param engine: Engine configuration to sanitize and store.
        :param make_active: If ``True``, select the upserted engine as active.
        :returns: Sanitized :class:`EngineConfig` stored in :attr:`engines`.
        """
        clean = engine.sanitized()
        for idx, existing in enumerate(self.engines):
            if existing.id == clean.id:
                self.engines[idx] = clean
                if make_active or self.active_engine_id is None:
                    self.active_engine_id = clean.id
                return clean
        self.engines.append(clean)
        if make_active or self.active_engine_id is None:
            self.active_engine_id = clean.id
        return clean

    def remove_engine(self, engine_id: str) -> bool:
        """Remove an engine entry by ID and repair :attr:`active_engine_id` if needed.

        :param engine_id: Identifier of the engine to delete.
        :returns: ``True`` if an entry was removed, else ``False``.
        """
        before = len(self.engines)
        self.engines = [engine for engine in self.engines if engine.id != engine_id]
        if len(self.engines) == before:
            return False
        if self.active_engine_id == engine_id:
            self.active_engine_id = self.engines[0].id if self.engines else None
        return True

    def sanitized(self) -> AppConfig:
        """Return a normalized copy with valid active ID and clamped numeric fields.

        :returns: Sanitized :class:`AppConfig` instance.
        """
        engines = [engine.sanitized() for engine in self.engines]
        valid_ids = {engine.id for engine in engines}
        active_id = self.active_engine_id if self.active_engine_id in valid_ids else None
        if active_id is None and engines:
            active_id = engines[0].id
        return AppConfig(
            engines=engines,
            active_engine_id=active_id,
            score_from_white=bool(self.score_from_white),
            debounce_ms=clamp_int(
                self.debounce_ms,
                default=120,
                minimum=MIN_DEBOUNCE_MS,
                maximum=MAX_DEBOUNCE_MS,
            ),
            show_best_move_arrow=bool(self.show_best_move_arrow),
        )


def default_config_path() -> Path:
    """Return the per-user JSON settings path without creating directories.

    Uses ``%APPDATA%\\LocalChessStudy\\settings.json`` on Windows and
    ``$XDG_CONFIG_HOME/local-chess-study/settings.json`` (or ``~/.config/...``)
    on other platforms.

    :returns: Default settings file path.
    """
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "LocalChessStudy" / "settings.json"
        return Path.home() / ".local-chess-study" / "settings.json"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "local-chess-study" / "settings.json"
    return Path.home() / ".config" / "local-chess-study" / "settings.json"


def _find_stockfish_in_dir(stockfish_dir: Path) -> Path | None:
    """Search *stockfish_dir* for a platform-appropriate Stockfish executable."""
    if not stockfish_dir.is_dir():
        return None
    if sys.platform == "win32":
        candidates = sorted(
            p for p in stockfish_dir.iterdir() if p.is_file() and p.suffix.lower() == ".exe"
        )
        preferred = [p for p in candidates if "stockfish" in p.stem.lower()]
        return preferred[0] if preferred else (candidates[0] if candidates else None)

    candidates = sorted(
        p
        for p in stockfish_dir.iterdir()
        if p.is_file() and "stockfish" in p.name.lower() and os.access(p, os.X_OK)
    )
    return candidates[0] if candidates else None


def discover_default_engine_binary(base_dir: Path | None = None) -> Path | None:
    """Locate a bundled local ``stockfish/`` executable or one on ``PATH``.

    :param base_dir: Optional root directory to inspect instead of default project roots.
    :returns: Resolved executable path, or ``None`` if no binary is found.
    """
    search_roots: list[Path] = []
    if base_dir is not None:
        search_roots.append(base_dir)
    else:
        package_root = Path(__file__).resolve().parents[2]
        cwd = Path.cwd()
        for root in (package_root, cwd, cwd / "local-chess-study"):
            if root not in search_roots:
                search_roots.append(root)

    for root in search_roots:
        for subdir in (root / "Engines" / "stockfish", root / "Engines", root / "stockfish"):
            found = _find_stockfish_in_dir(subdir)
            if found is not None:
                return found.resolve()

    on_path = shutil.which("stockfish")
    return Path(on_path).resolve() if on_path else None


def ensure_default_engine(config: AppConfig, *, base_dir: Path | None = None) -> bool:
    """Register a discovered Stockfish binary if missing or replacing a stale path.

    Leaves existing valid configurations untouched and avoids duplicating an
    already-registered binary.

    :param config: Configuration object to inspect and possibly mutate in place.
    :param base_dir: Optional search root passed to :func:`discover_default_engine_binary`.
    :returns: ``True`` if *config* was modified, else ``False``.
    """
    discovered = discover_default_engine_binary(base_dir=base_dir)
    if discovered is None:
        return False

    resolved_str = str(discovered)
    resolved_norm = os.path.normcase(resolved_str)
    for engine in config.engines:
        if not engine.path.strip():
            continue
        existing_norm = os.path.normcase(str(Path(engine.path).resolve()))
        if existing_norm == resolved_norm:
            return False

    if not config.engines:
        config.upsert_engine(EngineConfig(name="Stockfish", path=resolved_str), make_active=True)
        return True

    active = config.active_engine()
    if active is not None and not Path(active.path).exists() and "stockfish" in active.name.lower():
        active.path = resolved_str
        return True
    if active is not None and not Path(active.path).exists():
        config.upsert_engine(EngineConfig(name="Stockfish", path=resolved_str), make_active=True)
        return True
    return False


def _parse_engine(raw: Any) -> EngineConfig | None:
    """Parse a raw JSON object into a sanitized :class:`EngineConfig` if valid."""
    if not isinstance(raw, dict):
        return None
    engine_id = raw.get("id")
    name = raw.get("name")
    path = raw.get("path")
    if not isinstance(path, str) or not path.strip():
        return None
    return EngineConfig(
        id=engine_id if isinstance(engine_id, str) and engine_id.strip() else uuid.uuid4().hex[:12],
        name=name if isinstance(name, str) else "",
        path=path,
        threads=clamp_int(
            raw.get("threads"),
            default=default_threads(),
            minimum=1,
            maximum=total_cpu_cores(),
        ),
        hash_mb=clamp_int(
            raw.get("hash_mb"),
            default=128,
            minimum=MIN_HASH_MB,
            maximum=MAX_HASH_MB,
        ),
        multipv=clamp_int(
            raw.get("multipv"),
            default=3,
            minimum=MIN_MULTIPV,
            maximum=MAX_MULTIPV,
        ),
    ).sanitized()


def load_config(path: Path | None = None) -> AppConfig:
    """Load configuration from JSON, falling back cleanly on missing/unreadable files.

    :param path: Optional explicit JSON path; defaults to :func:`default_config_path`.
    :returns: Sanitized :class:`AppConfig`, or default values if loading fails.
    """
    target = path if path is not None else default_config_path()
    try:
        if not target.exists():
            return AppConfig()
        raw_text = target.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, json.JSONDecodeError):
        return AppConfig()
    if not isinstance(data, dict):
        return AppConfig()

    raw_engines = data.get("engines")
    engines: list[EngineConfig] = []
    if isinstance(raw_engines, list):
        for item in raw_engines:
            parsed = _parse_engine(item)
            if parsed is not None:
                engines.append(parsed)

    active_id = data.get("active_engine_id")
    score_from_white = data.get("score_from_white")
    show_best_move_arrow = data.get("show_best_move_arrow")
    return AppConfig(
        engines=engines,
        active_engine_id=active_id if isinstance(active_id, str) else None,
        score_from_white=score_from_white if isinstance(score_from_white, bool) else True,
        debounce_ms=clamp_int(
            data.get("debounce_ms"),
            default=120,
            minimum=MIN_DEBOUNCE_MS,
            maximum=MAX_DEBOUNCE_MS,
        ),
        show_best_move_arrow=(
            show_best_move_arrow if isinstance(show_best_move_arrow, bool) else True
        ),
    ).sanitized()


def save_config(config: AppConfig, path: Path | None = None) -> None:
    """Persist configuration atomically to JSON via a temp file and ``os.replace``.

    :param config: Application configuration to sanitize and write.
    :param path: Optional target file path; defaults to :func:`default_config_path`.
    :raises OSError: If creating directories, writing, syncing, or replacing fails.
    """
    target = path if path is not None else default_config_path()
    clean = config.sanitized()
    payload = json.dumps(asdict(clean), indent=2, sort_keys=False) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
