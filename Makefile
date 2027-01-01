# 開発でよく使うコマンドの短い名前。中身はどれも `uv run ...` なので、make が無い環境では
# そのまま打てばよい。Windows の cmd でも動くよう、シェルに固有の書き方は使わない。
#
# `make -j4 check` のように -j を付けると、テストと検査を並べて動かす。

RUN = uv run
CODE = plugins tests scripts

.PHONY: help setup format check lint ruff pyright scan \
	test test-core test-pytest test-plugin qt-test zip clean

help:
	@echo "make setup    Create or update the development environment"
	@echo "make format   Format the code"
	@echo "make check    Run lint and test (add -j4 to run them side by side)"
	@echo "make lint     Run ruff, pyright and the plugin scan"
	@echo "make test     Run the tests that need no QGIS"
	@echo "make qt-test  Run the tests that need QGIS (choose it with QGIS_ROOT, pass options with ARGS)"
	@echo "make zip      Build the plugin zip in dist/ from the last commit"
	@echo "make clean    Delete dist/ and the pytest and ruff caches"

setup:
	uv sync

format:
	$(RUN) ruff format $(CODE)

check: lint test

lint: ruff pyright scan

ruff:
	$(RUN) ruff check $(CODE)
	$(RUN) ruff format --check $(CODE)

pyright:
	$(RUN) pyright

scan:
	$(RUN) python scripts/scan_plugin.py

test: test-core test-pytest test-plugin

test-core:
	$(RUN) pytest tests/core -q $(ARGS)

test-pytest:
	$(RUN) pytest tests/pytest_plugin -q $(ARGS)

test-plugin:
	$(RUN) pytest tests/plugin -q $(ARGS)

qt-test:
	$(RUN) python scripts/qt_tests.py $(ARGS)

zip:
	$(RUN) python scripts/build_plugin.py

# Git が無視しているものだけを消す。.venv、.qgis-site、outputs/（pytest の診断）は残す
clean:
	git clean -fdX -- dist .pytest_cache .ruff_cache
