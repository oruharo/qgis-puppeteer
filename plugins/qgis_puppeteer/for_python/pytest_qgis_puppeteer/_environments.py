"""Test Environments（partition モデル）の実装（ADR-0003 Phase 1 / 2）。

`qgis_environments.toml` をロードし、``--qgis-env=<name>`` CLI 指定 + ``@pytest.mark.qgis_env``
marker で「テスト群を env に partition する」仕組みを提供する。

Phase 1 のスコープ:

- ``qgis_environments.toml`` の TOML loader（``EnvironmentSpec`` への deserialize）
- ``--qgis-env=<single_name>`` CLI option の登録
- ``qgis_env`` marker の登録
- ``pytest_collection_modifyitems`` での marker フィルタ
- env 設定と既存 ``qgis_command`` / ``qgis_bin`` ini / CLI / 環境変数の優先順位解決
- artifacts 出力先の env 別切替（``outputs/<env_name>/``）

Phase 2 のスコープ（本モジュールに追加された pure 関数）:

- ``parse_env_arg``: ``--qgis-env`` の値を ``("none"|"single"|"multi"|"all", names)`` に正規化
- ``aggregate_exit_codes``: env ごとの pytest exit code を ADR-0003 §exit code 集約ルールに
  従って 1 つに丸める
- ``strip_env_args``: 子 invocation 用に argv から ``--qgis-env=...`` を削除

実際の dispatch（``pytest.main()`` の再帰呼び出し）は plugin.py 側で実装する。

詳細は ADR-0003（``docs/architecture/0003-test-environments.md``）参照。
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib  # type: ignore[unresolved-import]
else:
    import tomli as tomllib  # type: ignore[no-redef]

import pytest

logger = logging.getLogger("pytest_qgis_puppeteer._environments")

# `qgis_environments.toml` ファイル名のデフォルト探索順
DEFAULT_FILENAMES: tuple[str, ...] = (
    "qgis_environments.toml",
    "test_e2e/qgis_environments.toml",
)


# ============================================================
# データクラス
# ============================================================


@dataclass(frozen=True)
class EnvironmentSpec:
    """1 つの environment の起動構成。

    既存 plugin.py の ``_resolve_qgis_command`` / ``_resolve_qgis_args`` が解決する
    キーと semantic を揃える（ADR-0003）。
    """

    name: str
    description: str = ""
    qgis_bin: str | None = None
    # None は「書いていない」（ini の値を使う）。空は「引数なし」
    qgis_args: tuple[str, ...] | None = None
    qgis_command: tuple[str, ...] = ()
    qgis_python: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DefaultEnvironmentConfig:
    """``[default_environment]`` table の解析結果。

    Phase 1 の strategy:

    - ``"named"``: ``default_name`` 必須。marker 無しテストはこの env で走る。
    - ``"fail"``: marker 必須。marker 無しテストは error。
    """

    strategy: str = "named"
    default_name: str | None = None


@dataclass(frozen=True)
class EnvironmentsConfig:
    """``qgis_environments.toml`` 全体の解析結果。"""

    environments: tuple[EnvironmentSpec, ...]
    default: DefaultEnvironmentConfig

    def by_name(self, name: str) -> EnvironmentSpec | None:
        for env in self.environments:
            if env.name == name:
                return env
        return None


# ============================================================
# TOML ローダ
# ============================================================


def find_environments_toml(rootpath: Path) -> Path | None:
    """``rootpath`` 配下から ``qgis_environments.toml`` を探す（既定の探索順）。

    Phase 1 では単独ファイルのみサポート（``pyproject.toml`` インライン記法は
    Phase 2 以降）。
    """
    for relpath in DEFAULT_FILENAMES:
        candidate = rootpath / relpath
        if candidate.is_file():
            return candidate
    return None


def load_environments(toml_path: Path) -> EnvironmentsConfig:
    """``qgis_environments.toml`` をパースして ``EnvironmentsConfig`` に整形。

    形式は ADR-0003 §"環境定義（qgis_environments.toml）" を参照。

    Raises:
        ValueError: TOML の構造が不正、知らないキー、env 名重複、``strategy="named"`` で
            ``default_name`` 未指定 等。
    """
    raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    raw_envs = raw.get("environments")
    if not isinstance(raw_envs, list) or not raw_envs:
        raise ValueError(f"{toml_path}: '[[environments]]' table is missing or empty")
    _reject_unknown_keys(raw, _TOP_LEVEL_KEYS, where="the top level", toml_path=toml_path)

    parsed: list[EnvironmentSpec] = []
    seen_names: dict[str, EnvironmentSpec] = {}
    for i, item in enumerate(raw_envs):
        if not isinstance(item, dict):
            raise ValueError(f"{toml_path}: environments[{i}] must be a table")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{toml_path}: environments[{i}].name must be a non-empty string")
        if name in seen_names:
            raise ValueError(f"{toml_path}: duplicate environment name {name!r}")
        _reject_unknown_keys(
            item, _ENVIRONMENT_KEYS, where=f"environments[{i}] ({name!r})", toml_path=toml_path
        )

        # ADR-0003 Phase 4 §"`extends` による env 継承": forward reference 禁止
        # （topological order を強制する）。base が同 toml の前方に出ているはず。
        extends = item.get("extends")
        base_spec: EnvironmentSpec | None = None
        if extends is not None:
            if not isinstance(extends, str) or not extends:
                raise ValueError(
                    f"{toml_path}: environments[{i}].extends must be a non-empty string"
                )
            if extends == name:
                raise ValueError(f"{toml_path}: environments[{i}] cannot extend itself ({name!r})")
            if extends not in seen_names:
                raise ValueError(
                    f"{toml_path}: environments[{i}].extends={extends!r} must reference "
                    f"an environment defined earlier in the file"
                )
            base_spec = seen_names[extends]

        spec = _parse_environment_spec(item, toml_path=toml_path, index=i, base=base_spec)
        seen_names[name] = spec
        parsed.append(spec)

    raw_default = raw.get("default_environment")
    default = _parse_default_environment(raw_default, toml_path=toml_path)

    if default.strategy == "named":
        if default.default_name is None:
            raise ValueError(
                f"{toml_path}: [default_environment] strategy='named' requires 'default_name'"
            )
        if not any(env.name == default.default_name for env in parsed):
            raise ValueError(
                f"{toml_path}: [default_environment].default_name "
                f"{default.default_name!r} does not match any environment"
            )

    return EnvironmentsConfig(environments=tuple(parsed), default=default)


# qgis_environments.toml で使えるキー
_TOP_LEVEL_KEYS: tuple[str, ...] = ("environments", "default_environment")
_ENVIRONMENT_KEYS: tuple[str, ...] = (
    "name",
    "description",
    "extends",
    "qgis_bin",
    "qgis_args",
    "qgis_command",
    "qgis_python",
    "env",
)
_DEFAULT_KEYS: tuple[str, ...] = ("strategy", "default_name")


def _reject_unknown_keys(
    table: Mapping[str, Any], allowed: Sequence[str], *, where: str, toml_path: Path
) -> None:
    """知らないキーは ``ValueError``（黙って捨てると、書いた設定が効かないまま回る）。"""
    unknown = [key for key in table if key not in allowed]
    if unknown:
        raise ValueError(
            f"{toml_path}: unknown key(s) in {where}: {', '.join(map(repr, unknown))} "
            f"(allowed: {', '.join(allowed)})"
        )


def _parse_environment_spec(
    item: dict[str, Any],
    *,
    toml_path: Path,
    index: int,
    base: EnvironmentSpec | None = None,
) -> EnvironmentSpec:
    """1 つの ``[[environments]]`` table を ``EnvironmentSpec`` に変換。

    `qgis_command` と `qgis_bin`/`qgis_args` の排他は plugin 側 fixture 解決時
    （`_resolve_qgis_command` 等）で評価されるので、ここでは型 / 必須チェックのみ。

    ADR-0003 Phase 4 §"`extends` による env 継承": ``base`` が与えられた場合は
    base の値を出発点にしつつ、本 item の値で上書き / 拡張する:

    - ``description``: 本 item に明示があればそれ。省略時は base からは継承しない
      （description は env 個別の説明なので継承不要）
    - ``qgis_bin`` / ``qgis_python``: 明示があれば上書き、省略時は base を継承
    - ``qgis_command``: 明示があれば上書き、省略時は base を継承（list なので
      ``[]`` を明示すると "clear" を意味する）
    - ``qgis_args``: base + child（concat、base 先行）。child 単独で完結させたい場合は
      ``extends`` を使わない選択を推奨
    - ``env``: shallow merge、child のキーが勝つ
    """
    name = item["name"]
    description = item.get("description", "")
    if not isinstance(description, str):
        raise ValueError(f"{toml_path}: environments[{index}].description must be string")

    if "qgis_bin" in item:
        qgis_bin = item.get("qgis_bin")
        if qgis_bin is not None and not isinstance(qgis_bin, str):
            raise ValueError(f"{toml_path}: environments[{index}].qgis_bin must be string")
    else:
        qgis_bin = base.qgis_bin if base is not None else None

    if "qgis_python" in item:
        qgis_python = item.get("qgis_python")
        if qgis_python is not None and not isinstance(qgis_python, str):
            raise ValueError(f"{toml_path}: environments[{index}].qgis_python must be string")
    else:
        qgis_python = base.qgis_python if base is not None else None

    if "qgis_args" in item:
        own_args = _parse_string_list(
            item["qgis_args"],
            field_name=f"environments[{index}].qgis_args",
            toml_path=toml_path,
        )
        inherited = base.qgis_args if base is not None else None
        qgis_args: tuple[str, ...] | None = (*(inherited or ()), *own_args)
    else:
        qgis_args = base.qgis_args if base is not None else None

    if "qgis_command" in item:
        qgis_command = _parse_string_list(
            item["qgis_command"],
            field_name=f"environments[{index}].qgis_command",
            toml_path=toml_path,
        )
    else:
        qgis_command = list(base.qgis_command) if base is not None else []

    if "env" in item:
        raw_env = item["env"]
        if not isinstance(raw_env, dict):
            raise ValueError(f"{toml_path}: environments[{index}].env must be a table")
        own_env = {}
        for k, v in raw_env.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ValueError(
                    f"{toml_path}: environments[{index}].env keys/values must be strings"
                )
            own_env[k] = v
        # base + own (shallow merge, child wins)
        env = dict(base.env) if base is not None else {}
        env.update(own_env)
    else:
        env = dict(base.env) if base is not None else {}

    return EnvironmentSpec(
        name=name,
        description=description,
        qgis_bin=qgis_bin,
        qgis_args=qgis_args,
        qgis_command=tuple(qgis_command),
        qgis_python=qgis_python,
        env=env,
    )


def _parse_string_list(raw: Any, *, field_name: str, toml_path: Path) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError(f"{toml_path}: {field_name} must be a list")
    out: list[str] = []
    for j, v in enumerate(raw):
        if not isinstance(v, str):
            raise ValueError(f"{toml_path}: {field_name}[{j}] must be string")
        out.append(v)
    return out


def _parse_default_environment(raw: Any, *, toml_path: Path) -> DefaultEnvironmentConfig:
    if raw is None:
        return DefaultEnvironmentConfig()
    if not isinstance(raw, dict):
        raise ValueError(f"{toml_path}: [default_environment] must be a table")
    _reject_unknown_keys(raw, _DEFAULT_KEYS, where="[default_environment]", toml_path=toml_path)
    strategy = raw.get("strategy", "named")
    if strategy not in ("named", "fail"):
        raise ValueError(
            f"{toml_path}: [default_environment].strategy must be 'named' or "
            f"'fail' (got {strategy!r})"
        )
    default_name = raw.get("default_name")
    if default_name is not None and not isinstance(default_name, str):
        raise ValueError(f"{toml_path}: [default_environment].default_name must be string")
    return DefaultEnvironmentConfig(strategy=strategy, default_name=default_name)


# ============================================================
# env 解決ロジック（CLI > env > toml > ini の優先順位）
# ============================================================


def resolve_active_env(
    config: EnvironmentsConfig, *, cli_env_name: str | None
) -> EnvironmentSpec | None:
    """``--qgis-env=<name>`` の解決。

    CLI で env 名が指定されていればそれを返す（存在チェック）。
    指定無しの場合は ``default_environment.strategy`` に従う:

    - ``"named"``: ``default_name`` の env を返す
    - ``"fail"``: None を返す（呼び出し側で「marker 無しテストは error」を実装）
    """
    if cli_env_name is not None:
        env = config.by_name(cli_env_name)
        if env is None:
            available = ", ".join(e.name for e in config.environments)
            raise pytest.UsageError(
                f"--qgis-env={cli_env_name!r} does not match any environment "
                f"(available: {available})"
            )
        return env

    default_name = config.default.default_name
    if config.default.strategy == "named" and default_name is not None:  # None は load で断る
        return config.by_name(default_name)

    # strategy == "fail"
    return None


def filter_items_by_env_marker(
    items: Sequence[pytest.Item],
    *,
    active_env: EnvironmentSpec | None,
    strategy: str,
) -> tuple[list[pytest.Item], list[pytest.Item]]:
    """marker に基づいて item をフィルタする。

    Returns:
        (selected, deselected) — pytest_collection_modifyitems の規約。

    Rules:
        - marker `qgis_env(env_a, env_b, ...)` を持つテストは、引数のいずれかが
          ``active_env.name`` と一致すれば selected
        - marker 無しテストの扱いは ``strategy`` に従う:
            - ``"named"``: active_env と同じ default なら selected、違えば deselected
            - ``"fail"``: 呼び出し側で error にすべき（ここでは deselected として扱う）
        - ``active_env`` が None（``strategy="fail"`` で marker 無し）は呼び出し側で error
    """
    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    active_name = active_env.name if active_env is not None else None

    for item in items:
        marker_envs = _qgis_env_marker_names(item)

        if marker_envs:
            if active_name is not None and active_name in marker_envs:
                selected.append(item)
            else:
                deselected.append(item)
            continue

        # marker 無し
        if strategy == "named" and active_name is not None:
            selected.append(item)
        else:
            # strategy="fail" の場合は deselected（呼び出し側で error 化）
            deselected.append(item)

    return selected, deselected


def _qgis_env_marker_names(item: pytest.Item) -> tuple[str, ...]:
    """``@pytest.mark.qgis_env("a", "b")`` の引数を tuple で返す。

    複数 marker（テスト・class・module 単位の重複付与）は和集合として扱う。
    """
    names: list[str] = []
    for marker in item.iter_markers(name="qgis_env"):
        for arg in marker.args:
            if isinstance(arg, str):
                names.append(arg)
    return tuple(names)


def check_env_markers(items: Sequence[pytest.Item], config: EnvironmentsConfig) -> None:
    """``qgis_env`` の印が、定義してある env の名前だけを挙げているか確かめる。

    書き間違えた印のテストは、どの env でも選ばれずに黙って抜けるので、回す前に止める。

    Raises:
        pytest.UsageError: 名前が文字列でない、定義に無い、キーワードで渡している
    """
    available = [env.name for env in config.environments]
    bad: list[str] = []
    for item in items:
        for marker in item.iter_markers(name="qgis_env"):
            wrong = [repr(arg) for arg in marker.args if arg not in available]
            wrong += [f"{key}={value!r}" for key, value in marker.kwargs.items()]
            if not marker.args and not wrong:
                wrong.append("no environment name")
            if wrong:
                bad.append(f"  {item.nodeid}: {', '.join(wrong)}")
    if bad:
        more = "" if len(bad) <= 5 else f"\n  (and {len(bad) - 5} more)"
        raise pytest.UsageError(
            "@pytest.mark.qgis_env takes the names of environments in qgis_environments.toml, "
            f'as strings: qgis_env("{available[0]}"). Not valid:\n'
            + "\n".join(bad[:5])
            + more
            + f"\navailable: {', '.join(available)}"
        )


def find_unmarked_items(items: Sequence[pytest.Item]) -> list[pytest.Item]:
    """marker `qgis_env` を持たない item の list（``strategy="fail"`` での error 表示用）。"""
    return [item for item in items if not _qgis_env_marker_names(item)]


# ============================================================
# env と既存 ini / env / CLI の優先順位解決（ADR-0003）
# ============================================================


def resolve_qgis_setting(
    *,
    cli_value: Any,
    env_value: str | None,
    env_spec_value: Any,
    ini_value: Any,
) -> Any:
    """単一の設定項目について **CLI > env > toml(env_spec) > ini** で解決。

    plugin.py の ``_resolve_setting`` と同じ semantics を `qgis_environments.toml` の
    値と統合する。空文字列 / 空 list / None は「未設定」扱い。
    """
    if _is_set(cli_value):
        return cli_value
    if _is_set(env_value):
        return env_value
    if _is_set(env_spec_value):
        return env_spec_value
    if _is_set(ini_value):
        return ini_value
    return None


def _is_set(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str) and value == "":
        return False
    return not (isinstance(value, (list, tuple)) and len(value) == 0)


# ============================================================
# Phase 2: --qgis-env=all / --qgis-env=a,b の引数解析と exit code 集約
# ============================================================


# `--qgis-env` の解釈モード。Phase 1 は "none" / "single" のみ、Phase 2 で "multi" / "all" を追加。
EnvArgMode = str  # Literal["none", "single", "multi", "all"]


def parse_env_arg(cli_value: str | None) -> tuple[EnvArgMode, tuple[str, ...]]:
    """``--qgis-env`` の値をモードと name 列に正規化する（pure 関数）。

    返り値の tuple:

    - ``("none", ())``: ``--qgis-env`` 未指定
    - ``("single", (name,))``: 単一 env（``--qgis-env=foo``）
    - ``("multi", (name, name, ...))``: 2 つ以上の env（``--qgis-env=a,b``）
    - ``("all", ())``: 全 env（``--qgis-env=all``）

    空白は trim する。``--qgis-env=foo,`` のように末尾 comma で 1 件になるケースは
    ``"single"`` として扱う（実用上の親切ルール）。
    """
    if cli_value is None:
        return ("none", ())
    if cli_value == "all":
        return ("all", ())
    if "," in cli_value:
        parts = tuple(p.strip() for p in cli_value.split(",") if p.strip())
        if len(parts) == 0:
            raise ValueError(f"--qgis-env={cli_value!r}: empty value after splitting on comma")
        if len(parts) == 1:
            return ("single", parts)
        return ("multi", parts)
    name = cli_value.strip()
    if not name:
        raise ValueError(f"--qgis-env={cli_value!r}: empty value")
    return ("single", (name,))


# pytest 標準 exit code（参考用、ADR-0003 §exit code 集約ルール）
_PYTEST_EXIT_OK = 0
_PYTEST_EXIT_TESTSFAILED = 1
_PYTEST_EXIT_NOTESTSCOLLECTED = 5

# テストを最後まで回した終了コード。これ以外は途中で止まったとみなす（hard error）
_COMPLETED_EXIT_CODES: tuple[int, ...] = (
    _PYTEST_EXIT_OK,
    _PYTEST_EXIT_TESTSFAILED,
    _PYTEST_EXIT_NOTESTSCOLLECTED,
)


def aggregate_exit_codes(
    results: Sequence[tuple[str, int]],
    *,
    strict: bool = False,
) -> int:
    """env ごとの exit code を ADR-0003 §exit code 集約ルールで丸める。

    Rules（ADR-0003 §"`--qgis-env=all` の exit code 集約ルール"）:

    - 全 env が 0 → 0
    - いずれかが 0 / 1 / 5 以外（hard error）→ そのまま伝播。pytest の 2 / 3 / 4 の
      ほか、``pytest.exit(returncode=10)`` やプラグインの決めた終了コードも入る
    - いずれかが 1 → 1
    - ある env だけが 5（no tests collected）→ 吸収して 0 扱い
    - **全 env** が 5 → 5（CI green 誤検知を防ぐガード）
    - results が空（env 0 件で呼ばれた）→ 5

    ADR-0003 Phase 4 §"`--qgis-env-strict`": ``strict=True`` の時は「ある env が 5 →
    吸収」ルールを止め、5 を 1（fail）に格上げする。CI で「指定した env で実際に
    テストが走ったか」を保証したいユースケース向け。

    呼び出し側は hard error code を見たら break すべき（後続 env を走らせない）。
    """
    if not results:
        return _PYTEST_EXIT_NOTESTSCOLLECTED
    codes = [int(rc) for _, rc in results]
    # hard error は最初に伝播
    for c in codes:
        if is_hard_exit_code(c):
            return c
    # 全 5
    if all(c == _PYTEST_EXIT_NOTESTSCOLLECTED for c in codes):
        return _PYTEST_EXIT_NOTESTSCOLLECTED
    # いずれか fail
    if any(c == _PYTEST_EXIT_TESTSFAILED for c in codes):
        return _PYTEST_EXIT_TESTSFAILED
    # strict mode: 部分的に 5 が混じっていれば fail に格上げ
    if strict and any(c == _PYTEST_EXIT_NOTESTSCOLLECTED for c in codes):
        return _PYTEST_EXIT_TESTSFAILED
    # 0 と 5 の混在 → 0（既定）
    return _PYTEST_EXIT_OK


def is_hard_exit_code(code: int) -> bool:
    """``code`` が ADR-0003 で「hard error」扱いなら True（呼び出し側で break するため）。"""
    return int(code) not in _COMPLETED_EXIT_CODES


def parent_allows_children(code: int, *, continue_on_collection_errors: bool) -> bool:
    """親の終了コードが ``code`` のとき、env ごとの子を回してよいか。

    親はテストを 1 件も回さないので、正常なら 0 か 5。ほかは、止められた・collection で
    失敗したなど、子を回す前に終わっている。``--continue-on-collection-errors`` の
    collection の失敗（1）だけは、頼まれたとおり子へ進む（子も同じ失敗で 1 になる）。
    """
    code = int(code)
    if code == _PYTEST_EXIT_TESTSFAILED:
        return continue_on_collection_errors
    return code in (_PYTEST_EXIT_OK, _PYTEST_EXIT_NOTESTSCOLLECTED)


def strip_env_args(argv: Sequence[str]) -> list[str]:
    """argv から ``--qgis-env=<value>`` および ``--qgis-env <value>`` を取り除く（pure 関数）。

    子 invocation には親が決めた single env name を 1 つだけ渡したいので、親の argv に
    含まれる ``--qgis-env=...`` 系を除去してから ``--qgis-env=<name>`` を append する。

    対応形式:
    - ``--qgis-env=value`` → 削除
    - ``--qgis-env value`` → ``--qgis-env`` とその次の引数を削除
    - ``-env`` のような短縮形は対象外（pytest plugin として ``--qgis-env`` のみ登録）
    """
    out: list[str] = []
    skip_next = False
    for arg in argv:
        if skip_next:
            skip_next = False
            continue
        if arg == "--qgis-env":
            skip_next = True
            continue
        if arg.startswith("--qgis-env="):
            continue
        out.append(arg)
    return out


def strip_maxfail_args(argv: Sequence[str]) -> list[str]:
    """argv から ``--maxfail=<N>`` および ``--maxfail <N>`` を除去（pure 関数）。

    ADR-0003 Phase 3: meta-parent が子 invocation に「残許容数」を再注入する前段。
    """
    out: list[str] = []
    skip_next = False
    for arg in argv:
        if skip_next:
            skip_next = False
            continue
        if arg == "--maxfail":
            skip_next = True
            continue
        if arg.startswith("--maxfail="):
            continue
        out.append(arg)
    return out


def inject_maxfail(argv: Sequence[str], remaining: int) -> list[str]:
    """``--maxfail`` を ``remaining`` で書き換え（or 追加）した argv を返す（pure 関数）。

    ADR-0003 Phase 3 §"`--maxfail` 累計": meta-parent は env 横断で fail を累計し、
    各子 invocation には「残許容数」を渡す。``remaining <= 0`` は呼び出し側で break
    することが期待される（本関数は呼ばれたら 1 を最小値として強制する＝ 0 だと pytest
    が fail-fast 0 件で即 exit してしまう挙動を避ける）。
    """
    base = strip_maxfail_args(argv)
    safe = max(int(remaining), 1)
    return [*base, f"--maxfail={safe}"]


__all__ = [
    "DefaultEnvironmentConfig",
    "EnvironmentSpec",
    "EnvironmentsConfig",
    "aggregate_exit_codes",
    "check_env_markers",
    "filter_items_by_env_marker",
    "find_environments_toml",
    "find_unmarked_items",
    "inject_maxfail",
    "is_hard_exit_code",
    "load_environments",
    "parent_allows_children",
    "parse_env_arg",
    "resolve_active_env",
    "resolve_qgis_setting",
    "strip_env_args",
    "strip_maxfail_args",
]
