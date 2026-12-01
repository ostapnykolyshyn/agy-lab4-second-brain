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

    def test_search_cyrillic_case_insensitive(self) -> None:
        self.store.create_inbox_note(
            title="Ієрархія кеш-пам'яті",
            body="Підсистема їжак, єдність і ґрунт для перевірки українських літер.",
            tags=["архітектура", "мікроконтролери"],
        )
        self.store.create_inbox_note(
            title="Протокол передачі даних",
            body="Опис шини SPI без згадки кешу.",
            tags=["шини"],
        )

        by_title = self.store.search_notes(query="ІЄРАРХІЯ")
        self.assertEqual(len(by_title), 1)
        self.assertEqual(by_title[0]["title"], "Ієрархія кеш-пам'яті")

        by_apostrophe = self.store.search_notes(query="КЕШ-ПАМ'ЯТІ")
        self.assertEqual(len(by_apostrophe), 1)

        by_ukrainian_letters = self.store.search_notes(query="ЇЖАК ЄДНІСТЬ ҐРУНТ")
        self.assertEqual(len(by_ukrainian_letters), 1)

        by_tag_query = self.store.search_notes(query="АРХІТЕКТУРА")
        self.assertEqual(len(by_tag_query), 1)

        by_tag_filter = self.store.search_notes(tag="МІКРОКОНТРОЛЕРИ")
        self.assertEqual(len(by_tag_filter), 1)

    def test_search_empty_results(self) -> None:
        self.store.create_inbox_note(
            title="Нотатка про UART",
            body="Послідовний інтерфейс мікроконтролера.",
            tags=["uart"],
        )

        self.assertEqual(self.store.search_notes(query="неіснуючий_термін_xyz"), [])
        self.assertEqual(self.store.search_notes(tag="відсутній_тег"), [])
        self.assertEqual(self.store.search_notes(category="Resources", query="UART"), [])
        self.assertEqual(self.store.search_notes(category="Inbox", query="UART неіснуюче"), [])

    def test_no_broken_wikilinks_in_vault(self) -> None:
        vault_dir = ROOT / "notes"
        vault_store = NotesStore(vault_dir)
        notes = vault_store.search_notes()
        self.assertGreater(len(notes), 0)

        title_index = vault_store.get_title_index()
        broken_links: list[tuple[str, str]] = []
        for summary in notes:
            detail = vault_store.get_note(summary["rel_path"])
            for link in detail["outlinks"]:
                if not link["exists"] or link["title"].casefold() not in title_index:
                    broken_links.append((summary["rel_path"], link["title"]))

        self.assertEqual(broken_links, [], f"Знайдено биті посилання в notes/: {broken_links}")

    def test_windows_edge_cases_validation_and_frontmatter_colon(self) -> None:
        # 1. Заборонені символи (: ? " / \) при створенні та редагуванні
        for bad_title in ['a:b', 'a?b', 'a"b', 'a/b', 'a\\b']:
            with self.assertRaises(ValidationError):
                self.store.create_inbox_note(title=bad_title)

        # 2. Зарезервовані імена Windows (CON, nul тощо)
        for reserved in ['CON', 'nul', 'Con', 'NUL.md', 'lpt1']:
            with self.assertRaises(ValidationError):
                self.store.create_inbox_note(title=reserved)

        # 3. Порожній і занадто довгий title
        for empty_title in ['', '   ']:
            with self.assertRaises(ValidationError):
                self.store.create_inbox_note(title=empty_title)
        with self.assertRaises(ValidationError):
            self.store.create_inbox_note(title='А' * 151)

        # 4. Колізія регістру при створенні та перейменуванні іншої нотатки
        first = self.store.create_inbox_note(title='Протокол MQTT', body='Текст 1')
        with self.assertRaises(ConflictError):
            self.store.create_inbox_note(title='протокол mqtt', body='Дубль')

        second = self.store.create_inbox_note(title='Інша нотатка', body='Текст 2')
        with self.assertRaises(ConflictError):
            self.store.update_note(
                rel_path=second['rel_path'],
                expected_mtime_ns=int(second['mtime_ns']),
                title='протокол mqtt',
                body='Текст 2',
                note_type='inbox',
                status='inbox',
                tags=[],
                source='власний конспект',
            )
        with self.assertRaises(ValidationError):
            self.store.update_note(
                rel_path=first['rel_path'],
                expected_mtime_ns=int(first['mtime_ns']),
                title='Протокол: MQTT',
                body='Текст 1',
                note_type='inbox',
                status='inbox',
                tags=[],
                source='власний конспект',
            )

        # 5. Frontmatter із двокрапкою в title (ручний запис або цитата в лапках)
        for raw_fm, expected_title in [
            ('---\ntitle: Тема: деталі\ncreated: 2026-12-01\n---\n\nТекст\n', 'Тема: деталі'),
            ('---\ntitle: "АСКС: огляд"\ncreated: 2026-12-01\n---\n\nТекст\n', 'АСКС: огляд'),
        ]:
            meta, _, _ = parse_frontmatter(raw_fm)
            self.assertEqual(meta['title'], expected_title)

    def test_case_only_rename_updates_filename_on_windows(self) -> None:
        created = self.store.create_inbox_note(title='Протокол MQTT', body='Опис протоколу.')
        updated = self.store.update_note(
            rel_path=created['rel_path'],
            expected_mtime_ns=int(created['mtime_ns']),
            title='протокол mqtt',
            body='Оновлений опис.',
            note_type='inbox',
            status='inbox',
            tags=['mqtt'],
            source='власний конспект',
        )
        self.assertEqual(updated['rel_path'], 'Inbox/протокол mqtt.md')
        self.assertEqual(updated['filename'], 'протокол mqtt.md')

        disk_files = [p.name for p in (self.notes_dir / 'Inbox').iterdir() if p.is_file()]
        self.assertEqual(disk_files, ['протокол mqtt.md'])

        self.store.reindex()
        reloaded = self.store.get_note('Inbox/протокол mqtt.md')
        self.assertEqual(reloaded['title'], 'протокол mqtt')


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
