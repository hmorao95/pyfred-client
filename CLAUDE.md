# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- Run the full quality gate before committing (see AGENTS.md).
- Branch, open a PR, squash-merge when CI is green.
- Commit as the repository owner.
- The FRED API key is a secret: never log it, write it to a file, put it in
  a cache key or filename, or quote it in an exception message. Never ask for
  it, read `.env` files or print environment variables.
- Be polite to the FRED API (120 requests a minute per key): small,
  sequential requests; the test suite never touches the network.
- Releases bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation and `uv.lock` together; releases are GitHub-only (not on
  PyPI; `publish.yml` is run by hand).
