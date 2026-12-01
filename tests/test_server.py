from __future__ import annotations

import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.server import STATIC_DIR, create_server


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.notes_dir = Path(self._tmp.name) / "notes"
        self.server = create_server(host="127.0.0.1", port=0, notes_dir=self.notes_dir, static_dir=STATIC_DIR)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)
        self._tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        req_headers = dict(headers or {})
        raw_body: bytes | None = None
        if body is not None:
            raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
        conn.request(method, path, body=raw_body, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        content_type = resp.getheader("Content-Type", "")
        conn.close()
        return resp.status, content_type, data

    def test_rejects_disallowed_host_header(self) -> None:
        status, _, _ = self._request("GET", "/api/overview", headers={"Host": "evil.example:8015"})
        self.assertEqual(status, 403)

    def test_serves_static_and_crud_flow_with_mtime_check(self) -> None:
        status, ctype, html_bytes = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("Second Brain", html_bytes.decode("utf-8"))
        self.assertIn("Переіндексувати", html_bytes.decode("utf-8"))

        status, _, js_bytes = self._request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("loadOverviewAndNotes", js_bytes.decode("utf-8"))

        # Create note in Inbox
        status, _, created_raw = self._request(
            "POST",
            "/api/notes",
            body={
                "title": "Тест UART",
                "tags": ["uart", "stm32"],
                "source": "власний конспект",
                "body": "## Короткий зміст\n\nПосилання на [[Відсутня]].",
            },
        )
        self.assertEqual(status, 201)
        created_note = json.loads(created_raw.decode("utf-8"))["note"]
        self.assertEqual(created_note["rel_path"], "Inbox/Тест UART.md")
        self.assertIn("wikilink-broken", created_note["rendered_html"])

        # Search
        status, _, search_raw = self._request("GET", f"/api/notes?q={quote('UART')}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(search_raw.decode("utf-8"))["total"], 1)

        # Cyrillic case-insensitive search and empty search result
        status, _, cyr_raw = self._request("GET", f"/api/notes?q={quote('ТЕСТ')}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(cyr_raw.decode("utf-8"))["total"], 1)

        status, _, empty_raw = self._request("GET", f"/api/notes?q={quote('немає_такої_нотатки')}")
        self.assertEqual(status, 200)
        empty_payload = json.loads(empty_raw.decode("utf-8"))
        self.assertEqual(empty_payload["total"], 0)
        self.assertEqual(empty_payload["notes"], [])

        # Update with valid mtime
        status, _, updated_raw = self._request(
            "PUT",
            "/api/note",
            body={
                "rel_path": created_note["rel_path"],
                "expected_mtime_ns": created_note["mtime_ns"],
                "title": "Тест UART",
                "type": "inbox",
                "status": "active",
                "tags": ["uart"],
                "source": "власний конспект",
                "body": "Оновлений текст.",
            },
        )
        self.assertEqual(status, 200)

        # Update with stale mtime -> 409 Conflict
        status, _, _ = self._request(
            "PUT",
            "/api/note",
            body={
                "rel_path": created_note["rel_path"],
                "expected_mtime_ns": created_note["mtime_ns"],
                "title": "Тест UART",
                "type": "inbox",
                "status": "active",
                "tags": ["uart"],
                "source": "власний конспект",
                "body": "Застарілий запис.",
            },
        )
        self.assertEqual(status, 409)

        # Reindex after external edit
        note_file = self.notes_dir / "Inbox" / "Тест UART.md"
        note_file.write_text(note_file.read_text(encoding="utf-8") + "\nЗовнішній маркер.\n", encoding="utf-8")
        status, _, reindex_raw = self._request("POST", "/api/reindex")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(reindex_raw.decode("utf-8"))["count"], 1)

        status, _, note_raw = self._request("GET", f"/api/note?path={quote('Inbox/Тест UART.md')}")
        self.assertEqual(status, 200)
        self.assertIn("Зовнішній маркер", json.loads(note_raw.decode("utf-8"))["note"]["body"])


if __name__ == "__main__":
    unittest.main()
