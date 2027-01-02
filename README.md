# QGIS Puppeteer

> 動いている QGIS を、Claude と pytest から、人と同じように操作する。

[![CI](https://github.com/oruharo/qgis-puppeteer/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/oruharo/qgis-puppeteer/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/License-GPL_3.0_or_later-blue.svg)](LICENSE)
[![QGIS 3.34+ and 4](https://img.shields.io/badge/QGIS-3.34%2B%20and%204-589632.svg)](https://qgis.org/)

![ツールバーを押し、地図をクリックし、開いたフォームに入力して OK を押す。すべてテストが操作している](docs/images/demo.gif)

ボタンを押す、地図をクリックする、フォームに入力する。この操作を、テストのコードや Claude への頼みごとに
できる。QGIS にプラグインを 1 つ入れれば使える。

## こんなときに

**QGIS プラグインを作っている**

- リリースのたびに、画面を手でひととおり触って確かめている
- 画面では成功したように見えるのに、裏で Python の例外が出ていた
- テストでは通るのに、本物の QGIS で動かすと壊れている

**Claude に QGIS を手伝ってほしい**

- 今開いているプロジェクトについて、レイヤを調べたり、地物を選んだりしてほしい
- 作っているプラグインの画面を、Claude に開いて試してほしい

## テストを書く

冒頭の操作は、次のテストで動く（背景の地図は、見やすいように足してある）。自分のプラグインが無くても、
[pytest をつなぐ](docs/getting-started.md#connect-python)と試せる。

```python
def test_add_a_station(qgis):
    qgis.execute_python("""
layer = QgsVectorLayer("Point?crs=EPSG:4326&field=name:string", "stations", "memory")
QgsProject.instance().addMapLayer(layer)
iface.setActiveLayer(layer)
""")
    qgis.set_canvas_extent(135, 32, 145, 40)
    qgis.locator({"object_name": "mActionToggleEditing"}).click()
    qgis.locator({"object_name": "mActionAddFeature"}).click()
    qgis.canvas().click((139.7, 35.7))  # 地図をクリックすると、属性のフォームが開く

    qgis.locator({"class": "QgsFilterLineEdit", "object_name": "name"}).fill("Tokyo")
    qgis.locator({"class": "QPushButton", "text": "OK"}).click()

    names = qgis.execute_python("_result = [f['name'] for f in iface.activeLayer().getFeatures()]")
    assert names == ["Tokyo"]
```

pytest が QGIS を起動し、終わったら閉じる。`click()` と `fill()` は、部品を操作できるようになるまで待つので、
`sleep` は要らない。

**画面に出ない失敗も見つける。** 上のテストの地物の追加に、プラグインが処理を結び付けていて、その中で例外が
起きたとする。画面は変わらず、`assert` も通るが、テストは失敗になる。

```text
Worker recorded 1 uncaught exception(s) during the call phase:

--- [1] TypeError @ 2027-01-03T02:05:52.898578 (MainThread) ---
unsupported operand type(s) for +: 'NoneType' and 'int'
Traceback (most recent call last):
  File "<qgis_puppeteer_exec>", line 7, in update_total
TypeError: unsupported operand type(s) for +: 'NoneType' and 'int'
```

失敗したテストは、地図の画像、開いていた窓と部品の一覧、そこまでの操作、QGIS のメッセージをファイルに残す。

## Claude に頼む

QGIS で国の境界のレイヤ `countries` を開いて、こう頼む。

> ドイツと国境を接する国を選んで、地図で見せて

Claude はレイヤを調べ、QGIS の式 `overlay_touches('countries', filter:="NAME"='Germany')` で 9 か国を選ぶ。
結果は、そのまま目の前の QGIS に出る。

![ドイツと国境を接する 9 か国が選ばれた QGIS](docs/images/claude.png)

レイヤと地図のほか、ボタンやダイアログも操作できる。画面を試した操作は記録でき、あとでテストを書くときに使える。

## 仕組み

```mermaid
flowchart LR
    C["Claude<br/>Desktop / Code"] --> P
    T["pytest"] --> P
    S["Python スクリプト"] --> P
    P(["QGIS Puppeteer"]) --> Q1["QGIS"]
    P --> Q2["別の版の QGIS"]
```

操作する相手は、ふだん使っている本物の QGIS である。版の違う QGIS も、いくつも同時につなげる。詳しくは
[仕組みと設計](docs/architecture.md) にある。

## 向いている使い方、向いていない使い方

| したいこと | |
|---|---|
| プラグインの画面を、操作の始めから終わりまで確かめる | 向いている |
| ダイアログ、地図のクリック、QGIS の起動と終了を含むテスト | 向いている |
| Claude に、開いている QGIS の画面を操作させる | 向いている |
| 画面を使わない計算や変換のテスト | [pytest-qgis](https://github.com/osgeosuomi/pytest-qgis) の方が合う。pytest の中で QGIS の機能を動かすので、別の QGIS を起動せずに済む |
| Claude に、データの加工やレイアウト作りをたくさん頼む | [qgis-mcp](https://github.com/nkarasiak/qgis-mcp) など、専用のツールが多いものがある。QGIS Puppeteer では Python コードで行う |
| OS のファイル選択の窓で、ファイルを選ぶ | できない。Qt の窓に切り替えるか、パスの欄に入力する（[方法](docs/dialogs-and-map.md#file-dialogs)） |

pytest-qgis と一緒に使ってもよい。計算は pytest-qgis で、画面は QGIS Puppeteer で確かめる。

## 始める

QGIS 3.34 以上か QGIS 4 が要る。Debian と Ubuntu では、先にパッケージ `python3-pyqt5.qtwebsockets`
（QGIS が Qt 6 なら `python3-pyqt6.qtwebsockets`）を入れる。

1. `plugins/qgis_puppeteer/` を、QGIS のプロファイルのプラグインのフォルダに、フォルダ名を変えずにコピーする。
2. プラグインの管理で *QGIS Puppeteer* を有効にする。
3. メニューの **プラグイン → QGIS Puppeteer** から、使う相手の設定をコピーする。

![メニューから、Claude Desktop、Claude Code、pytest の設定をコピーできる](docs/images/plugin-menu.png)

コピーしたものをどこに貼るか、最初の 1 回をどう動かすかは、[使い始める](docs/getting-started.md) にある。

## 安全のために

つないだ相手は、QGIS の中で、利用者と同じ権限で Python コードを実行できる。まだ許可していないコードは、
実行せずに相手に返す。相手は利用者に確かめてから実行することになっているが、プラグインがそれを強制することは
できない。pytest が起こした QGIS では、この確認は無い。信用できる相手だけをつなぐこと
（[Python 実行の許可](docs/using-claude.md#permissions)）。

## 文書

- [使い始める](docs/getting-started.md)：入れて、最初の 1 回を動かす
- [文書の一覧](docs/README.md)：したいことから探す
- [困ったとき](docs/troubleshooting.md)：エラーを直す
- [CONTRIBUTING.md](CONTRIBUTING.md)：開発に加わる。大きな変更は、先に Issue で相談してほしい
- [CHANGELOG.md](CHANGELOG.md)：変わったこと

ライセンスは [GPL-3.0-or-later](LICENSE) である。
