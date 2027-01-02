# ADR-0009: 公開前に、部品の探し方・命令の定義・公開する名前を 1 つずつにそろえる

- **Status**: Accepted（実装済み。本物の QGIS の画面での確かめはこれから）
- **Date**: 2027-01-02
- **Deciders**: qgis-puppeteer maintainers
- **Related**:
  - ADR-0001 §3「プロトコル」、§12「ハンドラ拡張機構」 — D7 で決まりを足す
  - ADR-0002 §8「Selector」 — D1 で書き直す
  - ADR-0007 D1・D2（操作の段と、操作の前の確かめ） — 変えない

## まとめ

公開したあとに大きく変えなくて済むように、次の 3 つを先に直す。

1. **部品を探す処理を 1 つにする。** いまは「操作」と「読み取り」で別々に探していて、答えが
   食い違う。残っている不具合 12 件は、ほとんどがここから出ている
2. **命令・失敗コード・待ち方の定義を、それぞれ 1 か所にする。** 機能を 1 つ足すときに
   直す場所が減る
3. **公開する名前を絞り、ほかの道具とぶつからない名前にする。** ここだけは利用者の書いた
   テストに影響する。公開後に変えると迷惑になるので、いま変える

大きいファイルは、その前に分ける。フォルダの全面的な並べ替えはしない。

## Context

2 回の全体レビューで見つかった構造の問題を、いまのコード（`84ea063`）で確かめ直した。

### 部品を探す処理が 2 つある

| | 操作（click・fill など） | 読み取り（値・文字・行数の確かめ、`wait_for_widget`） |
|---|---|---|
| 探す所 | QGIS の中の、その場の部品（`ui_tools._find_widget`） | 画面全体の写しを取り寄せ、外で探す（`selector_match.find_in_snapshot`） |
| 深さ | 制限なし | 8 段まで |
| 窓の指定（`scope`、`root_object_name`） | 効く | 効かない |
| `QDialog` でない窓 | 探せる | 探せない |
| 複数に当たった | 「曖昧」と分かる | 「無い」と同じ |
| `window`、`class_inherits` | 使える | 使えない（例外） |

値の読み方も、`_read_value`・`_populate_widget_value`・`node_value` の 3 つに分かれている。

これが元になっている、直していない不具合は次の 12 件。

| | 起きること |
|---|---|
| H3 | `index` の数え方が違い、読んだ部品と別の部品を押す |
| H7 | 窓から 9 段以上深い部品は、操作できるのに値を読めず、「消えた」とも判定される |
| M16 | ファイルの欄は、入れられるのに値を確かめられない（日付・時刻は直した） |
| A2 | 窓を指定しても、値の読み取りでは無視される |
| B22、B23 | 親や窓の指定が複数に当たると、子が「隠れた」「0 個」になるか、窓の数を返す |
| B24、B33 | `is_visible()` や `wait_for_widget(visible=False)` が、曖昧を「無い」とみなす |
| B25 | 値の無い部品で、「〜でない」の確かめがすぐ通る |
| B26 | `QDialog` でない窓の中を読めない |
| B27 | 長く待つ指定をしても、QGIS が 30 秒塞がると失敗する待ちが残っている（D4 で直す） |
| B29 | 閉じた窓が残っていると、窓の指定がそちらに当たる |

### 1 つのことが何か所にも書いてある

- **命令**：Worker が受け取る 39 個の命令について、引数の名前と既定値が、Worker（`handlers.py`）・MCP
  （`gateways/mcp.py`）・pytest（`automation_client.py`）に別々に書いてある。全部を比べると、引数の名前は
  そろっていた。既定値は、自動で答える設定の `once` が Worker と MCP では `False`、pytest では `True` で、逆だった
- **失敗**：`error` が、コード（`layer_ambiguous`）のときと文（`Layer 'x' not found`）のときがある。
  MCP は形を見て見分けている（`_failure_result`）
- **待ち**：QGIS の答えを待つループが 20 か所（pytest 15、MCP 2、client 3）にある。時間切れの
  直前に見直すか、0 秒を指定したときに 1 度は見るか、残りの時間だけ待つか、がそろっていない
- **Hub の接続の状態**：`hub.py` の 8 つの表に分かれ、つなぐ・断る・切れるの所で、それぞれ消している

### 読みにくいファイル

| ファイル | 行数 | 中身 |
|---|---|---|
| `qgis_tools/ui_tools.py` | 4,240 | 探す・読む・押す・値を入れる・行を選ぶ |
| `pytest_qgis_puppeteer/plugin.py` | 3,852 | 設定・Hub と QGIS の起動・検査・失敗の記録・複数の環境の実行 |
| `gateways/mcp.py` | 2,512 | うち `_register_tools` が 1 つの関数で 1,268 行 |

ほかは悪くない。モジュールどうしの循環は 1 か所（`automation_client` と `locator`）だけで、
Hub・Worker・client の分かれ方も保たれている。

### 公開する名前

- `qgis_puppeteer` は 64 個の名前を公開している。文書で使い方を見せているのは `AutomationClient` だけ
- pytest の `--env` は、利用者の `conftest.py` に同じ名前のオプションがあると、**pytest が起動しなくなる**
  （再現した）。`environments.toml`、`hub_file` なども一般的な名前である

## Decision

### D1. 部品は QGIS の中だけで探す

部品を 1 つ探して、状態と値をまとめて返す命令 `qgis_inspect_widget` を足す。読み取り・待ち・確かめは、
全部これを使う。`find_in_snapshot` はなくす。

```jsonc
{
  "success": true,
  "status": "found",          // found / not_found / ambiguous / elsewhere
  "count": 1,                 // 当たった、見えている部品の数
  "widget": {"class": "QDateEdit", "object_name": "startDate"},
  "visible": true, "enabled": true, "not_covered": true, "editable": true,
  "actionable": true,         // operation を渡したとき、その操作ができるか
  "value": "2027-01-02",      // 値の無い部品には、このキーが無い
  "text": "2027/01/02"        // text・checked・row_count も、ある部品だけ
}
```

- `status` の意味を、全部の条件で同じにする。**「決められない」を「無い」とみなさない。**

  | `status` | 見える・値が合う | 見えない・0 個 | 値が違う |
  |---|---|---|---|
  | `found` | 状態と値で決める | 状態で決める | 値があれば比べる。無ければ満たさない |
  | `not_found` | 満たさない | 満たす | 満たさない |
  | `elsewhere`（別の見えている窓にある） | 満たさない | 満たさない | 満たさない |
  | `ambiguous`（親や窓の指定も含む） | 決められない | 決められない | 決められない |

  「決められない」とき、操作と、その場で答える `is_visible()` などは、すぐ例外にする。待つ確かめ（`expect`、
  `wait_for_*`）は期限まで待ち、それでも決まらなければ例外にする。前の窓が閉じきる前に次の窓が開くと、
  一時的に 2 つ見えるため。
  数を聞くとき（`count`）だけは、目的の部品が複数でもよい。親や窓の指定が曖昧なら例外にする
- **曖昧かどうかは、見えている部品だけで数える。** 見えているものが 1 つなら、隠れた部品がほかにあっても
  それに決める。見えているものが無ければ、隠れた部品がいくつあっても「見えない」を満たす。隠れたものを
  操作しようとして、それが複数なら `ambiguous` にする。親の指定も同じに決める
- `index` は、隠れた部品も含めて数える（いまの操作と同じ）。書いてあれば、上の決まりより優先する
- `elsewhere` は、範囲（`scope` / `root_object_name`）を書いた指定では見ない（いまと同じ）。「この窓の中に無い」を、
  ほかの窓の同じ部品で失敗にしないため
- `is_visible()` と `is_enabled()` は、曖昧なら `SelectorAmbiguousError` にする。`exists()` は「1 つ以上ある」
  なので `True` を返す
- 窓の指定は、見えている窓を優先する。見えている窓に無いときだけ、隠れた窓に当てる（B29）
- 値の読み方は 1 つの関数にする。入れられる部品は、全部読める（M16）
- `qgis_check_actionability` は、同じことをする命令が 2 つにならないよう、なくす
- `qgis_snapshot_ui` は、画面の様子を人や Claude が見るために残す。`QDialog` でない窓も、
  別のキー（`other_windows`）に入れる。今までのキーの中身は変えない。ここから部品を探すことはしない
- 値の確かめ 1 回につき、QGIS への問い合わせが 2 回（状態と、画面全体の写し）から 1 回に減る

### D2. 命令の定義は 1 つの表にする

`commands.py` に、命令の名前・引数・型・既定値・説明・「利用者が打った文字が入る引数か」を書く。

- Worker は、知らない引数と足りない引数を、この表で断る
- MCP のツールのうち、そのまま Worker に渡すだけのものは、表から作る。手で書くのは、画像を返すもの、
  待つもの、記録、QGIS を選ぶものだけにする
- pytest のメソッドは、エディタの補完と型のために手で書いたままにし、**表とずれたら落ちるテスト**を足す
- 既定値は Worker だけが補う。呼ぶ側は、既定値と違う引数だけを送る（同じ意味なのに、その引数を知らない
  古い版や、一緒に使えない引数で断られないように）
- `once` の既定は `True`（1 回答えたら終わり）にそろえる。外し忘れて、関係のない確認の窓に答え続けるのを防ぐ

機能を 1 つ足すときに触るのは、表・Worker の関数・pytest のメソッドの 3 つになる。

### D3. 失敗は、必ずコードと文で返す

```json
{"success": false, "error": "layer_not_found", "message": "No layer is named 'roads'", "details": {}}
```

- `error` はコードだけにする。コードの一覧は `errors.py` に置き、「待てば直る」ものの印もそこに付ける。
  一覧に無いコードを使ったら落ちるテストを足す
- 実行した Python の例外は `error: "python_error"` にし、例外の文は `message` に入れる
- pytest のメソッドは、1 か所で例外にする。メソッドごとの付け忘れがなくなる。`call()` は、今までどおり
  結果をそのまま返す
- 知らない引数と、表で要るのに無い引数は、何もせずに `invalid_argument` で断る
- QGIS の API が上げた想定外の例外は `command_failed` にする（`details.type` に例外の型）
- ほかのプラグインが足した命令（ADR-0001 §12）の結果の形は決めない

### D4. 待ち方は 1 つにする

期限を持つ小さな部品を 1 つ作り、QGIS の答えを待つ 20 か所を全部これに替える。決まりは 3 つ。

1. 0 秒でも、1 度は確かめる
2. 期限が来たら、もう 1 度だけ確かめてから失敗にする
3. QGIS への問い合わせは、残りの時間（少なくとも 5 秒。忙しいだけの QGIS の答えを待つため）だけ待つ。最後まで塞がっていたら、そう書いて失敗にする（B27）

`time.sleep` と `asyncio.sleep` の 2 つの入口を作り、期限の計算は共通にする。

### D5. 公開する名前を絞り、ぶつからない名前にする

**まだ公開していないので、古い名前は残さない。** 変わる名前は CHANGELOG に表で載せる。

| いま | 変えたあと |
|---|---|
| `--env`、`--list-envs`、`--env-strict` | `--qgis-env`、`--qgis-list-envs`、`--qgis-env-strict` |
| `environments.toml` | `qgis_environments.toml` |
| fixture の `automation_client` | `qgis_client` |
| fixture の `hub_file`、`hub_process`、`hub_ready`、`action_recorder` | `qgis_hub_file`、`qgis_hub_process`、`qgis_hub_ready`、`qgis_action_recorder` |
| `wait_for_signal(timeout_ms=…)`、`AutomationClient.call(timeout_ms=…)` | `timeout_s=…`（利用者が書く時間は全部、秒。通信の中の `timeout_ms` は変えない） |
| `Canvas.press`、`Canvas.release`（マウスのボタン） | `Canvas.mouse_down`、`Canvas.mouse_up`（`Locator.press` はキーなので分ける） |

`qgis`・`qgis_process`・`qgis_startup_messages` と、`qgis_` で始まる設定は変えない。`spawn_qgis()` の引数
`automation_client` も変えない（渡すのは fixture とは限らず、クラスの名前とそろっている）。

`import` してよい名前は、次の 2 つの `__all__` だけと文書に書く。ほかのモジュールは中のもので、予告なく変える。

- `qgis_puppeteer`（64 個 → 13 個）：`__version__`、`AutomationClient`、`InstanceInfo`、`ErrorCode`、
  例外の `AutomationClientError`・`AttributionAmbiguousError`・`HubAuthError`・`HubFileError`・
  `NotConnectedError`・`RegisterError`・`RegistrationRejectedError`・`RequestError`・`RequestNotSentError`
  （どれも `AutomationClient` が上げる）。QGIS が呼ぶ `classFactory` は、`__all__` に入れずに残す
- `pytest_qgis_puppeteer`（24 個 → 28 個）：`Canvas`・`ModalBlockedError`・`QgisNotAnsweringError`・`RequestError` を
  足す。利用者が受け取るのに、公開していなかったもの。fixture の `qgis_process` が返す `SessionQgis` も足し、
  QGIS が終わるまで待つメソッド（`wait_for_exit()`）を付ける。D1 で要らなくなる `LiveOnlySelectorError` は外す

### D6. 大きいファイルを分け、依存の向きをテストで守る

関数の呼び出しを調べ、下の分け方で依存が一方向になることを確かめた（逆向きになる補助の関数 3 つは移す）。

```
qgis_tools/ui/          ← ui_tools.py。上のものは下のものだけを使う
  values.py               値を入れる命令の入口（fill / select / check / set_value）
  by_hand.py              人と同じ道で入れる（打つ・一覧から選ぶ）
  set_api.py              API で入れる（set_value）
  reading.py（行を読む）  press.py  window.py
  state.py                操作できる状態か（見える・覆われていない・無効でない）
  snapshot.py   rows.py   find.py
  failures.py             失敗の結果
  describe.py             部品の要約（snapshot の 1 つ分）
  widget.py               1 つの部品の、型・文字・値・秘密かどうか
  convert.py              値の直し方

pytest_qgis_puppeteer/_plugin/   ← plugin.py
  hooks.py（入口） fixtures_hub / fixtures_client / fixtures_qgis
  checks / leftover / verdict / bundle / startup / restart
  env_runs / env_report / options / settings / version_check / state

gateways/               ← mcp.py
  mcp.py（入口） connection.py tools.py（表から作る） tools_special.py waiting.py images.py

masking.py              ← qgis_tools/source_secrets.py（文の中の秘密を探す）
masking_params.py       ← action_log.py の伏せる部分（操作の記録の引数と結果）
```

- 分けたあとは、一番大きいもので 600 行台になる見込み
- 秘密を伏せる処理は Hub・Worker・pytest も使うので、`qgis_tools` の外に出す
- 決まりをテストで守る：Qt も QGIS も使わないモジュールの一覧、依存の向き、循環が無いこと
- **上の階層の `hub_*.py`・`worker*.py`・`client.py` は動かさない。** 名前でまとまっていて、依存も崩れていない。
  中のものと決めた（D5）ので、必要になったら公開後でも動かせる

### D7. 先の機能（通知・途中経過・取り消し）のために、いま決めるのは書き方だけ

調べると、土台はもうあった。メッセージの ID は送る側がぶつからないように作り、知らない種類のメッセージには
`unsupported_message` が返り、使える機能（`features`）は挨拶で伝え合う。コードは足さず、ADR-0001 に次を書く。

- Hub は、知っている項目だけを作り直して送る。**既にあるメッセージに項目を足すときは、`features` に名前を足し、
  Hub と Worker の両方が持つときだけ使う**
- ほかのプラグインの命令は、`params` を 1 つ受け取る関数のまま。途中経過などが要るときは、2 つ目の引数を
  受け取れる関数にだけ渡す。前からある関数は、そのまま動く

### D8. Hub の接続の状態を 1 つにまとめる

接続 1 つにつき 1 つの `_Connection`（ソケット、段階、役割、ネットワークからか、挨拶の結果）を持つ。段階は
「挨拶の前 → 登録済み → 閉じた」と「断った」だけにし、切れたら 1 か所で消す。転送中の要求（`_inflight`）は別のまま残す。

### D9. 秘密は、分かっている所で印を付ける

- パスワードの欄の値は、Worker が出さずに `masked: true` を返す。あとの段は、この印だけを見る
- 利用者が打った文字が入る引数は、D2 の表の印（`Param.typed`）で決める。引数の名前からの推測をやめる
- 表に無い命令（ほかのプラグインが足したもの）の引数は、推測しない。その命令が `masked: true` を返したら、
  `selector` などを除く全部の引数を伏せる。名前が秘密のもの（`password` など）は、いつも伏せる
- エラーの文や接続先のように、自由な文の中の秘密は、今までどおり形で探す。ここは推測のまま残る

### D10. プラグインを外すときの後始末を、1 か所に集める

状態を持つ道具（メッセージの記録、例外の記録、信号の記録、自動の答え、押したままのキー、画面の待ち）に
`release()` を持たせ、`unload` が一覧（`STATEFUL_TOOLS`）の順に呼ぶ。1 つが失敗しても残りは続ける。
状態を持つモジュールが一覧から漏れると、テストが落ちる（`tests/plugin/test_stateful_tools.py`）。

## 進め方

1 段ごとにコミットし、lint と全部のテスト、CI が通ってから次へ進む。途中で止めても、そこまでで使える。

**A. 動きを変えない**

1. 比べるための見張りを足す：MCP のツールの定義、命令の引数、pytest のオプション・設定・fixture の一覧、
   依存の向き。A の間、これが 1 文字も変わらないことを確かめる
2. `masking.py` を外に出す（D6）
3. `ui_tools.py` を分ける
4. `plugin.py` を分ける
5. 命令の表を作り、`mcp.py` を分ける（D2。`once` の既定は、まだ変えない）
6. Hub の接続をまとめる（D8）

**B. 動きが変わる（不具合が直る）**

7. 待ち方を 1 つにする（D4）
8. `qgis_inspect_widget` を足し、読み取りを全部替える（D1）。12 件それぞれに、直す前は落ちるテストを付ける
9. 失敗の形をそろえる（D3）
10. 印で伏せる（D9）、後始末（D10）

**C. 名前が変わる**

11. 名前・単位・`__all__`・`once` の既定（D5、D2）
12. ADR-0001・ADR-0002 と利用者向けの文書を合わせる

確かめる時：3・4・8・11 のあとに QGIS 3.34.6・3.44・4.4 の Qt のテスト、8 のあとと最後に本物の QGIS の画面。

## Consequences

### よくなること

- 「操作はできるのに読めない」「無いと言われたのにある」という食い違いが、起きない作りになる
- 新しい部品に対応するとき、探す所と値を読む所を 1 つずつ直せばよい
- 公開後に中のコードを大きく変えても、利用者の書いたテストは壊れない

### 引き換えになること

- D5 のため、いま使っているテストは名前の書き換えが要る。置き換えの表で機械的に直せる
- D1 で、今まで通っていたテストが落ちることがある。曖昧な指定や、値の無い部品への「〜でない」の確かめなど、
  **本当は確かめられていなかったもの**が見つかる
- プラグインと pytest・Claude 側は、同じ版が要る。いまも版が違えば知らせるので、決まりは変わらない
- テストが中の関数を名前で差し替えている所は、移した先に合わせて直す。確かめている中身は変えない

## まだ確かめていないこと

- `qgis_inspect_widget` の速さ。問い合わせは減るが、QGIS のメインの窓は部品が多いので、8 で測る
- 隠れた窓を後回しにする決まり（B29）が、いま動いているテストの前提を壊さないか
- fixture を別のファイルに分けたとき、利用者が同じ名前で上書きする使い方がそのまま動くか。4 の最初に試す
- 2 回目のレビューの「小さい」指摘は、B のあとに数え直した：103 件（重なりを含む）のうち 19 件が消え、83 件が残る。
  1 件は macOS が無いと分からない。コードを読んだだけで、動かしてはいない

## Alternatives considered

- **写しのほうを直す（深さを無制限にし、窓の指定も効かせる）**：命令を足さずに済む。画面全体を毎回送るので
  重くなり、同じ決まりを 2 か所でそろえ続けることになる
- **MCP のツールも pytest のメソッドも、全部を表から作る**：ずれは起きない。pytest 側で、エディタの補完と
  型検査が効かなくなる
- **上の階層もフォルダに分ける（`hub/`、`worker/`、`client/`）**：見た目は整う。いまの問題はどれも解けず、
  差分だけが大きくなる
- **古い名前も、警告を出して動くまま残す**：公開していないので、残す相手が限られる。`--env` は残すと
  ぶつかる問題が直らない
- **公開してから直す**：早く出せる。D1・D3・D5 は利用者のテストに影響するので、あとになるほど直しにくい
