"""Tests for recursive Engines/ auto-discovery, UCI probing, and empty-state UX."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from chess_study.config import AppConfig, EngineConfig
from chess_study.core.engine_discovery import (
    clean_engine_name,
    default_engines_dir,
    discover_and_register_engines,
    discover_candidate_executables,
    is_candidate_engine_file,
    probe_uci_engine,
)


def test_default_engines_dir_points_to_project_root(tmp_path: Path) -> None:
    assert default_engines_dir(base_dir=tmp_path) == tmp_path / "Engines"
    repo_engines = default_engines_dir()
    assert repo_engines.name == "Engines"
    assert (repo_engines / "README.md").is_file()


def test_candidate_filtering_skips_non_engine_and_hidden_files(tmp_path: Path) -> None:
    engines_dir = tmp_path / "Engines"
    sub = engines_dir / "stockfish"
    sub.mkdir(parents=True)
    hidden_dir = engines_dir / ".hidden"
    hidden_dir.mkdir()

    # Non-engine files that must always be skipped.
    skipped_names = [
        "README.md",
        "notes.txt",
        "nn-eval.nnue",
        "helper.dll",
        "libfoo.so",
        "libbar.dylib",
        "script.py",
        "config.json",
        "run.bat",
        "run.sh",
        "archive.zip",
        "manual.pdf",
    ]
    for name in skipped_names:
        f = sub / name
        f.write_bytes(b"data")
        assert is_candidate_engine_file(f, engines_dir=engines_dir) is False

    # Hidden file and file under hidden directory.
    hidden_exe = sub / ".secret.exe"
    hidden_exe.write_bytes(b"mz")
    nested_hidden_exe = hidden_dir / "tool.exe"
    nested_hidden_exe.write_bytes(b"mz")
    assert is_candidate_engine_file(hidden_exe, engines_dir=engines_dir) is False
    assert is_candidate_engine_file(nested_hidden_exe, engines_dir=engines_dir) is False

    # Real candidate executable.
    valid_name = "sf.exe" if sys.platform == "win32" else "stockfish"
    valid_exe = sub / valid_name
    valid_exe.write_bytes(b"binary")
    if sys.platform != "win32":
        valid_exe.chmod(0o755)
    assert is_candidate_engine_file(valid_exe, engines_dir=engines_dir) is True

    candidates = discover_candidate_executables(engines_dir)
    assert candidates == [valid_exe.resolve()]


def test_missing_or_empty_engines_dir_handled_gracefully(tmp_path: Path) -> None:
    missing = tmp_path / "DoesNotExist"
    cfg = AppConfig()
    res_missing = discover_and_register_engines(cfg, engines_dir=missing, probe=lambda _p: "X")
    assert res_missing.added == ()
    assert res_missing.active_changed is False
    assert res_missing.changed is False
    assert cfg.engines == []

    empty = tmp_path / "Engines"
    empty.mkdir()
    (empty / "README.md").write_text("info", encoding="utf-8")
    res_empty = discover_and_register_engines(cfg, engines_dir=empty, probe=lambda _p: "X")
    assert res_empty.added == ()
    assert res_empty.active_changed is False
    assert cfg.engines == []


def test_discover_registers_valid_skips_dupes_and_non_uci(tmp_path: Path) -> None:
    engines_dir = tmp_path / "Engines"
    ext = ".exe" if sys.platform == "win32" else ""
    sf_exe = engines_dir / "stockfish" / f"stockfish_19{ext}"
    generic_exe = engines_dir / "Berserk_13" / f"engine{ext}"
    helper_exe = engines_dir / "tools" / f"helper{ext}"
    already_exe = engines_dir / "komodo" / f"komodo{ext}"

    for p in (sf_exe, generic_exe, helper_exe, already_exe):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"bin")
        if sys.platform != "win32":
            p.chmod(0o755)

    # Pre-register komodo with a custom name that must NOT be overwritten or duplicated.
    cfg = AppConfig(
        engines=[EngineConfig(id="k1", name="My Custom Komodo", path=str(already_exe))],
        active_engine_id="missing_id",
    )

    probed_paths: list[Path] = []

    def fake_probe(path: Path) -> str | None:
        probed_paths.append(path)
        if path == sf_exe.resolve():
            return "Stockfish 19"
        if path == generic_exe.resolve():
            # Empty string simulates uciok without `id name`.
            return ""
        # helper_exe fails UCI handshake.
        return None

    result = discover_and_register_engines(cfg, engines_dir=engines_dir, probe=fake_probe)
    assert already_exe.resolve() not in probed_paths
    assert helper_exe.resolve() in probed_paths

    names = [eng.name for eng in cfg.engines]
    assert "My Custom Komodo" in names
    assert "Stockfish 19" in names
    assert "Berserk 13" in names
    assert len(cfg.engines) == 3
    assert len(result.added) == 2

    # Active engine was stale ("missing_id"), so it defaults to the first valid newly added engine.
    assert result.active_changed is True
    active = cfg.active_engine()
    assert active is not None
    assert active.id == result.added[0].id

    # Re-running discovery skips all already-registered executables and makes no changes.
    second_probes: list[Path] = []

    def second_probe(path: Path) -> str | None:
        second_probes.append(path)
        return None

    result2 = discover_and_register_engines(cfg, engines_dir=engines_dir, probe=second_probe)
    assert result2.added == ()
    assert result2.active_changed is False
    # Only the rejected non-UCI helper binary gets re-probed; registered ones are skipped.
    assert second_probes == [helper_exe.resolve()]
    assert len(cfg.engines) == 3


def test_discover_repairs_stale_active_path_with_existing_engine_in_dir(tmp_path: Path) -> None:
    engines_dir = tmp_path / "Engines"
    ext = ".exe" if sys.platform == "win32" else ""
    sf_exe = engines_dir / "stockfish" / f"sf{ext}"
    sf_exe.parent.mkdir(parents=True)
    sf_exe.write_bytes(b"bin")
    if sys.platform != "win32":
        sf_exe.chmod(0o755)

    cfg = AppConfig(
        engines=[
            EngineConfig(id="dead", name="Old Moved Engine", path=str(tmp_path / "gone/old.exe")),
            EngineConfig(id="good", name="Good SF", path=str(sf_exe)),
        ],
        active_engine_id="dead",
    )
    res = discover_and_register_engines(cfg, engines_dir=engines_dir, probe=lambda _p: None)
    assert res.added == ()
    assert res.active_changed is True
    assert cfg.active_engine_id == "good"


def test_clean_engine_name_helper(tmp_path: Path) -> None:
    engines_dir = tmp_path / "Engines"
    assert clean_engine_name(engines_dir / "stockfish-windows-x86.exe", engines_dir) == (
        "stockfish windows x86"
    )
    assert clean_engine_name(engines_dir / "RubiChess_2025" / "engine.exe", engines_dir) == (
        "RubiChess 2025"
    )


def test_probe_uci_engine_real_stockfish_if_present() -> None:
    candidates = discover_candidate_executables(default_engines_dir())
    if not candidates:
        pytest.skip("No real binary present in Engines/")
    reported = probe_uci_engine(candidates[0], timeout=3.0)
    assert reported is not None
    assert "stockfish" in reported.lower()


def test_probe_uci_engine_handles_missing_binary(tmp_path: Path) -> None:
    assert probe_uci_engine(tmp_path / "missing.exe", timeout=0.5) is None


def test_engine_panel_empty_state_and_browse_default(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from chess_study.ui.engine_panel import EngineManagerDialog, EnginePanel

    app = QApplication.instance() or QApplication([])
    assert app is not None

    empty_engines = tmp_path / "Engines"
    empty_engines.mkdir()
    panel = EnginePanel(
        config_path=tmp_path / "settings.json",
        auto_discover_default=True,
        engines_dir=empty_engines,
        engine_probe=lambda _p: None,
    )
    assert "Engines/" in panel._banner.text()
    assert panel._engine_combo.isEnabled() is False

    # Manager dialog stores Engines/ path as default browse root.
    dlg = EngineManagerDialog(AppConfig(), engines_dir=empty_engines)
    assert dlg._engines_dir == empty_engines
    panel.shutdown()
