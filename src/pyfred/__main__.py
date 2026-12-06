"""
Module entry point enabling ``python -m pyfred``.

Running the package as a module delegates to :func:`pyfred.core.main`, which
launches the Fire-generated command-line interface, the same as the
``pyfred-client`` console script.
"""

from __future__ import annotations

from pyfred.core import main

if __name__ == "__main__":
    main()
