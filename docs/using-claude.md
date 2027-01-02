# Claude から使う

Claude に、起動している QGIS を操作させる方法を説明する。設定を書く場所、使えるツール、
Python コードの許可、操作の記録が分かる。まだ設定していなければ、先に
[使い始める](getting-started.md#start-claude) の手順を行う。

<a id="register"></a>

## 設定を書く場所

書く場所は、Claude をどこで使うかで変わる。どの場合も、起こすのは同じ
[起動ファイル](getting-started.md#mcp-launcher) である。

| 使う所 | 設定を書く場所 | 反映させる方法 |
|---|---|---|
| Claude Desktop のチャット | `claude_desktop_config.json` | Claude Desktop を終了し、もう一度起動する |
| Claude Code、Claude Desktop の Code タブ（自分の全プロジェクト） | `claude mcp add --scope user ...` を実行する | 新しいセッションを始める |
| 同じ（1 つのプロジェクトだけ） | プロジェクトのフォルダの `.mcp.json` | 新しいセッションを始める |

最初の 2 つは、QGIS の **プラグイン → QGIS Puppeteer** のメニューから、書く内容とコマンドを
コピーできる。

`.mcp.json` の中身は、`claude_desktop_config.json` に書くものと同じ形である。Windows では次の
ように書く。`${LOCALAPPDATA}` は Claude Code が環境変数の値に置き換えるので、チームで同じ
ファイルを使える。

```json
{
  "mcpServers": {
    "qgis-puppeteer": {
      "command": "cmd",
      "args": ["/c", "${LOCALAPPDATA}\\qgis_puppeteer\\mcp.cmd"]
    }
  }
}
```

**Code タブで使うなら、登録は 1 か所だけにする。** Code タブは `claude_desktop_config.json` の
サーバーも読む。`.mcp.json` や `claude mcp add` でも登録すると、同じサーバーが 2 つ見える。
見分け方は [困ったとき](troubleshooting.md#two-gateways) にある。

## やり取りの流れ

Claude には、したいことを普通の文で頼む。ツールの名前を書く必要は無い。次の図は、
「roads レイヤで幅が 10 以上の道を選んで、地図を見せて」と頼んだときの例である。Claude は
レイヤを調べ、フィーチャを選び、地図を描いて答える。

```mermaid
sequenceDiagram
    actor User as 利用者
    participant Claude
    participant QGIS
    User->>Claude: 幅 10 以上の道を選んで、地図を見せて
    Claude->>QGIS: qgis_get_layer_info
    QGIS-->>Claude: 項目の名前と型
    Claude->>QGIS: qgis_select_features
    QGIS-->>Claude: 選んだ数
    Claude->>QGIS: qgis_render_map
    QGIS-->>Claude: 地図の画像
    Claude-->>User: 結果と画像
```

画面を操作させるときは、Claude は `qgis_snapshot_ui` で部品を調べてから、`qgis_click_widget` や
`qgis_fill` を呼ぶ。次のことを知っておくとよい。

- QGIS を起動した直後は、`qgis_wait_ready` で待つように頼む。レイヤを使う作業なら
  `require_project=true` を付けると、プロジェクトを読み終わるまで待つ。
- 操作の間は、QGIS で文字を打たない。Claude のクリックやキーがフォーカスを動かすので、打った
  文字が別の欄に入ることがある。
- OS のファイルを選ぶ窓は、Claude には閉じることしかできない。ファイルは人が選ぶか、パスの欄に
  入れさせる（[ファイルの窓](dialogs-and-map.md#file-dialogs)）。
- 失敗が画面に出ないことがある。作業のあとに「例外とログも確かめて」と頼むとよい
  （[見えない失敗を見つける](hidden-failures.md)）。
- QGIS が複数あるときは、どれを使うかを伝える。Claude は `qgis_use_instance` で選ぶ
  （[QGIS を選ぶ](multiple-qgis.md#choose-qgis)）。

<a id="mcp-tools"></a>

## ツールの一覧

Claude の中では、名前の前に `mcp__qgis-puppeteer__` が付く。引数と既定値は
[リファレンス](reference.md#commands) にある。

| 分類 | ツール | すること |
|---|---|---|
| QGIS を選ぶ | `qgis_list_instances` | つながっている QGIS を一覧する |
| | `qgis_use_instance` | これ以後に使う QGIS を選ぶ |
| | `qgis_wait_ready` | QGIS が使えるようになるまで待つ |
| レイヤ | `qgis_list_layers` / `qgis_get_layer_info` | レイヤを一覧する / 1 つを詳しく読む |
| | `qgis_select_features` / `qgis_get_selected_features` | 式でフィーチャを選ぶ / 選んだものの属性を読む |
| [地図](dialogs-and-map.md#map-input) | `qgis_get_canvas_extent` / `qgis_set_canvas_extent` | 表示範囲を読む / 変える |
| | `qgis_canvas_mouse` / `qgis_press_key` | 地図をマウスで操作する / キーを押す |
| [画像](dialogs-and-map.md#map-image) | `qgis_screenshot` | 地図に今映っているものを PNG に保存する |
| | `qgis_render_map` | 範囲と大きさを決めて地図を描く。画像は結果にも付く |
| [部品を調べる](widgets.md#selector) | `qgis_snapshot_ui` | 窓と部品の一覧を読む |
| | `qgis_inspect_widget` / `qgis_read_rows` | 1 つの部品の状態と値を読む / 表の行を読む |
| | `qgis_wait_for` | 部品や窓の状態が変わるまで待つ |
| [部品を操作する](widgets.md#actions) | `qgis_click_widget` / `qgis_close_widget` | クリックする / 窓を閉じる |
| | `qgis_fill` / `qgis_blur` | 欄に値を入れる / 欄を離れる |
| | `qgis_select` / `qgis_check` / `qgis_uncheck` | 項目を選ぶ / チェックを付ける / 外す |
| | `qgis_set_value` | プログラムから値を入れる。前提を作るときだけに使う |
| [窓に答える](dialogs-and-map.md#dialog-handler) | `qgis_register_dialog_handler` | 確認の窓への自動の答えを登録する |
| | `qgis_unregister_dialog_handler` / `qgis_list_dialog_handlers` / `qgis_clear_dialog_handlers` | 登録を 1 つ外す / 一覧する / 全部外す |
| [Python](#permissions) | `qgis_execute_python` | 許可された Python コードを実行する |
| | `qgis_execute_with_permission` | 利用者の許可を付けて実行する |
| | `qgis_get_whitelist` / `qgis_clear_session_permissions` | 許可の一覧を読む / 今の QGIS だけの許可を消す |
| [見えない失敗](hidden-failures.md) | `qgis_get_recent_exceptions` / `qgis_clear_recent_exceptions` | 捕まらなかった例外を読む / 記録を消す |
| | `qgis_get_recent_messages` / `qgis_clear_recent_messages` | QGIS のログを読む / 記録を消す |
| | `qgis_get_leftover_state` | 開いたままの窓や編集中のレイヤなどを調べる |
| [記録](#mcp-recording) | `qgis_record_start` / `qgis_record_step` / `qgis_record_stop` | 操作の記録を始める / 区切る / 止める |

- `qgis_list_instances`、`qgis_use_instance`、`qgis_record_*` のほかは、`instance` で宛先の QGIS を
  選べる。省くと、`qgis_use_instance` で選んだ QGIS に送る。
- QGIS の答えは 30 秒まで待つ。`qgis_execute_python`、`qgis_execute_with_permission`、
  `qgis_render_map` は、`timeout_s` で 300 秒まで延ばせる。
- `qgis_wait_for` の `timeout_s` は既定 5 秒、最大 120 秒。`qgis_wait_ready` は既定 60 秒、
  最大 600 秒。
- `qgis_render_map` の画像は、675 KB を超えるときと、QGIS が別の機械にあるときは結果に付かない。
  理由が `inline_image` に入り、保存先は `path` で分かる。
- 失敗は `{"error": {"code": "...", "message": "..."}}` の形で返る。コードの意味は
  [困ったとき](troubleshooting.md) にある。

<a id="permissions"></a>

## Python 実行の許可

`qgis_execute_python` は、利用者の権限で、QGIS の中のどんな Python コードも実行できる。そのため、
許可されていないコードは**実行せずに**返す。次の図は、コードを実行するかを決める順番である。

```mermaid
flowchart TD
    code["qgis_execute_python"] --> trusted{"信頼モードか"}
    trusted -->|はい| run["実行する"]
    trusted -->|いいえ| white{"whitelist に<br/>あるか"}
    white -->|はい| run
    white -->|いいえ| session{"この QGIS で<br/>許可済みか"}
    session -->|はい| run
    session -->|いいえ| back["実行せずに返す"]
    back --> ask{"Claude が<br/>利用者に聞く"}
    ask -->|許可する| permit["qgis_execute_with_permission"]
    permit --> run
    ask -->|許可しない| stop["実行しない"]
```

実行しなかったときは、`requires_confirmation: true` と、コードの危険度の目安 `risk_level`
（`safe` / `medium` / `dangerous`）が返る。Claude は利用者にコードを見せ、答えを `permission` に
入れて `qgis_execute_with_permission` を呼ぶ。

| `permission` | 許可の範囲 | Claude から |
|---|---|---|
| `once` | この 1 回だけ | 使える |
| `session` | 同じコードを、この QGIS が動いている間 | 使える |
| `cancel` | 実行しない | 使える |
| `always` | 同じコードをいつも。whitelist のファイルに書く | 使えない。[スクリプト](reference.md#run-python)から使う |

気をつけること:

- **QGIS には確認の画面が出ない。** 確かめるのは、Claude との会話と、Claude がツールを呼ぶ前に出す
  確認の画面である。`qgis_execute_with_permission` を「いつも許可」にすると、人が止める機会が
  無くなる。
- 許可は、コードの文字列で比べる。前後の空白のほかが 1 文字でも違えば、別のコードになる。
- `risk_level` は目安である。危険なコードを全部は見つけられない。
- この許可は Python の実行だけのものである。クリックやキーの操作は止めない。信用できる相手だけを
  つなぐ。

### whitelist のファイル

whitelist は利用者ごとに 1 つのファイルで、はじめは空である。どの版の QGIS も、どのプロファイルも、
同じファイルを使う。

| OS | 場所 |
|---|---|
| Windows | `%LOCALAPPDATA%\qgis_puppeteer\whitelist.json` |
| macOS | `~/Library/Application Support/qgis_puppeteer/whitelist.json` |
| Linux | `$XDG_DATA_HOME/qgis_puppeteer/whitelist.json`（変数が無ければ `~/.local/share/qgis_puppeteer/whitelist.json`） |

手で編集してもよい。次の実行から効く。JSON の書き方が間違っていると、ファイル全体が使われない。

```json
{"always_allowed": ["print(QgsProject.instance().fileName())"]}
```

<a id="trusted-mode"></a>

### 信頼モード

信頼モードの QGIS は、確認をせずにどの Python コードも実行する。自動のテストのためのもので、
pytest が起こす QGIS は、はじめから信頼モードになる。自分で使うときは、QGIS を起動する環境に
`QPUPPETEER_TRUSTED_MODE=1` を付ける。Claude の設定の `env` に書いても効かない。

```bat
set QPUPPETEER_TRUSTED_MODE=1
start "" "C:\Program Files\QGIS 3.34.6\bin\qgis-ltr-bin.exe"
```

**この変数を、利用者やシステムの環境変数に設定しない。** Claude の送るコードが、いつも確認なしで
実行されるようになる。

信頼モードで実行したコードは、先頭の 200 文字が QGIS のログパネルの `QGIS Puppeteer` タブに
`[trusted mode] exec: ...` として残る。

<a id="mcp-recording"></a>

## 操作を記録して pytest に書き直す

Claude に操作を試させ、うまくいった手順を pytest のテストに書き直せる。「操作を記録しながら
やって」と頼むと、Claude は次のように呼ぶ。テストのコードは自動では作られない。記録を見ながら、
人か Claude が書く。

```text
qgis_record_start(name="parcel-edit")   → {"recording": true, "path": ".../20270115-101500_parcel-edit.jsonl"}
qgis_record_step(name="レイヤを開く")     → 以後の記録の step_path が ["レイヤを開く"] になる
（操作する）
qgis_record_stop()                      → {"recording": false, "path": "...", "actions": 12}
```

記録は 1 行に 1 回の呼び出しの JSONL で、pytest の[診断](pytest.md#diagnostics)の `actions.jsonl` と
同じ形である。

- 保存先は `<TEMP>/qgis_puppeteer/recordings`。Claude は場所を選べない。変えるには、Claude の設定の
  `env` に `QPUPPETEER_MCP_RECORD_DIR` を書く。
- セッションの始めから全部を記録するには、同じ `env` に `"QPUPPETEER_MCP_RECORD": "1"` を書く。
- 実行した Python コードも残る。パスワード欄に入れた値は `"***"` になる。
- 2,000 文字を超える結果は、先頭だけが残る。画像は大きさだけが残る。

`qgis_wait_for` の記録は、`until` を見て次のように書き直す。`loc` は `qgis.locator(selector)`、
`x` は記録の `expected`、`t` は `title_contains` である。

| `until` | pytest |
|---|---|
| `visible` / `hidden` | `expect(loc).to_be_visible()` / `expect(loc).to_be_hidden()` |
| `enabled` / `disabled` | `expect(loc).to_be_enabled()` / `expect(loc).to_be_disabled()` |
| `actionable` / `editable` | 書かなくてよい。`loc.click()` と `loc.fill()` が自分で待つ |
| `count` / `row_count` | `expect(loc).to_have_count(x)` / `expect(loc).to_have_row_count(x)` |
| `text` / `text_contains` | `expect(loc).to_have_text(x)` / `expect(loc).to_contain_text(x)` |
| `value` | `expect(loc).to_have_value(x)` |
| `checked` / `unchecked` | `expect(loc).to_be_checked()` / `expect(loc).not_.to_be_checked()` |
| `modal` / `modal_closed` | `qgis.wait_for_modal(t)` / `qgis.wait_for_modal_closed()` |
| `popup` / `popup_closed` | `qgis.wait_for_popup(t)` / `qgis.wait_for_popup_closed()` |
