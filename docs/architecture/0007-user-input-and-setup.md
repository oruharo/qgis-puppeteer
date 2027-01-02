# ADR-0007: 値の入れ方を「人の操作」と「状況作り」に分ける

- **Status**: Accepted（未実装。実装は順に入れる）
- **Date**: 2026-11-05
- **Deciders**: qgis-puppeteer maintainers
- **Related**:
  - ADR-0002 §2「API の例」、§8「actionability」、§11.2「Locator の提供メソッド」、§19.2〜19.4「Qt test プリミティブ」「将来の Worker 側ハンドラ候補（`test.click_strict`）」 — **本 ADR で書き直す**
  - MCP のツール `qgis_set_widget_value` / `qgis_click_widget` / `qgis_canvas_key`（`gateways/mcp.py`） — **本 ADR で分ける・改名する**

## Context

### 値は入るが、アプリが反応しない

Locator の `fill` / `select` / `check` / `uncheck` は Playwright の名前で、docstring にも
「Playwright 流」とあるが、中身はどれも `qgis_set_widget_value`、つまり部品の setter
（`setText` / `setCurrentIndex` / `setChecked` / `setValue` …）を呼ぶだけで、
docstring は「意図を読みやすくするためのエイリアス」と書いている。

Qt の部品には、**人の操作でしか出ない合図**がある。setter ではそれが出ない：

| 部品 | setter で出る | 人の操作だと加わる |
|---|---|---|
| `QComboBox` | `currentIndexChanged` | `activated` / `textActivated`（同じ項目を選び直しても出る） |
| `QLineEdit` | `textChanged` | `textEdited`、確定で `editingFinished` / `returnPressed` |
| `QCheckBox` / `QRadioButton` | `toggled` / `stateChanged` | `clicked` |
| `QSpinBox` / `QDoubleSpinBox` / 日付・時刻 | `valueChanged` | 確定で `editingFinished`（`keyboardTracking` が off なら `valueChanged` も確定のとき） |
| `QTabWidget` | `currentChanged` | `tabBarClicked` |
| 表・ツリー・リストの行 | `currentChanged` / `selectionChanged` | `pressed` / `clicked` / `itemClicked` |
| 行のチェック | `itemChanged` / `dataChanged` | `clicked`（と、押した行が今の行になる） |

アプリが人の操作の合図に結んだ処理（「人が選んだときだけ覚える」「欄を離れたら検索する」）は、
テストでは走らない。テストは値が入ったので通り、アプリが反応していないことに気付けない。
回り道（`execute_python` で合図を emit する）は、人の操作を試していないのに試したことにする。
MCP で AI が人の代わりに QGIS を操作するときも同じで、アプリが反応しない。

発端は、`QComboBox.activated` で選んだものを覚えるドックのテスト（select では activated が
出ず、click は `click()` を持たない部品を押せない）。抜けはコンボだけではない。

一方で、**テストの前提を作る**ときは人の操作は要らない。前提の値を入れたいだけなのに、
人の操作の合図に結んだ処理が走る（重い処理・確認のダイアログ）のは邪魔になる。
見えていないタブの欄に前提の値を入れたいこともある。

### 「人にできないこと」の確かめが、Locator と Worker で別々

- Worker の `_resolve_actionable_widget` が確かめるのは「無効でないか」だけで、見えるか・
  モーダルに覆われていないかは、pytest の Locator が自分の側で待っているだけ
  （`Locator._wait_actionable`）。MCP から呼ぶと、見えない部品にもモーダルの裏の部品にも
  値が入り、押せてしまう。
- Locator が待つのは `qgis_check_actionability` の visible / enabled / not_covered（モーダル）で、
  待ち終わると Worker を 1 回呼ぶだけ。`check_actionability` は押す点の重なり（`covered_point`）を
  見ないので、Worker 側で確かめを足すと「Locator は操作できると見たのに Worker が断る」が起き、
  試し直さずにすぐ失敗する。

### Worker は、どの操作として呼ばれたかを知らない

- `fill` / `select` / `check` / `uncheck` はどれも同じ `set_widget_value(selector, value)` を呼ぶ。
  Worker は値と部品の種類から道を決めるので、`check()` を `QLineEdit` に呼ぶと `str(True)`、
  つまり "True" が入って成功する。Playwright は、合わない要素への `fill` / `select_option` /
  `check` を例外にする。
- Worker のハンドラは知らない引数を無視する（`params.get` だけ。今は断る。ADR-0006 D3）。引数を足して振る舞いを分けると、
  古い QGIS プラグインと組み合わせたときに黙って古い振る舞いになる。

### ほかの道具の分け方

- **Playwright**：`fill` / `select_option` / `check` は「人の意図」の段で、キーを全部再現は
  しないが、人の変更で出るイベントを出し、結果を確かめる（`check` は状態が変わらなければ例外）。
  生の入力（`press` / `press_sequentially` / `mouse`）は別の段で、「特別な扱いがあるときだけ」。
  前提は UI で作らない（API・`storage_state`・`route`）。逃げ道に `evaluate` / `dispatch_event`。
  操作の前に部品を見える所までスクロールする。待てば直る理由（見えない・覆われている）で
  操作できなければ、timeout まで試し直す。Playwright の MCP も、入れる操作を意図ごとのツールに分けている。
- **Squish**：`type` / `mouseClick` / `clickItem` / `clickTab` で人の操作をまね、プロパティ・関数を
  直接呼ぶ道もある。docs は「試したいのは人が体験する振る舞いなので、ほとんどの場合はまねる方がよい」、
  業務ルールの例では準備に `setCurrentIndex` を使う。
- **TestComplete**：`SetText` は人の操作のイベントを出さない、要るなら `Keys`、と docs に明記。
- **pytest-qt**：「部品のメソッドを使えば適切な合図が出る」と勧めるが、人の操作でしか出ない合図に
  ついては Qt の docs と食い違う。上の問題そのもの。

どれも「試す振る舞いは人の操作で、準備は直接」と分けている。Qt の docs も、この区別を
「user」と「programmatically」の言葉で書いている（`textEdited` の説明など）。

### Qt での確かめ（QGIS 3.34.6 / Qt 5.15.13、Windows）

上流と同じく `QApplication.sendEvent` で送って確かめた。レビューでの追試を含む。

**通る道**

- どの部品も、**Qt 自身の公開の処理**を通せば、人の操作の合図が出る：
  - 入力欄：フォーカス → `selectAll()` → `insert(text)` で `textEdited`。`insert` は validator・
    `maxLength`・`inputMask` を通る（受け付けない文字列なら変わらない）。
  - コンボ：`showPopup()` → 一覧の今の項目を狙いの項目にする → 一覧に Return で、
    `activated` が出て一覧が閉じる。同じ項目なら `activated` だけ（人と同じ）。QGIS の
    `QgsMapLayerComboBox` / `QgsFieldComboBox` / `QgsScaleComboBox`、200 項目のコンボ、
    `exec()` で出したモーダルの中のコンボでも 1 回の `activated` で効く。
  - チェックボックス・ラジオ：`click()` で `clicked`。選ばれたラジオの `click()` は `clicked` だけ。
  - スピンボックス：中の欄に `textFromValue(value)` を `insert`。前置き・後置きの文字、
    `specialValueText`、ドイツ語の locale（桁区切り）でも正しい値になる。C++ が作った
    スピンボックスでも `textFromValue` は Python から呼べる。
  - タブ：タブバーのそのタブの位置へのマウスで `tabBarClicked`。
  - 行：セルの位置へのマウス（今の `click(cell=)`）で `clicked` / `itemClicked`。
  - 行のチェック：チェックの印の位置（自分で組んだ `QStyleOptionViewItem` から
    `SE_ItemViewItemCheckIndicator`）へのマウスで、リスト・ツリーの子の行・表の 2 列目とも
    `itemChanged` と `clicked` が出る（Windows 既定と fusion のスタイルで同じ）。
  - QGIS の `QgsFileWidget`：中の欄に `insert` すると `fileChanged`。

**落とし穴**

- **コンボの一覧があとから開いて残る**。`showPopup()` の直後に Return すると、その場では選べて
  一覧も閉じたように見えるが、Windows 系のスタイル（`windowsvista` / `windows`、素の Qt の
  アプリの既定）では、開くアニメーション（`UI_AnimateCombo`）が終わる約 150ms 後に一覧が現れ、
  開いたまま残る。残った一覧はポップアップとして居座るので、そのあとの `scope="popup"`・
  dialog handler・重なりの判定が狂う。fusion（QGIS の既定の QgsAppStyle）では起きない。
  `showPopup()` の間だけ `QApplication.setEffectEnabled(Qt.UI_AnimateCombo, False)` にすれば残らない。
  **`showPopup()` の直後に元へ戻してから**項目を選んで Return しても残らない（400ms 後も閉じたまま）。
- **コンボの項目をマウスで押す道は時間に頼る**。開いた直後のクリックは無視される
  （マウスで開いたときは `doubleClickInterval` の 500ms、`showPopup` でも開き終わる前）。
- **無効な項目**は一覧の今の項目にならない。確かめずに Return すると**前の項目が選ばれる**。
  **隠した行**は今の項目になってしまう（人には選べない）。
- **窓がアクティブでないと、フォーカスを移しても FocusIn / FocusOut が送られない**。
  テスト中の QGIS は前に出ていないことが多いので、「次の操作でフォーカスが移って欄が確定する」
  が起きない（`editingFinished` が出ない。表のセルのエディタも確定しない）。
  `QApplication.setActiveWindow(window)` で Qt の中だけ窓をアクティブにすると、フォーカスの移動で
  人と同じく確定する（Qt 自身の autotest が窓マネージャ無しでフォーカスを試す手）。
  ただし QGIS が前に出ている（アプリがアクティブな）ときは、アクティブな窓の部品へフォーカスを移すと、
  Qt が OS にもその窓のアクティブ化を頼む（`setFocus` の中。人が窓を押したのと同じく OS の前面も移る）。
  その知らせは後からイベントで届く。前に出ていなければ Qt は頼まない（Windows の Qt 5.15 で確かめた）。
  そのうえで `clearFocus()` すれば「欄を離れる」になり、`QSpinBox`（`keyboardTracking` off）は
  `valueChanged` + `editingFinished`、日付も同じ。Return と違い、ダイアログの既定のボタンは押されない。
  QGIS の浮いたドックでも同じで、メインウィンドウに戻すとフォーカスはキャンバスに戻り、
  アクティブなレイヤは変わらない。
- **モーダルが開いているときに裏の窓をアクティブにすると**、Qt がすぐモーダルへアクティブを戻し、
  そのときモーダルで打ちかけの欄に `editingFinished` が出る（人にはありえない確定）。
- **補完（`QCompleter`）の一覧が開いた欄**は、`clearFocus()` しても確定しない（一覧も残る）。
  先に一覧を閉じれば確定する。インラインの補完は、キーで打つと補われるが `insert` では補われない。
- **validator が「途中」と見る文字**（10〜99 の欄に "5"）は、欄を離れても `editingFinished` が出ない。
- **三状態のチェックボックス**は、`click()` 1 回で「一部チェック」になり、`isChecked()` は True になる。
- **複数選択のリスト**では、選ばれている行を押すと選択が外れる（今の行は変わらない）。
- **日付・時刻を表示の書式で打つ**と表せない値がある：`dd.MM.yy` で 2024 年が 1924 年に、
  日の欄の無い書式（`MM/yyyy`）では日が元のまま、秒の欄の無い時刻では秒が入らない、
  月の名前（`MMM`）は部品の locale で書かないと通らない。
- **QGIS の `QgsCheckableComboBox`** は、一覧に Return しても今の項目が変わるだけで、チェックは変わらない。
- **欄を離れたあとに Enter を押す**と、`editingFinished` → `returnPressed` → `editingFinished` の順になる
  （人が「打つ → Enter → 離れる」なら `returnPressed` → `editingFinished` → `editingFinished`）。
  Enter で確定する欄を試すなら、欄に残ってから Enter を押す（D4）。
- 読み取り専用の `QLineEdit` にも `setText` は効く（今のコードの注釈「readOnly への setText は no-op」は誤り）。
  `insert` も効く。読み取り専用の `QgsFileWidget` にも `setFilePath` は効く。

**合図のほかに、部品に残る状態も違う**

- `QLineEdit.setText` は `isModified()` を False に戻し、元に戻す履歴も消す。`selectAll()` + `insert` は
  `isModified()` を True にし、履歴に残す。`QPlainTextEdit` の `setPlainText` と `insertPlainText` も同じ
  （`document().isModified()` と履歴）。アプリが `editingFinished` の中で `isModified()` を見て
  「人が変えたときだけ保存する」と書いていると、setter の道ではその処理が動かない。

**人が QGIS を使っている横で操作したとき**

MCP では、人が QGIS で作業している横で AI が操作することがある。人が欄 U に打ちかけているときに
AI が人の道で操作した（人の打鍵は OS と同じく窓へ送り、Qt がその窓のフォーカスのある部品へ回す）：

- どの場合も、**人の打ちかけの欄 U に `editingFinished` が出る**（人が自分で別の窓へ移ったときと同じ）。
  AI の的の欄がフォーカスを持つ以上、避けられない。
- **別の窓**の部品を操作したあと：人の打鍵はそのまま U に入る。ただし Qt の中のアクティブな窓が
  AI の窓のままなので、人が U から別の欄へ移っても U に `editingFinished` が**出ない**（人の確定が抜ける）。
  操作のあとで Qt の中のアクティブな窓を人の窓に戻すと、人が移ったときに出る。
- **同じ窓**の部品を操作したあと：`fill` のあとの人の打鍵は**どこにも入らない**（フォーカスのある部品が無い）。
  `fill(commit=False)` のあとは**AI の欄に入る**。`select` のあとは**AI のコンボに入り、項目が替わる**
  （打った文字で始まる項目が選ばれる）。操作のあとでフォーカスを U に戻すと、人の打鍵は U に入り、
  人が移ったときに `editingFinished` も出る。U の文字は変わらない（戻すときの理由が `OtherFocusReason` /
  `ActiveWindowFocusReason` なので、全体は選ばれない）。

## Decision

### D1. 3 つの段と、名前の対応

| 段 | 何のため | pytest（Locator） | MCP のツール |
|---|---|---|---|
| **人の操作** | 試したい振る舞い。AI が人の代わりに操作する | `fill` / `select` / `check` / `uncheck` / `blur`、`click()`（左・`cell` 無し） | `qgis_fill` / `qgis_select` / `qgis_check` / `qgis_uncheck` / `qgis_blur`、`qgis_click_widget`（左・`cell` 無し） |
| **生の入力** | 特別なキー・マウスの扱いを試す | `click(kind=, cell=)` / `dblclick` / `press` / `press_sequentially`、`Canvas` | `qgis_click_widget`（`kind` / `cell`）/ `qgis_press_key` / `qgis_canvas_mouse` |
| **状況作り** | テストの前提の値を入れる | `set_value` | `qgis_set_value` |

- **MCP のツールは Locator のメソッドと 1 対 1 にする**。今の `qgis_set_widget_value` は無くし、
  `qgis_fill` / `qgis_select` / `qgis_check` / `qgis_uncheck` / `qgis_set_value` に分ける。
  Worker の RPC の名前と、公開のクライアント（`E2EAutomationClient`）のメソッドも同じ名前に揃える
  （`set_widget_value` は無くす）。リリース前なので古い名前は残さない。
  - 記録（recording）から pytest のテストへ書き起こすとき、名前をそのまま置き換えれば済む。
    名前の似た別の段へ取り違えることがない。
  - Worker は呼ばれた名前で操作を知る。部品と合わない操作は断る（D2 の `wrong_method`）。
  - 引数も操作ごとに持てる：`commit` は `fill` だけ、`cell` は `check` / `uncheck` / `set_value`
    （行の選択は今どおり `select` の値 `{"text", "column"}` で指す）。`check` / `uncheck` に値は無い。
  - MCP の注記はツールごとに付ける：`qgis_set_value` は `idempotent_hint=True`、人の操作の段の
    ツールは `False`（同じ値でも毎回 `activated` や確定の合図が出る）。
  - 古い QGIS プラグインには新しい名前のハンドラが無いので、組み合わせると知らないコマンド
    （`invalid_command`）でその場で失敗する。黙って setter の道を通ることはない。逆も同じ
    （古いクライアントの `qgis_set_widget_value` は新しい Worker に無い）。PROTOCOL_VERSION は上げない。
- **`fill` / `select` / `check` / `uncheck` は人の操作の段にする**（今の setter から変える。
  リリース前なので名前は替えず、振る舞いを名前に合わせる）。
- 左クリックの既定（`click()` / `QAction.trigger()` / メニューの項目）は「部品自身の呼び出し」で、
  人の操作の段に入れる。マウスのイベントを送る `kind` / `cell` 付きは生の入力の段。
- 状況作りは今の setter の道そのもの。人の操作の合図は約束しない（出る合図はプログラムが setter を
  呼んだときと同じ）。`set_value` の docstring と `qgis_set_value` の説明の 1 行目で、そう言い切る
  （「プログラムから入れる。人の操作の合図は出ず、アプリは人が操作したときのようには反応しない。
  前提を作るとき専用」）。部品に残る状態も setter と同じ（入力欄の `isModified()` は False、元に戻す履歴は消える）と書く。
- 値の形（コンボは文字か番号、日付は `yyyy-MM-dd`、行は `{"text", "column"}` …）・`verify`・
  `cell`・`wait` は段によらず同じ。違うのは**入れ方と、断る条件**（D2・D5）。
- Worker の中の作りは、段の 3 つではなく**道の 2 つ**に分かれる：人にできるかを確かめて人の道で入れる
  （人の操作と生の入力）、確かめずに setter で入れる（状況作り）。人の操作と生の入力の違いは、
  細かさと、結果を読み直して確かめるかどうかだけ。
- 結果と記録には、呼ばれた操作の名前（= Locator のメソッド名）を必ず残す。

### D2. 人の道の約束（人の操作と生の入力）

1. **Qt 自身の公開の処理を通す**。合図を emit したり、部品の中の状態を書き換えたりしない。
   出る合図は、人が同じ操作をしたときと同じになる。
2. **時間を待たない**。待つのは条件だけで、決まった時間は待たない。時間に頼る道（コンボの項目の
   マウス）は選ばない。アニメーションのように、待たないと後で状態が崩れるものは、その処理の間だけ止める
   （D3 のコンボ）。
3. **人にできないことは Worker で断る**。Worker が操作の直前に確かめるので、MCP からの呼び出しも
   同じに守られる：
   - 見えている（`isVisible()`）。QScrollArea の中で画面の外なら、Playwright と同じく
     見える所まで出してから操作する（`ensureWidgetVisible`）。タブの裏など、出せないものは断る。
   - 無効でない。読み取り専用でない（入力系）。
   - モーダルに覆われていない（`_is_not_covered_by_modal`）。押す点にほかの部品が重なっていない
     （`covered_point`）。
   - 無効な項目・隠れた行・無効なタブ・隠れたタブを選ばない。
   - 操作と部品が合っている（`fill` は入力系、`select` はコンボ・タブ・行、`check` / `uncheck` は
     チェックできる部品か行のチェック）。合わなければ `wrong_method` で断り、hint で合うメソッドを示す。
   - `wait=False` で積んだ処理は、実行するときにもう一度確かめる（前に積んだ処理が `exec()` の
     ダイアログを開いていることがある）。
4. **確かめは 1 つの関数にまとめる**。`qgis_check_actionability`（今の `qgis_inspect_widget`）と、各操作のハンドラの直前の確かめは、
   同じ関数（操作の種類を受け取る）を通す。判断のもとが 1 つなので、Locator が待ち終えたあとに
   Worker が別の理由で断ることは、待つ間に状態が変わった場合だけになる。
5. **断る理由を、待てば直るものと直らないものに分ける**。Locator は、Worker が待てば直る理由で
   断ったら timeout まで試し直す（Playwright と同じ）。直らない理由はすぐ失敗にする。途中まで
   実行してから断られたもの（`keys_sent` が 1 以上など）は、重なるので試し直さない。
   コードの名前は実装のときに今のコードと揃えて決めてよいが、分け方は次のとおり：

   | 分け | 理由（コードの例） |
   |---|---|
   | 待てば直る | 見えない（`widget_not_visible`）、モーダルに覆われている（`widget_covered`）、押す点が重なっている（`point_covered`）、無効（`widget_disabled`）、読み取り専用（`widget_readonly`）、項目・タブが無効か隠れている（`item_disabled` / `item_hidden`、`row_hidden`、`cell_disabled`） |
   | 直らない | 値の形が違う（`invalid_value`）、合わない操作（`wrong_method`）、人の道が無い（`no_user_path`、D3）、人の道で入らなかった（`user_path_failed`、D3）、途中の入力（`input_not_acceptable`、D4）、読み直して違う（`value_not_applied`）、扱えない部品（`unsupported_widget_type`）、selector の誤り |

   user-guide のエラー表の「Locator での扱い」の列も、この分けで書く。
6. 3 を通ったあとで、**対象の窓を Qt の中でアクティブにし**（`QApplication.setActiveWindow`）、
   人が押したのと同じくフォーカスを移す。人は窓を押してから操作するので、その状態に合わせる。
   QGIS が前に出ていなければ OS の前面の窓は変わらない（前に出ていれば、人が押したのと同じく
   OS の前面もその窓へ移る）。この処理は 1 つの関数に閉じ込める（D8）。
7. 人の操作の段は、入れたあと読み直して確かめる（今の `verify`）。読み直しは人の目に見える状態で比べる
   （三状態のチェックは `checkState()`、複数選択の行は「その行が選ばれているか」も）。
   読み直して違うとき（`value_not_applied`）は、hint で「アプリ自身が合図を受けて値を変えた
   （先頭に戻す、チェックを戻す など）こともある」と添える。setter のときより起きやすくなるため。
8. すでに望む状態の `check` / `uncheck` は何もしない（Playwright と同じ）。`select` は同じ項目でも
   選び直す（人が選び直したときと同じく `activated` が出る）。ただし複数選択のリストでは、
   選ばれている行を押すと外れるので、もう選ばれていれば押さない。

### D3. 部品ごとの道（人の操作の段）

| 部品 | 道 |
|---|---|
| `QLineEdit`（`QgsFileWidget` の中の欄も） | フォーカス → `selectAll()` → `insert(text)` → 欄を離れる（D4） |
| `QTextEdit` / `QPlainTextEdit` | フォーカス → `selectAll()` → `insertPlainText(text)` → 欄を離れる |
| `QSpinBox` / `QDoubleSpinBox` | 中の欄に `textFromValue(value)` を `insert` → 欄を離れる |
| 日付・時刻 | 中の欄に `widget.locale().toString(値, displayFormat())` を `insert` → 欄を離れる。入れる前に、その文字を `dateTimeFromText` で読み戻して同じ値に戻るかを確かめ、戻らなければ `no_user_path` で断る（hint で `set_value` を勧める） |
| `QComboBox` | 項目が有効で隠れていないことを確かめる → `UI_AnimateCombo` を止めて `showPopup()` → すぐ元に戻す（`finally` で） → 一覧の今の項目にし、なったことを確かめる → 一覧に Return |
| `QCheckBox` / `QRadioButton` | `checkState()` が望む状態になるまで `click()`（三状態なら最大 2 回）。ならなければ失敗（外せないラジオなど） |
| チェックの付く `QGroupBox` | チェックの印の位置にマウス（枠は `click()` を持たない） |
| `QTabWidget` | タブバーのそのタブの位置にマウス。タブバーが隠れている・タブが無効か隠れている・タブがスクロールで見えていない、は断る |
| 表・ツリー・リストの行 | 文字で当てた列（隠れていれば最初の見えている列）のセルにマウス（`click(cell=)` と同じ道。畳まれた段は開く）。押したあと、その行が選ばれていることも確かめる |
| 行のチェック（`cell=`） | チェックの印の位置にマウス（delegate が人のクリックと同じ道で `setData` を呼ぶ）。状態が変わらなければ `value_not_applied` |

- **人の道が無い部品は `no_user_path` で断る**：`QgsCheckableComboBox`（一覧のチェックの人の操作は
  別に設計する）、リンク表示の `QgsFileWidget`（`setUseLink(True)`、中の欄が見えない）、表示の書式で
  表せない日付。hint で `set_value` を勧めるのは、このコードのときだけ。
- **下位クラスで道のあとの状態が合わないとき**（一覧が `view()` で開かない、Return のあと今の項目が
  変わらない など）は `user_path_failed` で失敗にする。**setter に黙って切り替えない**。
- **いくつかの部品を組み合わせた部品**は、中の標準の部品を selector で指す（`QgsFileWidget` の中の欄と
  同じ考え）。表に無い部品に `fill` などを呼ぶと `unsupported_widget_type` で、hint で
  「中の標準の部品を指す」か「生の入力の段（`click` / `press`）」を示す。
- **表のセルの編集**は、`dblclick(cell=)` でエディタを開き、エディタ（`QLineEdit` など）に `fill` する。
  欄を離れるとエディタが確定する。QGIS の属性テーブルでよく使うので docs に書く。
- 状況作りの段は、今の `_prepare_widget_value` の setter のまま。
- 編集できるコンボに、項目に無い文字を打つ道は今回は作らない（今も `combo_item_not_found`）。

### D4. `fill` は欄を離れるところまで（Playwright との違い）

- `fill(value)` は打って、**欄を離れる**：その欄が持つポップアップ（補完の一覧）を閉じてから
  `clearFocus()`。`editingFinished` が出て、`keyboardTracking` が off のスピンボックスにも値が入る。
- 欄を離れるときに `hasAcceptableInput()` が False（validator が「途中」と見る文字）なら、
  確定の合図が出ていないので失敗（`input_not_acceptable`）にする。
- `fill(value, commit=False)` で**欄に残る**。補完の候補を見る、打ったあと `press("Enter")` で
  確定する、などに使う。docs では「`commit=False` は入らない、ではなく、欄に残る」と書く。
  - `commit=False` のとき読み直すのは**欄の文字**（スピンボックス・日付は中の欄の文字）。
    `keyboardTracking` が off のスピンボックスは確定まで `value()` が変わらないので、`value()` では比べない。
  - 欄に残ったあとで離れるには `blur()`（MCP は `qgis_blur`）。`fill` の確定と同じく、補完の一覧を閉じて
    `clearFocus()` し、途中の入力なら `input_not_acceptable`。フォーカスがその部品の中に無ければ何もしない。
- Playwright の `fill` は欄を離れない（ブラウザでは次のクリックで自然に離れる）。Qt では
  (1) 欄を離れたとき（`editingFinished`）に動く処理が多い、(2) `keyboardTracking` が off の
  スピンボックスは確定まで `value()` が変わらず、入ったかを確かめられない、ので既定を変える。
- 確定に Return は使わない。`QLineEdit` は Return を親へ流すので、ダイアログの既定のボタンが押される
  （人の Enter と同じだが、「入れる」の既定にはできない）。
- `clearFocus()` のあとはフォーカスのある部品が無くなる。今の `press_key(target="focus")` は、
  フォーカスのある部品が無いと黙ってキャンバスへ送る。これをやめ、`no_focus_widget` で断る
  （キャンバスへ送りたいなら `target="canvas"` と書く）。
- インラインの補完は `insert` では補われない（キーで打つ `press_sequentially` なら補われる）。docs に書く。

### D5. 状況作りの段は「見えるか」だけ確かめない

- `set_value` / `qgis_set_value` は、見えるか・モーダルに覆われているか・押す点の重なりは確かめない
  （見えていないタブの欄に前提を入れる、などのため。タブの裏の部品も `isEnabled()` は True）。
- **`Locator.set_value` が待つのは**、selector が 1 つに決まる・有効・（入力系なら）読み取り専用でない、
  だけ。見えることは待たない（今の `_wait_actionable` は visible を要るので、段ごとに待つ条件を変える）。
  user-guide の「actionable とは」の節に、操作ごとに待つ条件の表を足す。
- 無効・読み取り専用は、今と同じく断る（`widget_disabled` / `widget_readonly`）。無効な項目・無効なタブも
  断る（`item_disabled`）。アプリが守っている約束のことが多く、そこに書けるとアプリでは起きない状態で
  テストが通る。隠れた項目・見えていないタブは選べる。隠れた行は `row_hidden` で断る（文字で
  探すときに候補から外すのと揃える）。外す引数は、要る場面が来てから足す。
- 合わない操作（`wrong_method`）はここには無い。`set_value` は部品の種類から入れ方を決める（今と同じ）。
- 値の形の確かめ・範囲外・候補に無い文字・`verify` は人の操作の段と同じ。

### D6. 生の入力の段

- `Locator.press(key)` と `Locator.press_sequentially(text)` を足す。Playwright と同じく、
  送る前に人の道の確かめをし、窓をアクティブにしてフォーカスを移す（今の
  `canvas_key` の `target=selector` は部品に送るだけで、フォーカスを移さない）。
- MCP の `qgis_canvas_key` はどの部品にも送れるのに名前がキャンバスに狭い。`qgis_press_key` に
  改名する（リリース前なので古い名前は残さない）。触る所：Worker のハンドラ名、
  `AutomationClient.canvas_key`、`Canvas.press_key` / `type_text`、MCP の instructions の文言、
  README、user-guide、記録（recording）の読み手。これは別のコミットでよい。
- 段ごと・操作ごとに、Worker が確かめることは次のとおり：

  | 操作 | 見える・覆われていない | 押す点の重なり | 無効・読み取り専用 | 窓をアクティブに | あとで戻す（D8） |
  |---|---|---|---|---|---|
  | `fill`（`commit=True`）/ `select` / `check` / `uncheck` / `blur` | 確かめる | マウスを使う道だけ | 確かめる | する | 戻す |
  | `fill(commit=False)` | 確かめる | 確かめない | 確かめる | する | 戻さない |
  | `click()`（左・`cell` 無し、部品） | 確かめる | 確かめない（部品自身の呼び出し） | 無効だけ | する | 戻さない |
  | `click()`（`QAction` / メニューの項目） | 確かめる（`QAction` の `isVisible()` と、載っている窓。開いているポップアップの項目は覆われていない） | 確かめない | 無効だけ | しない | — |
  | `click(kind=, cell=)` / `dblclick` | 確かめる | 確かめる（今どおり） | 無効だけ | する | 戻さない |
  | `press` / `press_sequentially` | 確かめる | 確かめない | 無効だけ | する | 戻さない |
  | `set_value` | 確かめない | 確かめない | 確かめる | しない | — |

- `click()` が「見える・覆われていない」を Worker でも確かめるようになるのは、`fill` などと同じく
  振る舞いの変化（Consequences）。
- `QAction` も、Locator がもともと待っていたとおり確かめる。隠した `QAction` はメニューにも
  ショートカットにも出ず、モーダルが開いている間は裏の窓のメニューもショートカットも使えないので、
  人にはできない。開いているポップアップ（メニュー・コンボの一覧）の中の部品は、親の無いメニューで
  モーダルの子孫でなくても、人が押せるので覆われていないとみなす。
- `click()` を持たない独自の QWidget は、今は左クリックの既定が `widget_not_clickable` になる。
  人はその部品を押せるので、左クリックの既定は、`click()` が無ければ**部品の中心へのマウス**にする
  （押す点の重なりも確かめる）。
- マウスのイベントは、人が押したときと同じ部品に送る：その点の一番内側の部品で、スクロールする
  部品は `viewport()`。部品自身に送っても、入れ物の中の部品や viewport には届かないのに成功に
  見える。どの部品も受け取らなければ `accepted: false` を添える（`ignore()` する自作の部品と
  区別できないので、失敗にはしない）。
- メニューを持つ `QAction` は、`trigger()` ではメニューが開かないので、載っているメニューバーの
  その位置を押す。どこにも出ていなければ `menu_not_opened` で断る。

### D7. コンボの `click`

- 左クリックはこれまでどおり「部品自身の呼び出し」に揃え、コンボは `showPopup()` で一覧を開く
  （ここではアニメーションを止めない。開くのが目的なので、残ってよい）。一覧が開くのは待たない
  （メニューと同じく `scope="popup"` の auto-wait / `qgis_wait_for(until="popup")` が待つ）。
- 項目を選ぶのは `select`（人の操作の段）。開いた一覧の項目をマウスで押すのは時間に頼るので、
  docs では勧めない。一覧が開いていても `select` はそのまま選べる。

### D8. 窓をアクティブにする処理と、そのあと

- 窓をアクティブにする処理は 1 つの関数に閉じ込める。`QApplication.setActiveWindow` は Qt 6.5 で非推奨。
  この関数は、使える道が無い版では黙って何もしないのではなく、使えないことが分かるようにする
  （Qt 6 の道は Open Questions）。
- **戻すかどうかは、操作のあとにフォーカスが要るかで分ける**（D6 の表）。人が QGIS を使っている横で
  操作しても、人の打鍵の行き先と人の確定を崩さないため（Context「人が QGIS を使っている横で操作したとき」）。
  - **フォーカスを残さない操作**（`fill`（`commit=True`）/ `select` / `check` / `uncheck` / `blur`）は、
    操作の前の Qt の中のアクティブな窓と、その窓のフォーカスのある部品を覚えておき、操作のあとでそこへ戻す。
    戻すのはフォーカスの理由 `OtherFocusReason` で（全体を選ばない）。合図は操作の中で出終わっているので、
    戻しても AI の操作の結果は変わらない。
    ただし、覚えた部品が操作の間に消えた・隠れた・無効になったときと、操作の間にモーダルやポップアップが
    開いたとき（`wait=False` で出した確認など）は戻さない（モーダルの裏の窓をアクティブにすると、
    モーダルの打ちかけの欄が確定してしまう）。前がどこでもなかった（QGIS が前に出ていないテスト）なら、
    アクティブな窓も「無し」に戻す。
  - 戻す前に、OS へ頼んだアクティブ化の知らせ（Context）を届けておく。届く前に戻すと、あとから届いた
    知らせが操作した窓をまたアクティブにし（OS の前面もそのまま）、人の打鍵がそちらへ入る。届けてから
    戻せば、戻すときのフォーカスの移動が OS へ元の窓のアクティブ化を頼み、余計な FocusIn / FocusOut も
    出ない。届けるときは人の入力とソケット（次の呼び出し）を処理せず、`wait=False` で積んだ処理も
    動かさない（積んだ `click` がモーダルを `exec()` すると、操作が返らなくなる）。
  - **フォーカスを残すのが目的の操作**（`click` / `dblclick` / `press` / `press_sequentially` /
    `fill(commit=False)`）は戻さない。人がクリックしたあとと同じく、操作した窓と部品にフォーカスが残る。
    人が同じ窓で打っている最中なら、人の打鍵はその部品へ入る。避けられないので docs と MCP の
    instructions に書く。キャンバスへの `press_key`（`target="canvas"`）も、窓をアクティブにして
    戻さない（アクティブな窓が無いと、Qt はショートカットを動かさない）。ただしフォーカスは移さず
    （キャンバスの上の数値の欄から奪わない）、アクティブにできなくてもキーは送って `warning` を返す。
  - このため、selector の `scope="active_window"` と snapshot の `active_window` は、
    最後に `click` / `press` などで操作した窓を指す（`fill` / `select` などでは変わらない）。docs に書く。
  - 人の打ちかけの欄に `editingFinished` が出るのは、戻しても避けられない。MCP の instructions に
    「人が QGIS で打っている最中に操作すると、人の打ちかけの欄が確定する」と書く。
  - 結果に、アクティブにした窓と、戻したかどうかを入れる（記録から、どの窓が `active_window` になったかが分かる）。
- 今の `click` の `focus_like_a_click` もこの関数を通す（表のセルのエディタが、窓がアクティブでない
  ときに確定しない件が直る）。
- コンボの `UI_AnimateCombo` は `showPopup()` の間だけ止め、`finally` で戻す（D3）。`activated` から
  呼ばれるアプリの処理（`exec()` の確認など）は、元の設定のまま走る。

### D9. このリポジトリのテスト

- Qt のテストは offscreen で走り、fixture が窓をアクティブにしている。このままだと、窓をアクティブに
  する処理を消してもテストが通る。人の道のテストは、**窓をアクティブでない状態にしてから**操作する
  （別の窓をアクティブにしておく）。
- コンボの道のテストは、スタイルを `windows` と `fusion` の両方で回す（一覧が残る件は Windows 系の
  スタイルでしか起きない）。
- D8 の戻し方のテスト：人の打ちかけの欄がある窓（同じ窓・別の窓）で `fill` / `select` などをしたあと、
  人の打鍵（窓へ送る）がその欄に入り、人が移ったときに `editingFinished` が出ること。`click` / `press` などは
  戻さないこと。操作の間にモーダルが開いたら戻さないこと。
- Locator のテストは、メソッドごとに正しい RPC の名前と引数を送るか、待てば直るコードで試し直すか、
  `set_value` が見えることを待たないか、を確かめる。

### D10. ADR-0002 と docs の書き直し

- ADR-0002 §11.2 の表を D1 の 3 つの段に合わせ、`dblclick` / `close` / `read_rows` / `count` /
  `set_value` / `press` / `press_sequentially` / `blur` まで含めて書き直す。§2 の API の例
  （`set_widget_value`）も新しい名前にする。
- ADR-0002 §8 に「Worker も操作の直前に同じ関数で確かめ、Locator は待てば直る理由なら試し直す」を足す。
  §8.3 の「Client 側の操作系 API は auto-wait を内蔵」は今でも実際と違う（クライアントのメソッドは
  待たない。待つのは Locator）ので直す。
- ADR-0002 §8.3 の注（#24）「表の行の操作は人の操作と同じ経路で」は、選択モデルに入れる道
  （状況作りの段）の説明なので、そう書き直す。
- §19.3 の「`qtbot.mouseClick` / `keyClicks` → `click_widget` / `set_widget_value` で代替済み」は誤り
  （`set_widget_value` は `textEdited` を出さない）。本 ADR の人の操作の段で代替した、と直す。
- §19.2 の「より厳密なイベントシミュレーションが必要になったら `QTest.mouseClick`」と、§19.4・Roadmap の
  `test.click_strict` は、本 ADR で置き換わったと書く（`QTest` ではなく、Qt 自身の公開の処理を通す）。
- 「人の操作と同じ」と書いている setter の道の説明を直す：`set_widget_value` の docstring
  （「人のクリックと同じく itemChanged」）、`Locator.check` の docstring、user-guide の
  「人の操作と同じく」の箇所。
- 「readOnly への setText は no-op」という誤りを、`_prepare_widget_value` の注釈、`_widget_is_writable` の
  docstring、`Locator.fill` の docstring、user-guide の `widget_readonly` の行でまとめて直す。
- MCP の instructions と各ツールの説明：
  - `qgis_set_widget_value` を参照している所（QgsFileWidget の案内、`qgis_wait_for` の `value` の説明）を
    新しいツールの名前にする。`qgis_canvas_key` の文言は改名に合わせる。
  - 見えない・覆われているで断ったときの hint は、人の操作で直す道（タブを開く、モーダルを閉じる、
    `qgis_wait_for(until="actionable")` で待つ）だけにする。`qgis_set_value` は勧めない（勧めるのは
    `no_user_path` のときだけ、D3）。
  - `qgis_set_value` の説明に「前提を作るとき専用。アプリは反応しない。AI が人の代わりに操作するときは
    使わない」と書く。
  - ダイアログを出す処理には `wait=false` を使うことを書く。
  - 人が QGIS で打っている最中に操作すると、人の打ちかけの欄が確定し、`click` / `press` などのあとは人の打鍵が
    操作した部品へ入ることがある（D8）、と書く。
- user-guide：
  - MCP のツールと Locator のメソッドの対応表を足す（`qgis_wait_for` の対応表と同じ形）。
  - `set_value` を `set_widget_value` の略として使っている所を直す。
  - 操作ごとに待つ条件の表（D5）、エラー表の「Locator での扱い」（D2.5）、`commit` / `blur`、
    `active_window` が最後に操作した窓になること（D8）、表のセルの編集（D3）、インラインの補完（D4）。
- CHANGELOG の Changed (breaking) に、名前の変更と振る舞いの変化、利用側のテストの替え方を書く。

## Consequences

- **`fill` / `select` / `check` / `uncheck` の振る舞いが変わる**（破壊的変更。リリース前なので受ける）。
  人の操作の合図に結んだ処理が走るようになり、確認のダイアログを出す処理なら `wait=False` と
  dialog handler が要る場面が増える。断る理由も増える（見えない・覆われている・合わない操作・途中の入力など）。
  利用側のテストのうち、`fill` などで前提の値を入れていたところは `set_value` に替えてもらう
  （人の操作を試しているところは `fill` のままでよい）。利用側のテストはこちらでは直さず、
  変更点と替え方を書いたメモで渡す。
- **MCP のツール・クライアントのメソッド・Worker の RPC の名前が変わる**（`qgis_set_widget_value` →
  5 つのツール、`qgis_canvas_key` → `qgis_press_key`）。MCP のツールは 1 つから 5 つに増えるが、
  名前で役目が分かるので、AI が段を取り違えにくくなる。記録の読み手も新しい名前を読む。
- `click()` も、Worker で見える・覆われていないを確かめるようになる。`click()` を持たない部品は
  中心へのマウスで押せるようになる。
- `press_key(target="focus")` は、フォーカスのある部品が無いとキャンバスへ送らず断るようになる。
- MCP から呼んでも、見えない部品・モーダルの裏の部品には人の道で入らなくなる。
- テストが、アプリが人の操作に反応するかを試せるようになる。AI の代理操作でもアプリが反応する。
- 人の道は Qt の中のアクティブな窓を替える。`fill` / `select` などは操作のあとで戻すが、`click` / `press` などは
  戻さない。QGIS が前に出ていないと、Qt の思うアクティブな窓と OS の前面の窓が食い違う（人が QGIS を
  押せば OS の知らせで戻る）。前に出ていれば OS の前面も操作した窓へ移る。
  `scope="active_window"` の指す先は、前にどの窓を `click` / `press` などで操作したかで変わる。
- 人が QGIS を使っている横で AI が操作すると、人の打ちかけの欄が確定する。`click` / `press` などのあとは、
  人の打鍵が AI の操作した部品へ入ることがある。
- コンボの一覧を開く間だけ、アプリ全体の `UI_AnimateCombo` の設定を替えて戻す。
- 部品ごとの道が増えるので、Worker の実装は「確かめ（1 つの関数、操作ごとに条件が違う）」と
  「入れ方（人の道 / setter の道）」に分ける。

## Open Questions

- `QSlider` は今の `set_widget_value` でも扱っていない。人の操作の道は確かめた
  （`setSliderDown` + `setSliderPosition` でドラッグと同じ合図）が、足すのは別の要望が来てから。
- `QgsCheckableComboBox` の人の操作（一覧の中のチェック）は別に設計する。
- 行のチェックの印の位置は、素の delegate で確かめた。QGIS のレイヤツリー（独自の delegate と凡例の分類）で
  当たるかは、実装のときに確かめる（外れても読み直しで `value_not_applied` になる）。
- **ほかの OS と Qt 6**：ここでの確かめは Windows の Qt 5.15 だけ。Linux（xcb / Wayland）・macOS の QGIS で
  同じ道が通るか、Qt 6 で窓をアクティブにする代わりの道（FocusIn / FocusOut を `sendEvent` で送る。
  FocusOut で `editingFinished` が出ることは確かめたが、表のセルのエディタと `QApplication.focusWidget()` の
  つじつまは未確認）は、実装と CI を広げるときに確かめる。
- テストの境で、Qt の中のアクティブな窓を元に戻すか（`click` / `press` などは戻さないので残る）。
  困る例が出てから決める（D8 で結果に残すので、追えるようにはなる）。
- D8 の「戻す」は、同じ過程の中の 2 つの窓・同じ窓の 2 つの欄で確かめた（人の打鍵は窓へ送ってまねた）。
  offscreen の Qt はアプリがアクティブなときと同じく OS の知らせを後から送るので、QGIS が前に出ている
  場面はそこで試している。
  OS からの本物の打鍵と、人が窓を押したときの OS の知らせが混ざる場面は、実装のときに本物の QGIS で確かめる。
- **独自の部品に、利用者が人の道を足せる口**。今の表に無い部品は `unsupported_widget_type` で断るしかない。
  QGIS のプラグインには独自の部品が多い。ADR-0001 §12.3 の `puppeteer_api.py`（qgis_puppeteer を import
  しない規約）に、部品の型ごとの `fill` / `select` / `check` の道を返す入口を足す案がある。本体の部品ごとの道
  （D3 の表）も同じ形で登録すれば、作りも 1 つになる。要る場面が来たら設計する。
- 大きな部品での速さ（何千ものレイヤを持つ `QgsMapLayerComboBox` の `showPopup()`、長い文字の
  `insertPlainText`）は確かめていない。実装のときに測る。
- 人の道は段が多いので、失敗の結果に「どこまで進んで止まったか」（一覧を開いた／今の項目にした／Return した）を
  入れるか。実装のときに決める。
- `qgis_press_key` の既定の送り先が `"canvas"` のままでよいか（`target` を要るにする案）。
  `Canvas.type_text` と `Locator.press_sequentially` が同じ操作に 2 つの名前を持つのを、Canvas 側を
  キャンバスへ送るものだけに絞るか。どちらも改名のコミットで決める。
