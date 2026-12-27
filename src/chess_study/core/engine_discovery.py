"""Automatic discovery and bounded UCI validation for engines inside ``Engines/``.

Recursively scans the repository's ``Engines/`` directory for candidate engine
executables, skips non-engine helper/documentation files, validates new binaries
with a short ``uci`` -> ``uciok`` -> ``quit`` handshake, and registers valid
engines without duplicating or overwriting user-configured entries. This module
has zero Qt imports.
"""

from __future__ import annotations

import contextlib
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from chess_study.config import AppConfig, EngineConfig
from chess_study.core.engine import windows_popen_args

SKIPPED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".md",
        ".txt",
        ".nnue",
        ".dll",
        ".so",
        ".dylib",
        ".py",
        ".json",
        ".bat",
        ".sh",
        ".zip",
        ".pdf",
    }
)

DEFAULT_PROBE_TIMEOUT_S = 2.0
_GENERIC_STEMS: frozenset[str] = frozenset({"engine", "chess", "binary", "main", "run"})


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    """Summary returned by :func:`discover_and_register_engines`.

    :param added: Newly validated and registered :class:`EngineConfig` entries.
    :param engines_dir: Directory path that was scanned.
    :param active_changed: ``True`` if :attr:`AppConfig.active_engine_id` was updated.
    """

    added: tuple[EngineConfig, ...]
    engines_dir: Path
    active_changed: bool

    @property
    def changed(self) -> bool:
        """Whether configuration state changed during discovery.

        :returns: ``True`` if any engine was added or the active engine changed.
        """
        return bool(self.added) or self.active_changed


def default_engines_dir(base_dir: Path | None = None) -> Path:
    """Resolve the repository's ``Engines/`` directory path.

    :param base_dir: Optional project root directory overriding automatic detection.
    :returns: Path pointing to ``<project_root>/Engines`` (may not exist yet).
    """
    root = Path(__file__).resolve().parents[3] if base_dir is None else base_dir
    return root / "Engines"


def _normalize_path(path: str | Path) -> str:
    """Return a canonical, OS-normalized path string for duplicate checks."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        resolved = Path(path).absolute()
    return os.path.normcase(str(resolved))


def is_candidate_engine_file(path: Path, *, engines_dir: Path | None = None) -> bool:
    """Check whether *path* is a plausible engine executable candidate.

    Skips directories, hidden files/folders, and non-engine extensions such as
    ``.md``, ``.txt``, ``.nnue``, ``.dll``, ``.so``, ``.dylib``, ``.py``,
    ``.json``, ``.bat``, ``.sh``, ``.zip``, and ``.pdf``.

    :param path: Filesystem path to inspect.
    :param engines_dir: Optional root used to detect hidden parent folders cleanly.
    :returns: ``True`` if *path* should be probed with a UCI handshake.
    """
    try:
        if not path.is_file():
            return False
    except OSError:
        return False

    if engines_dir is not None:
        try:
            rel_parts = path.relative_to(engines_dir).parts
        except ValueError:
            rel_parts = (path.name,)
    else:
        rel_parts = (path.name,)

    if any(part.startswith(".") for part in rel_parts):
        return False

    if path.suffix.lower() in SKIPPED_EXTENSIONS:
        return False

    if sys.platform == "win32":
        return path.suffix.lower() == ".exe"

    return os.access(path, os.X_OK)


def discover_candidate_executables(engines_dir: Path) -> list[Path]:
    """Recursively list sorted candidate engine executables inside *engines_dir*.

    :param engines_dir: Directory to scan recursively.
    :returns: Resolved candidate paths; empty if *engines_dir* is missing or unreadable.
    """
    try:
        if not engines_dir.is_dir():
            return []
        entries = list(engines_dir.rglob("*"))
    except OSError:
        return []

    candidates: list[Path] = []
    for entry in entries:
        if is_candidate_engine_file(entry, engines_dir=engines_dir):
            try:
                candidates.append(entry.resolve())
            except OSError:
                candidates.append(entry.absolute())

    candidates.sort(key=lambda p: os.path.normcase(str(p)))
    return candidates


def clean_engine_name(executable: Path, engines_dir: Path | None = None) -> str:
    """Derive a clean fallback display name from an executable or its folder name.

    :param executable: Path to the validated UCI executable.
    :param engines_dir: Optional ``Engines/`` root directory.
    :returns: Human-readable engine name string.
    """
    stem = executable.stem.strip()
    if stem.lower() in _GENERIC_STEMS and executable.parent != engines_dir:
        stem = executable.parent.name.strip() or stem
    cleaned = re.sub(r"[_-]+", " ", stem).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned or executable.name


def probe_uci_engine(
    executable: Path,
    *,
    timeout: float = DEFAULT_PROBE_TIMEOUT_S,
) -> str | None:
    """Validate an executable via a bounded ``uci`` -> ``uciok`` -> ``quit`` handshake.

    Uses ``subprocess.CREATE_NO_WINDOW`` on Windows so no console flashes.

    :param executable: Path to candidate binary.
    :param timeout: Maximum seconds to wait for ``uciok``.
    :returns: Reported UCI ``id name`` (possibly ``""`` if omitted) on success,
        or ``None`` if the binary fails to launch, times out, or is not UCI.
    """
    try:
        proc = subprocess.Popen(
            [str(executable)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            **windows_popen_args(),
        )
    except OSError:
        return None

    line_queue: queue.Queue[str | None] = queue.Queue()

    def _read_stdout() -> None:
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                line_queue.put(raw_line)
        except (OSError, ValueError):
            pass
        finally:
            line_queue.put(None)

    reader = threading.Thread(target=_read_stdout, name="uci-probe", daemon=True)
    reader.start()

    reported_name = ""
    handshake_ok = False
    deadline = time.monotonic() + max(0.05, timeout)

    try:
        if proc.stdin is None or proc.stdout is None:
            return None
        proc.stdin.write("uci\n")
        proc.stdin.flush()

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            try:
                raw = line_queue.get(timeout=remaining)
            except queue.Empty:
                break
            if raw is None:
                break
            line = raw.strip()
            if line.startswith("id name "):
                reported_name = line.removeprefix("id name ").strip()
            elif line == "uciok":
                handshake_ok = True
                break
    except (OSError, ValueError):
        handshake_ok = False
    finally:
        if proc.stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.write("quit\n")
                proc.stdin.flush()
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.close()
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=1.0)
        if proc.stdout is not None:
            with contextlib.suppress(OSError, ValueError):
                proc.stdout.close()
        reader.join(timeout=0.2)

    return reported_name if handshake_ok else None


def _is_under_dir(path: Path, root: Path) -> bool:
    """Return whether *path* resides inside *root* using normalized path comparisons."""
    try:
        path_norm = Path(os.path.normcase(str(path.resolve())))
        root_norm = Path(os.path.normcase(str(root.resolve())))
        path_norm.relative_to(root_norm)
        return True
    except (OSError, ValueError):
        return False


def _path_exists_safely(raw_path: str) -> bool:
    """Return whether *raw_path* exists on disk without raising ``OSError``."""
    if not raw_path.strip():
        return False
    try:
        return Path(raw_path).exists()
    except OSError:
        return False


def discover_and_register_engines(
    config: AppConfig,
    *,
    engines_dir: Path | None = None,
    probe: Callable[[Path], str | None] | None = None,
    probe_timeout: float = DEFAULT_PROBE_TIMEOUT_S,
) -> DiscoveryResult:
    """Scan ``Engines/``, validate new UCI binaries, and register them in *config*.

    Existing entries and custom names are never duplicated or overwritten. If no
    active engine is selected (or the active engine's path no longer exists on
    disk), defaults the active engine to the first valid engine found inside
    *engines_dir*.

    :param config: Application configuration updated in place.
    :param engines_dir: Optional directory overriding :func:`default_engines_dir`.
    :param probe: Optional callable replacing :func:`probe_uci_engine` for testing.
    :param probe_timeout: Per-candidate UCI handshake timeout in seconds.
    :returns: :class:`DiscoveryResult` summarizing newly added engines and active switch.
    """
    target_dir = default_engines_dir() if engines_dir is None else engines_dir
    probe_fn: Callable[[Path], str | None] = (
        (lambda path: probe_uci_engine(path, timeout=probe_timeout))
        if probe is None
        else probe
    )

    known_by_norm: dict[str, EngineConfig] = {}
    for engine in config.engines:
        if engine.path.strip():
            known_by_norm[_normalize_path(engine.path)] = engine

    added: list[EngineConfig] = []
    existing_valid_in_dir: list[EngineConfig] = []

    for candidate in discover_candidate_executables(target_dir):
        norm = _normalize_path(candidate)
        if norm in known_by_norm:
            existing = known_by_norm[norm]
            if _path_exists_safely(existing.path):
                existing_valid_in_dir.append(existing)
            continue

        reported_name = probe_fn(candidate)
        if reported_name is None:
            continue

        display_name = reported_name.strip() or clean_engine_name(candidate, target_dir)
        new_entry = config.upsert_engine(
            EngineConfig(name=display_name, path=str(candidate)),
            make_active=False,
        )
        known_by_norm[norm] = new_entry
        added.append(new_entry)

    # Also consider any valid pre-registered engine located under target_dir.
    if not existing_valid_in_dir:
        for engine in config.engines:
            if (
                engine.path.strip()
                and _path_exists_safely(engine.path)
                and _is_under_dir(Path(engine.path), target_dir)
            ):
                existing_valid_in_dir.append(engine)

    active_changed = False
    active_entry = (
        next((eng for eng in config.engines if eng.id == config.active_engine_id), None)
        if config.active_engine_id is not None
        else None
    )
    active_is_valid = active_entry is not None and _path_exists_safely(active_entry.path)
    if not active_is_valid:
        fallback = (
            added[0] if added else (existing_valid_in_dir[0] if existing_valid_in_dir else None)
        )
        if fallback is not None and config.active_engine_id != fallback.id:
            config.active_engine_id = fallback.id
            active_changed = True

    return DiscoveryResult(
        added=tuple(added),
        engines_dir=target_dir,
        active_changed=active_changed,
    )
