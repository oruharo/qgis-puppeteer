# 困ったとき

症状かエラーコードから、原因と直し方を探すためのページである。まず下の表で探し、節へ進む。

失敗の形は、呼び方で違う。エラーコードは同じである。

| 呼び方 | 失敗の形 |
|---|---|
| MCP | `{"error": {"code": "...", "message": "...", "details": {...}}}` |
| pytest の部品の操作 | `WidgetOperationError`（`error` `message` `details`） |
| pytest のほかのコマンド | `QgisCommandError`（同じ属性） |
| 通信の失敗（`instance_*` など） | `RequestError`（`code` `message` `details`） |

## 症状・コードから探す

| 症状・コード | 節 |
|---|---|
| Claude に QGIS のツールが出ない | [MCP サーバーが起動しない](#mcp-not-started) |
| 新しいツールが出ない、直したのに変わらない | [MCP サーバーが 2 つある](#two-gateways)、[版が違う](#version-mismatch) |
| `hub_unreachable`、`Hub startup failed` | [Hub につながらない](#hub-unreachable) |
| `unauthorized` | [token が合わない](#unauthorized) |
| `protocol_version_mismatch` | [プロトコルの版が違う](#protocol-version-mismatch) |
| `HubAuthError` | [相手を Hub と確かめられない](#hub-auth-error) |
| `not_ready`、起動した直後に失敗する | [QGIS がまだ使えない](#not-ready) |
| `instance_not_found` / `instance_ambiguous` / `instance_disconnected` | [宛先の QGIS](#instance-not-found) |
| `instance_timeout`、`unresponsive`、返事が来ない | [QGIS が応答しない](#instance-timeout) |
| `instance_lost` / `request_timeout` / `connection_lost` | [途中で接続が切れた](#instance-lost) |
| `result_too_large` | [結果が大きすぎる](#result-too-large) |
| `gateway_internal_error` | [MCP サーバーの中の失敗](#gateway-internal-error) |
| `label_conflict` / `evicted_by_takeover` | [label が重なった](#label-conflict) |
| `did not register to Hub and answer a command` | [pytest の QGIS が登録されない](#did-not-register) |
| `qgis_python is not configured` | [QGIS の Python が見つからない](#qgis-python-not-found) |
| `WidgetNotActionableError` | [操作できるようにならない](#not-actionable) |
| `widget_not_found` / `selector_ambiguous` | [部品が無い](#widget-not-found)、[部品が複数ある](#selector-ambiguous) |
| `widget_disabled` / `widget_readonly` | [無効](#widget-disabled)、[読み取り専用](#widget-readonly) |
| `value_not_applied` | [値が変わった](#value-not-applied) |
| `ConfirmationRequiredError`、`WorkerCodeError` | [`execute_python` の失敗](#execute-python) |
| `invalid_command` | [コマンドが無い](#invalid-command) |

## 呼び出しが通らない

次の図で、最初に見る所を決める。Hub につながっているか、宛先が決まっているか、QGIS が応答しているかの順に確かめる。

```mermaid
flowchart TD
    A["エラーコードを見る"] --> B{"hub_unreachable？"}
    B -- "はい" --> C{"QGIS は起動中で<br/>プラグインは有効？"}
    C -- "いいえ" --> C1["QGIS を起動し<br/>有効にする"]
    C -- "はい" --> C2["details.reason<br/>を見る"]
    B -- "いいえ" --> D{"instance_ の<br/>後ろは？"}
    D -- "not_found<br/>disconnected" --> E["一覧を見る<br/>QGIS を待つ"]
    D -- "ambiguous" --> F["宛先を指定する"]
    D -- "timeout" --> G{"窓が<br/>開いている？"}
    G -- "はい" --> H["窓を閉じる<br/>wait=False を使う"]
    G -- "いいえ" --> I["待つ時間を延ばす"]
```

<a id="mcp-not-started"></a>

### MCP サーバーが起動しない

Claude Desktop の設定の Developer で `qgis-puppeteer` が failed になる。次のログに理由がある。

```text
%APPDATA%\Claude\logs\mcp-server-qgis-puppeteer.log
```

| ログの内容 | 直し方 |
|---|---|
| `mcp.cmd` が無い、`The system cannot find the path specified` | プラグインが有効な QGIS を 1 度起動する。[起動ファイル](getting-started.md#mcp-launcher)が作り直される |
| `spawn python ENOENT` | `command` に Python のフルパスを書く。`python -c "import sys; print(sys.executable)"` で分かる |
| 起動してすぐに終わる | `<TEMP>/qgis_puppeteer/gateway.log` を見る |

設定を直したら、Claude Desktop をタスクトレイからも終了して、起動し直す。

<a id="hub-unreachable"></a>

### `hub_unreachable`

MCP サーバーが Hub につながらない。上から順に確かめる。

1. QGIS が起動しているか。起動した直後なら、`qgis_wait_ready` で待つ。
2. その QGIS のプロファイルで、QGIS Puppeteer プラグインが有効か。プロファイルごとに
   [入れる](getting-started.md#install)必要がある。
3. `details.hub_file` が、QGIS の使う Hub ファイルと同じか。Claude の設定と QGIS の環境に、余分な
   `QPUPPETEER_HUB_FILE` が無いかを見る。QGIS の環境にあると、プラグインは Hub を起動しない。
4. `details.reason` に `unauthorized`、`protocol_version_mismatch` があるか、`details.type` が `HubAuthError` なら、
   その節へ進む。

<a id="hub-startup-failed"></a>

#### Hub が起動していない

QGIS に「QGIS Puppeteer: Hub startup failed」と 5 秒間出る。
Hub ファイルと同じフォルダ（Windows では `%LOCALAPPDATA%\qgis_puppeteer`）の `hub.spawn.log` と `hub.log` を見る。

「cannot start the Hub, because QGIS's Python was not found」と出たら、QGIS 付属の Python が見つかっていない。
`QPUPPETEER_HUB_PYTHON` に、QGIS の Python のフルパスを書く。Windows では `python-qgis-ltr.bat` か `python-qgis.bat`。
直したら QGIS を起動し直す。

<a id="stop-hub"></a>

#### Hub を止める

Hub は、最後の接続が切れて 30 秒たつと終わる。QGIS が落ちたあとは、90 秒かかる。
すぐに止めるには、次を実行する。QGIS が動いていれば、プラグインが新しい Hub を起動する。

```powershell
Stop-Process -Id (Get-Content "$env:LOCALAPPDATA\qgis_puppeteer\hub.json" | ConvertFrom-Json).pid
```

`--listen` で起動した Hub は、そのウィンドウで Ctrl+C を押して止める。

<a id="unauthorized"></a>

### `unauthorized`

Hub が、つないだ側の token を認めなかった。token は Hub を起動するたびに変わる。

| 原因 | 直し方 |
|---|---|
| `AutomationClient(token=...)` に古い token を渡した | `token` を渡さず、Hub ファイルを読ませる |
| ローカルの Hub ファイルで、別の機械のアドレスにつないだ（またはその逆） | 別の機械には `remote\hub.json`、同じ機械には既定の `hub.json` を使う |
| QGIS の環境の `QPUPPETEER_HUB_FILE` が `remote\hub.json` を指している | 外す。QGIS は、同じ機械の Hub に 127.0.0.1 でつながる |

<a id="protocol-version-mismatch"></a>

### `protocol_version_mismatch`

Hub とつなぐ側で、QGIS Puppeteer の版が違う。`details` の `hub_package_version` と `client_package_version` で、
双方の版が分かる。古い版の Hub が残っているだけのこともある。

1. QGIS のプロファイル、pytest の環境、Claude の起動ファイルが使うプラグインを、同じ版にする。1 つのフォルダを
   使えば、版はずれない。
2. QGIS、Claude、スクリプトをすべて終了する。Claude Desktop はタスクトレイからも終了する。
3. 1 分待ってから起動し直す。QGIS が落ちていたときは 2 分待つ。
4. 直らなければ、QGIS を閉じたまま [Hub を止める](#stop-hub)。

<a id="hub-auth-error"></a>

### `HubAuthError`

つないだ相手を、Hub ファイルの示す Hub だと確かめられなかった。相手には何も送っていない。
MCP では `hub_unreachable` になり、`details.type` が `HubAuthError` になる。

| メッセージ | 原因 | 直し方 |
|---|---|---|
| `The TLS certificate of ... does not match the fingerprint` | Hub の鍵が変わったか、別の Hub につないだ | QGIS の機械の `remote\hub.json` をコピーし直す |
| `sent no hello` / `did not greet with hello` | 別のプログラムがそのポートを使っているか、古い版の Hub である | 古い Hub を止め、同じ版の Hub を起動する |
| `answered register without a valid Hub proof` | Hub ファイルが古い | Hub を起動し直すか、その Hub のファイルを使う |

pytest の dev モードは `Dev mode: no live Hub ...` とだけ出す。理由を見るには、同じ Hub ファイルで
[スクリプト](getting-started.md#start-script)からつなぐ。

<a id="not-ready"></a>

### `not_ready`

`qgis_wait_ready` の時間の中で、使える QGIS が現れなかった。起動した直後の QGIS は、プロジェクトを読む間、
呼び出しに答えられない。

| 状況 | 直し方 |
|---|---|
| `details.hub_unreachable` がある | [Hub につながらない](#hub-unreachable)を見る |
| `instances` に `unresponsive` の QGIS がある | 読み込みの途中である。`timeout_s` を延ばす（600 まで） |
| `require_project=true` を付けた | プロジェクトを開いているかを確かめる。開かない QGIS では付けない |

最初の呼び出しの前に、MCP では `qgis_wait_ready`、スクリプトでは `wait_for_ready()` を呼ぶ。レイヤを使うなら
`require_project=True` も付ける。付けないと、プロジェクトを読み終わる前に返り、レイヤが 0 個のことがある。
pytest の fixture は自動で待つが、プロジェクトの読み込みは待たない。

<a id="instance-not-found"></a>
<a id="instance-disconnected"></a>
<a id="instance-ambiguous"></a>

### `instance_not_found` / `instance_disconnected` / `instance_ambiguous`

宛先の QGIS を 1 つに決められなかった。`qgis_list_instances` で一覧を見る。宛先の書き方は
[QGIS を選ぶ](multiple-qgis.md#choose-qgis)にある。

| コード | 意味 | 直し方 |
|---|---|---|
| `instance_not_found` | 合う QGIS が無い。起動の途中か、宛先の書き間違い | `qgis_wait_ready` で待つ。宛先を直す |
| `instance_disconnected` | QGIS は合っているが、接続が切れた | 60 秒以内の再接続を待つ。QGIS が落ちていれば起動し直す |
| `instance_ambiguous` | 2 つ以上の QGIS が合う | `details.candidates` を見て、`instance` に label などを渡す |

`qgis_use_instance` は、2 つ以上が合うときも `instance_not_found` を返し、`candidates` に候補を入れる。

次の図は、QGIS の状態の移り変わりである。`unresponsive` の QGIS は、まだつながっていて、宛先に使える。

```mermaid
stateDiagram-v2
    [*] --> active: 登録
    active --> unresponsive: 20 秒応答なし
    unresponsive --> active: 応答した
    unresponsive --> disconnected: 5 分応答なし
    active --> disconnected: 落ちた
    disconnected --> active: 60 秒以内に再接続
    disconnected --> [*]: 60 秒たった
    active --> [*]: 普通に閉じた
```

<a id="instance-timeout"></a>
<a id="unresponsive"></a>

### `instance_timeout`、`unresponsive`

QGIS が時間内（既定 30 秒）に応答しなかった。QGIS の画面を見て、原因を分ける。

| 原因 | 直し方 |
|---|---|
| 確認の窓が開いている | 窓を閉じる。次からは [`wait=False`](dialogs-and-map.md#wait-false) と dialog handler を使う |
| プロジェクトを読み込んでいる | `qgis_wait_ready` で待つ |
| 処理に時間がかかる | 待つ時間を延ばす（下の表） |

| 呼び方 | 待つ時間の延ばし方 |
|---|---|
| MCP | `qgis_execute_python` `qgis_execute_with_permission` `qgis_render_map` の `timeout_s`（300 まで） |
| pytest | `execute_python` `execute_python_detailed` `render_map` `call` の `timeout_s` |
| スクリプト | `call(..., timeout_s=120)`。全部なら `AutomationClient(request_timeout_s=120)` |

5 分を超える処理では、Hub が接続を切る。処理を分けるか、`QgsTask` で実行し、終わったかを別の呼び出しで確かめる。

時間切れのとき、QGIS がまだ始めていない操作は実行されない。始めていた操作は、あとで終わることがある。
もう一度頼む前に、操作が済んでいるかを `qgis_snapshot_ui` などで確かめる。

<a id="instance-lost"></a>
<a id="request-timeout"></a>
<a id="connection-lost"></a>

### `instance_lost` / `request_timeout` / `connection_lost`

返事が来る前に、接続が切れたか、Hub が答えなくなった。**操作は実行されたかもしれない。** 自動ではやり直さない。

| コード | 何が起きたか |
|---|---|
| `instance_lost` | QGIS が落ちた、閉じた、または Hub が接続を切った |
| `request_timeout` | Hub が時間内に答えなかった |
| `connection_lost` | Hub との接続が切れた |

`qgis_list_instances` で QGIS があるかを見て、操作が済んでいるかを確かめてから、もう一度頼む。接続は次の呼び出しで
自動で作り直される。

<a id="result-too-large"></a>

### `result_too_large`

結果が 64 MiB を超えた。コマンドは実行されている。範囲や件数を減らすか、QGIS でファイルに書き、パスだけを返す。

<a id="gateway-internal-error"></a>

### `gateway_internal_error`

MCP サーバーの中で、想定していない例外が起きた。`details` に例外の型と traceback の終わりの部分、ログの場所が入る。
操作が実行されたかは分からないので、確かめてからやり直す。全文は `<TEMP>/qgis_puppeteer/gateway.log` にある。
続くなら、ログの内容を付けて [Issue](https://github.com/oruharo/qgis-puppeteer/issues) で知らせてほしい。

## Claude と QGIS の版

<a id="two-gateways"></a>

### MCP サーバーが 2 つある

`claude_desktop_config.json` と `.mcp.json`（または `claude mcp add`）の両方に `qgis-puppeteer` を書くと、
Claude Desktop の Code タブでは 2 つの MCP サーバーが動く。片方だけを新しくしても、古い方が使われることがある。

次のコマンドで、動いている MCP サーバーを調べる。

```powershell
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'gateways\.mcp|_mcp_bootstrap' } |
  Select-Object ProcessId, ParentProcessId, CreationDate, CommandLine
```

親が `Claude.exe`（Desktop）のものと `claude.exe`（Claude Code）のものがあれば、設定の片方を消す。
[設定を書く場所](using-claude.md#register)は 1 つにする。

どのフォルダのコードが動いているかは、`gateway.log` の `Gateway qgis-puppeteer ...` の行で分かる。この行には、
版、フォルダ、指紋（`fingerprint`）が入る。

<a id="version-mismatch"></a>

### プラグインの版が違う

動いているプログラムは、起動したときのコードを使い続ける。プラグインを更新したら、全部を起動し直す。

| プログラム | 新しくする方法 |
|---|---|
| QGIS のプラグイン | QGIS を起動し直す |
| Hub | [Hub を止める](#stop-hub) |
| MCP サーバー | Claude Desktop を起動し直す。Claude Code では `/mcp` でつなぎ直す |

版の違いは次の所に出る。

| 出る所 | 意味 |
|---|---|
| `qgis_list_instances` の `version_note` | MCP サーバーと QGIS の版が違う |
| `qgis_list_instances` の `source_fingerprint` | コードの中身の指紋。`gateway.log` の `fingerprint` と比べる |
| pytest の `QgisPluginMismatchWarning` | pytest の環境と QGIS で、コードの中身が違う |
| `invalid_argument`（`does not know the parameter(s)`） | QGIS のプラグインが古く、その引数を知らない |

pytest の環境は、テストの QGIS が読むのと同じプラグインのフォルダに
[つなぐ](getting-started.md#connect-python)。違いを失敗にするには、
`-W error::pytest_qgis_puppeteer.QgisPluginMismatchWarning` を付ける。

## QGIS の起動と登録

<a id="label-conflict"></a>

### `label_conflict`

同じ label の QGIS が、もうつながっている。後から起動した QGIS は登録されず、メッセージバーに
`register failed (label_conflict)` と出る。

- 前の QGIS が残っていれば終了し、新しい QGIS を起動し直す。
- 2 つとも使うなら、別の label を付ける。
- 前の QGIS を待たずに起動し直すなら、[`QPUPPETEER_WORKER_TAKEOVER=1`](multiple-qgis.md#labels) を付ける。

メッセージが `Invalid label ...` なら、label の書き方が違う。[label の決まり](multiple-qgis.md#labels)を見る。

<a id="evicted-by-takeover"></a>

### `evicted_by_takeover`

別の QGIS が同じ label を引き継ぎ、この QGIS は Hub から外れた。自動ではつなぎ直さない。この QGIS も使うなら、
別の `QPUPPETEER_WORKER_LABEL` を付けて起動し直す。

<a id="did-not-register"></a>

### `did not register to Hub`（pytest）

pytest が起動した QGIS が、`qgis_startup_timeout`（既定 60 秒）の中で使えるようにならなかった。

| 原因 | 直し方 |
|---|---|
| テストのプロファイルにプラグインが無いか、無効である（一番多い） | `qgis_args` と同じプロファイルで QGIS を起動し、[プラグインを入れて](getting-started.md#install)有効にする |
| プラグインの読み込みで例外が出た | その QGIS を手で起動し、Python のエラーを見る |
| 起動に時間がかかる | [`qgis_startup_timeout`](pytest.md#settings) を延ばす |
| エラーに `started with PYTHONFAULTHANDLER=...` とある | 下の説明を見る |

`The launch command exited with code N` と出たら、起動のコマンドが失敗している。エラーに付いている stderr を読む。

<a id="faulthandler"></a>

#### `PYTHONFAULTHANDLER` がある

`PYTHONFAULTHANDLER` か `PYTHONDEVMODE` があり、QGIS に stderr が無いと、QGIS の中の Python が起動しない。
起動の bat が `start "" qgis-ltr-bin.exe` と書いていると、stderr が無くなる。QGIS にだけ空の値を渡す。

```python
# conftest.py
def pytest_qgis_before_spawn(config, kind):
    return {"env": {"PYTHONFAULTHANDLER": "", "PYTHONDEVMODE": ""}}
```

`qgis_environments.toml` の `env` に同じ変数があれば、そちらが使われるので、そこに空の値を書く。

<a id="qgis-python-not-found"></a>

### `qgis_python is not configured`（pytest）

Hub を起動するための、QGIS 付属の Python が見つからない。次のどちらかを書く。

```toml
[tool.pytest.ini_options]
# 同じフォルダの python-qgis-ltr.bat が使われる
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
# または、Python を直接指定する
qgis_python = "C:/Program Files/QGIS 3.34.6/bin/python-qgis-ltr.bat"
```

<a id="attribution"></a>

### 起動した QGIS がどれか分からない

QGIS が複数あるときは、[launch token](multiple-qgis.md#launch-token) か [label](multiple-qgis.md#labels) を付けて起動する。
pytest では [`spawn_qgis()`](pytest.md#spawn-qgis) を使う。

## 部品の操作

<a id="not-actionable"></a>

### `WidgetNotActionableError`

Locator が既定の 5 秒待っても、部品を操作できる状態にならなかった。例外の `last_check` に、最後に見た状態がある。

```python
from pytest_qgis_puppeteer import WidgetNotActionableError


def test_button(qgis):
    try:
        qgis.locator({"object_name": "okButton"}).click()
    except WidgetNotActionableError as e:
        print(e.last_check)
        raise
```

| `last_check` | 原因と直し方 |
|---|---|
| `status` が `not_found` | 前に出ている窓に部品が無い。[次の節](#widget-not-found)を見る |
| `visible` が `False` | 親が隠れているか、別のタブにある。先にタブを開く |
| `enabled` が `False` | 先に必要な入力をする |
| `not_covered` が `False` | モーダルの窓が前にある。[dialog handler](dialogs-and-map.md#dialog-handler) で答える |
| `editable` が `False` | 読み取り専用である |

条件の全部は [操作できる状態](widgets.md#actionable) にある。

<a id="widget-not-found"></a>

### `widget_not_found`

探した範囲に、selector に合う部品が無い。

1. `qgis_snapshot_ui` で、`object_name` `class` `text` の値を確かめる。
2. 部品がほかの窓にあるなら、`"scope": "any"` を足す。メインウィンドウなら `"root_object_name": "QgisApp"` を足す
   （[探す範囲](widgets.md#scope)）。
3. その部品を作るコードが失敗していないかを、[例外の記録](hidden-failures.md#uncaught-exceptions)で確かめる。

selector のキーの書き間違いは `invalid_selector` になる。

<a id="selector-ambiguous"></a>

### `selector_ambiguous`

selector に合う、見えている部品が 2 つ以上ある。pytest の Locator では、待たずに `SelectorAmbiguousError` になる。
例外のメッセージか、`last_check["diagnostics"]["candidates"]` で候補を見る。

`object_name` か親の部品で、1 つに絞る。ほかに方法が無いときだけ `index` を使う
（[1 つに決まらないとき](widgets.md#strict-mode)）。

<a id="widget-disabled"></a>

### `widget_disabled`

部品が無効である。MCP と `qgis.click_widget()` は待たずに失敗する。Locator は有効になるまで待つ。
待っても有効にならないなら、先に必要な入力や選択が足りない。

<a id="widget-readonly"></a>

### `widget_readonly`

欄が読み取り専用である。人が入力できない欄なので、`set_value` も断る。読み取り専用を外す操作（チェックを付けるなど）を
先に行う。

<a id="value-not-applied"></a>

### `value_not_applied`

入れたあとの値が、頼んだ値と違う。範囲、桁数、最大の長さに合わせて Qt が値を変えたか、プラグインの処理が値を変えた。
`details` の `requested`（頼んだ値）と `value_after`（実際の値）を比べる。

値が変わるのが正しい動きなら、`verify=False` を付け、`value_after` をテストで確かめる。

## Python とコマンド

<a id="execute-python"></a>

### `execute_python` の失敗

| 例外 | 原因 | 直し方 |
|---|---|---|
| `ConfirmationRequiredError` | QGIS が[信頼モード](using-claude.md#trusted-mode)でない。dev モードで多い | `QPUPPETEER_TRUSTED_MODE=1` を付けて QGIS を起動する |
| `WorkerCodeError` | コードの中で例外が出た | メッセージにある QGIS 側の traceback を読む |
| `NonSerializableResultError` | `_result` が JSON にできない値である | レイヤなどは、名前や件数にして返す |

例外にせず結果を見るには、`execute_python_detailed(code)` を使う。`success` `message` `traceback` `stdout` などを持つ
`ExecResult` を返す。

`QTimer.singleShot` で予約した処理の例外は、`execute_python` の失敗にならない。あとの操作で部品が見つからないときは、
[例外の記録](hidden-failures.md#uncaught-exceptions)も見る。

<a id="invalid-command"></a>

### `invalid_command`

その名前のコマンドが QGIS に無い。

| 原因 | 直し方 |
|---|---|
| 自分のコマンドの名前が `qgis_` で始まる | 登録できない。`myplugin.export` のような名前にする |
| `test.` で始まるコマンドを、自分で起動した QGIS で使った | `QPUPPETEER_ALLOW_TEST_HANDLERS=1` を付けて QGIS を起動する |
| QGIS のプラグインが古い | [版をそろえる](#version-mismatch) |

コマンドの足し方は [自分のプラグインからコマンドを足す](reference.md#custom-handlers) にある。
