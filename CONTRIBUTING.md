# Contributing to ztxexp

ztxexp runs Python experiment grids, skips completed configurations and compares local metrics. Contributions to code, tests, documentation and templates are welcome.

## Development setup

Use Python 3.10 or newer. Create an isolated environment and install the development dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev,docs]"
```

## Checks

Run the same commands used by CI before opening a pull request:

```bash
ruff check .
pytest
sh mk.sh build
```

`sh mk.sh build` runs `mkdocs build --strict` with the warning switches used in CI. To run the docs command directly:

```bash
NO_MKDOCS_2_WARNING=1 DISABLE_MKDOCS_2_WARNING=true mkdocs build --strict
```

Packaging changes should also pass:

```bash
python -m build
twine check dist/*
```

CI runs the test suite on Python 3.10, 3.11, 3.12 and 3.13. Test locally on the oldest and newest interpreters when your change affects interpreter-specific behavior.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Keep the change focused. Add or update tests for behavior changes, and update the relevant docs under `docs_src/` or `README.md`.
3. Fill in the pull request template, including the commands you ran.
4. Make sure the `CI gate` check passes. It aggregates lint, tests, strict docs, and package checks.

Use clear commit messages and avoid committing credentials, tokens, private experiment results or generated build artifacts (`dist/`, `docs/`).

## Release process

Releases are cut from `main` by maintainers. The version exists in `pyproject.toml` and `ztxexp/__init__.py`, and publishing is triggered by a `v*` tag. See [docs_src/release.zh.md](docs_src/release.zh.md) for the full release procedure.

## Reporting issues and security problems

- Bugs and feature requests: use the issue templates at <https://github.com/ztxtech/ztxexp/issues/new/choose>.
- Usage questions: use GitHub Discussions at <https://github.com/ztxtech/ztxexp/discussions>.
- Security vulnerabilities: do not open a public issue. Follow [SECURITY.md](SECURITY.md).
