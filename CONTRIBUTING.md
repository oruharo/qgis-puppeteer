# Contributing to qgis-puppeteer

Thanks for your interest in improving qgis-puppeteer. This guide covers
the bare essentials. The project is small enough that most decisions are
made via issue discussion before code is written.

## Where to discuss

- **Bug reports / feature requests:** open a [GitHub Issue](https://github.com/oruharo/qgis-puppeteer/issues).
- **Larger changes (new tools, protocol additions, API changes):** open
  an issue first to align on the design before sending a PR. Architecture
  decisions live in [`docs/architecture/`](docs/architecture/) as ADRs.

## Repository layout

| Path | Distributed via | License |
|---|---|---|
| `packages/qgis-puppeteer/` | inside the plugin folder | Apache-2.0 |
| `packages/pytest-qgis-puppeteer/` | inside the plugin folder (`for_python/`) | Apache-2.0 |
| `plugins/qgis_puppeteer/` | QGIS Plugin Repository. The ready-to-copy plugin folder: `qgis_plugin/`, `metadata.txt`, `icon.png`, `LICENSE` and the two scripts in `for_python/` are its own; everything else is a generated copy of the two packages | GPL-3.0-or-later (own files); the copied library files stay Apache-2.0 |
| `plugins/tests/` | — (tests for the plugin) | GPL-3.0-or-later |
| `docs/architecture/` | — | Project docs (ADRs) |
| `examples/` | — | Sample scripts and tests |

Users install only the QGIS plugin (ADR-0008). The two packages are its source and
are not published on PyPI.

QGIS imports a plugin by its folder name, so the plugin folder has to *be*
the `qgis_puppeteer` package. `plugins/qgis_puppeteer/` is therefore committed
as a complete, ready-to-copy folder: the plugin's own files (`qgis_plugin/`,
`metadata.txt`, `icon.png`, `LICENSE`) plus a copy of the library from
`packages/qgis-puppeteer/src/qgis_puppeteer/`. The library under `packages/`
is the source of truth — **never edit the copy by hand**. After changing the
library, refresh the copy and commit both together:

```bash
uv run python scripts/sync_plugin.py          # refresh plugins/qgis_puppeteer/
uv run python scripts/sync_plugin.py --check  # what CI runs
```

The library must not contain `qgis_plugin/` or `metadata.txt` (the sync script
refuses, and CI checks the wheel): their absence is how `classFactory` notices
that QGIS was handed a pip-installed copy instead of the plugin.

To try the plugin from a checkout, link the folder into a QGIS profile
instead of copying it (Windows, from the repo root):

```bat
mklink /J "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_puppeteer" "plugins\qgis_puppeteer"
```

## Development setup

The project uses [`uv`](https://docs.astral.sh/uv/) for workspace and
dependency management.

```bash
git clone https://github.com/oruharo/qgis-puppeteer.git
cd qgis-puppeteer
uv sync --all-extras --dev
```

Run tests per package (the suites are kept separate so failure
attribution is clear; running them at once from the workspace root
hits a `tests/__init__.py` module-name collision):

```bash
uv run pytest packages/qgis-puppeteer/tests
uv run pytest packages/pytest-qgis-puppeteer/tests
uv run pytest plugins/tests
```

All tests are mocked — you do **not** need a running QGIS to run the test
suite. Tests that need real Qt or QGIS are skipped there; see below.

### Qt / QGIS integration tests

`uv run pytest` does not go through the Hub / Worker Qt wiring, and it does
not run the UI tools against real widgets. On Windows the venv has neither
PyQt5 nor `qgis`, so these tests are skipped: the Hub / Worker integration
tests (`test_worker_integration`, `test_integration_hub_client`,
`test_hub_spawn_integration`, `test_worker_liveness_integration`) and the
tests that build real widgets or need `qgis` (the `test_ui_tools_*` and
`test_*_integration` files listed in `scripts/qt_tests.py`). Heartbeats,
reconnection, re-spawning the Hub and updating the instance info all live in
this layer. After touching `hub.py`, `worker.py`, the UI tools or
`plugins/qgis_puppeteer/qgis_plugin/`, run them with the Python bundled with
QGIS before pushing:

```bash
uv run python scripts/qt_tests.py                 # every file in the script's list
uv run python scripts/qt_tests.py -k respawn -v   # arguments go to pytest as-is
```

On the first run the script installs pytest, pytest-asyncio and websockets (for the
tests' fake peers; the product does not use it)
into `.qgis-site/` (git-ignored) with QGIS's pip. Set `QGIS_ROOT` to choose
the QGIS install (by default, the newest `QGIS 3.*` under Program Files). To run
them on QGIS 4, point `QGIS_ROOT` at it; on CI, the `Qt 6 tests` job runs the Hub
and Worker tests with PyPI's PyQt6.

Why not install PyQt5 into the venv instead: on Windows the PyQt5 wheel
(5.15.11) and the Qt it ships (5.15.2) do not match, and the Hub subprocess
dies with heap corruption when a client disconnects. This does not happen
with QGIS's Qt.

On CI the Ubuntu jobs get PyQt5 as a dev dependency, so the Hub / Worker
integration tests run there under `uv run pytest`. The tests that need `qgis`
are skipped on CI too. PyPI's PyQt5 for Linux is built for OpenSSL 1.x and has
no TLS on a system with OpenSSL 3, so the tests of `--listen` are skipped in
those jobs and run in the `TLS tests` job, with Ubuntu's own PyQt5.

`test_worker_liveness_integration.py` reproduces what was found while testing
against a real QGIS: the Hub dies (the Worker starts it again and registers
again), the GUI thread is blocked (the instance shows as `unresponsive` but
stays in the list, and goes back to `active`), `update_project` (the Hub's
`project` is updated and the project's basename routes to the instance), and
the Worker disconnects without `bye` (`instance_disconnected` with
`grace_expires_in`).

## Code style

- Python ≥ 3.10. Type hints are required on every parameter and return
  value, private functions and tests included (ruff's `ANN` rules). `Any` is
  allowed, for JSON values and for QGIS objects, which have no type
  information.
- Type checker: `pyright` (`standard` mode, configured in root
  `pyproject.toml`). PyQt5 is typed by `PyQt5-stubs`; `typings/qgis` maps
  `qgis.PyQt` to it and makes every other QGIS name `Any`. Fix the code
  first; use `# pyright: ignore[<rule>]` only where the checker or a stub is
  wrong.
- Formatter: `ruff format` (line length 100, configured in root
  `pyproject.toml`).
- Linter: `ruff check`.
- Plugin scan: `scripts/scan_plugin.py` runs Bandit and detect-secrets on
  `plugins/qgis_puppeteer/`, as plugins.qgis.org does on upload. The site
  blocks a version on any finding. Fix the code first; mark a line with
  `# nosec <rule>` only when the use is intended and cannot be written
  another way, and say why in a comment.
- Tests use `pytest`. Mock `subprocess.Popen` / `subprocess.run` rather
  than spawning real processes.

Run these after every change, together with the tests above. CI fails on
any of them:

```bash
uv run ruff format packages plugins scripts
uv run ruff check packages plugins scripts
uv run pyright
uv run python scripts/sync_plugin.py    # after editing the library
uv run python scripts/scan_plugin.py
```

## ADR workflow

Anything that changes the WebSocket protocol, the public Python API, the
pytest plugin's hook semantics, or the QGIS plugin's contract starts as
an ADR (Architecture Decision Record). The current numbering is:

- ADR-0001: Hub / Worker / WebSocket protocol design
- ADR-0002: pytest plugin design (Locator, auto-wait, expect, fixtures)
- ADR-0003: Test environments (partition model)
- ADR-0004: Inline QGIS spawn helper
- ADR-0005: Label lifecycle and stable identity
- ADR-0006: Hub authentication and remote clients
- ADR-0007: User input and setup
- ADR-0008: MCP gateway in the QGIS plugin

ADRs progress through `Proposed` → `Accepted`. Open an issue (or PR
against the ADR file) to propose a new one. Keep ADRs focused on
architecture trade-offs rather than implementation detail; reference
implementations live in code, not in ADRs.

## Commit messages

Conventional-ish prefixes are preferred but not enforced:

- `feat:` new user-visible feature
- `fix:` bug fix
- `refactor:` no behavior change
- `docs:` documentation only
- `test:` test code only
- `ci:` GitHub Actions, build system
- `chore:` version bumps, repo plumbing

Imperative mood, present tense. Body explains *why* when the *what* is
non-obvious. Keep summary lines under ~72 characters.

## Pull requests

- Target the `dev` branch. `main` tracks released versions.
- One logical change per PR. Squash before merge if the PR has commit
  noise.
- All CI jobs must be green (Ubuntu + Windows × Python 3.10/3.11/3.12, TLS
  tests, lint).
- For new features, include tests. For bug fixes, include a regression
  test that fails before the fix.
- Update `CHANGELOG.md` under `[Unreleased]` if the change is
  user-visible.

## Releasing

The maintainer cuts releases. Process:

1. Bump version in all three places: `packages/qgis-puppeteer/pyproject.toml`,
   `packages/pytest-qgis-puppeteer/pyproject.toml`,
   `plugins/qgis_puppeteer/metadata.txt`. Then run `scripts/sync_plugin.py`.
2. Move `[Unreleased]` notes under a new `[X.Y.Z]` section in `CHANGELOG.md`.
3. Tag `vX.Y.Z` on `main` after merging from `dev`.
4. Upload the plugin folder as a zip to the QGIS Plugin Repository.

## License

By contributing, you agree your contributions are licensed under the
license of the package you are touching:

- `packages/qgis-puppeteer/` and `packages/pytest-qgis-puppeteer/`:
  Apache-2.0
- `plugins/qgis_puppeteer/qgis_plugin/`, `plugins/qgis_puppeteer/metadata.txt`
  / `icon.png`, and `plugins/tests/`: GPL-3.0-or-later (the rest of
  `plugins/qgis_puppeteer/` is a copy of the Apache-2.0 library; change it
  under `packages/`)

This dual-license setup exists because the QGIS plugin links against
QGIS at runtime (which is GPL); the standalone Python packages do not.
