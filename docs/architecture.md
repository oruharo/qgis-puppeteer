# 仕組みと設計

QGIS Puppeteer の中の仕組みと、そう作った理由を、コードを変える人のために説明する。使い方はほかのページに、
開発環境とテストの動かし方は [CONTRIBUTING.md](../CONTRIBUTING.md) にある。コードの場所は、特に書かなければ
`plugins/qgis_puppeteer/` からの相対パスである。

<a id="hub"></a>
## プロセスと Hub

Hub だけが接続を待ち受け、ほかの部分は全部、Hub へつなぎに行く。次の図の矢印は、接続を始める向きである。
コマンドは、つながったあとで Hub から Worker へ流れる。

```mermaid
flowchart LR
    claude["Claude"] -->|"stdio (MCP)"| gateway["MCP gateway"]
    gateway -->|WebSocket| hub["Hub"]
    pytest["pytest"] -->|WebSocket| hub
    script["Python の<br/>スクリプト"] -->|WebSocket| hub
    workerA["Worker<br/>(QGIS 1 の中)"] -->|WebSocket| hub
    workerB["Worker<br/>(QGIS 2 の中)"] -->|WebSocket| hub
    hub -.->|書く| file[("Hub ファイル")]
```

| 部分 | 動く場所 | コード | 仕事 |
|---|---|---|---|
| Hub | QGIS の Python で動く別のプロセス | `hub.py`（接続）、`hub_state.py`（判断） | 登録を受け、コマンドを届け先の QGIS へ渡す |
| Worker | QGIS の GUI スレッド | `worker.py`（接続）、`worker_state.py`（判断） | コマンドを実行し、結果を返す |
| クライアント | QGIS の外の Python | `client.py`（`AutomationClient`） | コマンドを送る。pytest とスクリプトが使う |
| MCP gateway | QGIS の Python で動く別のプロセス | `gateways/` | MCP のツールの呼び出しを、コマンドに変える |

Hub を QGIS から分け、QGIS の側からつなぐ理由は 3 つある。

- QGIS は待ち受けないので、QGIS を 2 つ以上使ってもポートがぶつからない
- QGIS を再起動しても、クライアントの接続は切れない。新しい QGIS は、同じ Hub に登録する
- クライアントは、QGIS ごとの接続先を知らなくてよい。Hub につなぎ、QGIS を [selector](#labels) で選ぶ

Hub は 1 つのスレッドの Qt のイベントループで動くので、`HubState` にロックは無い。`hub_state.py` と
`worker_state.py` は Qt を使わない。判断の部分を、Qt の無い Python でテストするためである。

### Hub ファイル

Hub ファイル（`hub.json`、コードは `hub_file.py`）には、つなぐために要る情報がある。アドレス、token、版、pid、
起動時刻である。

- Hub は 127.0.0.1 の、OS が選んだポートで待ち受ける。そのあとでファイルを書く。Hub は起動のたびに token を作るので、
  つなぐ側は、つなぐたびにファイルを読む
- 場所は、引数、環境変数 `QPUPPETEER_HUB_FILE`、OS ごとの既定の場所の順に決める（`resolve_hub_file_path`）
- 書くときは、一時ファイルから置き換える。途中まで書いたファイルを読ませないためである。Hub は終わるときにファイルを
  消すが、中の token が自分のものでなければ消さない

「Hub が動いている」とは、ファイルのアドレスで[挨拶](#protocol)に答えることである（`hub_probe.find_live_hub`）。
開いているポートだけでは、別のプログラムと区別できない。pid も見ない。WSL の中からは、Windows のプロセスが見えない
からである。版が合わずに断る Hub も「動いている」とみなす。そうしないと、2 つ目の Hub が同じファイルを上書きする。

### Hub の起動と終了

動いている Hub が無ければ、QGIS のプラグインが起こす（`hub_spawn.ensure_hub`）。プラグインは、Hub ファイルの隣の
ロックファイルを取り、もう一度確かめてから Hub を起こし、挨拶に答えるまでロックを持つ。ほかのプロセスがロックを
持っていれば、その Hub が現れるのを待つ。だから、QGIS を同時に 2 つ起動しても、Hub は 1 つになる。

- **作業フォルダ**は Hub ファイルのフォルダにする。開いたプロジェクトのフォルダにすると、その中のプログラムが
  代わりに動くおそれがある
- **`QPUPPETEER_HUB_FILE` が設定された QGIS は、Hub を起こさずに待つ。** Hub の持ち主が別にいる、という意味である。
  pytest は、この方法で自分の Hub と QGIS を、ふだん使う QGIS から分ける。gateway とクライアントも Hub を起こさない
- **自動の終了**：Worker もクライアントも無い状態が 30 秒続くと、Hub は終わる。切れた QGIS の登録を覚えている間は
  終わらない。再起動した QGIS に、登録を引き継がせるためである。`--listen` の Hub は、自動では終わらない
- **ファイルの見張り**：Hub は 5 秒ごとに、Hub ファイルが自分のものかを見る。消えていれば書き直す。別の動いている Hub の
  ものなら、自分は接続を閉じて終わる（`--listen` の Hub は、1 度だけ取り返す）
- **再接続**：Worker は、切れると 1 秒後につなぎ直す。失敗が続くと、間隔を 30 秒まで延ばす。Hub を起こす処理は GUI
  スレッドで動くので、短い間隔で繰り返すと QGIS が重くなる

ログは Hub ファイルの隣の `hub.log` と、起動の途中の出力を受ける `hub.spawn.log` にある。

<a id="protocol"></a>
## プロトコル

1 つのメッセージは、WebSocket の 1 つのテキストに入れた JSON である。型は `protocol.py`、挨拶の計算は `handshake.py` に
ある。Hub、Worker、クライアントが同じコードを使うので、どちらも Qt と asyncio を使わない。

### 挨拶

つながると、Hub とつなぐ側は、両方が token を知っていることを確かめ合う。token そのものは送らない。

```mermaid
sequenceDiagram
    participant C as Worker かクライアント
    participant H as Hub
    C->>H: 接続する
    H->>C: hello（版の範囲、nonce_h）
    Note over C: Hub ファイルの token を読む
    C->>H: register（版、nonce_c、proof）
    Note over H: 版を比べ、次に proof を確かめる
    H->>C: register_ack（hub_proof）
    Note over C: hub_proof を確かめる
```

```text
proof     = HMAC-SHA256(token, "qgis-puppeteer/client\n" + nonce_h + "\n" + nonce_c)
hub_proof = HMAC-SHA256(token, "qgis-puppeteer/hub\n"    + nonce_c + "\n" + nonce_h)
```

- 両方の乱数（nonce）を入れるので、前の通信を写して送っても通らない。向きごとに文字が違うので、相手の proof を
  送り返しても通らない
- Hub は、proof より先に版を比べる。古い相手に「認証の失敗」ではなく「版が違う」と伝えるためである
- `unauthorized` と `protocol_version_mismatch` の返事には `hub_proof` が無い。ほかの返事は、`hub_proof` が合わなければ
  信用しない。QGIS を閉じさせる返事があり、偽の Hub に使わせないためである
- 登録の前の接続は、10 秒、64 KiB、32 本までである（`hub.py`）。token を知らない相手に、資源を使わせない

### 要求と応答

`request` は、コマンドの名前、`params`、届け先の `instance`、`timeout_ms`（既定 30,000）を持つ。Hub は届け先を決め、
期限と、送り主の役割（`caller_role`）を付けて Worker へ渡す。役割は、登録のときのもので必ず上書きする。送り主が書いた
値は信用しない。

エラーには 2 つの層がある。混ぜないこと。

| 層 | 形 | コードの一覧 |
|---|---|---|
| 届かない、答えが無い | `ok: false` と `error` | `protocol.py` の `ErrorCode`（`instance_timeout`、`instance_lost`、`request_expired` など） |
| 届いたが、コマンドが失敗した | `ok: true` の結果の中の `{"success": false, "error": "<コード>", "message": "...", "details": {}}` | `errors.py` の `ERRORS` |

コマンドの失敗は `errors.failure()` でだけ作る。`ERRORS` で `passes=True` のコードは、待てば直るものである。`Locator` は、
この印を見て待ち直す。コードの意味と直し方は[困ったとき](troubleshooting.md)にある。

結果が 64 MiB を超えると `result_too_large` になる。期限を過ぎてから順番が来た要求と、先に取り消された要求を、Worker は
実行しない。頼んだ側は、もう待っていないからである。

### 版の違い

プロトコルの版は整数で、今は 2 だけを受け付ける（`SUPPORTED_PROTOCOL`）。プラグインの版が違っても、プロトコルの範囲が
重なればつながる。知らない項目は無視し、知らないエラーコードは文字のまま渡す。知らない種類のメッセージには
`unsupported_message` を、壊れたメッセージには `invalid_command` を返す。返事には返事をしない。

**変えるときの決まり**：

- Hub は、知っている項目だけを作り直して転送する。メッセージや項目を足すときは、`register` と `register_ack` の
  `features` に名前を足し、相手の一覧にその名前があるときだけ使う。取り消しの `cancel` がこの例である。Hub を通って
  Worker へ届く項目は、Hub と Worker の両方が持つときだけ使う
- `PROTOCOL_VERSION` は、前の版と話せなくなる変更のときだけ上げる

<a id="security"></a>
## セキュリティ

信頼の境界は、OS のユーザーである。Hub ファイルは、そのユーザーだけが読めるようにする。token を読めるプログラムは、
そのユーザーと同じことができるとみなす。

| 相手 | 守り方 | コード |
|---|---|---|
| 同じ機械の、ほかのユーザーのプログラム | token による挨拶 | `handshake.py` |
| ブラウザで開いたページ | `Origin` があれば、ホスト名が `localhost` か `127.0.0.1` と完全に一致するときだけ通す。前方一致では `localhost.example.com` が通る | `hub_state.py` の `validate_origin` |
| 別の機械 | 既定では 127.0.0.1 だけで待ち受ける | `hub.py` |
| 偽の Hub | `hub_proof` と、別の機械なら証明書の指紋 | `handshake.py`、`client.py` |

### 別の機械からの接続

`--listen` を付けて起こした Hub は、もう 1 つの待ち受けを開く（`hub_remote.py`）。使い方は
[別の機械から使う](multiple-qgis.md#remote)にある。

- TLS だけで、クライアントだけを受け付ける。QGIS は必ず Hub と同じ機械で動くので、Worker は断る
- token と証明書は、127.0.0.1 の側と分けて保存し、使い回す。別の機械に写した Hub ファイルを、Hub の再起動のあとも
  使えるようにするためである。`--rotate` で作り直す
- 証明書は自己署名である。クライアントは、証明書の SHA-256 が Hub ファイルの指紋と一致するかを、挨拶の前に確かめる。
  鍵と証明書は `selfsigned.py` が標準ライブラリだけで作る

### Python の実行

`qgis_execute_python` の許可は、`qgis_tools/permission_manager.py` が判断する。許可済みの一覧（whitelist）、この QGIS だけの
許可、の順に見る。コードの文字が全部同じときだけ、許可したコードとみなす。

- まだ許可の無いコードは実行せず、`requires_confirmation` を返す。**利用者に聞くのはクライアントの仕事である。**
  プラグインは確認の画面を出さず、クライアントが聞いたかどうかも分からない
- whitelist はユーザーのフォルダに置く。開いたプロジェクトのフォルダからは読まない。受け取ったプロジェクトが、自分の
  コードを許可できてしまうからである。読めなければ、空として扱う
- `QPUPPETEER_TRUSTED_MODE=1` の QGIS は、確認なしで実行し、QGIS のログに残す。毎回新しいコードを送るテストのための
  もので、pytest は自分が起こす QGIS にだけ付ける。起動のときに 1 回だけ読む

利用者から見た動きは、[許可](using-claude.md#permissions)と[信頼モード](using-claude.md#trusted-mode)にある。

### 秘密の値

パスワードなどを、結果、記録、報告に出さない。**分かっている場所で印を付け、あとの処理は印を見る。** 推測は
外れることがあるからである。

- 秘密の入力欄（`ui/widget.py` の `is_secret_widget`）の値は、Worker が出さずに `masked: true` を返す
- 利用者の打った文字が入る引数には、[コマンドの表](#command-table)で `typed=True` を付ける。記録では
  `masking_params.py` が、この 2 つの印で伏せるかを決める
- エラーの文や接続先のような自由な文だけは、`masking.py` が形で探して伏せる

<a id="labels"></a>
## QGIS の識別と label

QGIS には 3 つの名前がある。寿命が違うので、分けて持つ。コードは `hub_state.py` と `launcher.py` にある。

| 名前 | 誰が決めるか | 寿命 | 使い道 |
|---|---|---|---|
| `instance_id`（`w-...`） | Hub | 1 回の登録 | 1 つの登録を正確に指す |
| `label` | 人か、自動 | 再起動しても同じにできる | 「開発用の QGIS」のような役割 |
| `launch_token`（`lt-...`） | 起こす側 | 1 回の起動 | 自分が起こした QGIS を見分ける |

pid で QGIS を指すことはできない。OS が同じ番号を使い回すからである。一覧に出すのは、人が見るためである。

selector（届け先を書く文字）は、`launch_token`、`@label`、`label`、`instance_id`、プロジェクトの順に比べる。Hub、gateway、
クライアントは、同じ関数 `select_by_selector` を使う。届け先を書かなければ、つながっている QGIS が 1 つのときだけ、それに
決まる。2 つ以上なら `instance_ambiguous` で断る。勝手に選ぶと、別の QGIS を操作してしまう。

### 登録の状態

Hub は切れた登録を 60 秒覚え、同じ QGIS が戻れば `instance_id` を引き継がせる。

```mermaid
stateDiagram-v2
    [*] --> active: 登録
    active --> unresponsive: 20 秒 pong が無い
    unresponsive --> active: 何か届く
    unresponsive --> disconnected: 300 秒で Hub が切る
    active --> disconnected: 接続が切れる
    disconnected --> active: 同じ QGIS が戻る
    disconnected --> [*]: 60 秒たつか<br/>同じ label の QGIS が登録
    active --> [*]: bye で閉じるか<br/>takeover で外れる
```

`unresponsive` は、切れた状態ではない。Worker の接続は GUI スレッドにあるので、大きいプロジェクトを読み込む間は、
QGIS が動いていても pong が返らない。だから登録を残し、コマンドも届ける。QGIS は、手が空くと処理する。

同じ QGIS かどうかは、`launch_token`、前の `instance_id`、pid と起動時刻の組、の順に見る。前の 2 つは推測できない乱数で
ある。最後の組は、`instance_id` を受け取る前に切れた QGIS のためにある。

### 同じ label の QGIS

つながっている QGIS の中で、label は 1 つだけである。切れた QGIS の label は、次に起動した QGIS が引き継ぐ。「止めて、
同じ label ですぐ起こす」ことが、開発では多いからである。つながっている QGIS と重なったときは、設定で変わる。

| 設定 | 結果 |
|---|---|
| なし | 持ち主の接続が切れるのを 2 秒待つ。切れなければ、新しい QGIS を `label_conflict` で断る |
| `QPUPPETEER_WORKER_TAKEOVER=1` | 持ち主を外し、新しい QGIS が持つ。外した QGIS には理由を送る |
| `QPUPPETEER_WORKER_LABEL_SUFFIX=1` | 新しい QGIS の label に番号を付ける（自動の label は、いつもこの動き） |

既定で断るのは、まちがえて 2 つ起動したことに気付けるようにするためである。2 秒待つのは、強制終了した QGIS の切断が
Hub に届くまでの時間である。pong では決めない。忙しいだけの QGIS から、label を取り上げてしまうからである。つなぎ直した
QGIS は、自分より後に起動した QGIS の label を取り返せない。2 つの QGIS が取り合い続けるのを防ぐためである。

`launch_token` は、起動した側が自分の QGIS を見分けるためにある。環境変数で渡し、同じ token の登録を待つ。待つのを
やめるときは `abandon_launch` を送る。Hub は、その token の登録を以後断る。

**変えるときの決まり**：`hub_state.py` の時間には順序がある。2 秒の待ちは 20 秒の判定より短く、20 秒の判定は 60 秒の
猶予と 300 秒の切断より短いこと。使い方は[複数の QGIS を使う](multiple-qgis.md#choose-qgis)にある。

<a id="widgets"></a>
## 部品の探し方

部品は、QGIS の中の 1 つの関数 `find_widget`（`qgis_tools/ui/find.py`）だけで探す。操作も、読み取りも、待ち合わせも、
これを通る。探し方が 2 つあると、「見えると確かめた部品」と「押した部品」が、別のものになることがある。

- `selector_match.py` は、部品 1 つが selector に合うかを判定する。知らないキーは、探す前に断る
- `qgis_inspect_widget` は、部品を 1 つ探し、状態と値を 1 回で返す。`Locator`、`expect`、`qgis_wait_for` は、これを
  繰り返し呼ぶ
- `qgis_snapshot_ui` は、人や Claude が画面の様子を見るためのものである。その結果から部品を探すコードは書かない

`qgis_inspect_widget` の `status` によって、「見える」「見えない」は次のように決まる。

| `status` | 意味 | 「見える」 | 「見えない」 |
|---|---|---|---|
| `found` | 1 つに決まった | 状態で決める | 状態で決める |
| `not_found` | どこにも無い | 満たさない | 満たす |
| `elsewhere` | 探した範囲の外の、見えている窓にある | 満たさない | 満たさない |
| `ambiguous` | 2 つ以上当たった | 決められない | 決められない |

**決められないことを、「無い」とみなしてはいけない。** `waiting.read` は、決められないとき `UNKNOWN` を返す。確かめる処理
（`expect`、`qgis_wait_for`）は期限まで待ち、それでも決まらなければ例外にする。閉じかけの窓と開いたばかりの窓が、
短い間だけ両方見えることがある。操作（`click()` など）は待たず、すぐに断る。別の部品を押さないためである。
曖昧かどうかは、見えている部品だけで数える。

待つ処理は `deadline.py` の `Deadline` を使う。0 秒でも 1 回は確かめ、期限が来たらもう 1 回だけ確かめる。1 回の
問い合わせは、残りの時間だけ待つ。ただし 5 秒より短くはしない。忙しいだけの QGIS の答えを捨てないためである。

**変えるときの決まり**：selector のキーを足すときは、`selector_match.py` の一覧と、値を作る `ui/describe.py` の両方を変える。
`ui/` の外から使ってよいのは、`ui/__init__.py` に並べた名前だけである。書き方は[部品を指定する](widgets.md#selector)に
ある。

<a id="user-input"></a>
## 値の入れ方

操作には 3 つの種類がある。アプリの反応が違うので、コマンドの名前も分ける。

| 種類 | コマンド | アプリの反応 |
|---|---|---|
| 人の操作 | `qgis_fill`、`qgis_select`、`qgis_check`、`qgis_uncheck`、左クリック | 人が操作したときと同じ signal が出る |
| 生の入力 | `qgis_press_key`、`qgis_canvas_mouse`、右クリック、表のセルのクリック | Qt の入力のイベントを、そのまま受け取る |
| 前提作り | `qgis_set_value` | Qt の setter で値が入る。`textEdited` や `activated` は出ない |

setter で入れた値は画面に出るが、アプリの処理は動かないことがある。それを「操作できた」と返すと、テストの結果が
まちがう。そこで、次の決まりを守る。

- **人の操作から setter へ、黙って切り替えない。** 人の道が無い部品は `no_user_path`、途中で失敗したら
  `user_path_failed` で断る（`ui/by_hand.py`）
- **人にできない操作は、Worker が断る。** 操作ごとの条件は `ui/state.py` の `REQUIREMENTS` にある。`Locator` も同じ表で
  待つので、待ち終わったあとに別の理由で断られることが少ない
- **入れたあとで読み直す。** 頼んだ値と違えば `value_not_applied` にする。Qt は、範囲の外の数や長い文字を、エラーにせずに
  変えるからである
- `qgis_fill` は、打ってから欄を離れる。欄を離れたときに動く処理が多いからである。Return は使わない。ダイアログの
  既定のボタンを押してしまう
- `qgis_set_value` は、見えるかどうかを確かめない。開いていないタブの欄に、前提の値を入れるためである

Qt は、アクティブでない窓の中では、フォーカスの移動を部品に知らせない。テスト中の QGIS は、ほかの窓の後ろにあることが
多い。そこで操作の前に、窓を Qt の中でアクティブにする（`ui/window.py` の `activate_window`）。`fill`、`select`、`check`、
`uncheck` のあとは、前の窓と部品にフォーカスを戻す。QGIS を使っている人の入力の行き先を変えないためである。クリックと
キーと `fill(commit=False)` のあとは戻さない。次のキーを、その部品で受け取るためである。

利用者から見た違いは[操作する](widgets.md#actions)と[操作できる条件](widgets.md#actionable)にある。

<a id="modal-dialogs"></a>
## モーダルダイアログ

コマンドは、QGIS の GUI スレッドで動く。`exec()` のダイアログを開いたコマンドは、ダイアログが閉じるまで返らない。
だから、ダイアログを閉じるコマンドは、待っているコマンドを追い越す必要がある。Worker（`worker.py`）は次のように動く。

- 届いた要求は並べておき、届いているメッセージを読み終えてから、届いた順に動かす。すぐ後ろにある取り消しを、先に
  読むためである
- コマンドの中でイベントループが回っている間（ダイアログが開いている間）も、次の要求を動かす
- 前から並んでいた要求は、Hub に ping を送り、pong が届いたら動かす。pong は、ソケットを読むループの中でだけ届く。
  タイマーで動かすと、描き終わりを待つ処理などにも割り込んでしまう

次の 2 つの仕組みが、この動きを使う。

- **`wait=False`**（`qgis_tools/queued.py`）：操作をイベントループに積み、すぐ返す。積んだ操作は、動くときにもう一度
  条件を確かめる。結果は返せないので、失敗は捕まらなかった例外と同じ場所に記録する
- **自動の答え**（`qgis_tools/dialog_handler_tools.py`、`dialog_handlers.py`）：250 ms ごとに、開いているモーダルを見る。
  登録した条件に合えば、答えを積む。1 つのダイアログには 1 回だけ答える。答えたかは、ダイアログに付けたキーで
  見分ける。Python の `id()` は、同じダイアログでも変わることがある

**変えるときの決まり**：コマンドの途中でイベントを処理すると、ほかのコマンドが割り込む。割り込ませたくなければ
`queued.held()` で囲む。待ったあとは、部品がまだあるかを確かめてから使う。使い方は
[確認の窓に答える](dialogs-and-map.md#dialog-handler)と[すぐ返す操作](dialogs-and-map.md#wait-false)にある。

<a id="command-table"></a>
## コマンドの表

`commands.py` の `COMMANDS` が、コマンドの定義の元である。名前、引数、型、既定値、説明、種類を、ここに 1 回だけ書く。

| 使う側 | 表の使い方 | ずれを防ぐ方法 |
|---|---|---|
| Worker（`qgis_plugin/handlers.py`） | 表に無い引数と、足りない引数を `invalid_argument` で断る | `tests/plugin/test_handlers.py` |
| MCP のツール（`gateways/tools.py`） | 表から作る。説明は Claude がそのまま読む | 表から作る |
| pytest のメソッド（`automation_client.py`） | 手で書く。エディタの補完と型のため | `tests/pytest_plugin/test_methods_match_commands.py` |
| 伏せる処理（`masking_params.py`） | `typed=True` の引数を伏せる | 表を読む |

既定値は Worker が補う。呼ぶ側は、既定値と違う引数だけを送る。その引数を知らない版の Worker に、断られないためである。
画像を返す、待つ、記録する、QGIS を選ぶツールは、表からは作らず `gateways/` に手で書く。

**コマンドを足す手順**：

1. `commands.py` の表に足す。利用者の打った文字が入る引数には `typed=True` を付ける。`title` を書かなければ、MCP の
   ツールにならない
2. `qgis_tools/` に関数を書き、`qgis_plugin/handlers.py` で名前に結び付ける。新しいエラーコードは `errors.py` に足す
3. `automation_client.py` にメソッドを書き、[リファレンス](reference.md#commands)に足す

状態を持つモジュール（イベントの購読、タイマー、押したままのキーなど）には `release()` を書き、`qgis_plugin/plugin.py` の
`STATEFUL_TOOLS` に足す。プラグインを外すときに、この順に呼ばれる。プラグインを読み込み直したとき、前の購読が残らない
ようにするためである。足し忘れは `tests/plugin/test_stateful_tools.py` が見つける。

<a id="custom-handlers"></a>
## ほかのプラグインのコマンド

ほかの QGIS プラグインは、自分のコマンドを足せる。書き方は[コマンドを足す](reference.md#custom-handlers)にある。
QGIS Puppeteer が、有効なプラグインの `puppeteer_api` モジュールを探し、`build_handlers(iface)` を呼ぶ
（`qgis_plugin/plugin_helpers.py` の `discover_extensions`）。相手から登録させないのは、次のためである。

- 相手のプラグインは `qgis_puppeteer` を import しない。QGIS Puppeteer の入っていない QGIS でも、そのまま動く
- プラグインを読み込む順番に左右されない。探すのは、ほかのプラグインの準備が済んだあとと、QGIS の起動が終わった
  ときの 2 回である

1 つのプラグインで失敗しても、ログに残して次へ進む。同じ名前の 2 つ目は断る。名前で、登録と呼び出しの範囲が決まる
（`worker_state.py`）。

| 名前 | 登録できる所 | 呼べる人 |
|---|---|---|
| `qgis_*` | QGIS Puppeteer だけ | 全員 |
| `test.*` | `QPUPPETEER_ALLOW_TEST_HANDLERS=1` の QGIS だけ | pytest とスクリプトだけ |
| そのほか（`my_plugin.*` など） | どのプラグインでも | 全員 |

`test.*` は、データを消すような、テスト専用のコマンドのためにある。Worker は、Hub の付けた `caller_role` を見て、gateway からの
呼び出しを `handler_not_visible` で断る。登録の条件だけでは、Claude がテスト用の Hub につながったときに守れない。

足したコマンドは MCP のツールにならない。`AutomationClient.call` で呼ぶ。結果の形は決めていない。どの引数が秘密かは
分からないので、結果に `masked: true` があれば、記録では `selector` などを除く引数を全部伏せる。

<a id="gateway"></a>
## MCP gateway

MCP gateway は、Claude が起こす MCP のサーバーである。標準入出力で Claude と話し、WebSocket で Hub と話す。

**QGIS 付属の Python と標準ライブラリだけで動く。** 利用者に、プラグインのほかに何も入れてもらわないためである。
QGIS の Python に `mcp` と `websockets` があるとは限らず、機械ごとに違うバイナリのパッケージは、プラグインに入れられない。
そこで、使う分だけを自分で持つ。公式の 2 つは、話が通じるかを確かめるテストでだけ使う。

- `gateways/_mcp_server.py`：MCP のサーバー。stdio とツールだけを扱う。知らない引数は断る
- `_websocket.py`：WebSocket のクライアント。pytest とスクリプトも使う。gateway だけで起きる不具合を作らないためである。
  Hub と Worker は、Qt の WebSocket を使う

**Claude の設定には、起動ファイルのパスを書く**（[起動ファイル](getting-started.md#mcp-launcher)）。プラグインのフォルダは、
QGIS のプロファイルで変わる。Claude の設定を書き直さずに済むよう、ユーザーごとに 1 つの決まった場所に置く。起動ファイルは、
利用者の `PYTHONPATH` などを読まずに `_mcp_bootstrap.py` を動かす。プラグイン（`qgis_plugin/mcp_launcher.py`）が
書き換えるのは、次のときである。

- ファイルが無い、壊れている、または指している先がもう無いとき
- 自分の版のほうが新しく、**Hub に登録できた**とき。登録を待つのは、動いている Hub と話せない版に切り替えないためである

`QPUPPETEER_HUB_FILE` が設定された QGIS は、起動ファイルに触らない。テスト用の QGIS が、ふだんの Claude のつなぎ先を
変えないためである。Claude の設定ファイルは、どの QGIS も書き換えない。

**呼び出し**の決まりは次のとおり。

- Hub には、最初のツールの呼び出しでつなぐ。Claude を先に起動し、QGIS をあとから起動してもよい
- 送る前に切れていたと分かったとき（`RequestNotSentError`）だけ、送り直す。送ったあとに切れたら、送り直さない。
  クリックが 2 回になるおそれがある
- `qgis_use_instance` は、`launch_token`、人の付けた label、`instance_id` の順で、使える名前を覚える。呼び出しのたびに
  解決し直すので、同じ label で再起動した QGIS に、そのまま届く。自動の label は変わることがあるので、覚えない

ツールの一覧は [MCP のツール](using-claude.md#mcp-tools)、操作の記録は[記録](using-claude.md#mcp-recording)にある。

<a id="pytest-side"></a>
## pytest の側

`for_python/pytest_qgis_puppeteer/` は、QGIS の外の Python で動く pytest プラグインである。fixture は次の順に準備する。

| fixture | すること |
|---|---|
| `qgis_hub_file`、`qgis_hub_process` | session の一時フォルダに Hub ファイルを置き、pytest 専用の Hub を起こす |
| `qgis_client` | Hub につなぐ。この接続がある間、Hub は自動で終わらない |
| `qgis_process` | QGIS を 1 つ起こす。中身は `spawn_qgis()` |
| `qgis_hub_ready` | QGIS がコマンドに答えるまで待つ。プラグインの版も比べる |
| `qgis` | テストごとに届け先の QGIS を決め、クライアントを渡す |

起動に時間がかかるので、QGIS は session に 1 回だけ起こす。[`fresh_qgis`](pytest.md#fresh-qgis) と
[`spawn_qgis()`](pytest.md#spawn-qgis) の QGIS も、同じ Hub に登録する。

**プロセスの片付け**（`spawn.py`）：起こした QGIS を、どんな終わり方でも残さないようにする。

- QGIS は `launch_token` で見分ける。起動のコマンドがランチャーなら、そのプロセスは QGIS ではなく、すぐ終わることもある
- 止めるときは、まず QGIS の中から閉じるように頼む。時間内に終わらなければ、その QGIS の pid だけを強制終了する
- 登録しなかった QGIS は、Windows では環境変数の token で探して止める。ほかの OS では、プロセスグループごと止める。
  人が開いた QGIS は止めない
- pytest が強制終了されたときのために、Windows では Job Object に入れる（`_process_guard.py`）。ほかの OS では、強制終了
  された pytest の QGIS は残る

**テストの前後の確かめ**（`_plugin/hooks.py`）：Qt の slot の中の例外は、pytest には伝わらない。確かめなければ、壊れた処理の
あるテストが通ってしまう。

1. 本体の前に、捕まらなかった例外とメッセージの記録を空にし、始めの状態を読む
2. 本体のあとに、例外、メッセージ、QGIS が落ちていないかを調べる。見つかれば、通ったテストも失敗にする
3. 失敗したら、fixture の片付けより先に診断の資料を保存する。失敗したときの画面を残すためである
4. fixture の片付けのあとに、残った状態を始めの状態と比べる。「正しい状態」は、アプリによって違うので決めない

どの QGIS に聞くかは `_routing.py` が決める。答えない QGIS は短い時間で諦め、確かめられなかったことを報告する。
使い方は[見えない失敗](hidden-failures.md)、[診断の資料](pytest.md#diagnostics)、
[失敗のあとの再起動](pytest.md#restart-after-failure)にある。

<a id="environments"></a>
### 環境

環境は、QGIS の起こし方に名前を付けたもので、`qgis_environments.toml` に書く（[環境](pytest.md#environments)）。

**印（`qgis_env`）のあるテストは、印に書いた環境でだけ動く。** 全部のテストを全部の環境で動かす方式にはしない。
たとえばログインのテストは、ログインのある環境でだけ意味がある。印の無いテストは、`strategy = "named"` なら選んだ
どの環境でも動き、`"fail"` なら始める前にエラーになる。

環境を 2 つ以上選ぶと、親の pytest が、環境ごとに子の `pytest.main()` を順に動かす（`_plugin/env_runs.py`）。session が
分かれるので、fixture の状態が混ざらない。子は `pytest_sessionfinish` で起こす。`pytest_configure` で起こして終わると、
親の側の coverage などの後片付けが動かないからである。

| 子の終了コード | 親の終了コード |
|---|---|
| 全部 0 / どれかが 1 | 0 / 1 |
| 一部が 5（テストが無い） | 無視する。`--qgis-env-strict` なら 1 |
| 全部 5 | 5。テストが 1 つも動かなかったのに、成功に見えるのを防ぐ |
| 0、1、5 のほか | その値。残りの環境は動かさない |

設定は、コマンドライン、環境変数、`qgis_environments.toml`、ini の順に強い。その場の指定が、ファイルの設定に勝つ。

<a id="layout"></a>
## フォルダの構成

プラグインのフォルダが、そのまま Python のパッケージ `qgis_puppeteer` である。製品のコードはここにしか無い。利用者が
入れるものを 1 つにし、QGIS の側と pytest の側を、いつも同じ版にするためである。次の図の矢印は、import の向きを示す。

```mermaid
flowchart TD
    subgraph inqgis["QGIS の中"]
        plugin["qgis_plugin/"] --> worker["worker.py"]
        plugin --> tools["qgis_tools/"]
    end
    subgraph own["別のプロセス（QGIS の Python）"]
        hubboot["_hub_bootstrap.py"] --> hub["hub.py"]
        mcpboot["_mcp_bootstrap.py"] --> gw["gateways/"]
    end
    subgraph outside["QGIS の外の Python"]
        fp["for_python/"]
    end
    gw --> client["client.py"]
    fp --> client
    worker --> core["共通：protocol、<br/>commands、errors、<br/>hub_file など"]
    tools --> core
    hub --> core
    client --> core
```

Qt か QGIS を使うのは、`_qt.py`、`hub.py`、`worker.py`、`qgis_plugin/`、`qgis_tools/` だけである。Hub、gateway、pytest は
`qgis_tools/` を使わない。この向きは `tests/core/test_layers.py` が確かめる。公開する名前は、`qgis_puppeteer` と
`pytest_qgis_puppeteer` の `__all__` だけである。ほかの名前は、予告なく変えてよい。

`for_python/` は、QGIS の外の Python に見せるフォルダである。`qgis_puppeteer_setup.py` が、利用者の環境に、ここを指す
`.pth` ファイルを 1 つ書く（[Python をつなぐ](getting-started.md#connect-python)）。コードは写さないので、プラグインを
更新すれば、pytest の側も同じ版になる。

- `for_python/qgis_puppeteer.py` は、`import qgis_puppeteer` で上のフォルダを読み込ませる。プラグインの置き場そのものは
  `sys.path` に足さない。隣のプラグインのフォルダが、同じ名前のパッケージを隠すことがある
- `pytest_qgis_puppeteer-0.1.0.dist-info/` は、pytest がプラグインを見つけるための情報である。版の番号は、`_version.py`、
  `metadata.txt`、このフォルダでそろえる。違えばテストが失敗する

<a id="constraints"></a>
## 制約

| 制約 | 理由 | 確かめ方 |
|---|---|---|
| `for_python/` のほかは Python 3.9 で動く | QGIS 3.34 以降の macOS 版に、Python 3.9 のものがある | `tests/core/test_python39.py`、CI の Python 3.9 のテスト |
| `for_python/` は Python 3.10 以上、pytest 8.4 以上 | QGIS の外の、利用者の Python で動く | `qgis_puppeteer_setup.py` が断る |
| Qt 5 と Qt 6 の両方で動く | QGIS 3 と QGIS 4 で、同じ zip を使えるようにする | CI の Qt 6 のテスト |
| 標準ライブラリと、QGIS の Qt だけを使う | 利用者に、ほかのものを入れてもらわない | `tests/core/test_package_as_plugin.py` |
| plugins.qgis.org の検査を通る | 指摘が 1 つでもあると、その版は止められる | `scripts/scan_plugin.py`、`scripts/build_plugin.py` |

- **Python 3.9**：`match` と `zip(strict=)` は使えない。実行時に評価される型の注釈（`commands.py` と `gateways/`）では、
  `X | Y` の代わりに `Optional` と `Union` を書く
- **Qt 5 と 6**：Qt の名前は `_qt.py` か `qgis.PyQt` から import する。enum は長い形（`Qt.Key.Key_Return`）で書く。短い形は
  PyQt6 に無い。`QApplication.setActiveWindow` は Qt 6.5 で非推奨なので、`ui/window.py` の中でだけ呼ぶ
- **サイトの検査**：Bandit と detect-secrets が調べる。まずコードを直す。意図した使い方のときだけ、行に `# nosec <規則>` と
  理由を書く。zip の大きさ、必要なファイル、`metadata.txt` の項目は、`scripts/build_plugin.py` が確かめる

テストの多くは、Qt も QGIS も使わない。Hub、Worker、部品の操作を変えたら、QGIS の Python でもテストを動かす。手順は
[CONTRIBUTING.md](../CONTRIBUTING.md) にある。
