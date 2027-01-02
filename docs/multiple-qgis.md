# 複数の QGIS・別の機械

このページでは、いくつもの QGIS を同時に使うときの宛先の決め方と、別の機械や WSL から QGIS を操作する方法を
説明する。QGIS が 1 つで、操作する側も同じ機械なら、このページの設定は要らない。

QGIS も、操作する側（Claude、pytest、スクリプト）も、Hub という 1 つのプログラムにつながる。
Hub は QGIS と同じ機械で動き、呼び出しを宛先の QGIS に渡す。

```mermaid
flowchart LR
    C["Claude<br/>（MCP）"] --> H["Hub"]
    P["pytest"] --> H
    S["Python<br/>スクリプト"] --> H
    H --> A["QGIS<br/>label: A"]
    H --> B["QGIS<br/>label: B"]
    H --> N["QGIS<br/>label なし"]
```

上の図は、自分で起動した QGIS を使うときの形である。pytest は、ふつうは自分の Hub と QGIS を起動する。
起動済みの QGIS を pytest で使うときは [dev モード](pytest.md#dev-mode) にする。

<a id="labels"></a>

## QGIS に label を付ける

QGIS を起動する前に、環境変数 `QPUPPETEER_WORKER_LABEL` で名前を付ける。

```bat
set QPUPPETEER_WORKER_LABEL=A
start "" "C:\Program Files\QGIS 3.34.6\bin\qgis-ltr-bin.exe" --profile qgis-a

set QPUPPETEER_WORKER_LABEL=B
start "" "C:\Program Files\QGIS 3.34.6\bin\qgis-ltr-bin.exe" --profile qgis-b
```

label は 1〜128 文字である。数字だけの label と、`@` で始まる label は使えない。
label を付けない QGIS には、Hub が `roads-1234` のような名前を付ける。この名前は起動のたびに変わる。
QGIS Puppeteer プラグインは、どちらのプロファイルにも入れて有効にする。

### 同じ label の QGIS を 2 つ起動したとき

| 起動するときの環境変数 | 結果 |
|---|---|
| なし（既定） | 後の QGIS は登録されず、[`label_conflict`](troubleshooting.md#label-conflict) になる |
| `QPUPPETEER_WORKER_TAKEOVER=1` | 後の QGIS が label を引き継ぐ。前の QGIS は Hub から外れ、つなぎ直さない |
| `QPUPPETEER_WORKER_LABEL_SUFFIX=1` | 後の QGIS は `A (2)` という label になる |

前の QGIS が終わっていれば、同じ label ですぐに起動し直せる。前の QGIS が終わるのを待たずに起動し直すなら、
`QPUPPETEER_WORKER_TAKEOVER=1` を付ける。

<a id="choose-qgis"></a>

## 宛先の QGIS を選ぶ

呼び出しの宛先は、次の順で決まる。QGIS が 1 つだけなら、何も指定しなくてよい。

```mermaid
flowchart TD
    A{"呼び出しに<br/>instance がある？"} -- "ある" --> B["その QGIS"]
    A -- "ない" --> C{"use_instance で<br/>固定した？"}
    C -- "した" --> D["固定した QGIS"]
    C -- "していない" --> E{"使える QGIS は<br/>いくつ？"}
    E -- "1 つ" --> F["その QGIS"]
    E -- "2 つ以上" --> G["instance_ambiguous"]
    E -- "ない" --> H["instance_not_found<br/>か disconnected"]
```

`instance` と `use_instance` には、次のどれかを渡す。上にあるものから先に調べる。

| 指定 | 例 | 再起動のあと |
|---|---|---|
| launch token | `lt-3f9a0c4e7b2d18a65c01` | 変わる |
| label（`@` を付けてもよい） | `A` / `@A` | 同じ label で起動すれば使える |
| instance ID | `w-7c3e9b204d8a61f05b2e` | 変わる |
| プロジェクト | `roads` / `roads.qgz` / `C:/path/to/roads.qgz` | 同じプロジェクトを開けば使える |

同じ名前のプロジェクトを 2 つの QGIS で開いているなら、フルパスか label を使う。pid では選べない。

### Claude（MCP）

`qgis_list_instances` で一覧を読み、`qgis_use_instance` に `selector`（label など）を渡すと、以後の宛先が
固定される。1 回だけ別の QGIS に送るには、ツールの `instance` 引数を使う。

`label` を付けて起動した QGIS は、同じ label で起動し直せば、固定した宛先がそのまま使える。
label の無い QGIS と、[launch helper](#launch-token) で起動した QGIS は、起動し直したら `qgis_use_instance` を
もう一度呼ぶ。

### pytest

メソッドと Locator に `instance=` を渡す。2 つの QGIS を交互に操作するときは、この方法を使う。

```python
def test_two_qgis(qgis):
    qgis.click_widget({"object_name": "openButton"}, instance="A")
    qgis.locator({"object_name": "saveButton"}, instance="B").click()
```

`qgis.use_instance("A")` で宛先を固定できる。`use_instance(None)` で固定を外す。固定した宛先は、
テストが終わると元に戻る。

fixture が固定した宛先は、その fixture を引数か `usefixtures` に書いたテストだけで使われる。固定できる宛先は
1 つなので、「A 用」と「B 用」の fixture を 1 つのテストで使うと、後の fixture の宛先になる。
テストの中で QGIS を起動するには [`spawn_qgis()`](pytest.md#spawn-qgis) を使う。

### Python スクリプト

呼び出しごとに `instance=` を渡す。一覧は `await client.list_instances()` で読む。各項目に `label`
`instance_id` `project` `state` などがある。

```python
await client.call("qgis_list_layers", instance="A")
```

### 一覧の `state`

| `state` | 意味 | 呼び出し |
|---|---|---|
| `active` | 応答している | すぐに実行される |
| `unresponsive` | 20 秒以上応答が無い。重い処理の途中のことが多い | 受け付ける。QGIS が空いてから実行される |
| `disconnected` | 接続が切れて、60 秒間だけ再接続を待っている | `instance_disconnected` になる |

`disconnected` は、`list_instances(include_disconnected=True)` のときだけ一覧に出る。

<a id="launch-token"></a>

## 自分が起動した QGIS を確実に見分ける

launch helper で QGIS を起動すると、その QGIS だけの番号（launch token）が付く。
[QGIS Puppeteer をつないだ](getting-started.md#connect-python) Python 環境で実行する。

```bat
python -m qgis_puppeteer.launcher --label A -- "C:\Program Files\QGIS 3.34.6\bin\qgis-ltr-bin.exe" --profile qgis-a
```

最初の行に `launch_token=lt-...` が出る。コマンドは QGIS が終わるまで戻らず、QGIS の終了コードを返す。

スクリプトから起動するときは、`--print-token` で番号だけを作り、環境変数で QGIS に渡す。

```python
import os
import subprocess
import sys

command = [sys.executable, "-m", "qgis_puppeteer.launcher", "--print-token"]
out = subprocess.run(command, capture_output=True, text=True, check=True).stdout
token = out.strip().removeprefix("launch_token=")

qgis = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
env = {**os.environ, "QPUPPETEER_LAUNCH_TOKEN": token}
subprocess.Popen([qgis, "--profile", "qgis-a"], env=env)
```

その番号を、label と同じように宛先に使う。

```python
await client.wait_for_instance(token, timeout_s=60)  # 登録されるまで待つ
await client.wait_for_ready(token)                   # 使えるようになるまで待つ
await client.call("qgis_list_layers", instance=token)
```

Hub は QGIS が起動する。ほかに QGIS が動いていなければ、`AutomationClient` は Hub が動くまで `OSError` になるので、
少し待ってつなぎ直す。

pytest の `spawn_qgis()` は launch token を自動で使う。

<a id="remote"></a>

## 別の機械の QGIS を操作する

QGIS の機械で、ネットワークから使える Hub を起動する。Hub が作る `remote\hub.json` を、操作する機械に
コピーする。通信は TLS で暗号化される。

```mermaid
sequenceDiagram
    box QGIS の機械
        participant Q as QGIS
        participant H as Hub
    end
    box 操作する機械
        participant C as Claude / pytest /<br/>スクリプト
    end
    Note over H: 1. --listen で起動する<br/>remote/hub.json を作る
    Q->>H: 2. 127.0.0.1 でつながる
    H-->>C: 3. hub.json を人がコピーする
    Note over C: hub.json から宛先と<br/>token と証明書の指紋を読む
    C->>H: TLS でつながる
    C->>H: 呼び出し
    H->>Q: 呼び出し
```

> **注意**：`remote\hub.json` を持つ人は、その QGIS で任意の Python を実行できる。パスワードと同じように扱う。
> macOS と Linux では `chmod 600` で、本人だけが読めるようにする。

別の機械から QGIS を起動することはできない。画像などの保存先は、QGIS の機械のパスになる。

### 1. QGIS の機械で Hub を起動する

QGIS をすべて閉じてから、QGIS 付属の Python で `_hub_bootstrap.py` を実行する。QGIS とプロファイルのフォルダは、
自分のものに置き換える。

```bat
"C:\Program Files\QGIS 3.34.6\bin\python-qgis-ltr.bat" "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_puppeteer\_hub_bootstrap.py" --listen 0.0.0.0:9876
```

次のように出れば、起動している。

```text
Hub listening for network clients on 0.0.0.0:9876 (TLS, certificate ED:1E:E2:...)
Network Hub file (copy it to the client machine): C:\Users\<名前>\AppData\Local\qgis_puppeteer\remote\hub.json
```

- この Hub は自動では止まらない。止めるときは、このウィンドウで Ctrl+C を押す。
- `A live Hub already uses ...` と出たら、別の Hub が動いている。QGIS、Claude、スクリプトをすべて閉じ、
  30 秒待ってからやり直す。
- Windows が通信を許可するかを聞いたら、使うネットワークで許可する。聞かれなければ、管理者の PowerShell で
  規則を足す。

```powershell
New-NetFirewallRule -DisplayName "qgis-puppeteer Hub" -Direction Inbound -Protocol TCP -LocalPort 9876 -Action Allow -Profile Private
```

### 2. QGIS を起動する

普通に起動する。QGIS は、手順 1 の Hub につながる。

### 3. 操作する機械で `hub.json` を指定する

`remote\hub.json` をコピーし、その場所を `QPUPPETEER_HUB_FILE` で指定する。操作する機械に QGIS が無ければ、
プラグインのフォルダ `qgis_puppeteer` もコピーする。

| 使い方 | 設定 |
|---|---|
| Claude Desktop | `claude_desktop_config.json` の `env` に書く（下の例） |
| スクリプト | `AutomationClient(hub_file="C:/path/to/hub.json")` か環境変数 |
| pytest | 環境変数と `QPUPPETEER_E2E_USE_RUNNING_QGIS=1`（[dev モード](pytest.md#dev-mode)） |

QGIS の無い機械の Claude Desktop は、次のように設定する。Python は 3.9 以上が要る。

```json
{
  "mcpServers": {
    "qgis-puppeteer": {
      "command": "python",
      "args": ["-I", "C:/path/to/qgis_puppeteer/_mcp_bootstrap.py"],
      "env": {"QPUPPETEER_HUB_FILE": "C:/path/to/hub.json"}
    }
  }
}
```

スクリプトと pytest の環境（Python 3.10 以上）は、コピーしたフォルダの
`python -I C:/path/to/qgis_puppeteer/for_python/qgis_puppeteer_setup.py` でつなぐ。

### つながらないとき

`hub.json` の `addresses` には、Hub が見つけたアドレスが入る。操作する側は、上から順に試す。
ポート転送などで別のアドレスを使うなら、宛先だけを変える。

- Claude Desktop：`hub.json` の `addresses` を書き換える。
- スクリプト：`AutomationClient(hub_file=..., address="192.168.1.20:9876")`
- pytest：`--qgis-hub-address=192.168.1.20:9876`（dev モードだけ）

証明書が合わないというエラーは [`HubAuthError`](troubleshooting.md#hub-auth-error) を見る。

### token と鍵を作り直す

`hub.json` が他人に渡ったら、`--listen` に `--rotate` を足して Hub を起動し直す。古い `hub.json` は使えなくなるので、
新しいものをコピーし直す。token や鍵のファイルが壊れて Hub が起動しないときも、`--rotate` で直る。
置き場所は `--remote-dir <フォルダ>` で変えられる。

<a id="wsl"></a>

## WSL から Windows の QGIS を操作する

WSL のネットワークの種類で、使う `hub.json` が変わる。`/mnt/c` から直接読めるので、コピーは要らない。

| WSL のネットワーク | Windows の Hub | `QPUPPETEER_HUB_FILE` |
|---|---|---|
| NAT（既定） | [`--listen` で起動する](#remote) | `/mnt/c/Users/<名前>/AppData/Local/qgis_puppeteer/remote/hub.json` |
| mirrored | QGIS が起動した Hub でよい | `/mnt/c/Users/<名前>/AppData/Local/qgis_puppeteer/hub.json` |

mirrored は、`.wslconfig` に `networkingMode=mirrored` と書いたときの種類である。
プラグインのフォルダも `/mnt/c` から使える。pytest は次のように実行する。

```bash
PLUGIN="/mnt/c/Users/<名前>/AppData/Roaming/QGIS/QGIS3/profiles/default/python/plugins/qgis_puppeteer"
python -I "$PLUGIN/for_python/qgis_puppeteer_setup.py"

export QPUPPETEER_HUB_FILE="/mnt/c/Users/<名前>/AppData/Local/qgis_puppeteer/remote/hub.json"
export QPUPPETEER_E2E_USE_RUNNING_QGIS=1
pytest test_e2e/
```

Claude には `python3 -I "$PLUGIN/_mcp_bootstrap.py"` を登録する。WSL の pytest は Windows の QGIS を起動できない。

NAT でつながらなければ、`ip route show default` の `via` の後ろのアドレスを `--qgis-hub-address` か `address=` で
渡す。Windows のファイアウォールは、WSL のネットワークをパブリックとして扱うことがある。
