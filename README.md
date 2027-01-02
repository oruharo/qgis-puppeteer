# QGIS Puppeteer

> Control a running QGIS from Claude, pytest and Python scripts.

[![CI](https://github.com/oruharo/qgis-puppeteer/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/oruharo/qgis-puppeteer/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/License-GPL_3.0_or_later-blue.svg)](LICENSE)
[![QGIS 3.34+ and 4](https://img.shields.io/badge/QGIS-3.34%2B%20and%204-589632.svg)](https://qgis.org/)

- **Let Claude work in QGIS**: list layers, select features, operate dialogs, take map images,
  run Python code that you allowed.
- **Test your QGIS plugin from the outside**: pytest starts QGIS, clicks and types as a person
  does, waits for the screen, and leaves screenshots and logs when a test fails.
- **Automate QGIS from a script**, one QGIS or several at the same time.

Everything is in one QGIS plugin. It needs QGIS 3.34 or later and nothing else in QGIS.

![A Hub connects Claude, pytest and scripts with one or more QGIS](docs/images/architecture.svg)

## Quick start

Install the plugin: copy `plugins/qgis_puppeteer/` into the plugin folder of your QGIS profile,
keeping the folder name, and enable *QGIS Puppeteer* in the Plugin Manager. On Debian and Ubuntu,
install the package `python3-pyqt5.qtwebsockets` too. Then choose what you need from the menu
*Plugins → QGIS Puppeteer*:

![The menu copies the settings for Claude Desktop, Claude Code and pytest](docs/images/plugin-menu.png)

### Claude

1. Choose *Copy Claude Desktop configuration*, paste it into `claude_desktop_config.json`, and
   restart Claude Desktop. For Claude Code, choose *Copy Claude Code command* and run it.
2. With QGIS open, ask Claude: "List the layers in QGIS."

### pytest

1. Run `pip install pytest` in the Python environment of your tests (Python 3.10 or later).
2. Choose *Copy pytest setup command* and run it once in that environment.
3. Name your QGIS in `pyproject.toml`:

   ```toml
   [tool.pytest.ini_options]
   qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
   ```

4. Write a test:

   ```python
   def test_login(qgis):
       qgis.locator({"object_name": "username"}).fill("user")
       qgis.locator({"object_name": "password"}).fill("pass")
       qgis.locator({"object_name": "login_btn"}).click()
       qgis.wait_for_modal_closed(timeout_s=5)
       assert qgis.locator({"object_name": "status"}).get_text() == "OK"
   ```

## Documentation

[The documentation](docs/README.md) starts with [Getting started](docs/getting-started.md) and
has a page for each thing you may want to do.

## Contributing

Please open an issue before a larger change. [CONTRIBUTING.md](CONTRIBUTING.md) explains the
repository, the tests and the checks, and [Architecture](docs/architecture.md) how the parts
work together. [CHANGELOG.md](CHANGELOG.md) lists what changed for users.

## License

[GPL-3.0-or-later](LICENSE)
