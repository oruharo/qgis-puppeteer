# リファレンス

コマンド、Python API、環境変数を調べるためのページである。自分のプラグインからコマンドを
足す方法も説明する。

<a id="commands"></a>

## コマンド

QGIS の中で動く命令を、コマンドと呼ぶ。Claude のツール、pytest の `qgis.call()`、スクリプトの
`AutomationClient.call()` は、同じ名前のコマンドを呼ぶ。表の「引数」で `=` の付かないものは、
必ず要る。

| コマンド | 引数と既定値 | 説明 |
|---|---|---|
| `qgis_list_layers` | なし | レイヤの一覧 |
| `qgis_get_layer_info` | `layer_name` | 1 つのレイヤの詳しい情報 |
| `qgis_select_features` | `layer_name`, `expression`, `wait=True` | QGIS の式でフィーチャを選ぶ |
| `qgis_get_selected_features` | `layer_name`, `limit=100` | 選んだフィーチャの属性 |
| `qgis_get_canvas_extent` | なし | 地図の表示範囲 |
| `qgis_set_canvas_extent` | `xmin`, `ymin`, `xmax`, `ymax`, `wait=True` | 表示範囲を変える |
| `qgis_canvas_mouse` | `action="click"`, `point`, `points`, `button="left"`, `modifiers`, `crs`, `pixel=False`, `steps`, `delta`, `canvas`, `wait=True` | [地図のマウス操作](dialogs-and-map.md#map-input) |
| `qgis_press_key` | `key`, `text`, `action="tap"`, `modifiers`, `target="canvas"`, `canvas`, `wait=True` | [キーを押す](dialogs-and-map.md#map-input) |
| `qgis_screenshot` | `output_path`, `width`, `height`, `overwrite=False` | 地図に今映っている画像を保存する |
| `qgis_render_map` | `output_path`, `extent`, `crs`, `width`, `height`, `dpi`, `layers`, `background_color`, `antialiasing=True`, `draw_labels=True`, `draw_selection=True`, `overwrite=False` | [地図を画像に描く](dialogs-and-map.md#map-image) |
| `qgis_snapshot_ui` | `max_depth=8`, `include_invisible=False`, `include_main_window=False` | 窓と部品の一覧 |
| `qgis_inspect_widget` | `selector`, `operation="click"`, `snapshot=False` | 1 つの部品の状態と値 |
| `qgis_click_widget` | `selector`, `wait=True`, `kind="left"`, `cell` | [クリックする](widgets.md#actions) |
| `qgis_close_widget` | `selector`, `wait=True` | 窓を閉じる |
| `qgis_fill` | `selector`, `value`, `wait=True`, `verify=True`, `commit=True` | [欄に値を入れる](widgets.md#values) |
| `qgis_blur` | `selector` | 欄を離れる |
| `qgis_select` | `selector`, `value`, `wait=True`, `verify=True` | 項目・タブ・行を選ぶ |
| `qgis_check` / `qgis_uncheck` | `selector`, `wait=True`, `verify=True`, `cell` | チェックを付ける / 外す |
| `qgis_set_value` | `selector`, `value`, `wait=True`, `verify=True`, `cell` | プログラムから値を入れる（前提を作るとき） |
| `qgis_read_rows` | `selector`, `start=0`, `max_rows`, `path`, `role="display"`, `cell` | [表の行を読む](widgets.md#tables) |
| `qgis_register_dialog_handler` | `name`, `predicate`, `action`, `once=True`, `button` | [窓への自動の答え](dialogs-and-map.md#dialog-handler)を登録する |
| `qgis_unregister_dialog_handler` | `name` | 登録を 1 つ外す |
| `qgis_list_dialog_handlers` / `qgis_clear_dialog_handlers` | なし | 登録を一覧する / 全部外す |
| `qgis_execute_python` | `code` | [許可](using-claude.md#permissions)されたコードを実行する |
| `qgis_execute_with_permission` | `code`, `permission` | 許可を付けてコードを実行する |
| `qgis_get_whitelist` / `qgis_clear_session_permissions` | なし | 許可の一覧 / この QGIS だけの許可を消す |
| `qgis_get_recent_exceptions` | `limit` | [捕まらなかった例外](hidden-failures.md#uncaught-exceptions) |
| `qgis_get_recent_messages` | `min_level`, `tags`, `sources`, `after_seq`, `limit` | [QGIS のログ](hidden-failures.md#message-log) |
| `qgis_clear_recent_exceptions` / `qgis_clear_recent_messages` | なし | 記録を消す |
| `qgis_get_leftover_state` | `items` | [残った状態](hidden-failures.md#leftover-state) |
| `test.signal_spy_*` / `test.wait_for_signal` | [signal を待つ](dialogs-and-map.md#signals) | pytest 用。Claude からは呼べない |

`layer_name` には、レイヤの名前か ID を書く。同じ名前のレイヤが 2 つ以上あると `layer_ambiguous` に
なるので、`qgis_list_layers` の `id` で指す。

既定値を書いていない引数は、省略できる（`selector` などの必須のものを除く）。画像の
`output_path` は `.png` で終わる絶対パスで、省くと一時ファイルになる。

`qgis_list_instances`、`qgis_use_instance`、`qgis_wait_ready`、`qgis_wait_for`、`qgis_record_*` は
Claude だけのツールで、コマンドではない。

### 結果の形

QGIS Puppeteer のコマンドは dict を返す。失敗は次の形になる。

```json
{"success": false, "error": "layer_not_found", "message": "...", "details": {}}
```

`call()` は、この失敗を**例外にしない**。`result["success"]` を確かめる。pytest の
`qgis.list_layers()` のような専用のメソッドは、例外を上げる。`error` の意味は
[困ったとき](troubleshooting.md) にある。

<a id="python-api"></a>

## Python API

公開しているのは、`qgis_puppeteer.__all__` と `pytest_qgis_puppeteer.__all__` にある名前だけである。
ほかのモジュールは予告なく変わる。`expect` や `spawn_qgis` は、`pytest_qgis_puppeteer` から直接
import する。pytest の `qgis` のメソッドは [部品を指定して操作する](widgets.md#qgis-methods) にある。

### AutomationClient

引数は、どれも名前で渡し、どれも省略できる。

| 引数 | 既定 | 意味 |
|---|---|---|
| `hub_file` | `QPUPPETEER_HUB_FILE`、無ければ既定の場所 | アドレスと token を読む Hub ファイル |
| `address` / `token` | Hub ファイルの値 | つなぐ Hub（`"host:port"`）と、その token |
| `request_timeout_s` | `30.0` | `call()` が答えを待つ秒数 |
| `register_timeout` / `connect_timeout` | `5.0` / `2.0` | Hub との挨拶 / Hub への接続を待つ秒数 |

`async with AutomationClient() as client:` で、つないで閉じる。動く例は
[使い始める](getting-started.md#start-script) にある。次のメソッドは、どれも `await` する。

| メソッド | すること |
|---|---|
| `call(command, params=None, *, instance=None, timeout_s=None)` | コマンドを呼び、結果を返す |
| `list_instances(*, include_disconnected=False)` | QGIS の一覧を `InstanceInfo` の list で返す |
| `wait_for_ready(selector=None, *, timeout_s=60.0, require_project=False)` | QGIS が答えるまで待つ。`require_project=True` なら、プロジェクトを読み終わるまで待つ |
| `wait_for_instance(selector, *, timeout_s=30.0)` | 指定した QGIS が現れるまで待つ |
| `current_max_seq()` / `wait_for_new_instance(since_seq, *, timeout_s=30.0)` | 起動の前に番号を控え、そのあとに現れた QGIS を待つ |
| `connect()` / `close()` | `async with` を使わずに、つなぐ / 閉じる |

`InstanceInfo` でよく使うのは `instance_id`、`label`、`pid`、`project`、`state`
（`active` / `unresponsive` / `disconnected`）、`launch_token`、`package_version` である。`instance` と
`selector` の書き方は [QGIS を選ぶ](multiple-qgis.md#choose-qgis) にある。

### 例外

| 例外 | いつ出るか | 送り直してよいか |
|---|---|---|
| `HubFileError`、`ConnectionRefusedError` | Hub が動いていない。どちらも `OSError` の子 | つながってから送る |
| `HubAuthError`、`RegisterError` | Hub を信用できない、または Hub に断られた | 原因を直してから送る |
| `RequestNotSentError` | 送る前に、接続が切れていた | つなぎ直して送ってよい |
| `NotConnectedError` | 送ったあとに、接続が切れた | 実行されたかもしれない。状態を確かめる |
| `RequestError` | Hub か QGIS がエラーを返した。`e.code` と `e.details` を見る | `code` による。`instance_timeout` なら、実行されたかもしれない |
| `asyncio.TimeoutError` | Hub が時間内に答えなかった | 実行されたかもしれない |
| `TimeoutError` | `wait_for_*` が時間切れになった | — |
| `RegistrationRejectedError`、`AttributionAmbiguousError` | 待っていた QGIS を Hub が断った / 新しい QGIS が 2 つ以上現れた | — |

`OSError` と `TimeoutError` のもの以外は、`AutomationClientError` の子である。

<a id="run-python"></a>

### Python コードを実行する

コードが `_result` に入れた値が、結果の `result` に入る。許可されていないコードは実行されず、
`requires_confirmation` が返る。例外にはならないので、必ず確かめる。

```python
code = "_result = QgsProject.instance().fileName()"
result = await client.call("qgis_execute_python", {"code": code})
if result.get("requires_confirmation"):
    # once: この 1 回 / session: この QGIS が動いている間 / always: いつも
    result = await client.call(
        "qgis_execute_with_permission", {"code": code, "permission": "once"}
    )
if result["success"]:
    print(result["result"])
else:
    print(result["error"], result["message"])
```

- `_result` には、数・文字列・list・dict など、JSON にできる値を入れる。レイヤなどを入れると、
  `result` は `None`、`result_serializable` は `False` になる。
- `print` の出力は `stdout` に入る。コードが例外を上げると `error` は `python_error` になり、
  `details` に `traceback` と `stdout` が入る。
- `always` を whitelist に書けなかったときも、コードは実行され、理由が `whitelist_error` に入る。

<a id="environment-variables"></a>

## 環境変数

どれも、設定しなくてよい。「読む所」のプロセスを起動する環境に付ける。

| 変数 | 読む所 | 既定 | 用途 |
|---|---|---|---|
| `QPUPPETEER_HUB_FILE` | すべて | 下の表 | Hub ファイルの場所 |
| `QPUPPETEER_HUB_LOG_FILE` | QGIS | Hub ファイルの隣の `hub.spawn.log` | プラグインが起こした Hub の出力先 |
| `QPUPPETEER_HUB_PYTHON` | QGIS | 自動で探す | Hub を起こす Python。見つからないときに指定する |
| `QPUPPETEER_WORKER_LABEL` | QGIS | Hub が付ける | その QGIS の[名前](multiple-qgis.md#labels) |
| `QPUPPETEER_WORKER_TAKEOVER` | QGIS | なし | `1` で、同じ名前の QGIS から[名前を引き継ぐ](multiple-qgis.md#labels) |
| `QPUPPETEER_WORKER_LABEL_SUFFIX` | QGIS | なし | `1` で、同じ名前があれば `A (2)` のように[番号を付ける](multiple-qgis.md#labels) |
| `QPUPPETEER_TRUSTED_MODE` | QGIS | なし | `1` で[信頼モード](using-claude.md#trusted-mode) |
| `QPUPPETEER_ALLOW_TEST_HANDLERS` | QGIS | なし | `1` で `test.` で始まるコマンドを使えるようにする |
| `QPUPPETEER_QT_DIALOGS` | QGIS | なし | `1` で、ファイルの窓を [Qt のもの](dialogs-and-map.md#file-dialogs)にする。pytest か launcher が起こした QGIS だけで効く |
| `QPUPPETEER_LOG_LEVEL` | MCP サーバー | `INFO` | MCP サーバーのログの細かさ |
| `QPUPPETEER_GATEWAY_LOG` | MCP サーバー | `<TEMP>/qgis_puppeteer/gateway.log` | MCP サーバーのログファイル |
| `QPUPPETEER_MCP_RECORD` | MCP サーバー | なし | `1` で、始めから[操作を記録](using-claude.md#mcp-recording)する |
| `QPUPPETEER_MCP_RECORD_DIR` | MCP サーバー | `<TEMP>/qgis_puppeteer/recordings` | 操作の記録の保存先 |
| `QPUPPETEER_QGIS_BIN`、`_QGIS_ARGS`、`_QGIS_COMMAND`、`_QGIS_PYTHON` | pytest | ini の値 | [pytest の設定](pytest.md#settings)を上書きする |
| `QPUPPETEER_E2E_USE_RUNNING_QGIS` | pytest | なし | `1` で、[起動している QGIS](pytest.md#dev-mode) を使う |

MCP サーバーの変数は、Claude の設定の `env` に書く。pytest が起こす QGIS では、
`QPUPPETEER_TRUSTED_MODE` と `QPUPPETEER_ALLOW_TEST_HANDLERS` が `1` になる。

`QPUPPETEER_LAUNCH_TOKEN` は、自分のスクリプトで起動した QGIS を
[見分ける](multiple-qgis.md#launch-token)ときに設定する。`QPUPPETEER_CLOSE_IF_UNREGISTERED`、
`QPUPPETEER_META_CHILD`、`QPUPPETEER_HUB_EXTRA_SYSPATH` は、内部で使う。自分では設定しない。

### Hub ファイル

Hub は、自分のアドレスと token を Hub ファイルに書く。QGIS と操作する側は、つなぐたびにこの
ファイルを読む。同じフォルダに、Hub のログ `hub.log` もできる。

| OS | 既定の場所 |
|---|---|
| Windows | `%LOCALAPPDATA%\qgis_puppeteer\hub.json` |
| macOS・Linux | `$XDG_RUNTIME_DIR/qgis_puppeteer/hub.json`。変数が無ければ `/run/user/<uid>/qgis_puppeteer/hub.json`、それも無ければ `~/.local/state/qgis_puppeteer/hub.json` |

**`QPUPPETEER_HUB_FILE` を、いつもの環境変数に設定しない。** この変数があると、プラグインは Hub を
起こさず、誰かがそのファイルを書くのを待つ。Hub は、最後の接続が切れて 30 秒たつと終わる。

<a id="custom-handlers"></a>

## 自分のプラグインからコマンドを足す

自分の QGIS プラグインに `puppeteer_api.py` を置くと、そのプラグインの機能をコマンドとして
呼べる。`qgis_puppeteer` を import する必要は無い。QGIS Puppeteer が無い QGIS でも、自分の
プラグインはそのまま動く。

QGIS Puppeteer は、QGIS の起動が終わるころに、有効なプラグインの `puppeteer_api.py` を探し、
`build_handlers(iface)` を呼んで、返ってきた関数を登録する。`build_handlers` は 2 度呼ばれることが
あるので、関数の dict を返すだけにする。

```mermaid
sequenceDiagram
    participant Script as pytest・スクリプト
    participant QP as QGIS Puppeteer
    participant Mine as 自分のプラグイン
    Note over QP,Mine: QGIS の起動
    QP->>Mine: build_handlers(iface)
    Mine-->>QP: {コマンド名: 関数}
    Note over Script,Mine: 呼び出し
    Script->>QP: call("my_plugin.count_features", 引数)
    QP->>Mine: 関数(引数の dict)
    Mine-->>QP: 戻り値
    QP-->>Script: 結果
```

### 例

レイヤのフィーチャを数えるコマンドを足す。フォルダ `my_plugin` を QGIS のプラグインのフォルダに
置き、有効にして、QGIS を起動し直す。すでにプラグインがあれば、`puppeteer_api.py` だけを足す。

`my_plugin/metadata.txt`:

```ini
[general]
name=My Plugin
qgisMinimumVersion=3.34
description=Example of a custom command
version=0.1.0
author=Example
email=author@example.com
```

`my_plugin/__init__.py`:

```python
class MyPlugin:
    def __init__(self, iface):
        self.iface = iface

    def initGui(self):
        pass

    def unload(self):
        pass


def classFactory(iface):
    return MyPlugin(iface)
```

`my_plugin/puppeteer_api.py`:

```python
from qgis.core import QgsProject


def build_handlers(iface):
    def count_features(params):
        name = params["layer"]
        layers = QgsProject.instance().mapLayersByName(name)
        if not layers:
            raise ValueError(f"no layer named {name!r}")
        return {"layer": name, "count": layers[0].featureCount()}

    return {"my_plugin.count_features": count_features}
```

スクリプトから呼ぶ:

```python
import asyncio

from qgis_puppeteer import AutomationClient, RequestError


async def main():
    async with AutomationClient() as client:
        try:
            result = await client.call("my_plugin.count_features", {"layer": "roads"})
            print(result["count"])
        except RequestError as e:
            print(e)  # worker_execution_error: no layer named 'roads'


asyncio.run(main())
```

pytest からは `qgis.call("my_plugin.count_features", {"layer": "roads"})` で呼ぶ。

### 決まり

- 関数は、引数の dict を 1 つ受け取る。`async def` にはできない。
- 関数は QGIS の画面のスレッドで動く。終わるまで、QGIS の画面は止まる。30 秒を超えるなら、呼ぶ側で
  `timeout_s` を延ばす。
- 戻り値は、JSON にできる値にする。日付は ISO 形式の文字列に、ほかの型は `str()` の結果になる。
- 関数が例外を上げると、呼ぶ側では `RequestError`（`worker_execution_error`）になる。例外の型は
  `e.details["type"]` に入る。
- コマンド名は `<プラグイン名>.<動作>` の形を勧める。`qgis_` で始まる名前は登録できない。`test.` で
  始まる名前は、`QPUPPETEER_ALLOW_TEST_HANDLERS=1` の QGIS だけで登録でき、Claude からは呼べない。
- 先に登録された名前が残る。同じ名前を、あとから上書きすることはできない。
- 足したコマンドは、Claude のツールにはならない。Claude に使わせるには、`AutomationClient` で
  コマンドを呼ぶ MCP サーバーを自分で作る。

### `invalid_command` になるとき

| 原因 | 対処 |
|---|---|
| プラグインが無効、または QGIS の起動のあとに有効にした | 有効にして、QGIS を起動し直す |
| `puppeteer_api.py` の中の import が失敗した | QGIS の Python コンソールで `import my_plugin.puppeteer_api` を実行して確かめる |
| `build_handlers` が例外を上げた、または dict を返さない | 同じコンソールで `my_plugin.puppeteer_api.build_handlers(iface)` を実行して確かめる |
| 名前が `qgis_` か `test.` で始まる | 名前を変える |
