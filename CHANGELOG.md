# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `pytest_qgis_puppeteer` exports `Canvas`, `ModalBlockedError`, `QgisNotAnsweringError`,
  `RequestError` and `SessionQgis` (the value of the `qgis_process` fixture).

- `qgis.wait_for_exit(timeout_s=30)` waits until the current QGIS has ended by itself,
  also in a `fresh_qgis` test. `SessionQgis` and `SpawnedWorker` have the same method.
  It waits for QGIS itself, not for the launcher that started it.

- `qgis_render_map` and `qgis_screenshot` return `skipped_layers`: the layers
  that were not drawn, and why (broken, out of the scale, time or z range,
  outside the extent, no features).

- `qgis_set_canvas_extent` returns `requested_extent` and `crs`;
  `qgis_get_canvas_extent` returns `crs`.

- A dialog handler with `action="button"` also finds buttons outside a
  `QDialogButtonBox` (wizards, progress dialogs, plain buttons). If several have
  the same text, none is pressed (`dialog_button_ambiguous`).

- `get_value()` and `to_have_value()` work on date and time fields.

- `check`, `uncheck` and `set_value` work on checkable group boxes.

- Click results include `pressed_widget`, `accepted: false` with a `hint`, and
  `menu_opened` when they apply. New error codes: `menu_not_opened` and
  `no_item_at_point`.

- **`qgis_inspect_widget`** (MCP) and **`inspect_widget()`** (pytest) read one
  widget once: `status` (`found`, `not_found`, `ambiguous`, or `elsewhere` when
  only another visible window has it), the number of visible matches, whether it
  can be acted on, and its `value`, `text`, `checked` and `row_count`. All waits,
  checks and reads now use it.

- Snapshots have `other_windows`: visible windows that are neither dialogs nor
  the main window.

- Cancelling a call (for example with `asyncio.wait_for`) drops the request if
  QGIS has not started it yet. A request that is already running is not stopped.
  Cancelled MCP calls are kept in the recording, with the code `cancelled`.

- `signal_spy_get_emissions()` returns `dropped`, the number of emissions
  discarded because of `max_emissions`.

- Exceptions in Python threads and in `__del__` are recorded with the other
  uncaught exceptions, so they also fail a test while
  `qgis_fail_on_uncaught_exception` is on.

- The diagnostic bundle includes every connected QGIS (`qgis-<name>/`), and
  `meta.json` lists the ones that could not be read (`not_collected`).

- `QgisCheckSkippedWarning` tells you when the check for uncaught exceptions or
  logged messages could not run.

- **New error codes: `instance_lost`, `result_too_large` and
  `evicted_by_takeover`.** `instance_lost` means that QGIS disconnected after
  the Hub had sent it the command, so the command may have run;
  `instance_not_found` now always means that nothing was sent.
  `result_too_large` means that the command ran but its result was over 64 MiB.
  `evicted_by_takeover` means that another QGIS took over the label.

- **`timeout_s` for long work.** `qgis_execute_python`,
  `qgis_execute_with_permission` and `qgis_render_map` (MCP, up to 300 s) and
  pytest's `call()`, `execute_python()`, `execute_python_detailed()`,
  `render_map()`, `snapshot_ui()`, `inspect_widget()` and `read_cell()` can
  wait longer, or shorter, than 30 s for QGIS.

- **`QgisCommandError`** in `pytest_qgis_puppeteer`, the parent of
  `WidgetOperationError`, with `command`, `error`, `message`, `details` and
  `result`.

- **`overwrite`** for the MCP tools `qgis_screenshot` and `qgis_render_map`.

- **The QGIS plugin is all you need to use QGIS from Claude (ADR-0008).** The
  MCP gateway in the plugin now runs on the Python that comes with QGIS, so
  Python, pip or uv are no longer needed for it. *Plugins → QGIS Puppeteer*
  copies the configuration for Claude Desktop or the command for Claude Code.
  Both name one launcher file outside the QGIS profiles
  (`%LOCALAPPDATA%\qgis_puppeteer\mcp.cmd` on Windows). The plugin points it at
  the newest installed plugin and repairs it when that one is gone. A QGIS
  started with `QPUPPETEER_HUB_FILE`, such as one that pytest starts, leaves it
  alone. Checked with Claude Code on Windows; not yet with Claude Desktop, macOS
  or Linux.

- **The QGIS plugin also carries the pytest side (ADR-0008).** Run
  `for_python/qgis_puppeteer_setup.py` in the plugin folder once with the Python
  of your tests or scripts (*Plugins → QGIS Puppeteer → Copy pytest setup
  command* copies the command). `import qgis_puppeteer` and pytest's `qgis`
  fixture then come from the plugin, so updating the plugin updates both sides.

- **QGIS 4 (Qt 6).** The plugin, the Hub and the Worker now run on PyQt6 as
  well as PyQt5, from one source and one plugin zip (`metadata.txt` has
  `qgisMaximumVersion=4.99`). They take the PyQt that the running QGIS uses,
  so QGIS 3 and QGIS 4 can share one OSGeo4W installation. Checked in QGIS
  3.34.6, 3.44.17 and 4.4.1 on Windows.

- **The plugin's description says that it runs Python code.** The text in the
  QGIS plugin manager now says that connected clients can run arbitrary Python
  code in QGIS, and how that is permitted.

- **A register timeout names PYTHONFAULTHANDLER when QGIS wrote nothing to
  stderr.** When QGIS starts without a stderr (for example, a launcher .bat
  that runs it with `start`, which gives a GUI program no standard handles)
  and `PYTHONFAULTHANDLER` or `PYTHONDEVMODE` is set to a non-empty value,
  even `0`, the Python in QGIS cannot enable faulthandler and fails to start,
  so the Worker never registers. `WorkerRegisterTimeout` now says so when it
  sees that variable in the environment given to QGIS and no stderr line, and
  how to give QGIS an empty value from `pytest_qgis_before_spawn`. The user
  guide's Troubleshooting has the causes and the fixes.

- **pytest warns when the Hub or QGIS runs another qgis-puppeteer.** The
  pytest plugin compared only the source fingerprint of the plugin in QGIS,
  which says nothing when the versions differ. It now warns when the Hub's or
  a QGIS's `package_version` is not its own `qgis_puppeteer.__version__`, and
  compares the fingerprint only when the versions match.

- **The Hub's exit code says why it stopped.** `python -m qgis_puppeteer.hub`
  exits with `0` when it stops normally (idle shutdown, a signal), `1` when
  it cannot listen, `2` when it cannot write the Hub file, and `3` when a
  live Hub already uses the same Hub file (it leaves that file alone). The
  QGIS plugin and the pytest plugin report the code when the Hub they start
  exits early (`qgis_puppeteer.hub_spawn.HUB_EXIT_*`).

- **The Hub file.** When the Hub listens it writes its address and a token,
  new each start, to a file only its user can read (`hub.json` under
  `%LOCALAPPDATA%\qgis_puppeteer` on Windows, `$XDG_RUNTIME_DIR/qgis_puppeteer`
  or `~/.local/state/qgis_puppeteer` elsewhere; the folder 0700 and the file
  0600 on POSIX), replacing it in one step, and removes it when it stops
  unless another Hub has written it since. The QGIS plugin, the MCP gateway,
  `AutomationClient` and the pytest plugin read the token from it for the
  greeting, so another user of the machine cannot drive your QGIS. The
  environment variable `QPUPPETEER_HUB_FILE` moves it for all of them, the
  Hub takes `--hub-file`, `AutomationClient` takes `hub_file=` (or the token
  itself as `token=`), and `E2EAutomationClient` takes `hub_file=` and
  exposes it as `hub_file`. The pytest plugin gives the Hub it starts a file
  of the session's own (in dev mode it reads the running Hub's), and
  `spawn_qgis` points the QGIS it starts at it. A
  missing or unreadable file raises `HubFileError`, an `OSError`, so the MCP
  gateway reports it as `hub_unreachable`; `qgis_puppeteer.hub_file` reads
  and writes the file.

- **Clients on other machines, over TLS (`--listen`).** The Hub listens on
  127.0.0.1 only, unless it is started with `--listen <IP>:<port>` (a fixed
  port; `0.0.0.0`, `::` or one of the machine's addresses). It then also
  accepts clients on that address, over TLS only (`wss://`), with a token of
  their own: the network side takes clients, and refuses a Worker's
  `register` as `unauthorized` (QGIS is always on the Hub's machine), and the
  local token does not open it. The network token, a self-signed certificate
  and its RSA key, made once in pure Python by `qgis_puppeteer.selfsigned`,
  are kept in a remote folder (`--remote-dir`, by default
  `%LOCALAPPDATA%\qgis_puppeteer\remote` on Windows and
  `qgis_puppeteer/remote` under `$XDG_STATE_HOME` or `~/.local/state`
  elsewhere) and reused on each start; `--rotate` makes new ones. The Hub
  writes `remote/hub.json` there to copy to the client machine and point
  `QPUPPETEER_HUB_FILE` at: the network addresses, the network token and
  `tls.fingerprint_sha256`, without a `pid`, left in place when the Hub stops.
  A Hub started with `--listen` does not stop when idle. It exits with `2`
  when it cannot keep the token and key, and `1` when its Qt has no TLS.
- **Clients pin the Hub's certificate.** When the Hub file has `tls`,
  `AutomationClient`, `find_live_hub` / `greet_hub` (`tls_fingerprint=`) and
  the pytest plugin connect over TLS and check that the certificate's SHA-256
  is the fingerprint in the file before the greeting; when it is not, they
  close the connection and raise `HubAuthError` (`HubFingerprintError`, a
  `HubProbeError`, in `greet_hub`) without trying the other addresses;
  `find_live_hub` then returns `None`. A `tls` without a usable
  fingerprint is a `HubFileError`.
- **The address can be overridden.** `AutomationClient(address=...)`,
  `find_live_hub(path, address=...)`, `E2EAutomationClient(address=...)` and
  the pytest option `--qgis-hub-address` (dev mode only) connect to that
  `host:port` instead of the Hub file's addresses, still with the file's token
  and fingerprint: for a Hub reached through an address it does not know,
  such as a port forwarded by a VM's NAT.

- **`HubAuthError`.** `AutomationClient.connect()` raises it when the other
  end is not a Hub it can trust: no `hello` came, the first message was not
  `hello` (not a Hub, or an older Hub), or `register_ack` did not carry the
  matching `hub_proof`.

- **The package version is reported.** `qgis_puppeteer.__version__`;
  `InstanceInfo.package_version` (the version of the plugin in each QGIS) in
  `list_instances`; `AutomationClient.hub_package_version`.

- **Check boxes in table, tree and list rows can be set.** `check()` and
  `uncheck()` only worked on check boxes and radio buttons, so a test that had
  to tick a row of a tree of conditions, or turn off one class of a layer's
  legend in the layer tree, called `setCheckState` or the layer tree model
  through `execute_python`. `Locator.check(cell=...)` / `uncheck(cell=...)`
  (MCP: `qgis_set_widget_value` with `cell`) now set the check box of the row
  that `cell` names, in the same forms as `click(cell=...)`, opening collapsed
  parents. They set it only when a person could click it (the item is enabled,
  user-checkable and shows a check box, and its column is shown), through the
  model's `setData` as the item delegate does, so `itemChanged` /
  `dataChanged` and the legend's own handling run as for a click; the check
  state is read back as `"checked"` / `"unchecked"` / `"partial"`.
  `expect(locator).to_be_checked(cell=...)` waits for it, and
  `E2EAutomationClient.read_cell()` (MCP: `qgis_read_rows` with `cell`) reads
  one cell.

- **`qgis_wait_for` MCP tool.** An MCP client had no way to wait: after a
  `wait=false` click it called `qgis_snapshot_ui` again and again to see
  whether a dialog had opened or a button had become enabled, each time
  reading the whole UI tree. The tool waits inside the gateway, checking every
  0.25 s, until a widget is visible / hidden / enabled / disabled / actionable
  / editable, a count of widgets, a text, a value, a check state or a row count
  is reached, or a modal dialog or popup menu opens or closes. It returns what
  it saw last, and on timeout fails with `code=wait_timeout` and that
  observation. The conditions mean the same as pytest's `expect(locator)` and
  `wait_for_modal()` / `wait_for_popup()`, which now share the judgment with
  it, so a recorded wait turns into the matching pytest line.

- **`Locator.count()`** (#41). `expect(locator).to_have_count(n)` waits
  until the count is `n`, so there was no way to read how many widgets match
  right now. `count()` counts once,
  without waiting, and returns 0 when nothing matches; several matches are not
  an ambiguity error. It counts as `to_have_count` does (visible widgets only,
  `index` ignored), and `to_have_count` now polls it.

- **The pytest client answers dialogs** (#40). Dialog handlers had MCP
  tools but no client methods, so tests sent `qgis_register_dialog_handler`
  themselves, named each handler, and a handler they forgot to remove
  stayed for the next test. `register_dialog_handler(predicate, button=...)`
  registers one (by default it presses `button` once) and returns its name,
  which is generated when not given; `unregister_dialog_handler(name)`,
  `list_dialog_handlers()` and `with qgis.dialog_handler(...)` go with it.
  The `qgis` fixture removes the handlers a test registered when the test's
  fixtures have been torn down, and a `once` handler that answered no
  dialog (the dialog the test expected did not come) raises
  `QgisUnusedDialogHandlerWarning`, as does one left at the end of a
  `with` block. `persist=True` keeps a handler across tests.

- **`object_name_re` in selectors** (#39). `object_name` matched only the
  whole name, while QGIS names some windows by a pattern (the attribute
  form opened for a feature is `featureactiondlg:<layer>:<feature id>`).
  `object_name_re` searches the name with a regular expression, as
  `text_re` does the text, in the live resolution and in snapshots.

- **`window` and `class_inherits` in selectors** (#38). No selector
  matched every top-level window, so a test could not wait for "no window
  is open" with `to_have_count(0)`; and `class` compares the Python type
  name, so a window that QGIS's C++ creates, such as the attribute form
  (`QgsAttributeDialog`), which sip wraps as a `QDialog`, could not be
  told apart. `window: true` matches windows (`isWindow()`), and
  `class_inherits` matches by the Qt class lineage (`QObject.inherits()`),
  which also sees Python subclasses. They also work in dialog handler
  predicates.

- **All rows of a table, tree or list can be read** (#36). Snapshots stop
  at 100 rows so that a large table does not swell every response, which
  left no way to check the content of an attribute table. `read_rows()`
  (`Locator`, `E2EAutomationClient`, MCP `qgis_read_rows`) reads them in
  pages of up to 1000 from the Worker and joins them; `start` and
  `max_rows` read a part. `role` picks the value: `display` (default),
  `edit`, `user` (an ID kept on the row), `check` (`checked` /
  `unchecked` / `partial`), `tooltip`, or a Qt role number. `path` (as in
  #30) reads the children of a tree node, a legend's check states for
  instance. A disabled table can be read. `expect(locator).
  to_have_row_count(n)` waits for the number of rows, using the
  snapshot's `row_count`, which is not capped.

- **`title_contains` and `expect(locator).to_have_count(n)`** (#35). Waiting
  for a window to appear or close already works with a Locator and
  `expect(...).to_be_visible()` / `to_be_hidden()`, but `title` matched
  only the whole title, and nothing waited for "no such window" or "n of
  them", since `expect` refuses a selector that matches several.
  `title_contains` matches part of a title, in the live resolution and in
  snapshots. `to_have_count(n)` waits until n visible widgets match the
  selector, so `to_have_count(0)` waits for every matching window to
  close; it accepts several matches, ignores `index`, and does not count a
  window that was closed but not yet deleted.

- **`Locator.close()` closes a window as its close button does** (#34).
  Nothing let a test close a window the way a person does with the title
  bar's ×, so hosts looked up top-level widgets and called `close()`
  themselves. `close()` (`qgis_close_widget`, also an MCP tool) closes the
  window of the selected widget through its `closeEvent` (`reject()` for
  a `QDialog`) and returns `closed: False` when the window refused. It
  takes `wait=False` for a window that asks for confirmation on close. The
  QGIS main window is not closed.

- **A covered point is not clicked** (#33). Mouse input to the map canvas
  and clicks on a table, tree or list cell were sent straight to the
  viewport, so a point under a message bar item, a floating input over
  the canvas or another window was clicked although a person would hit
  the widget on top. The widget at the point (`QApplication.widgetAt()`,
  or the window's `childAt()`) is now checked first; anything other than
  the viewport or its children is `point_covered`, with `covered_by`.
  Widgets transparent for mouse events do not cover. A queued canvas
  action checks again when it is sent.

- **Leftover message bar items** (#32). A message bar item that stays until
  closed (a critical one, for instance) kept covering the top of the map
  canvas for every later test, in the way of clicks and screen
  comparisons. `message_bar` is a new `qgis_leftover_fail` /
  `qgis_leftover_warn` item: an item that was not there at the start and
  has no timeout is reported by level, title and text. Items that close
  themselves after a timeout are not counted, since they are only still
  showing. `qgis_get_leftover_state` returns the items with their
  `duration`.

- **A child row of a tree can be addressed** (#30). `cell` and the row value
  only reached the top level of a tree, so a layer inside a group, a
  setting under a section or a node of a browser tree could not be
  double-clicked, right-clicked or selected. `{"path": ["道路", "国道"]}`
  walks down from the top level, each step a row text (matched as `text`
  is) or a row number, and `column` applies to every step. Collapsed
  parents are expanded right before the click or selection, as a person
  would, and returned as `expanded`; nothing is expanded when the row is
  not found, and a tree that cannot be expanded is `row_collapsed`. A lazy
  model is asked to `fetchMore` first; a `row_not_found` there carries a
  hint to wait and retry. Failures carry the `depth` and `path` where they
  happened. `cell` in the result has the row `path`, and `value_after` of
  a child row is that path (`[1, 0]`; top-level rows stay a number).

  **The snapshot of an expanded tree grows.** A tree now also returns
  `child_rows` (the rows of each expanded node, top-down, as `{"path",
  "rows", "row_count"}`) and `collapsed_rows` (rows with children that are
  collapsed), and `current` of a child row has its `path`. `rows` keeps
  its shape. The names differ from a widget's `children` on purpose. The
  rows together are still capped at 100. Saved snapshots of expanded
  trees (a layer panel with open groups, for one) change, so review the
  difference before updating them.

- **A test can mark the leftovers it is known to leave** (#31). A product
  behaviour that always leaves, say, a map tool switched after certain
  tests produced the same warnings every run and buried new leftovers,
  while dropping the item from the ini hid it for every test.
  `@pytest.mark.qgis_leftover_expected("map_tool", reason="...")` keeps
  those items out of that test's report only; items can be listed, and
  marks on a class or module add up. A marked item that is not left
  behind issues `QgisLeftoverWarning` with the reason, so a fix is noticed
  and the mark removed (not for a test that failed in its call). Marks
  for items the ini does not look at do nothing; an unknown item or
  argument stops the run before any test.

- **State a test leaves behind is found and reported** (#28). The next
  test runs on the same QGIS, so a dialog left open, a layer left in
  editing mode or a map tool left switched changed its outcome without
  anyone seeing why. `qgis_leftover_fail` and `qgis_leftover_warn` (both
  empty by default) choose what to look at from `dialogs`, `popup`,
  `editing_modified` (unsaved changes or an undo history), `editing`
  (editing without changes), `map_tool`, `selection`, `layer_tree`
  (layer, group and legend item check states), `layers` (layers and groups
  added or removed), `active_layer` and `project_dirty`. The state is read
  right before the call and again after all fixtures have torn down, and
  only what was not there at the start is reported, as "what changed from
  what" (`建物 › 滅失済: checked True -> False`); so what a fixture makes and
  cleans up, or a window the host keeps open, is not reported, and the map
  tool is compared with the one at the start rather than with Pan. A
  `qgis_leftover_fail` item errors the test at teardown, and with
  `qgis_auto_fresh_after_failure = session` the session QGIS is restarted
  before the next test; a teardown error now counts as a failure for that
  in general. A `qgis_leftover_warn` item only issues
  `QgisLeftoverWarning`. Nothing is cleaned up, since that could destroy
  the user's data. The Worker reads the requested items in one call,
  `qgis_get_leftover_state`, which the MCP gateway also exposes. Checked
  on QGIS 3.34: a dialog left open errored the test and the restarted QGIS
  had none, and a layer left editing, a switched map tool and an unchecked
  category were warned about by name.

- **A hook right before pytest starts a QGIS** (#29). `spawn_qgis()` took
  fixed `args` and `env`, but nothing let a conftest prepare something for
  *each* start, such as a new profile in a temporary folder, so hosts
  patched internals. `pytest_qgis_before_spawn(config, kind)` is called
  before every start of the session QGIS (`kind` `"session"`, then
  `"restart"`) and of a `fresh_qgis` QGIS (`"fresh"`), and may return
  `{"args": [...], "env": {...}}` for that start only: the args go after
  `qgis_args` (or after a whole `qgis_command`), the env is added to the
  environment's; results from several conftests are combined, and two that
  set one variable to different values are a `UsageError`, as is a wrong
  return value. An exception in it starts no QGIS and errors the test. It
  is not called for a direct `spawn_qgis()` or in dev mode. The added args
  are logged, environment variables by name only. Making a fresh profile
  with only the needed plugins enabled is a user guide example rather than
  a built-in, since which plugins to install is the host's choice. Checked
  on QGIS 3.34 with that example: the session QGIS, its restart and a
  `fresh_qgis` QGIS each started on a new profile with only the core
  plugins and `qgis_puppeteer` active, and the folders were removed at the
  end.

- **Waiting for a popup** (#27). Modals had `wait_for_modal()` /
  `wait_for_modal_closed()`, popups had nothing, so a test that opened a
  menu with `click(wait=False)` polled `active_popup` itself.
  `E2EAutomationClient.wait_for_popup(title_contains=None)` waits for one
  (whose title contains the text, if given) and returns the `active_popup`
  node, `menu_items` included; `wait_for_popup_closed()` waits for it to
  go. The snapshot of a `QMenu` popup now carries its `title()`, the same
  title a dialog handler's predicate matches, since a menu's window title
  is usually empty. No helper that opens and chooses in one call is added:
  with the wait, it is `click(wait=False)`, `wait_for_popup()` and a
  `scope="popup"` click. The user guide also shows how to wait for windows
  with the existing tools.

- **Mouse and keys on the map canvas** (#26). QGIS's map tools (digitizing,
  moving, selecting) act on the mouse and key events the canvas receives,
  and there was no way to send them; tests built `QMouseEvent`s by hand
  through `qgis_execute_python`. `qgis_canvas_mouse` sends a click, double
  click, press, release, move, drag (with the button held through `steps`
  moves between points) or wheel to the canvas's viewport, and
  `qgis_canvas_key` sends a key (by Qt key name or a character; tap, or
  press and release apart for held keys) or types text character by
  character, to the canvas, the focused widget or a selector. Points are
  map coordinates in the canvas's CRS by default (another CRS with `crs`,
  viewport pixels with `pixel`), turned into pixels with the map transform
  at the moment of sending; a click moves to the point first so snapping
  indicators and rubber bands update as for a person; a point outside the
  viewport is refused before anything is sent (`point_outside_canvas`).
  The result gives the pixel, the `map_point` the map tool receives (up to
  half a pixel off the requested point), `map_units_per_pixel`, the current
  `map_tool` and the `extent` after sending. Both take `modifiers`, `wait`
  and a `canvas` selector for a canvas other than the main one. pytest gets
  `qgis.canvas()` with `click`, `right_click`, `dblclick`, `press`,
  `release`, `move`, `drag`, `wheel`, `press_key` and `type_text`, and the
  MCP gateway exposes both tools. Checked on QGIS 3.34: with the standard
  "Add Polygon Feature" tool, three clicks, a Backspace that removed a wrong
  vertex and a right click made one polygon whose vertices were within a
  pixel of the requested points, Escape cancelled a second one, and a wheel
  notch halved the extent's width.

- **A path can be set on QGIS's `QgsFileWidget`** (#25). The file / folder
  picker was `unsupported_widget_type`, so tests reached into its line edit
  by a class name read off the live widget, which a QGIS version could
  break. `qgis_set_widget_value` / `Locator.fill()` now take a single path
  string for it, set through `setFilePath()` and read back with
  `filePath()`, both public QGIS API; a path that does not exist yet is
  accepted (a save target or an output folder), and a spelling difference
  of the same place (`\` or `/`, a trailing separator) is not
  `value_not_applied`. A list of paths is refused (`invalid_value`), and so
  is a widget made read-only with `setReadOnly()`, which in QGIS 3.34
  disables the inner line edit while the widget itself stays enabled and
  has no `readOnly()` getter, so the inner line edit is looked at. The
  snapshot shows `file_path` and `storage_mode`. `qgis.gui` is imported
  only when a widget is looked at, so the module still loads in a Qt-only
  environment. Checked on QGIS 3.34: a `SaveFile`, `GetDirectory` and
  `GetFile` widget took paths with either separator, `filePath()` returned
  them unchanged, and the snapshot showed the path and the mode.

- **Table rows by cell text, double-click and right-click** (#24).
  `qgis_set_widget_value` on a table, tree or list view takes, besides a
  row number, `{"row": N}` or `{"text": cell text, "column": header name
  or index}` (any column when omitted; several matching rows are
  `row_ambiguous`), and selects the whole row through the selection model
  regardless of `selectionBehavior`, so `currentChanged` and
  `selectionChanged` fire as they do for a person. Row numbers follow the
  displayed order, hidden rows are skipped when matching text and refused
  by number (`row_hidden`), and trees are matched at the top level.
  `qgis_click_widget` takes `kind` (`left`, `double`, `right`) and `cell`
  (the same row forms): with either, it sends Qt mouse events to the
  widget or the view's viewport at the cell's centre, press / release /
  double-click / release for a double click so the first press selects the
  row before `doubleClicked` / `cellDoubleClicked`, and a
  `QContextMenuEvent` after a right click so `customContextMenuRequested`
  fires; a menu opened that way is answered with `wait=False` and
  `scope="popup"`. The default left click still uses `click()` /
  `trigger()`. The Locator gains `click(kind=, cell=)` and `dblclick()`,
  the client and the MCP tool pass `kind` and `cell` through. Checked on
  QGIS 3.34: a `QTableWidget` row chosen by its Japanese header and cell
  text fired `currentCellChanged` and `itemSelectionChanged`, a double
  click fired `cellDoubleClicked` after selecting, and a right click
  opened the host's context menu, whose item was chosen through
  `scope="popup"`.

- **Popup menus and file dialogs in E2E** (#22). A menu shown with
  `QMenu.exec()` is not modal, so neither `qgis_snapshot_ui` nor dialog
  handlers saw it. The snapshot has `active_popup` (`activePopupWidget()`;
  a `QMenu` also lists `menu_items` with `text`, `enabled`, `checkable`,
  `checked`, `separator` and `submenu`), and selectors take `scope="popup"`;
  a menu item is matched by `text`, also without `&` and a trailing `(&N)`
  (in the live tree and in snapshot lookups alike), and clicking it chooses
  it the way a person does, so `exec()` returns it (`QAction.trigger()` did
  not). Dialog handlers also answer popups, but only those whose predicate
  says `"popup": true`, so a catch-all `{}` does not close a combo box's
  drop-down; `action="button"` there chooses the item named by `button`.
  Native file dialogs on Windows are not Qt widgets and could not be
  answered: with `QPUPPETEER_QT_DIALOGS=1`, the plugin in a QGIS started by
  pytest (it has a launch token) sets `Qt.AA_DontUseNativeDialogs`, so
  `QFileDialog` and the like are Qt dialogs; a QGIS started by a person is
  left as it is. Checked on QGIS 3.34 (Japanese UI): an item of QGIS's own
  layer tree context menu was chosen by its text, a host menu item chosen
  by a handler led to a confirmation answered by another, and with the
  variable set a `QFileDialog` returned the file whose name was filled in;
  without it the attribute stayed off.

- **Operations that return before the confirmation they open, and dialog
  handlers that press a button** (#21). A button that opens a confirmation
  with `exec()` (`QMessageBox.question` and the like) kept `qgis_click_widget`
  from returning until the confirmation closed, so the call timed out: the
  Worker runs each request on the GUI thread, and the host's code stopped
  there. `qgis_click_widget`, `qgis_set_widget_value`, `qgis_select_features`
  and `qgis_set_canvas_extent` take `wait` (default True, as before);
  `wait=False` queues the operation with `QTimer.singleShot(0, ...)` and
  returns at once with `queued: true`. What can be checked on the spot (the
  widget is found, enabled, writable, of a supported type; the layer exists)
  is still returned, `prior_value` is read before queueing, and a failure
  inside the queued work is recorded in `qgis_get_recent_exceptions` as
  `QueuedOperationFailed` (or the exception's type), so
  `qgis_fail_on_uncaught_exception` fails the test. A target deleted before
  the queued work runs is not touched, since a C++-owned widget's Python
  wrapper does not notice and touching it crashes QGIS: the operation is
  recorded as failed instead. The pytest client, the
  Locator's `click` / `fill` / `select` / `check` / `uncheck` and the MCP tools
  pass `wait` through, and send it only when it is False. A dialog handler's
  `accept` did not count as pressing OK on a `QMessageBox` (`exec()` did not
  return `Ok`), so `action="button"` with `button` was added: a standard button
  name (`"Ok"`, `"Yes"`, `"No"`, ...) or the button's text, without `&` and a
  trailing `(&N)` (`"いいえ"` matches `いいえ(&N)`), for a `QMessageBox` or any
  dialog with a `QDialogButtonBox`. A missing button leaves the dialog open
  and is recorded the same way. Dialog handler actions are queued too, so a
  host's `reject()` that asks again no longer stops the polling; a modal that
  closes before its queued action runs is left alone. Checked on
  QGIS 3.34 (Japanese UI): a click, a combo box change, a selection and an
  extent change that each open a confirmation returned at once (the click in
  0.06 to 0.14 s) and their confirmations were answered by `button` handlers, by
  standard name and by Japanese text.

- **A hook to finish the host's own startup before startup messages are taken,
  and a marker that asks for a restart** (#19). A host plugin that shows a
  login dialog once the project opens is not ready when pytest takes the
  startup messages (#15), so what it logs while logging in was missed. The new
  hookspec `pytest_qgis_ready(config, client, instance_id, kind)` is called
  once per QGIS, right before its startup messages are taken, with `kind`
  `"session"`, `"restart"` or `"fresh"`; a conftest waits there, and its calls
  stay out of the test's `actions.jsonl`. An exception in it errors that test
  and the hook runs again for the next test on that QGIS. It is not called in
  dev mode. `@pytest.mark.qgis_restart_before` restarts the session QGIS
  before the marked test regardless of `qgis_auto_fresh_after_failure` (not
  for `fresh_qgis` tests), so host-specific restarts, such as before tests
  that write to a database, need no conftest logic of their own;
  `SessionQgis.start_count` tells a restart from the first start, and the
  restart is logged with its reason. Checked on QGIS 3.34: the hook ran for
  the session, the restarted and a fresh QGIS in turn, and a message logged
  inside it was among each one's startup messages.

- **pytest warns when the QGIS plugin and its own qgis-puppeteer differ** (#17).
  The plugin folder is a copy of the library with no version or commit, and
  the two are updated by different means (a lock file, a copy step, a uvx
  cache), so a fix could be present on one side only without anyone noticing.
  Both sides now compute a 12-hex fingerprint of the files they share
  (`qgis_puppeteer._fingerprint`; line endings do not count). The Worker sends it on registration, `list_instances`
  and `qgis_list_instances` return it as `source_fingerprint`, the MCP gateway
  names its own in its startup line, and pytest compares them once per
  session in `qgis_hub_ready`, raising `QgisPluginMismatchWarning` (also when an
  older plugin sends none). It does not fail the run unless asked with `-W
  error`. Checked on QGIS 3.34: no warning for a matching plugin, a warning
  after one line of the plugin copy was edited.

- **Messages logged while QGIS starts can be read and checked** (#15). The
  message check clears the Worker's record right before each test body, so
  what QGIS logged from startup until then (a project that failed to load, a
  plugin's init error, a startup step's own log) was never judged and could
  not be read. The first test that uses `qgis` on a QGIS now keeps those
  messages first — once per QGIS: the session one, a restarted one, each
  `fresh_qgis` one — and the new fixture `qgis_startup_messages` returns them
  (`SessionQgis.startup_messages` too). With `qgis_fail_on_message_level` set,
  they are checked against the same level and the ini allowlist; offending
  ones fail no test (they are no test's fault) but are listed in a
  "QGIS startup messages" section of the terminal summary, and the session
  exit status becomes failed. Markers do not apply to them. The check is
  public as `pytest_qgis_puppeteer.unexpected_messages(messages, config, *,
  item=None, min_level=None)`, for conftests that read messages themselves.
  Messages logged before the QGIS Puppeteer plugin loaded are still out of
  reach. Checked on QGIS 3.34 with a plugin that logs at startup.

- **`qgis_snapshot_ui` returns what lists, tables and trees show** (#12). It
  reported that a `QListWidget` or `QTableWidget` was there but not its
  contents, so tests read cells through `execute_python`. Item views now carry
  the model's display values: lists get `items` and `current_row`; tables and
  trees get `columns` (left out when the header is hidden, as in QGIS's layer
  panel), `rows` and `current`; all get `row_count`. Trees give their top level
  only. At most 100 rows and 50 columns are returned, beyond that
  `truncated: true` (and `column_count`). Values stay JSON: NULL becomes null,
  dates ISO strings, other types strings. Checked in QGIS 3.34: a 200-feature
  attribute table came back as 100 rows marked truncated, and the layer panel
  listed the layer.

- **`qgis_auto_fresh_after_failure = session` restarts the session QGIS after a
  failure** (#11). `true` runs only the next test on a fresh QGIS and then goes
  back to the session QGIS the failed test left dirty (an open dialog, loaded
  layers), so suites alternated between failing and passing. With `session`,
  the next test that uses `qgis` first closes the session QGIS and starts it
  again with the same settings; later tests run on the new one. A failed test
  that ran on `fresh_qgis` does not trigger it, a failed restart errors that
  test and is retried by the next one, and the restart's own calls stay out of
  the next test's `actions.jsonl` (new `E2EAutomationClient.unrecorded()`).
  The `qgis_process` fixture now yields a `SessionQgis` whose `restart()` a
  conftest can also call. Checked on QGIS 3.34: a restart took 6.5–7.1s, with a
  modeless or a modal dialog left open.

- **The MCP gateway can record what an agent does** (#8). For exploring a
  task through MCP and then writing it up as a pytest E2E test, the gateway
  appends every tool call to a JSONL file in the same shape as the pytest
  diagnostic bundle's `actions.jsonl` (`command`, `params`, `result`, `error`,
  `instance`, `duration_ms`, `step_path`, plus `source: "mcp"`). New tools
  `qgis_record_start(name)`, `qgis_record_step(name)`, `qgis_record_stop()`;
  `QPUPPETEER_MCP_RECORD=1` records the whole session. Files go under
  `QPUPPETEER_MCP_RECORD_DIR` (default `<TEMP>/qgis_puppeteer/recordings`);
  the agent names a recording but cannot choose the path. Results over 2000
  characters are truncated, images are noted by size, tool errors are kept
  whole. The record type moved to `qgis_puppeteer.action_log` so that both
  writers share it; `pytest_qgis_puppeteer._action_recorder` re-exports it and
  its output is unchanged. No code generation (ADR-0002 §16).

- **The Worker records QgsMessageLog, and tests can fail on it** (#5, roadmap
  B5c). Plugins often catch an exception and log it with
  `QgsMessageLog.logMessage(..., Qgis.Critical)`; that never reaches
  `sys.excepthook`, so the uncaught-exception check could not see it. The
  Worker now subscribes to `messageReceived` and keeps the last 1000 messages
  (`seq`, `ts`, `level`, `tag`, `message`, `source`, `thread`). Message bar
  text is included, because `QgsMessageBar` logs what it shows; it is marked
  `source: "message_bar"` (its tag is translated, so filter by source).
  Severity is ranked info = success < warning < critical — QGIS's numbers put
  Success above Critical. New Worker commands `qgis_get_recent_messages`
  (`min_level`, `tags`, `sources`, `after_seq`, `limit`) and
  `qgis_clear_recent_messages`; client methods `get_recent_messages()` /
  `clear_recent_messages()`. Opt-in ini `qgis_fail_on_message_level`
  (info / warning / critical) clears before the call phase and turns a pass
  into a failure, with `qgis_message_allowlist` (`regex` or `tag::regex`) and
  `@pytest.mark.qgis_allow_message(pattern, tag=, source=)` to ignore known
  noise. Failure bundles always carry `qgis_messages.jsonl`. Messages logged
  before the QGIS Puppeteer plugin loads (plugins earlier in name order) are
  not recorded.
- **MCP tools for failures that never reach the screen** (#5, #8):
  `qgis_get_recent_exceptions`, `qgis_clear_recent_exceptions`,
  `qgis_get_recent_messages`, `qgis_clear_recent_messages`. The Worker
  commands for exceptions existed, but an agent exploring through MCP could
  not ask whether its last action had failed behind the scenes.

- **`qgis_render_map`: draw the map at a fixed extent, CRS, size and DPI** (#6).
  `qgis_screenshot` saves whatever the canvas currently shows, so the image
  changes with the window size and the display scale and cannot serve as an
  image-snapshot baseline. The new Worker command renders with
  `QgsMapSettings` taken from the canvas (or the project when there is none),
  overrides extent / CRS / size / DPI / layers / background / drawing flags,
  pins the device pixel ratio to 1 and draws with the sequential renderer.
  Two renders with the same input give a byte-identical PNG (checked in real
  QGIS). The result carries the extent actually drawn (widened to the image
  aspect) and per-layer `render_errors`. Exposed as
  `E2EAutomationClient.render_map()` and the MCP tool `qgis_render_map`, which
  attaches the PNG to the result as an image (`include_image=false` to skip).
  The user guide lists what still makes images differ (unstyled layers get a
  random colour, network layers, time-dependent expressions, other machines).

- **`E2EAutomationClient.wait_for_ready()`, and the E2E fixtures use it.** The
  liveness work went into the shared Hub/Worker/client layers, so pytest E2E
  already benefited — a long `qgis_execute_python` no longer demotes its own
  instance out of `list_instances` — but the readiness notion stopped at
  `wait_for_worker()`, which only checks that an active instance is listed.
  The MCP side measured 20s between "listed" and "all layers loaded". The E2E
  client now has the same two-step wait (state=active plus a cheap read-only
  round trip, optionally `require_project=True`), and `qgis_hub_ready` and
  `spawn_qgis()` go through it. Raise the `qgis_startup_timeout` ini (or
  `register_timeout_s`) for heavy projects.

- **The gateway says which build it is.** At startup it logs its package
  version, install source (git commit and URL, or the local path), code
  location, pid and Python version, to stderr and to `gateway.log`; a git
  install also reports `serverInfo.version` as `0.1.0+g<sha7>`, which Claude
  Code records at connection time. Asked for after the two-gateway mix-up,
  where the mere existence of a log file was taken as proof of a fresh build.

- **The Qt integration tests run again, and cover the field-reported scenarios.**
  `test_worker_integration` and friends were skipped everywhere — no PyQt5 in
  the venv or in CI — and had not been executed since ADR-0005 (two assertions
  still expected the old `worker-<label>-<pid>` ids). They now run in CI on
  Linux (PyQt5 is a dev dependency there) and on Windows through
  `scripts/qt_tests.py`, which drives QGIS's own Python so the Hub subprocess
  uses a consistent Qt. New `test_worker_liveness_integration` reproduces what
  was verified by hand: Hub killed → Worker respawns it and re-registers;
  GUI stalled past the heartbeat → `unresponsive` stays listed and recovers;
  `update_project` → `project` set and routable by basename; drop without bye →
  `instance_disconnected` with `grace_expires_in`.

- **`qgis_wait_ready` MCP tool / `AutomationClient.wait_for_ready()`.** Waits until
  an instance can actually take a call: `state == "active"` *and* a cheap
  read-only round trip (`qgis_get_canvas_extent`) comes back, so a QGIS that is
  listed but still loading its project on the GUI thread is not reported ready.
  Times out with `not_ready` and a snapshot of every instance's state. Replaces
  the hand-written polling scripts each client had to carry. Ready is not the
  same as "project loaded": QGIS's GUI is briefly idle before it starts reading
  the project (measured: ready at 11s, all 39 layers at 31s), so
  `require_project=True` additionally waits for `project` to be set — which now
  happens from `iface.projectRead`, after the layers exist.
- **`instance_disconnected` error code.** A selector that matches a Worker in
  its reconnect grace period now gets this code, with `last_seen_ago` and
  `grace_expires_in`, instead of `instance_not_found`. "Wrong selector" and "it
  was here a moment ago" are different problems; conflating them cost real time
  retrying selectors that were correct.
- **`list_instances(include_disconnected=True)`.** Returns grace-period entries
  as `state="disconnected"` with `grace_expires_in`. The MCP `qgis_list_instances`
  uses it, so a QGIS that just died or dropped its connection is visible for 60s
  with a countdown rather than silently gone.

- **The dialog-handler tools are now on the MCP surface.**
  `qgis_register_dialog_handler`, `qgis_unregister_dialog_handler`,
  `qgis_list_dialog_handlers` and `qgis_clear_dialog_handlers` existed as worker
  commands and were documented in the user guide as MCP tools — with a "Claude
  Desktop からの利用例" showing Claude registering a handler — but the gateway never
  published them, so that flow could not happen. The gateway now exposes all four
  (20 tools in total), with `action` and `permission` narrowed to enums in the
  input schema.
- **Tool and parameter descriptions now document the contracts the model has to
  follow.** `qgis_execute_python` / `qgis_execute_with_permission` state that a value
  comes back only when the code assigns `_result`; `instance` and `selector` carry
  JSON-Schema descriptions (selector lists every matching and scoping key);
  `qgis_snapshot_ui`, `qgis_click_widget`, `qgis_set_widget_value`, `qgis_screenshot`
  and `qgis_select_features` spell out their defaults and the error codes they can
  return; and the server's `instructions` orient a client around instance selection,
  selectors, `_result` and `isError`. `qgis_use_instance`'s ADR rationale moved into a
  code comment — it was being shipped to the model as the tool description.
- **MCP tools now carry titles and annotations.** All 16 tools declare a display
  title and `ToolAnnotations`. The seven query-only tools (`qgis_list_instances`,
  `qgis_list_layers`, `qgis_get_layer_info`, `qgis_get_selected_features`,
  `qgis_get_whitelist`, `qgis_get_canvas_extent`, `qgis_snapshot_ui`) are marked
  `readOnlyHint`, which lets MCP clients dispatch them in parallel, while
  `qgis_execute_python`, `qgis_execute_with_permission`, `qgis_click_widget` and
  `qgis_set_widget_value` carry `openWorldHint` because one call can turn into
  arbitrary work. The server itself now reports a title, its package version and
  its project URL — under the 2026-07-28 revision that identity travels in every
  result's `_meta`, where the version was previously empty.

- **E2E coverage guide + ready-to-use templates** (`examples/coverage/`). A new
  user-guide section ("E2E カバレッジ計測") explains how to measure coverage of the
  code that runs *inside* QGIS — the two-process model means `pytest --cov` alone
  only covers the runner, not the plugin/app under test. It uses coverage.py
  subprocess measurement; since qgis-puppeteer already propagates the pytest
  process environment to the spawned QGIS, setting `COVERAGE_PROCESS_START` is
  enough to switch it on. Templates: a `.coveragerc`, a profile-scoped
  `startup.py` hook (recommended), and a `coverage_subprocess.pth` alternative.
  Deliberately *not* wired into the `qgis_puppet` plugin: a plugin-load-time hook
  fires too late to capture import-time lines and would silently under-report.

### Changed (breaking)

- **Names that could clash with other tools were changed, and every time a user writes
  is in seconds.** The old names are gone.

  | Before | Now |
  |---|---|
  | `--env`, `--list-envs`, `--env-strict` | `--qgis-env`, `--qgis-list-envs`, `--qgis-env-strict` |
  | `environments.toml` | `qgis_environments.toml` |
  | fixture `automation_client` | `qgis_client` |
  | fixtures `hub_file`, `hub_process`, `hub_ready`, `action_recorder` | `qgis_hub_file`, `qgis_hub_process`, `qgis_hub_ready`, `qgis_action_recorder` |
  | `wait_for_signal(timeout_ms=5000)` | `wait_for_signal(timeout_s=5)` |
  | `AutomationClient.call(..., timeout_ms=5000)` | `call(..., timeout_s=5)` |
  | `AutomationClient(request_timeout=60)` | `AutomationClient(request_timeout_s=60)` |
  | `qgis.canvas().press()` / `.release()` | `.mouse_down()` / `.mouse_up()` |

  `spawn_qgis(automation_client=...)` keeps its name: pass it the `qgis_client` fixture.

- **Only the names in `qgis_puppeteer.__all__` and `pytest_qgis_puppeteer.__all__` are
  public.** `qgis_puppeteer` has 13 names instead of 64 (the client, its exceptions,
  `ErrorCode` and `InstanceInfo`). Everything else is internal.

- **A dialog handler answers once by default**, also when it is registered over MCP or
  with `qgis_register_dialog_handler`. Pass `once=false` to answer every time.

- In recordings and test reports, arguments of commands added by other plugins are
  no longer hidden because they are called `value`, `text`, `key` or `expected`.
  Names such as `password` are still hidden. A command that handles a secret field
  returns `"masked": true`, and then all its arguments except `selector` and the
  like are hidden.

- **Actions, checks and reads find widgets in the same way**, so a test reads the
  widget that it clicks.
  - `get_text()`, `get_value()`, `snapshot()` and the value checks of `expect`
    search the front window only, as actions do. For a widget in another window,
    add `scope` or `root_object_name`. `wait_for_widget()` still searches all
    visible windows.
  - `index` counts hidden widgets too, everywhere. Without `index`, only visible
    matches count: one visible match is chosen even if hidden ones exist.
  - Reads (`is_visible()`, `is_enabled()`, `get_text()`, `get_value()`,
    `snapshot()`) raise `SelectorAmbiguousError` when several visible widgets
    match, instead of returning `False` or `None`. `exists()` returns `True`.
  - `expect`, `wait_for_widget()` and `qgis_wait_for` wait while several match, and
    fail with the ambiguity only when the time is up.
  - `get_value()` returns the current row of lists, tables and trees instead of
    `None`, and hidden widgets can be read.

- `qgis_check_actionability` and `check_actionability()` are replaced by
  `qgis_inspect_widget` and `inspect_widget()`, with `status` instead of `exists`.

- `wait_for_widget(visible=False)` returns an empty dict.

- **Every failed command answers in the same shape**: `{"success": false, "error":
  code, "message": text, "details": {...}}`. The codes are listed in
  `qgis_puppeteer.errors`.
  - `error` is always a code. Failures that had a sentence there now have
    `layer_not_found`, `not_a_vector_layer`, `no_layers`, `canvas_not_ready`,
    `image_not_saved`, `invalid_argument` or `command_failed`, and the sentence is
    in `message`. MCP clients see the same codes.
  - What was next to `error` (`widget`, `hint`, `candidates`, `value_after`, ...)
    is in `details`, also in `WidgetOperationError.result`. Use `error.details`.
  - When code run with `execute_python` raises, `error` is `python_error`, and the
    text of the exception is in `message`, also in `ExecResult`.
  - `get_recent_messages()` and `register_dialog_handler()` raise
    `QgisCommandError` instead of `ValueError` when QGIS refuses an argument.
  - Unknown and missing parameters are refused with `invalid_argument` before
    anything runs, not with `worker_execution_error`.
  - `test.signal_spy_get_emissions` and `test.signal_spy_count` fail with
    `spy_not_found` instead of returning `found: false`.

- **A wait asks QGIS only for the time that is left** (at least 5 seconds), not
  for 30 seconds each time. With a short `timeout_s`, a QGIS that is busy for
  longer now makes the wait fail earlier than before; raise `timeout_s` if it only
  needs more time. The failure says that QGIS did not answer. `Locator` actions
  raise `WidgetNotActionableError` and the `wait_for_*` methods raise
  `TimeoutError` for it, instead of `RequestError` (`instance_timeout`), and
  `qgis_wait_for` returns `wait_timeout`.

- `qgis_set_canvas_extent` returns in `extent` what the canvas really shows, and
  no `extent` with `wait=false`. Empty, NaN and infinite extents are refused.

- Keys sent to the map canvas first make its window active in Qt, so shortcuts
  work while QGIS is in the background. If that fails, the result has a
  `warning`.

- `QgsDateEdit` takes and returns `yyyy-MM-dd`, and `QgsTimeEdit` `HH:mm:ss`,
  instead of the date-time form. NULL is returned as `null`.

- `set_value` refuses disabled combo box items, tabs and rows.

- With the default scope, `hidden` and a count of 0 are no longer met while
  another visible window still has a match.

- `signal_spy_count()` and `signal_spy_get_emissions()` raise `QgisCommandError`
  (`spy_not_found`) for a spy that was stopped or never started, instead of
  reporting 0 emissions. `signal_spy_start()` and `wait_for_signal()` raise it
  for a mistaken selector. `count` and `next_index` of a signal spy keep
  counting past `max_emissions`.

- A project given as a path matches only that exact path, not another project
  with the same file name. Projects stored in a database can be selected by
  name.

- When several QGIS use the same label with takeover, the one started last keeps
  it, even if an older one reconnects later.

- A QGIS without a label gets a number when its automatic name is already taken,
  instead of being refused.

- Only a QGIS started by pytest closes itself when the Hub refuses it. One
  started with `qgis_puppeteer.launcher` stays open.

- `risk_level` is `safe` only for code that is known to only read and to end.
  Loops with `while`, loops over features or layers inside one another,
  calculations that can grow very large, item assignment and functions of
  imported modules are no longer `safe`. Ordinary reading such as
  `layer.name()` now is.

- Recorded actions hide more values that may be a password: text typed with
  `wait=False` outside the map, an unknown `key`, `expected` of a failed
  `qgis_wait_for` when the value could not be seen, and arguments named like a
  secret.

- Misspelled ini values, environment variables and marker arguments stop the run
  instead of being ignored. `spawn_qgis()` refuses wrong argument types.

- The target set with `use_instance()` ends with the test. A module-scoped QGIS
  is used only by tests that name its fixture.

- If a dialog handler cannot be removed because QGIS does not answer, it is
  removed before the next test, or the session QGIS is restarted.

- Checks after a test cover every connected QGIS, and wait up to 30 seconds per
  test for one that does not answer. A leftover check that could
  not read QGIS warns for every affected test.

- **A command that QGIS answers with `success: false` is a failure.** MCP
  returns a tool error, and the pytest methods for layers, the canvas extent and
  images raise `QgisCommandError`. `call()` still returns the plain dict.

- **MCP tools refuse unknown arguments** and list the ones they take, instead of
  ignoring them.

- **pytest's `screenshot()` and `render_map()` replace an existing file**, and
  take a relative `output_path` from pytest's working folder.

- **An image over 675 KB is not attached to the result of the MCP tool
  `qgis_render_map`.** The result has its path and the reason.

- **Mistakes in a selector are refused.** An unknown key, a value of the wrong
  type (including `None`), an unknown `scope` or a broken regular expression is
  now an `invalid_selector` error instead of being ignored. In pytest, creating
  the locator raises `InvalidSelectorError` (a `ValueError`). A dialog
  handler's `predicate` is checked in the same way and takes only keys that a
  window has; before, a misspelled key made the handler answer every dialog.

- **`to_be_checked()` and `checked` / `unchecked` look only at the check
  state.** A widget without one, such as a label or a plain button, meets
  neither form. Checkable group boxes and custom buttons now report `checked`
  in snapshots.

- **A combo box item or tab whose text appears more than once is refused** with
  `item_ambiguous` and the numbered candidates. Choose it by number.

- **Unknown keys in `cell` are refused** with `invalid_value`.

- **Layer sources no longer contain passwords or API keys.** `qgis_list_layers`
  and `qgis_get_layer_info` remove passwords, tokens, API keys and HTTP headers
  from `source`. A key that is part of a URL's path cannot be recognised.

- **The list of always-allowed Python code moved to your user folder.** It is
  now `%LOCALAPPDATA%\qgis_puppeteer\whitelist.json` on Windows,
  `~/Library/Application Support/qgis_puppeteer/whitelist.json` on macOS and
  `~/.local/share/qgis_puppeteer/whitelist.json` (or under `$XDG_DATA_HOME`) on
  Linux, the same for every QGIS and profile. `.claude/qgis_whitelist.json` is
  no longer read, so a folder you received cannot allow code; copy the entries
  you still want.

- **`layer_name` also takes a layer ID, and a shared name is refused.** When
  several layers have the name, the call fails with `layer_ambiguous` and lists
  the candidates, instead of using the first one. Results now include
  `layer_id`.

- **`qgis_screenshot` and `qgis_render_map` do not replace an existing file
  unless `overwrite` is true.** Without it they fail with `file_exists`.
  `output_path` must be an absolute path that ends with `.png`. The old file is
  kept when the new image cannot be made. The pytest client replaces files as
  before.

- **Mouse and key input to a canvas behind a modal dialog is refused** with
  `widget_covered`, like a click on any other widget.

- **The risk level of Python code is `safe` only when everything in it is known
  to be read-only.** Aliases, subscripts and renamed imports could hide a
  dangerous call before.

- **A busy QGIS keeps its label.** A second QGIS with the same label used to
  take it when the first one was too busy to answer a ping for 2 seconds. Now
  it gets the label only when the first one has disconnected. A QGIS that was
  killed still gives its label to the next one without any setting. A QGIS that
  hangs keeps its label until you end it, or until a QGIS with
  `QPUPPETEER_WORKER_TAKEOVER=1` takes it.

- **A QGIS that loses its label to a takeover says so.** It shows a message,
  stops reconnecting, and no longer stays connected without being listed.

- **On Linux without `XDG_RUNTIME_DIR`, the Hub file is looked up in
  `/run/user/<uid>` first** when that folder is yours, then in
  `~/.local/state`. QGIS and Claude now find the same Hub when only one of them
  has the variable.

- **`NotConnectedError` says why the connection closed.** Its message has the
  WebSocket close code and reason, also available as `close_code` and
  `close_reason`.

- **Misspelled environments stop pytest.** With a `qgis_environments.toml`, a
  `qgis_env` marker that names an unknown environment or passes something other
  than strings is a usage error, and so is an unknown key in the file. Such
  tests and settings were silently ignored.

- **A test during which QGIS crashes fails.** Restarting QGIS, leaving
  `spawn_qgis()` or closing QGIS normally does not fail it. An
  uncaught-exception check that could not run is now reported instead of being
  skipped silently, and when several QGIS are running and no target is set,
  each of them is checked.

- **All code now lives in the plugin folder, under GPL-3.0-or-later.** The
  `packages/` folder, from which the plugin carried generated copies, is gone,
  so the repository can no longer be installed with pip. Connect your Python
  environment to the installed plugin instead (*Copy pytest setup command*).
  The commands `qgis-puppeteer-launch` and `qgis-puppeteer-hub` are now
  `python -m qgis_puppeteer.launcher` and `python -m qgis_puppeteer.hub`. The
  core and the pytest plugin were Apache-2.0 before.

- **Install the QGIS plugin, not pip packages (ADR-0008).** `qgis-puppeteer` and
  `pytest-qgis-puppeteer` are distributed inside the plugin and will not be on
  PyPI. To migrate, uninstall both from your test environment and run the setup
  command above. They brought `pytest` and `pytest-asyncio` with them: add
  `pytest>=8.4` to your own dependencies, and `pytest-asyncio` if you have
  `async def` tests or set `asyncio_mode`.

- **`qgis-puppeteer` has no dependencies, and the `mcp` extra is gone
  (ADR-0008).** The MCP gateway and `AutomationClient` no longer use the MCP SDK,
  pydantic and websockets, but a small MCP server and WebSocket client of their
  own. The tools, their schemas and the responses are the same, and the tests
  compare them with the SDK. If you write your own MCP server on top of it, install the SDK yourself. The gateway
  speaks the MCP versions that start with `initialize` (2024-11-05 to
  2025-11-25).

- **Dates in results are ISO strings.** A date, time or date-time attribute, for
  example from `qgis_get_selected_features`, was `"PyQt5.QtCore.QDate(2026, 1,
  2)"`, which would differ between QGIS 3 and QGIS 4. It is now
  `"2026-01-02"`, as in `qgis_read_rows`, and an empty one is `null`.

- **UI input goes the way a person does, in three layers (ADR-0007).**
  `fill` / `select` / `check` / `uncheck` called the widgets' setters, so a
  value went in but the app did not react as it does to a person: no
  `textEdited`, no `activated`, no `editingFinished` when the field is left.
  They now take a person's path, and the setter path has a name of its own:
  - **Person operations** (`fill` / `select` / `check` / `uncheck` / `blur`,
    and a left `click()`): the Worker makes the window active in Qt, moves
    the focus as a click would, and goes through Qt's public handling.
    `fill` selects all, types with `insert` and leaves the field (closes the
    completer popup, then `clearFocus()`); spin boxes and dates are typed in
    their display form. `select` opens a combo's list and picks the item, or
    presses the tab or the row with the mouse; `check` clicks a check box
    until it is in the wanted state, or presses a row's check indicator.
    `fill`, `select`, `check`, `uncheck` and `blur` give the active window
    and the focus back afterwards; `click` and `press` leave them on the
    widget, as a person's click does, so `scope="active_window"` means the
    window last clicked or typed into.
  - **Raw input**: `click(kind=, cell=)` / `dblclick`, and the new
    `Locator.press(key)` / `Locator.press_sequentially(text)`, which click
    into the widget first and send keys to the focus widget inside it.
  - **Setup**: `set_value` (`qgis_set_value`) keeps the setter path, for
    preconditions. It does not check that the widget is shown or uncovered.
  - `qgis_set_widget_value` / `set_widget_value()` are gone: use
    `qgis_fill` / `qgis_select` / `qgis_check` / `qgis_uncheck` (one per
    Locator method) to act as a person, and `qgis_set_value` / `set_value()`
    to set up. `qgis_canvas_key` / `canvas_key()` are now `qgis_press_key` /
    `press_key()`; with a selector target they click into the widget first,
    and `target="focus"` with no focus widget is refused as
    `no_focus_widget` instead of going to the canvas.
  - New: `fill(commit=False)` stays in the field, `blur()` / `qgis_blur`
    leaves it. A `click()` on a combo box opens its list; a widget without
    `click()` is pressed with the mouse at its center instead of being
    refused.
  - The Worker refuses what a person could not do, for MCP calls too:
    `widget_not_visible`, `widget_covered`, `item_disabled`, `item_hidden`
    (worth waiting for, so the Locator retries them like `widget_disabled`),
    and `wrong_method`, `no_user_path` (no person's path, for example a
    `QgsCheckableComboBox` or a date the display format cannot show; use
    `set_value`), `user_path_failed`, `input_not_acceptable` (the field
    holds intermediate input when it is left). `click()` now also checks
    that the widget is shown and not covered.
  - In your tests: where `fill` / `select` / `check` put a precondition in
    place (a hidden tab's field, a value a person could not enter), use
    `set_value`. Where a value change opens a confirmation through the app's
    reaction, pass `wait=False` and answer it with a dialog handler. Keys
    meant for a field after `fill` go through `Locator.press`, not
    `press_key(target="focus")`.

- **The Hub listens on a port the OS picks, and everyone finds it through the
  Hub file.** The Hub listened on 9876 unless told otherwise, so a second Hub
  (pytest's, or one for another Hub file) needed a free port chosen in
  advance and passed around in environment variables, and anything already
  on 9876 stopped the Hub from starting. The Hub now listens on port 0 on
  127.0.0.1 and writes the address it got to the Hub file; the QGIS plugin,
  the MCP gateway, `AutomationClient` and the pytest plugin read the address
  and the token from that file each time they connect. In detail:
  - `AutomationClient(url=...)` is gone. It takes `address="host:port"`,
    `token=` and `hub_file=`: with both `address` and `token` it does not
    read the Hub file, with `address` alone it reads the token from it, and
    with neither it tries the Hub file's `addresses` in order.
    `AutomationClient.address` is the address it connected to.
  - The MCP gateway reads the Hub file each time a tool is called;
    `hub_unreachable` carries `details.hub_file`.
  - pytest: the `hub_port` and `hub_url` fixtures, `spawn_qgis(hub_port=)`
    and `E2EAutomationClient(url=)` are gone. The pytest plugin starts its
    Hub with `--hub-file` in the session's temporary folder and waits until
    the Hub file names a live Hub. The QGIS it starts gets
    `QPUPPETEER_HUB_FILE`, and every other `QPUPPETEER_HUB_*` variable
    inherited from the environment is removed first (ones passed in `env=`
    stay). Dev mode (`QPUPPETEER_E2E_USE_RUNNING_QGIS=1`) connects to the Hub
    in `QPUPPETEER_HUB_FILE`, or in the default Hub file, and stops with an
    error when no live Hub is there.
  - The QGIS plugin starts no Hub when `QPUPPETEER_HUB_FILE` is set; it waits
    for the Hub that writes that file. Without it, it uses the default Hub
    file and starts a Hub when that file names no live Hub. **If you keep
    `QPUPPETEER_HUB_FILE` set in your environment, a QGIS you start by hand
    no longer starts a Hub.**
  - A Hub is live when its Hub file exists and the greeting at its address
    succeeds (`qgis_puppeteer.hub_probe`), not when something accepts TCP on
    the port. The `pid` in the file is not checked: the reader may not see
    the Hub's processes (WSL reading a Windows Hub file), and a stale file
    fails the greeting anyway. The lock that keeps two QGIS from
    starting a Hub at once is next to the Hub file (`hub.json.lock`), and a
    Hub that finds a live Hub on its Hub file exits instead of taking it
    over.
  - Logs are next to the Hub file: the Hub's own log `hub.log`, and the
    output of a Hub the QGIS plugin starts `hub.spawn.log`
    (`QPUPPETEER_HUB_LOG_FILE` still moves it).
  Use the same version of qgis-puppeteer, pytest-qgis-puppeteer and the QGIS
  plugin.

- **Connecting to the Hub needs its token (protocol version 2).** Anything
  that could open a WebSocket to the Hub's port could list the QGIS
  instances, send them commands (including `execute_python`) and register as
  a QGIS, and any process that listened on that port first could pose as the
  Hub. The Hub now greets each connection with `hello` (its version range and
  a nonce) and accepts only a `register` that proves, with an HMAC of the
  nonces, that the sender knows the token in the Hub file (see Added); its
  `register_ack` carries `hub_proof` in turn, and the QGIS plugin and
  `AutomationClient` drop a Hub whose proof does not match (the plugin never
  closes QGIS on such a Hub's word). A connection that sends anything else
  first is answered `unauthorized` and closed, and one that has not
  registered within 10 seconds is closed. `register` and `register_ack` carry
  `protocol_version`, the sender's `protocol` range and `package_version`. The
  Hub checks the version before the proof, so an older client or plugin is
  told `protocol_version_mismatch` with both versions in `details`, and the
  plugin's `register_failed` says which qgis-puppeteer the Hub runs and asks
  for the same version. Use the same version for the plugin, the Hub and the
  clients.

- **Refusing the QGIS of an abandoned launch has its own error code.** The Hub
  refused the registration of a QGIS whose starter had stopped waiting with
  `label_conflict` and `details.reason = "launch_abandoned"`, so that older
  plugins could read the code. It now uses the code `launch_abandoned`; the
  plugin's `register_failed` carries `launch_abandoned`. A version now reads
  codes it does not know, so a new code no longer needs an old one's name.

- **`title` is the title a person sees** (#37). A selector's `title` (and
  `title_contains`) matched the `windowTitle()` of any widget, so waiting
  for a window by its title also hit widgets inside it whose title nobody
  sees, such as forms left with Designer's default `"Form"`, and failed as
  ambiguous. `title` now matches a window's, a dock widget's or an MDI
  subwindow's `windowTitle()`, a menu's `title()` as before, and a group
  box's `title()`, which could not be matched before; other widgets have
  no title. Snapshots report `title` by the same rule, so saved snapshots
  lose the titles of inner widgets and gain those of group boxes.

- **A click or value change that fails raises, and a value Qt changed on the
  way in is a failure** (#23). `E2EAutomationClient.click_widget()` /
  `set_widget_value()` and the Locator's `click` / `fill` / `select` /
  `check` / `uncheck` returned a `success: false` dict, so a test went on
  without noticing nothing was clicked or set; they now raise
  `WidgetOperationError` (`error`, `widget`, `result`), and the MCP tools
  return a tool error. There is deliberately no switch to get the dict back;
  a test that expects a failure catches the exception. `qgis_set_widget_value`
  also refuses what Qt would silently drop: an index out of range
  (`index_out_of_range`, for combo boxes, tabs, lists and views), a value of
  the wrong form (`invalid_value`: a date or time not in the editor's form, a
  check box value other than true / false or `"true"` / `"false"`, since
  `bool("false")` is true, or a non-integral number for a `QSpinBox`). After
  setting, it reads the value back, returns it as `value_after`, and fails
  with `value_not_applied` when it differs (a clamped number or date, a text
  cut by `maxLength`, an exclusive radio button that stays checked).
  Subclasses, QGIS's and the host's, are compared like the Qt classes they
  derive from: the read-back uses the base class's API, so no list of
  widgets has to follow QGIS versions; a field that reshapes its value takes
  `verify=False` on the caller's side. With `wait=False`, only the checks made before setting come
  back; the rest is recorded in recent_exceptions. A line edit with a
  validator also reports `acceptable_input`, because `setText` bypasses the
  validator. Also fixed: choosing a `QListWidget` item by text always failed
  (`findItems` got the integer 0 instead of a match flag), and `QDateEdit` /
  `QTimeEdit` were read in the date-time form and ignored their own;
  `prior_value` for them is now `"yyyy-MM-dd"` / `"HH:mm:ss"`. Checked on
  QGIS 3.34: a list item chosen by text, a clamped `QSpinBox` and a truncated
  `QLineEdit` raised with `value_after`, `"false"` unchecked a check box, a
  `QDateEdit` took `"2026-10-20"`, and a clamped `QgsSpinBox` raised too.

- **The QGIS plugin is now a self-contained `qgis_puppeteer` folder, named
  "QGIS Puppeteer".** The plugin folder used to be `plugins/qgis_puppet`
  (display name "QGIS Puppet") and required `qgis-puppeteer` to be
  pip-installed into QGIS's Python separately. Now it is
  `plugins/qgis_puppeteer/` and is the `qgis_puppeteer` package: copy (or link)
  it into the plugin directory and nothing else is needed — not even
  websockets, which only the client and the MCP gateway use and which are now
  imported lazily.
  To migrate: remove the old `qgis_puppet` plugin folder, **remove any
  `qgis_puppeteer` from QGIS's Python** (user site, a host application's vendor
  directory), install the new folder and enable "QGIS Puppeteer" — plugin
  enablement is stored per plugin id, so it has to be switched on again. If
  another `qgis_puppeteer` was imported before QGIS loaded the plugin (by a
  `PYQGIS_STARTUP` script or an earlier plugin), Python hands that copy to
  QGIS. Extension plugins are
  unaffected: `puppeteer_api.build_handlers` is discovered as before. The Hub
  spawn lock and log are now `qgis_puppeteer-hub-<port>.lock` and
  `qgis_puppeteer.spawn.log` under `<TEMP>`, and the spawned Hub puts its own
  package first on `sys.path`, so it runs the same copy as the plugin even
  when the host passes a `sys.path` containing another one.

- **A selector that matches a Worker in its reconnect grace period now fails
  with `instance_disconnected` instead of `instance_not_found`.** Clients that
  retried on `instance_not_found` during a QGIS restart should treat
  `instance_disconnected` the same way (and can use its `grace_expires_in` to
  bound the wait).

- **`list_instances` now includes unresponsive Workers, with `state` and
  `last_seen_ago`.** Each `InstanceInfo` carries `state` (`"active"`,
  `"unresponsive"`, or `"disconnected"` when asked for) and `last_seen_ago`
  (seconds since the Hub last got a pong).
  Previously an instance that had missed heartbeats was silently dropped from the
  list. Clients that treated "listed" as "ready" should check `state`;
  `AutomationClient.wait_for_instance` / `wait_for_new_instance` and the pytest
  `wait_for_worker` already do, and keep waiting while the instance is
  unresponsive. Older clients decoding a new Hub's list see the extra keys and
  ignore them; a new client talking to an older Hub defaults `state` to
  `"active"`.

- **The MCP tool can no longer grant a permanent permission.**
  `qgis_execute_with_permission` used to accept `permission="always"`, which writes
  the code into the list of always-allowed code and then runs it without
  asking in every later session. That argument is filled in by the caller, and nothing
  verifies that a human was consulted, so an MCP client could widen the permanent
  policy on its own in a single call. The MCP tool now accepts `once`, `session` and
  `cancel` only; the worker command still takes `always` for the pytest and script
  paths, where the caller is the user's own code.

- **Failed tool calls are reported with `isError`.** `hub_unreachable`,
  worker-side `RequestError`s and `instance_not_found` used to come back as
  *successful* results whose body happened to contain an `error` object, so a
  client could not tell a failed call from a working one. They now return
  `isError: true`. The body is unchanged — the same readable JSON with the same
  error codes — because raising would have the client fold it into a generic
  "error executing tool" message.
- **Tool results no longer carry `structuredContent`.** The `-> str` return
  annotations made the SDK publish an auto-generated `{"result": "<string>"}`
  output schema and mirror the whole JSON body into `structuredContent`, so every
  result travelled twice (a 333-character error result carried 381 further
  characters of duplicate; UI snapshots are far larger). The contract is, and
  stays, the JSON text in the content block.
- **The `mcp` extra now requires `mcp>=2,<3`; the MCP gateway targets mcp 2.x.**
  mcp 2.x renamed `FastMCP` to `MCPServer` and moved it to
  `mcp.server.mcpserver`, so the gateway raised `ModuleNotFoundError: No module
  named 'mcp.server.fastmcp'` at import as soon as the old unbounded `mcp>=1.0`
  requirement resolved to 2.x — an MCP client saw only the connection close.
  `qgis_puppeteer.gateways.mcp` now imports `Context` / `MCPServer` from
  `mcp.server.mcpserver` and no longer imports under mcp 1.x, so install it with
  the extra (`pip install "qgis-puppeteer[mcp]"`). The requirement is capped at
  the major version so the next major cannot break the gateway the same way. The
  MCP tool surface and the response shapes are unchanged.
- **`E2EAutomationClient.execute_python` now returns the captured value, not a
  status dict.** The value is whatever the worker-side code assigns to
  `_result` (an explicit convention — there is intentionally **no** implicit
  "single expression / last expression" evaluation, so behavior never depends on
  code-string syntax such as a trailing `;`). No `_result` assigned → returns
  `None` (side-effect call). JSON-serializable values keep their type.
- **`execute_python` is strictly fail-fast** (a test must never proceed on a
  wrong value):
  - worker-side code exception → `WorkerCodeError` (carries the worker
    traceback / stdout / stderr);
  - non-serializable `_result` (e.g. a live `QgsVectorLayer`) →
    `NonSerializableResultError` (convert to plain data in the worker first);
  - confirm gate (worker not in trusted mode) → `ConfirmationRequiredError`.
  All subclass `AutomationClientError` and are exported from
  `qgis_puppeteer.client` and `pytest_qgis_puppeteer`. The previous
  `raise_on_error=` flag is **removed**.
- **New `execute_python_detailed(code) -> ExecResult`** for inspection: returns
  a typed `ExecResult` (`success` / `result_set` / `value` / `stdout` / `stderr`
  / `error` / `traceback` / `result_serializable` / `result_type` / …) and does
  **not** raise on worker code failure. Use it when you need stdout/stderr or
  want to branch on success yourself. Two methods, two stable return types — no
  polymorphic flag.
- **Core `qgis_execute_python` no longer stringifies the result.** The handler
  runs the code (`exec`, single mode) and returns the value `_result` holds:
  JSON-serializable values keep their type; non-serializable ones are kept out of
  `result` and reported via `result_serializable=False` + `result_repr` +
  `result_type` (NaN/Inf count as non-serializable). New `result_set` field marks
  whether the code captured a value. The MCP gateway response shape is unchanged
  (still JSON-formatted for Claude).

### Removed

- `LiveOnlySelectorError`. `window` and `class_inherits` work in every selector.

- **The environment variables `QPUPPETEER_HUB_URL`, `QPUPPETEER_HUB_HOST`,
  `QPUPPETEER_HUB_PORT`, `QPUPPETEER_HUB_ORIGIN`, `QPUPPETEER_E2E_HUB_URL` and
  `QPUPPETEER_HUB_LOCK_PATH`.** The Hub file says where the Hub is (see
  Changed); point everything at another Hub with `QPUPPETEER_HUB_FILE`. The
  Origin header is always `http://localhost`.

- **The Hub's pid file and `--no-pid-file`.** The Hub file carries the
  Hub's `pid`.

### Fixed

- Unloading the plugin stops the recording of the message log, disconnects every
  signal spy, lets go of held keys and ends a screenshot that is waiting for the
  map. Before, messages were recorded twice after a reload.

- `expect(...).to_be_hidden()` and `to_have_count(0)` no longer pass when the
  parent or the window in the selector matches several widgets.

- Negated checks such as `not_.to_have_value()` and `not_.to_have_row_count()` no
  longer pass for a widget that has no such value.

- Widgets deep inside a window, in windows that are not dialogs, and file fields
  (`QgsFileWidget`) can be read and checked.

- `root_object_name` in a check or read is no longer ignored, and a closed window
  with the same name as a visible one is no longer used.

- A wait with a long `timeout_s` no longer fails when QGIS is busy for more than
  30 seconds.

- `wait_for_*` with `timeout_s=0` check once instead of failing without looking,
  and every wait checks once more when the time is up.

- Searching for widgets no longer crashes QGIS when PyQt returns the Python
  object of a widget that is already gone.

- `qgis_select_features` no longer refuses correct expressions that use
  `aggregate()`.

- A request that was already waiting when another one opened a dialog now runs, so
  it can close the dialog. Before, both could time out.

- On Linux, a request that arrives while `qgis_screenshot` waits for the map no
  longer runs in the middle of it.

- QGIS is shown as active again as soon as it answers a long operation.

- `press_sequentially` no longer types the text again after it stopped half way.

- Ctrl, Shift and other modifiers no longer stay pressed in Qt after a key was
  sent.

- A dialog that is closed and opened again at once is answered again.

- Clicks on text fields, graphics views and containers reach the widget under
  the point, and clicking a menu bar item opens its menu instead of only
  reporting success.

- Widgets outside the visible part of a scroll area are scrolled into view
  before they are used.

- Selecting a table row by text presses the matching column.

- Typing today's date into an empty QGIS date field is kept.

- Typing a time into a field that shows no seconds no longer fails because of the
  seconds it hides.

- Passwords, tokens and API keys are hidden in many more forms of layer sources,
  and also in plain widgets, logged messages, exceptions, `render_errors`, layer
  tool errors and the project location shown for a project stored in a database.

- Passwords after an e-mail user name, in XML options, in header lists and after
  a full-width colon are masked, also in the message bar, handler errors and
  logs.

- **Closing QGIS at the end of a run no longer stops at a question** about temporary
  layers that hold features, or about running tasks. Before, such a QGIS was
  killed after a timeout.

- A password field stays masked after the application shows its text ("show
  password" buttons and check boxes).

- `qgis_close_widget` closes a docked panel or an MDI sub-window itself. Before, it
  refused, because it took the main window for the target. A panel without a close
  button is refused with `widget_not_closable`.

- `qgis_press_key` with a selector no longer reports success when nothing received
  the keys: compound widgets such as `QgsFileWidget` get them in their input field,
  and menu or toolbar actions are refused (`unsupported_widget_type`).

- Clicking a tool button that only opens a menu no longer also runs its default
  action when the menu closes.

- A menu or toolbar action behind a modal dialog is refused also when it belongs to
  an action group or to no widget.

- A widget that is deleted when it takes the focus gives `widget_gone` instead of a
  crash or a wrong success.

- Searching for widgets no longer fails while a `QMdiArea` is open, or when the `text()`
  of another plugin's widget raises an exception.

- `text`, `text_contains`, `text_re` and the snapshot use the same text for every
  widget, and `label` also finds labels outside the parent locator.

- `fill` and `set_value` accept text with `\r\n` or non-breaking spaces, and numbers
  with a floating-point error such as `0.1 + 0.2`.

- Tables that load their rows while you scroll are loaded before a row is searched,
  clicked or read; `more_rows: true` tells that rows are still missing. Hidden rows
  are listed in `hidden_rows`, and `visible_row_count` counts the others.

- `qgis_render_map` and `qgis_screenshot` no longer leave an old `.pgw` next to a new
  image, which placed it at the old position.

- Results of `qgis_get_recent_exceptions` and `qgis_get_recent_messages` have
  `dropped`, which tells that older records were discarded. `limit=0` returns none.

- A Hub that listens on the network no longer replaces its token and TLS key when it
  cannot read them, which locked out every other machine. It stops with an error;
  `--rotate` makes new ones.

- Starting a recording that fails no longer ends the running one, lines that could
  not be written are counted (`not_written`), and a recorded call names the QGIS it
  was sent to, also when `qgis_use_instance` ran at the same time.

- Long MCP calls send progress notifications to clients that ask for them, so they
  do not give up after their own timeout.

- The log file of the MCP gateway keeps working when several gateways write to it on
  Windows.

- On Windows, backslashes in `--qgis-args` and `--qgis-command` are kept.

- Arguments for a `.bat` or `.cmd` launcher that `cmd` would read as commands (`&`,
  `|`, `%`, ...) are refused with `ValueError`. So is such a character in the path of
  the launcher itself, or of the Python launcher that starts the Hub.

- QGIS that was started by a launcher which ends at once (a `.bat` with `start`) is
  stopped also when pytest is killed, on a slow start or with Python 3.14.

- `--qgis-args=""` and `qgis_args = []` mean "no arguments" instead of "not set".

- With several environments, the results of an earlier run are no longer counted when
  a child pytest stops before it writes its own.

- Two tests with the same name that fail in the same second no longer share one
  diagnostic bundle, and screenshots no longer overwrite each other when the action
  log is full.

- An exception in one subtest no longer fails the following subtests too.

- Exceptions recorded while QGIS starts or in fixtures are no longer dropped
  silently: the warning `QgisExceptionOutsideTestWarning` shows them before the next
  test.

- Passwords typed into a field no longer appear in tracebacks, JUnit XML or the
  bundle, also with `--showlocals`, after Ctrl+C, and when a QGIS exception or
  message repeats them.

- Code that could not be analyzed (NUL characters, very deep nesting) no longer
  raises; it is reported as `dangerous`.

- MCP: calls made at the same time share one Hub connection, and a timeout or an
  error in one call no longer loses the results of the others.

- MCP: text with half of a surrogate pair is refused as an invalid argument.

- MCP: `qgis_render_map` no longer attaches an unrelated local file when QGIS
  runs on another machine, nor a file that is old or not a PNG.

- `E2EAutomationClient.connect()` connects again after a failed attempt or a
  lost Hub, and leaves no event loop behind.

- The Hub no longer runs a `python.bat` or `python.exe` found in the folder of
  the opened project, and the launcher on Windows no longer looks for a command
  in the current folder.

- A project opened while QGIS was connecting to the Hub is shown correctly, and
  long or unusual project names no longer stop QGIS from registering.

- The Hub limits the size and number of connections that have not registered
  yet.

- `xfail` no longer hides a lost QGIS, an uncaught exception or a logged
  message. The exit code, JUnit XML, `summary.json` and `-x` agree.

- On Windows, QGIS and the Hub no longer stay behind when pytest is killed or
  when Ctrl+C is pressed again during cleanup.

- A hung QGIS is no longer asked again and again after a timeout.

- Relative paths work for `qgis_bin`, `qgis_python` and `qgis_command`, and a
  launch error names the program.

- Warnings pushed out by many light messages are no longer missed.

- The Hub started by pytest no longer keeps the current folder in use.

- **A widget whose Python class the application replaced is left alone.** With
  `widget.__class__ = MyEdit` on a widget made by Qt (from a `.ui` file, for
  example), looking at the UI marked the application's own reference as deleted,
  and its next use raised "wrapped C/C++ object ... has been deleted".
- **The MCP launcher works from a folder with non-ASCII characters in any
  console.** On Windows, Claude could not start the server when the plugin was in
  such a folder (for example because of the user name) and the console used
  another code page than the default, such as UTF-8.
- **The MCP launcher no longer starts Python with `-I` on macOS and Linux**,
  which would keep the `python3` of QGIS for macOS from finding its standard
  library. Not yet checked on macOS.

- **Without QtWebSockets (a separate package on Debian and Ubuntu), the plugin
  names the package to install.**

- **Passwords are hidden in more places.** Text typed with `qgis_press_key` is
  hidden in `actions.jsonl` and the MCP recordings when it went, or may have
  gone, into a password field. The arguments of a signal of a password field
  are hidden in `signal_spy_get_emissions()` and `wait_for_signal()`.

- **`expect()` no longer waits far beyond its `timeout_s` for a hung QGIS.** A
  5 s wait could take a minute and then fail with "no widget matched". It now
  says that QGIS did not answer, and a QGIS that is gone is reported at once.

- **`wait_for_signal()` no longer gives up after 30 s** when told to wait longer.

- **pytest no longer asks a QGIS that timed out or disconnected for a
  screenshot**, which doubled the wait.

- **`wait_for_ready()` no longer takes a QGIS that disconnects while it is being
  checked as ready.**

- **QGIS no longer runs a request from a peer that has not proved that it is
  the Hub.**

- **A malformed message from an unauthenticated peer no longer escapes the
  Hub's error handling.** Deeply nested JSON, very long integers and invalid
  Unicode now only close that connection, and an unexpected exception in the
  Hub is logged.

- **A client connected over the network can no longer register again as a
  QGIS** and receive commands meant for the real one.

- **A QGIS that disconnects while the Hub is checking its label is no longer
  listed,** and two QGIS waiting for the same label no longer both get it.

- **A QGIS keeps its `instance_id` when it reconnects,** also when it has no
  label and has opened a project since, or when its label was changed to `A
  (2)`. It also reports the project it opened while disconnected, and is no
  longer closed again right after it returns from more than 5 minutes of
  silence.

- **One result over 64 MiB no longer breaks the client's connection** and every
  other call waiting on it.

- **Deleting the Hub file no longer splits QGIS and its clients between two
  Hubs.** The Hub writes the file again within seconds. If another live Hub
  already owns the file, the Hub closes its connections so that everyone
  reconnects to that one, and exits with code `3`. A Hub started with
  `--listen` takes its file back once instead.

- **Counting by `title`, `label` or `placeholder` no longer counts unrelated
  menu actions.**

- **`to_be_hidden()` and `to_have_count(0)` no longer pass just because QGIS
  has no active window** while the widget is still visible.

- **`label` finds the right field in dialogs that QGIS builds in C++.**

- **A dialog that stays open after a handler answered it is not answered
  again** each time another window closes over it.

- **A dialog handler reports a disabled or hidden button as a failure** instead
  of a click, and a `once` handler is kept.

- **`qgis_select_features` refuses a wrong expression.** A syntax error or an
  unknown field fails with `invalid_expression` instead of selecting nothing
  and reporting success.

- **`sys.exit()` in executed Python code is returned as a failure** instead of
  escaping into QGIS. `KeyboardInterrupt` is handled the same way.

- **`qgis_screenshot` waits up to 10 seconds for the map to finish drawing.**
  If it is still drawing, the result has `complete: false` and a `warning`.

- **The list of always-allowed code keeps changes made by hand or by another
  QGIS.** A file that cannot be read is left alone, and `whitelist_error` says
  when a permission could not be saved.

- **Typed text follows the keyboard focus.** After a Tab, `qgis_press_key`
  sends the rest of `text` to the field that has the focus. When it cannot go
  on, it fails and `keys_sent` says how many keys were sent.

- **Ctrl+C while QGIS starts no longer leaves QGIS or the Hub running.** Any
  exception before QGIS registers now gets the same cleanup as a timeout. A
  second Ctrl+C during the cleanup kills QGIS at once.

- **A failed `fresh_qgis` setup no longer breaks the tests after it.** When
  `pytest_qgis_ready` raised, later tests were still sent to the QGIS that had
  been stopped.

- **Runs with several envs no longer end green after stopping early.** Every
  exit code of an env other than 0, 1 and 5 is now returned as it is. When
  pytest stops before the envs run, no env runs and its exit code is kept.
  `summary.json` says `not_run_due_to_parent_exit`.

- **Closing QGIS on Linux and macOS no longer waits about 17 seconds.** A QGIS
  started directly by pytest was taken for running after it had exited, with a
  wrong warning. Not yet checked on those systems.

- **`qgis_auto_fresh_after_failure` counts setup failures.** A fixture that
  fails after the `qgis` fixture is ready now counts as a failure. A QGIS that
  failed to start does not.

- **pytest no longer kills another program that took over the Hub's port.** It
  stops the process on that port only when it is the Hub it started.

- **pytest-xdist workers no longer repeat the work of the main process.** They
  do not run the envs or write `_env_stats.json`, and they pass startup message
  problems to the main process. Not yet checked with pytest-xdist itself.

- **The advice for plugins whose protocol versions do not match now works, and
  stays on screen.** It said to close every QGIS, but an open Claude session or
  script also keeps the old Hub running, so QGIS was refused again. The message
  now names them too. A refused registration stays in the message bar until you
  close it, instead of 5 seconds.

- **A QGIS that the Hub refuses no longer takes over the MCP launcher.** A newer
  plugin pointed the launcher at itself when QGIS started, even when the running
  Hub then refused it, so the next Claude session could not reach the QGIS that
  was already running. It now does so only after it has registered. A missing or
  broken launcher is still written at startup.

- **The Hub stops 30 seconds after the last QGIS closes again.** Since the Hub
  asks for its token, it dropped the goodbye of a QGIS that closed normally and
  waited 60 more seconds for it to come back.

- **A parameter that the plugin does not know is refused.** An older plugin in
  QGIS ignored what a newer client asked for and still reported success. It now
  fails with a message that names the parameter and the plugin's version, and
  does nothing. `qgis_list_instances` shows each QGIS's `package_version`, with a
  `version_note` when it is not the MCP server's.

- **A plugin of another protocol version no longer starts a second Hub.** When
  two QGIS had plugins whose protocol versions do not overlap, the later one
  took the refusal for "no Hub", started its own and overwrote the Hub file, so
  clients lost sight of the first QGIS without a message. It now leaves the
  running Hub alone and says in the message bar which versions differ and what
  to do. `find_live_hub` returns such a Hub, and `greet_hub` raises the new
  `HubVersionError`, a `HubProbeError`. Plugins of different versions that speak
  the same protocol work together as before.

- **Connecting a signal in `execute_python` no longer crashes QGIS later.** With
  `layer.selectionChanged.connect(lambda ...)`, where `layer` is a variable of
  the code, Python's garbage collector removed the function while Qt still held
  the connection, and the next signal ended QGIS with an access violation. The
  Worker now keeps the variables of such code for as long as the connected
  function is in use. Code that defines a class always keeps its variables.

- **The `role` selector key matches.** The role was read through
  `QAccessible`, which neither PyQt5 nor PyQt6 has, so no widget ever had a
  `role` and a selector with it matched nothing. The Worker now works the role
  out as Qt does, from the widget's Qt class and, for buttons, whether they are
  checkable or have a menu. Snapshot nodes and widget summaries carry `role`
  (`Button`, `EditableText`, `ComboBox`, ...); widgets to which Qt gives no
  particular role (`Client`) have none.

- **`pytest --qgis-list-envs` works without a `qgis_environments.toml`.** It ended in an
  `AttributeError`; it now prints nothing and exits with 0.

- **A failing test item of another pytest plugin no longer breaks the report.**
  Items without fixtures (for example, tests collected from YAML files) made
  the pytest plugin raise an `AttributeError` when they failed.

- **A Worker no longer takes a register_ack without an `instance_id` as a
  registration.** It raised an `AssertionError` in QGIS; it now hangs up and
  reconnects.

- **On Windows, stopping a Hub that failed to start runs the `taskkill.exe` of
  Windows itself.** It was looked up by name, so another `taskkill.exe` found
  first could run instead.

- **A password could stay in the action logs when a call failed without an
  answer.** The pytest `actions.jsonl` and the MCP action log redact the
  `value` put into a password field when the result says it is one, but a
  timeout, a lost connection or a widget that was not found says nothing
  about the field, so the value was written in clear text. The same
  happened in the MCP log when a long error was cut off before `masked`.
  `value` is now `"***"` in any failure that does not show which widget it
  was for (`true` / `false` are kept).

- **`--listen` with another spelling of `::`, such as `[::0]:9876`, writes
  usable addresses.** The Hub wrote `[::0]:9876` itself into
  `remote/hub.json`, which no other machine can connect to. It now lists the
  addresses of the machine, as it does for `::`.

- **The Hub no longer crashes when a connection closes.** It let go of a
  closed connection while that connection was still delivering its
  `disconnected` signal, which could free the socket under Qt and crash the
  Hub (an access violation, `0xC0000005` on Windows), most often just after
  it started, when the check that the Hub is alive disconnects. The Hub now
  owns its connections on the Qt side and deletes a closed one only after
  that signal returns.

- **A Hub that cannot listen exits with an error.** It exited with 0, as if
  another Hub had won the port, so whoever started it could not tell a
  failure from a normal stop. It now exits with 1 and logs why.

- **A Hub started through a `.bat` launcher is stopped when it does not
  come up.** On Windows the QGIS plugin starts the Hub through
  `python-qgis-ltr.bat`, so the process it held was `cmd.exe`; killing it
  after a startup timeout left the Hub's Python running. It now stops the
  whole process tree (`taskkill /T`; on POSIX the Hub's process group).

- **Hubs no longer share one log.** Every Hub wrote to
  `%APPDATA%\qgis_puppeteer\hub.log` and every started Hub's output went to
  `<TEMP>/qgis_puppeteer.spawn.log`, so pytest's Hub and the one QGIS started
  for you wrote over each other's lines. Each Hub now logs next to its Hub
  file.

- **A reply with an error code the reader does not know is no longer dropped.**
  Decoding failed on an unknown `error.code`, so the reply was thrown away and
  the caller waited until its timeout. `Error.code` (and `RequestError.code`)
  is now an `ErrorCode`, or the code as a string when this version does not
  know it; `e.code == ErrorCode.X` works as before, and `error_code_value()`
  gives the string in both cases. Unknown fields are ignored, as before.

- **A message of an unknown type is answered.** The Hub answered any message
  it could not read with id `"<unknown>"`, which no sender could match, and
  QGIS did not answer at all, so the sender waited until its timeout. Both now
  answer with the message's own id: `unsupported_message` for a type they do
  not know (`details.type`), `invalid_command` for a broken message. A message
  without a readable id, or a broken reply, is only logged.

- **The Hub passes on a reply only from the QGIS it sent the request to.** It
  matched replies by id alone, so any connection could answer a request in
  place of the QGIS that was running it.

- **A click moves the focus first, as a person's click does.** A click called
  `click()` or sent mouse events, and neither moves the focus, so a table cell
  being edited kept its editor: the editor commits its value when it loses the
  focus, and a "Save" button clicked through qgis-puppeteer ran before the value
  was committed. Every click (`Locator.click()`, `click_widget()`, MCP
  `qgis_click_widget`, with or without `cell`, `kind` and `wait=False`) now
  gives the focus as Qt does for a mouse press: to the first widget, from the
  clicked one up to its window, that takes focus by click. A widget that takes
  no focus, such as a tool bar button, leaves the focus where it is.

- **The pytest plugin requires pytest 8.4 or later.** It declared pytest 7.0,
  but its tests read how pytest 8.4 stores a fixture's scope and failed on
  earlier versions.

- **The MCP gateway could run a command twice.** When a reply did not come in
  time, or the connection dropped while waiting, or anything unexpected went
  wrong, the gateway reconnected and sent the same request again. The first
  one had already reached QGIS, so a click or a Python run could happen twice.
  The gateway now sends a request again only when it knows the request never
  left (the cached connection was already closed, as after restarting QGIS or
  the Hub). Otherwise it reconnects for the next call and returns
  `request_timeout` or `connection_lost`, saying the command may have run.
  `AutomationClient` tells the two apart: a call that was not sent raises
  `RequestNotSentError`, a subclass of `NotConnectedError`; a connection lost
  after sending still raises `NotConnectedError` itself. Once the Hub has
  closed the connection, a call fails at once with `RequestNotSentError`
  instead of waiting out its timeout, and `connect()` opens a new connection.

- **A command that timed out could still run in QGIS later.** QGIS reads
  requests on its GUI thread, so a request sent while a modal dialog was open
  waited there and ran once the dialog closed, long after the caller had given
  up. The Hub now gives each request a deadline from its `timeout_ms` (30 s when
  absent), and QGIS drops a request it reads after the deadline without running
  it (`request_expired`, logged in QGIS). The Hub also returns
  `instance_timeout` when QGIS has not replied by then — the error code was
  documented but never sent — and `AutomationClient.call()` now always sends
  `timeout_ms` (its `request_timeout` when omitted) and waits one second longer
  for that reply, so a slow QGIS shows up as `RequestError` with code
  `instance_timeout` rather than `asyncio.TimeoutError`.

- **`spawn_qgis` waited out the register timeout when the launch command had
  already failed.** It watched only the Hub, so a launcher that printed an
  error and exited with code 1 (a wrong path or a missing setting) left the
  test waiting the full `register_timeout_s`, 60 s by default, and then
  failing with "did not register" and no hint of why; the launcher's stderr
  was captured but not shown. `spawn_qgis` (and so the session QGIS and its
  restart) now checks the launch process while it waits. If it exits with a
  non-zero code before QGIS registers, it fails at once with
  `WorkerLaunchFailed`, a subclass of `WorkerRegisterTimeout`, whose message
  carries the exit code, the command and the last 10 lines of stderr (also in
  `returncode` and `stderr_tail`), after the same cleanup as a timeout. An
  exit code of 0 still waits, since some launchers start QGIS and exit 0 at
  once. A plain timeout now also shows the last lines of stderr. To support
  this, `E2EAutomationClient.wait_for_ready()` takes `on_poll`, called before
  each wait; raising from it ends the wait with that exception.

- **`expect(...).to_be_disabled()` passed when no widget matched.** A widget
  that is not found comes back with `enabled: False`, and the assertion looked
  only at that, so a selector with a typo passed at once; so did
  `not_.to_be_enabled()` and the MCP tool's `qgis_wait_for(until="disabled")`.
  All three now also need the widget to exist, as Playwright's
  `toBeDisabled` does: they wait for it to appear disabled, and on timeout fail
  with the last check (`exists: False`); the pytest message says that no
  widget matched. `to_be_hidden()`, `not_.to_be_visible()` and
  `until="hidden"` still pass when nothing matches.

- **Negated value assertions passed when no widget matched.** A widget missing
  from the UI snapshot reads as the value None, which differs from any expected
  value and is not "checked", so `not_.to_have_text()`, `not_.to_contain_text()`,
  `not_.to_have_value()`, `not_.to_be_checked()` and `not_.to_have_row_count()`
  passed at once on a selector with a typo; so did the MCP tool's
  `qgis_wait_for(until="unchecked")`. The value assertions, negated or not, and
  the MCP tool's text, value, check and row-count conditions now need the
  widget to be in the snapshot, as in Playwright: they wait for it to appear,
  and on timeout fail with `found: False`, which `qgis_wait_for` also reports
  in `observed`. A widget that is found but has no such value still reads as
  None.

- **`--qgis-env=all --junit-xml` wrote a report with no tests.** Each env's child
  pytest wrote to the same file, overwriting the one before, and then the
  parent, which runs no tests itself, wrote its own empty report over all of
  them, so a CI reading the file saw zero tests and no failures. The
  `<env>::` prefix on `classname` that the guide described was never applied
  either: it ran before pytest wrote the file. With `--qgis-env=all` or
  `--qgis-env=A,B`, each child now writes to `outputs/<env>/junit.xml`, and the
  parent merges them into the `--junit-xml` file: one `<testsuite>` per env,
  named after it, each `classname` prefixed with `<env>::`, and the totals on
  `<testsuites>`. An env that did not run (cumulative `--maxfail`, or a hard
  error in an earlier env) appears as a testsuite with one skipped test, and
  one that ran but left no readable report as a testsuite with one error, so
  no env drops out silently. A single `--qgis-env` still writes pytest's own
  report, without the prefix.

- **Code run in trusted mode was not recorded anywhere.** With
  `QPUPPETEER_TRUSTED_MODE=1`, `execute_python` runs code without asking, and
  the record of what ran went to a Python logger that nothing inside QGIS
  listens to. It is now written to `QgsMessageLog` under the tag
  `QGIS Puppeteer` as `[trusted mode] exec: <first 200 characters>`, so it
  shows in QGIS's log panel and, in pytest, in the diagnostic bundle's
  `qgis_messages.jsonl`. The level is NoLevel (`"none"`), below `min_level`
  checks: pytest's QGIS always runs in trusted mode, and an Info record would
  fail every test that calls `execute_python` under
  `qgis_fail_on_message_level = info`.

- **A hung QGIS started through a launcher was left running** (#43). When
  QGIS stops answering heartbeats for long enough, the Hub drops it from
  the instance list. `spawn_qgis` (and so the session QGIS, its restart and
  the session teardown) looked up the QGIS pid in that list when cleaning
  up, so it stopped only the launcher, and the QGIS window stayed open,
  slowing anything that walks the desktop's windows. `spawn_qgis` now
  remembers the QGIS pid when it registers. If the QGIS is no longer
  listed at teardown, it checks that the pid is still the QGIS it started
  (creation time and launch token on Windows, process group on posix),
  asks it to close, kills it if it is still there after the graceful
  timeout, and logs a warning.

- **The QGIS Python launcher was found only for an LTR QGIS, and in pytest
  hardly ever.** Discovery looked only for `python-qgis-ltr.bat`, the name in
  an LTR install; a regular install has `python-qgis.bat` next to
  `qgis-bin.exe`. It also looked only under `OSGEO4W_ROOT/bin` and next to
  `sys.executable`. pytest runs on a venv's Python and a plain shell does not
  set `OSGEO4W_ROOT`, so without `qgis_python` the Hub could not start even
  with `qgis_bin` set. `find_qgis_python_launcher()` now takes `qgis_bin` and
  looks next to it first, and in each folder picks the launcher matching the
  QGIS executable's name (`qgis-ltr-bin.exe` → `python-qgis-ltr.bat`,
  `qgis-bin.exe` → `python-qgis.bat`), then either name. pytest passes
  `qgis_bin`, so setting `qgis_bin` is enough. In a regular QGIS, the plugin
  now starts the Hub through `python-qgis.bat` instead of the bare
  `pythonw.exe` next to `qgis-bin.exe`.

- **`qgis_screenshot` failed on a canvas that had drawn nothing** (#42).
  A canvas to which no layer was ever added has an empty extent and never
  draws, so `saveAsImage` left only a `.pgw` and the tool reported that the
  image was not written. Such a canvas is now saved as its background
  colour, at the canvas's size. While QGIS shows its welcome page instead
  of the canvas (no project or layer opened yet), the tool says so instead
  of saving the hidden canvas.

- **`text_contains`, `text_re`, `role` and `attr` were ignored when acting
  on a widget** (#35). They were applied when a selector was resolved in a
  snapshot (`expect`, `wait_for_widget`, `snapshot()`), but not when one
  was resolved for an operation (`click`, `fill`, actionability), so
  `{"class": "QPushButton", "text_contains": "保存"}` matched every button
  there and failed as ambiguous, or clicked the only button of that class
  whatever its text. The live resolution now judges these keys on the
  same record as the snapshot.

- **A failed entry into a password field left its value in the MCP action
  log** (#23). Since a failed `qgis_set_widget_value` became a tool error,
  `masked` sat under `error.details`, which the recorder did not look at,
  so the value was written in clear text. It now redacts it there too.

- **Leftover checks and the start hook, after review** (#28, #29). The
  state is now read right after the `qgis` fixture is ready rather than
  right before the call, so what a test's own fixture makes and cleans up
  (a layer added then removed, a selection restored) is no longer reported
  as removed. A state that cannot be read is reported once with
  `QgisLeftoverWarning` instead of passing silently. A test that already
  failed in its call gets its leftovers as a warning, not a second error.
  Only teardown failures of tests that used QGIS ask for a restart.
  `selection` notices a different set of the same size. An environment
  variable set by the environment or a `fresh_qgis` marker now wins over
  the same one from `pytest_qgis_before_spawn`.

- **Table rows, popups and dialog handlers, after review** (#22, #24, #27).
  A list view with `setModelColumn` was clicked and selected in the hidden
  column 0; a row picked without a column now uses the first column on
  screen. A column shrunk to zero width counts as hidden, like one hidden
  with `setColumnHidden`. A click is checked to land on the cell first
  (`click_missed`, `cell_disabled`, `row_gone` for a row removed before a
  queued click, which also keeps its place with a persistent index). Cell text is
  matched as shown (an empty cell is `""`, booleans `true` / `false`,
  numbers and dates as the delegate displays them), columns past the
  snapshot limit can be addressed, duplicate header names are
  `column_ambiguous`, `{"row", "text"}` together is refused, and duplicate
  `QListWidget` texts are `row_ambiguous`. A popup's `title` in the live
  selector is the menu's `title()`, as in the snapshot and dialog
  handlers; hidden menu items are not candidates; `&&` is a literal `&`;
  `wait_for_popup` ignores `&` in titles. A `once` handler that could not
  be applied is kept for the dialog it was meant for, and with no handlers
  the tick no longer writes a property onto host dialogs. A read-only
  `QgsFileWidget` is reported as not editable, so `fill()` waits for it.

- **Canvas input, after review** (#26). A queued mouse action checks the
  point against the map at the moment of sending and records
  `point_outside_canvas` instead of sending it; the CRS transform is built
  then too, and a transform error is `transform_failed`. The in-viewport
  check uses the rounded pixel the map tool receives. `crs` with `pixel`
  and drags of more than 1000 steps are refused. Typed text sends Return
  and Tab for newlines and tabs and Shift for capitals. `Canvas` takes
  `pixel=True`.

- **A double or right click on a table row picked by a hidden column's text
  went to the hidden cell** (#24). A table that keeps an ID column hidden
  to identify rows, matched with `cell={"text": id, "column": "ID"}`, got
  the mouse events at the hidden cell's empty rectangle, so the row was
  never hit. The click now goes to the first visible column of that row,
  in on-screen order; with no visible column it is `no_visible_column`.

- **A dialog handler fired again and again on a modal it did not close, and
  could skip a new one** (#21). The handler tracked the modal it had handled
  by `id()` of the Python wrapper, but PyQt may return a new wrapper for each
  `activeModalWidget()` call, so the same modal looked new on every tick, and
  a closed modal's address reused by the next one made that one look handled.
  The modal now carries its own key in a dynamic property. Registering a
  handler re-evaluates the modal that is open, which the changing `id()` used
  to do by accident.

- **A selector's `index` picked the first candidate when candidates looked
  alike** (#20). `_finalize_match` mapped the chosen summary back to its widget
  with `list.index`, which finds the first equal summary, so two widgets with
  the same class and object name (two unnamed `QTabWidget`s, one in a dock)
  always resolved to the first whatever `index` said. It now maps by identity.
  This was the only such lookup, but every widget RPC goes through it — click,
  set_value, actionability and nested Locators. `root_object_name` also only
  looked at top-level windows; when none has the name, a visible widget with
  that object name inside a window (a dock, a panel) becomes the root, and
  several such widgets are `selector_ambiguous`. Hidden widgets are left out,
  so a closed dock or a closed window not yet deleted does not count.

- **A QGIS that never sent a registration was left running** (#18). When the
  plugin does not load, the QGIS never reaches the Hub, so neither the
  instance list nor the refusal record gives its pid, and a launcher that has
  already exited leaves nothing to stop. When the startup wait gives up with
  nothing of its own on the Hub, `spawn_qgis()` now finds the QGIS by its
  `launch_token`, which travels in the environment through every launcher
  step (cmd, Python, `start`). On Windows it looks at processes whose
  executable name starts with `qgis` (`qgis-ltr-bin.exe`) and, through one
  handle each, checks that the process was created between the launch and the
  timeout, reads its `QPUPPETEER_LAUNCH_TOKEN` from the process environment
  (Toolhelp32, NtQueryInformationProcess and ReadProcessMemory through ctypes;
  64-bit Windows 8 or later), and terminates it through that same handle when
  the token is its own, so a reused pid cannot redirect the kill. Parent links
  are not followed: once a launcher step exits, the live process list no longer
  connects QGIS to the launcher. A QGIS started by hand carries no token.
  Processes that cannot be inspected (no access, already gone) are skipped and
  counted in a warning. On posix the QGIS command runs in its own process
  group, which is killed. A launcher that drops the environment, or a renamed
  QGIS executable, is still out of reach. Checked on QGIS 3.34 with a profile
  that lacks the plugin, started through a launcher whose intermediate `cmd`
  steps exit at once: the QGIS was found by its token and killed when the wait
  gave up, and none was left.

- **A QGIS that registered only after `spawn_qgis()` stopped waiting was left
  running** (#16). When the wait gives up, `spawn_qgis()` now tells the Hub
  that it abandoned the `launch_token` (new client-to-Hub message
  `abandon_launch`; no reply, so an older Hub that cannot read it only answers
  with an error the client drops). The Hub refuses that token's registrations
  for the next 30 minutes with `launch_abandoned`, and records them like
  other refusals. The QGIS Puppeteer
  plugin closes its QGIS when it was started with a `launch_token`, has never
  registered, and is refused for any reason; it uses `close_qgis`, falls back
  to exiting after 12 seconds, and logs why to QgsMessageLog and stderr. A
  QGIS that has registered once does not close on a refused reconnect, and a
  QGIS started by hand has no token. `register_failed` now carries the
  refusal's `details.reason` (`label_conflict: too_long`). Still out of reach:
  a QGIS that tries to register after the Hub has stopped, and one that never
  sends a registration (#18). Checked on QGIS 3.34: with a 2-second wait, the
  late QGIS was refused and closed itself, and none was left.

- **Closing a QGIS that has a modal dialog open** (#16 design, used by #9 and
  #11). The teardown and the session restart asked QGIS to close its main
  window, which does nothing while a modal dialog runs its own `exec()` loop —
  a host's login dialog shown while the project opens is enough — so they
  waited 15 seconds and then killed the pid. QGIS now closes through
  `qgis_puppeteer.qgis_tools.app_tools.close_qgis`: in rounds a fifth of a
  second apart it discards changes (project dirty flag, edits in editable
  layers, so no save prompt appears), rejects the topmost modal through a
  queued `reject()` (a dialog whose `reject()` asks a question of its own does
  not block the procedure, and the question is rejected in the next round),
  and closes the main window once no modal is left. It gives up after about 10
  seconds and leaves the kill to the caller, as before. A QGIS whose plugin
  predates this is asked the old way. Checked on QGIS 3.34: with a modal open
  a session restart took 8.9s instead of waiting out the 15s; with a dialog
  that refuses to close, the kill still ended it.

- **A QGIS that did not become usable within the startup timeout was left
  running** (#16, first part). On `WorkerRegisterTimeout` `spawn_qgis()` only
  stopped the process it had started, which a launcher such as
  `qgis-ltr.bat` has already left. It now looks once more for its own
  `launch_token`: in the instance list (registered but still blocked, for
  example by a slow project load) or among the Hub's refused registrations
  (#13). If the QGIS is there its pid is known, and it is killed — not asked
  to close, since a blocked GUI would only answer at the request timeout. A
  QGIS that registers only after the wait gave up, or never registers, is
  still out of reach.

- **On Windows the Hub that pytest started stayed behind after the session**
  (#14). The Hub runs under `qgis_python`, by default `python-qgis-ltr.bat`, so
  the process pytest held was `cmd.exe` and the Hub's python its child;
  `terminate()` stopped `cmd.exe` only ("Hub subprocess terminated
  (returncode=1)" was cmd's exit), and the Hub kept its port for minutes until
  its idle shutdown. The teardown, and the clean-up after a Hub that never
  started listening, now stop the whole tree (`taskkill /T /F`; on posix the
  Hub runs in its own process group, which is signalled), then check that the
  port closed. If the launcher had already gone, the process still listening
  on the port is found through `netstat` and stopped; otherwise a warning says
  the port is still open. Checked on QGIS 3.34: no Hub was left after a
  session.

- **`fresh_qgis` QGIS were not registered when the test name was long, and stayed
  behind** (#13). The Hub took worker labels of at most 32 characters, and
  `fresh_qgis` labels its QGIS `fresh-<test name>`, so a test name over 26
  characters was refused; nothing told the waiting side, which gave up after
  `qgis_startup_timeout` with "did not register", and with a launcher that
  exits early the QGIS was left running. Now:
  - The label limit is 128 characters (ADR-0001 §5 had no reason for 32, and
    nothing depended on it). A `fresh_qgis` label that would still be longer
    uses the parameter numbers instead of their values
    (`fresh-test_open[2]`); the full test id is logged with the instance and
    written to the diagnostic bundle's `fresh_qgis.json`.
  - `spawn_qgis()` raises `ValueError` before launching when the label it is
    given (`label=` or `QPUPPETEER_WORKER_LABEL`) is one the Hub would refuse.
    It does not rewrite labels the caller chose.
  - The Hub remembers refused registrations per `launch_token` (the latest 64)
    and returns them from `list_instances` when asked with
    `include_rejected=True` (`RejectedRegistration`, with the reason and the
    QGIS pid; older Hubs return none). `wait_for_ready(launch_token)` raises
    `RegistrationRejectedError` at once instead of waiting, and `spawn_qgis()`
    then kills that QGIS by pid and raises `WorkerRegisterRejected`, a
    subclass of `WorkerRegisterTimeout`. The MCP tool `qgis_wait_ready`
    returns the tool error `registration_rejected` with the record.
  Checked on QGIS 3.34: a fresh test with a 180-character parameter registered
  as `fresh-test_…[0]`, and a QGIS refused for a live label failed in 7s
  (QGIS startup included) with the reason, and was not left running.

- **Password fields leaked their text** (#10). `QLineEdit`s in `Password`,
  `PasswordEchoOnEdit` or `NoEcho` mode, and QGIS's `QgsPasswordLineEdit`, were
  read like any other field, so a password typed by a test or a person ended up
  in MCP responses (the agent's context) and in the diagnostic bundle. Such
  fields now report `"masked": true` and no `text` in `qgis_snapshot_ui`, in the
  widget summaries of click / set_value / actionability results, and through
  `Locator.get_text()` / `get_value()`; a `text` selector never matches their
  contents; `qgis_set_widget_value` returns `prior_value: null` and
  `masked: true`; and the `value` put into one is written as `"***"` in
  pytest's `actions.jsonl` and in MCP recordings
  (`qgis_puppeteer.action_log.redact_secret_value`). Read the contents with
  `execute_python` when a test really needs them.

- **`fresh_qgis` crashed the QGIS it was cleaning up when `qgis_command` is a
  launcher that exits early** (#9). The teardown only stopped the process it
  had started; with a launcher already gone it fell through to the
  dangling-worker path, which ran `QgsApplication.exitQgis()` inside the live
  QGIS. That function is the last step of shutdown, not a way to quit, and the
  QGIS crashed and stayed behind after a 30-second teardown. The teardown now
  stops the Worker's own pid from `list_instances`: it asks QGIS to close its
  main window (discarding project changes, so no save prompt), waits for the
  pid to go, and otherwise force-kills that pid alone, without `/T`. The
  session teardown closes leftover Workers the same way instead of sending
  `taskkill /T` to each pid.

- **`qgis_screenshot` saved a transparent image headless, and reported sizes it
  did not use** (#7). Without a canvas it started a render job but saved the
  empty image it had prepared instead of the job's result; it now renders with
  `qgis_render_map`'s renderer, over the layers shown in the layer tree (it
  used to take every project layer, hidden ones too). With a canvas,
  `QgsMapCanvas.saveAsImage` ignores `width` / `height`, yet the result echoed
  them back; it now returns the size of the saved file, and says so when
  nothing was written. The
  diagnostic bundle's `screenshot.png` was described as the main window; it is
  the map canvas only, and the docs now say so.

- **`spawn_qgis()` could return an instance that cannot answer.** Its
  launch_token wait matched on the token alone, and `list_instances` now also
  returns instances whose heartbeat has stopped, so a QGIS still busy loading
  was reported as spawned and the caller's first command blocked until the GUI
  thread freed up. `wait_for_worker()` gained the `state == "active"` filter
  when the state was introduced; this path did not. It now shares
  `wait_for_ready()` with the rest.

- **The "bare `Error executing tool` after a Hub swap" was a second, stale
  gateway.** Five rounds of field verification pointed at the gateway's error
  handling; every faithful reproduction recovered cleanly. The process list
  finally showed why: Claude Desktop's `claude_desktop_config.json` also
  defined `qgis-puppeteer`, launched with `uvx --from <vendor dir> --with mcp`,
  and the Desktop app injects that shared-pool server into Code-tab sessions
  next to the project's `.mcp.json` entry of the same name. `uvx --from <local
  dir>` never rebuilds when only `src/` changes (uv 0.8: only `--refresh`,
  `--reinstall-package` or `uv run` notice), so that copy was months old — no
  `_with_client`, no `qgis_wait_ready`, no log file — which is exactly what the
  session saw: a tool missing from the list, a silent `gateway.log`, discovery
  tools crashing while worker commands (which had a stale-connection retry for
  longer) worked. Nothing in the current gateway was wrong. The guide gains a
  "is a second gateway running?" check and the uvx path-source caveat, and
  `pyproject.toml` declares `[tool.uv] cache-keys` so `uv run`/`uv sync` from a
  local copy follow source changes.

- **Every MCP tool is guarded, and the gateway keeps a log file.** Field
  verification of f49f8f0 still produced a bare `Error executing tool
  qgis_list_instances` right after a Hub swap — instantly, twice, then fine
  once a worker command had run — and neither a faithful local reproduction
  (Qt Worker respawning a real Hub, stdio gateway on Python 3.13 / websockets
  17) nor Claude Code's own MCP log (events only, no stderr) showed the
  exception. So the fix stops depending on knowing it: `_register_tools` wraps
  every tool in `_guard_tool`, so an exception raised anywhere in a tool body,
  including before `_with_client`, comes back as `gateway_internal_error` with
  its type and traceback, and `main()` mirrors stderr into
  `<TEMP>/qgis_puppeteer/gateway.log` (`QPUPPETEER_GATEWAY_LOG`), where the
  SDK's own "unexpected exception" traceback also lands.

- **The gateway no longer leaks exceptions as a bare `Error executing tool`.**
  Right after a Hub swap, `qgis_list_instances` failed three times in a row with
  that one line and no JSON body, then recovered only after some other tool
  happened to run. Anything outside the stale-connection set escaped the tool,
  the MCP SDK treated it as a crash, and the caller saw neither the exception
  type nor its message — the gateway's stderr is not visible from the client.
  Every tool now goes through one path: a stale connection or an unexpected
  exception on the first attempt resets the connection and retries once; a
  second failure comes back as `gateway_internal_error` with the exception type
  and the tail of the traceback. A reconnect whose register is rejected is
  reported as `hub_unreachable` with the reason instead of escaping.

- **A Worker whose Hub died could never get it back.** The reconnect timer
  only reopened the socket; spawning the Hub (`ensure_hub_reachable`) ran once,
  in `connect_to_hub`, at plugin load. Kill the Hub and QGIS sat alive but
  isolated forever, cycling connect → refused → retry. The reconnect path now
  goes through `ensure_hub_reachable` too (a TCP probe when the Hub is up, a
  spawn when it is not), with exponential backoff up to 30s so a Hub that
  cannot be started does not keep stalling the GUI thread. Killing the Hub is
  now a supported way to upgrade it while QGIS keeps running.
- **`qgis_wait_ready` no longer fails on the first call after QGIS starts.**
  It told callers to call it first, but returned `hub_unreachable` immediately
  when the Hub was not listening yet — which is exactly the situation right
  after launch. It now retries the connection within `timeout_s` and, if the
  Hub never comes up, reports `not_ready` with the unreachable reason in
  `details.hub_unreachable`. Other tools still return `hub_unreachable` at
  once.

- **`InstanceInfo.project` was frozen at plugin load.** It was read once when
  the Worker was built in `initGui`, before any project is open, and never
  refreshed — so a QGIS started through the launcher reported `project: null`
  forever, and the project-basename selector tier could not match it. The
  plugin now sends a new `update_info` message (Worker → Hub) from
  `iface.projectRead` (after the load completes), `QgsProject.cleared` and
  `QgsProject.fileNameChanged` (save-as); a Worker that reconnects carries the
  current value in its register. `fileNameChanged` alone was the first attempt
  and does not fire when a project is opened — verified on QGIS 3.34.
- **`qgis_list_instances` / `qgis_use_instance` / `qgis_wait_ready` reconnect
  after a Hub restart.** Only worker commands had the stale-connection retry;
  the discovery tools used the cached client as-is, so after swapping the Hub
  "list works but use_instance fails" depended on which tool hit the dead
  socket first. All tools now share one reconnect path.

- **A QGIS whose GUI thread stalls no longer turns into an unreachable zombie.**
  The Worker's `QWebSocket` lives on the QGIS GUI thread, so a heavy project load
  or a long `qgis_execute_python` stops heartbeat pongs while the process and the
  TCP connection stay alive. The Hub treated 20s without a pong as a disconnect:
  the instance vanished from `list_instances` and every call failed with
  `instance_not_found` even though QGIS was fine. Worse, a grace-period entry
  ignored pongs (`mark_seen` was a no-op for it), so once the GUI freed up the
  instance did **not** come back; after 60s the Hub deleted the entry without
  closing the socket, and the Worker — still connected, never told — never
  reconnected. Heartbeat loss is now a separate `unresponsive` state: the entry
  stays listed and routable, calls queue until the GUI thread is free, and the
  next pong restores `active`. Only after `UNRESPONSIVE_CLOSE_SECONDS` (300s)
  does the Hub assume a half-open socket, close it itself, and let the normal
  grace path run — which also triggers the Worker's auto-reconnect if it was
  alive. Same-label restarts after kill -9 still supersede promptly through the
  existing liveness probe.

- **The user guide no longer promises a QGIS confirmation dialog that does not
  exist.** Four places described the `confirm` tier as "QGIS が確認ダイアログを出して
  ユーザーに尋ねる", including a troubleshooting entry for tests hanging while waiting
  on it. No such UI exists anywhere in the code, and that hang cannot happen:
  `qgis_execute_python` refuses the call and returns `requires_confirmation` plus a
  risk analysis in the same round trip. The guide now says what actually happens and
  who involves a human — the MCP client's own approval UI, or the pytest wrapper
  raising `ConfirmationRequiredError` — spells out which permission values each caller
  may choose, and points at the list of always-allowed code as the
  remaining way to grant a permanent allowance. The same false premise is corrected
  in ADR-0002 §9 (with a dated note — the trusted-mode decision itself still holds)
  and in the `ConfirmationRequiredError` / pytest-plugin docstrings.

- **`wait_for_widget` / `Locator.snapshot()` no longer time out on a modeless
  dialog parented to the main window.** A top-level `QDialog` shown with
  `parent=mainWindow` appeared in **both** `snapshot_ui`'s `visible_dialogs`
  (it is a top-level widget) **and** the `main_window` subtree (it is a QObject
  child of the main window). The selector resolver then saw the *same* widget
  twice and strict mode reported `selector_ambiguous`, so the widget was treated
  as "not found" and the wait timed out. `snapshot_ui` now emits a **disjoint
  forest**: any widget reported as its own root (`active_modal` / each
  `visible_dialogs` entry / `main_window`) is excluded from every other root's
  subtree, so each widget appears exactly once (this also covers dialog-parented-
  to-dialog nesting). The snapshot payload is correspondingly smaller. A
  regression introduced when the strict-mode selector resolver was unified across
  the live tree and the snapshot path (ADR-0002 §8.1).
- **Live-tree resolution (`click` / `fill` / `check_actionability`) with
  `scope="any"` no longer falsely reports `selector_ambiguous`** for a parented
  top-level dialog. `_collect_candidates` walked overlapping roots (the main
  window and the dialog that is also its descendant) and collected the same
  widget twice; candidates are now de-duplicated by object identity.

Initial public release. The package is a Hub/Worker bridge between Claude
Desktop / pytest and a running QGIS, plus a pytest plugin that drives QGIS
end-to-end with a Playwright-style API.

### Added — Hub / Worker / MCP gateway

- **WebSocket Hub** routing tool calls between Clients (Claude / pytest) and
  Workers (QGIS plugin instances). Multi-instance addressable via
  `instance_id` (pid-based by default).
- **Worker** runtime with handler registry, command dispatch, structured
  errors (`INVALID_COMMAND` / `HANDLER_ERROR` / `INTERNAL_ERROR`), and
  graceful shutdown.
- **MCP gateway** exposing the same toolset to Claude Desktop via the
  Model Context Protocol.
- **`qgis_puppet` QGIS plugin** that registers the host QGIS as a Worker on
  load, handles Qt lifecycle (event-loop integration, graceful shutdown),
  and auto-spawns the Hub if it's not already running.

### Added — QGIS tools (handler suite)

- **Layer tools**: `qgis_list_layers`, `qgis_get_layer_info`,
  `qgis_select_features`, `qgis_get_selected_features`.
- **Python executor** with 3-tier permission model
  (`qgis_execute_python`, `qgis_execute_with_permission`,
  `qgis_get_whitelist`, `qgis_clear_session_permissions`).
- **Screenshot & canvas**: `qgis_screenshot`, `qgis_get_canvas_extent`,
  `qgis_set_canvas_extent`.
- **UI tools**: `qgis_snapshot_ui`, `qgis_click_widget`,
  `qgis_set_widget_value`, `qgis_check_actionability`.
- **Dialog handlers**: `qgis_register_dialog_handler` /
  `qgis_unregister_dialog_handler` / `qgis_list_dialog_handlers` /
  `qgis_clear_dialog_handlers` — auto-respond to non-modal popups during a
  test.
- **Uncaught exception recorder**: `qgis_get_recent_exceptions` /
  `qgis_clear_recent_exceptions`. Installs a chained `sys.excepthook`
  ring buffer (maxlen=200) on plugin init so Qt slot exceptions that used
  to be swallowed at the C++ → Python boundary are now observable.
- **`test.*` namespace handlers** (gated by
  `QPUPPETEER_ALLOW_TEST_HANDLERS=1`): `test.signal_spy_start` /
  `test.signal_spy_get_emissions` / `test.signal_spy_count` /
  `test.signal_spy_stop` / `test.wait_for_signal` — Playwright-style API
  for asserting on Qt signal emissions from tests.

### Added — Selector / Locator / web-first assertions (pytest plugin)

- **Playwright-style `Locator` API** with auto-wait (existence /
  visibility / enabled / not-covered / editable) and **strict mode**
  (multi-match without `index` raises `SelectorAmbiguousError`).
- **Locator chain** (`parent.locator(child)`) for nested scope resolution.
- **Web-first assertions**: `expect(locator).to_have_text(...)`,
  `to_be_visible()`, etc., with built-in retry.
- **Selector keys**: `class`, `object_name`, `text`, `text_re` (regex),
  `text_contains` (substring, handy for Qt mnemonics like `保存(&S)`),
  `attr` (forward-compat dict-of-attributes), `title`, `label`
  (`QLabel.buddy()`), `placeholder` (`placeholderText()`), `role`
  (`getByRole` via `QAccessibleInterface`), `index`. Live tree (Worker)
  and snapshot (test side) share the same matcher.
- **Selector scopes**: `top_level`, `modal` (`activeModalWidget`),
  `modal_stack[N]` (nested-modal walk; `0` = outermost, `-1` = topmost),
  `main_window`, `widget:<id>`.
- **Auto-wait `stable` check**: `Locator(stable=True)` requires two
  consecutive `check_actionability` responses with the same `geometry`
  before progressing — absorbs animations (fade-in, slide-down) so a
  click doesn't fire on a moving widget.

### Added — Test environments (ADR-0003)

- **`qgis_environments.toml` partition model** — define environments with
  `qgis_bin` / `qgis_args` / `qgis_command` / `env`, tag tests with
  `@pytest.mark.qgis_env(<name>)`, select with `pytest --qgis-env=<name>`.
  4-tier precedence: CLI > env vars > `qgis_environments.toml` env spec > ini.
  Strategies for the no-env case: `default_environment="named"` +
  `default_name=...`, or `fail`.
- **`--qgis-env=all` / `--qgis-env=A,B` meta-parent mode** — run multiple
  environments sequentially in one `pytest` invocation. The parent
  deselects all items and dispatches a child `pytest.main()` per env via
  `pytest_sessionfinish(tryfirst=True)`. Aggregation: any `1` → `1`,
  hard errors (`2`/`3`/`4`) propagate immediately and abort remaining
  envs, single no-tests-collected (`5`) is absorbed but **all-`5`** is
  preserved as a guard against silent CI greens.
- **`extends` field** for environment inheritance: `qgis_args` is
  concatenated, `env` is shallow-merged with child winning, scalar
  fields are taken from base unless overridden. Forward-references and
  cycles raise `ValueError` at TOML load.
- **`--qgis-list-envs` CLI option** prints all environments as TSV.
- **`--qgis-env-strict` CLI option** — treat per-env "no tests collected"
  (exit 5) as a real failure when meta-parent dispatching.
- **`outputs/<env_name>/_env_stats.json`** per child run (schema v1) and
  **`outputs/summary.json`** aggregated across `--qgis-env=all` runs (totals
  + per-env stats + parent exit code).
- **JUnit env-prefix post-processing** — every
  `<testcase classname="X.Y">` is rewritten to `<env_name>::X.Y` at
  child session finish (idempotent; uses stdlib
  `xml.etree.ElementTree`). Lets CI tools merge per-env JUnit files
  into a single report without losing test identity.
- **`--maxfail` accumulation across envs** — `pytest --qgis-env=all
  --maxfail=N` now stops after a total of N failures, not N per env.
  Parent reads each child's `_env_stats.json`, tracks
  `cumulative_fails`, and injects `--maxfail=<remaining>` into the next
  child via `inject_maxfail()`.

### Added — Inline QGIS spawn helper (ADR-0004)

- **`spawn_qgis()` context manager** for tests where QGIS startup options
  *are* the test subject. Exposes `SpawnedWorker` (with pid-based
  `instance_id` resolution) and `WorkerRegisterTimeout`. Captures
  stdout/stderr via PIPE + drain threads (prevents Hub-deadlock on
  chatty QGIS log output), enforces argument exclusivity with
  `ValueError`, performs a dangling-worker last-resort
  `QgsApplication.exitQgis()` on Hub-still-registered cases, and skips
  cleanly under dev mode (`QPUPPETEER_E2E_USE_RUNNING_QGIS=1`).
- **`spawn_qgis_fixture(*, scope, ...)` factory** — wrap `spawn_qgis()`
  in any pytest scope (function / class / module / session) via a
  single factory call in `conftest.py`. Supports `yield_client=True`
  for an `qgis_client` (with `use_instance(...)` already wired)
  or `yield_client=False` (default) for a raw `SpawnedWorker`.
- **`@pytest.mark.fresh_qgis(args=[...], env={...})`** — spawn a
  brand-new QGIS for a single test without disturbing the session
  worker. Composes correctly with `qgis_env`.
- **`E2EAutomationClient.use_instance(instance_id)` /
  `get_default_instance()`** — set or query a sticky default instance
  for `call(...)` routing. Used internally by `fresh_qgis`.
- **Auto fresh_qgis after failure** (opt-in,
  `qgis_auto_fresh_after_failure = true`) — chained-failure isolation.
  When a test fails in `call`, `pytest_runtest_setup` automatically
  marks the next test with `@pytest.mark.fresh_qgis`.

### Added — Diagnostic bundle (failure forensics)

- **`actions.jsonl` action timeline** — every
  `E2EAutomationClient.call(...)` records a structured `ActionRecord`
  (timestamp, command, params, result/error, instance, duration_ms,
  step_path, screenshot_path; schema_version=2). On failure the
  timeline is written as one-record-per-line JSONL into the
  diagnostic bundle. Memory-bounded by `max_actions=5000` with
  drop-oldest, thread-safe `actions` list, and thread-local step
  stack.
- **`E2EAutomationClient.step(name)` context manager** — group
  actions into nested logical steps; each `ActionRecord` carries the
  current `step_path: tuple[str, ...]`.
- **Per-action screenshots** — each `call(...)` captures a screenshot
  *after* the action and stores `screenshot_path` on the
  corresponding record. PNGs accumulate under
  `<diag_root>/_pending/<test>/`; on failure the dir is renamed
  atomically to `<bundle>/screenshots/`, on success the autouse
  fixture deletes it. Opt-out:
  `qgis_diag_capture_screenshots = false`.
- **`spawn_stdout.log` / `spawn_stderr.log`** — captured QGIS
  subprocess output for `fresh_qgis` / `spawn_qgis()` failures.
- **`meta.json`** (nodeid, env name, qgis_bin/args/command resolution,
  exception type+message, instances list, schema_version=1),
  **`traceback.txt`**, and **`hub_stdout.log` / `hub_stderr.log`**
  (last 500 lines drained from the Hub subprocess).
- **`uncaught_exceptions.json`** — Qt/Python uncaught exceptions
  recorded during the failed test, dumped from the Worker's
  excepthook ring buffer.

### Added — Failure linkage

- **Uncaught Qt/Python exception → test failure**: a
  `pytest_runtest_call` hookwrapper clears the Worker's exception
  buffer before each call phase, and `pytest_runtest_makereport`
  queries it after. If any exception is found, a previously-passing
  test is promoted to **failed** (longrepr shows the exceptions); a
  previously-failed test gets the exceptions appended via
  `report.sections`. Opt-out:
  `qgis_fail_on_uncaught_exception = false`. Default ON because
  catching silent failures is the basic guarantee. Dev mode
  (`QPUPPETEER_E2E_USE_RUNNING_QGIS=1`) skips the check so
  pre-existing exceptions from a long-running QGIS don't leak in.

### Documentation

- **ADR-0001**: qgis-puppeteer architecture (Hub / Worker / Client /
  MCP gateway, message protocol, instance routing).
- **ADR-0002**: E2E test architecture (Locator, web-first assertions,
  selector model, dialog handlers, auto-wait, fresh_qgis,
  diagnostic bundle, action timeline, uncaught exception linkage).
- **ADR-0003**: Test environments (partition model, precedence,
  meta-parent dispatch, summary.json aggregation, env-strict /
  extends / list-envs).
- **ADR-0004**: Inline QGIS spawn helper (`spawn_qgis()` context
  manager, `spawn_qgis_fixture` factory).
- User guide (`docs/user-guide.md`) with quickstarts (Claude Desktop
  / pytest / Python script), selector reference, dialog handler
  usage, env / fresh_qgis / spawn_qgis / diagnostic bundle sections,
  and troubleshooting.
- README architecture diagram and root README quickstart.
- Roadmap (`docs/roadmap.md`) with planned future work organized by
  effect category.

### CI

- GitHub Actions workflow (`.github/workflows/ci.yml`) runs tests on
  Ubuntu + Windows × Python 3.10 / 3.11 / 3.12, plus `ruff check` and
  `ruff format --check` as hard gates.

### Tests

- ~430 unit and pytester-based integration tests across the three
  packages, covering protocol message round-trips, selector matcher,
  Locator auto-wait, dialog handler dispatch, env partition
  resolution, meta-parent dispatch, spawn_qgis lifecycle, action
  recorder, exception recorder, and signal spy.

[0.1.0]: https://github.com/oruharo/qgis-puppeteer/releases/tag/v0.1.0
