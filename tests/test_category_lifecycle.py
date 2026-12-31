import asyncio
import json
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import pytest
import redis
import requests
import websockets


BASE = os.getenv("WEBHOOK_MANAGED_TEST_URL", "").rstrip("/")
REDIS_PORT = int(os.getenv("WEBHOOK_MANAGED_TEST_REDIS_PORT", "6379"))
pytestmark = pytest.mark.skipif(not BASE, reason="requires an isolated managed-category server")


def create_category():
    response = requests.post(f"{BASE}/_categories", timeout=5)
    assert response.status_code == 201, response.text
    category = response.json()["category"]
    assert len(category) == 64
    assert all(char in "0123456789abcdef" for char in category)
    return category


def test_category_expiry_and_heartbeat():
    category = create_category()
    url = f"{BASE}/{category}"
    created = requests.post(url, json={"message": "keep", "ttl": 1000}, timeout=5)
    assert created.status_code == 200
    key = created.json()["key"]
    assert 0 < created.json()["ttl"] <= 6

    time.sleep(4)
    assert requests.post(f"{url}/_heartbeat", timeout=5).status_code == 200
    time.sleep(3)
    assert requests.get(f"{url}/{key}", timeout=5).status_code == 200

    changed = requests.patch(f"{url}/{key}", json={"ttl": 1000}, timeout=5)
    assert changed.status_code == 200
    assert 0 < changed.json()["ttl"] <= 6
    time.sleep(7)
    assert requests.get(url, timeout=5).status_code == 404
    assert requests.post(url, json={"message": "cannot recreate"}, timeout=5).status_code == 404
    assert requests.post(f"{url}/_heartbeat", timeout=5).status_code == 404
    client = redis.Redis(host="127.0.0.1", port=REDIS_PORT)
    assert client.exists(f"managed:{key}") == 0


def test_expiry_applies_to_batch_replay_and_import():
    category = create_category()
    url = f"{BASE}/{category}"
    client = redis.Redis(host="127.0.0.1", port=REDIS_PORT)
    created = requests.post(url, json={"message": "original", "ttl": 1000}, timeout=5).json()
    batch = requests.post(f"{url}/_batch", json={"items": [{"ttl": 1000, "batch": True}]}, timeout=5)
    assert batch.status_code == 200
    replay = requests.post(f"{url}/{created['key']}/_replay", json={"ttl": 1000}, timeout=5)
    assert replay.status_code == 200
    exported = requests.get(f"{url}/_export", timeout=5).json()
    imported = requests.post(f"{BASE}/_import", params={"category": category}, json=exported, timeout=5)
    assert imported.status_code == 200
    assert imported.json()["total_imported"] > 0
    keys = [created["key"], batch.json()["success"][0]["key"], replay.json()["new_key"]]
    keys.extend(item["key"] for item in imported.json()["imported"])
    for key in keys:
        assert 0 < client.ttl(f"managed:{key}") <= 6


def test_record_limit_releases_slot_on_delete():
    category = create_category()
    url = f"{BASE}/{category}"
    batch = requests.post(f"{url}/_batch", json={"items": [{"n": i} for i in range(100)]}, timeout=10)
    assert batch.status_code == 200
    assert batch.json()["total_created"] == 100
    rejected = requests.post(url, json={"new": True}, timeout=5)
    assert rejected.status_code == 429
    assert rejected.json()["error_code"] == "CATEGORY_FULL"
    key = batch.json()["success"][0]["key"]
    assert requests.delete(f"{url}/{key}", timeout=5).status_code == 200
    assert requests.post(url, json={"new": True}, timeout=5).status_code == 200


def test_record_limit_is_atomic_for_concurrent_requests():
    category = create_category()
    url = f"{BASE}/{category}"
    batch = requests.post(f"{url}/_batch", json={"items": [{"n": i} for i in range(99)]}, timeout=10)
    assert batch.json()["total_created"] == 99
    with ThreadPoolExecutor(max_workers=8) as executor:
        responses = list(executor.map(
            lambda n: requests.post(url, json={"concurrent": n}, timeout=5), range(8)
        ))
    assert sorted(response.status_code for response in responses) == [200] + [429] * 7


def test_index_failure_is_reported():
    category = create_category()
    client = redis.Redis(host="127.0.0.1", port=REDIS_PORT)
    index = f"managed:_index:{category}"
    client.set(index, "invalid type", ex=10)
    try:
        response = requests.post(f"{BASE}/{category}", json={"value": 1}, timeout=5)
        assert response.status_code == 503
        assert response.json()["error_code"] == "REDIS_ERROR"
    finally:
        client.delete(index)


def test_callback_expiry_follows_category_lease():
    category = create_category()
    url = f"{BASE}/{category}"
    created = requests.post(url, json={"callback_url": "https://example.com/callback"}, timeout=5)
    assert created.status_code == 200
    key = created.json()["key"]
    client = redis.Redis(host="127.0.0.1", port=REDIS_PORT)
    callback_key = f"managed:_callback:{key}"
    assert 0 < client.ttl(callback_key) <= 6
    time.sleep(3)
    assert requests.post(f"{url}/_heartbeat", timeout=5).status_code == 200
    assert client.ttl(callback_key) >= 4
    time.sleep(7)
    assert client.exists(callback_key) == 0


def test_heartbeat_does_not_extend_a_shorter_requested_ttl():
    category = create_category()
    url = f"{BASE}/{category}"
    created = requests.post(url, json={"ttl": 2, "short": True}, timeout=5)
    assert created.status_code == 200
    key = created.json()["key"]
    for _ in range(3):
        time.sleep(1)
        assert requests.post(f"{url}/_heartbeat", timeout=5).status_code == 200
    assert requests.get(f"{url}/{key}", timeout=5).status_code == 404
    assert requests.get(url, timeout=5).status_code == 200


def test_other_viewer_keeps_category_alive_until_last_disconnect():
    category = create_category()
    parsed = urlparse(BASE)
    ws_url = f"ws://{parsed.netloc}{parsed.path}/_ws?category={category}"

    async def run():
        first = await websockets.connect(ws_url, proxy=None)
        second = await websockets.connect(ws_url, proxy=None)
        try:
            await asyncio.wait_for(first.recv(), 5)
            await asyncio.wait_for(second.recv(), 5)
            await first.close()
            await asyncio.sleep(7)
            response = await asyncio.to_thread(requests.get, f"{BASE}/{category}", timeout=5)
            assert response.status_code == 200
        finally:
            await first.close()
            await second.close()
        await asyncio.sleep(7)
        response = await asyncio.to_thread(requests.get, f"{BASE}/{category}", timeout=5)
        assert response.status_code == 404

    asyncio.run(run())


def test_unresponsive_websocket_stops_renewing_category():
    category = create_category()
    parsed = urlparse(BASE)
    with socket.create_connection((parsed.hostname, parsed.port), timeout=5) as client:
        request = (
            f"GET {parsed.path}/_ws?category={category} HTTP/1.1\r\n"
            f"Host: {parsed.netloc}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
        )
        client.sendall(request.encode())
        assert b" 101 " in client.recv(4096)
        time.sleep(11)
        assert requests.get(f"{BASE}/{category}", timeout=5).status_code == 404


def test_websocket_events_are_isolated_by_redis_prefix():
    other_base = os.getenv("BASE_URL", "").rstrip("/")
    if not other_base:
        pytest.skip("requires a second server with a different Redis prefix")
    parsed = urlparse(BASE)
    ws_url = f"ws://{parsed.netloc}{parsed.path}/_ws?category=default"

    async def run():
        async with websockets.connect(ws_url, proxy=None) as ws:
            await asyncio.wait_for(ws.recv(), 5)
            other = await asyncio.to_thread(requests.post, other_base, json={"other": True}, timeout=5)
            assert other.status_code == 200
            own = await asyncio.to_thread(requests.post, BASE, json={"own": True}, timeout=5)
            assert own.status_code == 200
            event = await asyncio.wait_for(ws.recv(), 5)
            assert own.json()["key"] == json.loads(event)["data"]["key"]

    asyncio.run(run())


def test_websocket_keeps_category_alive_until_hard_expiry():
    category = create_category()
    parsed = urlparse(BASE)
    ws_url = f"ws://{parsed.netloc}{parsed.path}/_ws?category={category}"

    async def run():
        async with websockets.connect(ws_url, proxy=None) as ws:
            await asyncio.wait_for(ws.recv(), 5)
            created = await asyncio.to_thread(requests.post, f"{BASE}/{category}", json={"value": 1}, timeout=5)
            assert created.status_code == 200
            key = created.json()["key"]
            await asyncio.sleep(8)
            current = await asyncio.to_thread(requests.get, f"{BASE}/{category}/{key}", timeout=5)
            assert current.status_code == 200
            await asyncio.sleep(8)
            expired = await asyncio.to_thread(requests.get, f"{BASE}/{category}", timeout=5)
            assert expired.status_code == 404

    asyncio.run(run())
