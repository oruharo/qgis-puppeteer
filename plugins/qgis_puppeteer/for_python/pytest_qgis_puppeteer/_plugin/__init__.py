"""``plugin.py`` の中身。pytest が読むのは ``plugin.py`` で、ここは直接 import しない。

上のものが下のものを使う：``hooks`` → ``fixtures_*`` → ``restart`` / ``startup`` / ``bundle`` →
``verdict`` → ``leftover`` / ``checks`` / ``version_check`` → ``env_runs`` → ``env_report`` →
``options`` / ``settings`` → ``state``。
"""
