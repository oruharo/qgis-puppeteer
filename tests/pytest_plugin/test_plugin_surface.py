"""pytest のオプション・設定・印・fixture・hook が、知らないうちに変わらないか。

書き直し方は ``tests/core/test_public_surface.py`` と同じ。
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.surface import check_surface


def test_public_names() -> None:
    import pytest_qgis_puppeteer

    names = pytest_qgis_puppeteer.__all__
    assert all(hasattr(pytest_qgis_puppeteer, name) for name in names)
    check_surface("pytest_names", sorted(names))


def test_options_settings_fixtures_and_hooks(request: pytest.FixtureRequest) -> None:
    config: Any = request.config
    plugin = config.pluginmanager.get_plugin("qgis_puppeteer")
    parser = config._parser
    options = {
        "/".join(option.names()): repr(option.default)
        for group in parser._groups
        if "qgis" in group.name
        for option in group.options
    }
    settings = {name: str(parser._inidict[name][1:]) for name in sorted(parser._inidict)}
    fixtures = {
        name: {"scope": defs[0].scope, "needs": list(defs[0].argnames)}
        for name, defs in sorted(request.session._fixturemanager._arg2fixturedefs.items())
        if defs[0].func.__module__.startswith("pytest_qgis_puppeteer")
    }
    autouse = request.session._fixturemanager._nodeid_autousenames.get("", [])
    hooks = {
        caller.name: [
            {k: v for k, v in impl.opts.items() if v} if isinstance(impl.opts, dict) else {}
            for impl in caller.get_hookimpls()
            if impl.plugin is plugin
        ]
        for caller in config.pluginmanager.get_hookcallers(plugin) or []
    }
    markers = [m.split("(")[0].split(":")[0] for m in config.getini("markers")]
    surface = {
        "options": options,
        "settings": {k: v for k, v in settings.items() if k.startswith("qgis")},
        "markers": sorted(m for m in markers if "qgis" in m),
        "fixtures": fixtures,
        "autouse": sorted(set(autouse) & set(fixtures)),
        "hooks": dict(sorted(hooks.items())),
    }
    assert all(surface.values())
    check_surface("pytest_plugin", surface)
