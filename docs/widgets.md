# 部品を指定して操作する

このページでは、QGIS の画面の部品（widget）を selector で指し、操作し、
状態を確かめる方法を説明する。pytest（`Locator` と `expect`）と Claude（`qgis_*` の MCP ツール）は、
同じ selector と同じ規則を使う。書き方が違う所は、表に並べて示す。

## 最初の例

「Export layer」ダイアログの欄に名前を入れ、形式を選び、ボタンを押す。

```python
from pytest_qgis_puppeteer import expect


def test_export(qgis):
    dialog = qgis.locator({"title": "Export layer"})
    dialog.locator({"object_name": "name_edit"}).fill("roads")
    dialog.locator({"object_name": "format_combo"}).select("GeoPackage")
    dialog.locator({"text": "Add to map"}).check()
    dialog.locator({"text": "Export"}).click()
    expect(dialog).to_be_hidden()
```

Claude は、`qgis_snapshot_ui` で画面を読み、`qgis_fill`、`qgis_select`、`qgis_check`、
`qgis_click_widget` に同じ selector を渡す。最後に `qgis_wait_for` で窓が閉じるのを待つ。たとえば、
`qgis_fill` の引数は次のとおり。

```json
{"selector": {"object_name": "name_edit"}, "value": "roads"}
```

![「Export layer」ダイアログの部品と、それぞれに当たる selector](images/selectors.png)

<a id="selector"></a>

## selector

selector は、部品の条件を書いた dict である。キーを 2 つ以上書くと、すべてを満たす部品に当たる。

### 早見表

| 指したいもの | selector |
|---|---|
| 名前の付いた部品（最も確実） | `{"object_name": "name_edit"}` |
| ボタン | `{"class": "QPushButton", "text": "Export"}` |
| ラベルの付いた入力欄 | `{"label": "Encoding"}` |
| 薄い文字の例が出ている入力欄 | `{"placeholder": "UTF-8"}` |
| 題名で指す窓 | `{"title": "Export layer", "scope": "any"}` |
| 題名の一部で指す窓 | `{"title_contains": "Export", "window": True, "scope": "any"}` |
| メインウィンドウの部品 | `{"object_name": "my_button", "root_object_name": "QgisApp"}` |
| ツールバーやメニューの項目 | `{"class": "QAction", "object_name": "mActionSaveProject", "root_object_name": "QgisApp"}` |
| 開いているメニューの項目 | `{"class": "QAction", "text": "Delete", "scope": "popup"}` |
| QGIS のレイヤパネル | `{"object_name": "theLayerTreeView", "root_object_name": "QgisApp"}` |
| QGIS の属性フォーム | `{"class_inherits": "QgsAttributeDialog", "scope": "any"}` |
| 無効なボタン | `{"class": "QPushButton", "attr": {"enabled": False}}` |
| 同じ条件の 2 番目の部品 | `{"object_name": "row_button", "index": 1}` |

MCP の引数は JSON なので、`True` / `False` は `true` / `false` と書く。

### 部品に当てるキー

| キー | 型 | 当て方 |
|---|---|---|
| `object_name` | str | Qt の `objectName()` と完全一致 |
| `object_name_re` | str | `objectName()` を正規表現で探す（`re.search`） |
| `text` | str | 部品の文字と完全一致 |
| `text_contains` / `text_re` | str | 部品の文字の部分一致 / 正規表現 |
| `class` | str | Python のクラス名と完全一致（`"QPushButton"`） |
| `class_inherits` | str | Qt の型がこのクラスか、その子クラス |
| `title` / `title_contains` | str | 見えている題名の完全一致 / 部分一致 |
| `label` | str | `QLabel` の buddy として結び付いたラベルの文字 |
| `placeholder` | str | 入力欄の `placeholderText()` と完全一致 |
| `role` | str | 部品の役割（[下の表](#role)） |
| `window` | bool | `True` は窓だけ、`False` は窓の中の部品だけ |
| `attr` | dict | `qgis_snapshot_ui` が返す項目の値と完全一致（`{"visible": False}`） |

間違えやすい点は次のとおり。

- **ボタン、ラベル、メニューの項目の文字**には `&` が入っていることがある。
  `&Export` と設定されたボタンは `{"text": "&Export"}` か `{"text_contains": "Export"}` で指す。
  `&` を省けるのは、開いているメニューの項目（`scope="popup"`）だけである
- **コンボボックスと `QGroupBox`** には `text` が当たらない。コンボは `object_name` か `label`、
  `QGroupBox` は `title` で指す
- **題名**は、窓、ドック、MDI の中の窓、メニュー、`QGroupBox` にある。ほかの部品の `windowTitle()`
  には当たらない
- **C++ で作られた QGIS の窓**は、Python では `QDialog` に見えることがある。
  QGIS のクラス名で探すときは、`class` でなく `class_inherits` を使う
- **`QAction`**（メニューやツールバーの項目）は、`object_name` か文字を書くか、
  `class` / `class_inherits` で `QAction` と書いたときだけ候補になる

知らないキー、型の違う値、正規表現の誤りは、探す前に断る。MCP ツールのエラーは `invalid_selector`
である。pytest では、Locator を作ったときに `InvalidSelectorError`（`ValueError` の子クラス）が
上がる。

<a id="role"></a>

### `role` の値

| `role` | 部品 |
|---|---|
| `Button` / `CheckBox` / `RadioButton` | ボタン / チェックできる部品 / 1 つだけ選べる部品 |
| `ButtonMenu` / `ButtonDropDown` | メニューの付いたボタン / 長押しでメニューが開くボタン |
| `EditableText` / `StaticText` / `Graphic` | 入力欄 / 文字のラベル / 画像のラベル |
| `ComboBox` / `SpinBox` / `Slider` / `ProgressBar` | それぞれの部品。日付と時刻の欄は `SpinBox` |
| `List` / `Tree` / `Table` / `PageTabList` | リスト / ツリー / 表 / タブの並び |
| `Dialog` / `AlertMessage` / `Window` | ダイアログ / `QMessageBox` / メインウィンドウとドック |
| `PopupMenu` / `MenuBar` / `ToolBar` / `StatusBar` | それぞれの部品 |
| `Grouping` | `QGroupBox` と、ダイアログのボタンの並び |

`QWidget`、`QTabWidget`、`QAction` などには `role` がない。

### 画面から selector を決める

`qgis_snapshot_ui` は、開いている窓と部品を JSON で返す。pytest では `qgis.snapshot_ui()` を使う。
各部品の `class`、`object_name`、`text`、`label`、`title`、`placeholder`、`role` を、
そのまま selector に使える。`enabled`、`visible`、`read_only` などのほかの項目は、`attr` で使う。

| 結果の項目 | 内容 |
|---|---|
| `active_modal` / `visible_dialogs` | 前に出ているモーダルの窓 / ほかの見えているダイアログ |
| `other_windows` | ダイアログでない窓（外したドックなど） |
| `active_popup` | 開いているメニューなど。メニューの項目は `menu_items` |
| `active_window` | アクティブな窓のクラス、名前、題名 |
| `main_window` | メインウィンドウの部品。`include_main_window=True` のときだけ。結果は大きい |

引数は `max_depth`（既定 8）、`include_invisible`（既定 `False`）、`include_main_window`（既定
`False`）である。

<a id="scope"></a>

## 探す範囲

既定では、前に出ている窓だけを探す。ほかの窓の部品を指すときは、`scope` か `root_object_name` を
書く。

| キーと値 | 探す所 |
|---|---|
| `scope="modal"`（既定） | 前に出ているモーダルの窓。無ければ、アクティブな窓 |
| `scope="active_window"` | アクティブな窓 |
| `scope="popup"` | 開いているメニューなど |
| `scope="any"` | 見えているすべての窓 |
| `scope="modal_stack[N]"` | 重なったモーダルの N 番目。`0` が一番外側、`-1` が一番前 |
| `root_object_name="..."` | その名前の窓の中。窓が無ければ、その名前の見えている部品（パネルなど）の中 |

`root_object_name` を書くと、`scope` は使わない。

次の図は、部品が 1 つに決まるまでの流れである。まず探す窓を決め、次に、
その中で当たった見えている部品を数える。

```mermaid
flowchart TD
    A["selector"] --> B{"root_object_name<br/>がある？"}
    B -- "はい" --> C["その名前の窓か<br/>部品の中"]
    B -- "いいえ" --> D{"scope は？"}
    D -- "modal（既定）" --> E["モーダル。無ければ<br/>アクティブな窓"]
    D -- "active_window" --> F["アクティブな窓"]
    D -- "popup" --> G["開いているメニュー"]
    D -- "any" --> H["見えている窓すべて"]
    C --> I{"見えている部品は<br/>いくつ？"}
    E --> I
    F --> I
    G --> I
    H --> I
    I -- "1" --> J["その部品に決まる"]
    I -- "2 以上" --> K["selector_ambiguous"]
    I -- "0" --> L["隠れた部品を見る"]
```

見えている部品が無いときは、隠れた部品を見る。隠れた部品が 1 つなら、その部品に決まる。
2 つ以上なら `selector_ambiguous`、1 つも無ければ `widget_not_found` になる。

- **QGIS が後ろにある**と、アクティブな窓が無いことがある。そのとき、既定の `scope` の操作は部品を
  見つけられない。メインウィンドウの部品には `root_object_name="QgisApp"` を書くこと
- 部品が前の窓に無く、ほかの見えている窓にあるとき、`expect` と `qgis_wait_for` は「消えた」と
  判断しない。ほかの窓にあることをメッセージに出して、失敗する
- pytest の `qgis.wait_for_widget()` は、`scope` も `root_object_name` も書かなければ、
  見えている窓をすべて探す
- 外側のモーダル（`modal_stack[0]` など）の部品は読めるが、前のモーダルが閉じるまで操作できない

### 親の中を探す

同じ名前の部品が別の所にもあるときは、親の中だけを探す。

| pytest | MCP |
|---|---|
| `qgis.locator({"object_name": "login_form"}).locator({"object_name": "username"})` | `{"object_name": "username", "root_object_name": "login_form"}` |

pytest の `locator()` は何段でもつなげる。子の Locator は、親の待ち時間の設定を引き継ぐ。

```python
form = qgis.locator({"object_name": "login_form", "scope": "any"})
form.locator({"object_name": "username"}).fill("alice")
form.locator({"text": "Log in"}).click()
```

`scope` と `root_object_name` は、一番外側の Locator に書く。子に書いても使わない。

Locator は selector だけを持ち、操作のたびに部品を探し直す。画面が作り直されても、
同じ Locator を使える。

<a id="strict-mode"></a>

## 複数に当たるとき

見えている部品が 2 つ以上当たると、失敗する。最初の部品を黙って選ぶことはない。

| | pytest | MCP |
|---|---|---|
| 操作 | すぐに `SelectorAmbiguousError` | すぐに `selector_ambiguous` |
| 確かめ（`expect` / `qgis_wait_for`） | 時間切れまで待ち、`SelectorAmbiguousError` | 時間切れまで待ち、`selector_ambiguous` |

エラーには、当たった数と候補（10 件まで）が入る。pytest では例外の `last_check` から読める。
次の順に直す。

```python
# 1. object_name で指す
qgis.locator({"object_name": "export_button"}).click()

# 2. 条件か範囲を足す
qgis.locator({"class": "QPushButton", "text": "Export", "scope": "modal"}).click()

# 3. ほかに違いが無ければ、番号で指す
qgis.locator({"class": "QPushButton", "index": 0}).click()
```

`index` は 0 から始まり、**隠れた部品も数える**。画面が変わると番号も変わるので、最後の手段にする。

<a id="actions"></a>

## 操作

| 操作 | pytest（Locator） | MCP |
|---|---|---|
| 押す | `click()` | `qgis_click_widget` |
| ダブルクリック | `dblclick()` | `qgis_click_widget`（`kind="double"`） |
| 右クリック | `click(kind="right")` | `qgis_click_widget`（`kind="right"`） |
| 入力欄に打つ | `fill(value)` | `qgis_fill` |
| 欄を離れる | `blur()` | `qgis_blur` |
| 項目、タブ、行を選ぶ | `select(value)` | `qgis_select` |
| チェックを付ける / 外す | `check()` / `uncheck()` | `qgis_check` / `qgis_uncheck` |
| キーを押す | `press(key, modifiers=None)` | `qgis_press_key`（`key`, `modifiers`, `target=selector`） |
| 1 文字ずつ打つ | `press_sequentially(text)` | `qgis_press_key`（`text`, `target=selector`） |
| 窓を閉じる | `close()` | `qgis_close_widget` |
| プログラムから値を入れる | `set_value(value)` | `qgis_set_value` |
| 表の行を読む | `read_rows()` | `qgis_read_rows` |

pytest の Locator は、操作できる状態になるまで[待つ](#waiting)。**MCP ツールは待たない。**
操作できなければ、すぐにエラーを返す。

共通の引数は次のとおり。

| 引数 | 既定 | 使える操作 | 内容 |
|---|---|---|---|
| `wait` | `True` | `blur` と `read_rows` のほか | `False` は、操作を QGIS に頼んですぐ返る。確認の窓を出すボタンに使う（[詳しく](dialogs-and-map.md#wait-false)） |
| `verify` | `True` | `fill` / `select` / `check` / `uncheck` / `set_value` | `False` は、入れたあとの値を比べない |
| `cell` | `None` | `click` / `dblclick` / `check` / `uncheck` / `set_value` | 表、リスト、ツリーの[行を指す](#rows) |
| `timeout_s` | 5 秒 | Locator の操作（MCP には無い） | 操作できるまで待つ秒数 |

MCP ツールは `instance` も受ける（[QGIS を選ぶ](multiple-qgis.md#choose-qgis)）。

### 押す

`click()` は、ボタンなら部品自身の `click()` で押す。`click()` を持たない部品は、
中心にマウスのイベントを送る。

| 相手 | `click()` の動き |
|---|---|
| コンボボックス | 一覧を開くだけ。項目は `select()` で選ぶ |
| チェックの付く `QGroupBox` | 枠の中身でなく、チェックの印を押す |
| メニューを持つ `QAction` | メニューを開く（結果の `menu_opened`）。続けて `scope="popup"` で項目を押す |
| タブの並び、メニューバーそのもの | `no_item_at_point`。タブは `select()`、メニューは `QAction` を指す |

`kind` は `"left"`（既定）、`"double"`、`"right"` のいずれか。右クリックで開くメニューは、
`wait=False` で押してから項目を選ぶ。メニューの扱いは[ポップアップ](dialogs-and-map.md#popups)を
参照。

マウスのイベントで押した結果に `accepted: false` があれば、どの部品もイベントを受け取っていない。
何も起きていなければ、反応する部品を selector で指し直す。

### キーを押す

```python
name = qgis.locator({"object_name": "name_edit"})
name.fill("ro", commit=False)   # 欄に残る。補完の一覧を確かめられる
name.press("Enter")             # Enter で確定する
name.press("A", modifiers=["ctrl"])
```

- `key` は Qt のキーの名前（`"Enter"`、`"Escape"`、`"Tab"`、`"F2"` など）か 1 文字である。
  `modifiers` は `"shift"`、`"ctrl"`、`"alt"`、`"meta"` のリストである
- キーを送る前に部品を押し、フォーカスを移す。フォーカスは操作のあとも残る
- **MCP の `qgis_press_key` は、`target` を省くと地図のキャンバスに送る。**
  部品に送るときは `target` に selector を書く。`target="focus"` は、今フォーカスのある部品に送る。
  `qgis_fill` のあとはフォーカスが無いことがあり、そのときは `no_focus_widget` になる
- `press_sequentially()` が途中で止まると、打ち直さずに失敗する。打ち終えた数は、
  例外の `details["keys_sent"]` にある

キャンバスへのキーは[地図への入力](dialogs-and-map.md#map-input)を参照。

### 窓を閉じる

`close()` は、部品が入っている窓を、人が × を押したときと同じく閉じる。
ダイアログなら取り消しと同じである。

```python
qgis.locator({"title": "Export layer", "scope": "any"}).close()
```

- ドックと MDI の中の窓は、それ自身を selector で指して閉じる
- 窓が閉じるのを断ると、結果が `closed: False` になる。これは失敗ではない
- QGIS のメインウィンドウと、× の無いパネルは閉じられない（`widget_not_closable`）
- 閉じるときに確認を出す窓には `wait=False` を付ける

### 操作のあとのフォーカス

`click` と `press` のあとは、操作した窓と部品にフォーカスが残る。`fill`（`commit=True`）、`select`、
`check`、`uncheck`、`blur` は、前の窓とフォーカスに戻す。ほかの人が同じ QGIS で打っているときに
操作すると、その人の打ちかけの欄が確定することがある。

<a id="values"></a>

## 値

### どの操作を使うか

人の操作を試すときは、部品の種類で `fill`、`select`、`check` を選ぶ。テストの前提を作るだけなら
`set_value` を使う。Claude が人の代わりに操作するときは、`qgis_set_value` を使わない。

```mermaid
flowchart TD
    A{"何をしたい？"}
    A -- "人と同じ操作" --> B{"相手は？"}
    A -- "テストの前提作り" --> C["set_value"]
    A -- "キーの動きを試す" --> D["press /<br/>press_sequentially"]
    B -- "文字・数・日付・パス" --> E["fill"]
    B -- "コンボ・タブ・行" --> F["select"]
    B -- "チェック・ラジオ" --> G["check / uncheck"]
    B -- "行のチェック" --> H["check(cell=...)"]
    B -- "ボタン・メニュー" --> I["click"]
```

| | `fill` / `select` / `check` | `set_value` |
|---|---|---|
| アプリの反応 | 人が操作したときと同じ（`textEdited`、`editingFinished`、`activated`、`clicked` が出る） | 人の操作の signal は出ない |
| 見えていない部品、モーダルの裏の部品 | 断る | 入れられる |
| 無効な部品、読み取り専用の部品 | 断る | 断る |
| validator | 受け付けない文字は入らない | 調べない。結果の `acceptable_input` で分かる |
| 元に戻す履歴 | 残る | 消える |

操作と部品が合わないと `wrong_method` になり、`hint` に合う操作が入る。
人が入れられない値は `no_user_path` になる（リンク表示の `QgsFileWidget`、
`QgsCheckableComboBox` など）。

### 値の形

| 部品 | 操作 | 渡す値 | 読むときの値 |
|---|---|---|---|
| `QLineEdit` / `QTextEdit` / `QPlainTextEdit` | `fill` | 文字 | 文字 |
| `QSpinBox` / `QDoubleSpinBox` | `fill` | 整数 / 数 | 数 |
| 日付の欄 | `fill` | `"2026-10-20"` | 同じ形の文字。QGIS の部品の NULL は `None` |
| 時刻の欄 | `fill` | `"09:30:00"` | 同じ形の文字。NULL は `None` |
| 日時の欄 | `fill` | `"2026-10-20T09:30:00"` | 同じ形の文字。NULL は `None` |
| `QgsFileWidget` | `fill` | 1 つのパス（まだ無い場所でもよい） | パス |
| `QComboBox` | `select` | 項目の文字か番号 | 選んでいる項目の**文字** |
| `QTabWidget` | `select` | タブの名前か番号 | 選んでいるタブの**番号** |
| `QListWidget` | `select` | 項目の文字、番号、[行の指定](#rows) | 選んでいる行の番号 |
| 表、ツリー、`QListView` | `select` | 番号か[行の指定](#rows) | 行の番号（無ければ `-1`）。ツリーの子の行は番号のリスト |
| `QCheckBox` / `QRadioButton` / チェックの付く `QGroupBox` | `check` / `uncheck` | なし（`set_value` は `True` / `False`） | `True` / `False` |

`set_value` は、どの部品にも同じ形の値を受ける。番号は 0 から始まる。文字は完全一致。
同じ文字の項目が 2 つ以上あれば失敗するので、番号で指す。
三状態のチェックボックスの「一部チェック」は `"partial"` になり、`to_be_checked()` を満たさない。

OS のファイルダイアログでは、ファイルを選べない。パスは `QgsFileWidget` の欄に `fill` で入れる
（[ファイルダイアログ](dialogs-and-map.md#file-dialogs)）。

### 入れたあとの確かめ

値を入れる操作は、入れたあとに値を読み直す。頼んだ値と違えば `value_not_applied` で失敗する。
範囲の外の数、長すぎる文字、validator が受け付けない文字などで起こる。結果には、
前の値 `prior_value` と、入れたあとの値 `value_after` が入る。

値を自分で整形する欄では、整形したあとの値を渡すか、`verify=False` を付ける。

### `fill` と確定

`fill()` は、欄の文字を全部置き換え、欄を離れる。欄を離れると値が確定する（`editingFinished`）。

| 書き方 | 動き |
|---|---|
| `fill("roads")` | 打って、欄を離れる |
| `fill("ro", commit=False)` | 打って、欄に残る |
| `blur()` / `qgis_blur` | 欄を離れて確定する。フォーカスがその部品に無ければ何もしない（`left: false`） |
| `press("Enter")` | Enter で確定する。ダイアログの既定のボタンが押されることがある |

打った文字が途中の形のまま欄を離れると、`input_not_acceptable` になる。
キーを打つたびに動く処理（入力に続きを補う補完など）を試すときは、`press_sequentially()` を使う。

<a id="tables"></a>

## 表・リスト・ツリー

<a id="rows"></a>

### 行を指す

`select()` の値と、`click()`、`dblclick()`、`check()`、`uncheck()` の `cell` には、
同じ形で行を書く。

| 形 | 指す行 |
|---|---|
| `3` または `{"row": 3}` | 画面に並んでいる順の 3 番（0 から） |
| `{"row": 3, "column": "Type"}` | その行の Type の列 |
| `{"text": "name"}` | どれかの列の文字が `name` の行 |
| `{"text": "name", "column": "Field"}` | Field の列の文字が `name` の行 |
| `{"path": ["Roads", "Primary"]}` | ツリーの子の行。上の段から順に、文字か番号で書く |

- 文字は、画面に出ている文字と完全一致である。`column` は見出しの名前か番号
- `text` と一緒に書いた `column` は、探す列であり、操作する列でもある。別の列を押すときは、
  行の番号を使う
- `row` と `text` は、ツリーの一番上の段だけを探す。子の行は `path` で指す。畳まれた段は、自動で開く
- 隠れた列の文字でも行を指せる。そのとき `click` は、同じ行の見えている列を押す
- 複数の行に当たると `row_ambiguous` になる。`column` を足すか、番号で指す

### 選ぶ、押す、編集する

| | pytest | MCP |
|---|---|---|
| 行を選ぶ | `table.select({"text": "name", "column": "Field"})` | `qgis_select(selector=..., value={"text": "name", "column": "Field"})` |
| 行をダブルクリック | `table.dblclick(cell={"row": 0})` | `qgis_click_widget(selector=..., kind="double", cell={"row": 0})` |
| 行のチェックを付ける | `layers.check(cell={"path": ["Roads", "Primary"]})` | `qgis_check(selector=..., cell={"path": ["Roads", "Primary"]})` |

ダブルクリックで編集する表では、セルを開いてから、中の入力欄に `fill` する。欄を離れると確定する。

```python
table = qgis.locator({"object_name": "fields_table"})
table.dblclick(cell={"text": "name", "column": "Field"})
table.locator({"class": "QLineEdit"}).fill("road_name")
```

### 行のチェック

QGIS のレイヤパネルのチェックも、`cell` で付け外しできる。グループ、レイヤ、
凡例の分類の順に `path` を書く。

```python
layers = qgis.locator({"object_name": "theLayerTreeView", "root_object_name": "QgisApp"})
layers.uncheck(cell={"path": ["Roads", "Primary"]})
expect(layers).not_.to_be_checked(cell={"path": ["Roads", "Primary"]})
```

行のチェックの値は、`"checked"`、`"unchecked"`、`"partial"` のいずれか。
人が押せないチェックは `cell_not_checkable` になる。チェックのある列が別なら、`column` を足す。

### 行を読む

`qgis_snapshot_ui` も表の中身を返すが、先頭の 100 行、50 列までである。
全部を読むには `read_rows()` を使う。

```python
table = qgis.locator({"object_name": "fields_table"})
data = table.read_rows()
assert data["columns"] == ["Field", "Type"]
assert ["name", "Text"] in data["rows"]
```

| 引数 | 既定 | 内容 |
|---|---|---|
| `start` | `0` | 読み始める行 |
| `max_rows` | `None` | 読む行の数。pytest は最後まで読む。MCP は 1 回に 1000 行まで |
| `path` | `None` | ツリーの段。その段の子の行を読む |
| `role` | `"display"` | 読む値。`"edit"`、`"user"`（行に持たせた ID など）、`"check"`、`"tooltip"`、Qt のロールの番号 |
| `cell` | `None` | 1 つのセルだけ読む（MCP だけ。pytest は `qgis.read_cell(selector, cell, role=...)`） |

結果は `rows`、`row_count`、`start` と、`columns`（リストには無い）である。MCP で続きを読むには、
`start` を進める。`more_rows: true` があれば、モデルがまだ読んでいない行がある。

`read_rows()` は、隠した行も返す。見えている行だけの数は、`qgis_inspect_widget` の結果の
`visible_row_count` で分かる（隠れた行があるときだけ入る）。

snapshot のツリーは、開いている段の子の行を `child_rows` に、畳まれた行を `collapsed_rows` に出す。

<a id="waiting"></a>

## 待つ

pytest の Locator は、操作の前に自動で待つ。時間は既定で 5 秒、確かめる間隔は 0.25 秒。
QGIS が操作の直前に断っても、待てば直る理由なら、時間切れまで試し直す。

```mermaid
flowchart TD
    A["click() などを呼ぶ"] --> B["部品を探す"]
    B --> C{"複数に当たった？"}
    C -- "はい" --> D["SelectorAmbiguousError"]
    C -- "いいえ" --> E{"操作できる？"}
    E -- "はい" --> F{"QGIS が<br/>操作できた？"}
    E -- "いいえ" --> G{"時間切れ？"}
    G -- "いいえ" --> H["0.25 秒待つ"]
    H --> B
    G -- "はい" --> I["WidgetNotActionableError"]
    F -- "はい" --> J["結果を返す"]
    F -- "待てば直る" --> H
    F -- "直らない" --> K["WidgetOperationError"]
```

待てば直る理由で断られたまま時間切れになると、`WidgetOperationError` が上がる。

待つ時間は、次のように変える。

| 変える範囲 | 書き方 |
|---|---|
| 1 回の操作 | `click(timeout_s=10)` |
| その Locator と子の Locator | `qgis.locator(selector, default_timeout_s=10)` |
| 1 回の確かめ | `expect(locator).to_be_visible(timeout_s=10)` |
| 続けて行う確かめ | `expect(locator, timeout_s=10)` |
| MCP | `qgis_wait_for(..., timeout_s=10)`（既定 5、最大 120） |

`expect()` は、Locator の `default_timeout_s` を引き継がない。

開くときに動く部品には、`qgis.locator(selector, stable=True)` を使う。
親の中での位置と大きさが 2 回続けて同じになるまで待ってから、操作する。

Claude は、操作の前に状態を待つときに `qgis_wait_for` を使う。

```json
{"until": "actionable", "selector": {"text": "Export"}, "timeout_s": 10}
```

<a id="actionable"></a>

### 操作できる状態（actionable）

操作ごとに必要な条件は次のとおり。QGIS は操作の直前にも同じ条件を確かめるので、
MCP ツールにも当てはまる。

| 操作 | 見える | モーダルに覆われていない | 有効 | 読み取り専用でない |
|---|---|---|---|---|
| `click` / `dblclick` / `press` / `press_sequentially` / `close` | 要る | 要る | 要る | |
| `fill` / `select` / `check` / `uncheck` | 要る | 要る | 要る | 要る |
| `set_value` | | | 要る | 要る |
| `blur` | | | | |
| `read_rows` | 要る（MCP では要らない） | | | |

どの操作でも、部品が 1 つに決まる必要がある。

MCP の `until="actionable"` は `click` の条件、`until="editable"` は `fill` の条件である。
`QScrollArea` の中で画面の外にある部品は、操作の前に自動で見える所まで動かす（`set_value` は
動かさない）。

<a id="expect"></a>

## 状態と値を確かめる

`expect()` と `qgis_wait_for` は、条件を満たすまで待つ。pytest で `assert locator.is_visible()` と
書くと 1 回しか確かめないので、画面が変わるのを待つ所には `expect()` を使う。

```python
status = qgis.locator({"object_name": "status_label"})
expect(status).to_have_text("Done", timeout_s=10)
expect(qgis.locator({"object_name": "spinner"})).to_be_hidden()
```

| 確かめること | pytest（`expect(locator)`） | MCP（`qgis_wait_for`） |
|---|---|---|
| 見える | `to_be_visible()` | `until="visible"` |
| 見えない、または無い | `to_be_hidden()` | `until="hidden"` |
| 有効 / 無効 | `to_be_enabled()` / `to_be_disabled()` | `until="enabled"` / `"disabled"` |
| 文字が同じ | `to_have_text("Done")` | `until="text"`, `expected="Done"` |
| 文字を含む | `to_contain_text("Do")` | `until="text_contains"`, `expected="Do"` |
| 値が同じ | `to_have_value(12)` | `until="value"`, `expected=12` |
| チェックがある | `to_be_checked()` | `until="checked"` |
| チェックが無い | `not_.to_be_checked()` | `until="unchecked"` |
| 行のチェックがある | `to_be_checked(cell={"row": 0})` | 無い。`qgis_read_rows` に `cell` と `role="check"` を渡して読む |
| 見えている部品の数 | `to_have_count(0)` | `until="count"`, `expected=0` |
| 表の行の数 | `to_have_row_count(3)` | `until="row_count"`, `expected=3` |

- `not_` を付けると、条件が逆になる（`expect(status).not_.to_have_text("Running")`）
- 部品が無くても満たせるのは、`to_be_hidden()`、`not_.to_be_visible()` と、
  部品の数の確かめだけである。`to_be_disabled()` や `not_.to_have_text(...)` は、
  部品が現れるのを待つ
- **コンボボックスは `to_have_value()` で確かめる。** コンボには文字が無いので、
  `to_have_text()` は満たさない。タブの値は番号である
- `to_have_count()` は、隠れた部品と `index` を無視する。複数に当たる selector を使える
- 行の数には、隠れた行も入る。ツリーでは、一番上の段の行の数である
- 時間切れは、pytest では `AssertionError`、MCP では `wait_timeout` になる。どちらにも、
  最後に見た状態が入る

ダイアログが 1 つも開いていないことは、次のように確かめる。

```python
dialogs = qgis.locator({"scope": "any", "window": True, "class_inherits": "QDialog"})
expect(dialogs).to_have_count(0)
```

### 窓を待つ

モーダルの窓は `qgis.wait_for_modal("Export")`、モーダルでない窓は
`qgis.wait_for_widget({"title": "Export layer"})` で待つ。MCP では `qgis_wait_for` の
`until="modal"` と `until="visible"` を使う。閉じるのを待つ方法は
[ダイアログのページ](dialogs-and-map.md#dialog-handler)、メニューを待つ方法は
[ポップアップ](dialogs-and-map.md#popups)にある。`wait_for_*` は、時間切れになると `TimeoutError` を
上げる。

### 待たずに読む

| Locator のメソッド | 返すもの |
|---|---|
| `exists()` | 当たる部品があるか（隠れていても `True`） |
| `is_visible()` / `is_enabled()` | 見えるか / 有効か |
| `count()` | 見えている部品の数 |
| `get_text()` | 文字。文字の無い部品、見つからない部品、パスワード欄は `None` |
| `get_value()` | 値（形は[値の形](#values)の表）。無ければ `None` |
| `snapshot()` | 部品とその中の写し。見つからなければ `None` |

複数に当たって決まらなければ、`SelectorAmbiguousError` が上がる。`exists()` と `count()` は、
複数に当たってもかまわない。ただし、親の Locator が複数に当たると、同じ例外になる。

MCP では `qgis_inspect_widget` が、状態と値をまとめて返す。pytest では
`qgis.inspect_widget(selector)` を使う。

```json
{"success": true, "status": "found", "count": 1,
 "widget": {"class": "QPushButton", "object_name": "export_button", "text": "Export", "role": "Button"},
 "visible": true, "not_covered": true, "enabled": false, "editable": true, "actionable": false,
 "geometry": {"x": 244, "y": 300, "width": 80, "height": 20}, "text": "Export", "value": "Export"}
```

| `status` | 意味 |
|---|---|
| `found` | 1 つに決まった。表には `row_count`、チェックできる部品には `checked` も入る |
| `not_found` | 無い。`diagnostics.reason` に理由がある |
| `ambiguous` | 複数に当たった。`diagnostics.candidates` に候補がある |
| `elsewhere` | 前の窓には無いが、ほかの見えている窓にある。`scope` か `root_object_name` を足す |

`operation="fill"` などを渡すと、`actionable` をその操作の条件で決める（既定は `"click"`）。
`snapshot=True` で、部品の写しも返す。

<a id="passwords"></a>

## パスワード欄

パスワード欄の文字は、QGIS の外に返さない。`echoMode` が `Normal` でない `QLineEdit`、
`QgsPasswordLineEdit`、QGIS の認証画面のトークンなどが対象である。プラグインがふつうの欄に
出している秘密は、見分けられない。

| すること | 結果 |
|---|---|
| 値を入れる | できる。結果の `prior_value` と `value_after` は `None` |
| `get_text()` / `get_value()` | `None` |
| snapshot、`qgis_inspect_widget` | 文字を返さず、`masked: true` を付ける |
| selector の `text` | 当たらない |
| pytest の診断と MCP の操作記録 | 入れた値を `"***"` に置き換える |

部品が見つからないなど、相手がパスワード欄か分からない失敗でも、記録の値を `"***"` に置き換える。

次のものは隠せない。本物のパスワードをテストのコードに書かず、環境変数から読むこと。

- テストのコードに直接書いた文字。失敗した行が表示されるため
- `print` した値、`qgis_execute_python` のコードと結果に書いた値

```python
import os

qgis.locator({"object_name": "password_edit"}).fill(os.environ["TEST_DB_PASSWORD"])
```

## 操作が失敗したとき

| pytest の例外 | 起こるとき | 読む所 |
|---|---|---|
| `InvalidSelectorError` | selector の書き方が違う | メッセージ |
| `SelectorAmbiguousError` | 複数に当たった | `last_check` |
| [`WidgetNotActionableError`](troubleshooting.md#not-actionable) | 操作できる状態にならないまま時間切れ | `last_check` |
| `WidgetOperationError` | QGIS が操作を断った、値が入らなかった | `error`（コード）、`message`、`details`、`widget` |
| `TimeoutError` | `read_rows()` か `wait_for_*` の時間切れ | メッセージ |

`TimeoutError` のほかは `pytest_qgis_puppeteer` から import できる。MCP ツールは、
同じコードを tool error の `code` に入れて返す。

`qgis.click_widget(selector)` や `qgis.fill(selector, value)` のように `qgis` のメソッドを
直接呼ぶと、MCP と同じく待たない。ふだんは Locator を使う。

次のコードは、pytest の Locator では時間切れまで待って試し直す。MCP では `qgis_wait_for` で
待ってから、もう一度呼ぶ。

| コード | 意味 |
|---|---|
| `widget_not_visible` | 見えない（別のタブ、隠れたパネル） |
| `widget_covered` / `point_covered` | モーダルの裏にある / 押す点に別の部品が重なっている（`covered_by`） |
| [`widget_disabled`](troubleshooting.md#widget-disabled) / [`widget_readonly`](troubleshooting.md#widget-readonly) | 無効 / 読み取り専用 |
| `item_disabled` / `item_hidden` | 選ぶ項目かタブが無効 / 隠れている |
| `cell_disabled` / `row_hidden` | 行のセルが無効 / 行が隠れている |

次のコードは、待っても直らない。

| コード | 直し方 |
|---|---|
| [`selector_ambiguous`](troubleshooting.md#selector-ambiguous) / `invalid_selector` | selector を直す |
| `wrong_method` / `unsupported_widget_type` | `hint` の操作を使う / 中の入力欄など、対応する部品を指す |
| `invalid_value` / `invalid_argument` | 値か引数の形を直す（`expected_form`、`message`） |
| [`value_not_applied`](troubleshooting.md#value-not-applied) / `input_not_acceptable` | 欄が受け付ける値にする |
| `no_user_path` / `user_path_failed` | 人の操作では入らない部品か値。テストの前提なら `set_value` を使う |
| `combo_item_not_found` / `tab_not_found` / `list_item_not_found` / `column_not_found` | `available` の候補から選ぶ |
| `item_ambiguous` / `column_ambiguous` / `index_out_of_range` | 正しい番号で指す |
| `row_not_found` / `row_ambiguous` | 行の文字を直す / `column` を足すか、番号で指す |
| `cell_not_checkable` / `column_hidden` | チェックの見えている列を `column` で指す |
| `cell_needs_a_view` / `not_an_item_view` / `no_model` | 表、リスト、ツリーを指す / モデルが入ってから操作する |
| `click_missed` / `no_item_at_point` / `menu_not_opened` | `message` と `hint` を見て、画面に出ている項目を指す |
| `widget_not_clickable` / `widget_not_closable` / `row_collapsed` / `no_visible_column` | 人にも操作できない。別の部品を指すか、画面の設定を変える |
| `widget_gone` / `row_gone` | 操作の間に部品か行が消えた。画面が落ち着いてから操作する |
| `no_focus_widget` / `set_value_failed` | キーを送る欄を selector で指す / 値を入れる処理の例外（`message`）を直す |

[`widget_not_found`](troubleshooting.md#widget-not-found) は、pytest の Locator では部品が現れるまで
待ち、時間切れで `WidgetNotActionableError` になる。`wait=False` の操作では、
あとで起きた失敗は戻り値に入らず、[捕まらなかった例外の記録](hidden-failures.md#uncaught-exceptions)
に残る。

<a id="qgis-methods"></a>

## `qgis` fixture のメソッド

`qgis` fixture のメソッドは同期で、`await` は要らない。失敗した結果は例外になる
（`QgisCommandError`。部品の操作と行の読み取りは、その子の `WidgetOperationError`）。
QGIS を操作するメソッドは、`instance=` で宛先の QGIS を選べる。

| 分類 | メソッド | 内容 |
|---|---|---|
| 部品 | `locator(selector)` | 部品を指す Locator を作る。ふだんはこれを使う |
| | `snapshot_ui()` | 開いている窓と部品を読む |
| | `inspect_widget(selector)` | 部品の状態と値を読む |
| | `click_widget(selector)` / `close_widget(selector)` / `fill(selector, value)` / `select(selector, value)` / `check(selector)` / `uncheck(selector)` / `blur(selector)` / `set_value(selector, value)` | Locator の同じ操作を、待たずに 1 回行う |
| | `read_rows(selector)` / `read_cell(selector, cell)` | 表の行 / 1 つのセルを読む |
| | `wait_for_widget(selector, visible=True)` | 部品が見える（見えなくなる）まで待つ |
| 窓とメニュー | `wait_for_modal(title_contains)` / `wait_for_modal_closed()` | モーダルが開く / 閉じるまで待つ |
| | `wait_for_popup(title_contains=None)` / `wait_for_popup_closed()` | メニューが開く / 閉じるまで待つ（[ポップアップ](dialogs-and-map.md#popups)） |
| 自動の答え | `dialog_handler(predicate)` / `register_dialog_handler(predicate)` | `with` の間だけ / テストの間、確認の窓に自動で答える（[dialog handler](dialogs-and-map.md#dialog-handler)） |
| | `unregister_dialog_handler(name)` / `list_dialog_handlers()` | 自動の答えを外す / 一覧を読む |
| 地図 | `canvas()` | キャンバスをマウスとキーで操作する道具を返す（[地図への入力](dialogs-and-map.md#map-input)） |
| | `canvas_mouse(action, point)` / `press_key(key)` | マウスの操作 / キーを 1 回送る |
| | `get_canvas_extent()` / `set_canvas_extent(xmin, ymin, xmax, ymax)` | 地図の範囲を読む / 決める |
| | `screenshot()` / `render_map()` | 今のキャンバス / 条件を決めた地図を画像に保存する（[地図の画像](dialogs-and-map.md#map-image)） |
| レイヤ | `list_layers()` / `get_layer_info(layer_name)` | レイヤの一覧 / 1 つのレイヤの情報を読む |
| | `select_features(layer_name, expression)` / `get_selected_features(layer_name)` | 式で地物を選ぶ / 選んだ地物を読む |
| | `wait_for_project_loaded()` | プロジェクトのレイヤが読めるまで待つ |
| Python | `execute_python(code)` | QGIS の中でコードを実行し、`_result` に入れた値を返す |
| | `execute_python_detailed(code)` | 同じく実行し、成否、標準出力、traceback も返す。コードの失敗を例外にしない |
| signal | `wait_for_signal(selector, signal_name)` | signal が出るまで待つ（[signal](dialogs-and-map.md#signals)） |
| | `signal_spy_start(selector, signal_name)` / `signal_spy_get_emissions(spy_id)` / `signal_spy_count(spy_id)` / `signal_spy_stop(spy_id)` | signal の記録を始める / 読む / 数える / やめる |
| 画面に出ない失敗 | `get_recent_exceptions()` / `clear_recent_exceptions()` | 捕まらなかった例外を読む / 消す（[詳しく](hidden-failures.md#uncaught-exceptions)） |
| | `get_recent_messages()` / `clear_recent_messages()` | ログのメッセージを読む / 消す（[詳しく](hidden-failures.md#message-log)） |
| QGIS の選択 | `list_instances()` | つながっている QGIS の一覧を読む（[複数の QGIS](multiple-qgis.md#choose-qgis)） |
| | `use_instance(instance_id)` / `get_default_instance()` | 以後の宛先を決める（`None` で戻す） / 今の宛先を読む |
| | `list_rejected()` | 登録を断られた QGIS の一覧を読む |
| | `abandon_launch(launch_token)` | 起こした QGIS を待つのをやめる（[launch token](multiple-qgis.md#launch-token)） |
| QGIS を待つ | `wait_for_worker()` / `wait_for_ready()` | QGIS が 1 つ以上つながる / 呼び出しに答えるまで待つ |
| | `wait_for_exit()` | QGIS が自分で終わるまで待つ（pytest が起こした QGIS だけ。[詳しく](pytest.md#wait-for-exit)） |
| 呼び出しと記録 | `call(command, params=None, timeout_s=None)` | 名前でコマンドを呼ぶ（[コマンド](reference.md#commands)）。失敗した結果も dict で返す |
| | `step(name)` / `unrecorded()` | `with` の中の呼び出しを 1 つのステップにまとめる / 記録しない（[診断](pytest.md#diagnostics)） |
| | `set_recorder(recorder)` / `get_recorder()` | 記録先を替える / 読む。ふつうは使わない |
| 接続 | `connect()` / `close()` | つなぐ / 切る。`qgis` fixture では要らない |

Python スクリプトで使う非同期の `AutomationClient` は、[Python API](reference.md#python-api)を参照。
