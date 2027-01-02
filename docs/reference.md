# Reference

Commands, environment variables and extension points. For installation and quickstarts, see the
[User Guide](user-guide.md).

## Direct Python usage

```python
from qgis_puppeteer import AutomationClient

async with AutomationClient() as client:
    layers = await client.call("qgis_list_layers")
    print(layers)
```

Only the names in `qgis_puppeteer.__all__` and `pytest_qgis_puppeteer.__all__` are public. Every
other module is internal and may change without notice, so import `expect`, `spawn_qgis` and the
others from `pytest_qgis_puppeteer` itself, not from its submodules.

## Available commands

| Category | Commands |
|---|---|
| Layers | `qgis_list_layers`, `qgis_get_layer_info` |
| Canvas | `qgis_get_canvas_extent`, `qgis_set_canvas_extent`, `qgis_canvas_mouse`, `qgis_press_key` (mouse and key input the map tool receives) |
| Selection | `qgis_select_features`, `qgis_get_selected_features` |
| UI | `qgis_snapshot_ui`, `qgis_click_widget`, `qgis_fill`, `qgis_select`, `qgis_check`, `qgis_uncheck`, `qgis_set_value` (preconditions only; the app does not react as to a person), `qgis_read_rows`, `qgis_close_widget`, `qgis_inspect_widget` (the state and value of one widget) |
| Dialogs | `qgis_register_dialog_handler`, `qgis_unregister_dialog_handler`, `qgis_list_dialog_handlers`, `qgis_clear_dialog_handlers` — answer modal dialogs automatically |
| Capture | `qgis_screenshot` (what the canvas shows), `qgis_render_map` (fixed extent / size / DPI, for image snapshots) |
| Code | `qgis_execute_python`, `qgis_execute_with_permission`, `qgis_get_whitelist`, `qgis_clear_session_permissions` |
| Discovery (MCP only) | `qgis_list_instances`, `qgis_use_instance`, `qgis_wait_ready` — from Python, use `list_instances()` / `wait_for_ready()` |
| Behind the screen | `qgis_get_recent_exceptions`, `qgis_get_recent_messages` (QgsMessageLog, incl. message bar), and their `qgis_clear_*`; `qgis_get_leftover_state` (open dialogs, layers in editing, … after a task) |
| Waiting (MCP only) | `qgis_wait_for` — until a widget is visible / enabled / has a text or value, or a modal dialog or popup menu opens or closes; from pytest, use `expect(locator)` and `wait_for_modal()` / `wait_for_popup()` |
| Recording (MCP only) | `qgis_record_start`, `qgis_record_step`, `qgis_record_stop` — the calls go to a JSONL file in the `actions.jsonl` shape |

For a description of each tool, see the [MCP tool list](user-guide.md#mcp-tools) in the user guide. For full schemas and examples, see [Architecture document](architecture/0001-qgis-puppeteer-architecture.md).

## Architecture

```
[your client]
     ↓ WebSocket
[Hub] ← one port on 127.0.0.1, picked by the OS and written to the Hub file
     ↓ WebSocket (reverse-connect)
[QGIS + QGIS Puppeteer plugin]
```

- The Hub spawns automatically when QGIS starts; clients connect to it
- The Hub writes its address, token and pid to the **Hub file**; QGIS and
  clients read that file each time they connect
- Multiple QGIS instances share the same Hub
- Hub idle-shutdowns 30s after last client disconnects

See [ADR-0001](architecture/0001-qgis-puppeteer-architecture.md) for full design.

## Configuration via environment variables

| Variable | Default | Purpose |
|---|---|---|
| `QPUPPETEER_HUB_FILE` | `%LOCALAPPDATA%\qgis_puppeteer\hub.json` (Windows), `$XDG_RUNTIME_DIR/qgis_puppeteer/hub.json` (POSIX; without that variable, `/run/user/<uid>` if it is yours, else `~/.local/state`) | The Hub file: where the Hub writes its address and token, and where QGIS and clients read them. When set, the QGIS plugin does not start a Hub itself — it waits for the Hub that writes this file |
| `QPUPPETEER_HUB_LOG_FILE` | `hub.spawn.log` next to the Hub file | Where the output of a Hub the QGIS plugin starts goes |
| `QPUPPETEER_WORKER_LABEL` | — | Self-reported label (auto-assigned if empty) |
| `QPUPPETEER_TRUSTED_MODE` | unset | If `1`, bypass `execute_python` confirm step (CI / E2E) |
| `QPUPPETEER_LOG_LEVEL` | `INFO` | Log level of the MCP gateway (`DEBUG` / `INFO` / `WARNING` / ...), for both its stderr and `gateway.log`. It does not change the Hub's or QGIS's logs |
| `QPUPPETEER_GATEWAY_LOG` | `<TEMP>/qgis_puppeteer/gateway.log` | The MCP gateway's log file |

## Extending with custom handlers

You can register your own handlers from a QGIS plugin without depending on `qgis-puppeteer`. See [Architecture §12](architecture/0001-qgis-puppeteer-architecture.md#12-ハンドラ拡張機構).

```python
# your_qgis_plugin/puppeteer_api.py
def build_handlers(iface):
    return {
        "mydomain.do_something": lambda params: {"result": "ok"},
    }
```

The QGIS Puppeteer plugin discovers and registers it automatically.
