from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.markdown_render import render_markdown
from src.notes_store import (
    ConflictError,
    NotesStore,
    ValidationError,
    parse_frontmatter,
)


class NotesStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.notes_dir = Path(self._tmp.name) / "notes"
        self.store = NotesStore(self.notes_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_create_inbox_note_and_search_technical_tokens(self) -> None:
        created = self.store.create_inbox_note(
            title="Таймери STM32",
            body="Налаштування RCC_AHB1ENR за адресою 0x40023830 та [[Відсутня нотатка]].",
            tags=["stm32", "timers"],
        )
        self.assertEqual(created["category"], "Inbox")
        self.assertTrue((self.notes_dir / "Inbox" / "Таймери STM32.md").exists())

        self.assertEqual(len(self.store.search_notes(query="RCC_AHB1ENR")), 1)
        self.assertEqual(len(self.store.search_notes(query="rcc_ahb1enr")), 1)
        self.assertEqual(len(self.store.search_notes(query="0x40023830")), 1)
        self.assertEqual(len(self.store.search_notes(query="таймери")), 1)
        self.assertEqual(len(self.store.search_notes(tag="timers")), 1)
        self.assertEqual(len(self.store.search_notes(category="Resources")), 0)

        detail = self.store.get_note("Inbox/Таймери STM32.md")
        self.assertEqual(detail["outlinks"][0]["exists"], False)

    def test_preserves_unknown_yaml_fields_and_checks_mtime(self) -> None:
        note_path = self.notes_dir / "Resources" / "Регістри SPI.md"
        note_path.write_text(
            "---\n"
            "title: Регістри SPI\n"
            "created: 2026-12-01\n"
            "updated: 2026-12-01\n"
            "type: resource\n"
            "status: active\n"
            "tags: [spi]\n"
            "source: власний конспект\n"
            "custom_course: АСКС\n"
            "custom_list:\n"
            "  - SPI1\n"
            "  - SPI2\n"
            "---\n\n"
            "Тіло нотатки.\n",
            encoding="utf-8",
        )
        self.store.reindex()
        detail = self.store.get_note("Resources/Регістри SPI.md")

        updated = self.store.update_note(
            rel_path="Resources/Регістри SPI.md",
            expected_mtime_ns=int(detail["mtime_ns"]),
            title="Регістри SPI",
            body="Оновлене тіло.",
            note_type="resource",
            status="active",
            tags=["spi", "stm32"],
            source="власний конспект",
        )
        raw_after = note_path.read_text(encoding="utf-8")
        self.assertIn("custom_course: АСКС", raw_after)
        self.assertIn("  - SPI1", raw_after)

        # Simulate external VS Code edit changing mtime
        old_mtime = int(updated["mtime_ns"])
        note_path.write_text(raw_after + "\nЗовнішня правка\n", encoding="utf-8")
        stat = note_path.stat()
        if stat.st_mtime_ns == old_mtime:
            os.utime(note_path, ns=(stat.st_atime_ns, old_mtime + 1_000_000))

        with self.assertRaises(ConflictError):
            self.store.update_note(
                rel_path="Resources/Регістри SPI.md",
                expected_mtime_ns=old_mtime,
                title="Регістри SPI",
                body="Стара вкладка",
                note_type="resource",
                status="active",
                tags=["spi"],
                source="власний конспект",
            )

    def test_wikilinks_case_insensitive_and_backlinks(self) -> None:
        self.store.create_inbox_note(title="Нотатка А", body="Посилання на [[нотатка б]].")
        self.store.create_inbox_note(title="Нотатка Б", body="Назад до [[НОТАТКА А]].")

        detail_a = self.store.get_note("Inbox/Нотатка А.md")
        detail_b = self.store.get_note("Inbox/Нотатка Б.md")
        self.assertEqual(len(detail_a["backlinks"]), 1)
        self.assertEqual(detail_a["backlinks"][0]["title"], "Нотатка Б")
        self.assertEqual(len(detail_b["backlinks"]), 1)
        self.assertEqual(detail_b["backlinks"][0]["title"], "Нотатка А")

    def test_windows_filename_and_path_traversal_validation(self) -> None:
        for bad_title in ["CON", "NUL", "a:b", "a/b", "..", ""]:
            with self.assertRaises(ValidationError):
                self.store.create_inbox_note(title=bad_title)

        with self.assertRaises(ValidationError):
            self.store.get_note("../secret.md")
        with self.assertRaises(ValidationError):
            self.store.get_note("Resources/sub/file.md")

    def test_parse_frontmatter_crlf_and_bom(self) -> None:
        meta, unknown, body = parse_frontmatter(
            "\ufeff---\r\ntitle: Тест\r\ntags:\r\n  - a\r\n  - b\r\nextra: 123\r\n---\r\n\r\nПривіт\r\n"
        )
        self.assertEqual(meta["title"], "Тест")
        self.assertEqual(meta["tags"], ["a", "b"])
        self.assertEqual(unknown[0][0], "extra")
        self.assertEqual(body.strip(), "Привіт")


class MarkdownRenderTests(unittest.TestCase):
    def test_escapes_html_and_blocks_javascript_urls(self) -> None:
        html_out = render_markdown(
            "<script>alert(1)</script>\n\n[клік](javascript:alert(1))",
            {},
        )
        self.assertNotIn("<script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertNotIn('href="javascript:', html_out)

    def test_renders_code_blocks_tables_and_wikilinks(self) -> None:
        md = (
            "Посилання: [[Конвеєр інструкцій RISC-V]] і [[Невідома]].\n\n"
            "| Регістр | Значення |\n"
            "| :--- | :--- |\n"
            "| `CR1` | `1` |\n\n"
            "```c\nint a = arr[[0]];\n```\n"
        )
        out = render_markdown(md, {"конвеєр інструкцій risc-v": "Resources/Конвеєр інструкцій RISC-V.md"})
        self.assertIn('data-rel-path="Resources/Конвеєр інструкцій RISC-V.md"', out)
        self.assertIn("wikilink-broken", out)
        self.assertIn("<table><thead><tr><th>Регістр</th><th>Значення</th></tr></thead>", out)
        self.assertIn('<pre><code data-lang="c">int a = arr[[0]];</code></pre>', out)


if __name__ == "__main__":
    unittest.main()
