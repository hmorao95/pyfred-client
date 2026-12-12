"""
Run the command-line interface as ``python -m pyfred``.

The ``pyfred-client`` console script runs the same :func:`pyfred.cli.cli`.
"""

from pyfred.cli import cli

if __name__ == "__main__":
    cli()
