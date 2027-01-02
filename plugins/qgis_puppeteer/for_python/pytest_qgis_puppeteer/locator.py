"""ADR-0002 §11 Locator 抽象（Playwright 流）。

selector dict を毎回 API に渡すスタイルから、`Locator` オブジェクトに
カプセル化するスタイルへ移行するための薄い層。Locator 自体は state を持たず、
操作のたびに内部で selector を Worker 側に再投入するので、QGIS 側の再描画で
widget pointer が無効化されても影響を受けない（§11.1 stale widget pointer
問題の構造的回避）。

## 提供メソッド（ADR-0002 §11.2）

| メソッド | 用途 |
|---|---|
| `click()` | auto-wait + click |
| `fill(value)` | 入力系（LineEdit / TextEdit / SpinBox 等）。人の操作の段 |
| `select(value)` | ComboBox / Tab / 表・ツリー・リストの行。人の操作の段 |
| `check() / uncheck()` | CheckBox / RadioButton / 行のチェック。人の操作の段 |
| `set_value(value)` | プログラムから値を入れる。前提を作る状況作りの段（ADR-0007） |
| `get_text() / get_value()` | snapshot ベースの現在値取得 |
| `is_visible() / is_enabled() / exists()` | 即時状態チェック（wait なし） |
| `count()` | 当たる見えている widget の数（wait なし） |
| `snapshot()` | 配下のウィジェットツリー取得 |

## auto-wait（ADR-0002 §8.3）

`click` / `fill` / `select` / `check` / `uncheck` / `set_value` は実行前に
`qgis_check_actionability` を操作の名前付きで poll し、その操作の条件が揃うまで待つ
（click は exists / visible / enabled / not_covered、値の操作は editable も、
set_value は visible と not_covered を要らない）。timeout は既定 5 秒、poll 間隔は 250ms
（RTT 中央値より十分長く、Hub を詰まらせない）。

timeout 時は `WidgetNotActionableError` を上げる。例外には最後の
actionability 結果が `last_check` 属性で残るので、テスト失敗時に
「どの項目で落ちたか」を診断バンドルに出せる。

Worker も操作の直前に同じ判断で確かめ、人にできない操作は断る（ADR-0007 D2）。
待ち終えてから操作までの間に状態が変わって、待てば直る理由（見えない・覆われている・
押す点が重なっている など。`qgis_puppeteer.waiting.RETRYABLE_ERRORS`）で断られたら、
timeout まで待ち直して試す。時間切れなら最後の `WidgetOperationError` を上げる。
途中まで実行してから断られた操作（打った文字の途中でモーダルが開いた など）は、試し直すと
重なるので、時間が残っていてもすぐ上げる。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qgis_puppeteer.deadline import Deadline
from qgis_puppeteer.selector_match import check_selector, find_in_snapshot
from qgis_puppeteer.waiting import (
    RETRYABLE_ERRORS,
    count_from_check,
    count_selector,
    node_value,
    raise_if_invalid,
)

from pytest_qgis_puppeteer._asking import NoAnswerError, ask
from pytest_qgis_puppeteer.automation_client import WidgetOperationError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pytest_qgis_puppeteer.automation_client import E2EAutomationClient

logger = logging.getLogger("pytest_qgis_puppeteer.locator")


# poll 間隔は ADR-0002 §8.3 の推奨値 250ms（RTT 中央値より十分長く CPU 負荷も
# 抑えられる）。default_timeout は §8.3 表の 5s に揃える。
_DEFAULT_TIMEOUT_S = 5.0
_DEFAULT_POLL_INTERVAL_S = 0.25


class WidgetNotActionableError(RuntimeError):
    """auto-wait timeout 時に上がる例外。

    `last_check` には Worker 側 `qgis_check_actionability` が最後に返した辞書を
    そのまま持つ。`exists` / `visible` / `enabled` / `not_covered` の各 bool と
    `diagnostics`（match 候補 etc.）が入っているので、テスト失敗時の診断材料
    になる。
    """

    def __init__(self, message: str, *, last_check: dict[str, Any]) -> None:
        super().__init__(message)
        self.last_check = last_check


class SelectorAmbiguousError(RuntimeError):
    """selector が複数 widget にマッチして disambiguate 不能なときに上がる例外。

    Worker 側 strict mode（ADR-0002 §8.2 / Roadmap）で複数候補が見つかったが
    `index` が明示されていない場合に検出する。auto-wait の poll を続けても
    結果は変わらない（時間が経っても 1 件に減らない）ので、`_wait_actionable`
    は早期 abort してこの例外を上げる。

    `last_check` には Worker 側の最終結果（`diagnostics.candidates` に
    上位候補の class / object_name / text を含む）が入っているので、
    selector を直すヒントになる。
    """

    def __init__(self, message: str, *, last_check: dict[str, Any]) -> None:
        super().__init__(message)
        self.last_check = last_check


def _answer_within(timeout_s: float | None) -> dict[str, Any]:
    """client に渡す ``timeout_s``。省いたときは渡さず、client の既定に任せる。"""
    return {} if timeout_s is None else {"timeout_s": timeout_s}


def _partly_done(result: dict[str, Any]) -> bool:
    """断られた操作が、その前に何かを実行していたか。試し直すと 2 回することになる。

    - ``keys_sent``: 打ち終えたキーの数（``press`` / ``press_sequentially``）
    - ``clicks_sent``: 押し終えた数（1 度で決まらないチェックなど）
    - ``prior_value`` と ``value_after``: 値の操作が読み直した値。違えば、もう変わっている
    """
    if result.get("keys_sent") or result.get("clicks_sent"):
        return True
    return (
        "prior_value" in result
        and "value_after" in result
        and result["prior_value"] != result["value_after"]
    )


def _diagnostics_reason(check_result: dict[str, Any]) -> str | None:
    """`check_actionability` 結果から `diagnostics.reason` を取り出す薄いアクセサ。

    結果の形は ``{... "diagnostics": {"reason": ..., ...}}``。diagnostics 自体が
    None や非 dict のケースもあり得るので防御的に取り出す。
    """
    diag = check_result.get("diagnostics")
    if not isinstance(diag, dict):
        return None
    reason = diag.get("reason")
    return reason if isinstance(reason, str) else None


class Locator:
    """ADR-0002 §11 Locator。selector を保持して操作のたびに再解決する。

    `E2EAutomationClient.locator(selector)` から生成する。直接 `__init__`
    を呼んでもよいが、通常はクライアント経由が推奨。

    state を持たないので同じ Locator を複数テストで使い回しても安全。

    selector の書き間違い（知らないキー・``scope``・正規表現など）は、作るときに
    ``InvalidSelectorError``（``ValueError``）にする。待っても直らないため。

    Locator chain (Playwright 流):
        ``form = qgis.locator({"object_name": "login_form"})`` のような親 Locator
        を作った後、``form.locator({"object_name": "username"})`` で子 Locator を
        作ると、操作時に ``_scope_chain`` 経由で「親 widget 内で子 selector を
        探す」セマンティクスになる。Worker 側でも同 selector 仕様を解釈する
        （ADR-0002 §8 / Roadmap "Locator chain"）。
    """

    def __init__(
        self,
        client: E2EAutomationClient,
        selector: dict[str, Any],
        *,
        instance: str | None = None,
        default_timeout_s: float = _DEFAULT_TIMEOUT_S,
        poll_interval_s: float = _DEFAULT_POLL_INTERVAL_S,
        stable: bool = False,
        _parent_chain: list[dict[str, Any]] | None = None,
    ) -> None:
        check_selector(selector)
        self._client = client
        self._selector = dict(selector)  # 防御的コピー
        self._instance = instance
        self._default_timeout_s = default_timeout_s
        self._poll_interval_s = poll_interval_s
        # ADR-0002 §8.3 stable check: 直前 2 回 ``check_actionability`` の geometry
        # が一致するまで待つ（アニメ中操作の吸収）。opt-in なのは普通の widget では
        # 1 回目で stable な前提で、無駄に 1 RTT 増やしたくないため。
        self._stable = bool(stable)
        # Locator chain: 外側 → 内側 の親 selector list（leaf を除く）。
        # `locator(child)` で 1 段ずつ伸びる。
        self._parent_chain: list[dict[str, Any]] = (
            [dict(s) for s in _parent_chain] if _parent_chain else []
        )

    # ------------------------------------------------------------
    # Chain 構築
    # ------------------------------------------------------------

    def locator(self, selector: dict[str, Any]) -> Locator:
        """子 Locator を返す（Playwright 流の chain）。

        親 Locator の selector + _parent_chain を引き継いで、与えられた
        ``selector`` を新しい leaf にする。state を持たない不変オブジェクトとして
        運用するため、self は変更しない。

        Example:
            >>> form = qgis.locator({"object_name": "login_form"})
            >>> input = form.locator({"object_name": "username"})
            >>> input.fill("alice")
            # 内部で {"object_name": "username", "_scope_chain": [{"object_name": "login_form"}]}
            # を Worker に送る。
        """
        new_chain = self._parent_chain + [self._selector]
        return Locator(
            self._client,
            selector,
            instance=self._instance,
            default_timeout_s=self._default_timeout_s,
            poll_interval_s=self._poll_interval_s,
            stable=self._stable,
            _parent_chain=new_chain,
        )

    def _effective_selector(self) -> dict[str, Any]:
        """Worker に渡す selector を組み立てる。chain があれば ``_scope_chain`` 付き。"""
        if not self._parent_chain:
            return dict(self._selector)
        return {**self._selector, "_scope_chain": [dict(s) for s in self._parent_chain]}

    # ------------------------------------------------------------
    # 操作系（auto-wait 内蔵）
    # ------------------------------------------------------------

    def click(
        self,
        *,
        timeout_s: float | None = None,
        wait: bool = True,
        kind: str = "left",
        cell: dict[str, Any] | int | None = None,
    ) -> dict[str, Any]:
        """actionable になるまで待ってから click。

        ``editable`` は要求しない。表示専用 (readOnly な) widget でも click は
        可能なため。

        ``wait=False`` は click を QGIS 側に積んですぐ返す（#21）。押すと
        ``exec()`` の確認を出すボタンは、確認が閉じるまで click が返らないので、
        dialog handler（``action="button"``）と組み合わせる。他の操作の
        ``wait`` も同じ意味。

        ``kind="right"`` は右クリック、``cell`` は表・ツリー・リストの行
        （``{"row": N}`` か ``{"text": セルの文字, "column": 見出し}``、#24。ツリーの
        子の行は ``{"path": ["グループ", "レイヤ"]}``、#30）。
        ダブルクリックは :meth:`dblclick`。

        既定の左クリックは部品自身の ``click()`` で押す（コンボは一覧を開くだけ。
        項目を選ぶのは :meth:`select`）。``click()`` を持たない独自の部品は、人と同じく
        中心へのマウスで押す（その点に別の部品が重なっていれば ``point_covered``）。

        押せなければ ``WidgetOperationError``（#23）。
        """
        return self._act(
            lambda: self._client.click_widget(
                self._effective_selector(), wait=wait, kind=kind, cell=cell, instance=self._instance
            ),
            timeout_s=timeout_s,
            operation="click",
        )

    def dblclick(
        self,
        *,
        timeout_s: float | None = None,
        wait: bool = True,
        cell: dict[str, Any] | int | None = None,
    ) -> dict[str, Any]:
        """actionable になるまで待ってからダブルクリック（``click(kind="double")``）。

        表・ツリーなら ``cell`` で行を指す。最初の押しで行が選ばれ、
        ``doubleClicked`` / ``cellDoubleClicked`` が出る（#24）。
        """
        return self.click(timeout_s=timeout_s, wait=wait, kind="double", cell=cell)

    def read_rows(
        self,
        *,
        start: int = 0,
        max_rows: int | None = None,
        path: list[str | int] | None = None,
        role: str | int = "display",
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """見えるまで待ってから、表・ツリー・リストの行を上限なしに読む（#36）。

        snapshot は 100 行で打ち切るので、大きな表（属性テーブルなど）の中身はこれで読む::

            rows = qgis.locator({"object_name": "attributeTable"}).read_rows()["rows"]
            ids = qgis.locator(table).read_rows(role="user")["rows"]       # 行に持たせた ID
            checks = layers.read_rows(path=["道路"], role="check")["rows"]  # ツリーの段の子

        無効な（灰色の）表も読める。値は ``role`` で選ぶ（``"display"`` / ``"edit"`` /
        ``"user"`` / ``"check"`` / ``"tooltip"`` か Qt のロールの番号）。
        """
        self._wait_visible(timeout_s=timeout_s)
        return self._client.read_rows(
            self._effective_selector(),
            start=start,
            max_rows=max_rows,
            path=path,
            role=role,
            instance=self._instance,
        )

    def _wait_visible(self, *, timeout_s: float | None) -> None:
        """見えるまで待つ（無効でもよい読み取り用）。曖昧なら即座に失敗。"""
        effective_timeout = self._default_timeout_s if timeout_s is None else float(timeout_s)
        deadline = Deadline(effective_timeout)
        last: dict[str, Any] = {}
        for _ in deadline.polls(self._poll_interval_s):
            try:
                last = ask(lambda wait: self._check_actionability(timeout_s=wait), deadline)
            except NoAnswerError as exc:
                raise TimeoutError(f"Widget {self._selector!r} not visible: {exc}") from exc
            if last.get("exists") and last.get("visible"):
                return
            self._abort_if_ambiguous(last)
        raise TimeoutError(
            f"Widget {self._selector!r} not visible within {effective_timeout}s: {last!r}"
        )

    def close(self, *, timeout_s: float | None = None, wait: bool = True) -> dict[str, Any]:
        """actionable になるまで待ってから、この widget の窓を × と同じく閉じる（#34）。

        ``closeEvent`` が走る（``QDialog`` なら ``reject()`` 相当）。閉じるのを断った窓は
        戻り値が ``closed: False``。閉じるときに確認を出す窓は ``wait=False``::

            qgis.locator({"scope": "any", "title": "属性"}).close()
        """
        return self._act(
            lambda: self._client.close_widget(
                self._effective_selector(), wait=wait, instance=self._instance
            ),
            timeout_s=timeout_s,
            operation="close",
        )

    def fill(
        self,
        value: Any,
        *,
        timeout_s: float | None = None,
        wait: bool = True,
        verify: bool = True,
        commit: bool = True,
    ) -> dict[str, Any]:
        """人と同じく入力欄に打ち、欄を離れる（ADR-0007 D1 の人の操作の段、D4）。

        入力欄・スピンボックス・日付・時刻・``QgsFileWidget`` が相手。見えて、モーダルに
        覆われず、有効で、読み取り専用でなくなるまで待つ。ほかの部品は
        ``WidgetOperationError``（``wrong_method``、hint に合うメソッド）。
        テストの前提の値を入れるだけなら :meth:`set_value`。

        人が欄を押して全体を選んで打ち、欄を離れたのと同じ合図が出る（``textEdited``、
        離れたときの ``editingFinished``。``keyboardTracking`` が off のスピンボックスにも
        値が入る）。Playwright の ``fill`` と違い、既定で欄を離れる。``commit=False`` は
        欄に残る（補完の候補を見る、``press("Enter")`` で確定する など）。離れるには
        :meth:`blur`。途中の入力（validator が「途中」と見る文字）は
        ``input_not_acceptable``、表示の書式で表せない日付などは ``no_user_path``。

        入れたあとに値を読み直し、頼んだ値と違えば（validator が受け付けない、
        ``maxLength`` で切れた）``WidgetOperationError``（#23）。``verify=False`` で比べない。
        ``commit=False`` で読み直すのは欄の文字。
        ほかの値の操作（``select`` / ``check`` / ``uncheck`` / ``set_value``）も同じ。
        """
        return self._act(
            lambda: self._client.fill(
                self._effective_selector(),
                value,
                wait=wait,
                verify=verify,
                commit=commit,
                instance=self._instance,
            ),
            timeout_s=timeout_s,
            operation="fill",
        )

    def press(
        self,
        key: str,
        *,
        modifiers: Sequence[str] | None = None,
        timeout_s: float | None = None,
        wait: bool = True,
    ) -> dict[str, Any]:
        """この部品でキーを押す（ADR-0007 D6 の生の入力の段。Playwright の ``press``）。

        人と同じく、まずこの部品を押して窓をアクティブにし、フォーカスを移してから、
        フォーカスのある部品にキーを送る（press と release）。見えて、モーダルに覆われず、
        有効になるまで待つ。``key`` は Qt のキーの名前（``"Enter"`` / ``"Escape"`` /
        ``"Tab"`` / ``"F2"`` など）か 1 文字、``modifiers`` は ``["ctrl", "shift"]`` など::

            field.fill("draft", commit=False)
            field.press("Enter")  # 欄に残ってから Enter で確定する

        押したあともフォーカスはこの部品に残る（人がキーを押したあとと同じ）。
        """
        return self._act(
            lambda: self._client.press_key(
                key,
                modifiers=modifiers,
                target=self._effective_selector(),
                wait=wait,
                instance=self._instance,
            ),
            timeout_s=timeout_s,
            operation="press",
        )

    def press_sequentially(
        self, text: str, *, timeout_s: float | None = None, wait: bool = True
    ) -> dict[str, Any]:
        """この部品に、1 文字ずつキーで打つ（Playwright の ``press_sequentially``）。

        押し方と待つ条件は :meth:`press` と同じ。キーのイベントでしか動かない処理
        （インラインの補完、打つたびに絞り込む一覧など）を試すとき用。値を入れるだけ
        なら :meth:`fill` の方が確か（欄を離れて確定もする）。

        途中で打てなくなったら（モーダルが開いた など）、打ち直さずに
        ``WidgetOperationError``。``result["keys_sent"]`` が打ち終えた数。
        """
        return self._act(
            lambda: self._client.press_key(
                text=text,
                target=self._effective_selector(),
                wait=wait,
                instance=self._instance,
            ),
            timeout_s=timeout_s,
            operation="press",
        )

    def blur(self, *, timeout_s: float | None = None) -> dict[str, Any]:
        """欄を離れる（``fill(commit=False)`` のあと、ADR-0007 D4）。

        :meth:`fill` の確定と同じく、補完の一覧を閉じてから離れる。フォーカスがこの部品の
        中に無ければ何もしない（戻り値の ``left`` が False）。途中の入力なら
        ``WidgetOperationError``（``input_not_acceptable``）。部品が 1 つに決まるまで待つ。
        """
        return self._act(
            lambda: self._client.blur(self._effective_selector(), instance=self._instance),
            timeout_s=timeout_s,
            operation="blur",
        )

    def select(
        self,
        value: Any,
        *,
        timeout_s: float | None = None,
        wait: bool = True,
        verify: bool = True,
    ) -> dict[str, Any]:
        """コンボの項目・タブ・表やツリーやリストの行を選ぶ（人の操作の段）。

        値はコンボなら項目の文字か番号、タブなら名前か番号、行なら番号か
        ``{"text": セルの文字, "column": 見出し}``（ツリーの子の行は ``{"path": [...]}``）。
        ほかの部品は ``wrong_method``。待つ条件は :meth:`fill` と同じ。

        人と同じ道で選ぶ：コンボは一覧を開いて項目に Return（``activated`` が出る）、
        タブはタブバーのその位置、行はセルの位置にマウス（``clicked`` が出る）。無効・
        隠れた項目やタブは選べるようになるまで待つ（``item_disabled`` / ``item_hidden``）。
        ``QgsCheckableComboBox`` は ``no_user_path``（前提なら :meth:`set_value`）。
        """
        return self._act(
            lambda: self._client.select(
                self._effective_selector(), value, wait=wait, verify=verify, instance=self._instance
            ),
            timeout_s=timeout_s,
            operation="select",
        )

    def check(
        self,
        *,
        timeout_s: float | None = None,
        wait: bool = True,
        verify: bool = True,
        cell: dict[str, Any] | int | None = None,
    ) -> dict[str, Any]:
        """チェックボックス・ラジオボタン・チェックの付く ``QGroupBox`` のチェックを付ける。

        ``cell`` を渡すと、表・ツリー・リストのその行のチェックを付ける（``cell`` の
        形は :meth:`click` と同じ）。QGIS のレイヤツリーの凡例の分類も指せる::

            tree.check(cell={"path": ["条件", "道路", "国道"]})
            layers.uncheck(cell={"path": ["roads", "primary"]})  # レイヤの下の分類

        人がそのチェックを押せる行（項目が有効で、チェックできる）だけで、押せなければ
        ``WidgetOperationError``（``cell_not_checkable`` / ``cell_disabled`` など）。
        畳まれた段は開く。チェックできない部品は ``wrong_method``。

        人と同じく押す（``clicked`` が出る。行はチェックの印の位置にマウス）。
        すでに付いていれば何もしない（Playwright と同じ）。
        """
        return self._act(
            lambda: self._client.check(
                self._effective_selector(),
                wait=wait,
                verify=verify,
                cell=cell,
                instance=self._instance,
            ),
            timeout_s=timeout_s,
            operation="check",
        )

    def uncheck(
        self,
        *,
        timeout_s: float | None = None,
        wait: bool = True,
        verify: bool = True,
        cell: dict[str, Any] | int | None = None,
    ) -> dict[str, Any]:
        """チェックを外す（人の操作の段）。

        グループの中で排他のラジオボタンは、外せないので ``WidgetOperationError``。
        ``cell`` は :meth:`check` と同じ。
        """
        return self._act(
            lambda: self._client.uncheck(
                self._effective_selector(),
                wait=wait,
                verify=verify,
                cell=cell,
                instance=self._instance,
            ),
            timeout_s=timeout_s,
            operation="uncheck",
        )

    def set_value(
        self,
        value: Any,
        *,
        timeout_s: float | None = None,
        wait: bool = True,
        verify: bool = True,
        cell: dict[str, Any] | int | None = None,
    ) -> dict[str, Any]:
        """プログラムから値を入れる（状況作りの段。テストの前提を作るとき専用）。

        部品の setter を呼ぶ。人の操作の合図は出ず、アプリは人が操作したときのようには
        反応しない。試したい振る舞いは :meth:`fill` / :meth:`select` / :meth:`check` で。
        入力欄の ``isModified()`` は False になり、元に戻す履歴は消える（setter と同じ）。

        見えることは待たない（見えていないタブの欄にも入れられる）。待つのは、selector が
        1 つに決まり、有効で、読み取り専用でないことだけ。値の形・``cell`` は
        ``fill`` / ``select`` / ``check`` と同じで、部品の種類から入れ方を決める
        （チェックボックスは ``True`` / ``False``、``cell`` の行のチェックも同じ）。
        """
        return self._act(
            lambda: self._client.set_value(
                self._effective_selector(),
                value,
                wait=wait,
                verify=verify,
                cell=cell,
                instance=self._instance,
            ),
            timeout_s=timeout_s,
            operation="set_value",
        )

    # ------------------------------------------------------------
    # 即時状態チェック（wait なし）
    # ------------------------------------------------------------

    def exists(self) -> bool:
        """selector に該当する widget が現在存在するか（wait なし）。"""
        return bool(self._check_actionability().get("exists", False))

    def is_visible(self) -> bool:
        """selector が指す widget が現在 visible か（wait なし）。"""
        return bool(self._check_actionability().get("visible", False))

    def is_enabled(self) -> bool:
        """selector が指す widget が現在 enabled か（wait なし）。"""
        return bool(self._check_actionability().get("enabled", False))

    def count(self) -> int:
        """selector に当たる**見えている** widget の数を、待たずに 1 回だけ数える（#41）。

        当たらなければ 0。2 件以上でも曖昧さのエラーにしない（数えるのが目的なので）。
        数え方は ``expect(locator).to_have_count(n)`` と同じで、``index`` は無視し、
        見えていない widget は数えない（数えるなら ``attr={"visible": False}`` などで
        明示する）。``to_have_count`` はこれを数が合うまで繰り返し呼ぶ。
        既定の ``scope`` で前に出ている窓に 1 つも無ければ、ほかの見えている窓から数える。
        """
        return self._count()

    def _count(self, *, timeout_s: float | None = None) -> int:
        """:meth:`count` の中身。``timeout_s`` は QGIS の応答を待つ秒数（省くと 30 秒）。"""
        selector = count_selector(self._effective_selector())
        check = self._client.check_actionability(
            selector, instance=self._instance, **_answer_within(timeout_s)
        )
        return count_from_check(check)

    # ------------------------------------------------------------
    # snapshot / 値取得
    # ------------------------------------------------------------

    def snapshot(self) -> dict[str, Any] | None:
        """`snapshot_ui(include_main_window=True)` から selector に最初に
        マッチする node 辞書を返す。見つからなければ None。
        """
        return self._snapshot()

    def _snapshot(self, *, timeout_s: float | None = None) -> dict[str, Any] | None:
        """:meth:`snapshot` の中身。``timeout_s`` は QGIS の応答を待つ秒数（省くと 30 秒）。"""
        snap = self._client.snapshot_ui(
            include_main_window=True, instance=self._instance, **_answer_within(timeout_s)
        )
        return find_in_snapshot(snap, self._effective_selector())

    def get_text(self) -> str | None:
        """snapshot から `text` フィールドを取得（QPushButton / QLabel / QLineEdit
        等で `_fill_*` が埋めるフィールド）。
        """
        node = self.snapshot()
        if node is None:
            return None
        text = node.get("text")
        return text if isinstance(text, str) else None

    def get_value(self) -> Any:
        """widget 種別ごとの「現在値」を snapshot から推定して返す。

        - QLineEdit / QTextEdit / QPlainTextEdit / QLabel: `text`
        - QSpinBox / QDoubleSpinBox: `value`
        - QCheckBox / QRadioButton / 押下式ボタン: `checked`
        - QComboBox: `current_text`
        - QTabWidget: `current_index`

        該当フィールドが無ければ None。
        """
        return node_value(self.snapshot())

    # ------------------------------------------------------------
    # internal: auto-wait
    # ------------------------------------------------------------

    def _check_actionability(
        self, operation: str | None = None, *, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """Worker 側 `qgis_check_actionability` を 1 回呼んで結果をそのまま返す。

        chain がある場合は ``_scope_chain`` 付きの effective selector を送る。
        Worker 側の `find_widget` が chain を解決した後の widget に対する
        actionability を返す。``operation`` を渡すと、``actionable`` はその操作の
        条件（Worker が操作の直前に確かめるのと同じ）で決まる。``timeout_s`` は QGIS の
        応答を待つ秒数（省くと 30 秒）。
        """
        options: dict[str, Any] = _answer_within(timeout_s)
        if operation is not None:
            options["operation"] = operation
        result = self._client.check_actionability(
            self._effective_selector(), instance=self._instance, **options
        )
        raise_if_invalid(result)
        return result

    def _act(
        self,
        call: Callable[[], dict[str, Any]],
        *,
        timeout_s: float | None,
        operation: str,
    ) -> dict[str, Any]:
        """``operation`` ができるまで待って ``call`` を呼ぶ。待てば直る理由で断られたら試し直す。

        Worker は操作の直前に確かめ直すので、待ち終えてから呼ぶまでの間に状態が
        変わると断られる（ADR-0007 D2.5）。理由が ``RETRYABLE_ERRORS`` なら、残りの
        時間で待ち直してもう一度呼ぶ。直らない理由と時間切れ、途中まで実行されたもの
        （:func:`_partly_done`）は、その ``WidgetOperationError`` をそのまま上げる。
        """
        effective_timeout = self._default_timeout_s if timeout_s is None else float(timeout_s)
        deadline = Deadline(effective_timeout)
        refused: WidgetOperationError | None = None
        for last_try in deadline.polls(self._poll_interval_s):
            try:
                self._wait_actionable(timeout_s=deadline.remaining(), operation=operation)
            except WidgetNotActionableError as exc:
                if refused is not None and exc.last_check.get("actionable"):
                    raise refused from None  # 断られた理由の方が役に立つ
                raise
            try:
                return call()
            except WidgetOperationError as exc:
                if last_try or exc.error not in RETRYABLE_ERRORS or _partly_done(exc.result):
                    raise
                refused = exc
                logger.debug("Worker refused (%s); waiting again: %s", exc.error, self._selector)
        raise RuntimeError("unreachable")  # pragma: no cover

    def _wait_actionable(
        self,
        *,
        timeout_s: float | None,
        operation: str,
    ) -> dict[str, Any]:
        """``operation`` で `actionable=True` になるまで poll。timeout 時は例外。

        最初の 1 回は即時評価（既に actionable なら 0 RTT で返す、§8.3）。

        Selector が複数 widget にマッチした場合（`reason="selector_ambiguous"`）
        は poll を続けても結果が改善しないので、即座に
        :class:`SelectorAmbiguousError` を上げて abort する（ADR-0002 §8.2
        strict mode）。

        何を待つかは Worker が ``operation`` ごとに決める（Worker が操作の直前に確かめる
        のと同じ条件、ADR-0007 D2.4）。値の操作は読み取り専用でないことも、``set_value``
        は見えることを要らない（D5）。
        """
        effective_timeout = self._default_timeout_s if timeout_s is None else float(timeout_s)
        deadline = Deadline(effective_timeout)
        last: dict[str, Any] = {}
        # stable check 用の前回 geometry。actionable が崩れたら reset。
        prev_geometry: dict[str, Any] | None = None

        def _ready(result: dict[str, Any]) -> bool:
            nonlocal prev_geometry
            if not result.get("actionable"):
                # actionable でなくなったら stable の積み立てもリセット。
                prev_geometry = None
                return False
            if not self._stable:
                return True
            # ADR-0002 §8.3 stable check: 直前 1 回と geometry が一致したら ready。
            # 初回は prev_geometry=None なので必ず False を返し、最低 2 RTT で
            # アニメ中の widget を吸収する。
            cur_geometry = result.get("geometry")
            if prev_geometry is not None and cur_geometry == prev_geometry:
                return True
            prev_geometry = cur_geometry
            return False

        for _ in deadline.polls(self._poll_interval_s):
            try:
                last = ask(
                    lambda wait: self._check_actionability(operation, timeout_s=wait), deadline
                )
            except NoAnswerError as exc:
                raise WidgetNotActionableError(
                    f"Could not tell whether widget {self._selector!r} is ready for "
                    f"{operation}: {exc}",
                    last_check=last,
                ) from exc
            if _ready(last):
                return last
            self._abort_if_ambiguous(last)

        logger.warning(
            "Widget not actionable within %.2fs: selector=%s last=%s",
            effective_timeout,
            self._selector,
            last,
        )
        raise WidgetNotActionableError(
            f"Widget {self._selector!r} did not become actionable for {operation} within "
            f"{effective_timeout}s (last check: "
            f"exists={last.get('exists')} visible={last.get('visible')} "
            f"enabled={last.get('enabled')} not_covered={last.get('not_covered')} "
            f"editable={last.get('editable')})",
            last_check=last,
        )

    def _abort_if_ambiguous(self, check_result: dict[str, Any]) -> None:
        """selector_ambiguous なら poll を継続せず即例外を上げる。

        timeout を待つ意味がない（時間が経っても候補数は減らない、selector を
        直すしかない）ため早期 abort。診断バンドルに `last_check` をそのまま
        載せられるよう、Worker 側の上位候補 (`diagnostics.candidates`) を保持。
        """
        if _diagnostics_reason(check_result) != "selector_ambiguous":
            return
        diag = check_result.get("diagnostics", {})
        match_count = diag.get("match_count")
        candidates = diag.get("candidates", [])
        # 例外メッセージには上位 3 件の (class, object_name) を埋めて即読み取れるようにする
        preview = ", ".join(
            f"{c.get('class')}(objectName={c.get('object_name')!r})" for c in candidates[:3]
        )
        logger.warning(
            "Selector ambiguous: selector=%s match_count=%s preview=%s",
            self._selector,
            match_count,
            preview,
        )
        raise SelectorAmbiguousError(
            f"Selector {self._selector!r} matched {match_count} widgets. "
            f"Top candidates: [{preview}]. "
            f"Add 'index' to disambiguate, or refine the selector "
            f"(e.g. add 'object_name' / 'root_object_name' / 'scope').",
            last_check=check_result,
        )
