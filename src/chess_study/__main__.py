"""Module entry point enabling ``python -m chess_study`` execution.

Delegates directly to :func:`chess_study.main.main`.
"""

from __future__ import annotations

from chess_study.main import main

if __name__ == "__main__":
    raise SystemExit(main())
