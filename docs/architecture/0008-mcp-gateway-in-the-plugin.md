# ADR-0008: MCP gateway を QGIS プラグインだけで動かす

- **Status**: Accepted（実装済み。Claude Desktop・macOS・Linux では未確認。「まだ確かめていないこと」）
- **Date**: 2027-01-01
- **Deciders**: qgis-puppeteer maintainers
- **Related**:
  - ADR-0001 §1「コンポーネント」（`McpGateway` と `AutomationClient` の実行環境と WebSocket ライブラリ） — **本 ADR で書き直す**
  - ADR-0001 §12.4「Gateway 側：ドメイン API の露出方法」（分離 MCP サーバー。変えない）
  - ADR-0006 D2「Hub ファイル」、D3「挨拶」、D5「ネットワークから受け付ける」（通信の中身。変えない）

## Context

### 入れるものが 2 つある

Claude から QGIS を操作するには、いま次の 2 つが要る。

1. QGIS のプラグイン（Hub と Worker）
2. QGIS の外の Python に `pip install "qgis-puppeteer[mcp]"`（MCP gateway）

2 は、Python を自分で用意したことのない QGIS の利用者には難しい。2 つの版をそろえる手間もある。
プラグインには gateway のコードがすでに入っている（`plugins/qgis_puppeteer/` はライブラリの
写し）。動かないのは、gateway が使う次の外部パッケージが QGIS の Python に無いからである。

| パッケージ | 使う所 | QGIS 3.34 | 3.44 | 4.4 |
|---|---|---|---|---|
| `mcp`（MCP SDK） | gateway | 無い | 無い | 無い |
| `pydantic` | gateway（`Field`） | 無い | ある | ある |
| `websockets` | `client.py`、gateway | 無い | 無い | 無い |

（Windows の公式インストーラの QGIS で確かめた。）

### 外部パッケージはプラグインに同梱できない

- `mcp` と `pydantic` は、OS と Python の版ごとに違うバイナリに依存する。
- `websockets` は Python だけでも動くが、QGIS プラグインリポジトリと同じ検査にかけると
  118 件の指摘が出る。要るモジュールだけに絞っても 59 件残る。

### プラグインの場所は固定ではない

プラグインは QGIS のプロファイルの中に入る。QGIS の版やプロファイルを複数使うと、gateway の
ファイルも Python も複数できる。Claude の設定にそのどれかのパスを直接書くと、その QGIS や
プロファイルを消したときに動かなくなる。

### 試作で分かったこと

- SDK の代わりになる約 180 行の部品を置くと、gateway のコードを変えずに QGIS の Python で動いた。
  41 個のツールの一覧（名前・説明・引数の schema・annotations）は SDK が出すものと完全に一致した。
- 約 100 行の WebSocket クライアントを `websockets` の代わりにして、既存のテストがすべて通った。
  本物の Hub との通信（TLS を含む）も、QGIS 3.34 と 4.4 で通った。
- この 2 つを入れた形は、プラグインの検査に通った。
- 3 つの版の QGIS を同時に起こし、公式の SDK のクライアントと Claude Code からつながった。

## Decision

### D1. gateway は標準ライブラリだけで動かす

`mcp` と `pydantic` への依存をやめ、MCP のサーバー側を自分で持つ
（`qgis_puppeteer/gateways/` の下の 1 モジュール）。SDK 版と自前版の 2 つは持たない。
`[mcp]` extra は無くす。

持つ範囲は、gateway が使う分だけにする。

- stdio（1 行 1 メッセージの JSON-RPC）
- `initialize`、`ping`、`tools/list`、`tools/call`、取り消しの通知
- 文字と画像の結果、ツールの annotations
- 関数の型注釈と `Field` の説明から、引数の schema を作る。呼ばれたら schema に照らして確かめる。
  知らない引数は断る（schema も `additionalProperties: false`）。SDK は黙って捨てるが、それでは
  頼まれたのと違う動きをしたのに「成功」と返してしまう

resources・prompts・sampling・HTTP は持たない。

**対応する MCP の版は、`initialize` で始まる版（2024-11-05〜2025-11-25）とする。** `initialize` を
使わない 2026-07-28 版には応じない。試したクライアント（公式の SDK と Claude Code）は、古い方式に
切り替えてつながった。

### D2. Hub につなぐ WebSocket クライアントを自分で持つ

`websockets` の代わりに、標準ライブラリの `asyncio` と `ssl` で書いたクライアントを使う。

- **自前にするのは、Hub につなぐクライアントだけ。** Hub と Worker は、これまでどおり Qt の
  WebSocket（QtWebSockets）を使う。
- 標準ライブラリだけの WebSocket クライアントは、すでに 1 つある。Hub が生きているかを確かめる
  `hub_probe.py` が、挨拶だけをする小さな同期のものを持っている。鍵の計算やフレームの
  組み立ては共通にする。
- 相手はいつも自分たちの Hub なので、要る分だけにする：文字のメッセージ、分割、ping / pong、
  close、TLS。圧縮・拡張・proxy は持たない。
- サーバーからの違反（マスク付きのフレーム、予約ビット、知らない opcode、不正な UTF-8）は
  接続を閉じる。1 メッセージの上限は 64 MiB とし、読む前に長さで断る。
- 20 秒ごとに ping を送り、何も届かなくなった接続を切る（別の機械の Hub が黙って消えた
  ときのため）。
- 挨拶（相互認証と版）と証明書の指紋の確かめは、いまのコードのまま使う（ADR-0006）。

### D3. E2E テストの接続も、同じクライアントにそろえる

`AutomationClient` は gateway と pytest プラグインの両方が使う。**どちらも D2 のクライアントに
そろえ、`websockets` への依存を無くす。**

- 実装が 1 つなら、pytest で毎日使う経路がそのまま gateway の経路の試験になる。環境によって
  別の実装が動くと、片方でだけ起きる不具合が生まれる。
- 引き換えに、自前のクライアントに不具合があれば E2E テストにも影響する。D6 で備える。

### D4. プロファイルの外に、固定の起動ファイルを 1 つ置く

プラグインは起動時に、ユーザーごとの決まった場所へ起動ファイルを書く。Claude の設定には、
いつもこのパスを書く。

| OS | 場所 |
|---|---|
| Windows | `%LOCALAPPDATA%\qgis_puppeteer\mcp.cmd` |
| macOS | `~/Library/Application Support/qgis_puppeteer/mcp` |
| Linux | `$XDG_DATA_HOME/qgis_puppeteer/mcp`（無ければ `~/.local/share/`） |

POSIX の Hub ファイルの場所（`$XDG_RUNTIME_DIR`）は、ログアウトで消えるので使わない。

起動ファイルは、QGIS 付属の Python で、プラグインの中の gateway（`_mcp_bootstrap.py`）を
起こす。起動ファイルの中に注釈として、いま指している Python・gateway・版を書く（別の
ファイルにすると、QGIS が同時に 2 つ起きたときに食い違いうる）。**書き換えるのは次の
ときだけ**とする。

- ファイルが無い、または壊れている
- 指している Python か gateway がもう無い
- 自分の版のほうが新しく、Hub に登録できた
- 指している gateway は自分だが、Python か版が変わった

「新しい」だけで書き換えないのは、プロトコルの合わない Hub が先にいると、新しい QGIS は
断られるからである。その QGIS へ向けると、次に始めた Claude のセッションは、先に動いている
QGIS にもつながらない。ほかの 3 つは、Hub の返事を待たずに起動時に行う（初めて使うときや、
Hub を起こせなかったときにも、起動ファイルはある）。

書き換えは、一時ファイルから置き換えて行う。

gateway の Python には、利用者の環境変数・ユーザーの site-packages・プラグインのフォルダの
モジュールを読ませない。Windows では `-I` を付ける。**macOS と Linux では `-I` を使わない。**
macOS の QGIS の `python3` は、`PYTHONHOME` を入れて本体を起こす包みで、`-I` はそれを無視する
ので、標準ライブラリが見つからなくなる。代わりに、起動ファイルが利用者の `PYTHONHOME` や
`PYTHONPATH` を消してから `-s` で起こし、`_mcp_bootstrap.py` が自分のフォルダを `sys.path` から
外す（macOS では未確認）。

**`QPUPPETEER_HUB_FILE` が指定されている QGIS は、起動ファイルに触らない。** pytest が起こした
QGIS や開発中のプラグインが、ふだん使う Claude の接続先を変えないためである。

gateway の版と Hub の版が違っていても、これまでどおり挨拶で確かめる（ADR-0006 D3）。

### D5. Claude の設定は、プラグインのメニューからコピーできるようにする

JSON の設定では `%LOCALAPPDATA%` は展開されないので、利用者は実際のパスを書く必要がある。
プラグインのメニューに「Claude Desktop の設定をコピー」と「Claude Code の登録コマンドをコピー」を
置く。**Claude の設定ファイルをプラグインが書き換えることはしない。**

### D6. 自前の通信部品を、本家のライブラリに照らして試す

`mcp` と `websockets` は、**開発時のテストにだけ**使う。CI で次を確かめる。

- ツールの一覧が、SDK で作ったものと一致する（違いは、知らない引数を断る
  `additionalProperties: false` だけ）
- SDK の公式クライアントから、自前のサーバーにつないで呼べる（画像の結果・取り消し・並行呼び出し・
  終了の間際の応答を含む）
- 自前の WebSocket クライアントが、`websockets` のサーバーとも本物の Hub とも話せる
- 壊れたフレーム・大きすぎるメッセージ・途中の切断で、止まらずにエラーになる

`mcp` の新しい版が出たら、開発時の依存の更新でテストが食い違いを知らせる。

### D7. 利用者が入れるものは、QGIS プラグイン 1 つにする

| 使い方 | 入れるもの |
|---|---|
| Claude から、同じ機械の QGIS を操作する | QGIS プラグインだけ |
| pytest で E2E テストを書く、自分のスクリプトから操作する | QGIS プラグインと、pytest。その環境をプラグインに 1 度つなぐ |
| QGIS の無い機械や WSL の中から操作する | プラグインのフォルダの写し（WSL なら `/mnt/c` のものをそのまま） |

`qgis-puppeteer` と `pytest-qgis-puppeteer` は **PyPI に公開しない**。

配るものが 1 つになったので、リポジトリでも、コードはプラグインのフォルダ
`plugins/qgis_puppeteer/` だけに置く。pip のパッケージの元だった `packages/` と、そこから写しを
作る仕組みは無くす。ライセンスも、全体を GPL-3.0-or-later にそろえる。開発環境（`uv sync`）は、
利用者と同じく `for_python/` を見て動く。

pytest は QGIS の外の Python で動く。そこで、プラグインに `for_python/` を置き、利用者の環境には
それを見せるだけにする。

- `for_python/pytest_qgis_puppeteer/`：pytest 用の部品
- `for_python/qgis_puppeteer.py`：`import qgis_puppeteer` を、プラグインのフォルダのものにする。
  プラグインの置き場そのものを `sys.path` に足すと、隣のプラグインのフォルダ名がほかの
  パッケージを隠しうるので、足さない
- `for_python/*.dist-info/`：pytest がプラグインとして自動で見つけるための名札
- `for_python/qgis_puppeteer_setup.py`：利用者の環境の Python で 1 度実行すると、`for_python/` を
  指す `.pth` を書く。プラグインのメニューから、このコマンドをコピーできる

利用者の環境にコードをコピーしないので、プラグインを更新すれば pytest 側も同じ版になる。

## Consequences

### Positive

- Claude から使うのに入れるものが、プラグイン 1 つになる。Python・pip・uv の知識が要らない。
- プラグインを更新すれば gateway も更新される。版がずれにくい。
- QGIS の版やプロファイルを足しても消しても、Claude の設定を書き直さなくてよい。
- pytest とスクリプトから使うのにも、このプロジェクトのものはプラグインだけで済む。QGIS の中と
  外の版がずれにくい。公開と版上げの作業が 1 か所になる。
- 依存が無いので、利用者のテスト環境のほかのパッケージとぶつからない。

### Negative / トレードオフ

- **MCP と WebSocket の通信のコードを自分で持つ。** 本家のライブラリが見つけて直してきた不具合を、
  自分で踏む可能性がある。MCP の仕様が変われば、自分で追う。
- クライアントが `initialize` で始まる方式をやめると、つながらなくなる。その前に新しい版への
  対応を書く必要がある。
- ドメインの拡張のために自分の MCP サーバーを書く人（ADR-0001 §12.4 パターン A）は、これまで
  `[mcp]` extra で入っていた SDK を自分で入れる。
- テストの環境を作り直すたびに、つなぐコマンドを実行し直す。`pyproject.toml` の依存には書けない。
  CI では、プラグインのフォルダを用意する手順も要る。
- プラグインに、QGIS の中では使わない pytest 用のコードが入る（約 400 KB）。
- 起動ファイルの指す QGIS を消すと、次にほかの QGIS を起こすまで Claude からつながらない。
- プラグインを無効にしても消しても、起動ファイルは残る（数百バイト）。消し方を文書に書く。

### Breaking changes

最初の公開の前なので、公開版の利用者への影響は無い。

- `[mcp]` extra を無くす。
- `AutomationClient` から外に出る通信の例外が、`websockets` のものではなくなる。
- git のリポジトリを pip で入れる使い方はできなくなる。環境をプラグインにつなぐ（D7）。
- コマンド `qgis-puppeteer-launch` と `qgis-puppeteer-hub` は無くなる。
  `python -m qgis_puppeteer.launcher` と `python -m qgis_puppeteer.hub` を使う。
- コアと pytest 用の部品のライセンスが、Apache-2.0 から GPL-3.0-or-later になる。

## まだ確かめていないこと

Windows の QGIS 3.34・3.44・4.4 と、公式の SDK のクライアント・Claude Code からの接続は
確かめた。次が通らなければ、この ADR を見直す。

- Claude との会話の中で、モデルがツールを呼ぶところ（試したのは接続とツールの一覧まで）
- Claude Desktop が起動ファイルを起こせること（設定では `cmd /c` を通す。`.cmd` を直接は
  起こせないクライアントがあるため）
- macOS と Linux での、QGIS の Python の見つけ方と起動ファイル

## 実装の順番

1. WebSocket クライアントを入れ、`websockets` を開発時だけの依存にする（D2、D3、D6）
2. MCP サーバーを入れ、`mcp` と `pydantic` を開発時だけの依存にする（D1、D6）
3. 起動ファイルとメニューを入れ、Claude Desktop と 3 つの OS で確かめる（D4、D5）
4. pytest 用の部品をプラグインに入れ、つなぐコマンドとメニューを足す（D7）
5. ユーザーガイドと README、ADR-0001 §1 を書き直す

段階ごとにテストが通り、途中で止めても、いまの配り方のまま使える。

## Alternatives considered

- **いまの 2 本立てのまま（プラグインと PyPI）**：通信のコードを持たずに済む。Python の用意と
  版合わせが、利用者に残る。
- **プラグインから uv で依存を入れる**：本家のライブラリを使える。uv の用意と、はじめの起動での
  ダウンロードが要り、外につながらない環境では動かない。
- **Claude 側も Qt の WebSocket を使う**：WebSocket のコードを持たずに済む。QGIS の Python を
  直接起こしただけでは Qt の DLL が見つからず、DLL の場所を補うと 3.34・3.44・4.4 のどれでも
  読み込めた。一方で、Qt のイベントループと `asyncio` をつなぐコードと、証明書の指紋の確かめの
  書き直しが要る。Qt の無い pytest 側では使えないので、接続の実装が 2 つになる。
- **QGIS に付いてくる `websocket-client` を使う**：3.34 には無い。
- **プラグインでは自前、PyPI では `websockets` を使う**：E2E テストは実績のあるライブラリのまま
  になる。同じ `AutomationClient` の下で 2 つの実装が動き、例外や切断のときの振る舞いを
  そろえ続ける必要がある。D2 のクライアントに不安が残るなら、この案に戻せる。
- **pytest 用の部品だけ PyPI で配る**：`pyproject.toml` の依存に書ける。配るものが 2 系統になり、
  QGIS の中と外の版合わせが利用者に残る。
- **pytest を QGIS 付属の Python で動かす**：環境を 1 つにできる。QGIS の Python に利用者のテストの
  依存を入れることになり、QGIS を更新すると消える。
- **Hub に MCP を直接話させる（HTTP）**：Claude 側のプロセスが要らなくなる。Qt だけで HTTP の
  サーバーを書くことになり、認証もブラウザからの要求への備えも新しく要る。
- **Claude の設定に、プラグインの中のパスを直接書く**：起動ファイルが要らない。QGIS の版や
  プロファイルを消すと動かなくなる。
