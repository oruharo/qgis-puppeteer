"""パスワード欄に入れた値が、失敗の報告のどこにも出ない。

本物の ``E2EAutomationClient`` を使い、QGIS とのやり取りだけを代役にする。端末、
JUnit XML、診断バンドル（``traceback.txt``・``meta.json``・``actions.jsonl``）の全部を見る。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pytest_qgis_puppeteer._report_secrets import Secrets, mask_text

pytest_plugins = ["pytester"]

_CONFTEST = """
import asyncio
import os

import pytest
from pytest_qgis_puppeteer.automation_client import E2EAutomationClient
from qgis_puppeteer.client import AutomationClient, NotConnectedError
from qgis_puppeteer.protocol import Error, ErrorCode, Response

SECRET = os.environ["SRC_PW"]
HOW = os.environ["HOW"]


class Inner(AutomationClient):
    def __init__(self):
        super().__init__(hub_file="x")
        self._ws = object()

    async def list_instances(self):
        return []

    async def _send(self, msg):
        waiting = self._pending[msg.id]
        widget = {"class": "QLineEdit", "masked": True}
        if msg.command == "qgis_inspect_widget":
            flags = ("visible", "enabled", "not_covered", "editable", "actionable")
            result = {**dict.fromkeys(flags, True), "status": "found", "count": 1}
            result |= {"success": True, "geometry": None, "widget": widget}
            waiting.set_result(Response(id=msg.id, ok=True, result=result))
        elif not {"value", "text"} & set(msg.params):
            waiting.set_result(Response(id=msg.id, ok=True, result={"success": True}))
        elif HOW == "ok":
            result = {"success": True, "masked": True, "widget": widget}
            waiting.set_result(Response(id=msg.id, ok=True, result=result))
        elif HOW == "timeout":
            error = Error(code=ErrorCode.INSTANCE_TIMEOUT, message="no reply")
            waiting.set_result(Response(id=msg.id, ok=False, error=error))
        elif HOW == "interrupt":
            raise KeyboardInterrupt
        else:
            waiting.set_exception(NotConnectedError("connection lost"))


@pytest.fixture(scope="session")
def automation_client(action_recorder):
    client = E2EAutomationClient(hub_file="x")
    client._client = Inner()
    client._loop = asyncio.new_event_loop()
    client.set_recorder(action_recorder)
    yield client
    client._loop.close()
"""

_ACTIONS = {
    "locator-fill": "c.locator({'object_name': 'pw'}).fill(os.environ['SRC_PW'], timeout_s=0.1)",
    "client-fill": "c.fill({'object_name': 'pw'}, os.environ['SRC_PW'])",
    "set-value": "c.set_value({'object_name': 'pw'}, os.environ['SRC_PW'])",
    "press": "c.locator({'object_name': 'pw'}).press_sequentially(os.environ['SRC_PW'])",
    "call": "c.call('qgis_fill', {'selector': {}, 'value': os.environ['SRC_PW']})",
}

# 表示で形が変わる値: 引用符と円記号、日本語、長くて repr が途中で切られるもの
_SECRETS = {
    "plain": "RealPa55word",
    "quotes": 'it\'s\\a "Pa55"',
    "japanese": "ひみつの合言葉です",
    "long": "Start" + "x7" * 150 + "Finish",
    "short": "pw1",
}

_STYLES = {
    "default": [],
    "long": ["--tb=long", "-vv"],
    "locals": ["-l", "--tb=long"],
    "locals-vv": ["-l", "-vv"],
    "short-locals": ["-l", "--tb=short"],
    "native": ["--tb=native"],
    "full-trace": ["--full-trace", "-l"],
}


@pytest.fixture
def run(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("QPUPPETEER_E2E_USE_RUNNING_QGIS", raising=False)

    def _run(tests: str, secret: str, how: str, args: list[str], conftest: str = "") -> Any:
        monkeypatch.setenv("SRC_PW", secret)
        monkeypatch.setenv("HOW", how)
        monkeypatch.setenv("PYTHONUTF8", "1")  # 子の出力を pytester が UTF-8 で読む
        pytester.makeconftest(_CONFTEST + conftest)
        pytester.makepyfile("import os\nimport pytest\n" + tests)
        # Ctrl+C は、外側の pytest を止めないように別のプロセスで
        runner = pytester.runpytest_subprocess if how == "interrupt" else pytester.runpytest
        result = runner("-p", "no:cacheprovider", f"--junitxml={pytester.path / 'out.xml'}", *args)
        written = [p for p in pytester.path.rglob("*") if p.is_file()]
        texts = {
            str(p.relative_to(pytester.path)): p.read_text(encoding="utf-8", errors="replace")
            for p in written
            if p.suffix in (".xml", ".txt", ".json", ".jsonl", ".log")
        }
        texts["terminal"] = result.stdout.str() + result.stderr.str()
        return result, texts

    return _run


def _pieces(secret: str) -> list[str]:
    """出てはいけない文字。長い値は、切られて残った頭と尻も。"""
    if len(secret) > 100:
        return [secret[:8], secret[-8:]]
    return [secret, repr(secret)[1:-1]]


def _assert_hidden(texts: dict[str, str], secret: str) -> None:
    for name, text in texts.items():
        for piece in _pieces(secret):
            assert piece not in text, f"{name} shows {piece!r}"


@pytest.mark.parametrize("style", _STYLES)
@pytest.mark.parametrize("how", ["timeout", "lost"])
@pytest.mark.parametrize("secret", ["plain", "quotes", "long"])
def test_a_failed_fill_hides_the_value(run: Any, style: str, how: str, secret: str) -> None:
    value = _SECRETS[secret]
    result, texts = run(
        f"def test_login(automation_client):\n    c = automation_client\n"
        f"    {_ACTIONS['locator-fill']}\n",
        value,
        how,
        _STYLES[style],
    )
    result.assert_outcomes(failed=1)
    _assert_hidden(texts, value)
    assert any(name.endswith("traceback.txt") for name in texts)


@pytest.mark.parametrize("action", [a for a in _ACTIONS if a != "locator-fill"])
@pytest.mark.parametrize("secret", ["japanese", "short", "plain"])
def test_every_way_to_type_it(run: Any, action: str, secret: str) -> None:
    value = _SECRETS[secret]
    result, texts = run(
        f"def test_login(automation_client):\n    c = automation_client\n    {_ACTIONS[action]}\n",
        value,
        "timeout",
        ["-l", "-vv", "--tb=long"],
    )
    result.assert_outcomes(failed=1)
    _assert_hidden(texts, value)


@pytest.mark.parametrize("style", ["default", "full-trace"])
def test_interrupted_with_ctrl_c(run: Any, style: str) -> None:
    value = _SECRETS["plain"]
    result, texts = run(
        f"def test_login(automation_client):\n    c = automation_client\n"
        f"    {_ACTIONS['locator-fill']}\n",
        value,
        "interrupt",
        _STYLES[style],
    )
    assert result.ret == pytest.ExitCode.INTERRUPTED
    _assert_hidden(texts, value)


def test_a_failure_while_preparing_or_cleaning_up(run: Any) -> None:
    """fixture の準備・後片付けと、操作記録に残さない呼び出しでも同じ。"""
    value = _SECRETS["plain"]
    result, texts = run(
        f"""
@pytest.fixture
def logged_in(automation_client):
    c = automation_client
    with c.unrecorded():
        {_ACTIONS["client-fill"]}

@pytest.fixture
def cleaned(automation_client):
    yield
    c = automation_client
    {_ACTIONS["client-fill"]}

def test_setup(logged_in): pass

def test_teardown(cleaned): pass
""",
        value,
        "timeout",
        ["-l", "--tb=long", "-vv"],
    )
    result.assert_outcomes(passed=1, errors=2)
    _assert_hidden(texts, value)


def test_a_later_failure_hides_what_was_typed_before(run: Any) -> None:
    """入れるのには成功し、そのあとで落ちたとき（テストの変数に残っている）。"""
    value = _SECRETS["plain"]
    result, texts = run(
        """
def test_login(automation_client):
    password = os.environ["SRC_PW"]
    automation_client.fill({"object_name": "pw"}, password)
    assert automation_client is None
""",
        value,
        "ok",
        ["-l"],
    )
    result.assert_outcomes(failed=1)
    _assert_hidden(texts, value)


def test_the_expected_exception_of_an_xfail_hides_it_too(run: Any) -> None:
    value = _SECRETS["plain"]
    _, texts = run(
        f"@pytest.mark.xfail\ndef test_login(automation_client):\n    c = automation_client\n"
        f"    {_ACTIONS['client-fill']}\n",
        value,
        "timeout",
        ["-rx", "-l", "--tb=long"],
    )
    _assert_hidden(texts, value)


class TestSpawnEnvironment:
    def test_passwords_given_to_qgis_are_hidden_when_it_does_not_start(
        self, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SRC_PW", "RealPa55word")
        monkeypatch.setenv("PYTHONUTF8", "1")
        pytester.makepyfile(
            """
            import os
            import sys

            from pytest_qgis_puppeteer.spawn import spawn_qgis

            class Client:
                hub_file = "hub.json"
                def wait_for_ready(self, *a, **k): raise TimeoutError("not usable")
                def list_instances(self): return []

            def test_x():
                with spawn_qgis(
                    automation_client=Client(),
                    command=[sys.executable, "-c", ""],
                    env={"MYAPP_DB_PASSWORD": os.environ["SRC_PW"]},
                    register_timeout_s=1,
                ):
                    pass
            """
        )
        result = pytester.runpytest("-p", "no:cacheprovider", "-l", "-vv")
        result.assert_outcomes(failed=1)
        assert "RealPa55word" not in result.stdout.str()


class TestMaskText:
    def test_only_the_value_itself_is_hidden(self) -> None:
        assert (
            mask_text("'abc' abc {'k': 'abc'} 'abcd'", ["abc"]) == "'***' abc {'k': '***'} 'abcd'"
        )

    def test_a_longer_value_is_hidden_without_quotes_too(self) -> None:
        assert mask_text("typed RealPa55word.", ["RealPa55word"]) == "typed ***."

    def test_a_value_inside_another_goes_last(self) -> None:
        assert mask_text("'secret-long' 'secret'", ["secret", "secret-long"]) == "'***' '***'"

    def test_both_ends_of_a_shortened_value(self) -> None:
        text = "{'value': 'Hunter2Hun...nter2Hunter2', 'x': 1}"
        assert mask_text(text, ["Hunter2" * 20]) == "{'value': '***...***', 'x': 1}"

    def test_ordinary_text_with_an_ellipsis_is_left_alone(self) -> None:
        text = "waiting... 'done' ... s"
        assert mask_text(text, ["password1"]) == text

    def test_nothing_to_hide(self) -> None:
        assert mask_text("as it is", []) == "as it is"


def test_the_helper_module_finds_nothing_without_an_exception(tmp_path: Path) -> None:
    from pytest_qgis_puppeteer._report_secrets import secrets_in

    assert not secrets_in(None)


_QGIS_TEXT = """
LOGGED = {"seq": 1, "level": "critical", "source": "log"}
_send = Inner._send


async def _send_with_records(self, msg):
    password = os.environ["SRC_PW"]
    results = {
        "qgis_get_recent_exceptions": {
            "exceptions": [
                {"type": "ValueError", "message": "no login for " + password, "traceback": "tb"}
            ]
        },
        "qgis_get_recent_messages": {
            "messages": [{**LOGGED, "message": "no login for " + password}]
        },
        "qgis_get_leftover_state": {"success": True, "state": {"dialogs": []}},
        "qgis_snapshot_ui": {"windows": [{"title": "Login as " + password}]},
    }
    if STATE["typed"] and msg.command in results:
        result = results[msg.command]
        if msg.command == "qgis_get_leftover_state":
            window = {"class": "QDialog", "object_name": "", "title": password, "modal": False}
            result = {"success": True, "state": {"dialogs": [window]}}
        self._pending[msg.id].set_result(Response(id=msg.id, ok=True, result=result))
        return
    if msg.command == "qgis_get_leftover_state":
        result = results[msg.command]
        self._pending[msg.id].set_result(Response(id=msg.id, ok=True, result=result))
        return
    await _send(self, msg)
    STATE["typed"] |= msg.command == "qgis_fill"


STATE = {"typed": False}
Inner._send = _send_with_records
"""


@pytest.mark.parametrize("leftover", ["fail", "warn"])
def test_what_qgis_says_afterwards(run: Any, pytester: pytest.Pytester, leftover: str) -> None:
    """未捕捉例外・メッセージ・残った状態の文と、バンドルの全部のファイル。"""
    pytester.makeini(
        f"[pytest]\nqgis_fail_on_message_level = critical\nqgis_leftover_{leftover} = dialogs\n"
    )
    value = _SECRETS["plain"]
    result, texts = run(
        f"def test_login(automation_client):\n    c = automation_client\n"
        f"    {_ACTIONS['client-fill']}\n",
        value,
        "ok",
        [],
        conftest=_QGIS_TEXT,
    )
    assert result.parseoutcomes()["failed"] == 1
    _assert_hidden(texts, value)
    for name in ("uncaught_exceptions.json", "qgis_messages.jsonl", "snapshot_ui.json"):
        assert any(path.endswith(name) and "***" in text for path, text in texts.items()), name
    assert "left by the test" in texts["terminal"] or "left QGIS" in texts["terminal"]


def test_a_password_of_an_earlier_test_is_hidden_too(run: Any, pytester: pytest.Pytester) -> None:
    """起こしたままの QGIS のメッセージには、前のテストの分も残っている。"""
    pytester.makeini("[pytest]\nqgis_fail_on_uncaught_exception = false\n")
    value = _SECRETS["plain"]
    result, texts = run(
        f"def test_login(automation_client):\n    c = automation_client\n"
        f"    {_ACTIONS['client-fill']}\n\n"
        "def test_later(automation_client):\n    assert False\n",
        value,
        "ok",
        [],
        conftest=_QGIS_TEXT,
    )
    assert result.parseoutcomes() == {"passed": 1, "failed": 1}
    _assert_hidden(texts, value)
    assert any(p.endswith("qgis_messages.jsonl") and "***" in text for p, text in texts.items())


def test_a_password_field_seen_before_the_timeout(run: Any) -> None:
    """押せるかを見たときにパスワード欄だと分かっていれば、どの文からも消す。"""
    value = _SECRETS["plain"]
    _, texts = run(
        f"""
def test_login(automation_client):
    c = automation_client
    try:
        {_ACTIONS["locator-fill"]}
    except Exception:
        raise ValueError("could not log in with " + os.environ["SRC_PW"]) from None
""",
        value,
        "timeout",
        [],
    )
    _assert_hidden(texts, value)


class TestUnsureValue:
    """相手がパスワード欄だったか分からない値。ふつうの言葉のことが多い。"""

    SECRETS = Secrets(unsure={"points"})

    def test_ordinary_text_stays_readable(self) -> None:
        text = (
            "no widget {'object_name': 'points'} (C:/data/points/points.shp), "
            "assert 'points' == x, 'C:/data/po...oints.shp'"
        )
        assert self.SECRETS.mask(text) == text

    @pytest.mark.parametrize(
        "text",
        [
            "{'selector': {}, 'value': 'points'}",
            '{"value": "points"}',
            r"""'{\"text\": \"points\"}'""",
        ],
    )
    def test_arguments_sent_to_qgis(self, text: str) -> None:
        assert "points" not in self.SECRETS.mask(text)

    def test_shown_arguments_and_variables(self) -> None:
        mask = self.SECRETS.mask_values
        assert mask("value      = 'points'") == "value      = '***'"
        assert mask("path = 'C:/points/points.shp'") == "path = 'C:/points/points.shp'"
        assert mask("params = {'value': 'poi...'}") == "params = {'value': '***...'}"

    def test_known_wins(self) -> None:
        secrets = Secrets(unsure={"points"})
        secrets.add(Secrets(known={"points"}))
        assert secrets.mask("C:/data/points.shp") == "C:/data/***.shp"

    def test_json_stays_json(self) -> None:
        secrets = Secrets(known={"123456"}, unsure={"points"})
        value = {"pid": 123456, "title": "id 123456", "value": "points", "name": ["points", None]}
        assert secrets.mask_json(value) == {
            "pid": 123456,
            "title": "id ***",
            "value": "***",
            "name": ["points", None],
        }

    def test_the_selector_is_not_a_secret(self) -> None:
        from pytest_qgis_puppeteer._report_secrets import hidden_values

        params = {"selector": {"object_name": "layer"}, "value": "points"}
        found = hidden_values("qgis_fill", params, {"error": {"details": None}})
        assert (found.known, found.unsure) == (set(), {"points"})

    def test_a_missing_widget(self, run: Any) -> None:
        """部品が見つからないだけの失敗で、手がかりが読める。"""
        result, texts = run(
            """
def test_layer(automation_client):
    layer = "C:/data/points/points.shp"
    automation_client.fill({"object_name": "points_edit"}, os.environ["SRC_PW"])
""",
            "points",
            "timeout",
            ["-l"],
        )
        result.assert_outcomes(failed=1)
        assert "C:/data/points/points.shp" in texts["terminal"]
        assert "points_edit" in texts["terminal"]
        assert "'points'" not in texts["terminal"]


def test_a_very_long_value_does_not_take_long() -> None:
    import time

    secret = "ab " * 20000
    start = time.perf_counter()
    for secrets in (Secrets(known={secret}), Secrets(unsure={secret})):
        secrets.mask_values(f"x'{secret}'...'{secret}y")
    assert time.perf_counter() - start < 5
