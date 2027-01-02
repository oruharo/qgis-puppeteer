# 使い始める

QGIS Puppeteer は、起動している QGIS を外から操作するための QGIS プラグインである。
このページでは、プラグインを入れ、Claude・pytest・Python スクリプトのどれかから
最初の 1 回を動かす。

## 全体の形

操作する側（Claude、pytest、スクリプト）は、**Hub** という小さなプロセスを通して QGIS に
命令を送る。Hub は命令を受け取り、つながっている QGIS に渡す。QGIS は 1 つでも複数でもよい。

```mermaid
flowchart LR
    claude["Claude"] --> hub["Hub"]
    pytest["pytest"] --> hub
    script["Python スクリプト"] --> hub
    hub --> qgis1["QGIS 1<br/>+ プラグイン"]
    hub --> qgis2["QGIS 2<br/>+ プラグイン"]
```

- 人が QGIS を起動すると、プラグインが Hub を起こす。Hub を自分で用意する必要は無い。
- pytest は、テスト用の Hub と QGIS を自分で起こす。
- Hub は、ふつうは同じ機械からの接続だけを受ける。別の機械や WSL から使う方法は
  [複数の QGIS・別の機械](multiple-qgis.md#remote) にある。

## 読むページを選ぶ

どの使い方でも、先に[プラグインを入れる](#install)。そのあとは、したいことのページへ進む。

```mermaid
flowchart LR
    start["何をしたいか"]
    start -->|"Claude に操作させる"| claude["Claude から使う"]
    start -->|"pytest を設定する"| pytest["pytest の設定"]
    start -->|"部品を操作して確かめる"| widgets["部品を指定して<br/>操作する"]
    start -->|"窓に答える・地図を操作"| dialogs["ダイアログ・<br/>signal・地図"]
    start -->|"画面に出ない失敗を探す"| hidden["見えない失敗を<br/>見つける"]
    start -->|"QGIS を複数使う"| multiple["複数の QGIS・<br/>別の機械"]
    start -->|"スクリプトから使う"| reference["リファレンス"]
    start -->|"エラーを直す"| trouble["困ったとき"]
```

同じ一覧を、リンク付きで [文書の目次](README.md) にも置いてある。

<a id="install"></a>

## プラグインを入れる

### 必要なもの

| 使い方 | 必要なもの |
|---|---|
| どの使い方でも | QGIS 3.34 以上（QGIS 4 を含む） |
| Debian / Ubuntu の QGIS | Qt の WebSocket のパッケージ（下） |
| pytest・スクリプト | QGIS の外の Python 3.10 以上。pytest を使うなら pytest 8.4 以上 |

Debian / Ubuntu では、Qt の WebSocket が QGIS とは別のパッケージになっている。無いと、
プラグインを読み込めない。

```bash
sudo apt install python3-pyqt5.qtwebsockets   # QGIS が Qt 6 なら python3-pyqt6.qtwebsockets
```

ほかの環境では、QGIS の Python に追加で入れるものは無い。

### 手順

1. リポジトリの `plugins/qgis_puppeteer/` を、QGIS のプラグインのフォルダにコピーする。
   フォルダ名は `qgis_puppeteer` のままにする。
2. QGIS を起動し、**プラグイン → プラグインの管理とインストール** で `QGIS Puppeteer` を
   有効にする。

プラグインのフォルダは、QGIS のプロファイルの中にある。`default` プロファイルなら次の場所で、
QGIS 4 では `QGIS3` が `QGIS4` になる。

| OS | `default` プロファイルのプラグインのフォルダ |
|---|---|
| Windows | `%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\` |
| macOS | `~/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins/` |
| Linux | `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/` |

Windows では、コピーの代わりにジャンクションも使える。リポジトリを更新すると、プラグインも
更新される。

```bat
mklink /J "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_puppeteer" "C:\path\to\qgis-puppeteer\plugins\qgis_puppeteer"
```

### 入ったことを確かめる

有効にすると、**プラグイン → QGIS Puppeteer** のメニューができる。Hub につながると、QGIS の
メッセージバーに `QGIS Puppeteer: w-...` が 5 秒間出る。

![「Plugins」メニューの「QGIS Puppeteer」に 3 つの項目がある](images/plugin-menu.png)

| メニューの項目 | クリップボードに入るもの |
|---|---|
| Copy Claude Desktop configuration | Claude Desktop の設定ファイルに書く JSON |
| Copy Claude Code command | Claude Code に登録するコマンド |
| Copy pytest setup command | pytest・スクリプトの Python 環境をつなぐコマンド |

**プラグインはプロファイルごとに入れる。** `--profile test` で起動した QGIS は、`default` に
入れたプラグインを読まない。

<a id="start-claude"></a>

## Claude から使う

Python も pip も要らない。Claude がつなぐ MCP サーバーはプラグインの中にあり、QGIS に付いてくる
Python で動く。

### Claude Desktop

1. QGIS のメニューで **プラグイン → QGIS Puppeteer → Copy Claude Desktop configuration** を選ぶ。
2. `claude_desktop_config.json` に貼り付けて保存する。このファイルは、Claude Desktop の設定の
   **Developer → Edit Config** から開ける（Windows では
   `%APPDATA%\Claude\claude_desktop_config.json`）。
3. Claude Desktop を終了し、もう一度起動する。

Windows では、次の内容がコピーされる。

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

ファイルにすでに `mcpServers` があれば、その中に `"qgis-puppeteer": {...}` の項目だけを足す。

### Claude Code

1. QGIS のメニューで **プラグイン → QGIS Puppeteer → Copy Claude Code command** を選ぶ。
2. コピーされたコマンドをターミナルで実行する。Windows なら次の形になる。

   ```bat
   claude mcp add --scope user qgis-puppeteer -- "C:\Users\<you>\AppData\Local\qgis_puppeteer\mcp.cmd"
   ```

3. 新しいセッションを始める。

`.mcp.json` に書く方法と、Claude Desktop の Code タブで使うときの注意は、
[設定を書く場所](using-claude.md#register) にある。

### 試す

QGIS でプロジェクトを開き、Claude に次のように頼む。

> 今 QGIS で開いているレイヤを一覧して

Claude が `qgis_list_layers` を呼び、レイヤの名前を答えれば成功である。QGIS と Claude は、
どちらを先に起動してもよい。続きは [Claude から使う](using-claude.md) にある。

<a id="mcp-launcher"></a>

### 起動ファイル

Claude の設定に書くパスは、プラグインが作る**起動ファイル**である。起動ファイルは、QGIS の
Python でプラグインの中の MCP サーバーを起こす。利用者ごとに 1 つだけあり、QGIS の版や
プロファイルを足しても消しても、Claude の設定を書き直す必要は無い。

| OS | 場所 |
|---|---|
| Windows | `%LOCALAPPDATA%\qgis_puppeteer\mcp.cmd` |
| macOS | `~/Library/Application Support/qgis_puppeteer/mcp` |
| Linux | `$XDG_DATA_HOME/qgis_puppeteer/mcp`（変数が無ければ `~/.local/share/qgis_puppeteer/mcp`） |

- プラグインが複数あれば、起動ファイルはいちばん新しい版を指す。指している QGIS やプロファイルを
  消したら、プラグインが有効な別の QGIS を 1 度起動する。起動ファイルは、その QGIS を指すように直る。
- プラグインを消しても、起動ファイルは残る。要らなくなったら、Claude の設定から
  `qgis-puppeteer` を外し、このファイルを消す。

<a id="connect-python"></a>

## Python 環境をつなぐ

pytest とスクリプトは、QGIS の外の Python で動く。その Python 環境に、プラグインの中の
`qgis_puppeteer` と pytest 用の部品を見せる。環境は venv を勧める。

1. 環境を有効にする。pytest を使うなら `python -m pip install "pytest>=8.4"` で pytest も入れる。
2. QGIS のメニューで **プラグイン → QGIS Puppeteer → Copy pytest setup command** を選び、
   コピーされたコマンドをその環境で 1 度実行する。Windows なら次の形になる。

   ```bat
   python -I "C:\Users\<you>\AppData\Roaming\QGIS\QGIS3\profiles\default\python\plugins\qgis_puppeteer\for_python\qgis_puppeteer_setup.py"
   ```

`Connected ...` と出れば成功である。コマンドは、環境に `qgis_puppeteer.pth` というファイルを
1 つ作る。このファイルが、プラグインの `for_python` フォルダを環境に見せる。コピーはしないので、
プラグインを更新すると pytest 側も同じ版になる。

- 環境を作り直したとき、別のプロファイルのプラグインに替えるときは、もう 1 度実行する。CI では、
  環境を作る手順のあとに入れる。
- つなぐのをやめるには、同じコマンドに `--remove` を付ける。
- `... is already installed here` で断られたら、表示された `pip uninstall` を実行してから、やり直す。

<a id="start-pytest"></a>

## pytest から使う

先に[プラグイン](#install)を入れ、テストの[Python 環境をつなぐ](#connect-python)。

### 1. QGIS を指定する

`pyproject.toml` に、テストで起動する QGIS を書く。

```toml
[tool.pytest.ini_options]
qgis_bin = "C:/Program Files/QGIS 3.34.6/bin/qgis-ltr-bin.exe"
qgis_args = ["--profile", "test"]
```

`--profile` と名前は、別の要素に書く。`"--profile=test"` と書くと、QGIS は何も言わずに
`default` プロファイルで起動する。ほかの設定は [pytest の設定](pytest.md#settings) にある。

### 2. テスト用のプロファイルを用意する

ふだんの設定と混ざらないように、テスト用のプロファイル `test` を作り、そこにもプラグインを
入れる。Windows では次のようにする。

1. QGIS を 1 度起動して閉じる。プロファイル `test` ができる。

   ```bat
   "C:\Program Files\QGIS 3.34.6\bin\qgis-ltr-bin.exe" --profile test
   ```

2. プロファイル `test` のプラグインのフォルダに、プラグインを置く。

   ```bat
   mkdir "%APPDATA%\QGIS\QGIS3\profiles\test\python\plugins"
   mklink /J "%APPDATA%\QGIS\QGIS3\profiles\test\python\plugins\qgis_puppeteer" "C:\path\to\qgis-puppeteer\plugins\qgis_puppeteer"
   ```

3. もう 1 度 `--profile test` で起動し、プラグインの管理で `QGIS Puppeteer` を有効にして閉じる。

テストするプラグインも、同じように `test` に入れて有効にする。テストのたびに新しい
プロファイルを作る方法は、[起動ごとの準備](pytest.md#before-spawn) にある。

### 3. テストを書いて動かす

`test_first.py` を作る。`qgis` は、自動で使えるようになる fixture である。

```python
def test_add_layer(qgis):
    qgis.execute_python(
        "layer = QgsVectorLayer('Point?crs=EPSG:4326', 'points', 'memory')\n"
        "QgsProject.instance().addMapLayer(layer)"
    )
    names = [layer["name"] for layer in qgis.list_layers()["layers"]]
    assert "points" in names
```

```bash
pytest test_first.py
```

pytest が QGIS を起動し、テストのあとに閉じる。テストは普通の `def` で書く。`async def` の
テストの中で `qgis` のメソッドを呼ぶと、`RuntimeError` になる。

### 4. 画面を操作する

次の例は、自分のプラグインのログインの窓を操作する。`object_name` は、Qt の部品に付けた
`objectName` である。

```python
def test_login(qgis):
    # 押すと窓が開いたまま止まるボタンは、wait=False で押す
    qgis.locator({"object_name": "open_login", "scope": "any"}).click(wait=False)

    qgis.locator({"object_name": "username"}).fill("alice")
    qgis.locator({"object_name": "password"}).fill("example-password")
    qgis.locator({"object_name": "login_button"}).click()

    qgis.wait_for_modal_closed(timeout_s=5.0)
```

`click()` と `fill()` は、部品が見えて操作できるようになるまで待つ。`sleep` を書く必要は無い。
部品の指定のしかたは [部品を指定して操作する](widgets.md#selector) にある。

<a id="start-script"></a>

## スクリプトから使う

先に[プラグイン](#install)を入れ、スクリプトの[Python 環境をつなぐ](#connect-python)。QGIS を
起動してから、次のスクリプトを実行する。`AutomationClient` のメソッドは `async` である。

```python
import asyncio

from qgis_puppeteer import AutomationClient


async def main():
    async with AutomationClient() as client:
        await client.wait_for_ready()

        result = await client.call("qgis_list_layers")
        for layer in result["layers"]:
            print(layer["name"], layer["type"])

        image = await client.call(
            "qgis_screenshot", {"output_path": "C:/path/to/map.png", "overwrite": True}
        )
        print(image["path"] if image["success"] else image["message"])


asyncio.run(main())
```

- プロジェクトもレイヤも開いていない QGIS は、地図の代わりに最初の画面を出している。この間、
  `qgis_screenshot` は失敗を返す。
- QGIS が複数あるときは、`client.call(..., instance="QGIS-A")` のように宛先を書く
  （[QGIS を選ぶ](multiple-qgis.md#choose-qgis)）。
- QGIS の中で Python コードを実行するときは、許可の手順が要る
  （[リファレンス](reference.md#run-python)）。

コマンドの一覧と例外は [リファレンス](reference.md) にある。

## うまくいかないとき

| 症状 | 対処 |
|---|---|
| Claude に QGIS のツールが出ない | Claude Desktop は終了して起動し直す。Claude Code は新しいセッションを始める |
| `hub_unreachable` | QGIS を起動し、プラグインが有効かを確かめ、もう 1 度頼む（[詳しく](troubleshooting.md#hub-unreachable)） |
| `instance_not_found` | QGIS の起動が終わっていない。少し待つか、`qgis_wait_ready` で待つ（[詳しく](troubleshooting.md#instance-not-found)） |
| Python コードが実行されずに返る | 許可が要る（[Python 実行の許可](using-claude.md#permissions)） |
| pytest が QGIS の登録を待って時間切れになる | テスト用のプロファイルで、プラグインが有効かを確かめる（[詳しく](troubleshooting.md#did-not-register)） |
| プラグインを読み込めない（`needs PyQt5.QtWebSockets`） | Debian / Ubuntu の[パッケージ](#install)を入れる |
