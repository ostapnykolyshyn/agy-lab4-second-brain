from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

try:
    from src.markdown_render import render_markdown
    from src.notes_store import (
        ConflictError,
        NoteNotFoundError,
        NotesStore,
        ValidationError,
    )
except ImportError:
    from markdown_render import render_markdown
    from notes_store import (
        ConflictError,
        NoteNotFoundError,
        NotesStore,
        ValidationError,
    )

HOST = "127.0.0.1"
PORT = 8015

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_NOTES_DIR = PROJECT_ROOT / "notes"
STATIC_DIR = Path(__file__).resolve().parent / "static"

_STATIC_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}


class SecondBrainServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], store: NotesStore, static_dir: Path) -> None:
        self.store = store
        self.static_dir = static_dir.resolve()
        super().__init__(server_address, SecondBrainHandler)
        bound_port = self.server_address[1]
        self.allowed_hosts = {
            f"127.0.0.1:{bound_port}",
            f"localhost:{bound_port}",
        }


class SecondBrainHandler(BaseHTTPRequestHandler):
    server: SecondBrainServer

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console output concise and UTF-8 safe.
        pass

    def _check_host(self) -> bool:
        host_header = (self.headers.get("Host") or "").strip().lower()
        if host_header not in self.server.allowed_hosts:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "Заборонений заголовок Host. Доступ дозволено лише з 127.0.0.1."},
            )
            return False
        return True

    def _send_common_headers(self, content_type: str, content_length: int) -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(content_length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self'",
        )
        self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_common_headers("application/json; charset=utf-8", len(body))
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, rel_file: str) -> None:
        clean_name = rel_file.strip("/")
        target = (self.server.static_dir / clean_name).resolve()
        if not target.is_relative_to(self.server.static_dir) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Статичний файл не знайдено."})
            return
        mime = _STATIC_MIME_TYPES.get(target.suffix.lower())
        if mime is None:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Непідтримуваний тип файлу."})
            return
        data = target.read_text(encoding="utf-8").encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self._send_common_headers(mime, len(data))
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            raise ValidationError("Порожнє тіло запиту.")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValidationError("Некоректний Content-Length.") from exc
        if length <= 0 or length > 512 * 1024:
            raise ValidationError("Неприпустимий розмір тіла запиту.")
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("Некоректний JSON (очікується UTF-8).") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("Очікується JSON-об'єкт.")
        return parsed

    def _with_rendered_html(self, note_detail: dict[str, Any]) -> dict[str, Any]:
        title_index = self.server.store.get_title_index()
        note_detail["rendered_html"] = render_markdown(note_detail["body"], title_index)
        return note_detail

    def do_GET(self) -> None:
        if not self._check_host():
            return

        parsed = urlparse(self.path)
        path = parsed.path
        query_params = parse_qs(parsed.query, keep_blank_values=True)

        try:
            if path in ("/", "/index.html"):
                self._send_static("index.html")
                return
            if path.startswith("/static/"):
                self._send_static(path[len("/static/") :])
                return
            if path == "/api/overview":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "categories": self.server.store.get_categories_summary(),
                        "tags": self.server.store.get_tags_summary(),
                    },
                )
                return
            if path == "/api/notes":
                q = query_params.get("q", [""])[0]
                category = query_params.get("category", [""])[0]
                tag = query_params.get("tag", [""])[0]
                notes = self.server.store.search_notes(query=q, category=category, tag=tag)
                self._send_json(HTTPStatus.OK, {"notes": notes, "total": len(notes)})
                return
            if path == "/api/note":
                rel_path = query_params.get("path", [""])[0]
                if not rel_path:
                    raise ValidationError("Параметр 'path' є обов'язковим.")
                note = self._with_rendered_html(self.server.store.get_note(rel_path))
                self._send_json(HTTPStatus.OK, {"note": note})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Маршрут не знайдено."})
        except ValidationError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except NoteNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})

    def do_POST(self) -> None:
        if not self._check_host():
            return

        path = urlparse(self.path).path
        try:
            if path == "/api/reindex":
                count = self.server.store.reindex()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "count": count,
                        "categories": self.server.store.get_categories_summary(),
                        "tags": self.server.store.get_tags_summary(),
                    },
                )
                return

            if path == "/api/notes":
                data = self._read_json_body()
                tags = data.get("tags", [])
                if not isinstance(tags, list):
                    raise ValidationError("Поле 'tags' має бути списком.")
                created = self.server.store.create_inbox_note(
                    title=str(data.get("title", "")),
                    body=str(data.get("body", "")),
                    tags=[str(t) for t in tags],
                    source=str(data.get("source", "власний конспект")),
                    note_type=str(data.get("type", "inbox")),
                    status=str(data.get("status", "inbox")),
                )
                self._send_json(HTTPStatus.CREATED, {"note": self._with_rendered_html(created)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Маршрут не знайдено."})
        except ValidationError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except ConflictError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})

    def do_PUT(self) -> None:
        if not self._check_host():
            return

        path = urlparse(self.path).path
        try:
            if path != "/api/note":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Маршрут не знайдено."})
                return

            data = self._read_json_body()
            tags = data.get("tags", [])
            if not isinstance(tags, list):
                raise ValidationError("Поле 'tags' має бути списком.")
            try:
                expected_mtime_ns = int(data["expected_mtime_ns"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValidationError("Поле 'expected_mtime_ns' є обов'язковим цілим числом.") from exc

            updated = self.server.store.update_note(
                rel_path=str(data.get("rel_path", "")),
                expected_mtime_ns=expected_mtime_ns,
                title=str(data.get("title", "")),
                body=str(data.get("body", "")),
                note_type=str(data.get("type", "resource")),
                status=str(data.get("status", "active")),
                tags=[str(t) for t in tags],
                source=str(data.get("source", "")),
            )
            self._send_json(HTTPStatus.OK, {"note": self._with_rendered_html(updated)})
        except ValidationError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except NoteNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ConflictError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})


def create_server(
    host: str = HOST,
    port: int = PORT,
    notes_dir: Path = DEFAULT_NOTES_DIR,
    static_dir: Path = STATIC_DIR,
) -> SecondBrainServer:
    store = NotesStore(notes_dir)
    return SecondBrainServer((host, port), store, static_dir)


def main() -> None:
    server = create_server()
    print(f"Second Brain запущено на http://{HOST}:{PORT} (PARA: {DEFAULT_NOTES_DIR})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nЗупинка сервера...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
