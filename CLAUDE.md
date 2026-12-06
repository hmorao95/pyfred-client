# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- Run the full quality gate before committing (see AGENTS.md).
- Branch, open a PR, squash-merge when CI is green.
- Commit as the repository owner.
- The FRED API key is a secret: never log it, write it to a file or filename,
  or quote it in an exception message. Never ask for
  it, read `.env` files or print environment variables.
- Be polite to the FRED API (120 requests a minute per key): small,
  sequential requests; the test suite never touches the network.
- Releases bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation and `uv.lock` together; publishing a GitHub release uploads to
  PyPI (`publish.yml`).
- Citation: keep `CITATION.cff` and the README citation block in step with the
  version; the author e-mail is the GitHub no-reply address.
- Data and terms: the README "Data and terms" section says the MIT License
  covers the code only, names FRED's terms (read date, credit line,
  no storing or archiving) and must change when those terms or the code's
  data handling change. Never commit or ship FRED data.
