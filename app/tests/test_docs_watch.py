"""Тесты docs watcher: снимки, diff, severity, conditional GET, CLI-контракт."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.docs_watch import (
    ConfigError,
    DEFAULT_MAX_BYTES,
    Response,
    load_config,
    normalize_text,
    run,
    summarize,
)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class FakeFetch:
    """Детерминированный сетевой слой: ответы по URL, запись вызовов."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, etag, modified):
        self.calls.append({"url": url, "etag": etag, "modified": modified})
        response = self.responses[url]
        if isinstance(response, list):
            if len(response) > 1:
                return response.pop(0)
            return response[0]
        return response


class DocsWatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "runs" / "docs"
        self.config = Path(self.tmp.name) / "watch.json"
        self.write_config(
            [
                {"id": "direct", "url": "https://example.test/direct", "severity_hint": "api"},
                {"id": "max", "url": "https://example.test/max", "severity_hint": "api"},
            ]
        )

    def write_config(self, sources):
        self.config.write_text(json.dumps({"sources": sources}), encoding="utf-8")

    def source(self, source_id):
        return next(s for s in json.loads(self.config.read_text())["sources"]
                    if s["id"] == source_id)

    def events(self):
        path = self.root / "events.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    # 1. Первый прогон сохраняет снапшот и не считает это изменением.
    def test_first_run_saves_snapshot_without_event(self):
        text = "Старая документация API\nвторая строка"
        fetch = FakeFetch({
            "https://example.test/direct": Response(200, text, content_type="text/plain"),
            "https://example.test/max": Response(200, "MAX docs", content_type="text/plain"),
        })

        report = run(self.config, self.root, fetch, source_ids=["direct"])

        self.assertFalse(report.changed)
        self.assertEqual(report.exit_code, 0)
        expected_sha = sha256(text)
        source_dir = self.root / "direct"
        self.assertEqual((source_dir / f"{expected_sha}.txt").read_text(encoding="utf-8"), text)
        self.assertEqual((source_dir / "latest.txt").read_text(encoding="utf-8"), text)
        meta = json.loads((source_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["sha"], expected_sha)
        self.assertEqual(meta["url"], "https://example.test/direct")
        self.assertEqual(self.events(), [])

    # 2. Повторный прогон с тем же текстом (304 или тот же sha) не пишет событие.
    def test_unchanged_run_writes_no_event(self):
        text = "одинаковый текст"
        fetch = FakeFetch({
            "https://example.test/direct": [
                Response(200, text, content_type="text/plain", etag='"v1"'),
                Response(304, "", etag='"v1"'),
            ],
        })

        run(self.config, self.root, fetch, source_ids=["direct"])
        report = run(self.config, self.root, fetch, source_ids=["direct"])

        self.assertFalse(report.changed)
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(self.events(), [])
        self.assertEqual([r.status for r in report.results], ["unchanged"])

    # 3. Изменённый текст -> событие changed с old/new sha и снапшотом.
    def test_changed_text_emits_event_with_snapshot(self):
        old_text = "старый текст\nстрока два"
        new_text = "новый текст\nстрока два"
        url = "https://example.test/direct"
        fetch = FakeFetch({
            url: [
                Response(200, old_text, content_type="text/plain"),
                Response(200, new_text, content_type="text/plain"),
            ],
        })

        run(self.config, self.root, fetch, source_ids=["direct"])
        report = run(self.config, self.root, fetch, source_ids=["direct"])

        self.assertTrue(report.changed)
        self.assertEqual(report.exit_code, 10)
        events = self.events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["source"], "direct")
        self.assertEqual(event["url"], url)
        self.assertEqual(event["old_sha"], sha256(old_text))
        self.assertEqual(event["new_sha"], sha256(new_text))
        self.assertEqual(event["severity"], "changed")
        self.assertIn("новый текст", event["summary"])
        self.assertTrue(event["at"])
        snapshot = self.root / event["snapshot"]
        self.assertEqual(snapshot.read_text(encoding="utf-8"), new_text)
        self.assertLessEqual(len(event["summary"]), 1000)

    # 4. Diff с deprecated/удалён -> breaking.
    def test_diff_with_breaking_words_is_breaking(self):
        url = "https://example.test/direct"
        fetch = FakeFetch({
            url: [
                Response(200, "Метод method.v1 работает", content_type="text/plain"),
                Response(200, "Метод method.v1 удалён, используйте method.v2",
                         content_type="text/plain"),
            ],
        })

        run(self.config, self.root, fetch, source_ids=["direct"])
        report = run(self.config, self.root, fetch, source_ids=["direct"])

        self.assertTrue(report.changed)
        self.assertEqual(self.events()[-1]["severity"], "breaking")

    def test_english_deprecated_is_breaking(self):
        url = "https://example.test/direct"
        fetch = FakeFetch({
            url: [
                Response(200, "GET /v1/items", content_type="text/plain"),
                Response(200, "GET /v1/items is deprecated", content_type="text/plain"),
            ],
        })
        run(self.config, self.root, fetch, source_ids=["direct"])
        run(self.config, self.root, fetch, source_ids=["direct"])
        self.assertEqual(self.events()[-1]["severity"], "breaking")

    # 5. Только форматирование -> docs-only, событие всё равно пишется.
    def test_formatting_only_change_is_docs_only(self):
        url = "https://example.test/direct"
        old_text = "<html><body><p>Hello   API</p></body></html>"
        new_text = "<html><body><div>Hello API</div></body></html>"
        fetch = FakeFetch({
            url: [
                Response(200, old_text, content_type="text/html; charset=utf-8"),
                Response(200, new_text, content_type="text/html; charset=utf-8"),
            ],
        })

        run(self.config, self.root, fetch, source_ids=["direct"])
        report = run(self.config, self.root, fetch, source_ids=["direct"])

        self.assertTrue(report.changed)
        events = self.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["severity"], "docs-only")
        self.assertEqual(events[0]["old_sha"], events[0]["new_sha"])
        self.assertTrue((self.root / events[0]["snapshot"]).is_file())

    # 6. Conditional GET: второй вызов передаёт сохранённый ETag.
    def test_conditional_get_passes_saved_etag(self):
        url = "https://example.test/direct"
        fetch = FakeFetch({
            url: [
                Response(200, "текст", content_type="text/plain",
                         etag='"etag-1"', last_modified="Mon, 01 Dec 2025 10:00:00 GMT"),
                Response(304, "", etag='"etag-1"'),
            ],
        })

        run(self.config, self.root, fetch, source_ids=["direct"])
        run(self.config, self.root, fetch, source_ids=["direct"])

        self.assertEqual(fetch.calls[0]["etag"], None)
        self.assertEqual(fetch.calls[1]["etag"], '"etag-1"')
        self.assertEqual(fetch.calls[1]["modified"], "Mon, 01 Dec 2025 10:00:00 GMT")
        meta = json.loads((self.root / "direct" / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["etag"], '"etag-1"')

    # 7. Ответ больше max-bytes -> ошибка источника, остальные продолжаются.
    def test_response_over_max_bytes_is_source_error(self):
        fetch = FakeFetch({
            "https://example.test/direct": Response(200, "x" * 64,
                                                    content_type="text/plain"),
            "https://example.test/max": Response(200, "ok", content_type="text/plain"),
        })

        report = run(self.config, self.root, fetch, max_bytes=16)

        by_id = {r.source: r for r in report.results}
        self.assertEqual(by_id["direct"].status, "error")
        self.assertIn("max-bytes", by_id["direct"].error)
        self.assertEqual(by_id["max"].status, "initial")
        self.assertTrue((self.root / "max" / "latest.txt").is_file())
        self.assertFalse((self.root / "direct").exists())
        self.assertFalse(report.changed)
        self.assertEqual(report.exit_code, 1)

    # 8. Ошибка сети/HTTP 500 по одному источнику не роняет остальные.
    def test_source_failure_does_not_stop_other_sources(self):
        direct_url = "https://example.test/direct"
        max_url = "https://example.test/max"
        fetch = FakeFetch({
            direct_url: [
                Response(200, "старое", content_type="text/plain"),
                Response(500, "server error", content_type="text/plain"),
            ],
            max_url: [
                Response(200, "MAX v1", content_type="text/plain"),
                Response(200, "MAX v2 breaking", content_type="text/plain"),
            ],
        })

        run(self.config, self.root, fetch)
        report = run(self.config, self.root, fetch)

        by_id = {r.source: r for r in report.results}
        self.assertEqual(by_id["direct"].status, "error")
        self.assertIn("500", by_id["direct"].error)
        self.assertEqual(by_id["max"].status, "changed")
        self.assertTrue(report.changed)
        self.assertEqual(report.exit_code, 10)
        self.assertEqual([e["source"] for e in self.events()], ["max"])

    # 9. --dry-run ничего не пишет.
    def test_dry_run_writes_nothing(self):
        url = "https://example.test/direct"
        fetch = FakeFetch({
            url: [
                Response(200, "версия 1", content_type="text/plain"),
                Response(200, "версия 2", content_type="text/plain"),
            ],
        })

        report = run(self.config, self.root, fetch, source_ids=["direct"], dry_run=True)
        self.assertFalse(self.root.exists())
        self.assertFalse(report.changed)

        run(self.config, self.root,
            FakeFetch({url: Response(200, "версия 1", content_type="text/plain")}),
            source_ids=["direct"])
        before = {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob("*") if path.is_file()
        }
        report = run(self.config, self.root,
                     FakeFetch({url: Response(200, "версия 2", content_type="text/plain")}),
                     source_ids=["direct"], dry_run=True)
        after = {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob("*") if path.is_file()
        }
        self.assertTrue(report.changed)
        self.assertEqual(before, after)
        self.assertEqual(self.events(), [])

    # 10. Конфиг с дублем id -> ошибка конфигурации.
    def test_duplicate_source_id_is_config_error(self):
        self.write_config([
            {"id": "direct", "url": "https://example.test/a"},
            {"id": "direct", "url": "https://example.test/b"},
        ])
        with self.assertRaises(ConfigError):
            load_config(self.config)

    def test_missing_source_id_is_config_error(self):
        self.write_config([{"url": "https://example.test/a"}])
        with self.assertRaises(ConfigError):
            load_config(self.config)


class NormalizationTest(unittest.TestCase):
    def test_html_is_reduced_to_text_without_tags(self):
        text = normalize_text(
            "<html><head><style>x{}</style><script>bad()</script></head>"
            "<body><h1>Заголовок</h1><p>Текст&nbsp;API</p></body></html>",
            "text/html",
        )
        self.assertNotIn("<", text)
        self.assertNotIn("bad()", text)
        self.assertIn("Заголовок", text)
        self.assertIn("Текст API", text)

    def test_plain_and_json_are_kept_as_is(self):
        raw = '{"sources":   []}\n'
        self.assertEqual(normalize_text(raw, "application/json"), raw)

    def test_whitespace_only_html_difference_normalizes_away(self):
        self.assertEqual(
            normalize_text("<p>a   b</p>", "text/html"),
            normalize_text("<div>a b</div>", "text/html"),
        )

    def test_summary_is_bounded(self):
        old = "\n".join(f"old line {i}" for i in range(50))
        new = "\n".join(f"new line {i}" for i in range(50))
        summary = summarize(old, new, limit=5)
        self.assertLessEqual(len(summary.splitlines()), 5)
        self.assertLessEqual(len(summary), 1000)


class ConfigAndDefaultsTest(unittest.TestCase):
    def test_default_max_bytes_is_two_mib(self):
        self.assertEqual(DEFAULT_MAX_BYTES, 2 * 1024 * 1024)

    def test_repository_config_is_valid(self):
        config = load_config(Path(__file__).resolve().parents[1] / "docs" / "watch.json")
        ids = [source["id"] for source in config]
        self.assertEqual(
            ids,
            ["direct", "metrica", "wordstat", "disk", "audience", "max", "callibri"],
        )
        for source in config:
            self.assertTrue(source["url"].startswith("https://"), source["url"])
            self.assertEqual(source["severity_hint"], "api")


class DeployUnitsTest(unittest.TestCase):
    def test_service_runs_watcher_as_mais(self):
        root = Path(__file__).resolve().parents[1]
        service = (root / "deploy" / "mais-mcp-docs-watch.service").read_text(encoding="utf-8")
        self.assertIn("User=mais", service)
        self.assertIn("WorkingDirectory=/srv/mais/mcp/app", service)
        self.assertIn(
            "ExecStart=/srv/mais/mcp/venv/bin/python "
            "scripts/docs_watch.py --check",
            service,
        )
        self.assertIn("ReadWritePaths=/srv/data/mcp", service)

    def test_timer_is_daily_and_persistent(self):
        root = Path(__file__).resolve().parents[1]
        timer = (root / "deploy" / "mais-mcp-docs-watch.timer").read_text(encoding="utf-8")
        self.assertIn("OnCalendar=daily", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("Unit=mais-mcp-docs-watch.service", timer)


if __name__ == "__main__":
    unittest.main()
