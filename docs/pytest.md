# pytest で QGIS を起こして試す

このページでは、pytest が QGIS を起こす方法と、その設定を説明する。起動の構成を変える、
失敗の原因を調べる、失敗の後に QGIS を起こし直す、といった使い方と、全部の設定の表もある。

- インストールと最初のテストは [使い始める](getting-started.md#start-pytest) を参照。
- 部品の探し方と Locator の使い方は [部品を指定して操作する](widgets.md#selector) を参照。

## テストの流れ

pytest は、`qgis` fixture を使う最初のテストの前に、自分用の Hub と QGIS を 1 つずつ起こす。
Hub は、pytest と QGIS の間で呼び出しを渡すプロセスである。同じ QGIS を、以後のテストも使う。
このページでは、この QGIS を「session の QGIS」と呼ぶ。

```mermaid
sequenceDiagram
    participant P as pytest
    participant H as Hub
    participant Q as QGIS
    P->>H: 起こす
    P->>Q: 起こす
    Q->>H: 登録する
    P->>Q: 使えるまで待つ
    loop テストごと
        P->>Q: テスト本体の操作
        P->>Q: 例外とメッセージを調べる
        P->>P: fixture の後片付け
    end
    P->>Q: 閉じる
    P->>H: 止める
```

テストの後に調べる内容は [画面に出ない失敗](hidden-failures.md) にある。

### fixture

| fixture | scope | 内容 |
|---|---|---|
| `qgis` | function | QGIS を操作するオブジェクト（`E2EAutomationClient`）。ふつうはこれだけを使う |
| `qgis_client` | session | `qgis` と同じオブジェクト。これだけを使うテストでは、session の QGIS を起こさない。`spawn_qgis()` に渡す |
| `qgis_process` | session | session の QGIS（`SessionQgis`）。`restart()` で起こし直し、`wait_for_exit()` で終わるのを待つ。dev モードでは `None` |
| `qgis_hub_ready` | session | session の QGIS が使えるまで待ち、最初の instance_id を返す |
| `qgis_startup_messages` | function | QGIS の起動の間に出たメッセージ（[起動の間のメッセージ](hidden-failures.md#startup-messages)） |

`qgis.use_instance(...)` で変えた宛先は、そのテストの中だけで効く。次のテストの `qgis` は、
また session の QGIS に届く。

pytest が起こす QGIS は信頼モードで動く。`qgis.execute_python(...)` は確認なしで走る
（[信頼モード](using-claude.md#trusted-mode)）。

### 例：ログイン画面を操作する

```python
def test_login(qgis):
    # プロジェクトを開くと、モーダルのログイン画面が出る。read() は画面が閉じるまで戻らないので、
    # タイマーから呼ぶ。直接呼ぶと execute_python() が時間切れになる
    qgis.execute_python("""
from qgis.PyQt.QtCore import QTimer
QTimer.singleShot(0, lambda: QgsProject.instance().read("C:/path/to/test_project.qgs"))
""")
    qgis.wait_for_modal(title_contains="Login")

    qgis.locator({"object_name": "username", "scope": "modal"}).fill("user")
    qgis.locator({"object_name": "password", "scope": "modal"}).fill("pass")
    qgis.locator({"object_name": "login_btn", "scope": "modal"}).click()

    qgis.wait_for_modal_closed()

    assert qgis.locator({"object_name": "status"}).get_text() == "Logged in"
```

## QGIS の起こし方を選ぶ

ほとんどのテストは session の QGIS で足りる。起動の構成を変えたいときや、ほかのテストの影響を
受けたくないときに、次の図で選ぶ。

```mermaid
flowchart TD
    A{"1 つのテストで<br/>QGIS が 2 つ以上要る"}
    A -->|はい| S["spawn_qgis()"]
    A -->|いいえ| B{"起動の構成を変える"}
    B -->|"いいえ"| C{"ほかのテストの<br/>影響を避ける"}
    C -->|いいえ| D["session の QGIS"]
    C -->|はい| F["fresh_qgis"]
    B -->|"1 つのテストだけ"| F
    B -->|"多くのテスト"| E["環境（env）"]
```

使い方は、[環境](#environments)、[`fresh_qgis`](#fresh-qgis)、[`spawn_qgis()`](#spawn-qgis) に
ある。環境は、プロファイル、QGIS の版、認証の有無などでテストを組に分けるときに使う。
QGIS の起動には、1 回に数秒から十数秒かかる。

<a id="launcher"></a>

## 起動のコマンドを設定する

### 実行ファイルを指定する

```toml
# pyproject.toml
[tool.pytest.ini_options]
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
qgis_args = ["--profile", "test"]
qgis_startup_timeout = 60
```

- `--profile` とプロファイルの名前は、別の要素に書く。`--profile=test` と書くと、QGIS は
  それを無視して `default` プロファイルで起動する。
- そのプロファイルに QGIS Puppeteer プラグインを入れて、有効にしておく。
- Hub は、QGIS に付いている Python で動く。pytest はその Python を `qgis_bin` の隣から
  探す（`qgis-ltr-bin.exe` なら `python-qgis-ltr.bat`、`qgis-bin.exe` なら
  `python-qgis.bat`）。無ければ `OSGEO4W_ROOT/bin` を探す。どちらにも無いときだけ、
  `qgis_python` にパスを書く。

### 独自の launcher を使う

環境変数などを準備するスクリプトから QGIS を起こす場合は、`qgis_command` にコマンド全体を書く。

```toml
[tool.pytest.ini_options]
qgis_command = ["scripts/launcher.bat", "--config", "e2e"]
qgis_python = "C:/Program Files/QGIS 3.34.6/bin/python-qgis-ltr.bat"
```

- `qgis_command` があれば、どこに書いた `qgis_bin` と `qgis_args` よりも優先する。このとき
  `qgis_bin` は、Hub の Python を探すためにだけ使う。
- launcher は、受け取った環境変数を全部 QGIS に渡すこと。pytest は `QPUPPETEER_HUB_FILE`
  と `QPUPPETEER_LAUNCH_TOKEN` などで、自分が起こした QGIS を見分ける。渡さないと、起動の待ちが
  時間切れになる。
- Windows の `.bat` / `.cmd` には、`%` と `"` を含む引数を渡せない。`&` `|` `<` `>` `^` を
  含む引数は、空白も含む場合だけ渡せる。渡せない引数は、QGIS を起こす前に `ValueError` に
  なる。その値は環境変数で渡すこと。

どちらの方法でも、プログラムのパスは相対パスで書ける。ini と `qgis_environments.toml` のパスは
pytest の rootdir から、CLI 引数と環境変数のパスは pytest を起動したフォルダから数える。

<a id="diagnostics"></a>

## 失敗の原因を調べる（診断バンドル）

`qgis` か `qgis_client` を使うテストの本体が失敗すると、pytest は調べるための記録を保存する。
場所は `outputs/diagnostics/<テスト名>_<日時>/` である。

QGIS の中の例外やメッセージで失敗にしたテストでも保存する。fixture の準備と後片付けのエラーでは
保存しない。

| ファイル | 内容 |
|---|---|
| `traceback.txt` | pytest の失敗の文 |
| `screenshot.png` | 地図の画像。メインウィンドウとダイアログは写らない |
| `snapshot_ui.json` | 画面の部品の一覧。開いていたダイアログはここで分かる |
| `actions.jsonl` | テストが QGIS に送った呼び出し。1 行に 1 つ |
| `screenshots/` | 呼び出しごとの地図の画像。`actions.jsonl` の `screenshot_path` が指す |
| `uncaught_exceptions.json` | QGIS の中で捕まらなかった Python 例外。あるときだけ |
| `qgis_messages.jsonl` | QGIS のメッセージログ |
| `meta.json` | テストの名前、起動の設定、例外、環境の名前。記録を取れなかった QGIS は `not_collected` に理由がある |
| `list_instances.json` | つながっていた QGIS の一覧 |
| `hub_stdout.log` / `hub_stderr.log` | Hub の出力の最後の 500 行 |
| `fresh_qgis.json` / `spawn_stdout.log` / `spawn_stderr.log` | `fresh_qgis` のテストだけ。その QGIS の情報と出力 |
| `qgis-<名前>/` | ほかにもつながっている QGIS があるとき、その画像、部品の一覧、例外、メッセージ |

保存する場所は `qgis_diag_dir` で変えられる。相対パスは pytest を起動したフォルダから数える。
呼び出しごとの画像が要らなければ、`qgis_diag_capture_screenshots = false` にする。

CI では、`outputs/` を成果物として保存しておくと、失敗の原因を後から調べられる。

<a id="environments"></a>

## 環境ごとにテストを分ける

起動の構成が違うテストの組があるときは、`qgis_environments.toml` に環境（env）を書き、テストを
環境に割り当てる。

### 環境を書く

```toml
# qgis_environments.toml
[[environments]]
name = "smoke"
description = "基本のテスト"
qgis_args = ["--profile", "test"]

[[environments]]
name = "with_auth"
qgis_args = ["--profile", "auth_test"]
env = { MYAPP_AUTH_ENABLED = "1" }

[[environments]]
name = "qgis_lts"
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
qgis_args = ["--profile", "test"]

[default_environment]
strategy = "named"
default_name = "smoke"
```

このファイルは、pytest の rootdir の直下か、その下の `test_e2e/` に置く。両方にあれば、直下の
ファイルを使う。

| 表 | キー |
|---|---|
| `[[environments]]` | `name`（必須）、`description`、`extends`、`qgis_bin`、`qgis_args`、`qgis_command`、`qgis_python`、`env` |
| `[default_environment]` | `strategy`（`named` か `fail`。既定は `named`）、`default_name`（`named` なら必須） |

- 書いていない項目は、ini の値を使う。`qgis_args = []` は「引数なし」という意味で、ini の値を
  使わない。
- 知らないキーがあると、pytest はテストを始めずに `UsageError` で止まる。

### 共通の設定をまとめる（`extends`）

`extends` に、ファイルの中で先に書いた環境の名前を書くと、その設定を引き継ぐ。

```toml
[[environments]]
name = "base"
qgis_args = ["--profile", "test"]
env = { MYAPP_LOG_LEVEL = "DEBUG" }

[[environments]]
name = "base_with_auth"
extends = "base"
qgis_args = ["--nologo"]              # ["--profile", "test", "--nologo"] になる
env = { MYAPP_AUTH_ENABLED = "1" }    # base の env に足す
```

| 項目 | 引き継ぎ方 |
|---|---|
| `qgis_bin`、`qgis_python`、`qgis_command` | 書けば置き換える |
| `qgis_args` | 元の環境の引数の後ろに足す |
| `env` | 元の環境の変数に足す。同じ名前の変数は置き換える |
| `description` | 引き継がない |

### テストを割り当てる

```python
import pytest


@pytest.mark.qgis_env("with_auth")
def test_login_flow(qgis): ...


@pytest.mark.qgis_env("smoke", "qgis_lts")  # どちらの環境でも動かす
def test_open_project(qgis): ...
```

ファイル全体に付けるときは、`pytestmark = pytest.mark.qgis_env("with_auth")` と書く。
定義に無い名前を書くと、テストを始める前に `UsageError` になる。

| `strategy` | 印の無いテスト | `--qgis-env` を省いたとき |
|---|---|---|
| `named` | 選んだ環境で動く | `default_name` の環境で動く |
| `fail` | `UsageError` で止まる | どのテストも動かない（終了コード 5）。`--qgis-env` を必ず付ける |

### 環境を選んで動かす

```bash
pytest --qgis-env=smoke              # 1 つの環境
pytest --qgis-env=smoke,with_auth    # 2 つの環境を順に
pytest --qgis-env=all                # 全部の環境を順に
pytest --qgis-list-envs              # 環境の一覧を出して終わる
```

環境で動くとき、診断バンドルは `outputs/<環境の名前>/diagnostics/` に入る。

2 つ以上の環境を選ぶと、pytest は環境ごとに pytest を 1 回ずつ動かし、最後に終了コードをまとめる。
環境ごとの件数と失敗したテストの名前は `outputs/summary.json` に書く。
pytest-xdist との組み合わせは確かめていない。

| 環境ごとの結果 | 全体の終了コード |
|---|---|
| 全部が成功 | 0 |
| どれかでテストが失敗 | 1 |
| 一部の環境に、動かすテストが無い | その環境は数えない。`--qgis-env-strict` を付けると 1 |
| どの環境にも、動かすテストが無い | 5 |
| どれかが途中で止まった（0、1、5 以外） | その終了コード。残りの環境は動かさない |

`--maxfail=N` は、全部の環境の失敗を合わせて数える。N に届くと、残りの環境は動かさない。

### JUnit XML をまとめる

2 つ以上の環境を選んで `--junit-xml=report.xml` を付けると、全部の結果が `report.xml` に入る。
環境ごとに `<testsuite name="<環境の名前>">` が 1 つでき、テストの `classname` は
`<環境の名前>::<元の classname>` になる。動かさなかった環境は skipped、結果を残さずに止まった環境は error のテスト 1 件として入る。

pytest-html や pytest-cov のレポートはまとめない。最後の環境の分だけが残る。全部残すには、
環境を 1 つずつ選び、出力先を変えて動かすこと。

<a id="fresh-qgis"></a>

## 1 つのテストだけ新しい QGIS で動かす（`fresh_qgis`）

`@pytest.mark.fresh_qgis` を付けたテストは、専用の QGIS で動く。`qgis` fixture は自動でその QGIS に
届く。テストが終わると、pytest はその QGIS を閉じる。

```python
import pytest


@pytest.mark.fresh_qgis(args=["--nocustomization"], env={"MYAPP_LOG_LEVEL": "DEBUG"})
def test_without_customization(qgis):
    assert qgis.execute_python("_result = len(QgsProject.instance().mapLayers())") == 0
```

| 引数（どれも省ける） | 内容 |
|---|---|
| `args` | `qgis_args` の後ろに足す引数。`qgis_command` を使うときは、そのコマンドの後ろに足す |
| `env` | 足す環境変数。環境の `env` と同じ名前なら、こちらを使う |
| `register_timeout_s` | 起動を待つ秒数。省くと `qgis_startup_timeout` |

`qgis_bin` は変えられない。変えるときは、環境か `spawn_qgis()` を使う。

- session の QGIS は止めない。テストの間は 2 つの QGIS が動く。
- その QGIS のラベルは `fresh-<テスト名>` である。

<a id="wait-for-exit"></a>

### QGIS を終了する操作を試す

QGIS を終了する操作の後で `qgis.wait_for_exit()` を呼ぶと、QGIS が終わるまで待つ。
`fresh_qgis` と組み合わせると、ほかのテストに影響しない。

```python
import time

import pytest

ACTIVE_TASKS = """
from qgis.core import QgsApplication
_result = QgsApplication.taskManager().countActiveTasks()
"""


@pytest.mark.fresh_qgis
def test_exit(qgis):
    while qgis.execute_python(ACTIVE_TASKS):  # 起動の直後に動いているタスクが終わるまで待つ
        time.sleep(0.5)
    qgis.execute_python("""
from qgis.PyQt.QtCore import QTimer
QTimer.singleShot(0, iface.actionExit().trigger)
""")
    qgis.wait_for_exit(timeout_s=30)
```

- タスクが動いている間に終了しようとすると、QGIS は確認を出し、終了しない。QGIS 4 は起動の直後に
  フォントを入れるタスクを動かすので、例ではタスクが終わるのを待っている。確認に「はい」と答えても
  タスクを取り消すだけで、もう一度終了の操作が要る。
- 保存の確認など、ほかの確認が出るなら、[dialog handler](dialogs-and-map.md#dialog-handler) で答える。
- 時間内に終わらなければ `TimeoutError` になる。`wait_for_exit()` は、QGIS に終了を頼まない。
- session の QGIS を終了したときは、続けて使う前に `qgis_process.restart()` を呼ぶ。
- pytest が起こしていない QGIS（dev モードなど）では `RuntimeError` になる。
- QGIS が終わった後は例外を調べられないので、警告 `QgisCheckSkippedWarning` が出る。テストは
  失敗しない。

<a id="restart-after-failure"></a>

## 失敗の後に QGIS を起こし直す

失敗したテストは、開いたままのダイアログや、読み込んだレイヤを QGIS に残すことがある。後の
テストがそのせいで失敗するのを防ぐには、`qgis_auto_fresh_after_failure` を設定する。

```toml
[tool.pytest.ini_options]
qgis_auto_fresh_after_failure = "session"
```

次の図は、テストが失敗した後の動きである。`session` は session の QGIS を起こし直す。`true` は次の
1 つのテストだけを別の QGIS で動かし、元の QGIS はそのまま残す。

```mermaid
flowchart TD
    F["テストが失敗"] --> V{"設定の値"}
    V -->|"false（既定）"| N["同じ QGIS を<br/>使い続ける"]
    V -->|session| R["session の QGIS を<br/>起こし直す"]
    R --> R2["以後のテストは<br/>新しい QGIS"]
    V -->|true| T["次の 1 つだけ<br/>fresh_qgis で動かす"]
    T --> T2["その後は<br/>元の QGIS に戻る"]
```

ふつうは `session` を使う。`true` では、問題の残った QGIS に戻るので、後のテストがまた
失敗することがある。

- 起こし直すのは、次に `qgis` を使うテストの準備のときである。
- QGIS を使うテストの後片付けのエラーも、失敗に数える。`qgis` の準備が済んだ後の、ほかの fixture の
  準備のエラーも同じである。QGIS を起動できなかったエラーは数えない。
- `session` では、`fresh_qgis` のテストが失敗しても起こし直さない。
- `session` は、dev モードと、`qgis_process` を[上書き](#fixture-override)したときには効かない。

### 決まったテストの前に起こし直す

失敗の有無に関係なく起こし直すには、`@pytest.mark.qgis_restart_before` を付ける。

```python
@pytest.mark.qgis_restart_before
def test_import_into_database(qgis): ...
```

テストや fixture の中から起こし直すには、`qgis_process.restart()` を呼ぶ。QGIS の instance_id は
変わるが、`qgis` と `qgis_client` はそのまま新しい QGIS に届く。

<a id="spawn-qgis"></a>

## 好きなときに QGIS を起こす（`spawn_qgis()`）

`spawn_qgis()` は、`with` の間だけ QGIS を起こす。起動の引数を試すテストや、2 つの QGIS を比べる
テストで使う。

```python
from pytest_qgis_puppeteer import spawn_qgis

QGIS_BIN = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"


def test_same_plugins(qgis_client):
    with spawn_qgis(
        automation_client=qgis_client,
        qgis_bin=QGIS_BIN,
        args=["--profile", "test_a"],
        label="worker-A",
    ) as a, spawn_qgis(
        automation_client=qgis_client,
        qgis_bin=QGIS_BIN,
        args=["--profile", "test_b"],
        label="worker-B",
    ) as b:
        code = "from qgis.utils import active_plugins; _result = sorted(active_plugins)"
        plugins_a = qgis_client.execute_python(code, instance=a.instance_id)
        plugins_b = qgis_client.execute_python(code, instance=b.instance_id)
        assert plugins_a == plugins_b
```

呼び出しの宛先は `instance=` で選ぶ。1 つの QGIS を続けて使うなら、
`qgis_client.use_instance(a.instance_id)` を呼ぶ。宛先の選び方は
[複数の QGIS](multiple-qgis.md#choose-qgis) にある。

| 引数 | 既定 | 内容 |
|---|---|---|
| `automation_client` | 必須 | `qgis_client` fixture |
| `qgis_bin` | なし | QGIS の実行ファイル。ini の値は使わない |
| `args` | なし | `qgis_bin` に渡す引数のリスト |
| `command` | なし | 起動のコマンド全体のリスト。`qgis_bin`、`args` とは一緒に使えない |
| `env` | なし | 足す環境変数。値は文字列かパス |
| `register_timeout_s` | `60.0` | 使えるまで待つ秒数 |
| `graceful_shutdown_timeout_s` | `15.0` | 閉じるのを待つ秒数。過ぎると強制終了する |
| `label` | 自動 | QGIS の名前（[ラベル](multiple-qgis.md#labels)） |

返るオブジェクト（`SpawnedWorker`）には `instance_id`、`label`、`pid` と、`wait_for_exit(timeout_s=30)`、
`captured_stdout()`、`captured_stderr()` がある。launcher を通すと、`pid` は launcher のものである。
QGIS が終わったかどうかは、`pid` ではなく `wait_for_exit()` で確かめること。

### 起動に失敗したとき

| 例外 | 意味 |
|---|---|
| `ValueError` | 引数やラベルの書き方が正しくない。QGIS は起こしていない |
| `OSError` | プログラムを起こせなかった（ファイルが無いなど） |
| `WorkerLaunchFailed` | QGIS が登録する前に、起動のコマンドが 0 以外で終わった。`returncode` と `stderr_tail` がある |
| `WorkerRegisterRejected` | Hub が登録を断った。同じラベルの QGIS があるときなど |
| `WorkerRegisterTimeout` | 時間内に使えるようにならなかった（[直し方](troubleshooting.md#did-not-register)） |

`WorkerLaunchFailed` と `WorkerRegisterRejected` は、`WorkerRegisterTimeout` の子クラスである。
どの場合も、pytest は起こした QGIS を止める。Windows では、pytest を強制終了したときも止まる。
Linux と macOS では、`SIGKILL` で止めると QGIS が残ることがある。

重いプロジェクトを開く QGIS では、`register_timeout_s` を長くする。

### module などで 1 つの QGIS を共有する

`spawn_qgis_fixture()` は、`spawn_qgis()` を fixture にする。`automation_client` を除いて、引数は
`spawn_qgis()` と同じである。

```python
# conftest.py
from pytest_qgis_puppeteer import spawn_qgis_fixture

plain_qgis = spawn_qgis_fixture(
    scope="module",
    qgis_bin="C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe",
    args=["--profile", "test"],
    yield_client=True,
)


# test_plain.py
def test_no_layers(plain_qgis):
    assert plain_qgis.execute_python("_result = len(QgsProject.instance().mapLayers())") == 0
```

`scope` の既定は `"module"` である。`yield_client=True` なら、fixture の値は、その QGIS に届く `qgis_client`
である。既定の `False` では `SpawnedWorker` なので、宛先は自分で選ぶ。

<a id="dev-mode"></a>

## 開いている QGIS でテストを動かす（dev モード）

テストを書いている間は、起動を待たずに、開いている QGIS でテストを動かせる。

```bash
export QPUPPETEER_E2E_USE_RUNNING_QGIS=1
pytest test_e2e/
```

PowerShell では `$env:QPUPPETEER_E2E_USE_RUNNING_QGIS = "1"`、cmd では
`set QPUPPETEER_E2E_USE_RUNNING_QGIS=1` と書く。

pytest は、`QPUPPETEER_HUB_FILE` が指す Hub につなぐ。この変数が無ければ、QGIS のプラグインが起こした
既定の Hub につなぐ。Hub が動いていなければ、テストは準備のエラーになる。別の機械や WSL から
使う方法は [別の機械の QGIS](multiple-qgis.md#remote) にある。

| 機能 | dev モードでの動き |
|---|---|
| `fresh_qgis`、`spawn_qgis()` | そのテストを skip する |
| 例外、メッセージ、残った状態の検査 | しない |
| `qgis_restart_before`、`qgis_auto_fresh_after_failure = "session"` | 起こし直さない |
| `qgis_auto_fresh_after_failure = "true"` | 失敗の次のテストを skip する |
| `pytest_qgis_before_spawn`、`pytest_qgis_ready` | 呼ばない |
| `execute_python()` | 信頼モードでない QGIS では `ConfirmationRequiredError` になる（[信頼モード](using-claude.md#trusted-mode)） |

<a id="before-spawn"></a>

## 起動の前と後に準備をする（フック）

`conftest.py` に次のフックを書くと、pytest が QGIS を起こすたびに呼ぶ。

| フック | 呼ばれるとき | できること |
|---|---|---|
| `pytest_qgis_before_spawn(config, kind)` | QGIS を起こす直前 | 引数と環境変数を足す |
| `pytest_qgis_ready(config, client, instance_id, kind)` | その QGIS を初めて使うテストの準備のとき | ログインなど、アプリの準備を済ませる |

`kind` は、最初の session の QGIS なら `"session"`、起こし直しなら `"restart"`、`fresh_qgis` なら
`"fresh"` である。`spawn_qgis()` を直接使うときは、どちらも呼ばない。

フックの中で例外が出ると、そのテストの準備のエラーになる。

### 例：起動ごとに新しいプロファイルを作る

`pytest_qgis_before_spawn` は、`{"args": [...], "env": {...}}` を返す。どちらも省ける。足すものが
無ければ `None` を返す。

次の例は、テストに要るプラグインだけを入れた新しいプロファイルを、一時フォルダに作る。

```python
# conftest.py
import shutil
import tempfile
from pathlib import Path

# テストに要るプラグインのフォルダを入れておく場所。qgis_puppeteer も入れる
PLUGINS = Path(__file__).parent / "e2e_plugins"


def pytest_qgis_before_spawn(config, kind):
    root = Path(tempfile.mkdtemp(prefix="qgis-e2e-"))
    profile = root / "profiles" / "e2e"
    plugins = profile / "python" / "plugins"
    shutil.copytree(PLUGINS, plugins)
    enabled = "\n".join(f"{p.name}=true" for p in plugins.iterdir() if p.is_dir())
    (profile / "QGIS").mkdir()
    # QGIS 4 では QGIS4.ini
    (profile / "QGIS" / "QGIS3.ini").write_text(f"[PythonPlugins]\n{enabled}\n", encoding="utf-8")
    config.add_cleanup(lambda: shutil.rmtree(root, ignore_errors=True))
    return {"args": ["--profiles-path", str(root), "--profile", "e2e"]}
```

- この方法を使うときは、`qgis_args` に `--profile` を書かない。
- `--profiles-path` には、`profiles` フォルダの親を渡す。
- `processing` など、QGIS に付いているプラグインは、新しいプロファイルでも有効である。止めるには、同じ
  `[PythonPlugins]` に `processing=false` と書く。
- `qgis_command` で launcher を使う場合、足した `args` は launcher の引数になる。launcher が QGIS に
  渡さないなら、`args` の代わりに `{"env": {"QGIS_CUSTOM_CONFIG_PATH": str(root)}}` を返す。この
  場合、QGIS は `default` プロファイルを使うので、プロファイルを `profiles/default` に作る。

環境の `env` や `fresh_qgis` の `env` にある変数は、フックの値より優先する。2 つのフックが同じ変数に
違う値を返すと `UsageError` になる。

<a id="ready-hook"></a>

### 例：ログインを済ませてからテストを始める

`pytest_qgis_ready` の `client` は、その QGIS に届く `qgis_client` である。

```python
# conftest.py
def pytest_qgis_ready(config, client, instance_id, kind):
    client.wait_for_modal(title_contains="Login", timeout_s=30)
    client.locator({"object_name": "username"}).fill("user")
    client.locator({"object_name": "password"}).fill("pass")
    client.locator({"object_name": "login_btn"}).click()
    client.wait_for_modal_closed()
```

このフックの呼び出しは、診断バンドルの `actions.jsonl` に入らない。フックが失敗すると、次にその QGIS
を使うテストでもう一度呼ぶ。

<a id="fixture-override"></a>

## QGIS の起こし方を自分で書く（fixture の上書き）

設定とフックで足りないときは、`conftest.py` で `qgis_process` fixture を上書きする。ほかの fixture は
そのまま使える。

```python
# conftest.py
import pytest
from pytest_qgis_puppeteer import spawn_qgis


@pytest.fixture(scope="session")
def qgis_process(qgis_client):
    with spawn_qgis(
        automation_client=qgis_client,
        command=["scripts/launcher.bat", "--name", "e2e"],
        env={"MYAPP_CONFIG": "e2e"},
    ) as worker:
        yield worker
```

- `subprocess.Popen` ではなく `spawn_qgis()` を使う。`Popen.terminate()` は launcher だけを止め、
  QGIS が残ることがある。
- 上書きすると、session の QGIS の起こし直しと、この QGIS への `pytest_qgis_before_spawn` は効かない。
- `qgis_bin`、`qgis_args`、`qgis_command` と環境の `env` も、この QGIS には効かない。
- dev モードでは `spawn_qgis()` が skip するので、`qgis` を使うテストは全部 skip になる。

<a id="settings"></a>

## 設定の一覧

設定は、`pyproject.toml` の `[tool.pytest.ini_options]` か `pytest.ini` に書く。入・切の値には
`true` / `false` のほか、`yes` / `no`、`on` / `off`、`1` / `0` も書ける。値の書き間違いは、テストを
始める前に `UsageError` になる。

### QGIS の起動

同じ設定が何か所にもあるときは、CLI 引数、環境変数、`qgis_environments.toml`、ini の順に優先する。

| ini | CLI 引数 | 環境変数 | 内容 |
|---|---|---|---|
| `qgis_bin` | `--qgis-bin` | `QPUPPETEER_QGIS_BIN` | QGIS の実行ファイル |
| `qgis_args` | `--qgis-args` | `QPUPPETEER_QGIS_ARGS` | QGIS に渡す引数 |
| `qgis_command` | `--qgis-command` | `QPUPPETEER_QGIS_COMMAND` | 起動のコマンド全体。`qgis_bin` と `qgis_args` の代わりに使う |
| `qgis_python` | `--qgis-python` | `QPUPPETEER_QGIS_PYTHON` | Hub を動かす、QGIS 付属の Python。省くと `qgis_bin` の隣から探す |
| `qgis_startup_timeout` | なし | なし | 起動した QGIS が使えるまで待つ秒数。既定は `60` |

`qgis_args` と `qgis_command` は、`pyproject.toml` ではリストで書く。ほかの場所では、
`--qgis-args="--profile test"` のように 1 つの文字列で書く。空白を含む値は `"` で囲む。
`pytest.ini` では `\` が消えるので、パスは `C:/path/to/data.qgz` のように書く。`--qgis-args=""` は
「引数なし」という意味である。

### 失敗の記録とテストの判定

| ini | 既定 | 内容 |
|---|---|---|
| `qgis_diag_dir` | `outputs/diagnostics` | [診断バンドル](#diagnostics)を保存する場所 |
| `qgis_diag_capture_screenshots` | `true` | 呼び出しごとに地図の画像を撮る |
| `qgis_auto_fresh_after_failure` | `false` | [失敗の後に起こし直す](#restart-after-failure)。`false`、`session`、`true` |
| `qgis_fail_on_uncaught_exception` | `true` | [捕まらなかった例外](hidden-failures.md#uncaught-exceptions)でテストを失敗にする |
| `qgis_fail_on_message_level` | 空（見ない） | この重さ以上の[メッセージ](hidden-failures.md#message-log)でテストを失敗にする。`info`、`warning`、`critical` |
| `qgis_message_allowlist` | なし | 上の判定で無視するメッセージ |
| `qgis_leftover_fail` | なし | [テストの後に残った状態](hidden-failures.md#leftover-state)のうち、エラーにする項目 |
| `qgis_leftover_warn` | なし | 同じ項目のうち、警告だけにする項目 |

### CLI 引数だけのもの

| CLI 引数 | 内容 |
|---|---|
| `--qgis-env` | 動かす環境。`NAME`、`A,B`、`all` |
| `--qgis-list-envs` | 環境の一覧を `名前<TAB>説明` の形で出して終わる |
| `--qgis-env-strict` | 2 つ以上の環境を選んだとき、動かすテストの無い環境を失敗にする |
| `--qgis-hub-address` | dev モードで、Hub ファイルのアドレスの代わりにつなぐ `host:port` |

### marker

| marker | 内容 |
|---|---|
| `qgis_env(*names)` | テストを[環境](#environments)に割り当てる |
| `fresh_qgis(args=[...], env={...}, register_timeout_s=...)` | [新しい QGIS](#fresh-qgis) で動かす |
| `qgis_restart_before` | テストの前に session の QGIS を起こし直す。`fresh_qgis` のテストでは効かない |
| `qgis_allow_message(pattern=None, *, tag=None, source=None)` | そのテストで無視する[メッセージ](hidden-failures.md#message-log) |
| `qgis_leftover_expected(*items, reason=None)` | そのテストが残すと分かっている[状態](hidden-failures.md#leftover-state) |

<a id="coverage"></a>

## カバレッジを測る

テストのコードは pytest のプロセスで動き、プラグインのコードは QGIS のプロセスで動く。
`pytest --cov=...` で測れるのは pytest のプロセスだけである。QGIS の中のコードは、coverage.py の子プロセスの
計測で測る。pytest は環境変数を QGIS に引き継ぐので、プラグインのコードを変える必要はない。

1. QGIS の Python に coverage を入れる。

   ```bash
   <qgis-python> -m pip install coverage
   ```

2. [`examples/coverage/.coveragerc`](../examples/coverage/.coveragerc) をプロジェクトのフォルダに写し、
   `source` に自分のパッケージの名前を書く。
3. [`examples/coverage/startup.py`](../examples/coverage/startup.py) を、テスト用プロファイルの
   `python/startup.py` に置く。環境変数 `COVERAGE_PROCESS_START` があるときだけ計測を始める。
4. 環境変数を設定して、テストを動かす。

   ```bash
   export COVERAGE_PROCESS_START="$PWD/.coveragerc"
   export COVERAGE_FILE="$PWD/.coverage"
   pytest test_e2e/
   coverage combine     # pytest と QGIS の記録を 1 つにまとめる
   coverage report -m
   ```

- 強制終了した QGIS の分は残らない。coverage は、QGIS がふつうに終わるときに記録を書く。
- dev モードの QGIS と独自の launcher では、2 つの環境変数を自分で QGIS に渡す。

`startup.py` を使わない方法と、QGIS の中と外でパスが違うときの設定は
[examples/coverage/README.md](../examples/coverage/README.md) にある。
