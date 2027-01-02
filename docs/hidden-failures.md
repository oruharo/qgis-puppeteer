# 画面に出ない失敗を見つける

QGIS の画面が正常に見えても、中で例外やエラーが起きていることがある。このページでは、pytest が
それを見つける方法と、失敗にするか警告にするかの設定を説明する。pytest の外から同じ記録を読む方法も
扱う。

| 見つけるもの | 既定 | 設定 |
|---|---|---|
| [捕まらなかった Python 例外](#uncaught-exceptions) | テストを失敗にする | `qgis_fail_on_uncaught_exception` |
| [QGIS のメッセージログ](#message-log) | 見ない | `qgis_fail_on_message_level` |
| [起動の間のメッセージ](#startup-messages) | 見ない | `qgis_fail_on_message_level` |
| [テストの後に残った状態](#leftover-state) | 見ない | `qgis_leftover_fail`、`qgis_leftover_warn` |

## いつ、何を調べるか

pytest は、テスト本体の直前に例外とメッセージの記録を消し、本体の直後に読む。残った状態は、`qgis`
fixture の準備のときと、全部の後片付けの後に読んで、2 つを比べる。

```mermaid
flowchart TD
    A["qgis の準備<br/>始めの状態を読む"] --> B["記録を消す<br/>例外とメッセージ"]
    B --> C["テスト本体"]
    C --> D{"例外か<br/>メッセージがある"}
    D -->|はい| E["テストは失敗"]
    D -->|いいえ| G["fixture の後片付け"]
    E --> G
    G --> H{"状態が残っている"}
    H -->|"fail の項目"| I["後片付けのエラー"]
    H -->|"warn の項目"| J["警告だけ"]
    H -->|いいえ| K["問題なし"]
```

| 起きたこと | 結果 |
|---|---|
| 本体の間に、例外か、設定した重さ以上のメッセージが出た | テストは失敗。すでに失敗なら、報告に内容を足す |
| 本体の間に QGIS が落ちた | テストは失敗（`QGIS was lost during the test`） |
| 本体の外（起動、fixture の準備と後片付け）で例外が出た | 次のテストの前に、警告 `QgisExceptionOutsideTestWarning`。次のテストが無ければ知らせない |
| QGIS が応答しない、閉じているなどで、記録を読めなかった | 警告 `QgisCheckSkippedWarning` |
| 起動の間に、設定した重さ以上のメッセージが出た | テストは失敗しない。pytest の終了コードが 1 になる |
| `qgis_leftover_fail` の項目が残った | 後片付けのエラー。本体が失敗していれば警告だけ |
| `qgis_leftover_warn` の項目が残った | 警告 `QgisLeftoverWarning` |

- QGIS が 2 つ以上つながっていれば、全部を調べる。`fresh_qgis` のテストでは、session の QGIS を
  調べない。
- [dev モード](pytest.md#dev-mode)では、どれも調べない。
- `xfail` の印があっても、例外、メッセージ、QGIS が落ちたことは失敗になる。ただし、`raises=` の無い
  `xfail` のテストの本体が例外で終わったときは、XFAIL のままである。
- QGIS を強制終了するテストでは、その QGIS をテストの中の `with spawn_qgis(...)` で起こす。
  そうすれば、失敗にならない。

警告を失敗にするには、pytest に `-W` を付ける。

```bash
pytest -W error::pytest_qgis_puppeteer.QgisCheckSkippedWarning
```

<a id="uncaught-exceptions"></a>

## 捕まらなかった Python 例外

ボタンの処理など、Qt の slot の中で出た Python 例外は、テストのコードには届かない。QGIS Puppeteer は
この例外を記録し、pytest はその記録があればテストを失敗にする。Python のスレッドの中の例外と、
`__del__` の中の例外も記録する。

失敗の報告には、QGIS の中の traceback が入る。[診断バンドル](pytest.md#diagnostics)には
`uncaught_exceptions.json` が入る。

この判定を止めるには、次のように書く。

```toml
[tool.pytest.ini_options]
qgis_fail_on_uncaught_exception = false
```

### 記録を自分で読む

```python
excs = qgis.get_recent_exceptions(limit=50)
# [{"seq": 1, "type": "ValueError", "message": "...", "traceback": "...",
#   "ts": "...", "thread": "MainThread"}, ...]   古い順
qgis.clear_recent_exceptions()
```

| 使い方 | 読む | 消す |
|---|---|---|
| pytest | `qgis.get_recent_exceptions()` | `qgis.clear_recent_exceptions()` |
| Claude（MCP） | `qgis_get_recent_exceptions` | `qgis_clear_recent_exceptions` |
| スクリプト | `await client.call("qgis_get_recent_exceptions", {"limit": 50})` | `await client.call("qgis_clear_recent_exceptions", {})` |

- QGIS は、新しい 200 件を残す。古いものを捨てたときは、MCP とスクリプトの結果の `dropped` が
  `true` になる。
- 記録の中のパスワードと API キーは `***` になる。

<a id="message-log"></a>

## QGIS のメッセージログ

例外を捕まえて `QgsMessageLog.logMessage(..., level=Qgis.MessageLevel.Critical)` に書くプラグインの失敗は、
捕まらなかった例外には入らない。そのような失敗は、メッセージログで見つける。画面の上のメッセージバーに
出たものも入る。

### メッセージでテストを失敗にする

```toml
[tool.pytest.ini_options]
qgis_fail_on_message_level = "critical"
qgis_message_allowlist = [
    "Could not load the style",
    "OGR::^Warning 1: .*",
]
```

`qgis_fail_on_message_level` には `info`、`warning`、`critical` のどれかを書く。`warning` か `critical`
を使う。`info` にすると、QGIS Puppeteer 自身の通知でも失敗することがある。

`qgis_message_allowlist` は、無視するメッセージである。

| 書き方 | 無視するもの |
|---|---|
| `<正規表現>` | 文のどこかが正規表現に合うメッセージ |
| `<タグ>::<正規表現>` | タグが同じで、文も正規表現に合うメッセージ |
| `<タグ>::` | そのタグのメッセージ全部 |
| `# ...` | コメント |

- `pytest.ini` では、1 行に 1 つ書く。
- 正規表現に `::` を書くときは `\:\:` とする。`pyproject.toml` では、`'QgsVectorLayer\:\:load'` の
  ように単引用符で囲む。

### 1 つのテストだけで無視する

```python
@pytest.mark.qgis_allow_message(r"slow provider", tag="WMS")
@pytest.mark.qgis_allow_message(source="message_bar")
def test_load_wms(qgis): ...
```

`pattern`、`tag`、`source`（`"log"` か `"message_bar"`）の全部に合うメッセージを無視する。印は
いくつでも付けられる。1 つの印に書ける `pattern` は 1 つである。

### 記録を自分で読む

```python
qgis.get_recent_messages(min_level="warning", tags=["MyPlugin"])
qgis.get_recent_messages(sources=["message_bar"])

msgs = qgis.get_recent_messages()
last_seen = msgs[-1]["seq"] if msgs else 0
qgis.get_recent_messages(after_seq=last_seen)  # その後に出たものだけ

qgis.clear_recent_messages()
```

結果は古い順のリストである。1 つのメッセージは次の形になる。

```python
{"seq": 42, "ts": "...", "level": "critical", "tag": "MyPlugin",
 "message": "failed to load ...", "source": "log", "thread": "MainThread"}
```

- `level` は `info`、`warning`、`critical`、`success`、`none` のどれかである。`success` の重さは `info` と
  同じ。
- メッセージバーに出たものは、`source` が `"message_bar"` である。タグは QGIS の言語で変わるので、`source` で
  選ぶ。
- `seq` は通し番号である。記録を消しても 1 に戻らない。
- QGIS は新しい 1,000 件を残す。`warning` 以上は、別に 1,000 件を残す。軽いメッセージが多いときに
  警告を見落とさないように、`min_level` を付けて読む。
- QGIS Puppeteer プラグインが読み込まれる前のメッセージは入らない。
- 記録の中のパスワードと API キーは `***` になる。

Claude では `qgis_get_recent_messages` と `qgis_clear_recent_messages` を使う。結果の `last_seq` を、
次の `after_seq` に渡すと、増えた分だけを読める。操作の後に、このツールと
`qgis_get_recent_exceptions` を呼ぶと、画面に出ない失敗が分かる。

自分で読んだメッセージを、pytest と同じ規則で判定するには `unexpected_messages()` を使う。

```python
from pytest_qgis_puppeteer import unexpected_messages


def test_import(qgis, request):
    messages = qgis.get_recent_messages(min_level="warning")
    bad = unexpected_messages(messages, request.config, item=request.node, min_level="warning")
    assert bad == []
```

`item` を渡すと、そのテストの `qgis_allow_message` も使う。`min_level` を省くと
`qgis_fail_on_message_level` の値を使う。どちらも無ければ `ValueError` になる。

<a id="startup-messages"></a>

## 起動の間のメッセージ

QGIS の起動から最初のテストの準備までに出たメッセージは、別に取っておく。プロジェクトの読み込みの
失敗や、プラグインの初期化のエラーが分かる。起こし直した QGIS と `fresh_qgis` の QGIS でも、それぞれ
取る。

`qgis_fail_on_message_level` を設定していれば、このメッセージも判定する。当てはまるものがあると、pytest は
最後に `QGIS startup messages` の節を出し、終了コードを 1 にする。どのテストの失敗にもならない。

無視するメッセージは `qgis_message_allowlist` に書く。`qgis_allow_message` の印は効かない。

起動の間のメッセージを確かめるには、`qgis_startup_messages` fixture を使う。

```python
def test_auto_login(qgis_startup_messages):
    assert any(m["message"] == "Logged in automatically" for m in qgis_startup_messages)
```

- `qgis_client` だけを使うテストでは取らない。dev モードでは空である。
- アプリの準備が終わるのを待ってから取るには、[`pytest_qgis_ready`](pytest.md#ready-hook) フックを
  使う。フックの間に出たメッセージも、起動の間のメッセージに入る。

<a id="leftover-state"></a>

## テストの後に残った状態

次のテストも同じ QGIS を使うので、前のテストが残した状態で結果が変わることがある。調べる項目を ini に
書くと、テストの前に無かったのに後に残ったものを知らせる。

```toml
[tool.pytest.ini_options]
qgis_leftover_fail = ["dialogs", "editing_modified"]    # エラーにする
qgis_leftover_warn = ["editing", "map_tool"]            # 警告だけにする
```

| 項目 | 調べるもの |
|---|---|
| `dialogs` | 開いているダイアログ |
| `popup` | 開いているメニューなど |
| `editing_modified` | 編集中で、変更か取り消しの履歴があるレイヤ |
| `editing` | 編集中で、変更の無いレイヤ |
| `map_tool` | 前と違うマップツール |
| `selection` | 選んだ地物の変化 |
| `layer_tree` | レイヤ、グループ、凡例のチェックの変化。テストが足したレイヤは `layers` で知らせる |
| `layers` | 足したまま、または消えたレイヤとグループ |
| `active_layer` | アクティブレイヤの変化 |
| `project_dirty` | プロジェクトに、保存していない変更がある |
| `message_bar` | メッセージバーに残ったもの。時間で消えるものは数えない |

報告には、項目と変化が出る。

```
test_move.py::test_move left QGIS in a different state than it found it:
  [editing]
    - layer 'buildings' left in editing mode (no changes)
```

pytest は状態を元に戻さない。fixture の後片付けで戻すこと。fixture が片付けたものは知らせない。
テストの後に QGIS を起こし直す方法は [失敗の後に QGIS を起こし直す](pytest.md#restart-after-failure) に
ある。

- `fresh_qgis` のテストと、`qgis` も `qgis_client` も使わないテストは調べない。
- 状態を読めなかったときは `QgisLeftoverWarning` を出す。

### 残ると分かっている項目を外す

```python
@pytest.mark.qgis_leftover_expected("map_tool", reason="the tool is not reset")
def test_select_features(qgis): ...
```

項目はいくつでも書ける。class とファイル全体にも付けられる。印の項目が残らなかったときは
`QgisLeftoverWarning` が出るので、要らなくなった印に気付ける。

Claude では `qgis_get_leftover_state` を使う。操作の前と後に呼び、結果を比べる。
