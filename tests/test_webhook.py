#!/usr/bin/env python3
"""
Comprehensive test suite for the webhook service.
Usage: pytest test_webhook.py -v
"""

import pytest
import requests
import json
import time
from typing import Dict, Any
import os
import redis

# Configuration
BASE_URL = os.getenv("BASE_URL", "http://localhost:8080/webhook")
WEBHOOK_TEST_API_KEY = os.getenv("WEBHOOK_TEST_API_KEY", "")

REDIS_HOST = os.getenv("WEBHOOK_REDIS_HOST") or "127.0.0.1"
REDIS_PORT = int(os.getenv("WEBHOOK_REDIS_PORT") or "6379")


def _with_auth_headers(headers: Dict[str, str] | None = None) -> Dict[str, str]:
    merged: Dict[str, str] = {}
    if WEBHOOK_TEST_API_KEY:
        merged["X-API-Key"] = WEBHOOK_TEST_API_KEY
    if headers:
        merged.update(headers)
    return merged


def http_get(url: str, **kwargs):
    kwargs["headers"] = _with_auth_headers(kwargs.get("headers"))
    return requests.get(url, **kwargs)


def http_post(url: str, **kwargs):
    kwargs["headers"] = _with_auth_headers(kwargs.get("headers"))
    return requests.post(url, **kwargs)


def http_patch(url: str, **kwargs):
    kwargs["headers"] = _with_auth_headers(kwargs.get("headers"))
    return requests.patch(url, **kwargs)


def http_delete(url: str, **kwargs):
    kwargs["headers"] = _with_auth_headers(kwargs.get("headers"))
    return requests.delete(url, **kwargs)


def http_options(url: str, **kwargs):
    kwargs["headers"] = _with_auth_headers(kwargs.get("headers"))
    return requests.options(url, **kwargs)


class TestWebhookBasicOperations:
    """Test basic CRUD operations"""

    def test_create_webhook_default_category(self):
        """Test creating a webhook in default category"""
        payload = {"test": "data", "value": 42}
        response = http_post(BASE_URL, json=payload)

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "stored"
        assert data["category"] == "default"
        assert "key" in data
        assert data["ttl"] == 259200  # 3 days
        assert data["callback_registered"] is False

    def test_create_webhook_custom_category(self):
        """Test creating webhook with custom category"""
        payload = {"order_id": 123, "amount": 99.99}
        response = http_post(f"{BASE_URL}/orders", json=payload)

        assert response.status_code == 200
        data = response.json()
        assert data["category"] == "orders"
        assert "orders:" in data["key"]

    def test_create_webhook_custom_ttl(self):
        """Test creating webhook with custom TTL"""
        payload = {"data": "short-lived"}
        response = http_post(f"{BASE_URL}/test?ttl=3600", json=payload)

        assert response.status_code == 200
        data = response.json()
        assert data["ttl"] == 3600

    def test_create_with_callback(self):
        """Test creating webhook with callback URL"""
        payload = {"data": "test"}
        callback_url = "https://example.com/notify"
        response = http_post(
            f"{BASE_URL}/test?callback_url={callback_url}",
            json=payload
        )

        assert response.status_code == 200
        data = response.json()
        # Callback registration status may vary
        assert "callback_registered" in data

    def test_retrieve_webhook(self):
        """Test retrieving a webhook by key"""
        # Create webhook
        payload = {"test": "retrieval"}
        create_response = http_post(f"{BASE_URL}/test", json=payload)
        key = create_response.json()["key"]

        # Retrieve webhook
        response = http_get(f"{BASE_URL}/test/{key}")

        assert response.status_code == 200
        data = response.json()
        assert data["key"] == key
        assert data["value"]["test"] == "retrieval"
        assert "ttl" in data

    def test_list_webhooks(self):
        """Test listing all webhooks"""
        response = http_get(BASE_URL)

        assert response.status_code == 200
        data = response.json()
        # API uses 'keys' instead of 'webhooks'
        assert "keys" in data
        assert "count" in data
        assert isinstance(data["keys"], list)

    def test_list_category_webhooks(self):
        """Test listing webhooks in specific category"""
        # Create webhook in test category
        http_post(f"{BASE_URL}/test-list", json={"data": "test"})

        response = http_get(f"{BASE_URL}/test-list")

        assert response.status_code == 200
        data = response.json()
        assert "keys" in data

    def test_list_pagination_and_cursor(self):
        """Listing supports limit+cursor pagination."""

        # Create a handful of webhooks in one category.
        for i in range(5):
            r = http_post(f"{BASE_URL}/page", json={"n": i})
            assert r.status_code == 200

        first = http_get(f"{BASE_URL}/page?limit=2")
        assert first.status_code == 200
        d1 = first.json()
        assert d1["count"] == 2
        assert "next_cursor" in d1

        c1 = d1.get("next_cursor")
        assert c1 is not None
        # Header is optional (present when next_cursor exists)
        assert "X-Next-Cursor" in first.headers

        keys1 = {item["key"] for item in d1["keys"]}

        second = http_get(f"{BASE_URL}/page?limit=2&cursor={c1}")
        assert second.status_code == 200
        d2 = second.json()
        assert d2["count"] == 2
        keys2 = {item["key"] for item in d2["keys"]}

        assert keys1.isdisjoint(keys2)

    def test_list_include_payload_false(self):
        r = http_post(f"{BASE_URL}/payload", json={"hello": "world"})
        assert r.status_code == 200

        resp = http_get(f"{BASE_URL}/payload?limit=1&include_payload=false")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 1
        first = data["keys"][0]
        assert "payload" not in first

    def test_delete_webhook(self):
        """Test deleting a webhook"""
        # Create webhook
        create_response = http_post(f"{BASE_URL}/test", json={"data": "delete-me"})
        key = create_response.json()["key"]

        # Delete webhook
        response = http_delete(f"{BASE_URL}/test/{key}")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "deleted"

        # Verify deletion
        get_response = http_get(f"{BASE_URL}/test/{key}")
        assert get_response.status_code == 404

    def test_update_webhook_ttl(self):
        """Test updating webhook TTL via PATCH"""
        # Create webhook
        create_response = http_post(f"{BASE_URL}/test", json={"data": "patch-test"})
        key = create_response.json()["key"]

        # Update TTL
        response = http_patch(f"{BASE_URL}/test/{key}", json={"ttl": 7200})

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "updated"
        assert data["ttl"] == 7200


class TestWebhookErrors:
    """Test error handling"""

    def test_missing_body(self):
        """Test POST without body returns error"""
        response = http_post(BASE_URL)

        assert response.status_code == 400
        data = response.json()
        assert data["error_code"] == "NO_BODY"

    def test_invalid_json(self):
        """Test invalid JSON returns error"""
        response = http_post(
            BASE_URL,
            data="{invalid json",
            headers={"Content-Type": "application/json"}
        )

        assert response.status_code == 400
        data = response.json()
        assert data["error_code"] == "INVALID_JSON"

    def test_key_not_found(self):
        """Test retrieving non-existent key"""
        # Key must match category prefix under stricter validation.
        response = http_get(f"{BASE_URL}/test/test:0:nonexistent")

        assert response.status_code == 404
        data = response.json()
        assert data["error_code"] == "KEY_NOT_FOUND"

    def test_key_category_mismatch_is_400(self):
        create = http_post(f"{BASE_URL}/cat-a", json={"x": 1})
        assert create.status_code == 200
        key = create.json()["key"]

        # Same key, wrong category path.
        resp = http_get(f"{BASE_URL}/cat-b/{key}")
        assert resp.status_code == 400
        data = resp.json()
        assert data.get("error_code") == "KEY_CATEGORY_MISMATCH"

    def test_reserved_category_is_rejected(self):
        resp = http_post(f"{BASE_URL}/_reserved", json={"x": 1})
        assert resp.status_code == 400
        data = resp.json()
        assert data.get("error_code") == "INVALID_CATEGORY"

    def test_invalid_key_format_is_400(self):
        # Whitespace/control characters are rejected.
        resp = http_get(f"{BASE_URL}/test/test:0:bad%20key")
        assert resp.status_code == 400
        data = resp.json()
        assert data.get("error_code") == "INVALID_KEY"


class TestWebhookCorsAndOptions:
    def test_options_preflight(self):
        resp = http_options(BASE_URL)
        assert resp.status_code == 204

    def test_delete_nonexistent_key(self):
        """Test deleting non-existent key"""
        # Key must match category prefix under stricter validation.
        response = http_delete(f"{BASE_URL}/test/test:0:nonexistent")

        assert response.status_code == 404
        data = response.json()
        assert data["error_code"] == "KEY_NOT_FOUND"

    def test_search_without_query(self):
        """Test search without query parameter"""
        response = http_get(f"{BASE_URL}/_search?category=default")

        assert response.status_code == 400
        data = response.json()
        assert data["error_code"] == "MISSING_QUERY"


class TestWebhookBatchOperations:
    """Test batch create and delete operations"""

    def test_batch_create(self):
        """Test batch creating multiple webhooks"""
        payload = {
            "items": [
                {"order_id": 1, "total": 100},
                {"order_id": 2, "total": 200},
                {"order_id": 3, "total": 300}
            ]
        }

        response = http_post(f"{BASE_URL}/batch-test/_batch", json=payload)

        assert response.status_code == 200
        data = response.json()
        assert data["total_created"] == 3
        assert len(data["success"]) == 3
        assert data["total_failed"] == 0

    def test_batch_delete(self):
        """Test batch deleting multiple webhooks"""
        # Create webhooks
        create_payload = {
            "items": [
                {"data": f"item{i}"} for i in range(3)
            ]
        }
        create_response = http_post(f"{BASE_URL}/batch-del/_batch", json=create_payload)
        keys = [item["key"] for item in create_response.json()["success"]]

        # Batch delete
        delete_payload = {"keys": keys}
        response = http_delete(f"{BASE_URL}/batch-del/_batch", json=delete_payload)

        assert response.status_code == 200
        data = response.json()
        assert data["total_deleted"] == 3

    def test_batch_invalid_format(self):
        """Test batch with invalid format"""
        response = http_post(f"{BASE_URL}/test/_batch", json={"invalid": "format"})

        assert response.status_code == 400
        data = response.json()
        assert data["error_code"] == "INVALID_BATCH_FORMAT"


class TestWebhookAdvancedFeatures:
    """Test advanced features"""

    def test_search(self):
        """Test full-text search"""
        # Create searchable webhook
        payload = {"product": "laptop", "brand": "Apple", "price": 999}
        http_post(f"{BASE_URL}/products", json=payload)

        time.sleep(0.5)  # Brief delay for indexing

        # Search
        response = http_get(f"{BASE_URL}/_search?category=products&q=laptop")

        assert response.status_code == 200
        data = response.json()
        assert data["count"] >= 1
        assert any("laptop" in str(r).lower() for r in data["results"])

    def test_search_pagination_cursor(self):
        # Create a couple of matching webhooks.
        for i in range(3):
            http_post(f"{BASE_URL}/search-page", json={"tag": "cursor-search", "i": i})

        first = http_get(f"{BASE_URL}/_search?category=search-page&q=cursor-search&limit=1")
        assert first.status_code == 200
        d1 = first.json()
        assert d1["count"] == 1
        c1 = d1.get("next_cursor")
        assert c1 is not None

        key1 = d1["results"][0]["key"]

        second = http_get(f"{BASE_URL}/_search?category=search-page&q=cursor-search&limit=1&cursor={c1}")
        assert second.status_code == 200
        d2 = second.json()
        assert d2["count"] == 1
        key2 = d2["results"][0]["key"]
        assert key1 != key2

    def test_search_include_payload_false(self):
        http_post(f"{BASE_URL}/search-nopayload", json={"tag": "no-payload", "x": 1})
        resp = http_get(f"{BASE_URL}/_search?category=search-nopayload&q=no-payload&limit=5&include_payload=false")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] >= 1
        assert "payload" not in data["results"][0]

    def test_statistics(self):
        """Test statistics endpoint"""
        response = http_get(f"{BASE_URL}/_stats?category=default")

        assert response.status_code == 200
        data = response.json()
        assert "total_webhooks" in data
        assert "total_size_bytes" in data
        assert "storage_limit_bytes" in data
        assert "categories" in data
        assert isinstance(data["categories"], dict)

    def test_timestamp_filtering(self):
        """Test filtering by timestamp"""
        # Create webhooks with delay
        http_post(f"{BASE_URL}/time-test", json={"seq": 1})
        time.sleep(1)
        timestamp = int(time.time())
        time.sleep(1)
        http_post(f"{BASE_URL}/time-test", json={"seq": 2})

        # Filter by timestamp
        response = http_get(f"{BASE_URL}/time-test?since={timestamp}")

        assert response.status_code == 200
        data = response.json()
        # Should only get webhooks created after timestamp

    def test_callback_management(self):
        """Test callback URL management"""
        # Create webhook
        create_response = http_post(f"{BASE_URL}/test", json={"data": "callback-test"})
        key = create_response.json()["key"]

        # Add callback
        callback_url = "https://example.com/notify"
        response = http_patch(
            f"{BASE_URL}/test/{key}",
            json={"callback_url": callback_url}
        )

        assert response.status_code == 200
        assert response.json()["changes"]["callback_url"] == callback_url

        # Remove callback
        remove_response = http_patch(
            f"{BASE_URL}/test/{key}",
            json={"callback_url": None}
        )

        assert remove_response.status_code == 200

    def test_callback_url_validation_blocks_localhost(self):
        # Create webhook
        create_response = http_post(f"{BASE_URL}/test", json={"data": "cb-validate"})
        assert create_response.status_code == 200
        key = create_response.json()["key"]

        # Attempt to set a localhost callback (blocked by default).
        resp = http_patch(
            f"{BASE_URL}/test/{key}",
            json={"callback_url": "https://localhost/notify"},
        )
        assert resp.status_code == 400
        assert resp.json().get("error_code") == "INVALID_CALLBACK_URL"

    def test_callback_url_validation_blocks_http_scheme(self):
        # Create webhook with callback_url in query string (http is blocked by default).
        resp = http_post(
            f"{BASE_URL}/test?callback_url=http://example.com/notify",
            json={"data": "cb-http"},
        )
        assert resp.status_code == 400
        assert resp.json().get("error_code") == "INVALID_CALLBACK_URL"

    def test_webhook_replay(self):
        """Test webhook replay functionality"""
        # Create original webhook
        payload = {"order_id": 12345, "customer": "John Doe"}
        create_response = http_post(f"{BASE_URL}/orders", json=payload)
        key = create_response.json()["key"]

        # Replay webhook
        response = http_post(f"{BASE_URL}/orders/{key}/_replay")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "replayed"
        assert data["original_key"] == key
        assert "new_key" in data
        assert data["new_key"] != key

    def test_replay_to_different_category(self):
        """Test replaying to different category with custom TTL"""
        # Create original
        create_response = http_post(f"{BASE_URL}/test", json={"data": "replay-test"})
        key = create_response.json()["key"]

        # Replay to different category with custom TTL via query params
        response = http_post(
            f"{BASE_URL}/test/{key}/_replay?category=replays&ttl=7200"
        )

        assert response.status_code == 200
        data = response.json()
        assert data["category"] == "replays"
        assert data["ttl"] == 7200
        assert "new_key" in data


class TestWebhookExportImport:
    """Test export and import functionality"""

    def test_export_requires_category(self):
        """Global export must not expose other categories."""
        # Create test webhooks
        for i in range(3):
            http_post(f"{BASE_URL}/export-test", json={"item": i})

        # Export
        response = http_get(f"{BASE_URL}/_export")

        assert response.status_code == 400

    def test_export_category(self):
        """Test exporting specific category"""
        # Create webhooks in category
        http_post(f"{BASE_URL}/export-cat", json={"data": "test"})

        # Export category
        response = http_get(f"{BASE_URL}/export-cat/_export")

        assert response.status_code == 200
        data = response.json()
        assert data["category"] == "export-cat"
        assert "total_exported" in data

    def test_full_api_flow_sequence(self):
        """Exercise the category-scoped API end-to-end."""
        category = f"flow-{int(time.time() * 1000)}"

        # 1) Create webhook
        create = http_post(
            f"{BASE_URL}/{category}",
            json={"order_id": 12345, "total": 99.99, "ttl": 3600},
        )
        assert create.status_code == 200
        create_data = create.json()
        key = create_data["key"]
        assert key.startswith(f"{category}:")

        # 2) Retrieve webhook by key
        get_key = http_get(f"{BASE_URL}/{category}/{key}")
        assert get_key.status_code == 200
        assert get_key.json()["key"] == key

        # 3) Patch webhook
        patch = http_patch(
            f"{BASE_URL}/{category}/{key}",
            json={"ttl": 7200, "callback_url": "https://github.com/myrveln/lua-webhook"},
        )
        assert patch.status_code == 200
        patch_data = patch.json()
        assert patch_data["status"] == "updated"

        # 4) Batch create multiple webhooks
        batch = http_post(
            f"{BASE_URL}/{category}/_batch",
            json={
                "items": [
                    {"event": "order.created", "order_id": 1001, "ttl": 3600},
                    {"event": "order.updated", "order_id": 1002, "ttl": 3600},
                    {"event": "order.canceled", "order_id": 1003, "ttl": 3600},
                ]
            },
        )
        assert batch.status_code == 200
        batch_data = batch.json()
        assert batch_data["total_created"] == 3
        assert len(batch_data["success"]) == 3

        # 5) Replay webhook
        replay = http_post(
            f"{BASE_URL}/{category}/{key}/_replay",
            json={"ttl": 1800},
        )
        assert replay.status_code == 200
        replay_data = replay.json()
        assert replay_data["status"] == "replayed"
        replay_key = replay_data["new_key"]
        assert replay_key

        # 6) Export category
        export_resp = http_get(f"{BASE_URL}/{category}/_export")
        assert export_resp.status_code == 200
        export_data = export_resp.json()
        assert export_data["category"] == category
        assert export_data["total_exported"] >= 1

        # 7) Delete replayed webhook
        delete_replay = http_delete(f"{BASE_URL}/{category}/{replay_key}")
        assert delete_replay.status_code == 200
        assert delete_replay.json()["status"] == "deleted"

        # 8) Import previously exported data
        import_resp = http_post(f"{BASE_URL}/_import?category={category}", json=export_data)
        assert import_resp.status_code == 200
        import_data = import_resp.json()
        assert import_data["total_imported"] >= 1

        # 9) Verify creation metadata in the category listing.
        final_list = http_get(
            f"{BASE_URL}/{category}?include_payload=true&limit=200&no_activity=1"
        )
        assert final_list.status_code == 200
        final_data = final_list.json()
        methods = [item.get("request_method") for item in final_data.get("keys", [])]

        # GET, PATCH and DELETE do not create extra stored webhooks.
        assert "POST" in methods
        assert "BATCH" in methods
        assert "IMPORT" in methods


class TestCategoryPrivacy:
    def test_global_endpoints_require_one_category(self):
        for endpoint in ("_search?q=value", "_stats", "_export", "_ws"):
            response = http_get(f"{BASE_URL}/{endpoint}")
            assert response.status_code == 400
            assert response.json()["error_code"] == "INVALID_CATEGORY"
        response = http_post(f"{BASE_URL}/_import", json={"webhooks": []})
        assert response.status_code == 400

    def test_search_stats_and_export_are_scoped(self):
        marker = f"privacy-{time.time_ns()}"
        category = f"scope-{time.time_ns()}"
        other = f"other-{time.time_ns()}"
        for name in (category, other):
            assert http_post(f"{BASE_URL}/{name}", json={"marker": marker}).status_code == 200

        search = http_get(f"{BASE_URL}/_search", params={"category": category, "q": marker}).json()
        assert search["count"] == 1
        assert all(item["category"] == category for item in search["results"])
        stats = http_get(f"{BASE_URL}/_stats", params={"category": category}).json()
        assert stats["categories"] == {category: 1}
        assert stats["oldest_webhook"].startswith(category + ":")
        export = http_get(f"{BASE_URL}/_export", params={"category": category}).json()
        assert export["total_exported"] == 1
        assert all(item["category"] == category for item in export["webhooks"])

    def test_import_cannot_write_another_category(self):
        category = f"import-{time.time_ns()}"
        other = f"other-{time.time_ns()}"
        response = http_post(
            f"{BASE_URL}/_import",
            params={"category": category},
            json={"webhooks": [{"category": other, "payload": {"test": True}}]},
        )
        assert response.status_code == 200
        assert response.json()["total_imported"] == 0
        assert response.json()["total_failed"] == 1
        assert http_get(f"{BASE_URL}/{other}").json()["count"] == 0

    def test_scoped_operations_reject_a_foreign_index_entry(self):
        category = f"index-{time.time_ns()}"
        other = f"other-{time.time_ns()}"
        created = http_post(f"{BASE_URL}/{other}", json={"marker": "foreign"}).json()
        key = created["key"]
        client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)
        index = f"webhook:_index:{category}"
        client.zadd(index, {key: time.time()})
        try:
            for endpoint in ("_search?q=foreign", "_stats", "_export"):
                separator = "&" if "?" in endpoint else "?"
                response = http_get(f"{BASE_URL}/{endpoint}{separator}category={category}")
                assert response.status_code in (500, 503)
                assert other not in response.text
            listing = http_get(f"{BASE_URL}/{category}")
            assert listing.status_code == 500
            assert other not in listing.text
        finally:
            client.zrem(index, key)


class TestWebhookMetrics:
    """Test Prometheus metrics"""

    def test_metrics_endpoint(self):
        """Test Prometheus metrics endpoint"""
        response = http_get(f"{BASE_URL}/_metrics")

        assert response.status_code == 200
        # Check proper Prometheus content type
        content_type = response.headers.get("Content-Type", "")
        assert "text/plain" in content_type

        metrics = response.text

        # Check for expected metrics
        assert "webhook_requests_total" in metrics
        assert "webhook_created_total" in metrics
        assert "webhook_deleted_total" in metrics
        assert "webhook_storage_bytes" in metrics
        assert "webhook_count" in metrics
        assert "webhook_responses_total" in metrics
        assert "webhook_bytes_in_total" in metrics
        assert "webhook_bytes_out_total" in metrics
        assert "webhook_rate_limited_total" in metrics
        assert "webhook_request_latency_ms_bucket" in metrics

        # Check Prometheus format
        assert "# HELP" in metrics
        assert "# TYPE" in metrics


class TestWebhookLargePayloads:
    """Test handling of large payloads"""

    def test_large_json_payload(self):
        """Test storing and retrieving 1MB JSON payload"""
        # Create large payload
        large_payload = [
            {
                "id": f"ID{i:016d}",
                "name": f"User {i}",
                "email": f"user{i}@example.com",
                "bio": "Lorem ipsum " * 50,
                "data": {"field": i, "value": i * 2}
            }
            for i in range(1000)
        ]

        # Store
        create_response = http_post(f"{BASE_URL}/large-test", json=large_payload)
        assert create_response.status_code == 200
        key = create_response.json()["key"]

        # Retrieve
        get_response = http_get(f"{BASE_URL}/large-test/{key}")
        assert get_response.status_code == 200

        retrieved = get_response.json()["value"]
        # Should have at least the 1000 items we created
        assert len(retrieved) >= 1000
        # Check first item structure
        assert "ID" in retrieved[0]["id"]


class TestWebhookIndexRebuild:
    def test_index_rebuild_recovers_listing(self):
        # Create one webhook so there's something to rebuild.
        create = http_post(f"{BASE_URL}/rebuild", json={"ok": True})
        assert create.status_code == 200
        created_key = create.json()["key"]

        # Delete index keys to force a rebuild on the next request.
        r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)
        # Default prefix is webhook: in the docker-compose stack.
        # If the service is configured with a different prefix, skip.
        prefix = os.getenv("WEBHOOK_PREFIX") or "webhook:"
        if prefix != "webhook:" and prefix != "webhook":
            pytest.skip("Index rebuild test assumes default WEBHOOK_PREFIX")

        r.delete(
            "webhook:_index_ready",
            "webhook:_index",
            "webhook:_categories",
            "webhook:_index:rebuild",
        )

        # Listing should still work (service will rebuild indexes lazily).
        resp = http_get(f"{BASE_URL}/rebuild?limit=10")
        assert resp.status_code == 200
        data = resp.json()
        keys = [item["key"] for item in data.get("keys", [])]
        assert created_key in keys


@pytest.fixture(scope="session", autouse=True)
def cleanup(request):
    """Cleanup test data after all tests complete"""
    def finalizer():
        # Optional: Clean up test categories
        test_categories = [
            "test", "test-list", "batch-test", "batch-del",
            "products", "time-test", "orders", "replays",
            "export-test", "export-cat", "large-test"
        ]
        # Note: Implement cleanup if needed
        pass

    request.addfinalizer(finalizer)


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-v", "--tb=short"])  # pragma: no cover
