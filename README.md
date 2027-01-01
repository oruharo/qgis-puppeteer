# qgis-puppeteer

> Control QGIS from Claude Desktop and pytest via WebSocket.

[![CI](https://github.com/oruharo/qgis-puppeteer/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/oruharo/qgis-puppeteer/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)

## What is this?

`qgis-puppeteer` is a remote-control framework for QGIS:

- **Claude Desktop / MCP integration** — let LLM agents control QGIS via the [Model Context Protocol](https://modelcontextprotocol.io/)
- **pytest E2E testing** — write Playwright-style E2E tests for QGIS plugins, including modal dialogs
- **Multi-instance support** — operate multiple QGIS processes from a single Hub
- **Direct Python API** — embed QGIS automation in any script

## Architecture

![Architecture overview](docs/architecture/assets/readme-architecture.svg)

See [docs/architecture/0001-qgis-puppeteer-architecture.md](docs/architecture/0001-qgis-puppeteer-architecture.md) for full design (with the detailed diagram at [docs/architecture/assets/0001-architecture.svg](docs/architecture/assets/0001-architecture.svg)).

## Packages

| Package | Distributed via | Role | License |
|---|---|---|---|
| [qgis-puppeteer](packages/qgis-puppeteer/) | inside the plugin | Core: Hub / Worker / Client / MCP gateway (no dependencies) | Apache-2.0 |
| [pytest-qgis-puppeteer](packages/pytest-qgis-puppeteer/) | inside the plugin | Pytest plugin for E2E testing QGIS | Apache-2.0 |
| [QGIS Puppeteer plugin](plugins/qgis_puppeteer/) | QGIS Plugin Repo | The one thing to install. The folder is self-contained: it carries copies of both packages above | GPL-3.0-or-later |

## Quick start

The QGIS plugin is the only thing of this project that you install, for Claude, for pytest and
for your own scripts.

### For Claude Desktop users

Everything Claude needs is in the QGIS plugin. You do not need Python, pip or uv.

1. Install the QGIS Puppeteer plugin: copy `plugins/qgis_puppeteer/`
   into your QGIS plugin directory, keeping the folder name `qgis_puppeteer`, and enable
   "QGIS Puppeteer" in the Plugin Manager (the QGIS Plugin Repository entry will be added
   once the project is tagged).
2. In QGIS, choose *Plugins → QGIS Puppeteer → Copy Claude Desktop configuration* and paste
   the result into `claude_desktop_config.json` (if the file already has `mcpServers`, add
   only the `qgis-puppeteer` entry to it). For Claude Code, choose *Copy Claude Code command*
   and run what it copied.
3. Restart Claude Desktop.

Done. Claude can now call tools like `mcp__qgis-puppeteer__qgis_list_layers`.

The configuration names one launcher file outside the QGIS profiles, and the plugin keeps that
file pointing at an installed copy of itself, so adding or removing QGIS versions and profiles
does not break it.

To reach a QGIS on another machine, or the one on Windows from WSL, see the
[User Guide](docs/user-guide.md).

### For pytest E2E testing

1. Install the QGIS Puppeteer plugin as above.
2. Install pytest in your project's Python environment (`pip install pytest`).
3. In QGIS, choose *Plugins → QGIS Puppeteer → Copy pytest setup command*, and run what it
   copied in that environment, once. It lets the environment read the plugin's `for_python`
   folder; nothing is downloaded or copied, and updating the plugin updates both sides.

In your project's `pyproject.toml`:
```toml
[tool.pytest.ini_options]
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
```

Write a test:
```python
def test_login(qgis):
    qgis.locator({"object_name": "username"}).fill("user")
    qgis.locator({"object_name": "password"}).fill("pass")
    qgis.locator({"object_name": "login_btn"}).click()
    qgis.wait_for_modal_closed(timeout_s=5.0)
    assert qgis.locator({"object_name": "status"}).get_text() == "OK"
```

## Documentation

- **[User Guide](docs/user-guide.md)** — install, quickstarts (Claude Desktop / pytest / Python), selector reference, Locator API, dialog handler, troubleshooting
- [QGIS Puppeteer Architecture (ADR-0001)](docs/architecture/0001-qgis-puppeteer-architecture.md) — Hub / Worker / WebSocket protocol design
- [E2E Test Architecture (ADR-0002)](docs/architecture/0002-e2e-test-architecture.md) — Locator, auto-wait, diagnostic bundle, Roadmap
- [Test Environments (ADR-0003)](docs/architecture/0003-test-environments.md) — declarative QGIS launch configurations per test set (partition model)
- [Inline spawn helper (ADR-0004)](docs/architecture/0004-inline-qgis-spawn-helper.md) — `spawn_qgis()` context manager for tests where QGIS startup options *are* the test subject
- [Label lifecycle & stable identity (ADR-0005)](docs/architecture/0005-label-lifecycle-and-stable-identity.md) — *Accepted*: same-label restart as a first-class flow; pid-independent instance_id; `launch_token` correlation; supersedes ADR-0001 §5 label/identity rules
- [Hub authentication & remote clients (ADR-0006)](docs/architecture/0006-hub-authentication-and-remote-clients.md) — *Accepted*: the Hub file and token, the hello/proof greeting (protocol 2), tolerant decoding, and clients on other machines over TLS (`--listen`)
- [MCP gateway in the plugin (ADR-0008)](docs/architecture/0008-mcp-gateway-in-the-plugin.md) — the gateway runs on QGIS's own Python, with its own small MCP server and WebSocket client
- [User input & setup (ADR-0007)](docs/architecture/0007-user-input-and-setup.md) — *Accepted, not yet implemented*: `fill` / `select` / `check` / `uncheck` go the way a person does, so the app's user-only signals fire; `set_value` sets up preconditions; one MCP tool per Locator method

## Roadmap

Forward-looking items are tracked in the ADRs:

- ADR-0001 `## Roadmap`: configurable `Origin` allow-list, `qgis_launch_instance` MCP tool, MCP `entry_points` mixin pattern, dynamic handler load/unload
- ADR-0002 `## Roadmap`: pytest-xdist parallel execution, multi-instance test scenarios, HTML summary reporter, signal-based test handlers, flaky auto-detection

## License

- Core (`qgis-puppeteer`) and pytest plugin (`pytest-qgis-puppeteer`): **Apache-2.0**
- QGIS plugin (`plugins/qgis_puppeteer/`): **GPL-3.0-or-later**. Its own code is
  `qgis_plugin/`; the rest of the folder is a copy of the Apache-2.0 core

See individual package `LICENSE` files for details.

## Contributing

Contributions welcome. Please file an issue first for non-trivial changes.
See [CONTRIBUTING.md](CONTRIBUTING.md) for repository layout, dev setup,
ADR workflow, and PR conventions.

A condensed [CHANGELOG](CHANGELOG.md) tracks user-visible changes per
release.
