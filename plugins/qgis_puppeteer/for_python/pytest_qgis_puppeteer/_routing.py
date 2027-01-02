"""pytest の側から QGIS に聞く宛先と、テストごとの宛先の切り替え。

- `Routes`: fixture が ``use_instance`` で変えた宛先を覚える。テストには、そのテストが
  引数に書いた fixture の宛先だけを効かせる（module の fixture の宛先が、それを使わない
  ほかのテストに漏れないように）
- `qgis_targets`: 未捕捉例外・メッセージ・残った状態・診断バンドルを、どの QGIS に
  聞くか
- `quick_calls`: その問い合わせを短い時間で打ち切り、1 度応答しなかった QGIS には聞かない
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from qgis_puppeteer.hub_state import select_by_selector
from qgis_puppeteer.protocol import error_code_value

logger = logging.getLogger("pytest_qgis_puppeteer._routing")

# テストの前後の問い合わせを待つ秒数。1 つのテストで合わせて FIRST_QUERY_TIMEOUT_S までは
# 待つ（テストのあと少しの間だけ塞がる QGIS の例外を、見落とさないように）。それを使い
# 切ったら QUERY_TIMEOUT_S ずつで諦める（固まった QGIS を、問い合わせのたびに長く待たない）
FIRST_QUERY_TIMEOUT_S = 30.0
QUERY_TIMEOUT_S = 10.0

# 応答しなかった QGIS に、それでも送っておくもの（自動応答の取り消し）を待つ秒数
INSIST_TIMEOUT_S = 3.0

# QGIS の側でも待つ（描き終わりを 10 秒まで）コマンドと、その上限。時間切れになっても、
# QGIS が応答しないとは限らない
_WAITING_COMMANDS = {"qgis_screenshot": 30.0}


# ============================================================
# テストごとの宛先
# ============================================================

# 起こし直した session の QGIS（前の instance_id → 今の instance_id）
_replaced: dict[str, str] = {}


def note_replaced(old: str, new: str) -> None:
    """session の QGIS を起こし直した。前の instance_id に戻すところを、新しい方にする。"""
    for name, current in list(_replaced.items()):
        if current == old:
            _replaced[name] = new
    _replaced[old] = new
    _replaced.pop(new, None)


def usable(instance: str | None) -> str | None:
    """``instance`` を止めていれば、起こし直した QGIS の instance_id（無ければ None）。"""
    from pytest_qgis_puppeteer.spawn import was_stopped

    if instance is None or not was_stopped(instance):
        return instance
    current = _replaced.get(instance)
    return current if current is not None and not was_stopped(current) else None


def get_default(client: Any) -> str | None:
    getter = getattr(client, "get_default_instance", None)
    return getter() if getter is not None else None


@dataclass
class _Route:
    """fixture が ``use_instance`` で決めた宛先。"""

    fixture: Any
    name: str
    instance: str | None
    before: str | None


class Routes:
    """session の client の宛先を変えた fixture のうち、まだ片付けていないもの。"""

    def __init__(self) -> None:
        # automation_client fixture の値。override されたものも同じ
        self.client: Any = None
        self._client_fixture: Any = None
        self._active: list[_Route] = []

    def set_client(self, fixture: Any, client: Any) -> None:
        self.client = client if hasattr(client, "use_instance") else None
        self._client_fixture = fixture

    def note_setup(self, fixture: Any, name: str, before: str | None) -> None:
        """``fixture`` の準備が宛先を ``before`` から変えていたら覚える。"""
        now = get_default(self.client)
        if now == before:
            return
        self._active.append(_Route(fixture=fixture, name=name, instance=now, before=before))

    def note_finished(self, fixture: Any) -> None:
        """``fixture`` が片付いた。宛先を戻していなければ戻す。"""
        if fixture is self._client_fixture:
            self.client = self._client_fixture = None
            self._active.clear()
            return
        for route in [r for r in self._active if r.fixture is fixture]:
            self._active.remove(route)
            if self.client is not None and get_default(self.client) == route.instance:
                self.client.use_instance(usable(route.before))

    def requested(self, fixturenames: Iterable[str]) -> str | None:
        """テストが使う fixture の決めた宛先（2 つ以上なら、後に準備したもの）。"""
        names = set(fixturenames)
        for route in reversed(self._active):
            if route.name in names and usable(route.instance) is not None:
                return usable(route.instance)
        return None

    def for_test(self, fixturenames: Iterable[str]) -> str | None:
        """テストの始めの宛先。使っていない fixture の宛先は、その前の宛先に戻す。"""
        requested = self.requested(fixturenames)
        if requested is not None:
            return requested
        current = get_default(self.client)
        for route in reversed(self._active):
            if route.instance == current:
                current = route.before
        return usable(current)


# ============================================================
# 聞く宛先
# ============================================================


@dataclass(frozen=True)
class Target:
    """聞く宛先 1 つ。``instance`` が None なら client の今の宛先に任せる。"""

    instance: str | None
    # この宛先で聞ける QGIS の instance_id。分からなければ空
    names: frozenset[str] = frozenset()

    def options(self) -> dict[str, str]:
        return {} if self.instance is None else {"instance": self.instance}


@dataclass
class Targets:
    """聞く QGIS と、聞けない QGIS。"""

    # 最初のものが、client の今の宛先
    ask: list[Target] = field(default_factory=list)
    # Hub には居るが、応答が無いので聞かない QGIS
    unresponsive: set[str] = field(default_factory=set)
    infos: list[Any] | None = None

    def describe(self, instance: str | None) -> str:
        """メッセージに出す QGIS の名前（label があれば添える）。"""
        for info in self.infos or []:
            label = getattr(info, "label", None)
            if info.instance_id == instance and label and label != instance:
                return f"{instance} ({label})"
        return str(instance)


def list_instances_or_none(client: Any) -> list[Any] | None:
    try:
        return list(client.list_instances())
    except Exception:  # noqa: BLE001 - 一覧が無くても、宛先を決めずに聞ける
        logger.debug("list_instances() failed", exc_info=True)
        return None


def _resolve(instance: str, infos: list[Any]) -> str:
    """宛先（instance_id、label など）を instance_id にする。一覧に無ければそのまま。"""
    if any(info.instance_id == instance for info in infos):
        return instance
    try:
        found = select_by_selector(instance, infos)
    except Exception:  # noqa: BLE001 - 引けなければ、書かれたとおりに聞く
        return instance
    return found[0].instance_id if len(found) == 1 else instance


def qgis_targets(
    client: Any, *, exclude: Iterable[str] = (), answered: Iterable[str] = ()
) -> Targets:
    """テストの前後に聞く QGIS を決める。

    ``client`` の今の宛先と、pytest の Hub につながっているほかの QGIS（session の
    もの、``spawn_qgis`` で起こしたもの）の全部。テストが ``instance=`` で操作した QGIS
    も見落とさないように。``exclude`` の QGIS（``fresh_qgis`` のテストでの session の
    QGIS）には聞かない。

    Hub の ``unresponsive`` の印は遅れて外れるので、長い操作が済んだばかりの QGIS にも
    付いている。今の宛先の QGIS と、このテストの呼び出しに答えた QGIS（``answered``）には、
    印があっても聞く。ほかの QGIS は、印があれば聞かない。
    """
    from pytest_qgis_puppeteer.spawn import was_stopped

    default = get_default(client)
    stopped = default is not None and was_stopped(default)
    infos = list_instances_or_none(client)
    if infos is None:
        # 一覧が読めない。聞けば、読めない理由が分かる
        if default is None or stopped:
            return Targets([Target(None)])
        return Targets([Target(default, frozenset({default}))])
    skipped = set(exclude)
    responsive = {i.instance_id: getattr(i, "state", "active") == "active" for i in infos}
    unresponsive = {name for name, ok in responsive.items() if not ok} - skipped
    others = {name for name, ok in responsive.items() if ok} - skipped
    recovered = {_resolve(name, infos) for name in answered} & unresponsive
    unresponsive -= recovered
    others |= recovered
    result = Targets(unresponsive=unresponsive, infos=infos)
    if default is None and len(infos) <= 1:
        result.ask.append(Target(None, frozenset(others | unresponsive)))
        unresponsive.clear()
        return result
    if default is not None and not stopped:
        name = _resolve(default, infos)
        result.ask.append(Target(name, frozenset({name})))
        others.discard(name)
        unresponsive.discard(name)
    result.ask += [Target(name, frozenset({name})) for name in sorted(others)]
    return result


# ============================================================
# 応答しない QGIS
# ============================================================


class QgisNotAnsweringError(TimeoutError):
    """このテストの中で 1 度応答しなかった QGIS なので、聞かなかった。"""


def unanswered_call(exc: BaseException | None) -> tuple[bool, str | None]:
    """QGIS が時間内に応答しなかった失敗か。

    Returns:
        (応答しなかったか, その呼び出しの宛先)。宛先が分からなければ None。
    """
    from pytest_qgis_puppeteer._report_secrets import exception_chain

    for error in exception_chain(exc):
        instance: str | None = None
        from_client = False
        tb = error.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            tb = tb.tb_next
            if frame.f_code.co_name != "call":
                continue
            module = frame.f_globals.get("__name__")
            if module == "pytest_qgis_puppeteer.automation_client":
                instance = frame.f_locals.get("effective_instance", instance)
            elif module == "qgis_puppeteer.client":
                from_client = True
        code = getattr(error, "code", None)
        if code is not None and error_code_value(code) == "instance_timeout":
            return True, instance
        # Hub も返事をしなかった。QGIS を待つ以外の TimeoutError（expect など）は数えない
        if from_client and isinstance(error, (TimeoutError, asyncio.TimeoutError)):
            return True, instance
    return False, None


class Silent:
    """このテストの中で、時間内に応答しなかった QGIS と、そのために待った時間。"""

    def __init__(self, before: Silent | None = None) -> None:
        self._names: set[str | None] = set()
        # 前のテストの終わりに応答しなかった QGIS。まだ固まっているかもしれないので、
        # テストのたびに長くは待たない
        self._doubtful: set[str | None] = (
            before._names | before._doubtful if before is not None else set()
        )
        self._waited = 0.0

    def add(self, name: str | None) -> None:
        self._names.add(name)

    def waited(self, seconds: float) -> None:
        """応答の無いまま ``seconds`` 待った。"""
        self._waited += seconds

    def answered(self, name: str | None) -> None:
        self._names.discard(name)
        self._doubtful.discard(name)

    def allow_again(self) -> None:
        """もう一度聞いてよい（待つのは短く）。"""
        self._doubtful |= self._names
        self._names.clear()

    def limit(self, name: str | None) -> float:
        """次の問い合わせを待つ秒数。"""
        if name in self._doubtful:
            return QUERY_TIMEOUT_S
        return max(QUERY_TIMEOUT_S, FIRST_QUERY_TIMEOUT_S - self._waited)

    def __contains__(self, name: str | None) -> bool:
        return name in self._names

    def covers(self, target: Target) -> bool:
        return target.instance in self._names or any(name in self._names for name in target.names)


@contextlib.contextmanager
def quick_calls(client: Any, silent: Silent, *, insist: bool = False) -> Iterator[None]:
    """この中の呼び出しは `Silent.limit` で打ち切り、応答しなかった QGIS には繰り返さない。

    ``insist`` なら、応答しなかった QGIS にも ``INSIST_TIMEOUT_S`` だけは待って送る。
    テストの操作ではないので、操作記録にも入れない。
    """
    from pytest_qgis_puppeteer.automation_client import E2EAutomationClient

    unrecorded = getattr(client, "unrecorded", contextlib.nullcontext)
    if not isinstance(client, E2EAutomationClient):
        with unrecorded():
            yield
        return
    original: Callable[..., Any] = client.call

    def call(
        command: str,
        params: dict[str, Any] | None = None,
        *,
        instance: str | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        name = instance if instance is not None else client.get_default_instance()
        if name in silent and not insist:
            raise QgisNotAnsweringError(
                f"QGIS {name or ''} did not answer an earlier command in this test".replace(
                    "  ", " "
                )
            )
        if timeout_s is None:
            limit = INSIST_TIMEOUT_S if name in silent else silent.limit(name)
            timeout_s = max(limit, _WAITING_COMMANDS.get(command, 0.0))
        try:
            result = original(command, params, instance=instance, timeout_s=timeout_s)
        except Exception as exc:
            if unanswered_call(exc)[0]:
                silent.waited(timeout_s)
                if command not in _WAITING_COMMANDS:
                    silent.add(name)
            raise
        silent.answered(name)
        return result

    saved = client.__dict__.get("call")
    client.__dict__["call"] = call
    try:
        with unrecorded():
            yield
    finally:
        if saved is None:
            del client.__dict__["call"]
        else:
            client.__dict__["call"] = saved
