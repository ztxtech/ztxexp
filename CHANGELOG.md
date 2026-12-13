# Changelog

## 1.1.1 - 2026-12-13

### Fixed

- A `KeyboardInterrupt` or `SystemExit` during an experiment could leave a
  successful record for unfinished work. The runner now records `failed` and
  propagates the original exception. `exclude_completed()` schedules the
  configuration again if the same directory has no matching successful run.
- If you interrupted a run on an older version, check its outputs before
  reusing the results directory. Rerun uncertain configurations in a fresh
  directory. Existing records with a false success status cannot be identified
  reliably from the status alone.

### Docs

- Added a forecasting example that extends a grid and compares mean absolute
  errors over the same targets. Linked the API and templates on GitHub Pages.

## 1.1.0 - 2026-11-04

### Breaking

- Dropped Python 3.9 support: `requires-python` is now `>=3.10`, classifiers and
  Ruff `target-version` follow. Python 3.10 is the new floor; 3.10–3.13 are tested
  in CI.

### Added

- Added first-party MLflow tracking backend (`pip install "ztxexp[mlflow]"`):
  - `Tracker` protocol in `ztxexp/tracking/base.py` with an explicit lifecycle
    (`on_run_start` once, `on_metric` many times, `on_run_end` once in `finally`);
  - `MlflowTracker` in `ztxexp/tracking/adapters.py`: params from the run config,
    metric keys as `{phase}/{split}/{metric}`, tags for run lineage
    (`run_id`, `group`, `parent_run_id`, `git_commit`, `dataset_version`,
    `python_version`, `platform`, `hostname`, `started_cmd`, `attempt`, `seed`,
    plus `meta.tags`), and original `run.json` status kept as a `status` tag;
  - run status mapping: `succeeded`→FINISHED, `failed`→FAILED, `skipped`→KILLED,
    unknown/missing → FINISHED;
  - metric/param/tag names are sanitized and path segments such as `.`, `..` and
    empty segments are dropped, so nested names never collide with MLflow's
    run-directory layout; param values are truncated at MLflow's 6000-char limit.
- Added tracker wiring to `ExpRunner.run()`: `tracker_specs` (declarative, e.g.
  `[{"type": "mlflow"}]`) and `trackers` (live instances). `jsonl` is still
  registered by default, so existing runs keep their `events.jsonl`.
- Added tracker fault isolation: a failing `on_run_start`/`on_metric`/`on_run_end`
  degrades to a logged warning instead of failing the run, so a dropped tracking
  server cannot kill a long experiment.
- Added atomic file writes: `utils.write_text_atomic` (same-directory temp file +
  `fsync` + `os.replace`) and `utils.save_json_atomic`; `utils.save_json` now uses
  it, with no API change.
- Added `utils.load_json(..., skip_invalid=True)` for batch aggregation: an
  unparsable `run.json` is logged and skipped instead of aborting the scan.
- Added early validation of `cpu_threshold` in `dynamic` mode: must be in
  `(0, 100]`, checked before any run directory is created.
- Added a documentation site (MkDocs + Material + mkdocstrings), with API pages
  generated from the package and a literate navigation file.
- Added tag-triggered PyPI publishing:
  - `.github/workflows/publish.yml` uses PyPI Trusted Publishing (OIDC,
    `id-token: write`, `pypi` environment) and no stored token;
  - `scripts/check_release.py` enforces that the git tag, `pyproject.toml` version
    and `ztxexp.__version__` agree before building;
  - release steps documented in `docs_src/release.zh.md`.

### Fixed

- Replaced `print` calls in `ztxexp/runner.py` with module-level logging, so the
  library no longer writes to the caller's stdout.
- Made `ResultAnalyzer` and `ExpManager.exclude_completed` tolerate corrupt
  `run.json`/`config.json` left by an interrupted write; only the affected run is
  skipped.
- Made the pairings in `ExpManager.grid`/`variants` explicit with
  `zip(..., strict=False)`, resolving the `B905` findings surfaced by the Python
  3.10 target.
- Fixed a platform-dependent test failure on case-insensitive filesystems
  (macOS/Windows) by comparing file identity instead of path strings.
- Removed the hardcoded version literal from the test suite; the test now compares
  `pyproject.toml` against `ztxexp.__version__`.
- Fixed stale links in README and `docs_src/vibe-coding.zh.md` that pointed at
  generated pages which do not exist (`reference/` → `reference/ztxexp/`), and
  stopped `mkdocs.yml` from watching `examples/`, which is not shipped in the
  sdist/wheel and made the build fail when that directory is absent.

### Docs

- Rewrote module, class and function docstrings across the package in Simplified
  Chinese following Google style, private helpers included; each docstring states
  the actual contract (arguments, return values, raised exceptions, side effects)
  rather than restating the code.
- Added a section on external tracker naming and status contracts to
  `docs_src/user-manual.zh.md`.
- Added agent collaboration constraints to `docs_src/vibe-coding.zh.md`.
- Documented the release workflow, including the one-time PyPI Trusted Publisher
  and GitHub `pypi` environment setup.

### Migration

- Upgrade directly from `1.0.3`:
  - Python 3.9 users must stay on `1.0.3`;
  - `pip install -U ztxexp`
- To enable MLflow tracking:
  - `pip install "ztxexp[mlflow]"`
  - `runner.run(exp_fn, mode="sequential", tracker_specs=[{"type": "mlflow"}])`
- Custom trackers only need the three-method `Tracker` protocol; exceptions raised
  from them are caught and logged, so they cannot change a run's verdict.

## 1.0.3 - 2026-03-02

### Breaking

- None.

### Added

- Added interactive Command-Line template wizard:
  - `ztxexp init-template`
  - 7-question guided scaffold assembly for experiment scripts
- Added generated experiment skeleton protocol under `experiments/<name>/`:
  - `main_experiment.py` (with `run/analyze/clean` subcommands)
  - `configs/base.json`
  - `artifacts/.gitkeep`
  - optional `models/.gitkeep`
  - `modules/<module>/__init__.py` stubs
- Added soft prerequisite checks for vibe/skill initialization:
  - missing `init-vibe` / `init-skill` only emits warnings and does not block template generation
- Added template management marker:
  - `.ztxexp-managed-template.json`
  - safe overwrite guard for unmanaged directories (`--force` required)
- Added automated tests for template CLI workflow:
  - `tests/test_cli_template.py`

### Fixed

- Improved non-interactive robustness for template initialization:
  - `--no-interactive` now requires explicit `--name` to avoid accidental anonymous scaffold creation.

### Docs

- Added `init-template` usage to README CLI section.
- Added Vibe Coding workflow section: `init-vibe -> init-skill -> init-template`.

### Migration

- Upgrade directly from `1.0.2`:
  - `pip install -U ztxexp`
- Quick scaffold generation:
  - `ztxexp init-template --name my_experiment --no-interactive`

## 1.0.2 - 2026-03-02

### Breaking

- None.

### Added

- Added first-party skills integration for agent ecosystems:
  - repository built-in skill directory: `skills/ztx-exp-manager/`
  - built-in skill files: `SKILL.md` + `agents/openai.yaml`
- Added CLI subcommands for skill lifecycle management:
  - `ztxexp init-skill`
  - `ztxexp show-skill`
  - `ztxexp remove-skill`
- Added interactive target selection for `init-skill` when `--target` is omitted:
  - `1` -> `skills/`
  - `2` -> `.codex/skills/`
  - `3` -> both
- Added managed marker protocol for safe skill updates/removals:
  - `.ztxexp-managed-skill.json`
  - default remove policy only deletes managed installs
- Added automated CLI and behavior tests for skill workflows:
  - `tests/test_cli_skill.py`

### Fixed

- Improved safety for skill deletion by skipping unmanaged directories unless `--force` is used.
- Improved non-interactive behavior by defaulting `init-skill` to `skills/` when prompt is disabled.

### Docs

- Added README sections for `init-skill/show-skill/remove-skill` usage and options.

### Migration

- Upgrade directly from `1.0.1`:
  - `pip install -U ztxexp`
- Initialize built-in skill in any target project:
  - `ztxexp init-skill`

## 1.0.1 - 2026-03-02

### Breaking

- None.

### Added

- Added first-party CLI entrypoint `ztxexp` with subcommands:
  - `ztxexp init-vibe`
  - `ztxexp show-vibe`
  - `ztxexp remove-vibe`
- Added agent integration persistence module `ztxexp.vibe`:
  - managed block markers (`<!-- ztxexp:vibe:start --> ... <!-- ztxexp:vibe:end -->`)
  - idempotent write/update/remove behaviors
  - profile and language rendering (`webcoding/codex/cursor/cline/copilot`, `bilingual/zh/en`)
- Added module entrypoint support for `python -m ztxexp`.

### Fixed

- Added deterministic AGENTS file selection policy for cross-project initialization:
  - reuse existing `AGENTS.md` / `agents.md` / `agents.MD`
  - fallback create `AGENTS.md`

### Docs

- Added CLI usage section in README for `init-vibe/show-vibe/remove-vibe`.

### Migration

- Upgrade directly from `1.0.0`:
  - `pip install -U ztxexp`
- After upgrade, initialize agent guidance in any target project:
  - `ztxexp init-vibe`

## 1.0.0 - 2026-03-02

### Breaking

- None.

### Added

- None.

### Fixed

- Fixed release ordering confusion caused by historical `0.30.0` and `0.4.0` coexistence.
- Normalized package versioning baseline to `1.0.0` to ensure unambiguous upgrade ordering on package index.

### Docs

- None.

### Migration

- Users on `0.30.0` / `0.4.0` can upgrade directly to `1.0.0` with:
  - `pip install -U ztxexp`

## 0.4.0 - 2026-03-02

### Breaking

- None.

### Added

- Added reproducibility/governance dataclasses:
  - `RunMetadata`
  - `MetricEvent`
- Added `RunContext` enhancements:
  - `meta`
  - `log_metric(step, metrics, split, phase)`
- Added run artifact extensions (schema v2 compatible):
  - `meta.json`
  - `metrics.jsonl`
  - `events.jsonl`
  - `checkpoints/`
- Added `ExperimentPipeline` governance APIs:
  - `name(...)`, `group(...)`, `tags(...)`, `lineage(...)`
  - `retry(...)`, `track(...)`, `random_search(...)`
- Added tracker system:
  - `Tracker` protocol
  - built-in `JsonlTracker`
  - optional `MlflowTracker` / `WandbTracker` adapters
- Added CI workflow:
  - `ruff check .`
  - `pytest`
  - `mkdocs build --strict`
  - `python -m build --no-isolation`
  - `twine check dist/*`
- Added migration guide:
  - `docs_src/migration-v04.zh.md`
- Added template smoke test suite:
  - `tests/test_templates_smoke.py`

### Fixed

- Fixed docs build hard-failure by restoring `docs_src/` directory.
- Fixed mismatch between changelog quality claims and actual CI presence.
- Improved analyzer query capability with `experiment_name/group/tags` filters.
- Improved template docs generation with scenario copy matrix page.
- Refined dependency layering: `mlflow/wandb` remain optional extras and are no longer installed via `dev` by default.

### Docs

- README now includes v0.4 governance and reproducibility features.
- Template docs now include `场景复制矩阵` for direct copy commands.

### Migration

- Existing `0.3` API usage remains valid; upgrades are additive.
- Recommended migration:
  1. Add governance metadata (`name/group/tags/lineage`).
  2. Replace manual step logs with `ctx.log_metric(...)`.
  3. Enable optional trackers via extras when needed.

## 0.3.0 - 2026-03-02

### Changed

- Bumped project version baseline from `0.2.0` to `0.3.0`.
- Updated package/runtime-facing version strings in metadata and examples.

### Added

- Added a copy-first template library under `examples/template_library` with 27 runnable templates.
- Added scenario coverage across basics, parallel scheduling, analysis/cleanup, ML, LLM, and ops workflows.
- Added automatic MkDocs template pages generation (`示例模板库`) from template source files.

### Docs

- README now highlights template-library-first workflow and direct copy paths.
- Template index table is generated and available in docs navigation.

## 0.2.0 - 2026-03-01

### Breaking

- Upgraded runtime artifact schema to v2 (`config.json`, `run.json`, optional `metrics.json`, `artifacts/`).
- Experiment function contract changed to `exp_fn(ctx: RunContext) -> dict | None`.
- Success is now defined by `run.json.status == "succeeded"`.
- `ResultAnalyzer.clean_results` switched from marker-based cleanup to `statuses/predicate` API.
- v0.2 no longer reads legacy run directory formats.

### Added

- `RunContext` and `RunSummary` public dataclasses.
- `ExperimentPipeline` facade for build + run workflows.
- Experimental dynamic scheduler with bounded submission based on CPU threshold.
- Test suite for manager/runner/analyzer/pipeline.
- CI workflow for lint, tests, docs build, and package build.

### Fixed

- Completed-run filtering now checks v2 run status instead of only checking argument files.
- Config equality check now requires strict keyset equivalence.
- Analyzer CSV export now supports custom metrics filename pass-through.
- Top-level package exports now match documented usage.
- Packaging metadata now points to `README.md`.

### Docs

- Rewrote README around problem/solution/quickstart/common pitfalls/API map.
- Reorganized docs with Chinese mainline and English entry pages.
- Added v0.2 migration guide.
- Reworked examples for minimal run, parallel run, analysis, cleanup, and LLM template.
