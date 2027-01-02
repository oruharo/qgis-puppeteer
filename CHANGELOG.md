# Changelog

User-visible changes of each version. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

The first public release: control a running QGIS from Claude, pytest and Python scripts.
Everything is in one QGIS plugin, for QGIS 3.34 and later, including QGIS 4, with nothing
else to install in QGIS.

### Added

- **Connection.** A Hub on your computer connects clients with one or more QGIS. It starts
  with QGIS, listens on a port that the operating system picks, and accepts only clients that
  know its token. With `--listen` it also accepts other machines, over TLS.
- **Claude.** An MCP server that runs on QGIS's own Python. The plugin's menu copies the
  configuration for Claude Desktop and the command for Claude Code. There are tools for layers,
  selections, the map, widgets, dialogs, messages and Python code. Code that is not known to
  be harmless runs only after you allow it.
- **pytest.** A `qgis` fixture that starts QGIS for the tests, and a `Locator` API that waits
  until a widget can be operated. `expect()` repeats a check until it holds.
- **Widgets as a person uses them.** `fill`, `select`, `check` and `press` reach the signals an
  application waits for. `set_value` prepares a state without them. Tables, trees, popup menus,
  modal dialogs, and the mouse and keys on the map work too.
- **Several ways to start QGIS in tests.** Named configurations in `qgis_environments.toml`, a
  new QGIS for one test (`@pytest.mark.fresh_qgis`), and `spawn_qgis()` inside a test.
- **Failures that do not reach the screen.** Uncaught Python exceptions fail the test.
  Messages in the QGIS log, and dialogs or edits that a test leaves behind, can be checked too.
- **Help after a failure.** A failed test leaves a folder with screenshots, the widgets on
  screen, every call it made and the logs. Passwords are hidden in it.
- **Map images** with a fixed extent, size and resolution, for comparing results.
- **Recording.** What an agent did in QGIS can be recorded, to turn it into a test.
- **Extension.** Another QGIS plugin can add its own commands.

[Unreleased]: https://github.com/oruharo/qgis-puppeteer/commits/dev
