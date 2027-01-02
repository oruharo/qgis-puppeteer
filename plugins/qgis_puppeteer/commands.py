"""命令の一覧：名前・引数・型・既定値・説明。

ここが元になる所：

- Worker は、この表に無い引数を断る（``qgis_plugin.handlers``）
- MCP のツールは、この表から作る（``gateways.tools``）。説明は、モデルがそのまま読む
- pytest のメソッドは手で書き、表とずれていないかをテストが確かめる
  （``tests/pytest_plugin/test_methods_match_commands.py``）

既定値は Worker が補う。呼ぶ側は、指定された引数だけを送る。ここの既定値は、MCP のクライアントに
見せるためのもので、Worker と違っていればテストが落ちる（``tests/plugin/test_handlers.py``）。

型は、動いているときに評価される。QGIS の Python が 3.9 のこともあるので、``X | Y`` ではなく
Optional / Union で書く。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Optional, Union


class _Required:
    def __repr__(self) -> str:
        return "REQUIRED"


REQUIRED = _Required()

# 命令が何をするか。MCP のクライアントに見せる印（``gateways.tools``）の元になる
QUERY = "query"
"""照会のみ。QGIS に副作用がない。"""
SAFE = "safe"
"""状態は変えるが、同じ引数なら同じ状態に落ち着き、データを壊さない。"""
ARBITRARY = "arbitrary"
"""任意の Python 実行・UI クリックに化けうる。何が起きるかは呼び出し内容次第。"""
WIDGET_VALUE = "widget_value"
"""2 度目は何も変えないが、signal 経由で任意の処理が走りうる（qgis_set_value / qgis_blur）。"""
WIDGET_INPUT = "widget_input"
"""人と同じ道で値を入れる操作。同じ値でも毎回、人の操作の合図（activated・確定）が出る。"""
STANDING_RULE = "standing_rule"
"""以後のダイアログを自動で操作する規則を登録する。登録は冪等だが、効果は将来に及ぶ。"""


@dataclass(frozen=True)
class Param:
    """命令の引数 1 つ。``default`` が :data:`REQUIRED` なら、必ず要る。"""

    name: str
    type: Any
    default: Any = REQUIRED
    description: str | None = None
    typed: bool = False
    """利用者が打った文字が入る。パスワードかもしれない（伏せるかは ``masking_params``）。"""
    always_sent: bool = False
    """既定値と同じでも送る。前の版の Worker と既定値が違うもの（省くと、前の既定で動く）。"""

    @property
    def required(self) -> bool:
        return self.default is REQUIRED


@dataclass(frozen=True)
class Command:
    """命令 1 つ。``title`` の無いもの（``test.*``）は、MCP のツールにしない。"""

    name: str
    params: tuple[Param, ...] = ()
    title: str | None = None
    effect: str = QUERY
    description: str = ""
    may_take_long: bool = False
    """30 秒を超えうる。MCP のツールに、応答を待つ秒数の引数（``timeout_s``）を付ける。"""


SELECTOR = Param(
    "selector",
    dict[str, Any],
    description=(
        "対象ウィジェットの指定。照合キーは object_name（最も確実）/ object_name_re / "
        "text / class / "
        "title / title_contains / label / placeholder / role / text_contains / text_re / "
        "attr / window（true でトップレベルの窓だけ）/ class_inherits（Qt の型の系譜。"
        "class では QDialog に見える C++ の QgsAttributeDialog などにも当たる）。"
        "絞り込みは scope（既定 'modal'、ほかに 'active_window' / 'popup' / 'any' / "
        "'modal_stack[N]'）/ "
        "root_object_name / index。qgis_snapshot_ui の出力から組み立てる。"
        "scope='popup' は開いているメニュー（QMenu.exec() など）で、項目は "
        "{'class': 'QAction', 'text': ...} で指し、click すると選ばれる。"
        "scope='modal_stack[N]' は開いているモーダルを外側から並べた N 番目の中"
        "（0 が一番外、-1 が最前面）で、モーダルの上に別のモーダルが開いているとき、"
        "外側のモーダルの中を探すのに使う。"
    ),
)

LAYER_NAME = Param(
    "layer_name",
    str,
    description=(
        "レイヤの名前か ID。同じ名前のレイヤが複数あれば layer_ambiguous で断るので、"
        "details.candidates の ID で指し直す。"
    ),
)

OUTPUT_PATH = Param(
    "output_path",
    Optional[str],
    None,
    description=(
        "保存先。.png で終わる絶対パス（QGIS が書くので、QGIS から見たパス）。"
        "省略すると一時ファイル。"
    ),
)

OVERWRITE = Param(
    "overwrite",
    bool,
    False,
    description=(
        "output_path に既にあるファイルを上書きする。false（既定）なら file_exists で断る。"
    ),
)

WAIT = Param("wait", bool, True)

VERIFY = Param("verify", bool, True)

CELL = Param("cell", Optional[Union[dict[str, Any], int]], None)

VALUE = Param("value", Any, typed=True)

_ALL = (
    Command(
        "qgis_list_layers",
        title="レイヤ一覧",
        effect=QUERY,
        description="""QGIS プロジェクトのレイヤ一覧を返す。""",
    ),
    Command(
        "qgis_get_layer_info",
        (LAYER_NAME,),
        title="レイヤ情報",
        effect=QUERY,
        description="""指定レイヤのメタデータを返す。""",
    ),
    Command(
        "qgis_select_features",
        (
            LAYER_NAME,
            Param("expression", str),
            WAIT,
        ),
        title="フィーチャを選択",
        effect=SAFE,
        description="""\
式に一致するフィーチャを選択する（QGIS の式構文）。

例: "population" > 1000

wait は qgis_click_widget と同じ。wait=false では selected_count は返らない。
""",
    ),
    Command(
        "qgis_get_selected_features",
        (
            LAYER_NAME,
            Param("limit", int, 100),
        ),
        title="選択中フィーチャを取得",
        effect=QUERY,
        description="""選択中フィーチャの属性を最大 limit 件返す。""",
    ),
    Command(
        "qgis_execute_python",
        (Param("code", str),),
        title="Python を実行",
        effect=ARBITRARY,
        may_take_long=True,
        description="""\
ホワイトリストで許可された Python コードを QGIS 内で実行する。

値を受け取るには、コード内で `_result` に代入する。最終式の自動評価は
行わないので、代入しなければ result_set=false で返る。ホワイトリストに
無いコードは qgis_execute_with_permission を使う。コードの例外は
code=python_error（details.traceback）。
""",
    ),
    Command(
        "qgis_execute_with_permission",
        (
            Param("code", str),
            Param(
                "permission",
                Literal["once", "session", "cancel"],
                description=(
                    "ユーザーの判断。once=この 1 回だけ、session=この QGIS が動いている間、"
                    "cancel=実行しない。ホワイトリストへ永続追加する always は MCP からは"
                    "選べない（永続的に許可を広げるのは人間の操作に限る）。"
                ),
            ),
        ),
        title="許可付きで Python を実行",
        effect=ARBITRARY,
        may_take_long=True,
        description="""\
ユーザー許可付きで Python コードを実行する。

permission は "once"（この 1 回だけ）/ "session"（この QGIS が動いている
間）/ "cancel"（実行しない）。この引数はユーザーの判断を代弁するものなので、
先に本人へ内容を示して確認すること。値の受け取り方は qgis_execute_python と
同じで、`_result` に代入する。
""",
    ),
    Command(
        "qgis_get_whitelist",
        title="ホワイトリストを取得",
        effect=QUERY,
        description="""現在のホワイトリスト内容を返す。""",
    ),
    Command(
        "qgis_clear_session_permissions",
        title="セッション許可をクリア",
        effect=SAFE,
        description="""セッション中に付与された実行許可をクリアする。""",
    ),
    Command(
        "qgis_screenshot",
        (
            OUTPUT_PATH,
            Param("width", Optional[int], None),
            Param("height", Optional[int], None),
            OVERWRITE,
        ),
        title="キャンバスを撮影",
        effect=SAFE,
        description="""\
マップキャンバスに今映っている画像を保存し、保存先のパスを返す。

写るのはキャンバスだけ（メインウィンドウやダイアログは写らない）。サイズは
キャンバス次第で、width / height はキャンバスの無い headless のときだけ効く。
結果の width / height は保存した画像の実サイズ。範囲・サイズ・DPI を固定
したいときは qgis_render_map を使う。地図が描き終わるまで最大 10 秒待ってから撮る。
終わらなければ途中の画像を保存し、complete=false と warning を返すので、あとで
撮り直す。まだ何も描いていないキャンバスは背景色だけの画像になる。
プロジェクトもレイヤも開いていない QGIS はキャンバスの代わりにようこそ画面を
出しているので、そのあいだは失敗する。
""",
    ),
    Command(
        "qgis_render_map",
        (
            OUTPUT_PATH,
            Param(
                "extent",
                Optional[list[float]],
                None,
                description=(
                    "[xmin, ymin, xmax, ymax]（crs の座標）。省略時は今のキャンバスの範囲。"
                    "出力の縦横比に合わせて広げられ、実際に描いた範囲が結果の extent に入る。"
                ),
            ),
            Param(
                "crs",
                Optional[str],
                None,
                description=("出力 CRS（例 'EPSG:3857'）。省略時はキャンバスの CRS。"),
            ),
            Param("width", Optional[int], None),
            Param("height", Optional[int], None),
            Param("dpi", Optional[float], None),
            Param(
                "layers",
                Optional[list[str]],
                None,
                description=(
                    "描画するレイヤ ID（先頭が最前面）。省略時はキャンバスに表示中のレイヤ。"
                    "ID は qgis_list_layers で分かる。"
                ),
            ),
            Param(
                "background_color",
                Optional[str],
                None,
                description=("'#RRGGBB' / '#AARRGGBB' / 色名。"),
            ),
            Param("antialiasing", bool, True),
            Param("draw_labels", bool, True),
            Param("draw_selection", bool, True),
            OVERWRITE,
        ),
        title="地図を画像に描画",
        effect=SAFE,
        may_take_long=True,
        description="""\
範囲・CRS・サイズ・DPI・レイヤを指定して地図を PNG に描画する。

qgis_screenshot と違い、キャンバスの大きさや画面の表示スケールに左右され
ない。省略時は 800 x 600、96 dpi、今のキャンバスの範囲・CRS・表示中レイヤ。
結果の render_errors はレイヤごとの描画エラー（画像には出ない失敗）。
skipped_layers は描かれなかったレイヤと理由（壊れている invalid_layer、縮尺の
範囲外 out_of_scale_range、範囲に無い outside_extent など）。空でなければ、
画像にそのレイヤは写っていない。
""",
    ),
    Command(
        "qgis_get_canvas_extent",
        title="キャンバス範囲を取得",
        effect=QUERY,
        description="""現在のキャンバス範囲を返す。座標は地図の CRS（結果の crs）。""",
    ),
    Command(
        "qgis_set_canvas_extent",
        (
            Param("xmin", float),
            Param("ymin", float),
            Param("xmax", float),
            Param("ymax", float),
            WAIT,
        ),
        title="キャンバス範囲を設定",
        effect=SAFE,
        description="""\
キャンバス範囲を指定する。wait は qgis_click_widget と同じ。

座標は地図の CRS（結果の crs。qgis_get_canvas_extent でも分かる）。キャンバスの
縦横比に合わせて広がるので、結果の extent は変えたあとに読み直した範囲、
requested_extent は頼んだ範囲。wait=false では extent は無い。幅か高さが 0 の
範囲は invalid_argument。
""",
    ),
    Command(
        "qgis_get_leftover_state",
        (
            Param(
                "items",
                Optional[
                    list[
                        Literal[
                            "dialogs",
                            "popup",
                            "editing",
                            "editing_modified",
                            "map_tool",
                            "selection",
                            "layer_tree",
                            "layers",
                            "active_layer",
                            "project_dirty",
                            "message_bar",
                        ]
                    ]
                ],
                None,
            ),
        ),
        title="残った状態を読む",
        effect=QUERY,
        description="""\
作業のあとに確かめたい QGIS の状態を 1 回で読む（既定は全部）。

見えているダイアログ（dialogs）、ポップアップ（popup）、編集中のレイヤと未保存の
変更・取り消しの数（editing）、マップツール（map_tool）、レイヤごとの選択の数
（selection）、レイヤツリーと凡例のチェック（layer_tree）、レイヤとグループ
（layers）、アクティブレイヤ（active_layer）、プロジェクトの未保存（project_dirty）、
メッセージバーの帯（message_bar。duration は自動で消えるまでの秒数で、0 は閉じる
まで残る）。作業の前と後で読み比べると、閉じ忘れや戻し忘れが分かる。
""",
    ),
    Command(
        "qgis_canvas_mouse",
        (
            Param(
                "action",
                Literal["click", "double", "press", "release", "move", "drag", "wheel"],
                "click",
            ),
            Param("point", Optional[list[float]], None),
            Param("points", Optional[list[list[float]]], None),
            Param("button", Literal["left", "right", "middle"], "left"),
            Param("modifiers", Optional[list[Literal["shift", "ctrl", "alt", "meta"]]], None),
            Param("crs", Optional[str], None),
            Param("pixel", bool, False),
            Param("steps", Optional[int], None),
            Param("delta", Optional[int], None),
            Param("canvas", Optional[dict[str, Any]], None),
            WAIT,
        ),
        title="キャンバスをマウスで操作",
        effect=ARBITRARY,
        description="""\
地図のキャンバスにマウスの操作を送る（マップツールが受け取る、人の操作と同じ形）。

point は地図の座標 [x, y]（既定はキャンバスの CRS。crs を付ければその CRS、
pixel=true なら viewport の画素）。範囲は qgis_get_canvas_extent で見てから決める。
click はその位置へ動かしてから押して離す。double / press / release / move も
同じ point を取る。drag は points（2 点以上）で、間を steps 回（既定 5）動かす。
wheel は delta ノッチ（正で拡大）。地図の外の点は point_outside_canvas、
ほかの widget（メッセージバーの帯など）が重なっている点は point_covered
（covered_by に重なっている widget）。
戻り値の map_point は、マップツールが受け取る地図の点（画素に丸めるので、
頼んだ点から map_units_per_pixel の半分までずれる）。map_tool は今のマップ
ツール。右クリックで作図を終えると属性のフォームを exec() で出すツールが
あるので、そのときは wait=false にし、qgis_register_dialog_handler で答える。
canvas はメイン以外のキャンバスの selector。
""",
    ),
    Command(
        "qgis_press_key",
        (
            Param("key", Optional[str], None, typed=True),
            Param("text", Optional[str], None, typed=True),
            Param("action", Literal["tap", "press", "release"], "tap"),
            Param("modifiers", Optional[list[Literal["shift", "ctrl", "alt", "meta"]]], None),
            Param("target", Union[Literal["canvas", "focus"], dict[str, Any]], "canvas"),
            Param("canvas", Optional[dict[str, Any]], None),
            WAIT,
        ),
        title="キーを押す",
        effect=ARBITRARY,
        description="""\
キーを送る（既定は地図のキャンバスへ。マップツールの keyPressEvent が受ける）。

key は Qt のキーの名前（"Escape" / "Backspace" / "Delete" / "Return" / "Tab" /
"Space" / "Left" / "F2" など）か 1 文字。text は打つ文字で、1 文字ずつ送る
（回転のツールの角度の欄に "90" を打つ、など）。key と text はどちらか一方。
action="press" / "release" で押しっぱなしにできる（QGIS のスペースキーを
押している間のパンなど）。target は "canvas"（既定）/ "focus"（フォーカスの
ある widget。無ければ no_focus_widget で、キャンバスへは回さない。qgis_fill の
あとはフォーカスが無い）/ selector（人と同じく、その部品を押してフォーカスを
移してから打つ。qgis_fill(commit=false) のあとの Enter などはこれ。フォーカスは
そこに残る。中に入力欄が 1 つある複合部品なら、その欄に打つ）。
text の途中で送れなくなると失敗になり、details.keys_sent に送り終えた数が入る
（そこまでは打たれている）。canvas へ送るときは、QGIS が後ろにあっても Ctrl+Z
などのショートカットが効くように、その窓を Qt の中でアクティブにする。できなければ
結果の warning に出る。
""",
    ),
    Command(
        "qgis_snapshot_ui",
        (
            Param("max_depth", int, 8),
            Param("include_invisible", bool, False),
            Param("include_main_window", bool, False),
        ),
        title="UI スナップショット",
        effect=QUERY,
        description="""\
UI ウィジェットツリーの JSON スナップショットを返す。

既定ではモーダルと可視ダイアログ、開いているポップアップ（active_popup。
メニューなら menu_items に項目の文言・有効か・チェックを返す）のみ。QGIS 本体の
ツリーは巨大なので、include_main_window=true のときだけ含む。selector を
組み立てる材料にする。
リスト・表・ツリーは中身も返す（items / columns / rows、先頭 100 行・50 列まで、
超えたら truncated）。パスワード欄は文字を返さない（masked）。
""",
    ),
    Command(
        "qgis_inspect_widget",
        (
            SELECTOR,
            Param(
                "operation",
                Literal[
                    "click",
                    "close",
                    "fill",
                    "select",
                    "check",
                    "uncheck",
                    "set_value",
                    "blur",
                    "press",
                    "read",
                ],
                "click",
            ),
            Param("snapshot", bool, False, "部品の写し（qgis_snapshot_ui の 1 つ分）も返す"),
        ),
        title="部品の状態と値を読む",
        effect=QUERY,
        description="""\
selector の部品を 1 つ探し、今の状態と値を 1 回だけ読む（待たない）。

status は found / not_found / ambiguous（複数に当たった。親や窓の指定も） /
elsewhere（前の窓には無いが、ほかの見えている窓にある。scope か root_object_name を
足す）。count は当たった見えている部品の数。found なら visible / enabled /
not_covered（モーダルに隠れていないか）/ editable（読み取り専用でないか）/
actionable（operation のツールが今それを受け付けるか。click は visible と enabled と
not_covered、値の操作は editable も、set_value は visible と not_covered を要らない）と、
部品にあれば value / text / checked（一部だけのチェックは "partial"）/ row_count を
返す。パスワード欄は値を返さない（masked）。見つからない・複数に当たった理由と候補は diagnostics。
状態が変わるのを待つなら qgis_wait_for。
""",
    ),
    Command(
        "qgis_click_widget",
        (
            SELECTOR,
            WAIT,
            Param("kind", Literal["left", "double", "right"], "left"),
            CELL,
        ),
        title="ウィジェットをクリック",
        effect=ARBITRARY,
        description="""\
UI ウィジェットをクリックする。

見つからない・複数一致・無効などは tool error で返る
（code は widget_not_found / selector_ambiguous / widget_disabled）。
Qt のマウスのイベントで押すとき（cell 付き、kind が左以外、click() を持たない
独自の部品の中心）、その点にほかの widget（メッセージバーの帯、別の窓など）が
重なっていれば、人と同じく押せないので押さずに code=point_covered を返す
（covered_by に重なっている widget）。コンボの左クリックは一覧を開くだけ
（項目を選ぶのは qgis_select）。人のクリックと同じく、窓がアクティブになり、
フォーカスはその部品に残る（scope='active_window' はその窓を指す。人が打ちかけて
いた欄は確定される）。

マウスで押すときは、その点の一番内側の部品に送る（pressed_widget）。どの部品も
受け取らなければ accepted: false と hint が付く。メニューを持つ QAction は
メニューバーの位置を押して開く（続けて scope='popup' で項目を選ぶ）。開けなければ
menu_not_opened、中心に項目の無いメニューバーやタブの並びは no_item_at_point。

kind は left（既定）/ double / right。cell は表・ツリー・リストの行で、
{"row": N} か {"text": セルの文字, "column": 見出しの名前か番号}（column を
省くと全列から探す）。ツリーの子の行は {"path": ["グループ", "レイヤ"]}（各段は
文字か番号。畳まれた段は開いてから押す）。cell 付きならそのセルの位置に、kind
が左以外なら Qt のマウスのイベントで押す。right は customContextMenuRequested
も出す。右クリックで開くメニューは exec() で止まるので wait=false にし、
scope='popup' で項目を選ぶ。

wait=false は処理を QGIS 側に積んですぐ返す（queued: true）。押すと確認
（QMessageBox.question など）を exec() で出す操作は、確認が閉じるまで
返らず時間切れになるので、wait=false にして確認には
qgis_register_dialog_handler（action="button"）で答える。積んだ処理の
失敗は qgis_get_recent_exceptions に残る。

Windows の OS のファイルダイアログ（QFileDialog.getOpenFileName などの既定）は
Qt のウィジェットではないので、ファイルを選ぶことも、ボタンを押すこともできない。
qgis_snapshot_ui には中身の無い QFileDialog として出る。
qgis_close_widget（{"class": "QFileDialog"}）で閉じる（キャンセルと同じ）。パスの欄が
QgsFileWidget なら、ダイアログを開かずに qgis_fill でパスを入れる。
""",
    ),
    Command(
        "qgis_read_rows",
        (
            SELECTOR,
            Param("start", int, 0),
            Param("max_rows", Optional[int], None),
            Param("path", Optional[list[Union[str, int]]], None),
            Param("role", Union[str, int], "display"),
            CELL,
        ),
        title="表の行を読む",
        effect=QUERY,
        description="""\
表・ツリー・リストの行を読む（snapshot の 100 行の上限なし）。

1 回に 1000 行まで。残りは start を進めて読む（row_count が全体の行数。more_rows が
true なら、まだ読んでいない行があり、もう一度呼ぶと続きを読む）。path は
ツリーの段（["グループ", "レイヤ"] など）で、その段の子の行を読む。role は読む値で、
display（既定）/ edit / user（行に持たせた ID など）/ check（checked / unchecked /
partial）/ tooltip、または Qt のロールの番号。

cell は 1 つのセルだけ読む（qgis_click_widget の cell と同じ形。start / max_rows /
path とは一緒に使わない）。{"cell": {"row", "column", "path"}, "value": 値} を返す。
ツリーの行のチェックを確かめるなら role="check"。
""",
    ),
    Command(
        "qgis_close_widget",
        (
            SELECTOR,
            WAIT,
        ),
        title="窓を閉じる",
        effect=ARBITRARY,
        description="""\
selector の widget の窓を、人が × を押したときと同じく閉じる。

closeEvent が走る（QDialog なら reject 相当）。closeEvent で閉じるのを断った窓は
closed: false（失敗ではない）。閉じるときに確認を exec() で出す窓は wait=false
にし、確認には qgis_register_dialog_handler で答える。ドッキングしたパネル
（QDockWidget）と MDI の中の窓は、それ自身を閉じる。QGIS のメインウィンドウと、
× の無いパネルは閉じない（widget_not_closable）。
""",
    ),
    Command(
        "qgis_fill",
        (
            SELECTOR,
            VALUE,
            WAIT,
            VERIFY,
            Param("commit", bool, True),
        ),
        title="入力欄に値を入れる",
        effect=WIDGET_INPUT,
        description="""\
入力欄に人と同じく打ち、欄を離れる。人の代わりに打つときはこれ（Locator の fill）。

入力欄（LineEdit / TextEdit）・スピンボックス・日付（"yyyy-MM-dd"）・時刻
（"HH:mm:ss"）・日時（"yyyy-MM-ddTHH:mm:ss"）・QGIS のファイル・フォルダ選択の部品
（QgsFileWidget。パスの文字列で、ダイアログを開かずに入る）が相手。ほかの部品は
wrong_method（hint に合うツール）。見えない部品は widget_not_visible、モーダルの裏は
widget_covered（タブを開く・モーダルを閉じる・qgis_wait_for(until="actionable") で
待つ）、読み取り専用は widget_readonly。入れたあとの値を value_after に返し、頼んだ値と
違えば value_not_applied（verify=false で比べない）。

人が欄を押して打ち、欄を離れたのと同じ合図が出る（確定の editingFinished も）。
途中の入力（validator が受け付けない形）は input_not_acceptable、表示の書式で
打てない日付は no_user_path。commit=false は欄に残る（補完の候補を見る、
qgis_press_key で Enter を押すなど）。離れるには qgis_blur。操作のあと、元の
アクティブな窓とフォーカスへ戻す（人が QGIS で打っていた欄へ打鍵が戻る）。

wait=false は値を入れる処理を積んですぐ返す（値の変更で確認が出る場合。
qgis_click_widget と同じ）。積んだ処理の失敗は qgis_get_recent_exceptions に残る。
""",
    ),
    Command(
        "qgis_blur",
        (SELECTOR,),
        title="欄を離れる",
        effect=WIDGET_VALUE,
        description="""\
欄を離れる（qgis_fill(commit=false) のあと。Locator の blur）。

qgis_fill の確定と同じく、補完の一覧を閉じてから離れ、editingFinished が出る。
フォーカスがその部品の中に無ければ何もしない（left: false）。途中の入力なら
input_not_acceptable。
""",
    ),
    Command(
        "qgis_select",
        (
            SELECTOR,
            VALUE,
            WAIT,
            VERIFY,
        ),
        title="項目・タブ・行を選ぶ",
        effect=WIDGET_INPUT,
        description="""\
コンボの項目・タブ・表やツリーやリストの行を選ぶ（Locator の select）。

value はコンボなら項目の文字か番号、タブなら名前か番号、行なら番号か
{"text": セルの文字, "column": 見出し}、ツリーの子の行は {"path": [段, ...]}
（畳まれた段は開く）。候補に無ければ combo_item_not_found / tab_not_found /
row_not_found など。ほかの部品は wrong_method。見えない・覆われている・
wait / verify は qgis_fill と同じ。

人と同じ道で選ぶ（コンボは一覧を開いて Return で activated、タブ・行はその位置に
マウスで clicked）。無効・隠れた項目やタブは item_disabled / item_hidden。
QgsCheckableComboBox は no_user_path。操作のあと元の窓とフォーカスへ戻す。
""",
    ),
    Command(
        "qgis_check",
        (
            SELECTOR,
            WAIT,
            VERIFY,
            CELL,
        ),
        title="チェックを付ける",
        effect=WIDGET_INPUT,
        description="""\
チェックボックス・ラジオボタン・チェックの付く QGroupBox のチェックを付ける。

cell 付きなら、表・ツリー・リストのその行のチェックを付ける（cell の形は
qgis_click_widget と同じ。ツリーの子の行は {"path": [...]}、QGIS のレイヤツリーの
凡例の分類もこれで指す）。人がチェックを押せる行だけで、押せなければ
cell_not_checkable / cell_disabled / column_hidden。値は "checked" /
"unchecked" / "partial" で返る。チェックできない部品は wrong_method。
人と同じく押す（clicked が出る。行はチェックの印の位置）。すでに付いていれば何もしない。
""",
    ),
    Command(
        "qgis_uncheck",
        (
            SELECTOR,
            WAIT,
            VERIFY,
            CELL,
        ),
        title="チェックを外す",
        effect=WIDGET_INPUT,
        description="""\
チェックを外す（Locator の uncheck）。cell は qgis_check と同じ。

グループの中で排他のラジオボタンは外せない（value_not_applied）。
""",
    ),
    Command(
        "qgis_set_value",
        (
            SELECTOR,
            VALUE,
            WAIT,
            VERIFY,
            CELL,
        ),
        title="プログラムから値を入れる（前提作り）",
        effect=WIDGET_VALUE,
        description="""\
プログラムから値を入れる。アプリは人の操作のようには反応しない（前提作り専用）。

人の操作の合図（activated・確定など）は出ない（Locator の set_value）。
AI が人の代わりに操作するときは使わない（qgis_fill / qgis_select / qgis_check /
qgis_uncheck を使う）。部品の setter を呼ぶので、入力欄の isModified() は false に
なり、元に戻す履歴は消える。見えるか・モーダルに覆われているかは確かめない
（見えていないタブの欄に前提を入れられる）。無効は widget_disabled、読み取り専用は
widget_readonly。

value は対象の種類から解釈する（qgis_fill / qgis_select と同じ形。CheckBox は
true / false）。cell 付きなら行のチェックを付け外す（value は true / false、cell は
qgis_check と同じ）。入れたあとの値を value_after に返し、頼んだ値と違えば
value_not_applied（verify=false で比べない）。wait は qgis_fill と同じ。
""",
    ),
    Command(
        "qgis_register_dialog_handler",
        (
            Param("name", str),
            Param(
                "predicate",
                dict[str, Any],
                description=(
                    "対象モーダルの条件。書いたキーをすべて満たすものに一致する。使えるキーは "
                    "class / class_inherits / object_name / object_name_re / title / "
                    "title_contains / window / popup で、ほかは断る。空の {} はすべての modal に "
                    "一致する。"
                    "開いているメニューなどのポップアップには、'popup': true を書いた条件だけが "
                    "一致する（title はメニューの題名）。"
                ),
            ),
            Param("action", Literal["accept", "reject", "close", "button"]),
            Param("once", bool, True, always_sent=True),
            Param("button", Optional[str], None),
        ),
        title="ダイアログ自動処理を登録",
        effect=STANDING_RULE,
        description="""\
モーダルダイアログが出たときの自動処理を登録する。

以後、predicate に一致する modal が現れると action を適用する。
同じ name で登録し直すと上書きされる。1 度発火した時点で自動的に
解除される。何度も答えさせるなら once=false を渡す。wait=false の
操作の確認に答えるなら、登録は操作の前でも後でもよい。

action="button" は button のボタンを押す。button は標準ボタン名
（"Ok" / "Yes" / "No" / "Cancel" / "Save" / "Discard" など）か、ボタンの
文言。QMessageBox の「OK で進む」処理には accept ではなくこれを使う
（accept では exec() が Ok を返さない）。ウィザードや進み具合の窓など、標準の
ボタン入れの無い窓は、見えているボタンを文言で探す。ボタンが無いか、同じ文言の
ボタンが 2 つ以上あれば何もせず、qgis_get_recent_exceptions に残る。

ポップアップ（QMenu.exec() のメニューなど）は predicate に "popup": true を
書いた handler だけが扱う。action は "button"（button に選ぶ項目の文言）か
"close"。
""",
    ),
    Command(
        "qgis_unregister_dialog_handler",
        (Param("name", str),),
        title="ダイアログ自動処理を解除",
        effect=SAFE,
        description="""\
登録済みのダイアログ自動処理を name で解除する。

その name が無ければ（once で使い切ったときも）dialog_handler_not_found。
""",
    ),
    Command(
        "qgis_list_dialog_handlers",
        title="ダイアログ自動処理の一覧",
        effect=QUERY,
        description="""登録済みのダイアログ自動処理を一覧する。""",
    ),
    Command(
        "qgis_clear_dialog_handlers",
        title="ダイアログ自動処理を全解除",
        effect=SAFE,
        description="""登録済みのダイアログ自動処理をすべて解除する（teardown 用）。""",
    ),
    Command(
        "qgis_get_recent_exceptions",
        (Param("limit", Optional[int], None, description=("末尾 N 件だけ返す。")),),
        title="未捕捉の例外を取得",
        effect=QUERY,
        description="""\
QGIS 内で誰にも捕まらなかった Python 例外（Qt の slot 内のもの等）を古い順に返す。

画面には出ず stderr に流れるだけの失敗。操作の後に確かめる。各要素は
seq / ts / type / message / traceback / thread。200 件を超えると古いものから捨て、結果の
dropped が true になる。
""",
    ),
    Command(
        "qgis_clear_recent_exceptions",
        title="未捕捉の例外の記録を消去",
        effect=SAFE,
        description="""未捕捉の例外の記録を空にする。確かめたい操作の前に呼ぶ。""",
    ),
    Command(
        "qgis_get_recent_messages",
        (
            Param(
                "min_level",
                Optional[Literal["info", "warning", "critical"]],
                None,
                description=("これ以上の重さだけ。裏のエラーを見るなら 'critical'。"),
            ),
            Param(
                "tags",
                Optional[list[str]],
                None,
                description=("このタグ（ログのタブ名）のどれかに一致するもの。"),
            ),
            Param(
                "sources",
                Optional[list[Literal["log", "message_bar"]]],
                None,
                description=("'message_bar' でメッセージバーに出たものだけに絞る。"),
            ),
            Param(
                "after_seq",
                Optional[int],
                None,
                description=(
                    "この通し番号より後のものだけ。前回の結果の last_seq を渡すと、"
                    "それ以降に増えた分だけが返る。"
                ),
            ),
            Param("limit", Optional[int], None, description=("絞り込んだ後の末尾 N 件。")),
        ),
        title="ログメッセージを取得",
        effect=QUERY,
        description="""\
QGIS の QgsMessageLog（ログメッセージパネル）に流れたメッセージを古い順に返す。

例外を捕まえてログに書くプラグインの失敗は、画面にも例外にも出ずここにだけ
残る。メッセージバーに出たものも source='message_bar' で入る。各要素は
seq / ts / level / tag / message / source / thread、結果の last_seq は
最後の通し番号。1000 件を超えると古いものから捨て、頼んだ範囲のものを捨てていれば
dropped が true になる。QGIS の起動直後、このプラグインより先に読まれた
プラグインの初期化中のメッセージは入らない。
""",
    ),
    Command(
        "qgis_clear_recent_messages",
        title="ログメッセージの記録を消去",
        effect=SAFE,
        description="""ログメッセージの記録を空にする（通し番号は戻らない）。""",
    ),
    Command(
        "test.signal_spy_start",
        (SELECTOR, Param("signal", str), Param("max_emissions", Optional[int], None)),
    ),
    Command("test.signal_spy_get_emissions", (Param("spy_id", int), Param("since_index", int, 0))),
    Command("test.signal_spy_count", (Param("spy_id", int),)),
    Command("test.signal_spy_stop", (Param("spy_id", int),)),
    Command(
        "test.wait_for_signal", (SELECTOR, Param("signal", str), Param("timeout_s", float, 5.0))
    ),
)

COMMANDS: dict[str, Command] = {command.name: command for command in _ALL}

TYPED_ARGUMENTS: dict[str, frozenset[str]] = {
    **{
        name: frozenset(param.name for param in command.params if param.typed)
        for name, command in COMMANDS.items()
    },
    # gateway のツール。見える値と比べるので、打った文字と同じものが入る
    "qgis_wait_for": frozenset({"expected"}),
}
"""命令とツールごとの、利用者が打った文字が入る引数の名前。"""
