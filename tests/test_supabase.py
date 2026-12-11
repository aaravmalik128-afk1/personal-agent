"""Supabase REST client tests - HTTP call inject karke, bina network."""

from __future__ import annotations

import json
import unittest

from agent.supabase import SupabaseClient, SupabaseError


class FakeHttp:
    def __init__(self, status: int = 200, body: str = "[]"):
        self.status = status
        self.body = body
        self.requests: list[dict] = []

    def __call__(self, method, url, headers, body, timeout):
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "body": json.loads(body) if body else None,
                "timeout": timeout,
            }
        )
        return self.status, self.body


class ClientTest(unittest.TestCase):
    def make(self, **kwargs) -> tuple[SupabaseClient, FakeHttp]:
        http = FakeHttp(**kwargs)
        client = SupabaseClient("https://abc.supabase.co/", "test-key", http=http, timeout=5)
        return client, http

    def test_select_builds_postgrest_query(self) -> None:
        client, http = self.make(body='[{"chat_id": 1}]')
        rows = client.select("conversations", {"chat_id": "eq.1", "select": "*", "limit": "1"})
        self.assertEqual(rows, [{"chat_id": 1}])
        req = http.requests[0]
        self.assertEqual(req["method"], "GET")
        self.assertIn("/rest/v1/conversations?", req["url"])
        self.assertIn("chat_id=eq.1", req["url"])
        self.assertEqual(req["headers"]["apikey"], "test-key")
        self.assertEqual(req["headers"]["Authorization"], "Bearer test-key")
        self.assertIsNone(req["body"])

    def test_insert_ignore_duplicates_prefer_header(self) -> None:
        client, http = self.make(body='[{"id": 7}]')
        client.insert("inbox", {"update_id": 5}, on_conflict="update_id", ignore_duplicates=True)
        req = http.requests[0]
        self.assertEqual(req["method"], "POST")
        self.assertIn("on_conflict=update_id", req["url"])
        self.assertIn("resolution=ignore-duplicates", req["headers"]["Prefer"])
        self.assertEqual(req["body"], [{"update_id": 5}])

    def test_upsert_uses_merge_duplicates(self) -> None:
        client, http = self.make(body="[]")
        client.insert("conversations", {"chat_id": 1}, on_conflict="chat_id")
        self.assertIn("resolution=merge-duplicates", http.requests[0]["headers"]["Prefer"])

    def test_update_and_delete(self) -> None:
        client, http = self.make(body='[{"id": 3, "processed": true}]')
        rows = client.update("inbox", {"id": "eq.3", "processed": "eq.false"}, {"processed": True})
        self.assertEqual(rows[0]["processed"], True)
        self.assertEqual(http.requests[0]["method"], "PATCH")
        client.delete("inbox", {"id": "eq.3"})
        self.assertEqual(http.requests[1]["method"], "DELETE")

    def test_error_message_surfaces_postgres_detail(self) -> None:
        http = FakeHttp(status=400, body='{"message": "duplicate key value", "code": "23505"}')
        client = SupabaseClient("https://abc.supabase.co", "secret-key", http=http)
        with self.assertRaises(SupabaseError) as ctx:
            client.insert("inbox", {"update_id": 1})
        message = str(ctx.exception)
        self.assertIn("duplicate key value", message)
        self.assertNotIn("secret-key", message)

    def test_network_failure_wrapped(self) -> None:
        def boom(*_args, **_kwargs):
            raise SupabaseError("Supabase tak nahi pahuncha: down")

        client = SupabaseClient("https://abc.supabase.co", "k", http=boom)
        with self.assertRaises(SupabaseError):
            client.select("inbox")

    def test_missing_config_rejected(self) -> None:
        with self.assertRaises(SupabaseError):
            SupabaseClient("", "key")
        with self.assertRaises(SupabaseError):
            SupabaseClient("https://x.supabase.co", "")

    def test_empty_body_returns_empty_list(self) -> None:
        client, _ = self.make(status=204, body="")
        self.assertEqual(client.delete("inbox", {"id": "eq.1"}), None)


if __name__ == "__main__":
    unittest.main()
