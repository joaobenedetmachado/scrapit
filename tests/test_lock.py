import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest

from scraper import main, scrapers
from scraper.lock import directive_lock


@pytest.fixture
def client(monkeypatch):
    client = MagicMock()
    client.__aenter__.return_value = client
    client.set = AsyncMock(return_value=True)
    client.eval = AsyncMock(return_value=1)
    redis = SimpleNamespace(from_url=lambda *args, **kwargs: client, RedisError=RuntimeError)
    monkeypatch.setitem(sys.modules, "redis", SimpleNamespace(asyncio=redis))
    monkeypatch.setenv("SCRAPIT_LOCK_REDIS_URL", "redis://example.invalid")
    return client


@pytest.fixture
def directive(tmp_path):
    path = tmp_path / "catalog.yaml"
    path.write_text("site: https://example.invalid\nuse: beautifulsoup\nscrape: {}\n")
    return path


def test_no_redis_needed_by_default(monkeypatch, client):
    monkeypatch.delenv("SCRAPIT_LOCK_REDIS_URL")

    async def run():
        async with directive_lock("catalog") as acquired:
            assert acquired

    asyncio.run(run())
    client.set.assert_not_awaited()


def test_busy_run_skips_scrape_and_save(client, directive, monkeypatch, caplog):
    client.set.return_value = None
    dispatch = AsyncMock()
    save = MagicMock()
    monkeypatch.setattr(scrapers, "_dispatch", dispatch)
    monkeypatch.setattr(main, "_save", save)
    assert main._run_one(directive, "csv") is False
    assert "Skipping 'catalog'" in caplog.text
    client.set.assert_awaited_once_with("scrapit:lock:catalog", ANY, nx=True, ex=3600)
    dispatch.assert_not_awaited()
    save.assert_not_called()
    client.eval.assert_not_awaited()


def test_lease_covers_save_and_releases_on_error(client, directive, monkeypatch):
    directive.write_text(directive.read_text() + "max_expected_runtime: 90\n")
    monkeypatch.setattr(scrapers, "_dispatch", AsyncMock(return_value=[{"item": "book"}]))

    def save(*args, **kwargs):
        client.set.assert_awaited_once()
        client.eval.assert_not_awaited()
        raise OSError("write failed")

    monkeypatch.setattr(main, "_save", save)
    with pytest.raises(OSError, match="write failed"):
        main._run_one(directive, "csv")
    key, token = client.set.call_args.args
    assert client.set.call_args.kwargs == {"nx": True, "ex": 90}
    assert client.eval.await_args.args[1:] == (1, key, token)


@pytest.mark.parametrize("ttl", [0, -1, True, 1.5])
def test_invalid_runtime_rejected_before_acquisition(client, ttl):
    async def run():
        async with directive_lock("catalog", ttl):
            pytest.fail("invalid TTL allowed a run")

    with pytest.raises(ValueError, match="max_expected_runtime"):
        asyncio.run(run())
    client.set.assert_not_awaited()


def test_failed_acquisition_never_starts_scraping(client, directive, monkeypatch):
    client.set.side_effect = ConnectionError("Redis down")
    dispatch = AsyncMock()
    monkeypatch.setattr(scrapers, "_dispatch", dispatch)
    with pytest.raises(ConnectionError, match="Redis down"):
        asyncio.run(scrapers.grab_elements_by_directive(str(directive)))
    dispatch.assert_not_awaited()
    client.eval.assert_not_awaited()
