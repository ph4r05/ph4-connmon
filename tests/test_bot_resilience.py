import asyncio

import pytest

from ph4connmon.conn import ConnectionMonit


def test_crash_of_main_loop_stops_threads(monkeypatch):
    monit = ConnectionMonit()

    async def crash():
        raise RuntimeError("boom")

    monkeypatch.setattr("sys.argv", ["test"])
    monkeypatch.setattr(monit, "load_config", lambda: None)
    monkeypatch.setattr(monit, "main_async", crash)
    monit.main_loop = asyncio.new_event_loop()
    monkeypatch.setattr(asyncio, "get_event_loop", lambda: monit.main_loop)
    with pytest.raises(RuntimeError):
        monit.main()
    assert not monit.is_running
