# qgis-puppeteer 利用ガイド

QGIS を Claude Desktop / pytest / Python スクリプトから WebSocket で
リモート操作するためのガイド。各ペルソナ向け quickstart と、
selector・Locator・dialog handler 等の機能リファレンスをまとめる。

---

## 目次

1. [はじめに](#はじめに)
2. [インストール](#インストール)
3. ペルソナ別 quickstart
   - [Claude Desktop ユーザー](#quickstart-claude-desktop)
   - [Python スクリプト作者](#quickstart-python-script)
   - [pytest E2E 作者](#quickstart-pytest-e2e)
4. [pytest の応用](#pytest-の応用)
   - 独自の launcher / 失敗時の診断バンドル / Test Environments / `fresh_qgis` /
     `spawn_qgis()` / dev モード / `pytest_qgis_before_spawn` / fixture オーバーライド
5. [Selector リファレンス](#selector-リファレンス)
6. [Locator API](#locator-api)
7. [Dialog handler](#dialog-handler)
8. [Signal spy / wait_for_signal](#signal-spy--wait_for_signal)
9. [E2E カバレッジ計測](#e2e-カバレッジ計測)
10. [地図のキャンバスの操作（マウスとキー）](#map-canvas-input)
11. [地図の画像スナップショット（`qgis_render_map`）](#map-image-snapshot)
12. [誰にも捕まらなかった Python 例外](#uncaught-exceptions)
13. [QgsMessageLog の記録と判定](#message-log)
14. [テストのあとに残った状態の検査](#leftover-state)
15. [MCP の操作記録（探索を pytest に書き起こす元資料）](#mcp-recording)
16. [複数の QGIS を操作する](#multi-instance)
17. [別の機械・WSL から操作する](#remote)
18. [Python 実行の許可と信頼モード](#permissions)
19. [ini 設定・CLI オプション・marker（pytest）](#ini-reference)
20. [MCP ツール一覧](#mcp-tools)
21. [`qgis` fixture のメソッド一覧](#qgis-methods)
22. [環境変数リファレンス](#環境変数リファレンス)
23. [Troubleshooting](#troubleshooting)
24. [Roadmap](#roadmap)
25. [ライセンスとサポート](#ライセンスとサポート)
26. 付録: [アップグレード（dev を追いかけている場合）](#アップグレードdev-を追いかけている場合)

---

## はじめに

qgis-puppeteer は QGIS を **WebSocket 経由で外部から操作する** 基盤。

```
[Claude Desktop / pytest / your script]
                ↓ WebSocket
        [qgis-puppeteer Hub]   ← 1 つのポート（OS が選ぶ）、ルーティング
                ↓ WebSocket (Worker dial out)
        [QGIS + QGIS Puppeteer plugin]
```

入れるものは **QGIS Puppeteer プラグイン 1 つ**（フォルダ名 `qgis_puppeteer`、リポジトリの
`plugins/qgis_puppeteer/`）。中に次のものが全部入っている:

| 中身 | 役割 |
|---|---|
| `qgis_puppeteer` | コア（Hub / Worker / AutomationClient / MCP gateway） |
| `for_python/pytest_qgis_puppeteer` | pytest 用ヘルパ（Locator / fixture / 診断バンドル） |
| `qgis_plugin` | QGIS のプラグインとしての部分 |

ペルソナ別の入り口:

- **Claude に QGIS を触らせたい** → [Claude Desktop quickstart](#quickstart-claude-desktop)
- **QGIS プラグインの E2E テストを書きたい** → [pytest quickstart](#quickstart-pytest-e2e)
- **自動化スクリプトに組み込みたい** → [Python script quickstart](#quickstart-python-script)

---

## インストール

必要なもの:

- QGIS 3.34 以上（QGIS 4 を含む）
- Debian / Ubuntu では、QGIS のほかに Qt の WebSocket のパッケージ。PyQt の本体とは別に
  配られていて、無いとプラグインを読み込めない（`QGIS Puppeteer needs PyQt5.QtWebSockets`）:
  ```bash
  sudo apt install python3-pyqt5.qtwebsockets   # QGIS が Qt 6 なら python3-pyqt6.qtwebsockets
  ```
- pytest・スクリプトから使うなら、QGIS の外の Python 3.10 以上（Claude から使うだけなら
  要らない）

### 共通: QGIS plugin の配置

QGIS Puppeteer プラグインを QGIS に組み込む（必須）:

1. `plugins/qgis_puppeteer/` を、フォルダ名 `qgis_puppeteer`
   のまま QGIS のプラグインディレクトリにコピーする
   （Windows 既定: `%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\`。
   QGIS 4 では `QGIS3` の所が `QGIS4` になる。下の例も同じ）。
   チェックアウトから試すならコピーではなくジャンクションでよい:
   ```bat
   mklink /J "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_puppeteer" "<repo>\plugins\qgis_puppeteer"
   ```
2. QGIS を起動し、Plugin Manager で `QGIS Puppeteer` を有効化

プラグインのフォルダが `qgis_puppeteer` パッケージ一式を含み、標準ライブラリと QGIS に
付いてくる Qt だけで動くので、QGIS の Python に追加で入れるものは無い（Debian / Ubuntu の
パッケージを除く）。

**QGIS の Python に別の `qgis_puppeteer` を入れないこと。** QGIS は
プラグインフォルダを sys.path の先頭に足してから `import qgis_puppeteer` するので、
普通はプラグインが読まれる。ただし、それより前に別の `qgis_puppeteer`（QGIS の
site-packages、user site、ホストアプリの vendor 等にあるもの）が import されて
いると — `PYQGIS_STARTUP` のスクリプトや、先に読まれる別プラグインが import
した場合 — Python はそちらを使い、プラグインは隠れる。

### Claude Desktop ユーザー向け

ほかに入れるものは無い。MCP gateway もプラグインの中にあり、QGIS に付いてくる Python で
動く。[Quickstart: Claude Desktop](#quickstart-claude-desktop) へ。

### pytest・スクリプトの作者向け

<a id="connect-python"></a>

テストやスクリプトを動かす Python 環境（3.10 以上。venv を勧める）に、プラグインの中の
部品を見せる:

1. pytest を使うなら、その環境に pytest を入れる（`pip install pytest`、8.4 以上）。
   `async def` のテストも書くなら、`pytest-asyncio` も入れる（`qgis` fixture だけなら要らない）
2. QGIS のメニューの **プラグイン → QGIS Puppeteer → Copy pytest setup command** を選び、
   コピーされたコマンドを、その環境を有効にしたターミナルで 1 度実行する。Windows の
   既定の場所なら次のもの:
   ```bat
   python -I "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_puppeteer\for_python\qgis_puppeteer_setup.py"
   ```

その環境に `qgis_puppeteer.pth` が 1 つでき、プラグインの `for_python` フォルダが見えるように
なる。`import qgis_puppeteer` と、pytest の `qgis` fixture が使える。

- 何もコピーしないので、プラグインを更新すれば pytest 側も同じ版になる。
- 環境（venv）を作り直したとき、別のプロファイルのプラグインに替えるとき、つないだ
  プロファイルを消したときは、もう 1 度実行する。CI では、環境を作ったあとの手順に入れる。
- pip で入れた `qgis-puppeteer` が残っている環境では、そちらが使われてしまうので断る。
  表示されるコマンドで消してから実行する。
- つなぐのをやめるには、同じコマンドに `--remove` を付ける。

## Quickstart: Claude Desktop

Claude Desktop の MCP 機能を介して QGIS を制御する。

### 1. QGIS を起動

QGIS が起動すると QGIS Puppeteer プラグインが自動的に Hub を spawn し、
Worker として登録される。Hub は 127.0.0.1 の空いたポート（OS が選ぶ）で待ち受け、
そのアドレスと接続の token を **Hub ファイル**（[Hub 接続関連](#hub-接続関連)）に書く。
MCP gateway は、つなぐたびにこのファイルを読む。

### 2. Claude に登録する

QGIS のメニューの **プラグイン → QGIS Puppeteer** から、どちらかを選ぶ。クリップボードに
入る。

- **Copy Claude Desktop configuration** — `claude_desktop_config.json`（Windows では
  `%APPDATA%\Claude\claude_desktop_config.json`）に貼り付ける。すでに `mcpServers` が
  あれば、その中に `qgis-puppeteer` の項目だけを足す
- **Copy Claude Code command** — ターミナルに貼り付けて実行する

Claude Desktop なら、コピーされるのは次のような内容になる:

```json
{
  "mcpServers": {
    "qgis-puppeteer": {
      "command": "cmd",
      "args": ["/c", "C:\\Users\\<you>\\AppData\\Local\\qgis_puppeteer\\mcp.cmd"]
    }
  }
}
```

<a id="mcp-launcher"></a>

`mcp.cmd` は、プラグインが QGIS の起動時に作る**起動ファイル**で、QGIS に付いてくる Python で
プラグインの中の gateway を起こす。場所はユーザーごとに 1 つで、QGIS の版やプロファイルが
いくつあっても変わらない:

| OS | 場所 |
|---|---|
| Windows | `%LOCALAPPDATA%\qgis_puppeteer\mcp.cmd` |
| macOS | `~/Library/Application Support/qgis_puppeteer/mcp` |
| Linux | `$XDG_DATA_HOME/qgis_puppeteer/mcp`（無ければ `~/.local/share/qgis_puppeteer/mcp`） |

- プラグインがいくつもあるときは、Hub につながったことのある、いちばん新しい版を指す。
  同じ版なら、先に指したもののまま変えない。
- 指している QGIS やプロファイルを消すと、次にほかの QGIS（プラグインが有効なもの）を
  起こしたときに、そちらへ向け直す。
- `QPUPPETEER_HUB_FILE` を立てて起こした QGIS（pytest が起こすものなど）は、起動ファイルに
  触らない。
- プラグインを消しても、起動ファイルは残る。要らなくなったら、Claude の設定から
  `qgis-puppeteer` を外して、このファイルを消す。

### 3. Claude Desktop を起動して試す

Claude に話しかける:

> 「今開いているレイヤを一覧して」

Claude 側で以下のような MCP ツール呼び出しが行われる:

- `mcp__qgis-puppeteer__qgis_list_layers`
- `mcp__qgis-puppeteer__qgis_select_features`
- `mcp__qgis-puppeteer__qgis_screenshot`
- `mcp__qgis-puppeteer__qgis_use_instance`（複数の QGIS を使うとき）
- `mcp__qgis-puppeteer__qgis_wait_ready`（QGIS 起動直後に、呼び出しが通る状態
  になるまで待つ）
- ... 他

### よくある初期トラブル

| 症状 | 原因 | 対処 |
|---|---|---|
| Claude から QGIS が見えない（`hub_unreachable`） | QGIS が起動していない、プラグインが有効でない | QGIS を起動して、もう一度頼む。Claude Desktop の再起動は要らない（gateway は呼ぶたびに Hub へ繋ぐ）。続くときは [`hub_unreachable`](#hub_unreachable) |
| `instance_not_found` | Worker の登録が終わる前に呼んだ | `qgis_wait_ready` で使えるまで待ってから呼ぶ |
| `execute_python` が実行されずに返る | ホワイトリスト外のコードで confirm ゲートに当たった | 承認を取って `qgis_execute_with_permission` で再実行（[Python 実行の許可](#permissions)） |

詳しくは [Troubleshooting](#troubleshooting) も。

---

## Quickstart: Python script

Claude や pytest を介さず、自動化スクリプトから直接 QGIS を操作する。
`AutomationClient` は **async API**。

### 1. QGIS を起動

QGIS Puppeteer プラグインを有効化した QGIS を起動しておく。Hub は自動 spawn。スクリプトを
動かす Python 環境は、プラグインにつないでおく（[インストール](#connect-python)）。

### 2. スクリプト

```python
import asyncio
from qgis_puppeteer import AutomationClient

async def main():
    # Hub ファイル（QPUPPETEER_HUB_FILE、無ければ既定の場所）からアドレスと token を読む
    async with AutomationClient() as client:
        # 利用可能な instance（QGIS プロセス）を一覧
        instances = await client.list_instances()
        print(f"Found {len(instances)} QGIS instance(s)")

        # コマンド呼び出し
        layers = await client.call("qgis_list_layers")
        for layer in layers["layers"]:
            print(f"  - {layer['name']}")

        # 任意の Python コードを QGIS 内で実行する。信頼モードでない QGIS は、
        # 実行せずに確認を求める dict を返す（例外にはならない。「Python 実行の許可と信頼モード」を参照）
        code = "print('hello from QGIS', QgsProject.instance().fileName())"
        result = await client.call("qgis_execute_python", {"code": code})
        if result.get("requires_confirmation"):
            result = await client.call(
                "qgis_execute_with_permission", {"code": code, "permission": "once"}
            )
        print(result["stdout"])

        # スクショを撮る。プロジェクトもレイヤも開いていない QGIS はキャンバスの
        # 代わりにようこそ画面を出しているので、失敗が返る
        await client.call(
            "qgis_screenshot",
            {"output_path": "C:/tmp/screenshot.png", "overwrite": True},
        )

asyncio.run(main())
```

### 3. instance を切り替える

複数の QGIS が登録されているときは、呼び出しごとに `instance=` で宛先を指定する。
指定しないと、Hub がどれに送るか決められず `instance_ambiguous` のエラーになる。

```python
# label / instance_id / launch_token / プロジェクト名で指定
layers_a = await client.call("qgis_list_layers", instance="QGIS-A")
layers_b = await client.call("qgis_list_layers", instance="QGIS-B")
```

`AutomationClient` には「以後の宛先を固定する」仕組みは無い（`qgis_use_instance` は
MCP のツールで、スクリプトからは呼べない）。

詳しくは [複数の QGIS を操作する](#multi-instance) を参照。

---

## Quickstart: pytest E2E

QGIS の E2E テスト（モーダル操作含む）を書く。

### 1. プロジェクトの用意

テストを動かす Python 環境を、プラグインにつないでおく（[インストール](#connect-python)）。
`pyproject.toml`:

```toml
[tool.pytest.ini_options]
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
qgis_args = ["--profile", "test"]
qgis_startup_timeout = 60
# qgis_python（Hub を起こす QGIS 付属の Python）は、未指定なら qgis_bin の隣から探す
```

`--profile` と名前は別の要素に書く。`--profile=test` と 1 つにつなげると、QGIS は
それを読まず、何も言わずに `default` プロファイルで起きる。

### 2. テスト用プロファイルにプラグインを入れる

`--profile test` で起きる QGIS は、`default` とは別のプロファイル `test` を使う。
[インストール](#共通-qgis-plugin-の配置) で `default` に入れたプラグインはそこから
見えないので、`test` にも入れて有効にする（Windows の例。`<qgis_bin>` は上で
`qgis_bin` に書いた実行ファイル）:

1. QGIS を一度 `--profile test` で起こして閉じる。プロファイル `test` が作られる:
   ```bat
   "<qgis_bin>" --profile test
   ```
2. `test` のプラグインディレクトリにプラグインのフォルダを置く:
   ```bat
   set PLUGINS=%APPDATA%\QGIS\QGIS3\profiles\test\python\plugins
   if not exist "%PLUGINS%" mkdir "%PLUGINS%"
   mklink /J "%PLUGINS%\qgis_puppeteer" "<repo>\plugins\qgis_puppeteer"
   ```
3. もう一度 `--profile test` で起こし、Plugin Manager で `QGIS Puppeteer` を有効にして閉じる

テストのたびに新しいプロファイルを作り、要るプラグインだけを有効にして起こすなら、
この手順の代わりに [pytest の応用 7 の例](#例-起動ごとに新しいプロファイルを作る) を使う。

### 3. 最小テスト

テストは普通の（同期の）`def` で書く。`qgis` のメソッドは中で自分のイベントループを
回すので、`async def` のテストの中から呼ぶと `RuntimeError`（別のループが動いている）になる。

```python
def test_open_login_dialog(qgis):
    """qgis fixture は E2EAutomationClient。pytest-qgis-puppeteer が自動提供。"""

    # Locator で対象を捕まえる
    username = qgis.locator({"object_name": "username", "scope": "modal"})
    password = qgis.locator({"object_name": "password", "scope": "modal"})
    ok_btn = qgis.locator({"object_name": "login_btn", "scope": "modal"})

    # auto-wait 付き操作（visible / enabled / not_covered になるまで待つ）
    username.fill("alice")
    password.fill("secret")
    ok_btn.click()

    # モーダルが閉じるまで待つ
    qgis.wait_for_modal_closed(timeout_s=5.0)

    # snapshot から状態を確認
    snap = qgis.snapshot_ui(include_main_window=True)
    assert snap.get("active_modal") is None
```

---

## pytest の応用

Quickstart の先で使う機能: 独自の launcher、失敗時の診断バンドル、複数の QGIS 構成の切り替え、
テスト中の QGIS の起こし直し、dev モード、起動ごとの準備、fixture オーバーライド。

### 1. ホストアプリ独自の launcher を使いたい場合

例: ホスト固有の env / DB 接続情報を立ててから QGIS を起動する `.bat` を経由する場合。

```toml
[tool.pytest.ini_options]
qgis_command = ["scripts/launcher.bat", "--config", "e2e", "--feature", "auth"]
```

`qgis_command` があれば、QGIS の起動にはそれだけを使い、`qgis_bin` / `qgis_args` は
使わない。両方を書いてもエラーにはならず、`qgis_command` が勝つ。書いた場所は問わない
（ini の `qgis_command` は、CLI 引数の `--qgis-bin` より勝つ）。`qgis_bin` は、
`qgis_python` を書いていないときに、Hub を起こす Python を探す場所としてだけ使う。
pytest は起こす QGIS の env に `QPUPPETEER_HUB_FILE`（pytest の Hub の Hub ファイル）を
入れるので、launcher 側でそれを QGIS に渡せばよい。pytest を起こしたシェルにある
ほかの `QPUPPETEER_HUB_*` は、QGIS の env から外す。

`.bat` / `.cmd` は cmd が動かすので、引数の中の `&` `|` `<` `>` `^` `%` `"` は別の意味になり、
後ろが別のコマンドとして走ることがある。これらを含む引数は、起こす前に `ValueError` で断る
（空白も含む引数は引用符で囲まれるので、`&` などがあっても渡せる。`%` と `"` は渡せない）。
必要なら env で渡す。

`qgis_bin` / `qgis_python` と `qgis_command` の先頭には、相対パスも書ける。ini と
`qgis_environments.toml` に書いたものは pytest の rootdir から、CLI 引数と環境変数は pytest を
起動したフォルダから数える（そこに無ければ、もう一方も探す）。どこにも無ければ、QGIS を
起こす前に探した場所を出して止まる。フォルダの付かない名前（`python` など）は PATH から探す。

### 2. 失敗時の診断バンドル

`qgis`（または `qgis_client`）を使うテストが本体で落ちると、
`<qgis_diag_dir>/<nodeid>_<日時>/` に以下が自動保存される。`qgis_diag_dir` の既定は
`outputs/diagnostics` で、相対パスは pytest を起動したフォルダ（カレントディレクトリ）
から数える。`qgis_environments.toml` の env で動くときは、最後のフォルダの前に env 名が入る
（`outputs/<env 名>/diagnostics/...`）。

- `<nodeid>` はテストの nodeid の `/` `:` `[` `]` などを `_` に置き換え、120 文字で切った
  もの（`tests/test_a.py::test_b[x]` → `tests_test_a.py__test_b_x`）。`<日時>` は
  `20261027-153000` の形
- QGIS 内の未捕捉例外やメッセージで落とされたテストでも保存される
- setup や teardown のエラー（`qgis_leftover_fail` で error になったときなど）では
  保存しない

| ファイル | 内容 |
|---|---|
| `screenshot.png` | マップキャンバスの画像（`qgis_screenshot`）。メインウィンドウやダイアログは写らない |
| `snapshot_ui.json` | UI ツリー（`include_main_window=True`、深さ 12） |
| `list_instances.json` | Hub に登録されている Worker 一覧 |
| `meta.json` | `nodeid` / 解決済 `qgis_bin` / `qgis_args` / `qgis_command` / 例外 type+message / env name / instances サマリ / `not_collected`（応答しないなどで何も取れなかった QGIS と、その理由） |
| `traceback.txt` | pytest の `longrepr` テキスト |
| `uncaught_exceptions.json` | テスト中に QGIS 内で誰にも捕まらなかった Python 例外（[誰にも捕まらなかった Python 例外](#uncaught-exceptions) 参照） |
| `hub_stdout.log` / `hub_stderr.log` | Hub プロセスの直近最大 500 行 |
| `qgis_messages.jsonl` | QGIS のメッセージログ（[QgsMessageLog の記録と判定](#message-log) 参照） |
| `actions.jsonl` | テスト中に QGIS へ送った呼び出しを 1 行に 1 つ（`command` / `params` / `result` / `error` / `duration_ms` / `step_path` / `instance` / `screenshot_path`） |
| `screenshots/` | 呼び出しのたびに撮ったキャンバスの画像。`actions.jsonl` の `screenshot_path` がここを指す。ini `qgis_diag_capture_screenshots = false` で撮らない |
| `fresh_qgis.json` / `spawn_stdout.log` / `spawn_stderr.log` | `fresh_qgis` のテストだけ。そのテストの QGIS（`instance_id` / `label` / `pid`）と、その標準出力・標準エラー |
| `qgis-<名前>/` | QGIS が 2 つ以上あるときだけ。テストの宛先でない QGIS の `screenshot.png` / `snapshot_ui.json` / `uncaught_exceptions.json` / `qgis_messages.jsonl`（宛先の QGIS のものは直下） |

`--qgis-env=all` / `--qgis-env=A,B` で meta-parent モードで動かした場合、parent 側で
`outputs/summary.json` も追加で書かれる（per-env stats + totals + 集約 exit code）。

CI 上で diagnostic バンドルだけ artifact として upload しておくと、
失敗時に full transcript を読まずに原因の当たりが付けやすくなる。

### 3. Test Environments（複数 QGIS 構成の宣言的切替）

QGIS の起動構成（プロファイル / 認証有無 / バージョン / launcher）が
テストごとに異なる場合、`qgis_environments.toml` で宣言し、`@pytest.mark.qgis_env`
でテストを env に partition できる。

`qgis_environments.toml`:

```toml
[[environments]]
name = "smoke"
qgis_args = ["--profile", "test"]
description = "最小プロファイルのスモーク"

[[environments]]
name = "with_auth"
qgis_args = ["--profile", "auth_test"]
env = { MYAPP_AUTH_ENABLED = "1" }

[[environments]]
name = "qgis_lts"
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
qgis_args = ["--profile", "regression"]

[default_environment]
strategy = "named"      # 印の無いテストも選んだ env で動く。"fail" にすると印が必須
default_name = "smoke"
```

`qgis_environments.toml` は pytest の rootdir（`pytest.ini` や `[tool.pytest.ini_options]` の
ある `pyproject.toml` のフォルダ）の直下か、その下の `test_e2e/` に置く（直下を先に見る）。
ほかの場所のものは読まない。`[default_environment]` を省くと `strategy = "named"` に
なるので、`default_name` を書かないと pytest が起動時に `UsageError` で止まる。
知らないキー（`qgis-bin` のような書き間違い）も、場所と使えるキーを示して起動時に止まる。

#### env の継承（`extends`）

共通設定を base env にまとめ、差分だけ子で書く:

```toml
[[environments]]
name = "base"
qgis_args = ["--profile", "test"]
env = { MYAPP_LOG_LEVEL = "DEBUG" }

[[environments]]
name = "with_auth"
extends = "base"                       # base の qgis_bin/qgis_python/qgis_command を継承
qgis_args = ["--nologo"]               # base の args の **後ろ** に append される
env = { MYAPP_AUTH_ENABLED = "1" }     # base の env と shallow merge（同キーは子優先）
```

ルール:

- `extends` は **既出の env name** だけ参照可（前方参照禁止 / 自己参照禁止）。違反は TOML load 時に `ValueError`。
- `qgis_bin` / `qgis_python` / `qgis_command` は scalar 継承（子で上書き可）。
- `qgis_args` は **append**（base の後ろに子）。`qgis_args = []` は「引数なし」で、書かない
  （ini の値を使う）のとは違う。
- `env` table は **shallow merge**（同 key は子優先）。
- 多段（`a → b → c`）は宣言順に解決されるので OK。

テスト側で env に所属を宣言:

```python
import pytest

# ファイル単位
pytestmark = pytest.mark.qgis_env("with_auth")

# 個別テスト
@pytest.mark.qgis_env("with_auth")
def test_login_flow(qgis): ...

@pytest.mark.qgis_env("qgis_lts")
def test_lts_only_regression(qgis): ...

# opt-in で複数 env に所属（少数の cross-env テスト向け）
@pytest.mark.qgis_env("smoke", "qgis_lts")
def test_basic_open_project(qgis): ...
```

CLI で env を選択:

```bash
pytest --qgis-env=smoke                # smoke env で回す（smoke の印のテストと、印の無いテスト）
pytest --qgis-env=with_auth -k login   # 標準 -k と併用可
pytest --qgis-env=smoke,with_auth      # 2 つの env を順次実行
pytest --qgis-env=all                  # 全 env を順次実行（meta-parent モード）
pytest --qgis-list-envs                # 利用可能な env を `name<TAB>description` 形式で出力して exit
pytest --qgis-env=all --qgis-env-strict     # ある env だけ exit 5 (no tests collected) を 1 に昇格
```

- `qgis_env` の印の無いテストは、`strategy = "named"` なら選んだ env で動く（`--qgis-env` を
  省けば `default_name` の env、`--qgis-env=all` / `--qgis-env=A,B` ならどの env でも動く）。
  `strategy = "fail"` なら、印の無いテストがあるとテストを回す前に止まる。
- `qgis_env` に `qgis_environments.toml` に無い名前や文字列でないものを渡すと、テストを回す前に
  `UsageError` で止まる（`qgis_environments.toml` の無いプロジェクトでは印を見ない）。
- `--qgis-list-envs` は `--qgis-env` 指定有無に関わらず使える（一覧を出してテストは走らせずに終わる）。
- `--qgis-env-strict` は meta-parent モード専用。1 env でも「テストが拾えなかった」を fail 扱いにしたい CI 用途。**全 env が 5** のときは引き続き 5 のまま（CI が green と誤検知しないためのガード）。hard error（0 / 1 / 5 以外）は strict 関係なく即時伝播。

`--qgis-env=all` / `--qgis-env=A,B` は meta-parent モード。親 invocation が env ごとに
子 `pytest.main()` を順次起動し、各 env の exit code を集約する:

| 状況 | 親の最終 exit code |
|---|---|
| 全 env が 0 | 0 |
| いずれかが 1（fail） | 1 |
| いずれかが 0 / 1 / 5 以外（hard error。中断の 2 や、`pytest.exit(returncode=10)` など） | 即時伝播、後続 env は走らない |
| ある env だけ 5（no tests collected） | 吸収して 0 |
| **全 env** が 5 | 5（CI green 誤検知防止） |
| env を回す前に親が止まった（Ctrl+C、テストの収集の失敗など） | 親の exit code のまま。env は 1 つも走らない（`summary.json` の `skipped_reason` は `not_run_due_to_parent_exit`）。`--continue-on-collection-errors` なら収集の失敗があっても回す |

artifacts は `outputs/<env_name>/diagnostics/` に env 別に分離される。
同じ設定が何か所にもあるときは `CLI > 環境変数 > qgis_environments.toml > ini` の順に効く。

#### JUnit XML を env ごとにまとめる

meta-parent モードで `--junit-xml=report.xml` を付けると、全 env の結果が
`report.xml` 1 つにまとまる:

- env ごとに `<testsuite name="<env_name>">` が 1 つずつ並ぶ。
- 各テストの `<testcase classname="...">` は `<env_name>::<元 classname>` になる。
  テスト名だけを並べる CI の画面でも、どの env の結果か分かる。
- `<testsuites>` には全 env の件数（tests / failures / errors / skipped）と合計時間が入る。
- `--maxfail` の累積や前の env の hard error で回らなかった env は、skipped のテストを
  1 件持つ testsuite として入る。
- 回したのに結果のファイルが残らなかった env は、error のテストを 1 件持つ testsuite
  として入る。どちらも黙って抜け落ちない。

まとめるのは JUnit XML だけ。ほかのプラグインが書くファイル（pytest-html の `--html`、
pytest-cov の `--cov-report` など）は、env ごとの pytest が同じ場所に順に書くので、最後の env の
分だけが残る。全部残すなら、env を 1 つずつ `--qgis-env=<name>` で、出力先を変えて回す。

子の pytest は `outputs/<env_name>/junit.xml` に書き、全 env が終わった後で親がまとめる。
`--qgis-env=smoke` のように env を 1 つだけ選んだときは、pytest の普通の JUnit XML のまま
（prefix は付かない）。

#### `--maxfail` の env 横断累積

`--qgis-env=all --maxfail=N` のとき、parent 側で各 env の fail 数を足していき、
累積 fail が N に達した時点で残り env を skip する。次の child を
spawn する直前に `--maxfail=<remaining>` を inject するので、child 単体での
fail-fast 挙動も活きる。skip された env は `summary.json` 内で
`skipped_reason="not_run_due_to_cumulative_maxfail"` として記録される。

### 4. テスト中だけ QGIS を再起動する: `@pytest.mark.fresh_qgis`

「このテストだけ別構成で QGIS を立ち上げ直したい」「session worker を汚さず
canvas クリアな状態で 1 件動かしたい」ケース向け。

```python
import pytest

@pytest.mark.fresh_qgis(args=["--nocustomization"], env={"MYAPP_LOG_LEVEL": "DEBUG"})
def test_without_customization(qgis):
    """この test だけ GUI のカスタマイズを当てずに起こす。fixture teardown で止める。"""
    ...

@pytest.mark.qgis_env("with_auth")
@pytest.mark.fresh_qgis(args=["--skipbadlayers"])
def test_auth_skip_bad_layers(qgis):
    """env=with_auth の構成 + 追加 args で fresh worker。"""
    ...
```

合成ルール:

| キー | 振る舞い |
|---|---|
| `args` | env の `qgis_args` に **append** |
| `env` | env の `env` table に **shallow merge**（marker 側優先） |
| `qgis_bin` / `qgis_python` | env / 既存設定から解決（marker 上書き不可） |
| `qgis_command` 指定 env | marker `args` は command 末尾に append（host launcher が QGIS へ転送する責務） |

受ける引数は `args`（文字列のリスト）、`env`（文字列から文字列への dict。値はパスでもよい）、
`register_timeout_s`（使える状態になるまで待つ秒数。省くと `qgis_startup_timeout`）だけ。
ほかの引数や型の違う値は、テストを回す前に止める。

宛先の切り替えは `qgis` fixture が自動で行う: spawn 後の Worker `instance_id` を
`qgis_client.use_instance(...)` でセットし、test 終了時に元の default に戻す。

fresh の QGIS のラベル（`list_instances` やログに出る名前）は `fresh-<テスト名>`。
パラメータの値が長くてラベルの上限（128 文字）を超えるときは、値の代わりに
パラメータの番号を使う（`fresh-test_open_project[2]`）。テストの完全な名前は、
起動時のログ（`fresh_qgis: <nodeid> runs on instance_id=... (label=...)`）と、
失敗時の診断バンドルの `fresh_qgis.json` に残る。ラベルを決め打ちして送り先に
使わないこと（`qgis` がすでに切り替えている）。

dev モード（`QPUPPETEER_E2E_USE_RUNNING_QGIS=1`）下では `fresh_qgis` テストは
skip される（既存 QGIS を再起動できないため）。

#### 失敗の後に QGIS を起こし直す: `qgis_auto_fresh_after_failure`

失敗したテストが QGIS に残したもの（閉じ忘れのダイアログ、読み込んだレイヤなど）で、
後のテストが巻き添えで落ちるのを防ぐ。既定は `false`（何もしない）。

```toml
[tool.pytest.ini_options]
qgis_auto_fresh_after_failure = "session"   # または "true"
```

| 値 | 失敗の後に起きること |
|---|---|
| `session` | 次に `qgis` を使うテストの準備で、session の QGIS を閉じて起こし直す。以降のテストも新しい QGIS で動く |
| `true` | 次の 1 本だけを新しい QGIS（`fresh_qgis`）で動かす。その次からは元の session の QGIS に戻る。次の 1 本が `qgis` を使わなければ何もしない |

`true` では、汚れた session の QGIS はそのまま残る。そのため「落ちる → 次の 1 本は
通る → また落ちる」と交互になることがある。ふつうは `session` を勧める。
起こし直しのコストは、失敗 1 件につき QGIS の起動 1 回分（数秒〜十数秒）。
受ける値は `session` と、`true` / `false`（`yes` / `no`、`on` / `off`、`1` / `0` も同じ）。
ほかの値はエラーで止まる。

- テストの準備や後片付けの失敗も「失敗」に数える。準備は、`qgis` fixture が済んだあとの
  もの（ほかの fixture が QGIS を触る途中で落ちた、など）だけ。QGIS の起動そのものの
  失敗は数えない
- `session` でも、失敗したテストが `fresh_qgis` だった場合は起こし直さない
  （session の QGIS を使っていないため）
- 起こし直した QGIS は instance_id が変わる。`qgis` / `qgis_client` は
  そのまま新しい QGIS に届くが、`qgis_hub_ready` fixture の値（最初の instance_id）は古くなる
- 起こし直しの呼び出し（閉じる依頼、起動の待ち）は、次のテストの操作記録に入らない
- 起こし直せなかったときは、そのテストを error にして、次に `qgis` を使うテストで
  もう一度試す
- dev モードや、`qgis_process` fixture を override している場合（[8.](#8-完全制御が必要な場合-fixture-オーバーライド)）、
  `session` は起こし直せないので、警告だけ出して何もしない。dev モードの `true` では、
  次の 1 本が `fresh_qgis` のテストと同じく skip される
- conftest から自分で起こし直すこともできる。`qgis_process` fixture の値
  （`SessionQgis`）の `restart()` を呼ぶ
- QGIS を終了する操作のテストでは、操作のあとに `qgis.wait_for_exit(timeout_s=30)` で、今の宛先の
  QGIS が終わるのを待つ（終わらなければ `TimeoutError`。閉じる依頼はしない）。session の QGIS を
  終わらせたら、続けて使う前に `qgis_process.restart()` で起こす。`fresh_qgis` のテストなら、
  そのテストの QGIS を待つので、起こし直しは要らない。dev モードなど、pytest が起こしたのではない
  QGIS は待てない（`RuntimeError`）
- 失敗の後でなくても、決まったテストの前に起こし直したいときは、印
  `@pytest.mark.qgis_restart_before` を付ける（例: データベースに書くテストの前）。
  `qgis_auto_fresh_after_failure` の設定に関わらず効く。`fresh_qgis` のテストでは
  session の QGIS を使わないので起こし直さない。起こし直した QGIS では
  `pytest_qgis_ready` が `kind="restart"` で呼ばれるので、ホスト固有の準備
  （データベースを戻した後の確認、ログインを待つ、など）はそこに書く
  （[QGIS の起動の間のメッセージ](#qgis-の起動の間のメッセージ)）

### 5. 任意のタイミングで QGIS を立てる: `spawn_qgis()`

複数の QGIS を使うテストや「テスト本体内で QGIS を 2 つ立てて比較したい」場合は
`spawn_qgis()` context manager を直接使う:

```python
from pytest_qgis_puppeteer import spawn_qgis

QGIS_BIN = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"

def test_two_workers_compare(qgis_client):
    with spawn_qgis(
        automation_client=qgis_client,
        qgis_bin=QGIS_BIN,
        args=["--profile", "A"],
        label="worker-A",
    ) as worker_a, spawn_qgis(
        automation_client=qgis_client,
        qgis_bin=QGIS_BIN,
        args=["--profile", "B"],
        label="worker-B",
    ) as worker_b:
        # per-call の instance routing
        snap_a = qgis_client.snapshot_ui(instance=worker_a.instance_id)
        snap_b = qgis_client.snapshot_ui(instance=worker_b.instance_id)
        # 比べ方はテストが決める。ここでは見えている窓の題名を比べる
        titles_a = sorted(d.get("title", "") for d in snap_a["visible_dialogs"])
        titles_b = sorted(d.get("title", "") for d in snap_b["visible_dialogs"])
        assert titles_a == titles_b
```

`qgis_bin` には実行ファイルのパスを渡す（ini の `qgis_bin` は自動では入らない）。

相対パスは今のフォルダから数える。`args` / `command` は文字列のリスト、`env` は文字列から
文字列への dict で渡す（値は `tmp_path` などのパスでもよい。違えば起こす前に `ValueError`）。

`spawn_qgis()` は context exit で graceful → force kill する。その QGIS を
`use_instance()` で宛先にしたまま抜けたら、起こす前の宛先に戻す。

QGIS を終了する操作のテストでは、`worker_a.wait_for_exit(timeout_s=30)` で、その QGIS が終わるのを
待てる。`worker_a.pid` は起動に使ったプロセスの pid で、ランチャー（`.bat` など）を通すと QGIS より
先に終わることがあるので、終わりの判定には使わない。

pytest が強制終了されて片付けができなかったときも、起こした QGIS と Hub は残らない
（Windows。Job Object に入れて、pytest と一緒に止まるようにしている。入れられない環境では、
Python がふつうに終わるときに止めるだけになる。posix で pytest が `SIGKILL` されたときは
残る）。入れるのは pytest が起こしたプロセスと、そこから起きたものだけ。

**ラベルと、登録されなかったとき**:

- `label=`（または環境変数 `QPUPPETEER_WORKER_LABEL`）が Hub の受け付けない形なら、
  QGIS を起こす前に `ValueError` になる。受け付けるのは 1〜128 文字で、数字だけでなく、
  `@` で始まらないもの。ラベルを省くと Hub が自動で付ける
- 起こした QGIS の登録を Hub が断ったら（同じラベルの QGIS が生きている、など）、
  待ち時間を待たずに `WorkerRegisterRejected` で失敗する。メッセージに断った理由が入り、
  断られた QGIS は止めてある。`WorkerRegisterTimeout` の下位型なので、既存の
  `except WorkerRegisterTimeout` でも拾える
- 起動したコマンド（`command=` のランチャー、または `qgis_bin`）が、QGIS の登録より
  先に 0 以外の終了コードで終わったら、待ち時間を待たずに `WorkerLaunchFailed` で
  失敗する。メッセージに終了コード、コマンド、stderr の最後の 10 行（空行を除く）が
  入る。属性 `returncode` / `stderr_tail` でも読める。これも `WorkerRegisterTimeout`
  の下位型。0 で終わったときは待ち続ける（`start` で QGIS を起こしてすぐ 0 で終わる
  ランチャーがあるため）。QGIS が使える状態になっていれば、終了コードは問わない
- 待つ間に Ctrl+C を押したときや Hub が切れたときも、起こした QGIS を止めてから抜ける。
  片付けの間にもう一度 Ctrl+C を押すと、待たずに強制終了する
- `register_timeout_s` までに使える状態にならなかったら `WorkerRegisterTimeout` に
  なる。起動したコマンドが stderr に何か出していれば、その最後の 10 行がメッセージに
  入る。そのとき Hub に自分の QGIS が見えていれば（登録はされたがプロジェクトの
  読み込みで塞がっている、断られた登録の記録にある）、その pid で止めてから失敗する。
  閉じるよう頼まないのは、塞がった QGIS は応答しないため
- 待ちが切れると、その QGIS の `launch_token` を「もう待たない」と Hub に知らせる。
  後から遅れて登録してきた QGIS は Hub に断られ、QGIS Puppeteer プラグインが
  QGIS を自分で閉じる（閉じきれなければ約 12 秒後に強制終了する。どちらも理由を
  QgsMessageLog と stderr に残す）
- 自分で閉じるのは、pytest が起こし（環境変数 `QPUPPETEER_CLOSE_IF_UNREGISTERED=1` を
  付けている）、まだ一度も登録できていない QGIS だけ。登録を断られた理由は問わない。
  一度でも登録できた QGIS は、つなぎ直しを断られても閉じない（Hub が起動し直した後
  など）。人が起こした QGIS は、`qgis_puppeteer.launcher` で起こしたものも閉じない。
  pytest の QGIS も閉じさせたくなければ `env={"QPUPPETEER_CLOSE_IF_UNREGISTERED": "0"}` を渡す
- 待ちが切れた時点で Hub に自分の QGIS が何も見えなければ（登録の要求を送って
  こない。プラグインが読み込まれない、など）、環境変数の `launch_token` で探して
  止める。Windows では、名前が `qgis` で始まる実行ファイル（`qgis-ltr-bin.exe`
  など）のうち、起動から待ちが切れるまでの間に作られ、環境変数
  `QPUPPETEER_LAUNCH_TOKEN` が自分のものと一致するものだけを止める。token は
  ランチャーの途中（cmd、Python、`start` など）を通って QGIS まで届くので、途中の
  プロセスが先に終わっていても見つかる。人が起こした QGIS は token を持たないので
  巻き込まない。posix では、起動したコマンドのプロセスグループごと止める
- それでも残りうるのは、Hub が止まった後（セッションの終わり）に登録しようとする
  QGIS、ランチャーが環境変数を QGIS に渡さない作り、QGIS の実行ファイルの名前を
  変えている環境、環境変数を読めない QGIS（管理者として動いているなど）

`launch_token` の Worker が登録し、**かつ軽い read-only の往復が返る**
まで待ってから返る（`wait_for_ready()`）。重いプロジェクトを開く QGIS では
`register_timeout_s` を伸ばすこと。一覧に載ってからレイヤが揃うまでに、さらに時間が掛かる。
登録の timeout（既定 60s）は `register_timeout_s=` で上書き可能。

### 6. dev モード（既存 QGIS に相乗り）

新しい QGIS を spawn せず、既に開いている QGIS でテストを走らせるモード。
書き始め・UI 操作系のデバッグ用途。

```bash
# 環境変数を立ててから pytest 実行
export QPUPPETEER_E2E_USE_RUNNING_QGIS=1
pytest test_e2e/
```

Windows の cmd では `set QPUPPETEER_E2E_USE_RUNNING_QGIS=1`、PowerShell では
`$env:QPUPPETEER_E2E_USE_RUNNING_QGIS = "1"`。受ける値は `1` / `0`（`true` / `false`、
`yes` / `no`、`on` / `off` も同じ）で、ほかの値はエラーで止まる。

繋ぐ先は、`QPUPPETEER_HUB_FILE` の Hub ファイルに書かれた Hub。立っていなければ
既定の Hub ファイルの Hub（QGIS のプラグインが自分で起こす Hub）。その Hub が
動いていなければ、pytest はテストを始めずに止まる。相乗りする QGIS とは同じ
Hub ファイルを使う（[Hub 接続関連](#hub-接続関連)）。

別の機械や WSL から Windows の QGIS で走らせるときも dev モードを使う
（[別の機械・WSL から操作する](#remote)）。

dev モードでは、`fresh_qgis` と `spawn_qgis()` のテストは skip になる。未捕捉例外と
メッセージログでテストを落とす判定もしない。

注意: `execute_python` を多用するテストは confirm ゲートで弾かれる
（`ConfirmationRequiredError`）ので、dev モードでは UI 操作系のみ走らせるのが
安全（または対象 QGIS で `QPUPPETEER_TRUSTED_MODE=1` を立てておく）。

### 7. 起動ごとの準備: `pytest_qgis_before_spawn`

pytest が QGIS を起こす**直前**に、conftest のフック `pytest_qgis_before_spawn` が
呼ばれる。起動のたびに準備が要るもの（新しいプロファイルを一時フォルダに
作る、など）をここで済ませ、その起動だけに足す引数と環境変数を返す。
`pytest_qgis_ready`（起こしたあと）の対。

```python
# conftest.py
def pytest_qgis_before_spawn(config, kind):
    """kind は "session"（最初の QGIS）/ "restart"（起こし直し）/ "fresh"。"""
    return {"args": [...], "env": {...}}  # どちらも省ける。足すものが無ければ None
```

- `args` は `qgis_args` の後ろ（`qgis_command` を使うときはそのコマンドの後ろ）に、
  `env` は環境（`qgis_environments.toml` の `env`）に足す。環境や `fresh_qgis` の印の
  `env` で既に決めている変数は、そちらが勝つ（明示した設定を優先。ログに出る）。
  いくつかの conftest が返したものは合わせる。同じ環境変数に違う値を返すと
  `UsageError`
- QGIS を起こすたびに 1 回（session の最初、起こし直し、`fresh_qgis` のそれぞれ）。
  `spawn_qgis()` を直接使うとき（引数をその場で渡せる）と dev モードでは呼ばれない
- 例外を出すと QGIS は起こさず、そのテストの準備のエラーになる
- 足した引数はログに出る。環境変数は名前だけ出る（値に鍵などを入れることがあるため）

#### 例: 起動ごとに新しいプロファイルを作る

利用者の普段のプロファイル（入っているプラグイン、設定、最近のプロジェクト）から
テストを切り離し、テストに要るプラグインだけを有効にしたプロファイルで起こす。
どのプラグインを入れるかは利用側が決めることなので、上流は作り方を持たず、例で示す:

```python
# conftest.py
import shutil
import tempfile
from pathlib import Path

# テストに要るプラグインを並べたフォルダ（qgis_puppeteer を含む）
PLUGINS = Path(__file__).parent / "e2e_plugins"


def pytest_qgis_before_spawn(config, kind):
    root = Path(tempfile.mkdtemp(prefix="qgis-e2e-"))
    profile = root / "profiles" / "e2e"
    plugins_dir = profile / "python" / "plugins"
    shutil.copytree(PLUGINS, plugins_dir)
    enabled = "\n".join(f"{p.name}=true" for p in plugins_dir.iterdir() if p.is_dir())
    (profile / "QGIS").mkdir(parents=True)
    (profile / "QGIS" / "QGIS3.ini").write_text(f"[PythonPlugins]\n{enabled}\n", encoding="utf-8")
    config.add_cleanup(lambda: shutil.rmtree(root, ignore_errors=True))  # 終わったら消す
    return {"args": ["--profiles-path", str(root), "--profile", "e2e"]}
```

- `--profiles-path` は `profiles` フォルダの**親**（QGIS がその下の
  `profiles/<名前>` を使う）
- QGIS に同梱のコアのプラグイン（`processing` / `db_manager` / `MetaSearch` /
  `grassprovider`）は、新しいプロファイルでも既定で有効。止めたいなら
  `QGIS3.ini`（QGIS 4 では `QGIS4.ini`）の `[PythonPlugins]` に `processing=false` などと書く
- 起こし直し（`qgis_restart_before` や `qgis_auto_fresh_after_failure = session`）の
  たびに別の新しいプロファイルになる。同じプロファイルを使い回したいなら、作るのを
  1 回にして（`kind == "session"` のときだけ作り、あとは同じ引数を返す）
- `--profiles-path` の代わりに `{"env": {"QGIS_CUSTOM_CONFIG_PATH": str(root)}}` でもよい。
  指す先は `--profiles-path` と同じ `profiles` の親。`--profile` を渡さないと、QGIS は
  `profiles/profiles.ini` の `[core]` の `defaultProfile` のプロファイル（無ければ
  `default`）を使う。上の例のまま `profiles/e2e` を使うなら、
  `(root / "profiles" / "profiles.ini").write_text("[core]\ndefaultProfile=e2e\n", encoding="utf-8")`
  のように書いておく（または `profiles/default` に作る）
- **`qgis_command` で間に launcher（バッチや Python のスクリプト）をはさむ場合は、
  `args` ではなく `env` で渡す**。足した `args` は launcher の引数として読まれ、QGIS
  まで届かない（launcher が知らない引数として断ることもある）。環境変数は launcher を
  通って QGIS まで引き継がれるので、`QGIS_CUSTOM_CONFIG_PATH` で一時フォルダを指す
  （どのプロファイルが使われるかは上のとおり）

QGIS 3.34 で、session・起こし直し・`fresh_qgis` のそれぞれが別の新しい
プロファイルで起き、有効なプラグインがコアと `qgis_puppeteer` だけになることを
確かめている。

### 8. 完全制御が必要な場合: fixture オーバーライド

`qgis_command` だけでは足りない（テスト session 内で複数 launcher を使い分け
たい等）場合は、ユーザー側 `conftest.py` で `qgis_process` fixture を override:

```python
import pytest
from pytest_qgis_puppeteer import spawn_qgis

@pytest.fixture(scope="session")
def qgis_process(qgis_client):
    # QPUPPETEER_HUB_FILE などは spawn_qgis が足す。渡すのはホスト固有の env だけ
    with spawn_qgis(
        automation_client=qgis_client,
        command=["scripts/launcher.bat", "--name", "e2e"],
        env={"MYAPP_CONFIG": "e2e"},
    ) as worker:
        yield worker
```

`spawn_qgis()` は、終わるときに Hub に登録された QGIS 本体を閉じる。launcher を
`subprocess.Popen` で起こして `terminate()` しても、止まるのは launcher（`.bat` なら
`cmd.exe`）だけで、QGIS は残る。QGIS に付いてくる `qgis-ltr.bat` のように `start` で
QGIS を起こす launcher はすぐ終わるので、`taskkill /T` でも QGIS まで届かない。

`qgis_hub_process` / `qgis_client` / `qgis` fixture はそのまま使える。

---

## Selector リファレンス

`qgis_click_widget` / 値の操作（`qgis_fill` など）/ Locator が受け取る
selector dict の全キー。複数キー指定は AND セマンティクス。

書き間違い（表に無いキー、型の違う値（`None` も）、`scope` の値、正規表現の文法）は、探す前に
断る。待っても直らないので、待つ API でも待たない。MCP と Worker のコマンドは
`invalid_selector`、pytest の Locator は作るときに `InvalidSelectorError`（`ValueError` の子。
`qgis_puppeteer.selector_match`）。

### マッチキー

| キー | 型 | 用途 |
|---|---|---|
| `object_name` | str | Qt `objectName()` 完全一致。**最も推奨**（一意性が高い） |
| `object_name_re` | str | `objectName()` の正規表現（`re.search`）。QGIS が決まった形で名前を付ける窓（属性フォームの `featureactiondlg:<レイヤ>:<地物の ID>` など）を名前の一部で当てる |
| `text` | str | ボタン / ラベル / QAction の `text()` 完全一致 |
| `class` | str | Python クラス名完全一致（`"QPushButton"` 等） |
| `title` | str | 人に見えている題名の完全一致。窓・ドック・`QMdiSubWindow` は `windowTitle()`、メニューは `title()`、`QGroupBox` は枠の `title()`。窓でない部品の `windowTitle()`（Designer の既定の `"Form"` など、人には見えない）には当たらない |
| `title_contains` | str | 題名の部分一致（当たる部品は `title` と同じ） |
| `label` | str | `QLabel.buddy()` 経由で対応するラベル文字列。Playwright の `getByLabel` 相当 |
| `placeholder` | str | LineEdit/TextEdit の `placeholderText()` 完全一致 |
| `text_contains` | str | 文字の部分一致 |
| `text_re` | str | 文字の正規表現（`re.search`） |
| `role` | str | snapshot の `role`（Qt のアクセシビリティの役割。下の表） |
| `attr` | dict | snapshot の node の任意のキーの完全一致（`{"enabled": False}` など） |
| `window` | bool | `True` でトップレベルの窓（`isWindow()`）だけ、`False` で窓の中の部品だけ |
| `class_inherits` | str | Qt の型がこのクラスか、それを継承している（`QObject.inherits()`）。`class` と違い、C++ が作って sip が基底の型で包んだ widget（Python からは `QDialog` に見える `QgsAttributeDialog` など）にも、Python のサブクラスにも当たる。Python に型の無い Qt の中の部品（`QAbstractButton` に見える、タブの × の `CloseButton` や表の角の `QTableCornerButton`）も、この名前で分けられる |

主な `role` の値。Python やプラグインのサブクラスは、元の Qt のクラスと同じ役割になる。

| `role` | 部品 |
|---|---|
| `Button` | チェックできないボタン |
| `CheckBox` | チェックボックス。チェックできるボタンと `QGroupBox` も |
| `RadioButton` | ラジオボタン。チェックできて、1 つだけ選べる（`autoExclusive`）ボタンも |
| `ButtonMenu` / `ButtonDropDown` | メニューの付いたボタン（`ButtonDropDown` は長押しで開く `QToolButton`） |
| `EditableText` | `QLineEdit` / `QTextEdit` / `QPlainTextEdit`（読み取り専用でも） |
| `StaticText` | 文字の `QLabel` / `QTextBrowser` |
| `Graphic` / `Animation` | 画像の `QLabel` / 動く画像（`QMovie`）の `QLabel` |
| `ComboBox` / `SpinBox` / `Slider` / `ProgressBar` | それぞれの部品。日付と時刻の欄は `SpinBox` |
| `List` / `Tree` / `Table` | 一覧・ツリー・表 |
| `PageTabList` | タブの並び（`QTabBar`） |
| `Dialog` / `AlertMessage` / `Window` | ダイアログ / `QMessageBox` / メインウィンドウとドック |
| `PopupMenu` / `MenuBar` / `ToolBar` / `StatusBar` | それぞれの部品 |
| `Grouping` | `QGroupBox` / `QDialogButtonBox` |

ただの `QWidget`・`QTabWidget`・`QScrollArea` など、Qt が決まった役割を持たせていない部品と
QAction には `role` が無い。

操作（`click()` など）も、値の読み取り（`get_text()` など）も、確かめ（`expect`）も、MCP の
`qgis_wait_for` も、同じ 1 つの探し方で部品を探す。読んだ部品と、操作する部品は同じになる。

既定の `scope` は、前に出ている窓だけを探す。ほかの窓にある部品を読むときは、操作と同じく
`scope` か `root_object_name` を書くか、窓の Locator からつなぐ
（`qgis.locator({"title": ..., "scope": "any"}).locator({...})`）。QGIS が後ろにあって、前に
出ている窓が無いときは、読み取りと確かめは見えている窓の全部から探す（操作は探さない）。
`wait_for_widget()` は、`scope` も `root_object_name` も書かなければ、いつも見えている窓の
全部から探す。

```python
# どの窓も開いていない（leftover_state の dialogs と同じ範囲）
expect(qgis.locator({"scope": "any", "window": True, "class_inherits": "QDialog"})).to_have_count(0)

# QGIS が開いた属性フォームを閉じる
qgis.locator({"scope": "any", "class_inherits": "QgsAttributeDialog"}).close()
```

dialog handler の predicate でも `window` / `class_inherits` を使える。

QAction（メニューやツールバーの項目）に当たるのは、`object_name` / `text` とその部分一致・
正規表現で指すか、`class` / `class_inherits` で QAction と分かるときだけ。`title` / `label` /
`placeholder` や `attr` だけの selector では、数えるときも候補にしない。

### スコープ・絞り込みキー

| キー | 型 | 用途 |
|---|---|---|
| `scope` | str | `"modal"`（既定） / `"active_window"` / `"popup"` / `"any"` / `"modal_stack[N]"` |
| `root_object_name` | str | トップレベル widget を `objectName()` で絞る（例: `"QgisApp"`） |
| `index` | int | 候補が複数ある場合に何番目を採用するか（0 から。隠れた部品も数える） |

### Strict mode

`index` を指定**せず**に、見えている部品が 2 つ以上当たると、`selector_ambiguous` エラーで
fail する（黙って先頭を選ぶことはしない）。親の Locator や `root_object_name` が複数に
当たったときも同じ。

- 隠れた部品は数えない。見えているものが 1 つなら、ほかに隠れたものがあってもそれに決まる
- 見えているものが無く、隠れたものが 1 つなら、それに決まる（操作は、見えるまで待つ）。
  2 つ以上なら、「見えない」「0 個」の確かめは通り、操作は `selector_ambiguous`
- `index` は、**隠れた部品も含めて**数えた番号

**良くないパターン** (selector_ambiguous):

```python
# 同じ画面に QPushButton が複数ある → ambiguous
qgis.locator({"class": "QPushButton"}).click()
```

**良いパターン**:

```python
# 推奨: object_name で一意化
qgis.locator({"object_name": "ok_btn"}).click()

# 次善: scope で絞る
qgis.locator({"class": "QPushButton", "scope": "modal", "text": "OK"}).click()

# どうしても N 番目を取りたい場合: 明示的に index
qgis.locator({"class": "QPushButton", "index": 0}).click()
```

エラー時の diagnostics には match_count + 上位 10 件の候補（class /
object_name / text）が含まれる。例外のメッセージには上位 3 件が出て、10 件は
例外の `last_check` から読める。

### `qgis_inspect_widget`（部品の状態と値を読む）

Locator の auto-wait、`expect()`、値の読み取りは、内部でこの RPC を呼んでいる。selector が
どの部品に当たり、今どういう状態かを 1 回だけ確かめたいときに、直接呼べる：

```python
state = qgis.inspect_widget({"object_name": "ok_btn"})
# {"status": "found", "count": 1, "visible": True, "enabled": False, "not_covered": True,
#  "editable": True, "actionable": False, "text": "OK", "value": "OK", ...}
```

| `status` | 意味 |
|---|---|
| `found` | 1 つに決まった。`visible` / `enabled` / `not_covered` / `editable` / `actionable` と、部品にあれば `value` / `text` / `checked` / `row_count` / `visible_row_count` / `more_rows` |
| `not_found` | どこにも無い（`diagnostics.reason` に理由） |
| `ambiguous` | 複数に当たった。親や窓の指定が複数に当たったときも（`diagnostics.candidates` に候補） |
| `elsewhere` | 前に出ている窓には無いが、ほかの見えている窓にある（`diagnostics.elsewhere` に窓） |

`count` は、当たった見えている部品の数。`operation="fill"` などを付けると、`actionable` は
その操作の条件で決まる（省くと `click`）。`snapshot=True` で、部品の写し（`qgis_snapshot_ui` の
1 つ分）も返る。MCP では同じ名前のツールで読める。

### `qgis_click_widget` / 値の操作（`qgis_fill` / `qgis_select` / `qgis_check` / `qgis_uncheck` / `qgis_set_value`）/ `qgis_close_widget` のエラーコード

Worker は失敗時に、どのコマンドでも同じ形で返す:

```json
{"success": false, "error": "layer_not_found", "message": "No layer is named 'roads'", "details": {}}
```

`error` は理由のコード（一覧は `qgis_puppeteer.errors.ERRORS`）、`message` は説明の文、`details` は
その場の情報（対象の部品の要約 `widget`、選べる候補、入れたあとの値など）。pytest の
`E2EAutomationClient.click_widget()` / 値の操作（`fill()` / `select()` / `check()` / `uncheck()` / `set_value()`）/ `close_widget()` と
Locator の操作は、これを **`WidgetOperationError`** にする（`error` / `message` / `details` と、
`widget` に対象の要約、`result` に戻り値全体）。MCP の `qgis_click_widget` / 値の操作 /
`qgis_close_widget` は tool error にする。戻り値を見なくても、押せていない・入っていない・
閉じていないことに気付ける。

ほかのコマンドの失敗（レイヤが無い、画像を保存できない、など）も
同じ扱いで、pytest の同名のメソッドは **`QgisCommandError`**（`WidgetOperationError` の親。
`command` / `error` / `message` / `details` / `result` を持つ）、MCP は tool error にする。例外にせず戻り値の dict を
見たいときは `qgis.call("qgis_get_layer_info", {"layer_name": "roads"})` を使う。MCP で
`qgis_execute_python` が許可を待っている（`requires_confirmation`）ときは、失敗にしない。

「発生 RPC」の set は値の操作（`fill` / `select` / `check` / `uncheck` / `set_value`）。
「Locator での扱い」の「待つ」は、操作の前に待つうえ、Worker が操作の直前に断っても
timeout まで試し直す（待てば直る理由、`qgis_puppeteer.errors.RETRYABLE_ERRORS`）。
それ以外はすぐ `WidgetOperationError` になる。

| `error` コード | 発生 RPC | 意味 | Locator での扱い |
|---|---|---|---|
| `widget_not_found` | すべて | scope 内に該当 widget が無い | 現れるのを待って poll を継続、timeout で `WidgetNotActionableError` |
| `selector_ambiguous` | すべて | 見えている部品が複数当たった + `index` 未指定（strict mode） | 操作は待たずに `SelectorAmbiguousError`（`expect` は期限まで待つ） |
| `invalid_selector` | すべて | selector の書き間違い（`message` にどこか） | Locator を作るときに `InvalidSelectorError` |
| `widget_not_visible` | `set_value` 以外 | 見えていない（別のタブ・隠れたパネルや窓）。人には触れない | 待つ |
| `widget_covered` | `set_value` 以外 | モーダルの窓が開いていて、その裏にある（`covered_by` に窓） | 待つ |
| `widget_disabled` | すべて | `widget.isEnabled() == False` | 待つ |
| `widget_readonly` | set のみ | `isReadOnly() == True` の欄。Qt の setter は読み取り専用の欄にも値を入れるが、人は打てないので断る | 待つ |
| `item_disabled` / `item_hidden` | set のみ | 選ぶ項目・タブが無効（`set_value` も断る） / 隠れている（`set_value` は隠れた項目・タブを選べる） | 待つ |
| `wrong_method` | `fill` / `select` / `check` / `uncheck` | 操作と部品が合わない（`fill` をチェックボックスに、など。`hint` に合うメソッド） | `WidgetOperationError` |
| `no_user_path` | `fill` / `select` / `check` / `uncheck` | 人の道が無い部品・値（`QgsCheckableComboBox`、リンク表示の `QgsFileWidget`、表示の書式で表せない日付）。前提を作るなら `set_value` | `WidgetOperationError` |
| `user_path_failed` | `fill` / `select` / `check` / `uncheck` | 人の道のあとの状態が合わない（一覧が開かない、Return で項目が変わらない など、下位クラスが Qt の元のクラスと違う動きをする）。setter に黙って切り替えない | `WidgetOperationError` |
| `input_not_acceptable` | `fill` / `blur` | 欄を離れるとき、validator が「途中」と見る文字が入っている（確定の合図が出ない） | `WidgetOperationError` |
| `widget_not_clickable` | click のみ | `QWidget` でも `QAction` でもない、または `QAction` に `kind` が `"left"` 以外 | `WidgetOperationError` |
| `invalid_argument` | すべて | 知らない引数がある、要る引数が無い、または引数の値が使えない（click の `kind` が `"left"` / `"double"` / `"right"` のどれでもない、など） | `WidgetOperationError` |
| `widget_not_closable` | close のみ | 窓の中の widget でない、QGIS のメインウィンドウ（閉じると QGIS が終わる）、または × の無いパネル（`DockWidgetClosable` が off） | `WidgetOperationError` |
| `combo_item_not_found` | set のみ | `QComboBox` に該当テキストが無い（`available` に候補） | `WidgetOperationError` |
| `tab_not_found` | set のみ | `QTabWidget` に該当タブが無い | `WidgetOperationError` |
| `item_ambiguous` | set のみ | `QComboBox` / `QTabWidget` に同じ文字の項目が 2 つ以上ある（`candidates` に番号と文字）。番号で指す | `WidgetOperationError` |
| `list_item_not_found` | set のみ | `QListWidget` に該当アイテムが無い（完全一致） | `WidgetOperationError` |
| `index_out_of_range` | set / click | 番号が範囲外（`count` に数）。ComboBox / Tab / List / View と、`cell` の `{"row": N}` | `WidgetOperationError` |
| `invalid_value` | set / click | 値か `cell` の形が違う、`cell` に知らないキーがある（`expected_form` に形）。下の「値の形」 | `WidgetOperationError` |
| `value_not_applied` | set のみ | 入れたあとに読み直した値（`value_after`）が頼んだ値と違う。Qt が黙って丸めた・切り詰めた・無視した | `WidgetOperationError` |
| `unsupported_widget_type` | set / `press_key` | 値設定に未対応の widget クラス。`press_key` では `QAction` など、キーを受けない相手 | `WidgetOperationError` |
| `set_value_failed` | set のみ | setter 内部で例外（`message` フィールドに詳細） | `WidgetOperationError` |
| `row_not_found` / `row_ambiguous` | set / click | 表・ツリーのセルの文字に当たる行が無い / 複数ある（`rows` に番号）。`column` で絞るか `row` で指す | `WidgetOperationError` |
| `row_hidden` | set / click | `setRowHidden` で隠した行を `row` で指した（`set_value` も断る） | 待つ |
| `row_collapsed` | set / click | 子の行の上の段が畳まれていて、ツリーが段を開けない（`itemsExpandable` が False） | `WidgetOperationError` |
| `column_not_found` | set / click | `column` の見出しの名前か番号が無い（`available` に見出し） | `WidgetOperationError` |
| `column_ambiguous` | set / click | `column` の見出しの名前に当たる列が複数ある。列の番号で指す | `WidgetOperationError` |
| `no_model` | set / click | View に model が未設定 | `WidgetOperationError` |
| `cell_needs_a_view` | set / click | 表・ツリー・リストでない widget に `cell` を付けた | `WidgetOperationError` |
| `no_visible_column` | click のみ | `cell` の行に、見えている列が 1 つも無い | `WidgetOperationError` |
| `cell_disabled` | set / click | `cell` で指した項目か、選ぶ行のセルが無効（押しても Qt が黙って無視する） | 待つ |
| `cell_not_checkable` | set のみ | `cell` のセルに、人が押せるチェックの欄が無い（`ItemIsUserCheckable` が無いか、チェックの値が無い。`check_state` に今の値）。チェックのある列を `column` で指す | `WidgetOperationError` |
| `column_hidden` | set のみ | `cell` でチェックを付け外す列が隠れている | `WidgetOperationError` |
| `click_missed` | click / set | 送る位置が指したセルやチェックの印に当たらない（セルが画面に出ない、別の行に当たる） | `WidgetOperationError` |
| `menu_not_opened` | click のみ | メニューを持つ `QAction` のメニューが開かなかった（親のメニューが閉じている、メニューバーに入りきらない、項目が無い。`hint` に次にすること） | `WidgetOperationError` |
| `no_item_at_point` | click のみ | メニューバー・メニュー・タブの並びの部品を押したが、中心に項目が無い。項目（`QAction`）を指すか、タブは `select` で選ぶ | `WidgetOperationError` |
| `point_covered` | click / set | マウスのイベントで押す（`kind` が `"left"` 以外か `cell` 付き、`click()` を持たない部品、タブ・行・行のチェックの `select` / `check`）位置が、別の widget に覆われている（`covered_by` に覆っている widget） | 待つ |

`wait=False` で積んだ click の、送る時点の失敗（`click_missed` / `point_covered` /
`row_gone` / `menu_not_opened` / `no_item_at_point`）は、戻り値ではなく
`qgis_get_recent_exceptions` に残る。

マウスのイベントで押すとき、送る先は人が押したときと同じく、その点にある一番内側の部品になる
（入れ物の中心にボタンがあれば、そのボタン）。中の部品に送ったら `pressed_widget` に要約が入る。
チェックの付く `QGroupBox` は、中心でなくチェックの印を押す。どの部品もイベントを受け取らな
ければ `accepted: false` と `hint` が付く。受け取ったうえで `ignore()` する自作の部品でも
こうなるので、失敗にはしない。

メニューを持つ `QAction` の click は、メニューバーならその項目を押してメニューを開く
（`menu_opened: true`）。続けて `scope="popup"` で項目を選ぶ。下位メニューは、親のメニューを
開いてから指す。ツールバーのボタンは人が押したときと同じ動きをし、押すだけでメニューが出る
ボタン（`InstantPopup`）では、メニューが閉じるまで返らないので `wait=False` にする。

`QScrollArea` の中で画面の外にある部品は、操作の前に見える所まで出す（`set_value` は出さない）。

### 値の形と、入ったあとの確かめ（`qgis_fill` / `qgis_select` / `qgis_check` / `qgis_uncheck` / `qgis_set_value`）

| widget | 渡す値 |
|---|---|
| `QLineEdit` / `QTextEdit` / `QPlainTextEdit` | 文字 |
| `QComboBox` / `QTabWidget` / `QListWidget` | 項目の文字（完全一致）か番号。同じ文字の項目が 2 つ以上あれば断るので、番号で指す |
| `QTableWidget` / `QTableView` / `QTreeWidget` / `QTreeView` / `QListView` | 行の番号、または `{"row": N}` / `{"text": セルの文字, "column": 見出しの名前か番号}` / `{"path": [段, ...]}`（下の「表の行」） |
| `QCheckBox` / `QRadioButton` / チェックの付く `QGroupBox` | `true` / `false`、または文字の `"true"` / `"false"` |
| `QSpinBox` | 整数（`3.7` は断る。黙って切り捨てるため） |
| `QDoubleSpinBox` | 数 |
| `QDateEdit` / `QgsDateEdit` | `"yyyy-MM-dd"` |
| `QTimeEdit` / `QgsTimeEdit` | `"HH:mm:ss"` |
| `QDateTimeEdit` / `QgsDateTimeEdit` | `"yyyy-MM-ddTHH:mm:ss"`。QGIS の部品の空の値（NULL）は `null` で返る |
| `QgsFileWidget`（QGIS のファイル・フォルダ選択） | パスの文字（1 つ）。`setFilePath()` で入れ、`filePath()` で読み直す。まだ無い場所も入れる。区切り（`\` と `/`）や末尾の区切りの違いは失敗にしない |

- 入れたあとの値を `value_after` に返す（`prior_value` と同じ形）。番号で選んだコンボは、
  文字ではなく今の番号で比べる（違えば `index_after` に今の番号）
- 頼んだ値と違えば `value_not_applied`（範囲外の数・日付が丸められた、`maxLength`
  で切り詰められた、グループの中で排他のラジオボタンが外れなかった、など）。
  `verify=False`（Locator の `fill` / `select` / `check` / `uncheck` も受ける）で
  比べない
- QGIS やホストの部品（Qt のクラスの派生）も同じように比べる。値を自分で直す欄
  （表示用に日付を整形する欄など）は `value_not_applied` になるので、頼む値を
  整形後のものにするか、その欄だけ `verify=False` を付ける。どの部品が値を直すかの
  一覧は持たない（部品の増減や版ごとの違いに追われるため）。ホストの部品の知識は
  利用側の conftest に置く
- `set_value` の `QLineEdit.setText` は validator を通さない。validator がある欄は、
  入った文字が受け付けられる形か（`acceptable_input`）を添える。`fill` は人と同じく
  `insert` で打つので validator が効く（受け付けない文字は入らず、`value_not_applied`）

#### 表の行（`QTableWidget` / `QTableView` / ツリー / リスト）

- 行は番号か、`{"text": セルの文字, "column": 見出しの名前か番号}` で指す
  （`column` を省くと全列から探す）。文字は**画面に出ている文字**との完全一致（空の
  セルは `""`、真偽値は `true` / `false`、数や日付は表示の形でも当たる）。複数の行に
  当たれば `row_ambiguous`（当たった行の番号付き）なので、`column` で絞るか番号で
  指す。同じ名前の見出しが複数あれば `column_ambiguous`（列の番号で指す）。
  `{"row": ..., "text": ...}` のように両方は書けない
- 列を指さずに番号で指すと、表・ツリーは画面の並びで最初に見えている列、リストは
  表示している列（`setModelColumn`）を使う
- `select` は人と同じく、行のセルの位置にマウスを押す（`click(cell=...)` と同じ道。
  畳まれた段は開く）。`currentChanged` / `selectionChanged` / `clicked` が人が押したとき
  と同じく出るので、行の選択で動くホストの処理（選んだ行の地物に地図を移す、など）が
  進む。押したあと、その行が選ばれていることを確かめる。複数選択の表で、もう選ばれて
  いる行は押さない（押すと外れるため）
- `set_value` は選択モデルに行全体を入れる（`QTableView.selectRow()` 相当。
  `selectionBehavior` に関わらず）。`clicked` は出ない
- 行の番号は**今、画面に並んでいる順**（並べ替えた `QTableWidget` なら並べ替え後の
  行。`QTableView` に代理のモデルがあれば代理のモデルの行）
- `setRowHidden` で隠した行は、文字の候補から外す。番号で指せば `row_hidden`
- `row` / `text` はツリーの一番上の段だけ。**子の行は `path`** で、上の段から順に
  指す:

  ```python
  layers = qgis.locator({"object_name": "theLayerTreeView"}) # QGIS のレイヤパネル
  tree = qgis.locator({"object_name": "buildingTree"})       # ホストの窓のツリー
  layers.select({"path": ["道路", "国道"]})                  # グループの中のレイヤ
  tree.dblclick(cell={"path": ["建物", 1, "滅失済"]})         # 文字と番号を混ぜてよい
  tree.select({"path": ["道路", "国道"], "column": "名前"})   # どの段もその列で探す
  ```

  - 各段の文字の一致は `text` と同じ。見つからない・曖昧・隠れているときは、どの段か
    （`depth`、0 から）とそこまでの `path` が付く
  - 畳まれた段は、人と同じく押す・選ぶ直前に開き、開いた段を `expanded`（上の段からの
    行の番号の list）に返す。行が見つからなければ何も開かない。段を開けないツリー
    （`itemsExpandable` が False）では `row_collapsed`
  - 子を遅れて読むモデル（`canFetchMore`）は、探す前に読ませる。非同期に読むもの
    （`QFileSystemModel` など）はまだ無いことがあり、その `row_not_found` には
    待って試し直すよう `hint` が付く
  - 結果の `cell` には、上の段からの行の番号 `path` も付く
- 読み直し（`value_after`）は選ばれた行の番号（ツリーの子の行なら、上の段からの番号の
  list。例 `[1, 0]`）
- パスワード欄は `prior_value` / `value_after` / `expected` を伏せる（`masked`）
- `wait=False` のときは、入れる前に分かる失敗（読み取り専用・範囲外・候補に無い・
  形の違う値）だけを返す。入れたあとの失敗は `qgis_get_recent_exceptions` に残る

#### 行のチェックを付け外す（`check(cell=...)`）

表・ツリー・リストの行のチェック（`QTreeWidgetItem.setCheckState` のチェック、QGIS の
レイヤツリーのレイヤや凡例の分類の表示）は、`check()` / `uncheck()` に `cell` を渡して
付け外す（MCP は `qgis_check` / `qgis_uncheck` に `cell`）。`cell` の
形は `click(cell=...)` と同じ:

```python
conditions = qgis.locator({"object_name": "conditionTree"})
conditions.check(cell={"path": ["道路", "国道", "一般国道"]})   # 畳まれた段は開く
expect(conditions).to_be_checked(cell={"path": ["道路", "国道", "一般国道"]})

layers = qgis.locator({"object_name": "theLayerTreeView"})      # QGIS のレイヤパネル
layers.uncheck(cell={"path": ["道路", "国道"]})                 # レイヤ「道路」の凡例の分類「国道」
layers.check(cell={"path": ["交通", "鉄道", "JR"]})             # グループの中のレイヤの分類
expect(layers).not_.to_be_checked(cell={"path": ["道路", "国道"]})
```

- レイヤツリーの `path` は上の段から順に書く。グループの中のレイヤの分類は、グループの
  名前から（`["グループ", "レイヤ", "分類のラベル"]`）。パネルの `object_name` は
  `theLayerTreeView`（`iface.layerTreeView()`）
- 人がそのチェックを押せるときだけ付け外す：項目が有効で、チェックの欄が出ていて
  （`ItemIsUserCheckable` があり、チェックの値がある）、列が見えている。押せなければ
  `cell_disabled` / `cell_not_checkable` / `column_hidden`。凡例の付け外しを許さない
  レイヤツリー（`AllowLegendChangeState` の無いモデル）の分類も `cell_not_checkable`
- `check` / `uncheck` は人と同じく、チェックの印の位置にマウスを押す（delegate が
  モデルの `setData(..., CheckStateRole)` を呼ぶ）。`itemChanged` / `dataChanged` /
  `clicked` も、凡例の分類の表示の切り替えも人が押したときと同じく起きる。印の位置が
  ほかの widget に覆われていれば `point_covered`
- `set_value(True, cell=...)` はモデルの `setData` を直接呼ぶ（`itemChanged` /
  `dataChanged` は出るが、`clicked` は出ず、行も選ばない）
- 値は `"checked"` / `"unchecked"` / `"partial"` の文字で返る（`prior_value` /
  `value_after`）。入れたあとに読み直し、頼んだ状態でなければ `value_not_applied`
  （`verify=False` で比べない）。押しても状態が変わらなければ `value_not_applied`、
  `set_value` でモデルが `setData` を断れば `set_value_failed`
- 子が全部付いていない auto tristate の親は `"partial"`。親を付けると子も付くかは
  モデルの決まりどおり
- `expect(...).to_be_checked(cell=...)` は `"checked"` で満たし、`not_` は
  `"unchecked"` / `"partial"` で満たす。行が見つからない間と、チェックの無いセルは
  どちらの形も満たさない（`cell` の書き間違いですぐ通らないように）

**重要**: `qgis_click_widget` を直接呼ぶとき disabled な widget は **即座に
`widget_disabled` で返り、`click()` は呼ばれない**。リトライしないので、
非同期で enabled に変わるのを待ちたい場合は Locator (`click()`) を使う。

### scope の挙動

- **`modal`**（既定）: `activeModalWidget()` 配下を検索。なければ
  `activeWindow()` にフォールバック（曖昧指定に寛容）
- **`active_window`**: `activeWindow()` 配下のみ
- **`popup`**: 開いているポップアップ（`activePopupWidget()`。`QMenu.exec()` の
  メニューなど）。メニューはモーダルではないので `modal` では届かない。項目は
  `{"class": "QAction", "text": ...}` で指す（下の「ポップアップのメニュー」）
- **`any`**: 全 top-level widget。重い & strict mode と相性悪いので注意
- **`modal_stack[N]`**: 開いているモーダルを外側から並べた N 番目の配下
  （`modal_stack[0]` が一番外、`modal_stack[-1]` が最前面）。モーダルの上に別の
  モーダルが開いているとき（ファイルのダイアログの上に警告が出たなど）、`modal` では
  最前面にしか届かないので、外側のモーダルの中を探すのに使う。並びは親子の深さで
  決めるので、親子でないモーダルが同時に開いていると順は決まらない。モーダルが無い・
  N が範囲外なら `widget_not_found`（`diagnostics.reason` が `no_modals_in_stack` /
  `modal_stack_index_out_of_range`）
  - 外側のモーダルの widget は、最前面のモーダルに覆われているとみなす
    （`not_covered` が False）。Locator の操作（`click()` など）は actionable に
    ならず時間切れになる。`exists()` / `is_visible()` / `count()` / `read_rows()` と、
    `qgis_click_widget` / `qgis_fill` などを直接呼ぶのは使える

### selector チートシート

```python
# OK ボタン（一意な object_name）
{"object_name": "ok_btn"}

# QToolBar 上の特定 QAction（main window scope）
{"class": "QAction", "text": "保存", "root_object_name": "QgisApp"}

# モーダル内の input（label 経由）
{"label": "Username", "scope": "modal"}

# Placeholder で input 特定
{"placeholder": "user@example.com"}

# 複数同名がある状況で 2 番目を選ぶ
{"object_name": "row_btn", "index": 1}

# 開いている右クリックメニューの項目
{"scope": "popup", "class": "QAction", "text": "削除"}
```

### ポップアップのメニュー（`QMenu.exec()`）

右クリックのメニューやツールボタンのメニューを `QMenu.exec()` で出すと、選ばれるか
閉じられるまで呼び出しが返らない。メニューはモーダルではないので、`scope="popup"`
で扱う。

- `qgis_snapshot_ui` の `active_popup` に、開いているポップアップが出る。メニュー
  なら `menu_items` に項目（`text` / `enabled` / `checkable` / `checked` /
  `separator` / `submenu`）が並ぶ
- 項目を click すると、人が選んだのと同じ形で選ばれ、`exec()` がその項目を返す
  （`QAction.trigger()` では返らないので、選んだ項目で分岐する処理が進まない）。
  下位メニューを持つ項目なら、それが開く
- 項目の文言は、`&` と末尾の `(&N)` を除いても当てる（`"削除"` で「削除(&D)」に
  当たる）
- メニューを開く操作そのものが `exec()` で止まるので、開くほうは `wait=False` で
  行う。右クリックの操作は無いので、右クリックのメニューは `qgis_execute_python`
  のコードの中で `QTimer.singleShot(0, ...)` と積んで `QContextMenuEvent` を送る

```python
# メニュー付きのツールボタンを押してメニューを開き、項目を選ぶ
qgis.locator({"object_name": "exportButton"}).click(wait=False)
qgis.wait_for_popup()  # 出るまで待つ（題名で絞るなら wait_for_popup("レイヤ")）
qgis.locator({"scope": "popup", "class": "QAction", "text": "削除"}).click()
```

`wait_for_popup(title_contains=None)` はポップアップが出るまで待ち、`active_popup`
（メニューなら `menu_items` 付き）を返す。`wait_for_popup_closed()` は閉じるまで待つ。
どちらも `wait_for_modal` / `wait_for_modal_closed` と同じ形。メニューの
`title` は `QMenu.title()`（dialog handler の predicate の `title` と同じ）。
`scope="popup"` の Locator の操作は auto-wait があるので、項目を押すだけなら
`wait_for_popup` は無くても通る。出たことを確かめたいとき、項目の一覧を見て分岐する
ときに使う。MCP では `qgis_wait_for(until="popup", title_contains=...)` /
`qgis_wait_for(until="popup_closed")` で、結果の `observed.popup` に `menu_items` が入る。

### 窓（ダイアログ）を待つ

窓を待つ専用の道具は持たず、今ある道具で書く。MCP では `qgis_wait_for` で書く:

| したいこと | pytest | MCP |
|---|---|---|
| 開いている窓の一覧 | `qgis.snapshot_ui()` の `visible_dialogs`（モードレスのダイアログ）・`other_windows`（ダイアログでない窓）・`active_modal` | `qgis_snapshot_ui` の同じ項目 |
| 題名で、モーダルが開くのを待つ | `qgis.wait_for_modal("保存")`（部分一致。題名を問わないなら `""`） | `qgis_wait_for(until="modal", title_contains="保存")` |
| 題名で、モードレスの窓が開くのを待つ | `qgis.wait_for_widget({"title": "道路 - 地物属性", "scope": "any"})`（題名は完全一致） | `qgis_wait_for(until="visible", selector={"title": "道路 - 地物属性", "scope": "any"})` |
| モーダルが閉じるのを待つ | `qgis.wait_for_modal_closed()` | `qgis_wait_for(until="modal_closed")` |
| ある窓が閉じるのを待つ | `qgis.wait_for_widget({"title": ...}, visible=False)` | `qgis_wait_for(until="hidden", selector={"title": ..., "scope": "any"})` |

決まった項目を毎回選ぶなら、dialog handler でも答えられる（「Dialog handler」の
「ポップアップに答える」）。

---

## Locator API

`pytest-qgis-puppeteer` が提供する Playwright 風の Locator。
`qgis.locator(selector)` で生成。state を持たないので使い回し OK。

### 操作系メソッド（auto-wait 内蔵）

操作は 3 つの段に分かれる（ADR-0007）。

- **人の操作**：人と同じ道で操作する。アプリは人が操作したときと同じに反応する
  （`textEdited` / `activated` / `clicked`、欄を離れたときの `editingFinished` など）。
  試したい振る舞いと、AI が人の代わりに操作するときはこれ
- **生の入力**：特別なキーやマウスの扱いを試すときに、Qt の入力イベントをそのまま送る
- **前提作り**：テストの前提の値をプログラムから入れる。人の操作の合図は出ず、アプリは
  人が操作したときのようには反応しない

| 段 | メソッド | 用途 | 待つ条件 |
|---|---|---|---|
| 人の操作 | `click()` | クリック（コンボは一覧を開く。`click()` を持たない部品は中心にマウス） | 見える・覆われていない・有効 |
| 人の操作 | `fill(value, commit=True)` | 入力欄に打ち、欄を離れる（下の「入力欄に打つ」） | 見える・覆われていない・有効・読み取り専用でない |
| 人の操作 | `select(value)` | ComboBox / Tab / List / 表・ツリーの行を選ぶ | 同上 |
| 人の操作 | `check()` / `uncheck()` | CheckBox / RadioButton を付ける / 外す。`cell=` で表・ツリーの行のチェック | 同上 |
| 人の操作 | `blur()` | 欄を離れる（`fill(commit=False)` のあと） | 在るだけ |
| 人の操作 | `close()` | その widget の窓を、× を押したときと同じく閉じる | 見える・覆われていない・有効 |
| 生の入力 | `click(kind=..., cell=...)` / `dblclick()` | 右クリック・ダブルクリック・表の行のセル | 見える・覆われていない・有効 |
| 生の入力 | `press(key)` / `press_sequentially(text)` | この部品を押してからキーを送る（下の「キーを押す」） | 見える・覆われていない・有効 |
| 前提作り | `set_value(value)` | プログラムから値を入れる（人が入れられない値、見えていないタブの欄など） | 有効・読み取り専用でない（見えるかは待たない） |
| 読み取り | `read_rows()` | 表・ツリー・リストの行を上限なしに読む（下の「表の行を全部読む」） | 見える |

待つ条件は、Worker が操作の直前に確かめる条件と同じ（Worker も満たさなければ断る）。
`read_rows()` と `blur()` 以外は `wait=False` を受ける。押すと確認を `exec()` で出す操作を、
待たずに QGIS 側へ積んですぐ返す（[Dialog handler](#dialog-handler) の「確認を出す操作は
`wait=False` と組み合わせる」）。

MCP のツールは Locator のメソッドと 1 対 1（記録した MCP の操作を pytest に書き起こすとき、
名前をそのまま置き換えればよい）:

| Locator | MCP |
|---|---|
| `click()` / `dblclick()` | `qgis_click_widget`（`kind` / `cell`） |
| `fill()` / `select()` / `check()` / `uncheck()` / `blur()` | `qgis_fill` / `qgis_select` / `qgis_check` / `qgis_uncheck` / `qgis_blur` |
| `press(key)` / `press_sequentially(text)` | `qgis_press_key`（`target` に selector、`key` / `text`） |
| `set_value()` | `qgis_set_value` |
| `close()` | `qgis_close_widget` |
| `read_rows()` | `qgis_read_rows` |

#### 入力欄に打つ（`fill` / `commit` / `blur`）

```python
name = qgis.locator({"object_name": "nameEdit"})
name.fill("大通り")                       # 打って、欄を離れる（editingFinished が出る）
name.fill("大", commit=False)             # 欄に残る（補完の一覧を見る）
expect(qgis.locator({"scope": "popup", "text": "大通り"})).to_be_visible()
name.press("Enter")                       # Enter で確定する
```

- `fill` は人と同じく、窓をアクティブにして欄を押し、全体を選んで打ち（`insert`）、
  **欄を離れる**：補完の一覧を閉じてから `clearFocus()`。`textEdited` も、欄を離れた
  ときの `editingFinished` も出る。`keyboardTracking` が off のスピンボックスにも値が入る
- 欄を離れるとき、validator が「途中」と見る文字（入力マスクが埋まっていない など）
  なら `input_not_acceptable`（確定の合図が出ていないため）
- スピンボックスは `textFromValue(value)`、日付・時刻は欄の表示の書式の文字で打つ。
  表示の書式で表せない日付は `no_user_path`（前提を作るなら `set_value`）
- `commit=False` は「入らない」ではなく、**欄に残る**。補完の候補を見る、`press("Enter")`
  で確定する、などに使う。読み直すのは欄の文字（スピンボックス・日付は中の欄の文字）
- 欄に残ったあと離れるには `blur()`（MCP は `qgis_blur`）。補完の一覧を閉じて
  `clearFocus()` し、途中の文字なら `input_not_acceptable`。フォーカスがその部品の中に
  無ければ何もしない
- 確定に Return は使わない（`QLineEdit` は Return を親へ流すので、ダイアログの既定の
  ボタンが押される）。Return で確定したいなら `press("Enter")` と書く
- インラインの補完（打つと続きが補われる）は `insert` では補われない。1 文字ずつ
  キーで打つ `press_sequentially(text)` なら補われる
- 入れたあとはフォーカスのある部品が無くなる。`press_key(target="focus")`（MCP の
  `qgis_press_key`）は、フォーカスのある部品が無いと `no_focus_widget` で断る（キャンバス
  へは送らない）。欄に打つなら `Locator.press` か `target` に selector を渡す

#### キーを押す（`press` / `press_sequentially`）

- `press(key, modifiers=None)` は 1 つのキーを押して離す。`key` は Qt のキーの名前
  （`"Enter"` / `"Escape"` / `"Tab"` / `"F2"` など）か 1 文字、`modifiers` は
  `["ctrl", "shift"]` など。`press_sequentially(text)` は 1 文字ずつ押す
- 人と同じく、まずこの部品を押して窓をアクティブにし、フォーカスを移してから、
  フォーカスのある部品（この部品の中）にキーを送る。押したあともフォーカスは残る
- 自分ではフォーカスを受けない複合部品（`QgsFileWidget` など）を指すと、中の入力欄に送る。
  入力欄が 2 つ以上あれば、どれか分からないので `no_focus_widget` で断る（`candidates` に候補）
- `press_sequentially` の途中で打てなくなったら（打った文字がモーダルを開いた など）、時間が
  残っていても打ち直さず、すぐ失敗にする（打ち直すと文字が重なる）。打ち終えた数は
  `WidgetOperationError` の `error.details["keys_sent"]`
- 地図のキャンバスへのキーは `qgis.canvas()` の `press_key` / `type_text`
  （[キャンバスの操作](#map-canvas-input)）

#### 表のセルを編集する

QGIS の属性テーブルのように、セルをダブルクリックして編集する表は、`dblclick(cell=...)`
でエディタを開き、エディタ（`QLineEdit` など）に `fill` する。欄を離れるとエディタが
確定する:

```python
table = qgis.locator({"object_name": "attributeTable"})
table.dblclick(cell={"text": "大通り", "column": "名前"})
table.locator({"class": "QLineEdit"}).fill("大通り東")  # 離れると確定する
```

#### 窓とフォーカス（`active_window`）

人の道は、人が窓を押してから操作するのと同じく、Qt の中で対象の窓をアクティブにし、
フォーカスを移す。

- `fill`（`commit=True`）/ `select` / `check` / `uncheck` / `blur` は、操作のあとで前の
  アクティブな窓とフォーカスへ戻す（人が QGIS で打っている横で AI が操作しても、人の
  打鍵の行き先を崩さないため）。操作の間にモーダルやポップアップが開いたら戻さない
- `click` / `dblclick` / `press` / `press_sequentially` / `fill(commit=False)` は戻さない。
  人がクリックしたあとと同じく、操作した窓と部品にフォーカスが残る
- このため、selector の `scope="active_window"` と snapshot の `active_window` は、最後に
  `click` / `press` などで操作した窓を指す（`fill` / `select` などでは変わらない）
- 結果の `active_window`（`click` / `press`）、`activated_window` / `window_restored`
  （`fill` など）に、アクティブにした窓と戻したかどうかが入る
- QGIS が前に出ていれば、OS の前面の窓も操作した窓へ移る（人が押したのと同じ）。
  前に出ていなければ OS の前面は変わらない
- 人が QGIS で打っている最中に操作すると、人の打ちかけの欄が確定する（`editingFinished`）。
  `click` / `press` などのあとは、人の打鍵が操作した部品へ入ることがある

#### 窓を閉じる（`close()`）

```python
qgis.locator({"scope": "any", "class": "QDialog", "title": "属性"}).close()
qgis.locator({"scope": "any", "title": "編集"}).close(wait=False)  # 閉じるときに確認を出す窓
```

- selector が窓の中の widget を指していれば、その窓を閉じる
- 窓に `close()` を呼ぶので、人が × を押したときと同じく `closeEvent` が走る（`QDialog` なら
  `reject()` 相当）
- `closeEvent` で閉じるのを断った窓（未保存の確認で「キャンセル」されたときなど）は、
  戻り値が `closed: False`（失敗ではない）
- ドッキングしたパネル（`QDockWidget`）と、`QMdiArea` の中の窓（`QMdiSubWindow`）を指すと、
  それ自身を閉じる（人がその × を押したのと同じ）。中の部品を指したときは、それが入っている
  窓が対象なので、メインウィンドウになって断る
- QGIS のメインウィンドウは閉じない（`widget_not_closable`。アプリケーションが終わるため）。
  × の無いパネルも同じ
- MCP は `qgis_close_widget`

#### ダブルクリック・右クリック・セルのクリック

`click(kind=...)` の `kind` は `"left"`（既定）/ `"double"` / `"right"`。`dblclick()` は
`kind="double"` の糖衣。既定の左クリックは `click()` / `trigger()` で押し、
それ以外（と `cell` 付き）は Qt のマウスのイベントを widget（表・ツリーなら viewport）に
送る。

どちらの押し方でも、押す前に人が押したときと同じくフォーカスを移す（押した widget から
親へたどり、クリックでフォーカスを受ける最初の widget へ。ツールバーのボタンのように
フォーカスを受けない widget では動かない）。表のセルを編集している途中で「保存」を押すと、
エディタからフォーカスが外れて、編集中の値が確定してから「保存」が走る。

- `cell` は表・ツリー・リストの行（「表の行」と同じ `{"row": N}` /
  `{"text": ..., "column": ...}`）。そのセルの位置に送るので、ダブルクリックの最初の
  押しで行が選ばれ（`currentChanged`）、それから `doubleClicked` /
  `cellDoubleClicked` が出る。戻り値に `cell: {"row", "column"}` が付く
- 指したセルが**隠した列**（`setColumnHidden` か、幅を 0 にした列。ID の列を隠して
  行の目印にだけ使う表など）にあるときは、人には押せないので、同じ行の見えている最初の列（画面の並び順）
  に送る。行は `{"text": ID, "column": "ID"}` のように隠した列の文字で指してよい。
  見えている列が無ければ `no_visible_column`
- 送る前に、その位置が本当にそのセルに当たるかを確かめる（セルが viewport より広い
  ときは、見えている部分の中心に送る）。当たらなければ `click_missed`、無効な項目は
  `cell_disabled`（押しても Qt が黙って無視するため）。`wait=False` で積んだあとに
  行が消えていれば `row_gone`（`qgis_get_recent_exceptions` に残る）
- その位置が別の widget（表の上に重なった窓など）に覆われていれば、人には押せないので
  `point_covered`（`covered_by` に覆っている widget）。マウスを通す widget
  （`WA_TransparentForMouseEvents`）や、表の中の部品（セルの編集欄など）は覆っていると
  みなさない
- `kind="right"` は右ボタンの押し・離しのあと `QContextMenuEvent` も送るので、
  `customContextMenuRequested` が出る。開いたメニューは `exec()` で止まるので、
  `wait=False` で積み、`scope="popup"` で項目を選ぶ

```python
results = qgis.locator({"object_name": "resultTable"})
results.select({"text": "大通り", "column": "名前"})  # 行を選ぶ（地図が移る）
results.dblclick(cell={"text": "大通り", "column": "名前"})  # フォームを開く
results.click(kind="right", cell={"row": 0}, wait=False)  # 右クリックのメニュー
qgis.locator({"scope": "popup", "class": "QAction", "text": "削除"}).click()
```

#### actionable とは（auto-wait チェック項目）

操作実行前に以下が満たされるまで poll（既定 timeout=5s、間隔 250ms）:

- **exists**: selector が widget を引き当てる
- **visible**: `widget.isVisible()` == True
- **enabled**: `widget.isEnabled()` == True
- **not_covered**: モーダルに被われていない

値の操作（`fill` / `select` / `check` / `uncheck` / `set_value`）は、さらに
`editable=True`（`isReadOnly()` == False）を要求する。`set_value` は visible と
not_covered を要求しない。どの操作が何を待つかは上の表のとおり。

timeout を超えると `WidgetNotActionableError`。strict mode で複数マッチ
した場合は poll を続けず即座に `SelectorAmbiguousError` を上げる。

待つ時間は、操作ごとに `timeout_s=` で変える（`click(timeout_s=10.0)`）。その Locator の
既定を変えるなら `qgis.locator(selector, default_timeout_s=10.0)` にする（`locator()` で作る
子の Locator も引き継ぐ）。`expect()` は Locator の既定を引き継がない
（`expect(loc, timeout_s=10.0)` か、各マッチャの `timeout_s=`）。`read_rows()` は見えるまで
待つだけで、時間切れは `WidgetNotActionableError` ではなく Python の `TimeoutError` になる。

`qgis.locator(selector, stable=True)` にすると、actionable に加えて、widget の位置と
大きさ（親に対する `geometry`）が続けて 2 回同じになるまで待つ。開くときに動く・
大きさが変わる widget を、動いている途中で押さないため。

```python
qgis.locator({"object_name": "slidePanel"}, stable=True).click()
```

- 効くのは `read_rows()` 以外の操作。`read_rows()` は見えるまでだけ待つ
- 確かめる往復が 1 回（250ms）増えるので、既定は `False`
- `locator(...).locator(...)` でつないだ子も同じ設定を引き継ぐ
- 見るのは親に対する位置なので、窓ごと動くアニメーションは待たない

### 即時状態チェック（wait なし）

| メソッド | 戻り値 |
|---|---|
| `exists()` | bool — 当たる widget があるか（隠れていても、複数でもよい） |
| `is_visible()` | bool |
| `is_enabled()` | bool |
| `count()` | int — selector に当たる見えている widget の数 |

`count()` は待たずに 1 回だけ数え、当たらなければ 0 を返す（既定の `scope` で、前に出て
いる窓に 1 つも無ければ、ほかの見えている窓から数える）。2 件以上に当たっても
`SelectorAmbiguousError` にしない（親や窓の指定が複数に当たって、どの中を数えるか決まらない
ときは別）。数え方は `expect(...).to_have_count(n)` と同じ
（見えていない widget は数えない。`index` は無視する）。`to_have_count` は数が合うまで
待ち、`count()` は今の数を読む:

```python
forms = qgis.locator({"scope": "any", "class_inherits": "QgsAttributeDialog"})
assert forms.count() == 1  # 閉じる前に、ちょうど 1 つ開いていることを確かめる
forms.close()
expect(forms).to_have_count(0)
```

### 値取得（wait なし）

| メソッド | 戻り値 |
|---|---|
| `get_text()` | str or None — ボタン・ラベル・入力欄などの文字 |
| `get_value()` | Any — 部品の種類ごとの「今の値」 |
| `snapshot()` | dict or None — この部品と、その中の見えている部品の写し |

部品が見つからないとき、値や文字の無い部品、パスワード欄は `None`。複数に当たって 1 つに
決まらなければ `SelectorAmbiguousError`（`is_visible()` / `is_enabled()` も同じ）。隠れた部品の
値も読める。

`get_value()` が返すもの：

- 入力欄：文字。`QgsFileWidget` はパス
- QSpinBox / QDoubleSpinBox：数
- 日付・時刻の欄：日付は `yyyy-MM-dd`、時刻は `HH:mm:ss`、日時は `yyyy-MM-ddTHH:mm:ss` の文字。
  QGIS の欄の NULL は `None`。秒を表示しない欄でも、欄が持つ秒が入る
- QComboBox：選んでいる項目の文字。QTabWidget：選んでいるタブの番号
- QCheckBox / QRadioButton / チェックできるボタンと QGroupBox：付いているか
- リスト・表・ツリー：選んでいる行の番号（無ければ -1。ツリーの子の行は番号の list）
- その他：文字（ラベル、ボタンなど）

### リスト・表・ツリーの中身

`qgis_snapshot_ui` / `snapshot()` は、リスト・表・ツリーの中身も返す（モデルの表示値）。

| widget | フィールド |
|---|---|
| `QListWidget` / `QListView` | `items`（文字列の list）、`current_row`（選択が無ければ `null`） |
| `QTableWidget` / `QTableView` / `QTreeWidget` / `QTreeView` | `columns`（見出し）、`rows`（セルの 2 次元 list）、`current`（`{"row", "column"}` か `null`。ツリーの子の行なら `path` も） |
| `QTreeWidget` / `QTreeView` | `child_rows`（開いている段の子の行）、`collapsed_rows`（子があって畳まれた行） |
| どれも | `row_count`（全体の行数。ツリーは一番上の段の行数） |
| 隠した行があるとき | `hidden_rows`（`rows` の中で隠れている行の番号。`child_rows` の中も同じ）、`visible_row_count`（隠れていない行の数） |
| まだ読んでいない行があるとき | `more_rows: true`（下まで送ると続きを読む表。`row_count` は今読んである分） |

- 返すのは先頭 **100 行・50 列**まで。超えた分は返さず `"truncated": true` を付ける
  （表は `column_count` も）。属性テーブルのような大きな表で応答が膨らまないように。
  全部読むなら `read_rows()`（下）
- ツリーの `rows` は一番上の段だけ。開いている段の子の行は `child_rows` に、上の段から
  順に `{"path": [上の段からの行の番号], "rows": [...], "row_count": n}` で出す。
  子があって畳まれている行は `collapsed_rows`（`path` の list）。人に見えている行だけを
  出す。畳まれた段の子は、`{"path": [..., 0]}` で選ぶと開くので、そのあと読める
- 行の数は `rows` と `child_rows` を合わせて 100 行まで
- widget の子（`children`）と取り違えないよう、ツリーの子の行は別の名前にしている
- 見出しを隠している表・ツリー（QGIS のレイヤパネルなど）には `columns` が付かない
- 値は、文字列・数値・真偽値はそのまま、NULL は `null`、日付は ISO 形式（`"2026-10-20"`）、
  それ以外は文字列
- 中身は伏せない。パスワード欄（下）と違い、モデルの値には伏せる手がかりが無い。QGIS の
  認証の画面などで秘密を並べる表だけは、中身を出さずに `masked: true` と `row_count` を返す

#### 表の行を全部読む（`read_rows()`）

snapshot の上限（100 行）を超える表は、`Locator.read_rows()`（MCP は `qgis_read_rows`）で
読む:

```python
table = qgis.locator({"object_name": "attributeTable"})
data = table.read_rows()                         # 全部（1000 行ずつ分けて読んでつなぐ）
data["columns"], data["rows"], data["row_count"]
table.read_rows(start=2000, max_rows=100)        # 一部
table.read_rows(role="user")["rows"]             # 行に持たせた ID（Qt.ItemDataRole.UserRole）
layers = qgis.locator({"object_name": "theLayerTreeView"})  # QGIS のレイヤパネル
layers.read_rows(path=["道路"], role="check")    # ツリーの段の子の行のチェック
expect(table).to_have_row_count(2500)            # 行の数を待つ
```

- `role` は読む値：`"display"`（既定。表示の値）/ `"edit"` / `"user"` / `"check"`
  （`"checked"` / `"unchecked"` / `"partial"`、チェックの無いセルは `None`）/ `"tooltip"`、
  または Qt のロールの番号（`UserRole + 1` など名前の無いもの）
- `path` はツリーの段（上の「表の行」の `path` と同じ形）。その段の子の行を読む
- 1 つのセルだけ読むなら、`E2EAutomationClient.read_cell(selector, cell, role=...)`
  （MCP は `qgis_read_rows` に `cell`）。`cell` の形は `click(cell=...)` と同じで、
  `{"cell": {...}, "value": 値}` を返す。`start` / `max_rows` / `path` とは一緒に使わない
- リストは表示している列の 1 列で、`columns` は無い
- データとして読むので、隠した行も読む。見えるまで待つが、無効な（灰色の）表も読める
- 下まで送ると続きを読む表（`QSqlTableModel` など）は、読ませてから返す。1 回で読み切れない
  大きな表では `more_rows: true` が付く。Python では続けて読む。MCP では同じ呼び出しを
  繰り返すと先へ進む
- Worker は 1 回に 1000 行までを返す。`Locator` / `E2EAutomationClient` は分けて読んで
  つなぐ。MCP では `start` を進めて読む
- QGIS の `QgsAttributeTableView` などは、QGIS が Python に公開しているクラス名
  （`QTableView` など）で出る。`object_name` で探すとよい

### パスワード欄は文字を返さない

`echoMode` が `Normal` 以外の `QLineEdit`（`Password` / `PasswordEchoOnEdit` /
`NoEcho`）と、QGIS の `QgsPasswordLineEdit` は、入っている文字を外に出さない。
伏せ字にならない QGIS の部品でも、秘密を入れる欄は同じ扱いにする：ESRI と MapTiler の
トークン、API ヘッダと HTTP ヘッダの表、OAuth2 の API キーと追加のパラメータの表、GDAL の
認証のオプションの表、IDE 設定の GitHub のトークン、認証の設定を埋め込む接続の文字列、
3.34 の「表示」を押したパスワード。プラグインの画面で、ふつうの欄に出している秘密は
見分けられない。テストや人が入れたパスワードが、MCP の応答（エージェントの文脈）や診断バンドルに
残らないようにするため。

- `qgis_snapshot_ui` / `snapshot()`：`text` を返さず `"masked": true` を付ける。長さも出さない
- `get_text()` / `get_value()`：`None`
- click / 値の操作 / actionability の結果に入る widget の要約にも `text` は入らない
- selector の `text` は、パスワード欄の中身とは一致しない
- `read_rows()` / `read_cell()`：秘密を並べる表のセルは `null`、`masked` は `true`
- 値の操作（`qgis_fill` / `qgis_set_value` など）は入れられる。戻り値の `prior_value` / `value_after` は `null`、`masked` は `true`（`value_not_applied` で失敗しても、頼んだ値と入った値は返さない）
- 入れた値（`value`）と、打った文字（`qgis_press_key` / `press_sequentially()` の `text` と 1 文字の `key`）は、pytest の `actions.jsonl` と MCP の操作記録では `"***"` に置き換える。時間切れや切断、widget が見つからないなど、相手がパスワード欄だったか分からない失敗でも置き換える（ふつうの欄に入れた値も、そのときは記録に残らない）。Tab や改行を含む `text`、途中で止まった `text`、`wait=False` で積んだだけの文字も、パスワード欄へ入ったかもしれないので置き換える。地図に打った文字（`target="canvas"`）は残す
- 通らなかった、キーの名前でない `key`（`text` との書き間違い）、満たさなかった `qgis_wait_for` の `expected` で、欄の値が見えなかったもの、名前が秘密の引数（`password` / `api_key` など）も `"***"` にする。`code`・`path`・`selector` などは、手順を読み返せるように残す
- ほかのプラグインが足したコマンドの引数は、名前が秘密のものだけを `"***"` にする。秘密の欄を扱うコマンドは、結果（失敗なら `details`）に `"masked": true` を入れる。そうすると、`selector` などを除く全部の引数を伏せる

pytest の失敗の報告（端末、JUnit XML、診断バンドルの文字のファイル）でも、同じ値を `"***"` に
置き換える。`--showlocals` や `--tb=long` で変数を表示しても、Ctrl+C で止めても、QGIS の
例外やメッセージにその値が書かれていても同じ。

相手がパスワード欄だったか分からないままの失敗（部品が見つからない、時間切れなど）では、
引数と変数の表示と、QGIS に送った引数の形（`'value': '...'`）の所だけで置き換える。ふつうの
言葉を入れたときに、ファイルのパスや部品の名前まで読めなくならないように。

次のものは隠せない:

- テストのコードに直接書いた文字列（失敗した行のソースがそのまま表示される）。本物の
  パスワードは書かず、環境変数などから読む（`fill(os.environ["DB_PW"])`）
- テストやプラグインが自分で `print` した値、別の形に変えた値（連結、エンコードなど）

中身を確かめる必要があるテストは、`execute_python` で明示的に読む
（`_result = dlg.findChild(QLineEdit, "password").text()` など）。そのコードと
戻り値は記録に残るので、本物のパスワードには使わない。

### 例

```python
def test_login(qgis):
    # 入力
    qgis.locator({"object_name": "username"}).fill("alice")
    qgis.locator({"object_name": "password"}).fill("secret")

    # チェックボックスのトグル
    qgis.locator({"object_name": "remember_me"}).check()

    # クリック
    qgis.locator({"object_name": "login_btn"}).click()

    # 状態確認
    status = qgis.locator({"object_name": "status_label"})
    assert status.get_text() == "Logged in"
```

### Locator chain (`parent.locator(child)`)

Playwright 流の階層 selector。複雑な dialog で objectName を全部振らなくても、
親 widget 内に閉じた検索ができる。

```python
form = qgis.locator({"object_name": "login_form"})
# form 内の username input を捕まえる（main window 側の同名 widget は無視）
form.locator({"object_name": "username"}).fill("alice")
form.locator({"object_name": "password"}).fill("secret")
form.locator({"text": "Submit"}).click()
```

何段でもネスト可能:

```python
wizard = qgis.locator({"object_name": "wizard"})
step1 = wizard.locator({"object_name": "step1"})
step1.locator({"object_name": "name"}).fill("alice")
```

Locator は親から子までの selector の並びを Worker に送り、Worker 側で
「親を解決 → 子を subtree 内で検索」する。Locator 自体は
state を持たないので、同じ親から複数の子を作っても親は無傷:

```python
form = qgis.locator({"object_name": "form"})
field_a = form.locator({"object_name": "a"})  # form の中の a
field_b = form.locator({"object_name": "b"})  # form の中の b
# form 自身を click することも引き続き可能
```

### Web-first assertions（`expect`）

Playwright 流の retry 内蔵 assertion。`assert locator.is_visible()` は 1-shot で
flaky だが、`expect(locator).to_be_visible()` は内部で poll して条件を満たすまで
待つ（既定 5s × 250ms 間隔）。

```python
from pytest_qgis_puppeteer import expect

# 状態系
expect(qgis.locator({"object_name": "spinner"})).not_.to_be_visible()
expect(qgis.locator({"object_name": "submit"})).to_be_enabled()

# 値系
expect(qgis.locator({"object_name": "status"})).to_have_text("Logged in")
expect(qgis.locator({"object_name": "count"})).to_contain_text("件")
expect(qgis.locator({"object_name": "amount"})).to_have_value(123)
expect(qgis.locator({"object_name": "remember_me"})).to_be_checked()

# 個別 timeout
expect(qgis.locator({"object_name": "status"})).to_have_text("Done", timeout_s=10.0)
```

提供するマッチャ:

| メソッド | 用途 |
|---|---|
| `to_be_visible()` / `to_be_hidden()` | 表示状態 |
| `to_be_enabled()` / `to_be_disabled()` | 操作可能状態 |
| `to_have_text(s)` | `get_text()` 完全一致 |
| `to_contain_text(s)` | `get_text()` 部分一致 |
| `to_have_value(v)` | `get_value()` 一致 |
| `to_be_checked()` | チェックが付いている。`cell=` で表・ツリーの行のチェック（上の「行のチェックを付け外す」） |
| `to_have_count(n)` | selector に当たる見えている widget の数 |
| `to_have_row_count(n)` | 表・ツリー・リストの行の数（全体の数。ツリーは一番上の段の数）。隠した行も数える。見えている行だけなら `inspect_widget()` の `visible_row_count` |

`to_be_hidden()` / `not_.to_be_visible()` は、widget が無くても満たす。ほかは、否定形も含めて、
widget があることと、その値があることを要る。たとえば `not_.to_have_text("x")` や
`to_be_disabled()` は、widget が無ければ満たさず、現れるのを待つ。`not_.to_be_checked()` は、
チェックの状態が無い部品（ラベル、チェックできないボタンや枠）では満たさない。時間切れの
メッセージに、値が無い理由と、最後に見た状態（`qgis_inspect_widget` の結果）が載る。

別の窓が前に出ただけで、まだ見えている部品を「消えた」としない。前に出ている窓に無くても、
ほかの見えている窓にあれば、どの確かめも満たさず、メッセージに「ほかの窓にある」と出る
（`status` が `elsewhere`。`to_have_count` は、その窓の数で決める）。その部品を確かめるなら、
`scope` か `root_object_name` を書く。`qgis_wait_for` も同じ。

`not_` プロパティで否定形（「~でなくなるまで待つ」）。複数の見えている部品に当たっている間は、
どの確かめも満たさずに待つ（前の窓が閉じきる前に次の窓が開くと、一時的に 2 つ見えるため）。
期限まで決まらなければ `SelectorAmbiguousError`。`to_have_count` だけは複数に当たる selector で
よい（数えるのが目的なので）。

窓が出る・消える・1 つも無くなるのを待つ:

```python
props = qgis.locator({"scope": "any", "window": True, "class_inherits": "QDialog", "title_contains": "プロパティ"})
expect(props).to_be_visible()      # 出るまで
expect(props).to_be_hidden()       # 消えるまで（消えてもよい）
expect(qgis.locator({"scope": "any", "window": True, "class_inherits": "QDialog"})).to_have_count(0)  # 全部閉じるまで
```

- `scope="any"` は見えている一番上の窓をすべて探すので、モーダルでない窓も対象
- `to_have_count` は見えている widget だけを数える（閉じたがまだ消えていない窓は
  数えない）。`index` は無視する
- 待たずに今の数を読むなら `locator.count()`（[Locator API](#locator-api) の「即時状態チェック」）

---

## Dialog handler

「想定外モーダル（Bad Layers / 認証失敗 / 古いプロジェクト警告 等）」を
登録した条件で自動 dismiss する仕組み。Worker 側で 250ms 周期で
`activePopupWidget()` / `activeModalWidget()` を polling し、predicate にマッチ
すれば action を実行。
action は Qt のイベントループに積んで行う（action の中でホストのコードが
さらに確認を出しても、見回りが止まらない）。

### 提供 MCP ツール / RPC コマンド

| コマンド | 用途 |
|---|---|
| `qgis_register_dialog_handler` | 登録 |
| `qgis_unregister_dialog_handler` | 削除 |
| `qgis_list_dialog_handlers` | 一覧 |
| `qgis_clear_dialog_handlers` | 全削除（teardown 用） |

### 登録パラメータ

```json
{
  "name": "dismiss-bad-layers",
  "predicate": {"title": "利用できないレイヤを処理する"},
  "action": "accept",
  "once": false
}
```

- `name`: 識別名（既存 name は上書き）
- `predicate`: 窓に当てる条件の dict。使えるキーは `class` / `class_inherits` /
  `object_name` / `object_name_re` / `title` / `title_contains` / `window` と、
  ポップアップ用の `popup`（[ポップアップに答える](#ポップアップに答える)）。
  ほかのキー（窓の側に値が無い `text` / `label` / `role` などと、探す範囲の `scope` など）と
  書き間違いは、登録のときに `invalid_selector` で断る（pytest では `QgisCommandError`）。
  空 `{}` は全モーダルにマッチ（catch-all）
- `action`: `"accept"` / `"reject"` / `"close"` / `"button"` のいずれか
- `button` (`action="button"` のとき必須): 押すボタン。標準ボタン名（`"Ok"` /
  `"Yes"` / `"No"` / `"Cancel"` / `"Save"` / `"Discard"` など）か、ボタンの文言
- `once` (optional): 既定の `true` は、1 度答えたら外れる。何度でも答えさせるなら `false`（外し忘れると、
  関係のない確認にも答え続ける）

### `accept` は QMessageBox の「OK」ではない

`accept` / `reject` は `QDialog.accept()` / `reject()` を呼ぶだけで、
`QMessageBox` ではどのボタンが押されたか（`clickedButton()`）が決まらない。
そのため `exec()` や `QMessageBox.question()` の戻り値が `Ok` / `Yes` にならず、
「OK のときだけ進む」処理は進まない。押されたボタンで分岐する確認には
`action="button"` を使う:

```python
qgis.register_dialog_handler({"title": "削除の確認"}, button="Yes")
```

- `QMessageBox` のほか、`QDialogButtonBox` を持つダイアログでも押せる。そこに無ければ、窓の中の
  見えているボタンを文言で探す（`QWizard` / `QProgressDialog` / ボタンを並べただけの窓）。同じ
  文言のボタンが 2 つ以上あれば押さない（`dialog_button_ambiguous`）。標準ボタン名で指せるのは
  `QDialogButtonBox` のボタンだけ
- 標準ボタンの文言は QGIS の言語で変わる（日本語では「はい(&Y)」）ので、標準
  ボタンは名前（`"Yes"`）で指すのがよい。文言で指すときは `&` と末尾の `(&N)` を
  除いて比べる（`"いいえ"` で「いいえ(&N)」に当たる）
- ボタンが見つからない、無効（`widget_disabled`）、見えない（`widget_not_visible`）なら
  何もしない（確認は開いたまま）。押せるようになるまで待つことはしないので、後から有効に
  なるボタンは、Locator の `click()`（有効になるまで待つ）で押すか、有効になってから
  handler を登録する。その失敗は
  `qgis_get_recent_exceptions` に `QueuedOperationFailed` として残り、
  `qgis_fail_on_uncaught_exception`（既定 ON）でテストが落ちる。`once` の handler は
  使い切らずに残る
- 1 つの窓には、開いている間に 1 度だけ答える。答えても閉じなかった窓の上に別の確認が
  開いて閉じても、下の窓には答え直さない。handler を登録すると、開いている窓を見直す。
  閉じてから同じ窓が開き直されたら（すぐにでも）、また答える

### 確認を出す操作は `wait=False` と組み合わせる

押すと確認を `exec()` で出すボタンを普通に click すると、確認が閉じるまで
click が返らず、時間切れになる（操作は QGIS の GUI スレッドでその場で行うので、
ホストのコードが `exec()` で止まると応答を返せない）。`wait=False` を付けると、
操作を QGIS 側に積んですぐ返す（戻り値に `queued: true`）。確認には dialog
handler で答える:

```python
with qgis.dialog_handler({"title": "削除の確認"}, button="Yes"):
    qgis.locator({"object_name": "deleteButton"}).click(wait=False)
    expect(qgis.locator({"scope": "any", "title": "削除の確認"})).to_have_count(0)
```

- `wait=False` を受けるもの: `click_widget` / `fill` / `select` / `check` / `uncheck` / `set_value` / `close_widget` /
  `select_features` / `set_canvas_extent` / `canvas_mouse` / `press_key`
  （pytest のクライアント・MCP とも）と、Locator の `click` / `dblclick` / `fill` /
  `select` / `check` / `uncheck` / `set_value` / `press` / `press_sequentially` / `close`、
  `qgis.canvas()` の操作
- widget が見つからない・無効・読み取り専用などは、その場で確かめて返す。
  積んだ処理の中での失敗（候補に無い値など）は戻り値ではなく
  `qgis_get_recent_exceptions` に残る
- 値の操作の `prior_value` は積む前の値。`select_features` は
  `selected_count` を返さない（式の誤りは、積む前に断る）
- 積んでから動くまでの間に対象の widget が消えたら、触らずに失敗として残す
  （QGIS が作った widget は、消えても Python 側が気付かず、触ると QGIS が落ちる）
- 積んだ処理は、呼び出しが返ったあとで動く。結果は `get_value()` や
  `wait_for_widget` などで確かめる
- `qgis_execute_python` のコードから確認を出す処理を呼ぶときも同じで、
  コードの中で `QTimer.singleShot(0, 処理)` と積めば、確認を待たずに返る

### pytest からの利用例

pytest のクライアント（`qgis` / `qgis_client`）は、RPC を包んだ口を持つ:

| メソッド | 用途 |
|---|---|
| `register_dialog_handler(predicate, *, action="button", button=None, once=True, name=None, persist=False)` | 登録して名前を返す（`name` を省くと自動で付ける） |
| `unregister_dialog_handler(name)` | 外す。登録されていれば `True`（`once` で使い切っていれば `False`） |
| `list_dialog_handlers()` | 一覧 |
| `with dialog_handler(predicate, ...)` | `with` の間だけ登録する |

既定は「1 度だけ、`button` のボタンを押す」。QGIS 側が登録を断ったら（`button` が無い、
知らない `action` など）`QgisCommandError`。

```python
def test_delete(qgis):
    qgis.register_dialog_handler({"class": "QMessageBox", "title": "削除の確認"}, button="Yes")
    qgis.locator({"object_name": "deleteButton"}).click(wait=False)
```

テスト中に登録した handler は、`qgis` fixture の後片付け（テストの fixture の後片付けの
あと）で外すので、次のテストに持ち越さない。そのとき残っていた `once` の handler は、
来るはずの確認が来なかったということなので、`QgisUnusedDialogHandlerWarning` で知らせる
（pytest の警告の一覧に出る。`-W error::pytest_qgis_puppeteer.QgisUnusedDialogHandlerWarning`
で失敗にできる）。`with dialog_handler(...)` も、抜けるときまで使われなかった `once` の
handler は同じ警告にする。落ちたテストでは知らせない。

QGIS が応答せず外せなかった handler は、次のテストの始めにもう一度外す。それにも応答が
無ければ、あとのテストの確認に勝手に答えないように、session の QGIS を起こし直す
（`qgis_auto_fresh_after_failure` の設定に関わらず。dev モードなど起こし直せないときは、
ログで知らせる）。

テストをまたいで残す handler（session の fixture で登録するもの）は `persist=True` にする。
後片付けで外さないので、要らなくなったら自分で外す。QGIS を起こし直すと消える:

```python
@pytest.fixture(scope="session", autouse=True)
def auto_dismiss_bad_layers(qgis_client):
    name = qgis_client.register_dialog_handler(
        {"title": "利用できないレイヤを処理する"}, action="accept", once=False, persist=True
    )
    yield
    qgis_client.unregister_dialog_handler(name)
```

`qgis` fixture を使わず `qgis_client` だけを使うテストで登録したものは、後片付けで
外さない（自分で外すか、`with` を使う）。

### Claude Desktop からの利用例

ユーザー: 「Bad Layers が出るたび閉じて」
→ Claude が `qgis_register_dialog_handler` を `once=false` で呼ぶ（省くと、1 回答えて外れる）
→ 以降は出るたび自動で `accept`

### Python script からの利用例

```python
await client.call("qgis_register_dialog_handler", {
    "name": "auto-close-msgbox",
    "predicate": {"class": "QMessageBox"},
    "action": "close",  # 1 度だけ。何度も閉じるなら "once": False
})
```

### ポップアップに答える

開いているメニューなどのポップアップには、predicate に `"popup": true` を書いた
handler だけが答える（`{}` などの何にでも当たる handler が、コンボボックスの
ドロップダウン（これもポップアップ）まで閉じないように）。`title` はメニューの題名。

- `action="button"`: `button` の文言の項目を選ぶ（文言の比べ方はボタンと同じ）
- `action="close"`: メニューを閉じる（`exec()` は何も返さない）

```python
qgis.register_dialog_handler({"popup": True, "title": "レイヤ"}, button="削除")
```

### ネイティブのファイルダイアログ

Windows で `QFileDialog.getOpenFileName` などを既定のまま呼ぶと、OS のダイアログが
出る。中身は Qt の widget ではないので、ファイルを選ぶことも、ボタンを押すことも
できない。UI の一覧には、中身の無い `QFileDialog` として出る。できるのは閉じること
だけで、`qgis_close_widget`（`{"class": "QFileDialog"}`）か、dialog handler の
`action="reject"` を使う（キャンセルと同じ。Windows の QGIS 3.34.6 と 4.4.1 で確認）。
pytest を `QPUPPETEER_QT_DIALOGS=1` を付けて回すと、pytest が
起こした QGIS（launch token が付く）で、QGIS Puppeteer プラグインが
`Qt.AA_DontUseNativeDialogs` を立て、Qt のダイアログ（`QFileDialog`）になる。
人が普通に起こした QGIS は変わらない（見た目と挙動が変わるので、オプトイン）。
MCP で人が起こした QGIS を操作するときも OS のダイアログのままで、閉じることしかできない。
MCP で操作する QGIS でも、`QPUPPETEER_QT_DIALOGS=1` を立てて `python -m qgis_puppeteer.launcher` で
起こせば（launch token が付く）、Qt のダイアログになる。
パスの欄が `QgsFileWidget` なら、下のとおりダイアログを開かずに入れる。

Qt のダイアログなら、ファイル名を入れて「開く」を押せる:

```python
# ファイルを選ぶダイアログを開く操作（exec() で止まるので wait=False）
qgis.locator({"object_name": "importButton"}).click(wait=False)
qgis.locator({"object_name": "fileNameEdit"}).fill("data.gpkg")  # QFileDialog の欄
qgis.register_dialog_handler({"class": "QFileDialog"}, button="Open")  # 保存なら "Save"
```

ファイル名の欄は、そのダイアログのフォルダからの相対か、絶対パス。

QGIS のファイル・フォルダ選択の部品（`QgsFileWidget`）なら、ダイアログを開かずに
`fill(パス)` で直接入れられる。snapshot には `file_path` と `storage_mode`
（`GetFile` / `GetDirectory` / `SaveFile` / `GetMultipleFiles`）が出る。

### 注意点

- 同じモーダルを 2 回処理しない（モーダルごとに振るキーで見る。action で
  閉じないモーダルにも 2 度目は発火しない）
- handler を登録したときは、今開いているモーダルも見直す（登録より先に開いた
  確認にも効く）
- 複数 handler が match する場合は **登録順で先勝ち**
- モーダルが閉じたら状態リセット → 同じ条件のモーダルが再度開けば再度処理

---

## Signal spy / wait_for_signal

Qt signal の発火検証用 handler。`test.*` namespace に置かれており、QGIS 側で
`QPUPPETEER_ALLOW_TEST_HANDLERS=1` が立っているときだけ登録される（pytest fixture
は subprocess に自動付与）。本番ユーザー環境では露出しないので、テストコードからのみ呼ぶ。
MCP からは呼べない。pytest では下の例のように `qgis` のメソッドで呼ぶ（スクリプトからは
`client.call("test.signal_spy_start", {...})` のようにコマンド名で送る）。

### 提供 RPC コマンド

| コマンド | 用途 |
|---|---|
| `test.signal_spy_start` | spy を開始（`{spy_id, matched, diagnostics}` を返す） |
| `test.signal_spy_get_emissions` | 発火履歴を取り出す（`{count, emissions, next_index, dropped}`。`since_index` に前回の `next_index` を渡すと差分） |
| `test.signal_spy_count` | 発火回数のみ（`{count}`） |
| `test.signal_spy_stop` | spy 停止（`{ok}`） |
| `test.wait_for_signal` | local `QEventLoop` で blocking wait（`{fired, args, timed_out}`） |

### Spy で「複数回発火」を検証

```python
def test_combo_emits_currentIndexChanged(qgis):
    spy = qgis.signal_spy_start(
        {"object_name": "myCombo"}, "currentIndexChanged", max_emissions=100  # 上限（任意）
    )
    spy_id = spy["spy_id"]

    qgis.locator({"object_name": "myCombo"}).select("Option B")
    qgis.locator({"object_name": "myCombo"}).select("Option C")

    result = qgis.signal_spy_get_emissions(spy_id)
    assert result["count"] == 2
    # emissions: [{"args": [...]}, ...]（キーワード引数で発火したときは "kwargs" も）

    qgis.signal_spy_stop(spy_id)
```

`count` と `next_index` は spy を始めてからの通し番号で、`max_emissions` を超えても進む。古い
ものから捨てるので、`emissions` に残るのは新しい `max_emissions` 件だけ。捨てた数は `dropped`。

止めた spy や、widget が見つからず始まっていない spy（`spy_id` が -1）を読むと、0 回とは
言わずに `QgisCommandError`（`error` は `spy_not_found`）になる。selector の書き間違いは `signal_spy_start` が `QgisCommandError`
（`invalid_selector`）にする。

### `wait_for_signal` で「特定の発火を待つ」

非同期処理完了の通知を待つケース。`timeout_s` の既定は 5 秒:

```python
def test_async_load(qgis):
    qgis.locator({"object_name": "load_btn"}).click()
    result = qgis.wait_for_signal({"object_name": "loader"}, "loadFinished", timeout_s=10)
    assert result["fired"] is True
    assert result["timed_out"] is False
```

`wait_for_signal` が拾うのは、呼んだあとの発火だけ。click の中で（click が返る前に）
発火するものは拾えないので、そういうものは操作の前に spy を始めて数える。

selector が widget を引き当てられない場合、`{"fired": False, "matched": False,
"diagnostics": {...}}` が返る（例外にはしない）。signal 名が widget に無いときは
呼び出しが失敗する（`pytest_qgis_puppeteer.RequestError`。`code` は
`worker_execution_error`、`details["type"]` は `"ValueError"`）。`test.signal_spy_start`
も同じ。

---

## E2E カバレッジ計測

E2E テストは **2 プロセス**で動く:

- **pytest ランナー側**（テストコード＋ client ライブラリ）
- **QGIS 側**（実際の被テストコード = プラグイン/アプリ本体。WebSocket 越しに駆動される）

`pytest --cov=...` を付けても測れるのは**ランナー側だけ**で、本命の QGIS 内コードは
1 行も入らない。ここが E2E カバレッジの肝。

### (A) ランナー側

`pytest --cov=<runner側pkg>` で普通に取れる。env を分けて回す場合は、env ごとに
`COVERAGE_FILE` を切り替えて `.coverage.<env>` に書き、最後に `coverage combine` でまとめる。

### (B) QGIS 側（本命）

`coverage.py` の **subprocess 計測**を使う。qgis-puppeteer は QGIS を spawn する際に
**親プロセスの `os.environ` をそのまま継承**する（fixture が起こす QGIS も
`spawn_qgis()` で起こす QGIS も同じ）。よって
**環境変数を立てるだけで QGIS 内 coverage を有効化**でき、本体コードの変更は不要。

手順（コピペ用テンプレ: [`examples/coverage/`](../examples/coverage/)）:

1. **QGIS の Python に coverage を入れる**（ランナーとは別インタプリタ）:
   `<qgis-python> -m pip install coverage`
2. **`.coveragerc`** を用意（`parallel=true` / `concurrency=thread` /
   `source=<対象pkg>`）。→ `examples/coverage/.coveragerc`
3. **起動フックを 1 つ入れる**（`COVERAGE_PROCESS_START` がある時だけ発火 ＝
   通常起動は no-op）:
   - 推奨: テスト用 profile の `python/startup.py` に
     `examples/coverage/startup.py` を置く（profile スコープ・site-packages 非汚染）
   - 代替: QGIS Python の `site-packages/` に
     `examples/coverage/coverage_subprocess.pth` を置く（interpreter init で発火 ＝
     最速・import-time も拾う）
4. **env を立てて実行**（QGIS に継承される）:
   ```bash
   export COVERAGE_PROCESS_START="$PWD/.coveragerc"
   export COVERAGE_FILE="$PWD/.coverage"   # cwd 非依存で同じ場所に集約
   pytest test_e2e/
   coverage combine    # ランナー＋各 QGIS プロセスの .coverage.* をマージ
   coverage report -m  # or coverage html / xml
   ```

### 注意点

- **graceful shutdown 必須**: coverage は `atexit` で書き出すので QGIS が正常終了
  すること。`qgis_process` / `spawn_qgis` / `fresh_qgis` は graceful kill するので
  基本 OK（強制 kill は欠落する）。
- **import-time フィデリティ**: profile/`.pth` フックはプラグイン load より**早い**ので
  モジュールトップレベル行も拾える。プラグイン load 時に起動する方式だとここが漏れる
  ため、この仕掛けは QGIS Puppeteer プラグインには**あえて組み込んでいない**（静かな
  過小報告を避ける）。
- **`source` / `[paths]`**: 対象は自分の package を指定（qgis-puppeteer 自体ではなく）。
  QGIS 内とランナーでパスが違うなら `[paths]` で alias して combine をマージ。
- **外部 QGIS / dev モード**: 起動中 QGIS を再利用（`QPUPPETEER_E2E_USE_RUNNING_QGIS=1`）
  したり独自 `qgis_command` wrapper を使う場合は env 継承が自前管理になる。その QGIS を
  `COVERAGE_PROCESS_START`（と `COVERAGE_FILE`）付きで起動するか、wrapper で forward する。

詳細手順とテンプレ本体は [`examples/coverage/README.md`](../examples/coverage/README.md)。

---

<a id="map-canvas-input"></a>

## 地図のキャンバスの操作（マウスとキー）

QGIS のマップツール（作図・移動・選択など）は、キャンバスが受けたマウスとキーの
イベントで動く。`qgis.canvas()` で、それを人の操作と同じ形で送る。

```python
canvas = qgis.canvas()                       # メインのキャンバス
qgis.locator({"object_name": "mActionAddFeature", "root_object_name": "QgisApp"}).click()
canvas.click((-40800.0, 11200.0))            # 頂点を置く（地図の座標）
canvas.click((-40200.0, 11200.0))
canvas.click((-40900.0, 11900.0))            # 間違えた
canvas.press_key("Backspace")                # 最後の頂点を取り消す
canvas.click((-40200.0, 11800.0))
canvas.right_click((-40200.0, 11800.0))      # 作図を終える
canvas.press_key("Escape")                   # 作図を中止する
canvas.wheel((-40500.0, 11500.0), 1)         # その位置で拡大
```

| 道具 | 送るもの |
|---|---|
| `click(point, button=)` | その位置へ動かす → 押す → 離す（`right_click` は右ボタン） |
| `dblclick(point)` | press → release → doubleClick → release |
| `mouse_down(point)` / `mouse_up(point)` / `move(point)` | 1 つずつ（長押しや、押したまま別の操作をするとき） |
| `drag(points, steps=5)` | 最初の点で押し、点から点へ `steps` 回ずつ動かして、最後の点で離す |
| `wheel(point, delta)` | ホイールを `delta` ノッチ（正で奥へ＝拡大） |
| `press_key(key, action=)` | キー（`"Escape"` / `"Backspace"` / `"Return"` / `"Space"` / `"F2"` など Qt のキーの名前か 1 文字）。`action="press"` / `"release"` で押しっぱなし（スペースキーを押している間のパンなど） |
| `type_text(text)` | 文字を 1 文字ずつ（既定はフォーカスのある widget へ）。マップツールがキャンバスの上に出す数値の欄など、キーのイベントでしか入らない欄用 |

- 座標は**地図の座標**で、既定はキャンバスの CRS。`qgis.canvas(crs="EPSG:4326")` で
  別の CRS、`pixel=True`（`canvas_mouse`）で viewport の画素
- 画素への変換は、**実際に送る時点**の地図で行う（積んだあとに地図が動いても、その
  時点の位置に送る）
- click の前にその位置へ動かすので、スナップの表示や輪郭の線、移動のツールで付いて
  くる地物が、人の操作と同じに更新される
- 戻り値の `map_point` は、**マップツールが受け取る地図の点**。画素に丸めるので、
  頼んだ点から最大で半画素（`map_units_per_pixel` の半分）ずれる。作った地物の座標を
  比べるときはその幅で比べるか、スナップに頼る。`map_tool` は今のマップツールの
  クラス名（思ったツールになっていないときの切り分け用）。`extent` は送ったあとの範囲
- `type_text` 以外の操作は `modifiers`（`"shift"` / `"ctrl"` / `"alt"` / `"meta"` の
  list）を受ける。どの操作も `wait=False` を受ける
- 地図の外（viewport の外）の点は、送る前に `point_outside_canvas` で断る（人には
  押せないので）。判定は、実際に届く丸めた画素で行う。`wait=False` で積んだあとに
  地図が動いて外になったら、送らずに `qgis_get_recent_exceptions` に残す。失敗は
  `WidgetOperationError`
- 別の widget に覆われた点（キャンバスの上端に重なるメッセージバーの帯、キャンバスの
  上に浮かぶ入力欄、重なった窓など）は、人には押せないので `point_covered`
  （`covered_by` に覆っている widget）。`wait=False` で積んだ操作は送る時点で確かめ
  直す
- モーダルの窓が開いている間は、その裏のキャンバスへのマウスもキーも `widget_covered`
  で断る（モーダルの中のキャンバスは使える）。`wait=False` で積んだ操作は送る時点で
  確かめ直す
- `crs` と `pixel=True` は一緒に使えない。CRS の変換は送る時点の地図の CRS で行う
- 文字を打つ `type_text` は、改行を Return、タブを Tab のキーで送り、大文字には
  Shift を付ける。送り先が `"focus"` か selector なら、1 文字ごとに、そのときフォーカスの
  ある部品へ送る（Tab で移ったら、続きは移った先の欄に入る）。途中で送り先が無くなったら
  失敗になり、`keys_sent` に送り終えたキーの数が入る
- **制約**：マウスの操作で送るのはイベントだけで、Qt のグローバルな状態
  （`QGuiApplication.keyboardModifiers()` / `mouseButtons()`）は変わらない。修飾キーや
  ボタンを、受けたイベントではなくグローバルな状態から読むマップツールには届かない
- キーの `modifiers` は、受けた側の処理が終わるまでグローバルな状態にも出て、送り終えると
  元に戻る。`press_key(..., action="press")` だけは、同じキーの `action="release"` まで
  残す（グローバルな状態から読むマップツールには、
  `press_key("Control", action="press", modifiers=["ctrl"])` のあとでマウスを送る）
- キャンバスへのキーは、キャンバスの窓を Qt の中でアクティブにしてから送る（戻さない）。
  QGIS が後ろにあっても、その窓のショートカット（Ctrl+Z など）が効く。フォーカスは
  移さないので、フォーカスが要るショートカットは selector で送る。アクティブにできなければ、
  キーは送り、結果の `warning` で知らせる
- ダイアログの中の小さなキャンバスなどは `qgis.canvas({"object_name": ...})` で指す
- キーの送り先は `target` で変えられる（`"canvas"` 既定 / `"focus"` / selector）。
  表の行を選んで Enter、なども `press_key("Return", target={"object_name": ...})` で送れる

### 作図を終えたあとのフォーム

QGIS 3.34 の標準の作図ツールでは、作図を終えたあとの属性のフォームは**モーダルでは
ない**（`visible_dialogs` に出る）ので、dialog handler は答えない。フォームの OK を
Locator で押す:

```python
form = qgis.wait_for_widget({"title": "道路 - 地物属性", "scope": "any"})
qgis.locator({"title": form["title"], "scope": "any"}).locator(
    {"class": "QPushButton", "text": "OK"}).click()
```

ホストのマップツールが作図を終えるところでフォームを `exec()` で開くなら、右クリックを
`wait=False` にして、dialog handler（`action="button"`）で答える。

### MCP

`qgis_canvas_mouse` / `qgis_press_key` で同じことができる。エージェントは
`qgis_get_canvas_extent` で範囲を見てから座標を決める。

### 範囲を決める

`set_canvas_extent(xmin, ymin, xmax, ymax)`（MCP は `qgis_set_canvas_extent`）は、**地図の CRS**の
座標で受ける。キャンバスは縦横比に合わせて範囲を広げるので、結果の `extent` は頼んだ範囲ではなく、
変えたあとに読み直した**今映っている範囲**。頼んだ範囲は `requested_extent`、座標系は `crs`
（`get_canvas_extent` の結果にもある）。`wait=False` では、まだ変わっていないので `extent` は無い。
幅か高さが 0 の範囲と、NaN・無限大は `invalid_argument` で断る。

---

<a id="map-image-snapshot"></a>

## 地図の画像スナップショット（`qgis_render_map`）

キャンバスの描画を画像で比べたいときに使う。`qgis_screenshot` はキャンバスに
**今映っているもの**を保存するので、ウィンドウの大きさや画面の表示スケールが
変わるだけで画像が変わり、比較の基準にならない。`qgis_render_map` はキャンバスの
見た目に依存せず、範囲・CRS・ピクセルサイズ・DPI・レイヤを指定して描画する。

| | `qgis_screenshot` | `qgis_render_map` |
|---|---|---|
| 写るもの | キャンバスに今映っている画像。まだ何も描いていないキャンバスは背景色だけ。ようこそ画面が出ているあいだは撮れない | 指定した条件で描き直した地図 |
| サイズ | キャンバスの大きさ（表示スケール込み）。指定できない | `width` / `height` / `dpi` で固定 |
| 範囲・CRS | キャンバスのまま | `extent` / `crs` で指定（省略時はキャンバス） |
| 用途 | 失敗時の様子見、診断バンドル | 画像スナップショットの比較 |

どちらも、`output_path` は `.png` で終わる絶対パス（QGIS から見たパス。それ以外は
`invalid_argument`）。既にファイルがあると `file_exists` で断り、`overwrite=true` を付けると
置き換える。新しい画像ができるまで、元のファイルは消さない。`qgis_screenshot` は地図の
位置のファイル（`.pgw`）も隣に書く。QGIS は画像の隣にある `.pgw` で場所を決めるので、どちらの
ツールも、それが既にあるときも断り、`overwrite=true` なら古いものを消す。

`qgis_screenshot` は、地図が描き終わるまで最大 10 秒待ってから撮る。それでも終わらなければ、
その時点の画像を保存して、結果の `complete` を `false` にし、`warning` を付ける。

```python
from pathlib import Path


def test_parcels_style(qgis_client, tmp_path):
    parcels_layer_id = qgis_client.get_layer_info("parcels")["id"]
    out = tmp_path / "parcels.png"
    res = qgis_client.render_map(
        output_path=str(out),
        extent=(139.70, 35.65, 139.72, 35.67),
        crs="EPSG:4326",
        width=800,
        height=600,
        dpi=96,
        layers=[parcels_layer_id],
        background_color="#ffffff",
    )
    assert res["render_errors"] == []   # 画像には出ない描画失敗
    assert res["skipped_layers"] == []  # 描かれなかったレイヤ
    # 同じ環境ならバイト単位で一致する。許容誤差つきで比べたいなら
    # pytest-image-snapshot などの比較ツールに out を渡す
    assert out.read_bytes() == Path("snapshots/parcels.png").read_bytes()
```

パラメータ（すべて省略可）:

| 名前 | 既定 | 説明 |
|---|---|---|
| `output_path` | QGIS の一時フォルダの新しいファイル | 保存する PNG の絶対パス。QGIS が書くので、QGIS から見たパス。フォルダが無ければ作る |
| `overwrite` | false | 既にあるファイルを置き換える |
| `extent` | キャンバスの範囲 | `[xmin, ymin, xmax, ymax]`（`crs` の座標）。出力の縦横比に合わせて**広げられる**（地図は歪めない）。実際に描いた範囲は戻り値の `extent`。キャンバスが無いときは `layers` の範囲（無ければ表示中のレイヤの範囲）。範囲が空なら `success: false` |
| `crs` | キャンバスの CRS | `"EPSG:3857"` など。`extent` を省いて `crs` だけ変えると、元の範囲をその CRS に変換して使う |
| `width` / `height` | 800 / 600 | ピクセル。両方指定するか両方省く。1 辺 10000 まで |
| `dpi` | 96 | 1〜2400。シンボルやラベルの大きさに効く。PNG の DPI メタデータにも書く |
| `layers` | キャンバスに表示中のレイヤ | レイヤ ID のリスト（先頭が最前面） |
| `background_color` | キャンバスの背景色 | `"#RRGGBB"` / `"#AARRGGBB"` / 色名 |
| `antialiasing` / `draw_labels` / `draw_selection` | すべて true | 描画フラグ。編集中レイヤの頂点マーカーは常に描かない |

戻り値: `path` / `width` / `height` / `dpi` / `crs` / `extent` / `layers` /
`render_ms` / `render_errors`（レイヤごとの描画エラー）/ `skipped_layers`。引数が不正なときは
`invalid_argument`、保存できないときは `image_not_saved` の失敗（MCP では tool error）。

QGIS は、壊れたレイヤや縮尺の範囲外のレイヤを、描画エラーを残さずに飛ばす。`layers` は描くように
頼んだレイヤで、そのうち描かれなかったと分かるものは `skipped_layers` に
`{"layer_id", "reason", "message"}` で入る。`reason` は次のどれか：

| `reason` | 意味 |
|---|---|
| `invalid_layer` | 壊れている（データ元を開けない） |
| `out_of_scale_range` | レイヤの縮尺の範囲の外 |
| `out_of_temporal_range` / `out_of_elevation_range` | 地図の時間・高さの範囲の外 |
| `outside_extent` | レイヤの範囲が、描いた範囲の外 |
| `no_features` / `no_geometry` | 地物が無い / 図形の無い表 |

最後の 3 つのうち、ベクタレイヤの範囲と地物の数は、ファイルとメモリのレイヤだけで見る（データベースや
サーバーは、調べるだけで時間がかかることがある）。`qgis_screenshot` の結果にも `skipped_layers` が入る。

MCP の `qgis_render_map` は、描画した PNG を結果に**画像として添える**
（`include_image=false` でパスだけ）。エージェントがその場で描画結果を見られる。
675 KB を超える画像は添えず、`inline_image` に理由を返す（結果が約 1 MB を超えると、結果ごと
捨てるクライアントがあるため）。画像は `path` に保存されている。小さい `width` / `height` で
描き直せば添えられる。QGIS が[別の機械](#remote)で動いているときも、`path` は QGIS の機械のパスなので
添えない。手元の同じパスに前からあるファイルや、PNG でないファイルも添えない。

pytest の `render_map()` / `screenshot()` は、いつも `overwrite` を付けて送る（既にあるファイルを置き換える）。
相対パスは pytest の作業フォルダから数える。

描画に 30 秒を超えそうなら、`timeout_s` を延ばす（MCP は 300 まで）。

### 同じ画像にするための注意

同じ入力・同じ環境なら毎回同じ PNG になる（バイト単位で一致する）。そのために、レイヤを 1 つずつ
順に描く逐次の描画ジョブを使い、画面の表示スケール（devicePixelRatio）を 1 に
固定している。それでも次のものがあると画像は変わる:

- **スタイルを固定していないレイヤ。** QGIS は新しく作ったベクタレイヤに
  毎回ランダムな色を付ける。テストで作るレイヤには色を明示するか、`.qml` /
  プロジェクトでスタイルを与える
- **ネットワーク越しのレイヤ**（XYZ / WMS など）。タイルの取得結果が変わる
- `now()` など時刻に依存する式、シード無しのランダム配置
- **別の機械。** フォントやアンチエイリアスの実装差で一致しない。基準画像は
  環境（CI のイメージ等）ごとに持つ

描画が終わるまで Worker の GUI スレッドは待って止まる。重い描画の間は Hub への
応答が止まるので、一覧で一時的に `unresponsive` と出ることがある（描画が終われば
戻る）。

---

<a id="uncaught-exceptions"></a>

## 誰にも捕まらなかった Python 例外

Qt の slot で発生した Python 例外は、デフォルトで C++→Python 境界に飲まれて
stderr 出力されるだけになる。これだと「QGIS 内部が壊れているのにテストは pass」
する事故が起きる。pytest-qgis-puppeteer は ring buffer + pytest hook で
これを **テスト fail に昇格** させる。

### 仕組み

- Worker 側が `sys.excepthook` を chain して、発生した例外を直近 200 件まで
  `{seq, type, message, traceback, ts, thread}` で記録する。Python のスレッドの中の例外
  （`threading.excepthook`）と、`__del__` などの中の例外（`sys.unraisablehook`）も記録する。
- `message` と `traceback` の中のパスワードと API キーは `***` にする
  （ソースから引いた行は、引用符の中だけ）。
- pytest plugin がテスト本体の前に記録を消し、テストのあとに読んで例外があれば:
  - **pass → fail** に promote（失敗の報告に整形済 traceback を書く）
  - 既に fail なら、その報告に例外の節を足す
  - diagnostic bundle に `uncaught_exceptions.json` を追加
- pytest の Hub につながっている QGIS が 2 つ以上あるとき（`spawn_qgis_fixture` の QGIS
  など）は、1 つずつ全部を見る。`fresh_qgis` のテストでは session の QGIS を見ない。
- `xfail` の印は、QGIS が落ちたことと未捕捉例外を隠さない。印があっても、表示・終了
  コード・JUnit XML・`summary.json`・`-x` / `--maxfail` の全部で失敗になる。例外は 1 つ：
  `raises=` の無い `xfail`（または `pytest.xfail()`）のテストで本体そのものが例外で
  落ちたときは、XFAIL のままにする（「どう落ちてもよい」という印なので）。
- テストの間に QGIS が落ちていたら、ほかに失敗が無くてもテストを落とす（`QGIS was lost
  during the test`）。起こし直し、`spawn_qgis()` の終わり、QGIS がふつうに閉じたときは
  落とさない。わざと QGIS を強制終了するテストは、その QGIS をテストの中の
  `with spawn_qgis(...)` で起こす。
- 記録を読めなかったとき（Hub が切れた、QGIS が応答しない、テストの間に閉じた、など）は、
  それだけではテストを落とさず、警告 `QgisCheckSkippedWarning`（pytest の最後の
  warnings summary に出る）と、報告の `Worker uncaught exceptions` の節で知らせる。落とし
  たいときは `-W error::pytest_qgis_puppeteer.QgisCheckSkippedWarning` を付ける。
- テスト本体の外（QGIS の起動中、fixture の準備と後片付け）で記録された例外は、どのテストの
  せいか決められないので、テストを落とさず、次のテストの本体を始める前に、警告
  `QgisExceptionOutsideTestWarning` で知らせる。落としたいときは
  `-W error::pytest_qgis_puppeteer.QgisExceptionOutsideTestWarning` を付ける（その次の
  テストが失敗する）。次のテストが無いとき（最後のテストの後片付け）と、次のテストの前に
  その QGIS を閉じるとき（起こし直し、`fresh_qgis`）は、知らせない。
- subtest（pytest 9 の `subtests` など）の間の例外は、その subtest の失敗にする。後の
  subtest を同じ例外で落とすことはない。
- 呼び出しが時間切れになった QGIS には、そのテストの残りの検査では聞かない。検査と
  診断バンドルの問い合わせで応答を待つのは、1 つのテストで合わせて 30 秒まで。それを
  使い切ったあとと、前のテストから応答していない QGIS は、1 つ 10 秒で諦める（診断
  バンドルの画像だけは、描き終わりを待つので 30 秒まで）。

### opt-out

特定プロジェクトで無効化したい場合は `pyproject.toml` で:

```toml
[tool.pytest.ini_options]
qgis_fail_on_uncaught_exception = false   # 既定: true
```

dev モード（`QPUPPETEER_E2E_USE_RUNNING_QGIS=1`）下では自動 skip される
（既存の長期 QGIS が抱えている過去の例外を拾ってしまうため）。

### 手動 API

handler を直接呼びたい場合:

```python
recent = await client.call("qgis_get_recent_exceptions", {"limit": 50})
# {exceptions: [{seq, type, message, traceback, ts, thread}, ...], dropped: False}

await client.call("qgis_clear_recent_exceptions", {})
```

pytest の `qgis` fixture では同期のメソッドで呼べる。`get_recent_exceptions()` は
記録の list（古い順）を返す:

```python
excs = qgis.get_recent_exceptions(limit=50)  # [{seq, type, message, traceback, ts, thread}, ...]
qgis.clear_recent_exceptions()
```

MCP からも `qgis_get_recent_exceptions` / `qgis_clear_recent_exceptions` で呼べる。

残すのは新しい 200 件まで。古いものを捨てていれば、結果の `dropped` が `true` になる
（記録を消すと戻る）。

---

<a id="message-log"></a>

## QgsMessageLog の記録と判定

QGIS プラグインは、例外を捕まえて `QgsMessageLog.logMessage(..., Qgis.Critical)`
に流す書き方をよくする。これは `sys.excepthook` を通らないので、上の
[誰にも捕まらなかった Python 例外](#uncaught-exceptions) の記録では拾えない。画面は正常に見えるのに
裏ではエラーがログに出ている、を見逃さないために、Worker は QgsMessageLog
（QGIS の「ログメッセージ」パネルに出るもの）も記録している。記録では、文の中の
パスワードと API キーを `***` にする（パネルの文は変わらない）。

### 記録されるもの

Worker は `QgsApplication.messageLog().messageReceived`
を購読し、直近 1000 件を次の形で持つ:

```python
{"seq": 42, "ts": "...", "level": "critical", "tag": "MyPlugin",
 "message": "failed to load ...", "source": "log", "thread": "MainThread"}
```

- `level` は `info` / `warning` / `critical` / `success` / `none`。重さの順は
  info（= success）< warning < critical。QGIS の数値（Success=3）では比べない
- **メッセージバーに出たもの**も入る。`QgsMessageBar` は表示したメッセージを
  「タイトル : 本文」でログにも書くので、それを `source: "message_bar"` として
  記録する（そのタグは翻訳されるので、日本語の QGIS では "Messages" ではない。
  絞り込みは `source` で）
- `seq` は通し番号。消去しても戻らないので、「前回以降の分」を `after_seq` で取れる
- 記録を始められるのは QGIS Puppeteer プラグインが読み込まれてから。名前順で
  それより前に読まれるプラグインの初期化中のメッセージは入らない

### pytest で落とす（opt-in）

```toml
[tool.pytest.ini_options]
qgis_fail_on_message_level = "critical"   # info / warning / critical。既定: 空（無効）
qgis_message_allowlist = [
    "Could not load the style",             # 本文に含まれれば除外（re.search）
    "OGR::^Warning 1: .*",                  # <タグ>::<正規表現>
]
```

`pytest.ini` / `tox.ini` なら `qgis_message_allowlist` は 1 行 1 ルールで並べる。
有効にすると、call の直前に記録を消去し、call の後に指定レベル以上のメッセージが
あれば **pass → fail** にする（既に fail ならセクションに追記）。流れは
誰にも捕まらなかった例外の判定と同じで（QGIS が 2 つ以上あれば全部を見る、`xfail` の
印では隠れない、も同じ）、dev モードでは自動で skip される。

最初の `::` がタグの区切りなので、本文の `::`（`QgsVectorLayer::` など）は
`\:\:` と書く（`pyproject.toml` では `'QgsVectorLayer\:\:load'` のように単引用符の
文字列で）。`::` の前に正規表現の記号があると、取り違え防止でエラーになる。

レベルは `warning` か `critical` を勧める。`info` にすると、QGIS Puppeteer
自身がメッセージバーに出す登録の通知（「QGIS Puppeteer: <id>」。call 中に
再接続したとき）でも落ちる。

判定を有効にしているのに Worker に照会できなかったとき（Worker が古くて
コマンドを持たない等）は、テストは落とさず、結果に「could not run」の
セクションを付けて警告（`QgisCheckSkippedWarning`）を出す。

テスト単位の除外はマーカーで:

```python
@pytest.mark.qgis_allow_message(r"slow provider", tag="WMS")
@pytest.mark.qgis_allow_message(source="message_bar")   # メッセージバーのものは無視
def test_x(qgis): ...
```

`pattern` / `tag` / `source` を組み合わせ、全部に合うメッセージを除外する。
`pattern` は 1 つの印に 1 つ。レベル名の綴り違い、マーカーの正規表現の誤り、知らない引数
（`tags=` など）は、テストを回す前にエラーになる（黙って判定が無効になることはない）。

失敗時の diagnostic bundle には、判定の有無に関わらず `qgis_messages.jsonl`
（記録されているメッセージ全部）が入る。

### QGIS の起動の間のメッセージ

テスト本体の直前に記録を消去するので、QGIS の起動からそこまでに出たもの
（プロジェクトの読み込みの失敗、プラグインの初期化のエラー、起動の間の処理の
ログ）は、上の判定に入らない。そこで、その QGIS を初めて使うテストの `qgis`
fixture の準備で、それまでの分を「起動の間のメッセージ」として取っておく。
session の QGIS、起こし直した QGIS、`fresh_qgis` の QGIS のそれぞれで 1 回。

- **読む**：fixture `qgis_startup_messages`（そのテストが動く QGIS の分。
  `get_recent_messages()` と同じ形）。session の QGIS の分は、`qgis_process`
  fixture の値（`SessionQgis`）の `startup_messages` にも入る

  ```python
  def test_auto_login_happened(qgis_startup_messages):
      assert any(m["message"] == "Logged in automatically" for m in qgis_startup_messages)
  ```

- **判定**：`qgis_fail_on_message_level` が有効なら、同じレベルと ini の
  `qgis_message_allowlist` で判定する。引っかかったものがあっても、**どのテストも
  落とさない**（そのテストのせいではないため）。代わりに、pytest の最後のまとめに
  「QGIS startup messages」の節を出して、テストが全部通っていても**終了コードを
  失敗（1）にする**。CI はここで落ちる。マーカー（`qgis_allow_message`）は効かない
  （どのテストのものでもないため）。外すなら ini の許可リストに書く
- 起動の間の分には、QGIS の起動が終わった後、最初のテストの準備までに出たものも
  入る（起動の後もプロジェクトの読み込みが続くことがあるため）
- QGIS Puppeteer プラグインが読み込まれる前に出たメッセージは入らない
  （プラグインは名前順に読まれる）
- `qgis` を使わず `qgis_client` だけを使うテストでは取らない。dev モードでは空

**ホストの準備を待ってから取る**: ホストのプラグインがプロジェクトを開いたあとに
ログイン画面を出すなど、テストに使えるまでに準備が要るときは、conftest で
フック `pytest_qgis_ready` を書く。上流は、その QGIS で起動の間のメッセージを取る
直前に呼ぶので、準備の間に出たメッセージも起動の間の分に入る。

```python
# conftest.py
def pytest_qgis_ready(config, client, instance_id, kind):
    """kind は "session"（最初の QGIS）/ "restart"（起こし直し）/ "fresh"。"""
    wait_until_logged_in(client)  # ホスト側の準備（例）
```

- その QGIS ごとに 1 回（session の最初、起こし直し、`fresh_qgis` のそれぞれ）。
  `client` はその QGIS に届くよう切り替えてあり、ここでの呼び出しはテストの
  操作記録に入らない
- 例外を出すと、そのテストの準備のエラーになり、メッセージはまだ取らない。次に
  その QGIS を使うテストで、もう一度呼ばれる
- dev モードでは呼ばれない（起動の間はもう過ぎている）

自分で取ったメッセージを、テストと同じ規則で判定したいときは
`unexpected_messages` を使う:

```python
from pytest_qgis_puppeteer import unexpected_messages

messages = qgis.get_recent_messages(min_level="warning")  # 判定と同じ重さを渡す
bad = unexpected_messages(messages, request.config)                  # ini のレベルと許可リスト
bad = unexpected_messages(messages, request.config, item=request.node, min_level="warning")
```

`get_recent_messages` にも `min_level` を渡す。渡さないと、直後に大量の軽いメッセージが
出たとき、押し出された警告が返らない。`item` を渡すとそのテストのマーカーも効く。`min_level` を省くと ini の
`qgis_fail_on_message_level` を使い、それも無ければ `ValueError`。

### 手動 API / MCP

```python
qgis.get_recent_messages(min_level="warning", tags=["MyPlugin"])
qgis.get_recent_messages(sources=["message_bar"])
msgs = qgis.get_recent_messages()
last_seen = msgs[-1]["seq"] if msgs else 0      # 取った分の最後の seq
qgis.get_recent_messages(after_seq=last_seen)   # 前回以降の分
qgis.clear_recent_messages()
```

MCP からは `qgis_get_recent_messages` / `qgis_clear_recent_messages`。未捕捉の
例外も `qgis_get_recent_exceptions` / `qgis_clear_recent_exceptions` で見られる。
エージェントは操作の後にこの 2 つで「画面に出ない失敗」を確かめられる。
`qgis_get_recent_messages` の結果の `last_seq` を次の呼び出しの `after_seq` に
渡すと、増えた分だけが返る。その範囲のものを 1000 件の上限で捨てていれば、`dropped` が
`true` になる。

---

<a id="leftover-state"></a>

## テストのあとに残った状態の検査

同じ QGIS を次のテストも使うので、前のテストが残した状態（閉じ忘れのダイアログ、
編集中のレイヤ、変わったままのマップツール、選択など）で次のテストの結果が変わる。
見る項目を ini で選ぶと、テストのあとに**始めに無かったのに残ったもの**を知らせる。
既定はどれも見ない。

```ini
[pytest]
# 残っていたら teardown のエラー
qgis_leftover_fail = dialogs editing_modified
# 残っていたら警告だけ
qgis_leftover_warn = editing map_tool layer_tree
```

| 項目 | 見るもの |
|---|---|
| `dialogs` | 見えているダイアログとモーダル（`QDockWidget` は入らない） |
| `popup` | 開いているポップアップ（メニューなど） |
| `editing_modified` | 未保存の変更（`isModified`）か、取り消しの履歴が残った編集中のレイヤ |
| `editing` | 変更の無いまま編集中のレイヤ |
| `map_tool` | マップツール（始めと違えば） |
| `selection` | レイヤごとの選択の数 |
| `layer_tree` | レイヤとグループの表示のチェック、凡例の項目のチェック（分類の表示など） |
| `layers` | 足して残したレイヤとグループ、消えたもの |
| `active_layer` | アクティブレイヤ |
| `project_dirty` | プロジェクトが未保存になった |
| `message_bar` | メッセージバーに残った帯（閉じるまで残るものだけ。時間で消える帯は数えない）。キャンバスの上端に重なるので、後のテストのクリックや画面の比較に効く |

- **比べ方は「始めとの差」**：`qgis` fixture の準備が終わった直後（テスト自身の
  fixture の準備より前）に 1 回読み、fixture の後片付けが全部終わったあとにもう 1 回
  読む。fixture が作って fixture が片付けたもの（足して消したレイヤ、選んで戻した
  選択など）、ホストが始めから開いている窓などは出ない。マップツールも「Pan 以外」
  ではなく「始めと違う」で見る（ホストによって既定のツールが違うため）。`qgis` を
  使わず `qgis_client` だけを使うテストは、call の直前に読む
- 項目ごとに失敗か警告かを選べる。直す前の製品の不具合で残ることが分かっている項目は
  `qgis_leftover_warn` に入れておき、直したら `qgis_leftover_fail` に上げる、など
- 決まったテストがいつも残すと分かっている項目は、そのテストに印を付けて判定から外す。
  ほかのテストでは今まで通り見るので、新しい片付け漏れは埋もれない:

  ```python
  @pytest.mark.qgis_leftover_expected("map_tool", reason="製品が Pan に戻さない")
  def test_select_features(qgis): ...
  ```

  - 項目は並べて書ける。class や module（`pytestmark`）にも付けられ、合わせて効く
  - 印の項目は残っていても失敗にも警告にもしない（ログには出る）
  - 印を付けたのに残らなかったら `QgisLeftoverWarning` で知らせる（`reason` 付き）。
    製品が直ったことに気付き、印を外し忘れないため。call で落ちたテストでは知らせない
    （途中で止まったかもしれないので）
  - ini で見ていない項目への印は何もしない。知らない項目の名前や `reason` 以外の引数は、
    テストを回す前に止める
- 知らせる文は「どの項目の、何が、始めの値から何に変わったか」:

  ```
  test_move.py::test_move left QGIS in a different state than it found it:
    [layer_tree]
      - 建物 › 滅失済: checked True -> False
    [editing]
      - layer '建物' left in editing mode (no changes)
  ```

- 失敗（`qgis_leftover_fail`）は **teardown のエラー**になる。
  `qgis_auto_fresh_after_failure` が `session` / `true` なら、テストが落ちたときと同じく
  起こし直す（QGIS を使ったテストの teardown のエラーは、残った状態のものも fixture の
  後片付けの失敗も「落ちた」に数える。QGIS を使わないテストの後片付けの失敗では
  起こし直さない）。
  警告（`QgisLeftoverWarning`）では起こし直さない
- call で落ちたテストは、残った状態をエラーにせず警告にする（落ちれば窓などが残るのは
  ふつうで、同じテストにエラーを重ねないため）
- 状態を読めなかったとき（古い plugin でコマンドが無い、QGIS が落ちた、など）は、
  そのテストごとに `QgisLeftoverWarning` で知らせる（同じ理由のものは pytest が 1 つに
  まとめ、テストの一覧を付ける）。黙って緑にはしない
- QGIS が 2 つ以上あれば、始めと終わりの両方に居たものを 1 つずつ見る
- `selection` は数だけでなく、選んだ地物が入れ替わったことも見る
- **片付けはしない**（編集の破棄、ダイアログを閉じる、など）。利用者のデータを壊しうる
  ので、要るなら conftest の fixture で片付ける
- テストやその fixture が足したレイヤの表示や凡例は、始めに無かったので `layer_tree`
  には出ない（残ったこと自体は `layers` が知らせる）。始めからあるレイヤ（プロジェクトの
  レイヤ、前のテストまでに足したもの）の変化は出る
- 見ないもの：`qgis` / `qgis_client` を使わないテスト、`fresh_qgis` のテスト
  （その QGIS は捨てる）、dev モード
- 毎テスト 2 回、選んだ項目だけを読む（1 往復ずつ）
- MCP からは `qgis_get_leftover_state`（作業の前と後で読み比べる）

---

<a id="mcp-recording"></a>

## MCP の操作記録（探索を pytest に書き起こす元資料）

エージェントが MCP 経由で QGIS を操作して手順を探り、安定した手順を pytest の
E2E テストに書き起こす、という使い方のために、gateway は呼ばれたツールを
JSONL に記録できる。形式は pytest の診断バンドルの `actions.jsonl` と同じ
（`command` / `params` / `result` / `error` / `instance` / `duration_ms` /
`step_path`、加えて `source: "mcp"`）なので、同じ道具で読める。テストコードの
自動生成はしない。記録は人やエージェントが書き起こすときの
材料。

```text
qgis_record_start(name="parcel-edit")      → {"recording": true, "path": ".../20261011-221500_parcel-edit.jsonl"}
qgis_record_step(name="レイヤを開く")       → 以降の記録の step_path が ["レイヤを開く"]
...（普段どおりに操作）
qgis_record_stop()                          → {"recording": false, "path": "...", "actions": 12}
```

- **全ツールが記録される**（`qgis_list_instances` のように Worker を呼ばない
  ものも含む）。`qgis_record_*` 自身は記録しない
- `params` は `None` を除いた引数。`qgis_execute_python` のコードも入る。
  パスワード欄に入れた `value` は `"***"` に置き換わる
  （[パスワード欄は文字を返さない](#パスワード欄は文字を返さない)）
- `result` は本文の JSON。2000 文字を超えるもの（UI スナップショット等）は
  `{"truncated": true, "chars": N, "head": "..."}`。画像は中身を書かず大きさだけ
- 失敗（tool error）は `error.message` に本文全体
- 取り消した呼び出し（Claude Code の Esc など）も、`error.message` の `code` が `cancelled` の
  行で残る。QGIS で実行されたかもしれない
- `instance` は明示の `instance` 引数、無ければ `qgis_use_instance` で選んだもの
- 1 行ずつ追記するので、gateway が落ちてもそこまでの記録は残る。書けなかった行があれば、
  `qgis_record_stop` の結果の `not_written` に数が入る

**保存先はエージェントには選ばせない。** `QPUPPETEER_MCP_RECORD_DIR`（既定
`<TEMP>/qgis_puppeteer/recordings`）の下に `<日時>_<name>.jsonl` で作る。名前の
英数・`-`・`_` 以外は `_` になる。任意のパスを受け付けると、エージェントに
「どこにでも書ける」道具を渡すことになるため。

エージェントに頼まず、セッション全体を常に記録したいときは、gateway の環境変数
に `QPUPPETEER_MCP_RECORD=1` を立てる（`.mcp.json` の `env`）。起動時に
`session` という名前で記録を始め、終了時に閉じる。

`qgis_wait_for` は、中で何度 QGIS に問い合わせても記録には 1 行で残る。条件の意味は
pytest の次の書き方と同じなので、書き起こすときはこう置き換える（`loc` は
`qgis.locator(selector)`、`expected` は記録の `params.expected`）:

| `until` | pytest |
|---|---|
| `visible` / `hidden` | `expect(loc).to_be_visible()` / `to_be_hidden()` |
| `enabled` / `disabled` | `expect(loc).to_be_enabled()` / `to_be_disabled()`（どちらも widget があることを要る） |
| `actionable` / `editable` | 書かなくてよい（`loc.click()` / `loc.fill()` が自動で待つ） |
| `count` | `expect(loc).to_have_count(expected)` |
| `text` / `text_contains` | `expect(loc).to_have_text(expected)` / `to_contain_text(expected)` |
| `value` | `expect(loc).to_have_value(expected)` |
| `checked` / `unchecked` | `expect(loc).to_be_checked()` / `expect(loc).not_.to_be_checked()`（どちらも widget とチェックの状態があることを要る。`observed.found` が見つかったか、`observed.value` がチェックの状態で、無ければ `null`） |
| `row_count` | `expect(loc).to_have_row_count(expected)` |
| `modal` / `modal_closed` | `qgis.wait_for_modal(title_contains)` / `qgis.wait_for_modal_closed()` |
| `popup` / `popup_closed` | `qgis.wait_for_popup(title_contains)` / `qgis.wait_for_popup_closed()` |

---

<a id="multi-instance"></a>

## 複数の QGIS を操作する

複数の QGIS プロセスを同時に Hub に接続させて、コマンドを切り替えながら
操作する機能。

### 起動

QGIS インスタンスごとに `QPUPPETEER_WORKER_LABEL` を立てて起動:

```bat
set QPUPPETEER_WORKER_LABEL=A
start qgis-bin.exe --profile qgis-a

set QPUPPETEER_WORKER_LABEL=B
start qgis-bin.exe --profile qgis-b
```

両者とも自動的に Hub に接続し、Worker として登録される。

### Claude Desktop / スクリプトからの選択

Claude Desktop（MCP）では、`qgis_list_instances` で一覧を見て、`qgis_use_instance` に
`selector`（label など）を渡すと、以後の呼び出しの宛先がその QGIS に固定される。
各ツールの `instance` 引数で、その呼び出しだけ宛先を変えることもできる。

スクリプト（`AutomationClient`）では、呼び出しごとに `instance=` を渡す:

```python
# 一覧
instances = await client.list_instances()
# [InstanceInfo(instance_id="w-7k3p9q2m4x8a", label="A", pid=1234, project="...",
#               launch_token=None, registered_seq=1, state="active", last_seen_ago=0.4),
#  InstanceInfo(instance_id="w-2f5e1c8b0d6a", label="B", pid=5678, project="...",
#               launch_token="lt-...", registered_seq=2, state="unresponsive",
#               last_seen_ago=47.2)]
# instance_id は pid とは関係のない、中身に意味のない ID。再起動で変わるので
# ハードコードせず label / @label / launch_token で参照する。
# state="unresponsive" は「QGIS は生きているが GUI スレッドが塞がっていて
# ハートビートに 20 秒以上応答していない」。呼び出しは受け付けられ、GUI が
# 空き次第処理される（Troubleshooting「instance が unresponsive」参照）。
# list_instances(include_disconnected=True) なら切断直後（grace 中）のものも
# state="disconnected" と grace_expires_in 付きで見える。
# project は QGIS 側でプロジェクトを開く・閉じる・別名保存するたびに更新される。
# 開くときは読み込みが終わってから更新されるので、project が入っていれば
# レイヤも出そろっている。使えるまで待つなら qgis_wait_ready / wait_for_ready
# （レイヤを触るなら require_project=True）。

# A に送る
await client.call("qgis_list_layers", instance="A")  # ← A の layers
```

### pytest で複数の QGIS を使う

呼び出しごとに `instance=` で宛先を指定する（既に登録済みの複数 Worker が
ある前提）。Locator は作るときに `instance=` を渡す:

```python
def test_cross_instance(qgis_client):
    qgis_client.click_widget({"object_name": "open_btn"}, instance="A")
    qgis_client.locator({"object_name": "save_btn"}, instance="B").click()
```

`qgis_client.use_instance(...)` でも以後の宛先を固定できる。ただし固定は
クライアント 1 つにつき 1 つで、`qgis_client` は session で 1 つしかない。
「A 用」「B 用」の fixture を 1 つのテストで両方使うと、後から準備した方の
宛先に揃ってしまう。2 台を交互に操作するときは `instance=` を使う。

固定はテストごとに戻る。テストの中で `use_instance()` した宛先は次のテストに残らず、
module や session の fixture（`spawn_qgis_fixture(yield_client=True)` など）が固定した宛先は、
その fixture を引数か `usefixtures` に書いたテストにだけ効く。ほかのテストの `qgis` は
session の QGIS に届く。`request.getfixturevalue()` で取るだけでは、2 本目のテストからは
宛先が変わらないので、引数に書く。

`spawn_qgis()` で test 内から QGIS を立てる場合は
[pytest の応用 5.](#5-任意のタイミングで-qgis-を立てる-spawn_qgis) を参照。宛先は、呼び出しごとの `instance=` >
`use_instance()` で固定した宛先 > Hub の既定、の順で決まる。

### 同じ label のまま再起動を繰り返す

開発中に「同じ label のまま QGIS を止めて起動し直す」を繰り返してよい。
古いプロセスの接続を Hub がまだ待っている間（grace の間）でも、新しいプロセスは
衝突せず、その label を**引き継いで**登録される。

- `qgis_use_instance` で決めた宛先は、次の順で 1 つを覚える（戻り値の
  `sticky_selector`）：その QGIS の `launch_token` → `QPUPPETEER_WORKER_LABEL` で
  付けた label → `instance_id`。呼ぶたびに Hub がそれを、今つながっている QGIS へ
  引き直す
- label を付けて（launch helper を使わずに）起こした QGIS は、同じ label で起動し
  直せば、`qgis_use_instance` を呼び直さなくても新しい QGIS に届く。launch helper で
  起こした QGIS（起動のたびに `launch_token` が変わる）と、label を付けずに起こした
  QGIS（`instance_id` を覚える）は、起動し直したら `qgis_use_instance` を呼び直す
- 前の QGIS を普通に閉じたあと、次が登録されるまでの間は `instance_not_found`。落ちたり
  強制終了したりしたときは `instance_disconnected` で、60 秒の grace を過ぎても次が
  来なければ `instance_not_found`
- `instance_id` は再起動で必ず変わる（中身に意味のない ID）。コードに書き込まないこと。
- selector 解決順: `launch_token` > `@label` > `label` > `instance_id` >
  project（`pid` では選べない）。
- project は、名前（`roads` / `roads.qgz`）かフルパスで選ぶ。フルパスはフォルダまで同じものだけに
  当たる（Windows では大文字小文字と区切りの違いは問わない）。同じ名前のプロジェクトを 2 台で
  開いているときは、フルパスか label を使う。データベースの中のプロジェクトは、その名前で選ぶ。

### 公式 launch helper と `launch_token`（決定的な相関）

「自分が起動したインスタンスを確実に特定したい」自動化では、素の QGIS を
直接起動せず **公式 launch helper** を使う（[つないだ](#connect-python) Python 環境で動かす）。helper が相関トークンを発番・
env 注入し、stdout に返す:

```bat
python -m qgis_puppeteer.launcher --label A -- qgis-bin.exe --profile qgis-a
:: stdout の最初の 1 行: launch_token=lt-3f9a0c4e7b2d18a65c01
```

コマンドを名前だけで書くと PATH から探す（Windows でも、今のフォルダは探さない）。
helper は token を出してから QGIS を起こし、**QGIS が終わるまで戻らない**（終了コードは
QGIS のもの）。スクリプトから使うなら `--print-token` で token だけを受け取り、QGIS は
自分で起こす（`--print-token` は QGIS を起こさない）:

```python
import os, subprocess, sys

out = subprocess.run([sys.executable, "-m", "qgis_puppeteer.launcher", "--print-token"],
                     capture_output=True, text=True, check=True).stdout
token = out.strip().removeprefix("launch_token=")
env = {**os.environ, "QPUPPETEER_LAUNCH_TOKEN": token, "QPUPPETEER_WORKER_LABEL": "A"}
subprocess.Popen(["qgis-bin.exe", "--profile", "qgis-a"], env=env)
```

この `lt-...` を selector に渡せば、pid 再利用や同時起動に左右されず
**決定的**にそのインスタンスへ到達できる:

```python
info = await client.wait_for_instance(token, timeout_s=30)  # 登録を待つ
await client.call("qgis_list_layers", instance=token)
```

pytest の `spawn_qgis()` も `launch_token` で、自分が起こした QGIS を見分ける。

label も token も無い手動起動では `client.current_max_seq()` → 起動依頼 →
`client.wait_for_new_instance(since_seq)` で拾えるが、確実ではない。同時に起動した
QGIS が重なると取り違えることがある（helper を使うこと）。

### 同時同 label 衝突のポリシー（env で選択）

2 台が**同時に active** な同 label を登録した場合の挙動を起動時 env で選ぶ:

| env | モード | 挙動 |
|---|---|---|
| （無指定） | `reject`（既定） | `label_conflict` で 2 台目を弾く（事故を気づかせる） |
| `QPUPPETEER_WORKER_TAKEOVER=1` | `takeover` | 既に active な QGIS を Hub から外し、新しい QGIS がその label を引き継ぐ（前の QGIS が固まっていても待たずに引き継ぐ。開発中の再起動向け）。外された QGIS はメッセージバーで知らせ、つなぎ直さない |
| `QPUPPETEER_WORKER_LABEL_SUFFIX=1` | `suffix` | `A (2)` 等へ自動 rename して登録（未登録放置を避ける CI 探索向け） |

連続再起動する開発では **label 明示 + `QPUPPETEER_WORKER_TAKEOVER=1`** を推奨。
takeover を既定にしないのは、同時に動いている別の QGIS から label を奪わないため。
引き継がれた QGIS は、あとで動き出しても label を取り返せない。同じ label なら、後から起動した
QGIS が持つ。label を付けない QGIS は、自動の名前が重なっても断られず、`(2)` が付く。

なお Hub は WebSocket の ping/pong で、active な QGIS が応答するかを見ている。
20 秒 pong が無い QGIS は `unresponsive` になる。すぐには切断扱いにしない（QGIS の GUI
スレッドが塞がっているだけのことが多いため）。`unresponsive` が 5 分続くと、
Hub は接続を閉じて切断（grace 60 秒）として扱う。生きていた QGIS は GUI が
空いた時点で再接続する（Troubleshooting「instance が `unresponsive`」参照）。
落ちた（強制終了した）QGIS の接続は OS がすぐ閉じるので、同じ label で起動し直せば、
既定の `reject` でも新しい方が label を引き継ぐ。つながっている QGIS は、忙しくて
`unresponsive` でも label を奪われない。

---

<a id="remote"></a>

## 別の機械・WSL から操作する

QGIS を動かす機械（Windows の VM、別の PC）と操作する側（Claude Desktop の
MCP gateway・pytest・Python スクリプト）の機械が違うとき、または WSL の中から
Windows の QGIS を操作するときの手順。

- Hub はいつも **QGIS と同じ機械**で動かす。別の機械にあってよいのは操作する側だけ。
- ネットワークは **TLS だけ**。つなぐには、QGIS の機械の Hub が書く接続情報の
  ファイル（`remote\hub.json`）が要る。中に token と証明書の指紋が入っている。
- **`remote\hub.json` を渡した相手は、その QGIS に任意の Python を実行させられる。**
  パスワードと同じように扱い、信頼できる相手と機械にだけ写す。写した先でも
  本人だけが読めるようにする（POSIX なら `chmod 600`）。漏れたら
  [作り直す](#token-と鍵を作り直す)。
- 別の機械の QGIS を操作する側から起こすことは、まだできない。QGIS の機械で QGIS を
  起こしておき、pytest は [dev モード](#6-dev-モード既存-qgis-に相乗り) で走らせる。
- スクリーンショットの保存先などのパスは、QGIS の機械のパスになる（QGIS が自分の
  機械に書く）。MCP の `qgis_render_map` も画像を結果に添えず、`inline_image` に理由を返す
  （`remote\hub.json` でつないだとき）。画像は共有フォルダなどで QGIS の機械から写して見る。

### 1. QGIS の機械で Hub を起こす

QGIS を起こす前に（動いていれば全部閉じてから）、QGIS 付属の Python でプラグインの
フォルダの `_hub_bootstrap.py` を走らせる。QGIS のフォルダとプロファイルは自分の
ものに置き換える:

```bat
"C:\Program Files\QGIS 3.34.6\bin\python-qgis-ltr.bat" "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_puppeteer\_hub_bootstrap.py" --listen 0.0.0.0:9876
```

- `python-qgis-ltr.bat -m qgis_puppeteer.hub` では起きない（bat が `PYTHONPATH` を
  消すので、QGIS の Python から `qgis_puppeteer` が見えない）。
- `--listen` には IP とポートを書く。`0.0.0.0` ならすべての IPv4 のアドレスで、自機の
  アドレス（`192.168.1.20:9876` など）ならそこだけで待つ。ポートは固定で、起こし直しても
  変わらないので、写したファイルはそのまま使える。
- 初めて起こすときは token・証明書・鍵を作るので数秒かかる。起きると、ウィンドウと
  Hub ファイルの隣の `hub.log` に次のように出る:

  ```text
  Hub listening for network clients on 0.0.0.0:9876 (TLS, certificate ED:1E:E2:...)
  Network Hub file (copy it to the client machine): C:\Users\<名前>\AppData\Local\qgis_puppeteer\remote\hub.json
  ```

- この Hub は既定の Hub ファイルも書くので、あとで起こした QGIS は自分で Hub を
  起こさずに、この Hub につなぐ。idle になっても止まらない。止めるときはウィンドウで
  Ctrl+C。
- 先に QGIS が自分の Hub を起こしていると、「A live Hub already uses ...」と出して
  終わる（終了コード 3）。QGIS と、Hub につないでいる Claude・スクリプトを全部閉じ、
  その Hub が止まってから（最後の接続が切れて 30 秒）起こし直す。
- ファイアウォール：初めて待ち受けるとき、Windows が QGIS の `python.exe` の通信を
  許すかを聞くので、使うネットワークで許可する。聞かれなかったときは、管理者の
  PowerShell で受信の規則を足す:

  ```powershell
  New-NetFirewallRule -DisplayName "qgis-puppeteer Hub" -Direction Inbound -Protocol TCP -LocalPort 9876 -Action Allow -Profile Private
  ```

### 2. QGIS を起こす

いつもどおり起こす。プラグインは既定の Hub ファイルを読んで、1 の Hub につなぐ。

### 3. 操作する機械に `remote\hub.json` を写して指す

写し方は問わない（共有フォルダ、`scp` など）。写した先を `QPUPPETEER_HUB_FILE` で指す:

- **Claude Desktop**: `claude_desktop_config.json` の gateway の `env` に
  `"QPUPPETEER_HUB_FILE": "C:\\Users\\<名前>\\qgis-vm-hub.json"`。操作する側の機械に QGIS が
  無ければ、プラグインのフォルダ `qgis_puppeteer` を写し、そこの Python（3.9 以上、ほかに
  入れるものは無い）で起こす:
  ```json
  "command": "python",
  "args": ["-I", "C:\\Users\\<名前>\\qgis_puppeteer\\_mcp_bootstrap.py"]
  ```
- **Python スクリプト**: `AutomationClient(hub_file=r"C:\Users\<名前>\qgis-vm-hub.json")`、
  または環境変数。QGIS が無ければ、写したフォルダの `for_python/qgis_puppeteer_setup.py` で
  [環境をつなぐ](#connect-python)
- **pytest**: 同じように環境をつなぎ、環境変数を立てて dev モードで走らせる:

  ```bash
  export QPUPPETEER_HUB_FILE=~/qgis-vm-hub.json
  export QPUPPETEER_E2E_USE_RUNNING_QGIS=1
  pytest test_e2e/
  ```

つなぐ側は、Hub の証明書がファイルの指紋（`tls.fingerprint_sha256`）と合うことを
確かめてから挨拶する。合わなければ何も頼まずに切る
（[`HubAuthError`](#hubautherror)）。

### 4. ファイルのアドレスで届かないとき

`remote\hub.json` の `addresses` は Hub が見つけた自機のアドレス（`0.0.0.0` なら
ループバック以外の IPv4）で、つなぐ側は上から順に試す。VM の NAT のポート転送の先
など、Hub の知らない宛先でしか届かないときは、token と指紋はファイルのものを
使ったまま、宛先だけを変える:

- ファイルの `addresses` を書き換える（Claude Desktop の gateway はこれで）
- `AutomationClient(hub_file=..., address="host:port")`
- pytest の `--qgis-hub-address=host:port`（dev モードだけ）

### token と鍵を作り直す

`--rotate` を付けて Hub を起こし直し、`remote\hub.json` を写し直す。古いファイルでは
つながらなくなる（指紋が合わない）。token・証明書・鍵・`hub.json` の置き場所を
変えるときは `--remote-dir <フォルダ>`。

token・証明書・鍵のどれかが読めない・壊れているときは、Hub は作り直さずに起動をやめる
（黙って作り直すと、写した `hub.json` が全部使えなくなるため）。ファイルを戻すか、`--rotate` を
付けて作り直す。

### WSL から

WSL の中の pytest・スクリプト・MCP gateway から Windows の QGIS を操作するときも、
Windows で 1 の `--listen` の Hub を起こし、その `remote\hub.json` を指す。写さずに
`/mnt/c` から直接指してもよい:

```bash
export QPUPPETEER_HUB_FILE=/mnt/c/Users/<名前>/AppData/Local/qgis_puppeteer/remote/hub.json
```

プラグインのフォルダも、写さずに `/mnt/c` から使える。WSL の中の環境は次でつなぐ（gateway なら
`python3 -I <フォルダ>/_mcp_bootstrap.py` を Claude に登録する）:

```bash
python -I "/mnt/c/Users/<名前>/AppData/Roaming/QGIS/QGIS3/profiles/default/python/plugins/qgis_puppeteer/for_python/qgis_puppeteer_setup.py"
```

- WSL の既定のネットワーク（NAT モード）では、WSL から Windows の 127.0.0.1 に
  届かないので、`--listen` の Hub が要る。ファイルのアドレスで届かなければ、WSL から
  見た Windows のアドレス（`ip route show default` の `via` の後ろ）を
  `--qgis-hub-address` / `address=` で渡す。WSL の仮想のネットワークは、
  ファイアウォールでパブリックのネットワークとして扱われることがある。
- mirrored モード（`.wslconfig` の `networkingMode=mirrored`）では WSL の 127.0.0.1 が
  Windows に届くので、`--listen` の Hub を起こさずに、Windows の既定の Hub ファイルを
  直接指してもよい:

  ```bash
  export QPUPPETEER_HUB_FILE=/mnt/c/Users/<名前>/AppData/Local/qgis_puppeteer/hub.json
  ```

  このファイルの token は Hub が起きるたびに変わるが、毎回同じ場所に書かれるので
  指し直さなくてよい。
- WSL の pytest は Windows の QGIS を起こせないので、dev モードで走らせる。

<a id="permissions"></a>

## Python 実行の許可と信頼モード

`qgis_execute_python` は QGIS 内で任意の Python コードを実行するため、
**3-tier 権限システム** で保護されている:

| Tier | 挙動 |
|---|---|
| **whitelist** | whitelist に入っているコードと**文字列が一致する**もの（前後の空白は無視）→ 即実行。whitelist は既定では空 |
| **session** | `qgis_execute_with_permission` に `session` を渡して実行したのと同じコード（その QGIS が動いている間）→ 即実行 |
| **confirm** | 上記以外 → **実行せず** `requires_confirmation` と危険度分析を返す |

コードの意味を見て安全なものを通す仕組みではない。一致を見るのはコードの文字列だけで、
1 文字でも違えば別のコードとして扱う。返す危険度（`risk_level`）は人が判断するための
目安で、`safe` は「知っている読み取りの書き方だけでできていて、終わると分かる」ことを表す
（`while`、大きくなりうる計算、地物やレイヤの一覧を重ねて回すループ、添字への代入、
import したモジュールの関数などがあれば `safe` にしない）。

この確認は `qgis_execute_python` だけのもの。画面の操作（`qgis_press_key` など）でも、QGIS の
Python コンソールに打てばコードは動くので、つないだ相手に何もさせない仕切りにはならない。

confirm は「QGIS 側で止めて人に聞く」仕組みではない。**QGIS に確認 UI は無く**、
`qgis_execute_python` は実行せずに `requires_confirmation: true` と危険度分析を
返して終わる。そこから先は呼び出し側の役目になる:

- **Claude（MCP）**: 内容をユーザーに示して承認を取り、`qgis_execute_with_permission`
  に `once`（この 1 回だけ）か `session`（この QGIS が動いている間）を渡して再実行する。
  **`always` は MCP からは選べない** — ホワイトリストへの永続追加は人間の操作に限る。
- **pytest**: `qgis.execute_python(...)` が `ConfirmationRequiredError` を投げる。
  ただし pytest が起こす QGIS は信頼モード（下）なので、普段は出ない
- **スクリプト（`AutomationClient.call`）**: 例外にはならない。`success: False` と
  `requires_confirmation: True` の dict が**そのまま返る**ので、戻り値を確かめる。
  実行してよければ `qgis_execute_with_permission` で実行し直す。呼び出し元が本人の
  コードである前提なので、`always` も使える:

  ```python
  result = await client.call("qgis_execute_python", {"code": code})
  if result.get("requires_confirmation"):
      result = await client.call(
          "qgis_execute_with_permission",
          {"code": code, "permission": "once"},  # once / session / always
      )
  ```

つまり、実際に人へ確認を出しているのは **MCP クライアント側の承認 UI**（Claude Code
なら呼び出しごとの確認）であり、qgis-puppeteer 自身は「何を実行しようとしているか」を
判断材料として返すところまでを担う。

`always` を選んだコードは whitelist のファイルに書き足され、次からは確認なしで実行される。
ファイルは利用者ごとに 1 つで、どの版の QGIS・どのプロファイルからも同じものを使う:

| OS | 場所 |
|---|---|
| Windows | `%LOCALAPPDATA%\qgis_puppeteer\whitelist.json` |
| macOS | `~/Library/Application Support/qgis_puppeteer/whitelist.json` |
| Linux | `$XDG_DATA_HOME/qgis_puppeteer/whitelist.json`（無ければ `~/.local/share/` の下） |

中身は次の形で、手で編集してもよい（次の実行から効く）:

```json
{"always_allowed": ["print(QgsProject.instance().fileName())"]}
```

読めないファイル（JSON の書き間違いなど）は使わず、上書きもしない。理由は QGIS の Python の
ログに出る。`always` を選んだのにファイルに残せなかったときは、コードは実行し、結果の
`whitelist_error` に理由を入れる（許可はその QGIS が動いている間だけ続く）。

以前の版の `.claude/qgis_whitelist.json` は読まない。続けて使うなら、中身を確かめてから
上の場所へ写す。

今の whitelist の中身は `qgis_get_whitelist` で確かめられる（下）。

### 信頼モード（CI / E2E 向け）

QGIS 起動時に env を立てると confirm ステップが skip される:

```bat
set QPUPPETEER_TRUSTED_MODE=1
start qgis-bin.exe
```

pytest-qgis-puppeteer の fixture は subprocess 起動時に自動でこの env を
立てるので、E2E テストでは設定不要。

> **セキュリティ警告**: 信頼モードは「pytest が spawn した subprocess に
> 限る」想定。ユーザー / システムスコープで永続的に設定すると、Claude Desktop
> 経由の任意コード実行が confirm 無しで通ってしまう。

### 監査ログ

信頼モードで確認なしに走ったコードは、先頭 200 文字が QGIS の `QgsMessageLog` に
残る。ログパネルの「QGIS Puppeteer」タブに `[trusted mode] exec: ...` として出る。
pytest では、失敗したテストの診断バンドルの `qgis_messages.jsonl` に、他の
メッセージと並んで残る。失敗解析・セキュリティレビュー用。

重さは `none`（QGIS の NoLevel）で、`min_level` の判定には掛からない。
`qgis_fail_on_message_level = info` でも、execute_python でテストは落ちない。
`get_recent_messages()` を `min_level` を付けずに呼ぶと、この記録も返る。

### 既存の whitelist を確認・session を破棄

```python
# 一覧
result = await client.call("qgis_get_whitelist")

# session に追加された分をクリア
await client.call("qgis_clear_session_permissions")
```

---

<a id="ini-reference"></a>

## ini 設定・CLI オプション・marker（pytest）

pytest-qgis-puppeteer の設定は `pyproject.toml` の `[tool.pytest.ini_options]`
（または `pytest.ini`）に書く。`pytest --help` の `[pytest] ini-options` と
`qgis-puppeteer E2E options` にも同じ一覧が出る。

### QGIS の起動

この 4 つは CLI 引数・環境変数でも渡せる。効く順は
**CLI 引数 > 環境変数 > `qgis_environments.toml` の env > ini**。

| ini | CLI 引数 | 環境変数 | 用途 |
|---|---|---|---|
| `qgis_bin` | `--qgis-bin` | `QPUPPETEER_QGIS_BIN` | QGIS の実行ファイル（`qgis-ltr-bin.exe` / `qgis-bin.exe`） |
| `qgis_args` | `--qgis-args` | `QPUPPETEER_QGIS_ARGS` | QGIS に渡す追加の引数。`pyproject.toml` ではリスト、`pytest.ini`・CLI 引数・環境変数は shell と同じ書き方の 1 つの文字列（`--profile test`）。Windows では、CLI 引数と環境変数の `\` はそのままの字（`C:\data\a.qgz` と書ける。空白を含むなら `"` で囲む）。`pytest.ini` では pytest が `\` を消すので、`C:/data/a.qgz` か `C:\\data\\a.qgz` と書く。`--qgis-args=""` は「引数なし」で、ini の値を消す |
| `qgis_command` | `--qgis-command` | `QPUPPETEER_QGIS_COMMAND` | QGIS を起動するコマンド全体。あれば `qgis_bin` と `qgis_args` の代わりに使う（[独自の launcher](#1-ホストアプリ独自の-launcher-を使いたい場合)） |
| `qgis_python` | `--qgis-python` | `QPUPPETEER_QGIS_PYTHON` | Hub を起こす QGIS 付属の Python launcher（`python-qgis-ltr.bat` / `python-qgis.bat`）。未指定なら `qgis_bin` の隣、次に `OSGEO4W_ROOT/bin` から探す（[見つからないとき](#qgis_python-が見つからないpytest)） |

| ini | 既定 | 用途 |
|---|---|---|
| `qgis_startup_timeout` | `60` | QGIS が Hub に登録して呼び出しに答えるまで待つ秒数（0 より大きい数）。重いプロジェクトを開くなら伸ばす（[届かないとき](#did-not-register-to-hub-and-answer-a-command-within-nspytest)） |

入・切の ini（`true` / `false` のもの）は `yes` / `no`、`on` / `off`、`1` / `0` でもよい。
ini・CLI 引数・環境変数・marker の値の書き間違いは、テストを回す前にエラーで止める。

### 失敗時の診断

| ini | 既定 | 用途 |
|---|---|---|
| `qgis_diag_dir` | `outputs/diagnostics` | [診断バンドル](#2-失敗時の診断バンドル)の出力先。`qgis_environments.toml` の env で動くときは、最後のフォルダの前に env 名が入る（`outputs/<env 名>/diagnostics`） |
| `qgis_diag_capture_screenshots` | `true` | 呼び出しのたびにキャンバスを撮り、失敗したテストの診断バンドルに入れる。`false` で撮らない |

### テストの判定

| ini | 既定 | 用途 |
|---|---|---|
| `qgis_fail_on_uncaught_exception` | `true` | テスト中に QGIS 内で誰にも捕まらなかった Python 例外（Qt の slot 内のものなど）があれば、テストを落とす（[誰にも捕まらなかった Python 例外](#uncaught-exceptions)） |
| `qgis_fail_on_message_level` | 空（見ない） | QgsMessageLog（メッセージバーを含む）にこの重さ以上のメッセージが出たら、テストを落とす。`info` / `warning` / `critical`（[pytest で落とす](#pytest-で落とすopt-in)） |
| `qgis_message_allowlist` | なし | `qgis_fail_on_message_level` で無視するメッセージ。1 行に 1 つ、メッセージを探す正規表現か `<tag>::<正規表現>`。`#` で始まる行はコメント |
| `qgis_leftover_fail` | なし | テストのあとに残っていてはいけない状態。残っていればテストを error にする。項目: `dialogs` `popup` `editing` `editing_modified` `map_tool` `selection` `layer_tree` `layers` `active_layer` `project_dirty` `message_bar`（[残った状態の検査](#leftover-state)） |
| `qgis_leftover_warn` | なし | `qgis_leftover_fail` と同じ項目で、警告（`QgisLeftoverWarning`）だけ出す |
| `qgis_auto_fresh_after_failure` | `false` | テストが失敗したあと、`true` なら次のテストを新しい QGIS で動かす（`fresh_qgis` と同じ。dev モードでは次のテストが skip される）。`session` なら、次に `qgis` を使うテストの前に session の QGIS を起こし直す（[失敗の後に起こし直す](#失敗の後に-qgis-を起こし直す-qgis_auto_fresh_after_failure)） |

### CLI 引数だけのもの

| CLI 引数 | 用途 |
|---|---|
| `--qgis-env` | `qgis_environments.toml` の env を選ぶ。`--qgis-env=NAME` / `--qgis-env=A,B`（順に回す）/ `--qgis-env=all`（[Test Environments](#3-test-environments複数-qgis-構成の宣言的切替)） |
| `--qgis-list-envs` | `qgis_environments.toml` の env を一覧して終わる |
| `--qgis-hub-address` | dev モードで使う Hub のアドレス。Hub ファイルに書いてあるものの代わりに使う |
| `--qgis-env-strict` | `--qgis-env=A,B` / `--qgis-env=all` のとき、テストが 1 つも集まらなかった env を失敗として数える |

### marker

| marker | 用途 |
|---|---|
| `@pytest.mark.qgis_env(*names)` | テストを `qgis_environments.toml` の env に割り当てる。印を付けたテストは `--qgis-env` で選んだ env でだけ動く。印の無いテストは、`strategy = "named"` ならどの env でも動く（[Test Environments](#3-test-environments複数-qgis-構成の宣言的切替)） |
| `@pytest.mark.fresh_qgis(args=[...], env={...}, register_timeout_s=...)` | そのテストだけ新しい QGIS を起こして動かす（[`fresh_qgis`](#4-テスト中だけ-qgis-を再起動する-pytestmarkfresh_qgis)） |
| `@pytest.mark.qgis_restart_before` | そのテストの前に session の QGIS を起こし直す。`fresh_qgis` のテスト、dev モード、`qgis_process` を上書きしたときは効かない |
| `@pytest.mark.qgis_allow_message(pattern=None, *, tag=None, source=None)` | そのテストでは、当てはまるメッセージを `qgis_fail_on_message_level` で見ない（[pytest で落とす](#pytest-で落とすopt-in)） |
| `@pytest.mark.qgis_leftover_expected(*items, reason=None)` | そのテストが残すと分かっている状態の項目を、`qgis_leftover_fail` / `qgis_leftover_warn` で知らせない。どれも残らなければ `QgisLeftoverWarning` で知らせる |

---

<a id="mcp-tools"></a>

## MCP ツール一覧

Claude Desktop などの MCP クライアントから使えるツール。`qgis_list_instances` /
`qgis_use_instance` と `qgis_record_*` 以外は `instance` 引数で宛先の QGIS を選べる。
省くと `qgis_use_instance` で選んだ QGIS に送る（選んでいなければ Hub が決める。
QGIS が複数あると `instance_ambiguous`）。

| 分類 | ツール | 内容 |
|---|---|---|
| QGIS の選択（[複数の QGIS](#multi-instance)） | `qgis_list_instances` | QGIS インスタンスの一覧（切断直後のものも含む） |
| | `qgis_use_instance` | 以後のツール呼び出しの宛先を決める |
| | `qgis_wait_ready` | QGIS が呼び出しを処理できるようになるまで待つ |
| レイヤ・選択 | `qgis_list_layers` | プロジェクトのレイヤ一覧 |
| | `qgis_get_layer_info` | レイヤのメタデータ |
| | `qgis_select_features` | 式（QGIS の式構文）に当てはまるフィーチャを選択する。式の書き間違いや無い項目名は `invalid_expression` |
| | `qgis_get_selected_features` | 選択中のフィーチャの属性（最大 `limit` 件） |
| | （共通） | `layer_name` は名前でもレイヤ ID でもよい。同じ名前のレイヤが複数あれば `layer_ambiguous`（`candidates` に ID）。`source` と `error` のパスワードと API キーは除いて返す（URL のパスに埋め込まれたキーは見分けられない） |
| キャンバス（[操作](#map-canvas-input)） | `qgis_get_canvas_extent` / `qgis_set_canvas_extent` | キャンバスの範囲を読む / 決める |
| | `qgis_canvas_mouse` | キャンバスにマウスの操作を送る（マップツールが受ける） |
| | `qgis_press_key` | キーを押す（キャンバスや部品へ） |
| 画像 | `qgis_screenshot` | キャンバスに今映っている画像を保存する |
| | `qgis_render_map` | 範囲・CRS・サイズ・DPI・レイヤを決めて地図を PNG に描く（[画像スナップショット](#map-image-snapshot)） |
| UI（[Selector](#selector-リファレンス)） | `qgis_snapshot_ui` | UI の widget ツリーを JSON で返す |
| | `qgis_click_widget` | widget をクリックする |
| | `qgis_fill` / `qgis_select` / `qgis_check` / `qgis_uncheck` | 人の代わりに値を入れる・選ぶ・チェックを付け外す（`cell` で表・ツリーの行のチェック）。Locator の同名のメソッドと 1 対 1 |
| | `qgis_blur` | 欄を離れる（`qgis_fill(commit=false)` のあと） |
| | `qgis_set_value` | プログラムから値を入れる（前提を作るとき専用。アプリは人が操作したときのようには反応しない） |
| | `qgis_read_rows` | 表・ツリー・リストの行を読む（snapshot の 100 行の上限なし。`cell` で 1 つのセル） |
| | `qgis_close_widget` | widget の窓を、人が × を押したときと同じく閉じる |
| | `qgis_inspect_widget` | 部品の状態（在るか、見えるか、有効か、モーダルに隠れていないか、操作できるか）と値を待たずに読む |
| | `qgis_wait_for` | widget が見える・押せるようになる、文字や値が変わる、モーダルの窓やポップアップのメニューが出る・閉じる、を待つ（[MCP の操作記録](#mcp-recording) に pytest での書き方） |
| ダイアログ（[Dialog handler](#dialog-handler)） | `qgis_register_dialog_handler` | モーダルの窓が出たときの自動の答えを登録する |
| | `qgis_unregister_dialog_handler` / `qgis_list_dialog_handlers` / `qgis_clear_dialog_handlers` | 名前で外す / 一覧 / 全部外す |
| Python（[Python 実行の許可](#permissions)） | `qgis_execute_python` | ホワイトリストで許された Python コードを QGIS 内で実行する |
| | `qgis_execute_with_permission` | ユーザーの許可を付けて Python コードを実行する |
| | `qgis_get_whitelist` / `qgis_clear_session_permissions` | ホワイトリストを読む / この session で与えた許可を消す |
| 画面の裏で起きたこと | `qgis_get_recent_exceptions` / `qgis_clear_recent_exceptions` | 誰にも捕まらなかった Python 例外を読む / 記録を消す（[誰にも捕まらなかった Python 例外](#uncaught-exceptions)） |
| | `qgis_get_recent_messages` / `qgis_clear_recent_messages` | QgsMessageLog のメッセージを読む / 記録を消す（[QgsMessageLog](#message-log)） |
| | `qgis_get_leftover_state` | 作業のあとに確かめたい状態を 1 回で読む（[残った状態の検査](#leftover-state)） |
| 操作の記録（[MCP の操作記録](#mcp-recording)） | `qgis_record_start` / `qgis_record_step` / `qgis_record_stop` | ツール呼び出しを JSONL に記録する / 区切りを付ける / 止める |

QGIS の選択と操作の記録の 6 つと `qgis_wait_for` 以外は、QGIS 側のコマンドとしても同じ名前で呼べる
（Python スクリプトの `await client.call("qgis_list_layers")`）。QGIS 側のコマンドには
ほかに、MCP には出していない [`test.signal_spy_*` / `test.wait_for_signal`](#signal-spy--wait_for_signal) がある。

---

<a id="qgis-methods"></a>

## `qgis` fixture のメソッド一覧

pytest の `qgis` fixture は、同期のメソッドで QGIS を操作する。多くのメソッドは
同じ名前の QGIS 側のコマンドを呼ぶ（`click_widget` → `qgis_click_widget`）。
QGIS を操作するメソッドは `instance=` で宛先の QGIS を選べる。省くと `use_instance()` で
選んだ QGIS に送る（選んでいなければ Hub が決める）。

| 分類 | メソッド | 内容 |
|---|---|---|
| 呼び出し | `call(command, params=None, *, timeout_s=None)` | QGIS 側のコマンドを名前で呼ぶ。下のメソッドが無いコマンドもこれで呼べる。`success: false` の結果もそのまま返す（下のメソッドは例外にする）。`timeout_s` は応答を待つ秒数（既定 30） |
| | `step(name)` | `with` の中の呼び出しを、操作記録（`actions.jsonl`）の 1 つのステップにまとめる |
| | `unrecorded()` | `with` の中の呼び出しを操作記録に残さない（テストの操作ではない呼び出し用） |
| 宛先と待ち合わせ（[複数の QGIS](#multi-instance)） | `list_instances()` | Hub に登録している QGIS の一覧 |
| | `use_instance(instance_id)` / `get_default_instance()` | 以後の宛先を決める（`None` で戻す） / 今の宛先を読む |
| | `wait_for_worker()` | QGIS が 1 つ以上登録するまで待つ |
| | `wait_for_ready(selector=None, *, require_project=False, on_poll=None)` | QGIS が呼び出しを処理できるようになるまで待ち、`instance_id` を返す。`on_poll` は待つ間、次を待つ前に毎回呼ばれ、例外を上げると待ちを打ち切れる（起こしたプロセスが失敗して終わった、など） |
| | `wait_for_project_loaded()` | プロジェクトが読み込まれてレイヤが取れるようになるまで待つ |
| | `list_rejected()` | Hub が断った QGIS の登録 |
| | `abandon_launch(launch_token)` | この `launch_token` で起こした QGIS をもう待たない、と Hub に知らせる |
| UI（[Locator API](#locator-api)） | `locator(selector)` | widget を指す `Locator` を作る。ふだんの UI 操作はこちら |
| | `snapshot_ui()` | UI の widget ツリー |
| | `click_widget(selector)` / `fill(selector, value)` / `select` / `check` / `uncheck` / `set_value` | クリックする / 値を入れる（Locator と同じ名前） |
| | `blur(selector)` | 欄を離れる |
| | `read_rows(selector)` | 表・ツリー・リストの行を読む（[表の行を全部読む](#表の行を全部読むread_rows)） |
| | `close_widget(selector)` | widget の窓を × と同じく閉じる |
| | `inspect_widget(selector)` | 部品の状態（見えているか、有効か、操作できるか…）と値を読む |
| | `wait_for_widget(selector, *, visible=True)` | widget が見える（見えない）ようになるまで待つ |
| | `wait_for_modal(title_contains)` / `wait_for_modal_closed()` | モーダルの窓が出る / 閉じるまで待つ（[窓を待つ](#窓ダイアログを待つ)） |
| | `wait_for_popup(title_contains)` / `wait_for_popup_closed()` | ポップアップのメニューが出る / 閉じるまで待つ（[ポップアップのメニュー](#ポップアップのメニューqmenuexec)） |
| ダイアログ（[Dialog handler](#dialog-handler)） | `register_dialog_handler(predicate, *, action, button, once, name, persist)` | モーダルの窓・ポップアップに自動で答える handler を登録し、その名前を返す（`name` を省くと自動で付く） |
| | `dialog_handler(predicate, ...)` | `with` の間だけ handler を登録する |
| | `unregister_dialog_handler(name)` / `list_dialog_handlers()` | 名前で外す / 一覧 |
| キャンバス（[操作](#map-canvas-input)） | `canvas(selector=None, *, crs=None)` | キャンバスを操作する道具（`Canvas`）。ふだんのマウスとキーの操作はこちら |
| | `canvas_mouse(action, point)` / `press_key(key, *, target)` | マウスの操作 / キーを送る（`target` は `"canvas"`（既定）/ `"focus"` / selector） |
| | `get_canvas_extent()` / `set_canvas_extent(xmin, ymin, xmax, ymax)` | キャンバスの範囲を読む / 決める |
| 画像 | `screenshot()` | キャンバスに今映っている画像を保存する |
| | `render_map(..., timeout_s=None)` | 条件を決めて地図を PNG に描く（[画像スナップショット](#map-image-snapshot)） |
| レイヤ・選択 | `list_layers()` / `get_layer_info(layer_name)` | レイヤ一覧 / レイヤのメタデータ |
| | `select_features(layer_name, expression)` / `get_selected_features(layer_name)` | 式でフィーチャを選択する / 選択中のフィーチャを読む |
| Python | `execute_python(code, *, timeout_s=None)` | QGIS 内でコードを実行し、コードが `_result` に入れた値を返す。コードの例外は `WorkerCodeError` になる |
| | `execute_python_detailed(code, *, timeout_s=None)` | 同じく実行し、成否・標準出力・traceback を持つ `ExecResult` を返す（失敗しても例外にしない。例外の文は `message`） |
| signal（[Signal spy](#signal-spy--wait_for_signal)） | `signal_spy_start(selector, signal_name)` / `signal_spy_get_emissions(spy_id)` / `signal_spy_count(spy_id)` / `signal_spy_stop(spy_id)` | widget の signal の発火を記録する / 読む / 数える / やめる |
| | `wait_for_signal(selector, signal_name)` | signal が発火するまで待つ |
| 画面の裏で起きたこと | `get_recent_exceptions()` / `clear_recent_exceptions()` | 誰にも捕まらなかった Python 例外を読む / 記録を消す（[手動 API](#手動-api)） |
| | `get_recent_messages()` / `clear_recent_messages()` | QgsMessageLog のメッセージを読む / 記録を消す（[手動 API / MCP](#手動-api--mcp)） |
| 操作記録 | `set_recorder(recorder)` / `get_recorder()` | 呼び出しの記録先を付け替える / 読む。ふつうは plugin が付けるので触らない |
| 接続 | `connect()` / `close()` | Hub に繋ぐ / 切る。`qgis` fixture では plugin が済ませている |

Python スクリプトで使う `AutomationClient`（async）は、接続・一覧・待ち合わせの
メソッドだけを持つ: `connect()` / `close()`（`async with` でも使える）、`call()`、
`list_instances(include_disconnected=False)`、`wait_for_ready()`、`wait_for_instance()`、
`wait_for_new_instance()`、`current_max_seq()`、`list_rejected()`、`abandon_launch()`。
QGIS の操作は `await client.call("qgis_list_layers")` のように、
[MCP ツール一覧](#mcp-tools) と同じ名前のコマンドで送る。

---

## 環境変数リファレンス

### Hub 接続関連

| 変数 | 既定 | 用途 |
|---|---|---|
| `QPUPPETEER_HUB_FILE` | 下の「既定の場所」 | Hub ファイルの場所。Hub はここに書き、QGIS プラグイン・MCP gateway・`AutomationClient`・pytest はここを読む |

Hub は待ち受けを始めると、そのアドレス（`127.0.0.1:<ポート>`。ポートは OS が
選ぶ）・起動ごとに変わる token・pid を **Hub ファイル** に書き、止まるときに消す。
Hub につなぐ側は、つなぐたびにこのファイルを読む。ファイルは本人だけが読める
（Windows は既定の ACL、POSIX は 0600）。

既定の場所:

- Windows: `%LOCALAPPDATA%\qgis_puppeteer\hub.json`
- それ以外: `$XDG_RUNTIME_DIR/qgis_puppeteer/hub.json`。`XDG_RUNTIME_DIR` が無ければ
  `/run/user/<uid>/qgis_puppeteer/hub.json`（そのフォルダがあって自分のものなら）、
  それも無ければ `~/.local/state/qgis_puppeteer/hub.json`

動いている Hub の Hub ファイルを消しても、Hub が数秒で書き直す。

同じフォルダに、Hub のログ `hub.log`、プラグインが Hub を起こすときのロック
`hub.json.lock`、起こした Hub の標準出力・標準エラー `hub.spawn.log` ができる。

QGIS プラグインは、`QPUPPETEER_HUB_FILE` が**立っていると Hub を自分では起動しない**。
そのファイルを書く Hub に繋ぐだけで、Hub が無ければ現れるまで繋ぎ直し続ける。
pytest の fixture のように、Hub を別に起こす使い方のための動きである。
立っていなければ既定の Hub ファイルを見て、生きた Hub が無ければ自分で起こす。

- **`QPUPPETEER_HUB_FILE` をシェルやユーザーの環境変数に常に立てておくと、
  QGIS を普通に起動しても Hub が起きない。** Hub ファイルを動かしたいだけなら、
  その Hub を先に起こしてから QGIS を起動する。
- Claude Desktop などの MCP gateway を別の Hub に向けるときは、gateway の env
  （`claude_desktop_config.json` の `env`）に、その Hub の `QPUPPETEER_HUB_FILE` を立てる。

#### 別の機械からつなぐ（`--listen`）

QGIS の機械で `--listen` を付けて起こした Hub は、ネットワーク用の Hub ファイル
（`remote\hub.json`）も書く。操作する機械ではそれを写し、`QPUPPETEER_HUB_FILE` で
指す。手順は [別の機械・WSL から操作する](#remote)。

### Worker 関連

| 変数 | 既定 | 用途 |
|---|---|---|
| `QPUPPETEER_WORKER_LABEL` | — | self-reported label（安定ロール名）。空なら Hub が自動採番 |
| `QPUPPETEER_LAUNCH_TOKEN` | — | 公式 launch helper が注入する相関トークン。通常は手で設定せず `python -m qgis_puppeteer.launcher` 経由 |
| `QPUPPETEER_CLOSE_IF_UNREGISTERED` | unset | `1` で、Hub に一度も登録できずに断られた QGIS が自分で閉じる。pytest が自分の起こす QGIS に付ける。手では設定しない |
| `QPUPPETEER_WORKER_TAKEOVER` | unset | `1` で同時同 label 衝突時に既存 active を奪取（連続再起動の開発ループ向け） |
| `QPUPPETEER_WORKER_LABEL_SUFFIX` | unset | `1` で同時同 label 衝突時に `A (2)` 等へ自動 rename |
| `QPUPPETEER_HUB_PYTHON` | — | Hub spawn 用 Python launcher を明示指定（自動検出失敗時） |
| `QPUPPETEER_HUB_LOG_FILE` | Hub ファイルの隣の `hub.spawn.log` | Hub subprocess の stdout/stderr 出力先 |

### 信頼 / テスト関連

QGIS 側（プラグインの中）で読む変数。QGIS を起こすときの環境に立てる。pytest が起こす
QGIS（session の QGIS・`fresh_qgis`・`spawn_qgis()`）には、立っていなければどちらも
`1` が付く。

| 変数 | 既定 | 用途 |
|---|---|---|
| `QPUPPETEER_TRUSTED_MODE` | unset | `1` で `execute_python` の confirm を skip |
| `QPUPPETEER_ALLOW_TEST_HANDLERS` | unset | `1` で `test.*` namespace への handler 登録を許可 |
| `QPUPPETEER_QT_DIALOGS` | unset | `1` / `true` / `yes` / `on` で、OS のファイルダイアログの代わりに Qt のダイアログ（`QFileDialog`）を使う。launch token の付いた QGIS（pytest や `python -m qgis_puppeteer.launcher` が起こしたもの）でだけ効く。人が普通に起こした QGIS は変わらない（[ネイティブのファイルダイアログ](#ネイティブのファイルダイアログ)） |

### pytest-qgis-puppeteer 固有

| 変数 | 用途 |
|---|---|
| `QPUPPETEER_QGIS_BIN` | QGIS の実行ファイル（`qgis-ltr-bin.exe` / `qgis-bin.exe`）のパス（`qgis_command` 未指定時） |
| `QPUPPETEER_QGIS_COMMAND` | QGIS 起動コマンド全体（host 独自 launcher 用） |
| `QPUPPETEER_QGIS_PYTHON` | QGIS 同梱 Python launcher（未指定なら `qgis_bin` の隣、次に `OSGEO4W_ROOT/bin` から探す） |
| `QPUPPETEER_QGIS_ARGS` | 追加引数（shell-style） |
| `QPUPPETEER_E2E_USE_RUNNING_QGIS` | `1` で既存 QGIS に相乗り（dev モード）。`0` で切る。ほかの書き方は [6.](#6-dev-モード既存-qgis-に相乗り) |
| `QPUPPETEER_META_CHILD` | `--qgis-env=all` / `--qgis-env=A,B` の meta-parent から起動された子 invocation で `1` がセットされる（読み取り専用 signal） |

### MCP gateway

| 変数 | 既定 | 用途 |
|---|---|---|
| `QPUPPETEER_LOG_LEVEL` | `INFO` | gateway のログ（stderr と `gateway.log`）のレベル。`DEBUG` / `INFO` / `WARNING` など。Hub と QGIS 側のログには効かない |
| `QPUPPETEER_GATEWAY_LOG` | `<TEMP>/qgis_puppeteer/gateway.log` | gateway のログファイル |
| `QPUPPETEER_MCP_RECORD` | unset | `1` で起動時から操作を記録する（[MCP の操作記録](#mcp-recording)） |
| `QPUPPETEER_MCP_RECORD_DIR` | `<TEMP>/qgis_puppeteer/recordings` | 操作記録の保存先 |

### coverage（標準 coverage.py 変数 — 参考）

qgis-puppeteer 独自ではないが、[E2E カバレッジ計測](#e2e-カバレッジ計測)で使う。
spawn 時に親 env が QGIS へ継承されるので、pytest 実行 env に立てれば QGIS 内
coverage が有効化される。

| 変数 | 用途 |
|---|---|
| `COVERAGE_PROCESS_START` | `.coveragerc` への絶対パス。QGIS 側の subprocess 計測を有効化 |
| `COVERAGE_FILE` | data file の出力先。cwd の違う QGIS とランナーで同じ場所に集約する用 |

---

## Troubleshooting

### Claude Desktop で MCP server が起動しない

**症状**: Claude Desktop の設定の Developer で `qgis-puppeteer` が failed になる、
または QGIS のツールが 1 つも出てこない。

**原因の切り分け**: まず Claude Desktop が残すログを見る（`qgis-puppeteer` は
`claude_desktop_config.json` の `mcpServers` に書いた名前）:

```
%APPDATA%\Claude\logs\mcp-server-qgis-puppeteer.log
```

1. 起動ファイル（`mcp.cmd`）が無い、または `The system cannot find the path specified`
   （指定されたパスが見つかりません）— 起動ファイルは QGIS を起こしたときに作られ、
   指している QGIS やプロファイルを消したときも、次に QGIS を起こせば直る
   （[起動ファイル](#mcp-launcher)）。プラグインが有効な QGIS を 1 度起こす
2. `spawn python ENOENT`（QGIS の無い機械で、`command` に `python` と書いたとき）— Claude
   Desktop の PATH に `python` が無い。ターミナルで次を実行し、出たパスを `command` に書く:
   ```bat
   python -c "import sys; print(sys.executable)"
   ```
3. 起動したあとすぐ落ちる — gateway 自身のログ `<TEMP>/qgis_puppeteer/gateway.log`
   （`QPUPPETEER_GATEWAY_LOG`）を見る

設定を直したら、Claude Desktop を終了して（タスクトレイに残っていればそこからも
終了して）起動し直す。

### `hub_unreachable`

**症状**: ツールの呼び出しが `{"error": {"code": "hub_unreachable", ...}}` で返る。

**原因**: MCP gateway が Hub に繋がらない。gateway はツールを呼ぶたびに Hub ファイル
（[Hub 接続関連](#hub-接続関連)）を読んで繋ぐので、gateway が動いていても出る。
Hub ファイルが無い・読めないときも `hub_unreachable` になる（`details.hub_file` に
読んだ場所が入る）。
上から順に確かめる:

1. QGIS が起動しているか
2. QGIS Puppeteer プラグインが、その QGIS のプロファイルで有効か。`--profile` を
   付けて起こした QGIS は、`default` に入れたプラグインを読まない。プラグインの
   管理で確かめ、無ければ [テスト用プロファイルにプラグインを入れる](#2-テスト用プロファイルにプラグインを入れる)
   と同じ手順で入れる
3. Hub が起動できたか。QGIS に「QGIS Puppeteer: Hub startup failed」が出ていれば
   [Hub spawn 失敗](#hub-spawn-失敗) へ
4. gateway と QGIS が同じ Hub ファイルを見ているか。gateway に `QPUPPETEER_HUB_FILE`
   （`claude_desktop_config.json` の `env` など）で別のファイルを指していないか。
   QGIS 側に `QPUPPETEER_HUB_FILE` が立っていると、プラグインは Hub を起こさない
   （[Hub 接続関連](#hub-接続関連)）
5. QGIS を起こした直後なら、Hub がまだ待ち受けていないだけのことがある。
   `qgis_wait_ready` を先に呼ぶ。これは Hub が現れるまで `timeout_s` の内で待つ
6. `details.reason` が `register failed: unauthorized` なら [`unauthorized`](#unauthorized)、
   `register failed: protocol_version_mismatch` なら
   [`protocol_version_mismatch`](#protocol_version_mismatch)、`details.type` が
   `HubAuthError` なら [`HubAuthError`](#hubautherror) へ

### `unauthorized`

**症状**: Python なら `RegisterError: register failed: unauthorized (The Hub did not
accept the proof. ...)`。MCP ツールなら `hub_unreachable` で、`details.reason` が
同じ文。QGIS ならメッセージバーに「QGIS Puppeteer: register failed (unauthorized)」。

**原因**: Hub が、つないだ側の token を認めなかった。つなぐ側が使った token が、
そのアドレスで待っている Hub のものでない。

1. `AutomationClient(token=...)` で token を渡したあとで、Hub が起こし直された。
   ローカルの token は Hub が起きるたびに変わる。`hub_file=` か `QPUPPETEER_HUB_FILE`
   で Hub ファイルを読ませれば、つなぐたびに読み直す
2. ローカル用とネットワーク用を混ぜた。`remote\hub.json` の token は `--listen` の
   アドレスでしか通らず、既定の `hub.json` の token は 127.0.0.1 でしか通らない。
   `address=` / `--qgis-hub-address` で、ファイルと違う側のアドレスを渡していないか
3. QGIS を `remote\hub.json` に向けた。ネットワークのアドレスは操作する側だけを受け、
   QGIS の登録は断る（"QGIS registers with the Hub on 127.0.0.1 of its own machine;
   ..."）。QGIS の環境から `QPUPPETEER_HUB_FILE` を外し、既定の Hub ファイルを使わせる

### `protocol_version_mismatch`

**症状**: Python なら `RegisterError: register failed: protocol_version_mismatch (The
Hub speaks protocol 2..2 (qgis-puppeteer 0.1.0), but the client asked for protocol 3
...)`。QGIS ならメッセージバーに「QGIS Puppeteer: register failed
(protocol_version_mismatch: the Hub runs qgis-puppeteer … and this plugin is …; install
the same version, close every QGIS, Claude session and script that uses the Hub, wait 1
minute, then start again)」（閉じるまで残る）。MCP ツールなら `hub_unreachable` で、
`details.reason` が Python と同じ文。

**原因**: Hub とつなぐ側で qgis-puppeteer の版が違い、話すプロトコルの版が重ならない。
エラーの `details` に、双方の版の範囲と `package_version` が入る。

プロファイルごとにプラグインの版が違うときにも起きる。Hub は 1 つだけで、先に起動した
QGIS のプラグインの版で動く。後から起動した QGIS は、プロトコルが合わなければつながらない
（先の QGIS はそのまま使える）。`package_version` が違っても、プロトコルが合えば
一緒に使える。

**対処**: 全部を同じ版にそろえ、QGIS・Claude（MCP のセッション）・Hub につないでいる
スクリプトをすべて閉じて、1 分待ってから起動し直す。どれかがつながったままだったり、すぐに
起動したりすると、古い版の Hub がまだ残っていて、また断られる（落ちた QGIS や強制終了した
QGIS があるときは、Hub が残る時間が延びるので 2 分待つ）。Claude Desktop は、ウィンドウを
閉じるだけでなく、タスクトレイからも終了する。それでも断られるなら、QGIS を閉じたまま
[Hub を止める](#stop-the-hub)。

- QGIS が読むプラグインのフォルダ、pytest の環境が[つないだ](#connect-python)プラグインの
  フォルダ、MCP gateway（[起動ファイル](#mcp-launcher)の指すフォルダ）。1 つのフォルダに
  そろえれば、ずれない
- Hub は、それを起こしたものの版で動く。QGIS のプラグインが起こした Hub はプラグインの
  フォルダの版、pytest が起こした Hub は pytest の環境の版、`--listen` の Hub は
  `_hub_bootstrap.py` を走らせたフォルダの版。古い版の Hub が残っていれば止める
  （プラグインが起こした Hub は、つないでいる QGIS・Claude・スクリプトがすべて無くなって
  から 30 秒、落ちた QGIS があれば 90 秒で止まる。`--listen` の Hub はそのウィンドウで Ctrl+C）
- 版が同じでも中身が違うことがある（dev を追いかけているとき）。
  [版の食い違い](#qgis-のプラグインと-pytest-側の版の食い違い) を参照

<a id="hubautherror"></a>

### `HubAuthError`（つないだ相手を Hub として信用できない）

**症状**: Python なら `HubAuthError`。MCP ツールなら `hub_unreachable` で、
`details.type` が `HubAuthError`。pytest の dev モードは「Dev mode: no live Hub ...
behind the Hub file ...」とだけ出して止まる。QGIS のプラグインはログに "Ignoring a
register_ack without a valid Hub proof (not our Hub?); will reconnect" を出して、
つなぎ直し続ける。どの場合も、相手には何も頼んでいない。

**原因と対処**（メッセージで分かれる）:

- `The TLS certificate of <address> does not match the fingerprint in <file>` —
  証明書が、写した `remote\hub.json` の指紋と合わない。Hub が `--rotate` で鍵を作り
  直した、`--remote-dir` を変えた、別の Hub につないだ、のどれか。QGIS の機械の
  `remote\hub.json` を写し直す。Hub のログの `certificate ...` の指紋と、ファイルの
  `tls.fingerprint_sha256` を比べられる。両方同じなのに出るなら、間に TLS を
  終える何か（proxy など）がいる
- `<address> sent no hello within Ns` / `<address> did not greet with hello` — 相手が
  qgis-puppeteer の Hub でない（Hub が止まったあと、そのポートを別のプログラムが
  使っている）か、挨拶をしない古い版の Hub（プロトコル 1）。古い Hub なら止めて、
  同じ版の Hub を起こす
- `<address> answered register without a valid Hub proof` — 相手は Hub だが、Hub
  ファイルの token を知らない。Hub ファイルが古く、そのアドレスで別の Hub が待っている。
  Hub を起こし直すか、その Hub のファイルを指す

pytest の dev モードでは理由が出ないので、同じ Hub ファイルで `AutomationClient` から
つないでみると、上のどれかが例外の文で分かる:

```python
import asyncio
from qgis_puppeteer import AutomationClient

async def main():
    async with AutomationClient(hub_file=r"C:\Users\<名前>\qgis-vm-hub.json") as client:
        print("connected to", client.address, "qgis-puppeteer", client.hub_package_version)

asyncio.run(main())
```

### `instance_timeout`

**症状**: 呼び出しが `instance_timeout` で返る（MCP ツールなら
`{"error": {"code": "instance_timeout", ...}}`、pytest なら `RequestError`）。
メッセージに "QGIS did not reply to ... within N ms" とある。

**原因**: QGIS が待つ時間（既定 30 秒）の内に応答しなかった。
modal ダイアログが開いたまま、または重い処理の途中で、QGIS がほかのことを
受け付けていないことが多い。

- QGIS がまだその要求を読んでいなかったなら、あとで読んだときに **実行せずに
  捨てる**（期限切れ。QGIS のログに "Dropped expired request" と出る）。時間切れの
  あとで、誰も結果を知らない操作が QGIS で走ることはない
- 読んだあとで時間がかかっていたなら、その操作は **終わるかもしれない**
- Python の呼び出しを途中で取り消したとき（`asyncio.wait_for` の時間切れなど）も同じ。まだ始めて
  いない操作は捨て、始めた操作は止めない。`wait=False` で QGIS に積んだ処理も止まらない

**対処**: QGIS の画面で、開いている modal が無いか、処理が終わったかを見る。
同じ操作をもう一度頼む前に、`qgis_snapshot_ui` などでその操作が済んでいるかを
確かめる。時間のかかる操作なら待つ時間を伸ばす:

| 使い方 | 伸ばし方 |
|---|---|
| MCP | `qgis_execute_python` / `qgis_execute_with_permission` / `qgis_render_map` の `timeout_s`（300 まで） |
| pytest | `qgis.execute_python(code, timeout_s=120)`。`execute_python_detailed()` / `render_map()` / `call()` にもある |
| Python スクリプト | `AutomationClient` の `call(..., timeout_s=120)`。全部の呼び出しを伸ばすなら `AutomationClient(request_timeout_s=120)` |

5 分を超える処理には使えない。GUI が塞がって約 5 分応答しない QGIS を、Hub が切るため。短い処理に
分けるか、QGIS のタスク（`QgsTask`）で裏に回し、終わったかを別の呼び出しで確かめる。MCP の
クライアントにも待つ上限があることがある。

### `instance_lost`

**症状**: 呼び出しが `instance_lost` で返る。

**原因**: 要求を QGIS に送ったあと、応答の前に QGIS との接続が切れた。QGIS が落ちた・
閉じた、5 分以上応答しなかったので Hub が接続を閉じた、別の QGIS が takeover で label を
引き継いだ、のどれか。**コマンドは実行されたかもしれない**。

**対処**: `qgis_list_instances` で QGIS が戻っているかを見て、`qgis_snapshot_ui` などで
その操作が済んでいるかを確かめてから、もう一度頼む。

### `result_too_large`

**症状**: 呼び出しが `result_too_large` で返る。

**原因**: 結果が 64 MiB を超えたので、QGIS が送らなかった。コマンドは実行されている。

**対処**: 取る範囲や件数を減らす。大きいデータは、QGIS の側でファイルに書いて、その
パスだけを返す。

### `request_timeout` / `connection_lost`

**症状**: MCP ツールが `{"error": {"code": "request_timeout", ...}}` または
`"connection_lost"` で返る。メッセージに "The command may have run in QGIS" とある。

**原因**: 要求は Hub に送ったが、応答が来なかった。`request_timeout` は Hub 自身が
時間内に返事をしなかった（QGIS が遅いだけなら Hub が `instance_timeout` を返すので、
これは Hub が止まっているか、とても忙しい）、`connection_lost` は応答の前に Hub との
接続が切れた。どちらも、**コマンドは QGIS で実行されたかもしれない**。

gateway はこのとき同じ要求を送り直さない。送り直すと、クリックや Python の実行が
QGIS で 2 回走ることがある。送り直すのは、要求が Hub に届いていないと分かって
いるとき（QGIS や Hub を起こし直したあと、gateway が古い接続を抱えていたとき）
だけで、それは呼び出し側には見えない。

**対処**: 接続が切れていれば gateway が張り直すので、次の呼び出しはそのまま通る（時間切れ
だけなら、ほかの呼び出しも使っている接続は切らない）。同じ操作を
もう一度頼む前に、`qgis_snapshot_ui` などで、その操作が済んでいるかを確かめる。

### `did not register to Hub and answer a command within Ns`（pytest）

**症状**: QGIS は起動するが、テストに入る前に
`QGIS subprocess (launch_token=...) did not register to Hub and answer a command within 60.0s`
で止まる。

**原因**: 起こした QGIS が、`qgis_startup_timeout` 秒の内に Hub に登録して
呼び出しに答えなかった。

1. テストが使うプロファイルにプラグインが無い、または有効でない（いちばん多い）。
   `qgis_args` のプロファイルで QGIS を手で起こし、プラグインの管理で QGIS Puppeteer
   が有効か見る。無ければ [テスト用プロファイルにプラグインを入れる](#2-テスト用プロファイルにプラグインを入れる)
2. プラグインが読み込みで失敗している。QGIS に Python のエラーが出ていないか見る
3. 起動に時間がかかる（重いプロジェクト、初めての起動、遅い CI のマシン）。
   `qgis_startup_timeout`（既定 60 秒）を伸ばす
4. <a id="faulthandler"></a>QGIS に `PYTHONFAULTHANDLER`（か `PYTHONDEVMODE`）が渡っていて、
   QGIS が stderr を持たずに起きている。エラーの末尾に stderr の行が無く、
   `QGIS wrote nothing to stderr, and it was started with PYTHONFAULTHANDLER=...` と
   出ていればこれ。faulthandler は Python の初期化の途中で stderr に向けて有効になる
   ので、stderr が無いと有効にできず、QGIS の中の Python が起動しない（プラグインも
   動かず、Hub に接続も来ない）。Python は空でない値なら `0` でも有効にする。
   - stderr が無くなるのは、`qgis_command` のランチャーが途中で QGIS へ stderr を
     渡していないとき。よくあるのは、bat が `start "" qgis-ltr-bin.exe` のように
     cmd の `start` で QGIS を起こす形（`start` は GUI の子に標準入出力を渡さない）。
     Python の `subprocess.Popen` に `DETACHED_PROCESS` を付けて切り離すのも同じ。
     bat や `subprocess.Popen` を挟むだけなら stderr はそのまま渡るし、`2>nul` の
     ように捨てても stderr はあるので起きない。`qgis_bin` で直接起こすときは、QGIS の
     stderr が pytest につながるので起きない
   - 直し方（どれか一つ）:
     - ランチャーを直し、QGIS に stderr を渡す。`start` で待たずに戻りたいなら
       `start "" /b qgis-ltr-bin.exe` にする（`/b` なら標準入出力が渡る。小さな GUI の
       Python では確かめたが、QGIS 本体ではまだ確かめていない）。起動に失敗したときの
       QGIS の stderr もエラーに載るようになる
     - pytest の環境に入れない。pytest は組み込みの faulthandler で自分のクラッシュを
       最初から書き出すので、pytest 自身のためには要らない。どうしても付けるなら
       `python -X faulthandler -m pytest`（`-X` は子のプロセスに渡らない）
     - Hub には付けたまま、QGIS にだけ空の値を渡す（空なら無効）:

       ```python
       # conftest.py
       def pytest_qgis_before_spawn(config, kind):
           return {"env": {"PYTHONFAULTHANDLER": ""}}
       ```

       `qgis_environments.toml` の `env` で同じ変数を決めているときはそちらが勝つので、
       そこに `PYTHONFAULTHANDLER = ""` と書く

### `label_conflict`（同時同 label）

**症状**: 起動した QGIS が登録されず（メッセージバー `register failed
(label_conflict)`）、`list_instances` に出てこない。

**原因**: 既に **active** な同 label の Worker が居る状態で、別プロセスが
同じ `QPUPPETEER_WORKER_LABEL` で登録しようとした（既定は
`reject`）。再起動を繰り返していて起きる場合は、前の QGIS がまだ終わっていない
（閉じる途中、または固まったまま残っている。`qgis_list_instances` に
`state: "unresponsive"` で出る）。

**対処**:

1. 前の QGIS を終わらせてから（固まっていればタスクマネージャーや `kill` で）、
   新しい方を起動し直す
2. 前の QGIS を待てない開発ループは `QPUPPETEER_WORKER_TAKEOVER=1` で起動（旧 active を
   強制的に明け渡す）
3. 複数台を同時に動かしたい場合は label を別にする、または
   `QPUPPETEER_WORKER_LABEL_SUFFIX=1`（`A (2)` 等へ自動 rename）
4. 真に同時 2 台が同 label なのは設定ミス → どちらかの label を直す

### `evicted_by_takeover`

**症状**: 動いていた QGIS のメッセージバーに `register failed
(evicted_by_takeover: another QGIS took over the label ...)` と出て、
`list_instances` から消える。

**原因**: 同じ label の別の QGIS が `QPUPPETEER_WORKER_TAKEOVER=1` で起動したか、この QGIS が
切れている間に起動し、label を引き継いだ。外された QGIS は、奪い合いにならないよう自分ではつなぎ直さない。

**対処**: 両方を使うなら、外された方を別の `QPUPPETEER_WORKER_LABEL` で起動し直す。
使わないなら閉じてよい。

### 自分が起動した QGIS が特定できない（attribution）

**症状**: 複数 QGIS がある中で「今 spawn した 1 台」を取り違える / 掴めない。

**原因**: 素の `qgis-bin.exe` を label 規約なしで起動した（非制御 launch）。
client は起動時点で identity を取得できず当て推量に頼っている。

**対処**:

1. **公式 launch helper を使う**: `python -m qgis_puppeteer.launcher --label A --
   qgis-bin.exe ...` → stdout の `launch_token=lt-...` を
   `client.wait_for_instance(token)` に渡せば決定的に特定できる
2. pytest なら `spawn_qgis()`（`launch_token` で自分が起こした QGIS を見分ける）を使う
3. helper を使えない場合は `current_max_seq()` →（起動）→
   `wait_for_new_instance(since_seq)`。ただし同時起動が重なると取り違えることがある

### `selector_ambiguous` エラー

**症状**: `SelectorAmbiguousError: Selector ... matched N widgets.`

**原因**: 見えている複数の widget（か、親・窓の指定が複数の widget）に当たる selector を、
`index` 未指定で渡した（strict mode が既定有効）。

**対処**:

1. 例外のメッセージに上位 3 件の候補 (class / object_name) が出る。上位 10 件
   （class / object_name / text）は例外の `last_check` の `diagnostics.candidates` にある
   → どれを選びたいか確認
2. `object_name` 等で一意になるよう絞る（推奨）
3. どうしても N 番目を取りたい場合のみ `index` を明示

### `widget_not_found`

**症状**: `error: "widget_not_found"` が返る。pytest の `qgis.click_widget()` /
`qgis.fill()` などの値の操作では `WidgetOperationError`（`e.error == "widget_not_found"`）。
Locator の操作は見つかるまで待つので、時間切れの `WidgetNotActionableError`
（`last_check` の `status` が `not_found`）になる

**原因**: scope 内に該当 widget が無い、または selector の値の typo（キーの typo は
`invalid_selector` になる）。

**対処**:

1. `qgis_snapshot_ui` で UI ツリーをダンプして objectName / class を確認
2. `scope="modal"` で見つからない場合 `"active_window"` や `"any"` を試す
3. `root_object_name="QgisApp"` を付けて main window scope に切り替え

### `widget_disabled`

**症状**: `qgis_click_widget` / 値の操作（`qgis_fill` など）で
`error: "widget_disabled"`（pytest のクライアントでは `WidgetOperationError`）、または Locator が `WidgetNotActionableError`
（メッセージに `enabled=False`）。

**原因**: 対象 widget が `isEnabled() == False`。前段の入力が満たされていない、
非同期処理中で操作禁止になっている、UI 状態の更新待ち、等。

**対処**:

1. 低レベル RPC は **即返り・リトライ無し**。`Locator.click()` を使えば
   auto-wait で enabled になるのを待つ（既定 5s）
2. 待っても enabled にならない場合は **前提条件が欠けている**ので、UI フロー
   を見直す（必須項目の入力、別 widget の先行操作 等）
3. `qgis_inspect_widget` を 1 回呼んで `{enabled: bool, ...}` を確認すると
   切り分けが速い
4. snapshot の各ノードに `enabled` フィールドが入っているので
   `qgis_snapshot_ui` で全体を見渡すのも有効

### `widget_readonly`

**症状**: 値の操作（`fill` / `set_value` など）で `error: "widget_readonly"`（pytest のクライアントでは
`WidgetOperationError`）

**原因**: readOnly な input に書き込もうとした。Qt の setter（`setText` など）は
readOnly の欄にも値を入れるが、人は打てないので Worker が断る（`set_value` も同じ）。

**対処**:

1. UI で readOnly になる条件を確認（前段の checkbox 等）
2. `fill()` の前に readOnly を解除する操作を入れる
3. Locator の値の操作（`fill()` / `set_value()` など）は auto-wait で `editable=True` を
   待つので、解除が遅れる程度なら timeout 内に通る

### `value_not_applied`

**症状**: `WidgetOperationError`（`error == "value_not_applied"`）。`details` に
`requested`（頼んだ値）・`expected`（入るはずだった値）・`value_after`（実際の値）。

**原因**: 入れたあとに読み直した値が違う。Qt が黙って変えた（範囲外の数・日付を
最小・最大に丸めた、`maxLength` で切り詰めた、`QDoubleSpinBox` の桁数で丸めた、
グループの中で排他のラジオボタンを外さなかった）か、値の変更に結ばれたホストの
処理が値を戻した。

**対処**:

1. `value_after` を見て、範囲・桁数・`maxLength` を確かめる。頼んだ値が間違いなら
   テストを直す
2. ホストが値を直すのが正しい動きなら、`verify=False` を付けて `value_after` を
   テストで確かめる

### Hub spawn 失敗

**症状**: QGIS 起動時に「QGIS Puppeteer: Hub startup failed」のメッセージバー

**原因の切り分け**:

1. Hub ファイルの隣の `hub.spawn.log` を確認（Python 起動前の fatal がここに出る。
   既定の場所は [Hub 接続関連](#hub-接続関連)）
2. 同じフォルダの `hub.log` を確認（Python 側の logger 出力）
3. QGIS 付属の Python launcher（`python-qgis-ltr.bat` / `python-qgis.bat`）が
   見つからない。プラグインは `OSGEO4W_ROOT/bin` と QGIS の実行ファイルの隣を探す
   → `QPUPPETEER_HUB_PYTHON` に launcher のパスを書く

### `qgis_python` が見つからない（pytest）

**症状**: `qgis_python is not configured, and no QGIS Python launcher
(python-qgis-ltr.bat / python-qgis.bat) was found ...`

**原因**: Hub を起こす QGIS 付属の Python launcher が、`qgis_bin` の隣にも
`$OSGEO4W_ROOT/bin` にも無かった。`qgis_bin` を書かずに `qgis_command` で
QGIS を起こしているときや、`qgis_bin` が QGIS の `bin` を指していないときに出る。

**対処**: 以下のいずれか:

```toml
[tool.pytest.ini_options]
# qgis_bin を QGIS の実行ファイルにすれば、その隣の launcher を使う
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
# または launcher を直接書く
qgis_python = "C:/Program Files/QGIS 3.34.6/bin/python-qgis-ltr.bat"
```

`--qgis-python` や環境変数 `QPUPPETEER_QGIS_PYTHON` でも指定できる。

### `instance_not_found`

**症状**: `error: "instance_not_found"` が返る

**原因**: 指定した label / instance_id の Worker が Hub に登録されて
いない。または登録が終わる前に呼んだ。QGIS が動いているのにこれが出る
なら、プロセスが落ちて Hub の grace（60 秒）も過ぎたか、selector が違う。
GUI スレッドが塞がっているだけではこの error にならない（下の
「instance が `unresponsive`」を参照）。

**対処**:

1. `qgis_list_instances` で現在の Worker 一覧を確認
2. MCP なら `qgis_wait_ready`、スクリプト・pytest なら `wait_for_ready()` で「使える」まで
   待つ（pytest の fixture 経由なら `qgis_hub_ready` / `spawn_qgis()` が内部で呼ぶ）
3. 複数の QGIS のラベル衝突 → `QPUPPETEER_WORKER_LABEL` を変える

### `instance_ambiguous`

**症状**: `error: "instance_ambiguous"` が返る。`details.candidates` に当たった QGIS が並ぶ。

**原因**: 宛先を指定せずに呼んだが、Hub に QGIS が 2 つ以上登録されている。または、
指定したプロジェクト名などに 2 つ以上が当たった。

**対処**:

1. `candidates` か `qgis_list_instances` で宛先を確かめる
2. MCP なら `qgis_use_instance` で宛先を決めるか、ツールの `instance` 引数で渡す。
   スクリプトなら `client.call(..., instance=...)`、pytest なら `qgis.use_instance(...)`
3. 一意に指すなら label か `launch_token` を使う（[Multi-instance](#multi-instance)）

### `not_ready`（`qgis_wait_ready`）

**症状**: `qgis_wait_ready` が `code: "not_ready"` を返す。

**原因**: `timeout_s` の内に、使える QGIS が現れなかった。`details.hub_unreachable` が
付いていれば、Hub にまだ繋がらない（QGIS か QGIS Puppeteer プラグインが動いていない）。
`instances` にはその時点の一覧が入る。

**対処**:

1. `details.hub_unreachable` があれば、QGIS が起動していて、プラグインが有効かを確かめる
   （上の「`hub_unreachable`」）
2. 目当ての QGIS が `instances` に `unresponsive` で居るなら、GUI が塞がっている
   （下の「instance が `unresponsive`」）。重いプロジェクトなら `timeout_s` を延ばす
3. `require_project=true` で待っているなら、プロジェクトが開いているかを確かめる

### `Error executing tool …`（本文が無い）

**症状**: MCP ツールが `Error executing tool qgis_list_instances` のように、
JSON 本文の無い一文だけで失敗する。

**原因**: gateway の中で想定外の例外が tool の外へ抜けた。MCP SDK はそれを
「クラッシュ」として扱い、**例外の型もメッセージも呼び出し側には渡さず**、
gateway の stderr にだけ記録する。呼び出し側からは何が起きたか分からない。

**対処**: gateway は全ツールを最後の砦で包んでいて、どこで例外が出ても
`code: "gateway_internal_error"` に例外の型・traceback の末尾・ログファイルの
場所を載せて返す。同じ呼び出しを送り直しはしない
（要求が QGIS に届いたかどうか分からないため。[`request_timeout` / `connection_lost`](#request_timeout--connection_lost) と同じ）。

それでも本文なしの形が出る、または原因を追いたいときは **gateway のログ
ファイル**を見る。stderr は MCP クライアントが飲み込むが、同じ内容が
`%TEMP%\qgis_puppeteer\gateway.log`（`QPUPPETEER_GATEWAY_LOG` で変更可）に
残る。MCP SDK が「unexpected exception」として記録する traceback もここに入る。
Claude Code 自身のログ（`%LOCALAPPDATA%\claude-cli-nodejs\Cache\<project>\mcp-logs-qgis-puppeteer\*.jsonl`）
には呼び出しの成否しか無く、traceback は無い。

### `instance_disconnected`

**症状**: `error: "instance_disconnected"` が返る。`grace_expires_in` が付く。

**原因**: selector に一致する Worker は居たが、接続が切れて Hub が再接続を
待っている（grace 60 秒）。QGIS が落ちた直後や強制終了した直後（普通に閉じた
ときは、すぐ一覧から消える）、または 5 分以上 unresponsive だったので Hub 側から閉じた直後。
`instance_not_found` とは違い、**selector は合っている**。

**対処**:

1. QGIS が生きているなら自動再接続を待つ（`grace_expires_in` 以内なら
   instance_id も引き継がれる）。`qgis_wait_ready` で待てる
2. QGIS が落ちているなら起動し直す。`QPUPPETEER_WORKER_LABEL` で付けた同じ label で
   登録されれば、`qgis_use_instance` の宛先はそのまま効く。launch helper で起こし
   直した QGIS は `launch_token` が変わるので、`qgis_use_instance` を呼び直す

### QGIS を起動した直後に呼び出しが通らない

**症状**: `qgis_list_instances` には出るのに最初の呼び出しが長く待たされる、
または timeout する。

**原因**: 登録はプラグインのロード時で、プロジェクトの読み込みはその後
GUI スレッドで走る。その間 Worker は `unresponsive` で、呼び出しはソケットに
溜まる。

**対処**: `qgis_wait_ready`（MCP）/ `wait_for_ready()`（client / pytest）を
先に呼ぶ。`state == "active"` になり、かつ軽い read-only の往復
（`qgis_get_canvas_extent`）が返るまで待つ。`qgis_wait_ready` は Hub がまだ
listen していない段階で呼んでも `timeout_s` の内で待つ（他のツールは
`hub_unreachable` を即返す）ので、QGIS 起動直後の最初の呼び出しにそのまま
使える。

pytest では `qgis_hub_ready` fixture と `spawn_qgis()` が内部で `wait_for_ready()`
を呼ぶので、テスト側で待つ必要はない。`wait_for_worker()` は「登録済みの
active が居る」までしか見ない（往復は確認しない）ので、明示的に使う場合は
その差に注意。

**ready ≠ プロジェクト読み込み完了**に注意。QGIS は起動直後、プロジェクトを
読み始める前に一瞬 GUI が空く。たとえば 39 レイヤをリモートの PostGIS から読むプロジェクトでは:

```
[ 10.4s] state=active
[ 11.2s] wait_ready が返る        ← GUI は空いている
[ 12.1s] レイヤ数 0
[ 31.0s] レイヤ数 39              ← 読み込み完了
```

レイヤを触るなら **`require_project=True`** を付ける。`project` は
プロジェクトの読み込みが終わってから Hub に届くので、それが入ってから往復を
確認する。プロジェクトを開かない QGIS では永遠に満たされないので、その場合は
付けない。

### instance が `unresponsive` と出る / 呼び出しが返ってこない

**症状**: `qgis_list_instances` に `"state": "unresponsive"` で載っている。
呼び出しが長く待たされる、または timeout する。QGIS のウィンドウは固まって
見える。

**原因**: Worker の WebSocket は QGIS の **GUI スレッド** に載っている。
重いプロジェクトの読み込み、ネットワークドライブの走査、長い
`qgis_execute_python` など GUI スレッドを塞ぐ処理の間は Hub のハートビートに
pong を返せないので、20 秒で `unresponsive` になる。プロセスも接続も生きて
いて、**その間に送った呼び出しはソケットに溜まり、GUI が空いた時点で順に
処理される**。pong か操作の返事が届けば `active` に復帰する。

**普通の起動でもこうなる。** 何も異常が無い起動でも `last_seen_ago` は閾値（20 秒）の
近くまで伸びる。そこに呼び出しが 1 つ乗れば超える。起動中の `unresponsive` は想定内で、Hub のログも INFO。

**対処**:

1. `last_seen_ago` を見る。伸び続けているなら GUI がまだ塞がっている。
   数十秒〜数分の読み込みなら待てば戻る
2. 起動直後なら `qgis_wait_ready`（MCP）/ `wait_for_ready()`（client / pytest）
   を先に呼ぶ。`active` になり往復が返るまで待つ
3. 5 分応答が無いと Hub はプロセスが落ちた（kill -9 などで接続だけが残った）
   とみなして接続を閉じる。実は生きていた
   Worker は GUI が空いた時点で切断に気づいて自動再接続する。60 秒の grace
   内なら instance_id も引き継ぐ
4. 20 秒を超える `qgis_execute_python` は自分自身を `unresponsive` にする。
   害はない（返事が届けば戻る）が、返るまで他の呼び出しも待たされるので、
   長い処理は Worker 側で QThread に逃がすか分割する

### `WidgetNotActionableError`（Locator の待ちの時間切れ）

**症状**: 操作の auto-wait が 5 秒以内に actionable にならず timeout

**原因の切り分け**: 例外の `last_check` 属性に最後のチェック結果:

```python
try:
    qgis.locator({"object_name": "btn"}).click()
except WidgetNotActionableError as e:
    print(e.last_check)
    # status / visible / enabled / not_covered / editable から、何が足りないかが分かる
```

- `status` が `not_found` → selector が間違っているか、前に出ている窓ではない。操作は前の窓
  だけを探す。`qgis.inspect_widget(selector)` の `status` が `elsewhere` なら、ほかの窓に
  ある（`diagnostics` に窓）ので、`scope` か `root_object_name` を足す
- `visible=False` → 親 widget が hidden、または別タブにある
- `enabled=False` → 前段の入力で valid 状態にする必要あり
- `not_covered=False` → 別のモーダルが被っている（Dialog handler 検討）
- `editable=False`（fill 限定） → readOnly 状態

### confirm ゲートで弾かれる（dev モード）

**症状**: `execute_python` が `ConfirmationRequiredError` で失敗する（QGIS 側に
確認ダイアログは出ない。呼び出しはその場で返る）

**原因**: 信頼モードが OFF の QGIS で `execute_python` を呼んでいる

**対処**:

1. テストには `QPUPPETEER_TRUSTED_MODE=1` 付き subprocess を使う（pytest fixture
   既定）
2. dev モード（既存 QGIS 相乗り）で execute_python 多用テストを走らせない
3. または対象 QGIS を起動するときに `QPUPPETEER_TRUSTED_MODE=1` を立てておく

> pytest ラッパ `execute_python` は confirm ゲートを `ConfirmationRequiredError`
> として raise するので、原因がすぐ分かる（dev モードで信頼モード未設定のサイン）。

### `execute_python` のコード内例外が見えない（後段が謎の timeout）

**症状**: `execute_python` で開いたダイアログ等の後段で `wait_for_*` /
Locator が timeout するが、失敗理由が「widget が見つからない」だけで
真因が見えない。

**原因**: Worker 側のコード（例: ダイアログ `__init__` 内の DB アクセス）で
例外が起きている。

**対処**:

1. pytest ラッパ `execute_python` は **`WorkerCodeError` を raise** する。Worker 側
   traceback が例外メッセージに載るので、真因（DB のテーブル不在など）が
   一発で分かる。
2. stdout 等や成否を自前で検査したい場合は `execute_python_detailed(code)` を使い、
   返ってくる `ExecResult`（`.success` / `.message` / `.traceback` / `.stdout` 等）を見る
   （こちらはコード失敗で raise しない）。
3. 後段が timeout する E2E では、まず操作の起点となった `execute_python` が
   raise していないかを疑う。

> 補足: `execute_python` は Worker 側コードが **`_result` に代入した値** を返す
> （明示規約。式の自動評価のような構文依存の魔法は持たない）。`_result` 未代入なら
> `None`。`_result` が JSON 直列化不可（QGIS layer 等）なら
> `NonSerializableResultError` を raise するので、QGIS 側で `.name()` /
> `.featureCount()` 等の素データに変換してから返すこと。
>
> コードの変数は、実行が終わると手放される。ただし、コードの中でシグナルに関数を
> つないだときは、その接続がある間だけ残る。クラスを定義したコードの変数は、QGIS を
> 終えるまで残る。

### 自分のプラグインで足したコマンドが呼べない

**症状**: 自分のプラグインで足したコマンドを呼ぶと `invalid_command`
（`No handler for command ...`）になる。

**原因**: 名前が `qgis_` で始まっている。`qgis_` で始まる名前は QGIS Puppeteer 自身の
コマンド用で、ほかのプラグインからは登録できない（登録されずに飛ばされる）。
`test.` で始まる名前は、QGIS に `QPUPPETEER_ALLOW_TEST_HANDLERS=1` が立っているとき
だけ登録できる（pytest が起こした QGIS には立つ）。

**対処**: `qgis_` 以外で始まる名前にする（`myplugin.export` など）。コマンドは、
自分のプラグインのフォルダに `puppeteer_api.py` を置き、`build_handlers(iface)` で
「コマンド名 → 関数」の dict を返して足す:

```python
# <自分のプラグイン>/puppeteer_api.py
def build_handlers(iface):
    def export(params):
        path = params["path"]
        ...
        return {"path": path}  # JSON にできる値を返す

    return {"myplugin.export": export}
```

- QGIS Puppeteer プラグインが、QGIS の起動中にほかのプラグインの読み込みを待って拾う
- 関数は呼び出しの `params`（dict）を受け、戻り値が結果になる。例外を投げると、
  呼び出しは失敗として返る（例外の型とメッセージ付き）
- テストからは `qgis.call("myplugin.export", {"path": "out.gpkg"})` で呼ぶ

---

## Roadmap

将来検討中の項目:

- **Auto-wait `receives_events`** — hit-test ベースの occlusion 検出
- **pytest-xdist 並列実行 / env 並列実行** — 複数 Worker での並列テスト。pytest-xdist との
  組み合わせは未検証（worker が env の実行や集計を重ねてしないようにはしてある）
- **Hub/Worker プロトコル拡張** — push event / deferred 実行モード
- **Test isolation 強化** — 専用 QGIS profile 自動構築 / プラグイン state reset
- **HTML サマリレポート** — `summary.json` → スタンドアロン HTML

---

## ライセンスとサポート

GPL-3.0-or-later（プラグインの中身すべて）

Issue / PR: <https://github.com/oruharo/qgis-puppeteer/issues>

質問や非自明な変更は Issue を立ててください。

---

## アップグレード（dev を追いかけている場合）

動いているプロセスは 3 種類あり、それぞれ入れ替わるタイミングが違う。
**全部そろえないと、進行中のセッションでは MCP ツールが落ちる。**

| プロセス | コードの出どころ | 新しくなるのは |
|---|---|---|
| MCP gateway | [起動ファイル](#mcp-launcher)の指すプラグインのフォルダ | **MCP クライアントのセッションを張り直したとき**。セッション開始時に取得したものに固定される |
| Hub | プラグインが auto-spawn。プラグインと同じ `qgis_puppeteer` のコピーで動く | Hub プロセスを kill したとき。Worker が数秒で新しい Hub を立て直して再接続する。MCP クライアントが繋がっている間は idle 終了しないので、放っておくと古いまま |
| Worker（プラグイン） | QGIS のプラグインフォルダ（`QGIS_PLUGINPATH` 等）の `qgis_puppeteer` | QGIS を起動し直したとき |

手順:

1. プラグインのフォルダを更新する。コピーで入れたなら新しいものをコピーし直す
   （ジャンクションなら `git pull` で済む）
2. <a id="stop-the-hub"></a>Hub プロセスを止める。プラグインが起こした Hub の pid は、Hub ファイル
   （既定 `%LOCALAPPDATA%\qgis_puppeteer\hub.json`）の `pid` にある:
   ```powershell
   Stop-Process -Id (Get-Content "$env:LOCALAPPDATA\qgis_puppeteer\hub.json" | ConvertFrom-Json).pid
   ```
   QGIS は起動したままでよい — Worker が数秒で
   Hub を立て直して再接続する。**instance_id は変わる**（grace は Hub の
   メモリ上の状態なので、Hub と一緒に消える。引き継がれるのは Worker 側だけが
   切れて同じ Hub に戻る場合）。`launch_token` / label のセレクタと `use_instance()` で固定した宛先は
   そのまま効く。プラグインのフォルダを新しくしたなら QGIS も起動し直す
   （QGIS の中の Worker は、起動したときのコードのまま）
3. **MCP クライアントのセッションを張り直す**（Claude Desktop なら再起動、
   Claude Code なら `/mcp` で reconnect か新セッション）

3 を飛ばすと、古い gateway が新しい Hub に繋ぎに行く。gateway は再起動された
Hub への再接続を自分で張り直すが、新しいフィールドやツールは知らないままなので
挙動が食い違う。

### gateway が二重に立っていないか確認する

Claude Desktop の `claude_desktop_config.json` にも `qgis-puppeteer` を定義して
いると、Desktop の Code タブのセッションには **Desktop が立てた gateway と
`.mcp.json` の gateway の両方**が同じ名前で注入される。ツール一覧と呼び出しは
片方（Desktop 側）に流れるので、`.mcp.json` をいくら新しくしても効かない。
症状は「ツール一覧に新しいツール（`qgis_wait_ready` など）が無い」「gateway.log
に何も書かれない」「一部のツールだけ本文なしの `Error executing tool` で落ちる」。

```powershell
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'gateways\.mcp|_mcp_bootstrap' } |
  Select-Object ProcessId, ParentProcessId, CreationDate, CommandLine
```

gateway（`_mcp_bootstrap.py` か `python -m qgis_puppeteer.gateways.mcp`）が複数あり、親が `Claude.exe`（Desktop）
と `claude.exe`（Code CLI）に分かれていればこれ。Desktop 側の定義を消すか、
両方を同じものに揃える。

どのビルドが応答しているかは、gateway が起動時に名乗る 1 行で照合できる
（stderr と `gateway.log` の両方に出る）:

```
INFO Gateway qgis-puppeteer 0.1.0, not installed with pip (QGIS plugin or source), code at C:\…\python\plugins\qgis_puppeteer, fingerprint 3f9a1c07b2e4, pid 12345, python 3.13.5
```

### QGIS のプラグインと pytest 側の版の食い違い

QGIS のプラグインの版（`package_version`）は、`list_instances` / MCP の `qgis_list_instances`
に出る。MCP では、サーバと版が違う QGIS に `version_note` も付く。古いプラグインに無い引数を
渡すと、実行せずに `invalid_argument`（`… does not know the parameter(s) …`）になる。
その QGIS のプラグインを、呼ぶ側と同じ版にする。

pytest 側と QGIS が、別の場所や別の時点のプラグインのフォルダを読んでいることがある。
フォルダは commit の情報を持たないので、両方が、共通で使うコードの中身から**指紋**
（12 桁の 16 進）を作る。同じ中身なら同じになる（改行の違いは数えない）。

- Worker は登録のときに指紋を送り、`list_instances` / MCP の `qgis_list_instances`
  の `source_fingerprint` に出る（旧プラグインは `null`）
- pytest は session の QGIS が使える状態になったとき（`qgis_hub_ready`）に 1 回、
  自分の qgis-puppeteer の指紋と比べる。食い違っていれば
  `pytest_qgis_puppeteer.QgisPluginMismatchWarning` を出す（失敗にはしない）。
  旧プラグインで指紋が無いときも、比べられないことを警告する。失敗にしたいときは
  `-W error::pytest_qgis_puppeteer.QgisPluginMismatchWarning`
- MCP の gateway は、起動時に名乗る 1 行に自分の指紋を入れる（`fingerprint …`）。
  `qgis_list_instances` の `source_fingerprint` と比べる

片側にしか入っていない修正は効かないので、pytest の環境は、テストの QGIS が読むのと同じ版の
プラグインに[つなぐ](#connect-python)。

