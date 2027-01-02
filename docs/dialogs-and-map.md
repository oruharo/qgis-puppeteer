# ダイアログ・signal・地図

このページでは、確認の窓に自動で答える方法、メニューとファイルダイアログの扱い、Qt の signal の待ち方、
地図のキャンバスのマウスとキーの操作、地図の画像の保存を説明する。
ボタンや入力欄の指定のしかたは [部品を指定して操作する](widgets.md) にある。

<a id="wait-false"></a>

## 確認を出す操作は `wait=False` にする

`QMessageBox.question()` や `QDialog.exec()` は、窓が閉じるまで返らない。そのため、確認を出すボタンを
普通に click すると、確認が閉じるまで click も返らず、30 秒で `instance_timeout` になる。

`wait=False` を付けると、QGIS は click を予約して、すぐに返事をする。確認には、先に登録した
dialog handler が答える。

```mermaid
sequenceDiagram
    participant T as テスト / Claude
    participant Q as QGIS
    participant D as 確認の窓
    Note over T,D: wait=True（既定）
    T->>Q: click
    Q->>D: exec() で開く
    Note over Q: 窓が閉じるまで返事ができない
    Q--xT: 30 秒で instance_timeout
    Note over T,D: wait=False と dialog handler
    T->>Q: handler を登録する
    T->>Q: click（wait=False）
    Q-->>T: queued: true
    Q->>D: exec() で開く
    Q->>D: handler が「はい」を押す
    D-->>Q: 閉じる
```

図の上半分は、確認が click を止める場合である。下半分では、click の返事が先に届き、handler が確認を閉じる。

```python
from pytest_qgis_puppeteer import expect


def test_delete(qgis):
    qgis.register_dialog_handler({"title": "削除の確認"}, button="Yes")
    qgis.locator({"object_name": "deleteButton"}).click(wait=False)
    expect(qgis.locator({"object_name": "statusLabel"})).to_have_text("削除しました")
```

`wait=False` の呼び出しが返ったとき、操作はまだ終わっていない。上の例のように、操作の結果を待って確かめる。

### `wait=False` を使える操作

| 呼び方 | 操作 |
|---|---|
| Locator | `click` `dblclick` `fill` `select` `check` `uncheck` `set_value` `press` `press_sequentially` `close` |
| `qgis` のメソッド | `click_widget` `fill` `select` `check` `uncheck` `set_value` `close_widget` `select_features` `set_canvas_extent` `canvas_mouse` `press_key` |
| `qgis.canvas()` | すべての操作 |
| MCP | 上のメソッドに当たるツール（`qgis_click_widget` など）の `wait` |

結果は、次の点が普通の呼び出しと違う。

- 戻り値に `queued: true` が入る。
- 部品が無い、無効、読み取り専用などの失敗は、すぐに返る。
- 予約した操作の中の失敗（選択肢に無い値など）は、戻り値に入らない。
  [`qgis_get_recent_exceptions`](hidden-failures.md#uncaught-exceptions) に `QueuedOperationFailed` として残る。
- `prior_value` は、予約する前の値である。`select_features` は `selected_count` を返さない。

### `execute_python` から窓を開く

`execute_python` のコードも、窓が閉じるまで返らない。窓を開く処理は `QTimer.singleShot(0, ...)` で予約する。

```python
qgis.execute_python("""
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtWidgets import QMessageBox

def ask():
    QMessageBox.question(iface.mainWindow(), "削除の確認", "削除しますか？")

QTimer.singleShot(0, ask)
""")
```

<a id="dialog-handler"></a>

## dialog handler：確認に自動で答える

dialog handler は、「この条件の窓が出たら、このボタンを押す」という登録である。QGIS は 250 ミリ秒ごとに、
開いているモーダルの窓を登録と照らし合わせる。

```mermaid
flowchart TD
    A["モーダルの窓が開いている"] --> B{"条件に合う<br/>handler がある？"}
    B -- "ない" --> C["何もしない<br/>（窓は開いたまま）"]
    B -- "ある" --> D["最初に登録した<br/>handler を使う"]
    D --> E{"action を<br/>実行できた？"}
    E -- "できた" --> F["once=True なら<br/>handler を外す"]
    E -- "できない" --> G["窓は開いたまま<br/>失敗の記録が残る"]
```

合う handler が 2 つ以上あれば、先に登録したものが答える。1 つの窓には、開いている間に 1 度だけ答える。
窓が先に開いていても、あとから handler を登録すれば答える。

### 登録する

| 引数 | pytest の既定 | MCP の既定 | 内容 |
|---|---|---|---|
| `predicate` | 必須 | 必須 | 窓の条件（下の表） |
| `action` | `"button"` | 必須 | `"button"` `"accept"` `"reject"` `"close"` |
| `button` | なし | なし | 押すボタン。`action="button"` のときは必須 |
| `once` | `True` | `true` | 1 度答えたら外す。何度も答えるなら `False` |
| `name` | 自動で付く | 必須 | 登録の名前。同じ名前で登録すると上書きする |
| `persist` | `False` | （無い） | `True` なら、テストが終わっても外さない |

`predicate` に使えるキーは次のとおり。ほかのキーは `invalid_selector` になる。`{}` はどのモーダルにも合う。

| キー | 合う窓 |
|---|---|
| `title` / `title_contains` | 題名が同じ / 題名に文字を含む |
| `class` / `class_inherits` | クラス名が同じ / そのクラスを継承している |
| `object_name` / `object_name_re` | `objectName` が同じ / 正規表現に合う |
| `window` | 窓の指定（[探す範囲](widgets.md#scope)） |
| `popup` | `true` なら、モーダルの代わりに[メニュー](#popups)に答える |

`register_dialog_handler()` は登録の名前を返す。`unregister_dialog_handler(name)` で外し、
`list_dialog_handlers()` で一覧を読む。`with qgis.dialog_handler(predicate, button="Yes"):` と書けば、
`with` の間だけ登録できる。

MCP のツールは `qgis_register_dialog_handler` / `qgis_unregister_dialog_handler` /
`qgis_list_dialog_handlers` / `qgis_clear_dialog_handlers`（全部外す）である。Python スクリプトは、
これらの名前を `client.call()` に渡す。

### `accept` ではなく `button` を使う

`QMessageBox` に `action="accept"` で答えると、窓は閉じるが、どのボタンが押されたかは決まらない。
「はい」のときだけ進む処理は進まない。ボタンで処理が分かれる確認には `action="button"` を使う。

`button` には、標準ボタンの名前か、ボタンの文字を書く。

- 標準ボタンは名前で書く：`"Ok"` `"Yes"` `"No"` `"Cancel"` `"Save"` `"Discard"` `"Open"` など。ボタンの文字は
  QGIS の言語で変わるが、名前は変わらない。
- 文字で書くときは、`&` と末尾の `(&N)` を除いて比べる。`"いいえ"` は「いいえ(&N)」に合う。
- `QDialogButtonBox` に無ければ、窓の中の見えているボタンを文字で探す。

ボタンを押せないとき、窓は開いたままになり、handler は残る。理由は
[`qgis_get_recent_exceptions`](hidden-failures.md#uncaught-exceptions) で分かる。

| 理由 | 意味 |
|---|---|
| `dialog_button_not_found` | 合うボタンが無い |
| `dialog_button_ambiguous` | 同じ文字のボタンが 2 つ以上ある |
| `widget_disabled` / `widget_not_visible` | ボタンが無効 / 見えない |
| `menu_item_not_found` | メニューに合う項目が無い |

handler は、ボタンが有効になるまで待たない。あとから有効になるボタンは、Locator の `click()` で押す。

### テストが終わると外れる

`qgis` fixture は、テストの中で登録した handler を、テストの終わりに外す。使われなかった `once` の handler が
あれば、`QgisUnusedDialogHandlerWarning` で知らせる。想定した確認が出なかった、ということである。
この警告でテストを失敗にするには、次のように実行する。

```bash
pytest -W error::pytest_qgis_puppeteer.QgisUnusedDialogHandlerWarning
```

テスト全体で使う handler には `persist=True` を付け、自分で外す。QGIS を起動し直すと、この登録も消える。

```python
import pytest


@pytest.fixture(scope="session", autouse=True)
def close_bad_layers_dialog(qgis_client):
    name = qgis_client.register_dialog_handler(
        {"title": "利用できないレイヤを処理する"}, action="accept", once=False, persist=True
    )
    yield
    qgis_client.unregister_dialog_handler(name)
```

`qgis` を使わずに `qgis_client` だけを使うテストでは、handler は自動で外れない。`with` を使うか、自分で外す。

### 窓が開く・閉じるのを待つ

| 待つもの | pytest | MCP の `qgis_wait_for` |
|---|---|---|
| モーダルが開く | `qgis.wait_for_modal("保存")` | `until="modal", title_contains="保存"` |
| モーダルが閉じる | `qgis.wait_for_modal_closed()` | `until="modal_closed"` |
| モードレスの窓が開く | `qgis.wait_for_widget({"title": "検索", "scope": "any"})` | `until="visible", selector={"title": "検索", "scope": "any"}` |
| その窓が閉じる | `qgis.wait_for_widget({"title": "検索", "scope": "any"}, visible=False)` | `until="hidden"` と同じ `selector` |

待つ時間の既定は 5 秒である。`wait_for_modal` の文字は題名の一部でよい。`""` はどのモーダルにも合う。

<a id="popups"></a>

## メニューから項目を選ぶ

`QMenu.exec()` で開くメニューも、選ぶか閉じるまで返らない。メニューを開く操作を `wait=False` にし、
項目は `scope` に `"popup"` を書いて選ぶ。

```python
# ツールボタンのメニューを開いて、「削除」を選ぶ
qgis.locator({"object_name": "exportButton"}).click(wait=False)
qgis.locator({"scope": "popup", "class": "QAction", "text": "削除"}).click()

# 右クリックのメニューなら kind="right" で開く
qgis.locator({"object_name": "layerTable"}).click(kind="right", cell={"row": 0}, wait=False)
qgis.locator({"scope": "popup", "class": "QAction", "text": "削除"}).click()
```

- 項目の文字は、`&` と末尾の `(&N)` を除いて比べる。
- 下位のメニューを持つ項目を click すると、下位のメニューが開く。続けて項目を選ぶ。
- 項目の一覧は `qgis.wait_for_popup()["menu_items"]` で読む。各項目に `text` `enabled` `checkable` `checked`
  `separator` `submenu` がある。MCP では `qgis_wait_for(until="popup")` の `observed.popup` か、
  `qgis_snapshot_ui` の `active_popup` にある。
- メニューが閉じるのを待つには `qgis.wait_for_popup_closed()`、MCP では `until="popup_closed"` を使う。

dialog handler でも答えられる。`predicate` に `"popup": True` を書いた handler だけが、メニューに答える。
`action="button"` は項目を選び、`action="close"` はメニューを閉じる。

```python
qgis.register_dialog_handler({"popup": True, "title": "レイヤ"}, button="削除")
```

<a id="file-dialogs"></a>

## ファイルを選ぶ

方法は、ファイルを選ぶ部品と、QGIS の起動のしかたで決まる。

```mermaid
flowchart TD
    A{"パスの欄が<br/>QgsFileWidget？"} -- "はい" --> B["fill(パス)<br/>窓を開かない"]
    A -- "いいえ" --> C{"QPUPPETEER_QT_DIALOGS=1<br/>で起動した QGIS？"}
    C -- "はい" --> D["Qt の窓が開く<br/>名前を入れて Open"]
    C -- "いいえ" --> E["OS の窓が開く<br/>閉じることだけできる"]
```

`QgsFileWidget` には、窓を開かずに `fill("C:/path/to/data.gpkg")` でパスを入れられる。

### OS のファイルダイアログは閉じることだけできる

`QFileDialog.getOpenFileName()` などは、既定では OS の窓を開く。OS の窓の中は Qt の部品ではないので、
ファイルを選べない。`qgis_snapshot_ui` には、中身の無い `QFileDialog` として出る。
閉じるには、`qgis_close_widget` に `{"class": "QFileDialog"}` を渡すか、dialog handler の
`action="reject"` を使う。結果はキャンセルと同じになる。

### Qt のファイルダイアログに変える

環境変数 `QPUPPETEER_QT_DIALOGS=1` を付けて pytest を実行すると、pytest が起動した QGIS は、OS の窓の代わりに
Qt の窓を開く。Qt の窓なら、ファイル名を入れて「開く」を押せる。

```python
qgis.locator({"object_name": "importButton"}).click(wait=False)
qgis.locator({"object_name": "fileNameEdit"}).fill("C:/path/to/data.gpkg")
qgis.register_dialog_handler({"class": "QFileDialog"}, button="Open")  # 保存なら "Save"
```

MCP で操作する QGIS では、`QPUPPETEER_QT_DIALOGS=1` を付けて、[launch helper](multiple-qgis.md#launch-token) で
QGIS を起動する。普通に起動した QGIS では、この環境変数は効かない。

<a id="signals"></a>

## Qt の signal を確かめる

signal は pytest から確かめる。MCP からは使えない。pytest が起動した QGIS では、そのまま使える。
自分で起動した QGIS では、`QPUPPETEER_ALLOW_TEST_HANDLERS=1` を付けて QGIS を起動する。

| したいこと | 使うもの |
|---|---|
| 操作の中で出る signal を数える、引数を見る | `signal_spy_start` を**操作の前に**呼ぶ |
| あとで出る signal（非同期の処理の完了など）を待つ | `wait_for_signal` |

### 出た回数と引数を調べる

```python
def test_combo_signal(qgis):
    combo = {"object_name": "myCombo"}
    spy_id = qgis.signal_spy_start(combo, "currentIndexChanged")["spy_id"]

    qgis.locator(combo).select("Option B")
    qgis.locator(combo).select("Option C")

    result = qgis.signal_spy_get_emissions(spy_id)
    assert result["count"] == 2
    print(result["emissions"])  # [{"args": [...]}, {"args": [...]}]
    qgis.signal_spy_stop(spy_id)
```

| メソッド | 戻り値 |
|---|---|
| `signal_spy_start(selector, signal_name, max_emissions=None)` | `spy_id` `matched` `diagnostics` |
| `signal_spy_get_emissions(spy_id, since_index=0)` | `count` `emissions` `next_index` `dropped` |
| `signal_spy_count(spy_id)` | 回数 |
| `signal_spy_stop(spy_id)` | 止めたら `True` |

- `since_index` に前の `next_index` を渡すと、新しい分だけを返す。
- `max_emissions` を超えると、古いものから捨てる。`count` は捨てた分も数え、捨てた数は `dropped` に入る。
- 部品が見つからないと、`matched` が `False`、`spy_id` が -1 になる。その番号や止めた番号を読むと、
  `QgisCommandError`（`spy_not_found`）になる。

### signal を待つ

```python
def test_async_load(qgis):
    qgis.locator({"object_name": "loadButton"}).click()
    result = qgis.wait_for_signal({"object_name": "loader"}, "loadFinished", timeout_s=10)
    assert result["fired"], result
```

`timeout_s` の既定は 5 秒である。戻り値には `fired` `args` `timed_out` `matched` がある。
`wait_for_signal` が見つけるのは、**呼んだあとに出た signal だけ**である。click が返る前に出る signal は、
`signal_spy_start` で調べる。

部品が見つからないと、例外にはならず、`matched` が `False` になる。signal の名前が違うと、
`RequestError`（`worker_execution_error`）になる。

<a id="map-input"></a>

## 地図をマウスとキーで操作する

`qgis.canvas()` は、地図のキャンバスにマウスとキーを送る。作図や選択などのマップツールが、人の操作と同じように動く。

```python
def test_draw_polygon(qgis):
    qgis.locator({"object_name": "mActionAddFeature", "root_object_name": "QgisApp"}).click()
    canvas = qgis.canvas()
    canvas.click((-40800.0, 11200.0))        # 頂点を置く（地図の座標）
    canvas.click((-40200.0, 11200.0))
    canvas.click((-40900.0, 11900.0))
    canvas.press_key("Backspace")            # 最後の頂点を取り消す
    canvas.click((-40200.0, 11800.0))
    canvas.right_click((-40200.0, 11800.0))  # 作図を終える
```

| 操作 | 内容 |
|---|---|
| `click(point, button="left")` / `right_click(point)` / `dblclick(point)` | その点へ動かしてから押す |
| `mouse_down(point)` / `move(point)` / `mouse_up(point)` | 1 つずつ送る |
| `drag(points, steps=5)` | 最初の点で押し、点から点へ `steps` 回で動かし、最後の点で離す |
| `wheel(point, delta=1)` | ホイールを回す。正の数で拡大する |
| `press_key(key, action="tap")` | キーを押す。`"Escape"` `"Return"` `"F2"` などの名前か 1 文字。`"press"` / `"release"` で押したままにできる |
| `type_text(text)` | 文字を 1 文字ずつ、フォーカスのある部品に送る |

どの操作にも `wait=False` を付けられる。`type_text` 以外には `modifiers=["shift"]`
（`shift` `ctrl` `alt` `meta`）も付けられる。

### 座標を決める

座標は、地図の座標である。別の座標系で書くなら `qgis.canvas(crs="EPSG:4326")` とする。
操作に `pixel=True` を付けると、キャンバスの画素で指定する。MCP では `crs` と `pixel` を一緒に使えない。
ダイアログの中のキャンバスは `qgis.canvas({"object_name": "previewCanvas"})` で指す。

先に `set_canvas_extent(xmin, ymin, xmax, ymax)` で範囲を決めると、結果が画面の状態に左右されない。
キャンバスは縦横比に合わせて範囲を広げるので、実際の範囲は戻り値の `extent` で見る。頼んだ範囲は
`requested_extent` に入る。今の範囲は `get_canvas_extent()` で読む。

### 結果を読む

| キー | 内容 |
|---|---|
| `map_point` | マップツールが受け取った地図の点。画素に丸めるので、頼んだ点から最大で半画素ずれる |
| `map_units_per_pixel` | 1 画素の大きさ。できた図形の座標を比べるときの許容差に使う |
| `map_tool` | 今のマップツールのクラス名。違うツールが選ばれていないかを確かめる |
| `extent` | 操作のあとの範囲（`wait=True` のときだけ） |

人が押せない点には送らず、`WidgetOperationError` になる。

| `error` | 意味 |
|---|---|
| `point_outside_canvas` | 点が、見えている地図の外にある |
| `point_covered` | メッセージバーなど、別の部品がその点を覆っている（`covered_by`） |
| `widget_covered` | モーダルの窓が開いている |
| `canvas_not_ready` | キャンバスがまだ使えない |

### キーの送り先と修飾キー

`press_key` はキャンバスに送る。`target="focus"` ならフォーカスのある部品に、selector ならその部品に送る。
たとえば `press_key("Return", target={"object_name": "layerTable"})` は、表に Return を送る。

マウスの `modifiers` は、マウスのイベントにだけ付く。`QGuiApplication.keyboardModifiers()` を読むマップツールには、
先に `press_key("Control", action="press", modifiers=["ctrl"])` でキーを押したままにする。終わったら
`action="release"` で離す。

### 作図のあとに開くフォーム

QGIS 3.34 の標準の作図ツールは、作図のあとに属性のフォームを開く。この窓はモーダルではないので、
dialog handler は答えない。Locator で OK を押す。

```python
form = qgis.locator({"title": "道路 - 地物属性", "scope": "any"})
form.locator({"class": "QPushButton", "text": "OK"}).click()
```

自分のマップツールがフォームを `exec()` で開くなら、`right_click(point, wait=False)` と dialog handler を使う。

MCP では `qgis_canvas_mouse` と `qgis_press_key` を使う。先に `qgis_get_canvas_extent` で範囲を読み、座標を決める。

<a id="map-image"></a>

## 地図を画像にする

画像のツールは 2 つある。今の画面を見るなら `qgis_screenshot`、画像を比べるテストには `qgis_render_map` を使う。

```mermaid
flowchart LR
    C["画面のキャンバス"] --> S["qgis_screenshot<br/>今の表示を保存"]
    L["レイヤと<br/>範囲・大きさ・DPI"] --> R["qgis_render_map<br/>描き直して保存"]
    S --> S2["失敗したときの<br/>様子を見る"]
    R --> R2["基準の画像と<br/>比べる"]
```

`qgis_screenshot` の画像は、ウィンドウの大きさと画面の表示スケールで変わる。`qgis_render_map` の画像は、
渡した条件だけで決まる。pytest のメソッドは `screenshot()` と `render_map()` である。

```python
from pathlib import Path


def test_parcels_style(qgis, tmp_path):
    out = tmp_path / "parcels.png"
    result = qgis.render_map(
        output_path=str(out),
        extent=(139.70, 35.65, 139.72, 35.67),
        crs="EPSG:4326",
        width=800,
        height=600,
        layers=[qgis.get_layer_info("parcels")["id"]],
        background_color="#ffffff",
    )
    assert result["render_errors"] == []
    assert result["skipped_layers"] == []
    assert out.read_bytes() == Path("snapshots/parcels.png").read_bytes()
```

### `render_map` の引数

すべて省略できる。

| 引数 | 既定 | 内容 |
|---|---|---|
| `output_path` | 一時フォルダの新しいファイル | `.png` の絶対パス |
| `extent` | キャンバスの範囲 | `[xmin, ymin, xmax, ymax]`。画像の縦横比に合わせて広がる |
| `crs` | キャンバスの座標系 | `"EPSG:3857"` など |
| `width` / `height` | 800 / 600 | 画素。両方を書くか、両方を省く。10000 まで |
| `dpi` | 96 | 1〜2400。シンボルと文字の大きさが変わる |
| `layers` | 表示中のレイヤ | レイヤ ID の list。先頭が一番上 |
| `background_color` | キャンバスの背景色 | `"#RRGGBB"` `"#AARRGGBB"` 色の名前 |
| `antialiasing` `draw_labels` `draw_selection` | `True` | 描くかどうか |

描画が 30 秒を超えそうなら `timeout_s` を延ばす（MCP は 300 まで）。

### 保存先

- パスは QGIS のある機械のパスである。`screenshot` も `.png` の絶対パスを受ける。
- MCP とスクリプトでは、ファイルが既にあると `file_exists` になる。置き換えるなら `overwrite=true` を付ける。
  画像の隣に `.pgw`（位置のファイル）があるときも同じである。
- pytest のメソッドは、いつも置き換える。相対パスは pytest の作業フォルダから数える。
- MCP の `qgis_render_map` は、画像を結果にも添える。675 KB を超える画像と、別の機械の QGIS の画像は添えず、
  理由を `inline_image` に書く。`include_image=false` なら添えない。

### 結果を確かめる

| キー | 内容 |
|---|---|
| `render_errors` | 描画エラー。`layer_id` と `message` の list |
| `skipped_layers` | 描かれなかったレイヤ。`layer_id` `reason` `message` の list |
| `extent` | 実際に描いた範囲（`render_map` だけ） |
| `complete` / `warning` | `screenshot` だけ。10 秒待っても描き終わらなければ `complete` が `false` になる |

QGIS は、壊れたレイヤ（`invalid_layer`）、縮尺の範囲の外のレイヤ（`out_of_scale_range`）、描いた範囲の外の
レイヤ（`outside_extent`）などを、エラーなしで飛ばす。`skipped_layers` も確かめる。

`screenshot` は、ようこそ画面が出ている間は `canvas_not_ready` になる。

### 毎回同じ画像にする

同じ環境で同じ条件なら、`render_map` は同じ PNG を作る。次のものがあると画像が変わる。

| 画像が変わる原因 | 直し方 |
|---|---|
| スタイルを決めていないレイヤ（QGIS が色を毎回選ぶ） | 色を指定するか、`.qml` を読む |
| ネットワークのレイヤ（XYZ、WMS など） | 手元のデータを使う |
| `now()` や乱数を使う式 | 固定の値にする |
| 別の機械（文字の描き方が違う） | 基準の画像を環境ごとに持つ |
