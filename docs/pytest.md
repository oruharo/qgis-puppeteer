# The pytest plugin

Pytest plugin for E2E testing QGIS (`pytest_qgis_puppeteer`).

## Features

- **Playwright-style Locator API** — `qgis.locator({...})` with auto-wait
- **Auto-wait** for actionability (existence / visibility / enabled / not covered / editable)
- **Web-first assertions** — `expect(locator).to_have_text(...)` with built-in retry
- **Strict mode selector** — multi-match without `index` raises `SelectorAmbiguousError`
- **Modal dialog support** — works inside `exec()` event loops
- **Test environments** — partition tests by QGIS startup config via `qgis_environments.toml` + `@pytest.mark.qgis_env(...)`
- **Inline spawn helper** — `spawn_qgis()` context manager for tests where startup options *are* the test subject
- **Diagnostic bundles** on failure (screenshots, UI snapshots, instance list)
- **Multi-QGIS support** for parallel testing

## Installation

It is part of the QGIS Puppeteer plugin.

1. Install the QGIS Puppeteer plugin in QGIS.
2. Install pytest in your test environment: `pip install pytest`.
3. In QGIS, choose *Plugins → QGIS Puppeteer → Copy pytest setup command* and run what it copied
   in that environment, once.

The `qgis` fixture is synchronous, so pytest is all it needs. If you also write `async def` tests,
for example with `AutomationClient`, install `pytest-asyncio` yourself.

## Configuration

### Simple case — direct executable

```toml
# Your project's pyproject.toml
[tool.pytest.ini_options]
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
qgis_args = ["--profile", "test"]
qgis_startup_timeout = 30
```

Pass `--profile` and the profile name as separate items: QGIS ignores
`--profile=test` and silently starts with the `default` profile. The QGIS
Puppeteer plugin must be installed and enabled in the profile the tests use
(`test` here), not only in `default`; see the
[pytest quickstart](user-guide.md#quickstart-pytest-e2e)
in the user guide.

`qgis_python` (the QGIS-bundled Python launcher used to spawn the Hub
subprocess) is found next to `qgis_bin`: `python-qgis-ltr.bat` for
`qgis-ltr-bin.exe`, `python-qgis.bat` for `qgis-bin.exe`. If it is not there,
`$OSGEO4W_ROOT/bin` is searched. Set it explicitly only if neither has it, for
example when you start QGIS through `qgis_command`:

```toml
qgis_python = "C:/Program Files/QGIS 3.34.6/bin/python-qgis-ltr.bat"
```

### Custom launcher — host-specific spawn

If your app starts QGIS through a wrapper script that needs to set up
environment variables (host-specific config, DB connection info, etc.)
before QGIS launches, use `qgis_command` instead of `qgis_bin`:

```toml
[tool.pytest.ini_options]
qgis_command = ["scripts/launcher.bat", "--config", "e2e", "--feature", "auth"]
```

When `qgis_command` is set, it is used instead of `qgis_bin` / `qgis_args`,
which are then ignored. A relative path in `pyproject.toml` is looked up from
pytest's rootdir. The plugin
still injects `QPUPPETEER_HUB_FILE` / `QPUPPETEER_TRUSTED_MODE` /
`QPUPPETEER_ALLOW_TEST_HANDLERS` into the spawn env — your wrapper just needs
to inherit and forward them to QGIS. Any other `QPUPPETEER_HUB_*` variable
inherited from your shell is removed, so QGIS always joins the Hub pytest
started.

The plugin is auto-loaded via `entry_points`; no manual `pytest_plugins` setup
needed.

Override via environment variables:
- `QPUPPETEER_QGIS_BIN` / `QPUPPETEER_QGIS_COMMAND`
- `QPUPPETEER_QGIS_PYTHON`
- `QPUPPETEER_E2E_USE_RUNNING_QGIS=1` — reuse existing QGIS instance (dev mode).
  pytest connects to the Hub in `QPUPPETEER_HUB_FILE`, or in the default Hub
  file when it is not set

### Full control — fixture override

For maximum flexibility (multi-step setup, post-spawn assertions, custom
teardown), override the `qgis_process` fixture in your `conftest.py`:

```python
# your_project/test_e2e/conftest.py
import pytest

@pytest.fixture(scope="session")
def qgis_process(qgis_client, my_custom_setup):
    # QGIS finds the Hub through QPUPPETEER_HUB_FILE=qgis_client.hub_file
    # ... spawn QGIS your way, yield, teardown ...
```

The other fixtures (`qgis_hub_process`, `qgis_client`, `qgis`) continue to
work as-is.

## Test environments — partition different test groups by QGIS config

When different test groups need different QGIS startup configurations
(e.g., authentication on vs off, LTR vs latest, online vs offline), use
the **environments** feature.

Define environments in `qgis_environments.toml` at your project root (or under
`test_e2e/`):

```toml
[[environments]]
name = "smoke"
qgis_args = ["--profile", "test"]

[[environments]]
name = "with_authentication"
qgis_args = ["--profile", "auth_test"]
env = { MYAPP_AUTH_ENABLED = "1" }

[[environments]]
name = "qgis_lts"
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"

[default_environment]
strategy = "named"
default_name = "smoke"
```

Tag tests with `@pytest.mark.qgis_env(<name>)` to assign them to an
environment. Tests are filtered by `--qgis-env=<name>`:

```python
import pytest


@pytest.mark.qgis_env("with_authentication")
def test_login_flow(qgis): ...


@pytest.mark.qgis_env("qgis_lts", "smoke")  # opt-in cartesian
def test_basic_open_project(qgis): ...
```

```bash
pytest --qgis-env=smoke              # only tests assigned to "smoke"
pytest --qgis-env=with_authentication  # only auth tests, run with auth env
pytest                            # default_name env (here: "smoke")
pytest --qgis-env=smoke,with_authentication  # these envs, one after another
pytest --qgis-env=all                  # every env, one after another
pytest --qgis-list-envs                # print the envs and exit
```

A marker that names an environment missing from `qgis_environments.toml`, or an
unknown key in that file, stops pytest with a usage error before any test runs.

With several envs, pytest runs each env in its own child run and combines
their exit codes. This is not tested together with pytest-xdist. See the
[user guide](user-guide.md#3-test-environments複数-qgis-構成の宣言的切替)
for the rules.

### Inline spawn — when startup options are the test subject

When the test's purpose is to verify the QGIS startup option itself
(e.g., does `--clean-canvas` actually clear state? does `--profile X`
load the right plugins?), put the option directly in test code instead
of hiding it behind a fixture or `qgis_environments.toml`:

```python
from pytest_qgis_puppeteer import spawn_qgis

QGIS_BIN = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"


def test_clean_canvas_clears_layers(qgis_client):
    with spawn_qgis(
        automation_client=qgis_client,
        qgis_bin=QGIS_BIN,
        args=["--clean-canvas"],
    ) as worker:
        n = qgis_client.execute_python(
            "_result = len(QgsProject.instance().mapLayers())",
            instance=worker.instance_id,
        )
        assert n == 0
```

> `execute_python` returns the value the code assigns to **`_result`** (an
> explicit convention — no implicit "last expression" magic, so behavior never
> depends on code-string syntax). No `_result` → returns `None` (side-effect
> call). JSON-serializable values keep their type. It is **fail-fast** so a test
> never proceeds on a wrong value: a worker-side exception raises
> `WorkerCodeError` (with the worker traceback); a non-serializable `_result`
> (e.g. a live `QgsVectorLayer` — convert to plain data in the worker first)
> raises `NonSerializableResultError`; a confirm gate (worker not in trusted
> mode) raises `ConfirmationRequiredError`. Need stdout/stderr or to branch on
> success without raising? Use `execute_python_detailed(code) -> ExecResult`.

Each `spawn_qgis(...)` block reuses the session's Hub but spawns a fresh
Worker. Multiple `spawn_qgis()` calls (or coexistence with the
`qgis_process` fixture) all register to the same Hub — switch between
them with `qgis_client.use_instance(worker.instance_id)`. The choice
ends with the test: the next test's `qgis` goes to the session QGIS again.

## Minimal example

```python
def test_login(qgis):
    # Opening the project shows a modal dialog. Open it from a timer: read() itself does not
    # return until the dialog is closed, and execute_python() would time out waiting for it.
    qgis.execute_python("""
from qgis.PyQt.QtCore import QTimer
QTimer.singleShot(0, lambda: QgsProject.instance().read("C:/path/to/test_project.qgs"))
""")
    qgis.wait_for_modal(title_contains="Login")

    # Operate inside the modal (auto-wait built into Locator)
    qgis.locator({"object_name": "username", "scope": "modal"}).fill("user")
    qgis.locator({"object_name": "password", "scope": "modal"}).fill("pass")
    qgis.locator({"object_name": "login_btn", "scope": "modal"}).click()

    qgis.wait_for_modal_closed()

    assert qgis.locator({"object_name": "status"}).get_text() == "Logged in"
```

> The full guide (selector cheatsheet, dialog handler, multi-instance, troubleshooting) lives in the [User Guide](user-guide.md).

## Locator API

```python
btn = qgis.locator({"object_name": "save_btn", "scope": "modal"})
btn.click()  # auto-wait + click
btn.fill("hello")  # for input widgets (auto-waits for editable=True)
btn.select("option")  # ComboBox / Tab / List
btn.check()  # CheckBox / RadioButton → True
text = btn.get_text()
visible = btn.is_visible()
```

Selectors:
- `object_name`: Qt `objectName()`
- `text`: button/label/action text
- `class`: Python class name
- `title`: window title
- `label`: associated `QLabel.buddy()` text (Playwright `getByLabel`)
- `placeholder`: `placeholderText()` of LineEdit/TextEdit
- `scope`: `"modal"` (default) / `"active_window"` / `"any"`
- `root_object_name`: top-level filter
- `index`: pick N-th match (without it, multi-match raises `SelectorAmbiguousError`)

An unknown key, a value of the wrong type, an unknown `scope` or a broken regular expression
raises `InvalidSelectorError` (a `ValueError`) when the locator is created.

See [User Guide §Selector reference](user-guide.md#selector-リファレンス) for examples.

## Diagnostic bundles

On test failure, the plugin writes a diagnostic bundle to
`outputs/diagnostics/{test_name}_{timestamp}/` (with `-2`, `-3`, ... if that folder
already exists):

```
screenshot.png            - image of the map canvas (not the main window or dialogs)
snapshot_ui.json          - qgis_snapshot_ui output (UI tree)
list_instances.json       - registered Worker instances at failure time
meta.json                 - test id, resolved QGIS settings, exception, env name
traceback.txt             - pytest's failure text
uncaught_exceptions.json  - Python exceptions QGIS did not catch during the test
qgis_messages.jsonl       - the QGIS message log
hub_stdout.log / hub_stderr.log  - the Hub's last 500 lines
actions.jsonl             - every call the test sent to QGIS, one per line
screenshots/              - a canvas image after each call (actions.jsonl points to it)
qgis-<name>/              - the same QGIS files for every other connected QGIS
```

When using `--qgis-env=<name>` (see "Test environments" above), bundles are
nested under the env name: `outputs/<env_name>/diagnostics/...`.

Configurable via `[tool.pytest.ini_options]`:
- `qgis_diag_dir`: output directory (default `outputs/diagnostics`)
- `qgis_diag_capture_screenshots`: set `false` to skip the image after each
  call (default `true`)

## Architecture

- [ADR-0002 E2E Test Architecture](architecture/0002-e2e-test-architecture.md) — Locator, auto-wait, expect, fixtures
- [ADR-0003 Test Environments](architecture/0003-test-environments.md) — partition model for `qgis_env` marker
- [ADR-0004 Inline spawn helper](architecture/0004-inline-qgis-spawn-helper.md) — `spawn_qgis()` context manager
