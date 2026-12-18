"""
This module runs the command-line interface as ``python -m pyfred``.

The ``pyfred-client`` console script runs the same :func:`pyfred.cli.cli`.
"""

from pyfred.cli import cli  # For running the command line

if __name__ == "__main__":
    cli()
