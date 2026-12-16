#!/usr/bin/env python3
"""Фоновый watcher документации вендоров.

Проверяет критические страницы документации, хранит нормализованные снапшоты,
считает diff и пишет события в JSONL. Никакого автодеплоя и никакого LLM:
источник истины — сохранённый текст и его хеш.

Запуск:
    .venv/bin/python scripts/docs_watch.py --check
    .venv/bin/python scripts/docs_watch.py --source direct --json

Коды выхода:
    0  — изменений нет;
    10 — есть изменения (для systemd/OnFailure-сценариев);
    2  — ошибка конфигурации;
    1  — ошибки источников при отсутствии изменений.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import unified_diff
from functools import partial
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "docs" / "watch.json"
DEFAULT_RUNS_DIR = ROOT / "runs" / "docs"
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 20.0
USER_AGENT = "mais-mcp-docs-watch/1.0"
SUMMARY_LINES = 5
SUMMARY_WIDTH = 160

# Слова, которые переводят изменение в breaking. Регистр не важен.
BREAKING_WORDS = (
    "deprecated",
    "removed",
    "breaking",
    "удалён",
    "удален",
    "прекращ",
    "больше не",
    "version",
)

_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4",
    "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}
_SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}
_PLAIN_TYPES = {
    "application/json",
    "application/jsonl",
    "application/x-ndjson",
    "text/markdown",
    "text/plain",
}
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class ConfigError(ValueError):
    """Некорректный docs/watch.json или аргументы CLI."""


class SourceError(RuntimeError):
    """Ошибка одного источника: сеть, HTTP, лимит размера, битый meta."""


@dataclass(frozen=True)
class Response:
    """Ответ сетевого слоя. Поля совпадают с контрактом инжектируемого fetch."""

    status: int
    text: str
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    content_type: str = ""


@dataclass
class SourceResult:
    source: str
    url: str
    status: str
    severity: Optional[str] = None
    old_sha: Optional[str] = None
    new_sha: Optional[str] = None
    summary: str = ""
    error: Optional[str] = None
    snapshot: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "url": self.url,
            "status": self.status,
            "severity": self.severity,
            "old_sha": self.old_sha,
            "new_sha": self.new_sha,
            "summary": self.summary,
            "error": self.error,
            "snapshot": self.snapshot,
        }


@dataclass
class Report:
    results: list[SourceResult] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    generated_at: str = ""
    dry_run: bool = False

    @property
    def errors(self) -> list[SourceResult]:
        return [result for result in self.results if result.status == "error"]

    @property
    def changed(self) -> bool:
        return any(result.status == "changed" for result in self.results)

    @property
    def exit_code(self) -> int:
        if self.changed:
            return 10
        if self.errors:
            return 1
        return 0

    def to_dict(self) -> dict:
        return {
            "generated_at": self.generated_at,
            "dry_run": self.dry_run,
            "changed": self.changed,
            "exit_code": self.exit_code,
            "results": [result.to_dict() for result in self.results],
            "events": self.events,
            "errors": [result.to_dict() for result in self.errors],
        }


class _TextExtractor(HTMLParser):
    """HTML -> простой текст. Скрипты и стили отбрасываются."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag.lower() in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def _is_plain_content_type(content_type: str) -> bool:
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if not mime:
        return False
    return mime in _PLAIN_TYPES or mime.endswith("+json") or mime.endswith("+markdown")


def normalize_text(text: str, content_type: str = "") -> str:
    """Нормализует текст для сравнения.

    Markdown/JSON/plain сохраняются как есть. HTML превращается в текст без
    тегов, пробелы внутри строк схлопываются, пустые строки удаляются.
    """
    if _is_plain_content_type(content_type):
        return text

    extractor = _TextExtractor()
    extractor.feed(text)
    extractor.close()
    lines = []
    for line in extractor.text().replace("\xa0", " ").splitlines():
        line = re.sub(r"[ \t\f\v]+", " ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def changed_lines(old: str, new: str) -> list[str]:
    """Строки unified diff без заголовков, с префиксами +/-."""
    if old == new:
        return []
    lines = []
    for line in unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith(("+", "-")):
            lines.append(line)
    return lines


def classify_diff(old: str, new: str) -> str:
    """breaking / changed по словам в изменённых строках."""
    haystack = "\n".join(changed_lines(old, new)).lower()
    if any(word in haystack for word in BREAKING_WORDS):
        return "breaking"
    return "changed"


def summarize(old: str, new: str, limit: int = SUMMARY_LINES) -> str:
    """Первые N изменённых строк, каждая не длиннее SUMMARY_WIDTH."""
    lines = []
    for line in changed_lines(old, new)[:limit]:
        sign, body = line[0], line[1:].strip()
        if len(body) > SUMMARY_WIDTH:
            body = body[: SUMMARY_WIDTH - 1] + "…"
        lines.append(f"{sign} {body}")
    return "\n".join(lines)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_config(path: Path | str) -> list[dict]:
    """Читает и валидирует конфиг источников."""
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        raise ConfigError("config must be an object with a 'sources' list")

    sources: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(data["sources"]):
        if not isinstance(item, dict):
            raise ConfigError(f"sources[{index}] must be an object")
        source_id = item.get("id")
        url = item.get("url")
        if not isinstance(source_id, str) or not _SOURCE_ID_RE.match(source_id):
            raise ConfigError(f"sources[{index}].id is invalid: {source_id!r}")
        if source_id in seen:
            raise ConfigError(f"duplicate source id: {source_id}")
        seen.add(source_id)
        if not isinstance(url, str):
            raise ConfigError(f"source {source_id}: url must be a string")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ConfigError(f"source {source_id}: invalid url: {url!r}")
        severity_hint = item.get("severity_hint", "api")
        if not isinstance(severity_hint, str):
            raise ConfigError(f"source {source_id}: severity_hint must be a string")
        sources.append({
            "id": source_id,
            "url": url,
            "severity_hint": severity_hint,
        })

    if not sources:
        raise ConfigError("config has no sources")
    return sources


def _read_meta(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError(f"corrupt meta.json: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("sha"), str):
        raise SourceError("corrupt meta.json: sha is missing")
    return data


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _write_json(path: Path, data: dict) -> None:
    _write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _append_event(path: Path, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()


def _persist(
    source_dir: Path,
    normalized: str,
    meta: dict,
    *,
    snapshot_name: str,
) -> None:
    _write_text(source_dir / f"{snapshot_name}.txt", normalized)
    _write_text(source_dir / "latest.txt", normalized)
    _write_json(source_dir / "meta.json", meta)


def _process_source(
    source: dict,
    root: Path,
    fetch: Callable[[str, Optional[str], Optional[str]], Response],
    max_bytes: int,
    dry_run: bool,
    now: datetime,
) -> tuple[SourceResult, Optional[dict]]:
    source_id = source["id"]
    url = source["url"]
    source_dir = root / source_id
    meta_path = source_dir / "meta.json"
    meta = _read_meta(meta_path)
    etag = meta.get("etag") if meta else None
    modified = meta.get("last_modified") if meta else None

    try:
        response = fetch(url, etag, modified)
    except SourceError:
        raise
    except Exception as exc:  # сеть, DNS, TLS, таймауты
        raise SourceError(f"fetch failed: {exc}") from exc

    status = int(response.status)
    if status == 304:
        if meta is None:
            raise SourceError("HTTP 304 without a cached snapshot")
        return SourceResult(source=source_id, url=url, status="unchanged",
                            old_sha=meta["sha"], new_sha=meta["sha"]), None
    if status != 200:
        raise SourceError(f"HTTP {status}")

    text = response.text or ""
    if len(text.encode("utf-8")) > max_bytes:
        raise SourceError(f"response exceeds max-bytes ({max_bytes})")

    normalized = normalize_text(text, response.content_type)
    new_sha = _sha256(normalized)
    raw_sha = _sha256(text)
    fetched_at = now.isoformat()
    new_meta = {
        "id": source_id,
        "url": url,
        "sha": new_sha,
        "raw_sha": raw_sha,
        "etag": response.etag if response.etag is not None else etag,
        "last_modified": (response.last_modified
                          if response.last_modified is not None else modified),
        "content_type": response.content_type,
        "fetched_at": fetched_at,
        "snapshot": f"{source_id}/{new_sha}.txt",
    }

    if meta is None:
        if not dry_run:
            _persist(source_dir, normalized, new_meta, snapshot_name=new_sha)
        return SourceResult(
            source=source_id, url=url, status="initial", new_sha=new_sha,
            snapshot=new_meta["snapshot"],
        ), None

    old_sha = meta["sha"]
    old_raw_sha = meta.get("raw_sha", old_sha)

    if old_sha == new_sha and old_raw_sha == raw_sha:
        # Контент прежний; обновляем только условные заголовки, если они изменились.
        if not dry_run and (new_meta["etag"] != etag
                            or new_meta["last_modified"] != modified):
            _write_json(meta_path, {**meta, **new_meta})
        return SourceResult(source=source_id, url=url, status="unchanged",
                            old_sha=old_sha, new_sha=new_sha), None

    old_snapshot = source_dir / f"{old_sha}.txt"
    try:
        old_text = old_snapshot.read_text(encoding="utf-8")
    except OSError:
        old_text = ""

    if old_sha == new_sha:
        severity = "docs-only"
        summary = "Изменения только в форматировании, текст не изменился."
    else:
        severity = classify_diff(old_text, normalized)
        summary = summarize(old_text, normalized)
        if not summary:
            summary = "Текст изменился, diff пуст после нормализации."

    snapshot_name = f"{source_id}/{new_sha}.txt"
    event = {
        "at": fetched_at,
        "source": source_id,
        "url": url,
        "old_sha": old_sha,
        "new_sha": new_sha,
        "severity": severity,
        "summary": summary,
        "snapshot": snapshot_name,
    }
    if not dry_run:
        _persist(source_dir, normalized, new_meta, snapshot_name=new_sha)
        _append_event(root / "events.jsonl", event)

    return SourceResult(
        source=source_id, url=url, status="changed", severity=severity,
        old_sha=old_sha, new_sha=new_sha, summary=summary,
        snapshot=snapshot_name,
    ), event


def run(
    config_path: Path | str,
    runs_dir: Path | str,
    fetch: Callable[[str, Optional[str], Optional[str]], Response],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    source_ids: Optional[Iterable[str]] = None,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> Report:
    """Проверяет источники. Сеть и запись инжектируются/управляются аргументами."""
    if max_bytes <= 0:
        raise ConfigError("max-bytes must be positive")
    if timeout <= 0:
        raise ConfigError("timeout must be positive")

    sources = load_config(config_path)
    if source_ids is not None:
        requested = list(source_ids)
        known = {source["id"] for source in sources}
        unknown = sorted(set(requested) - known)
        if unknown:
            raise ConfigError(f"unknown source id(s): {', '.join(unknown)}")
        wanted = set(requested)
        sources = [source for source in sources if source["id"] in wanted]

    now = now or datetime.now(timezone.utc)
    root = Path(runs_dir)
    report = Report(generated_at=now.isoformat(), dry_run=dry_run)

    for source in sources:
        try:
            result, event = _process_source(
                source, root, fetch, max_bytes, dry_run, now,
            )
        except SourceError as exc:
            result = SourceResult(
                source=source["id"], url=source["url"], status="error",
                error=str(exc),
            )
            event = None
        report.results.append(result)
        if event is not None:
            report.events.append(event)

    return report


def http_fetch(
    url: str,
    etag: Optional[str],
    modified: Optional[str],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> Response:
    """Реальный сетевой слой с conditional GET и лимитом ответа."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": ("text/html,application/xhtml+xml,application/json,"
                   "text/plain,text/markdown;q=0.9,*/*;q=0.8"),
        "Accept-Encoding": "identity",
    }
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified

    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise SourceError(f"response exceeds max-bytes ({max_bytes})")
            content_type = response.headers.get("Content-Type", "")
            charset = "utf-8"
            match = re.search(r"charset=([\w.-]+)", content_type, re.IGNORECASE)
            if match:
                charset = match.group(1)
            try:
                text = raw.decode(charset, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
            return Response(
                status=int(response.status),
                text=text,
                etag=response.headers.get("ETag"),
                last_modified=response.headers.get("Last-Modified"),
                content_type=content_type,
            )
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return Response(
                status=304,
                text="",
                etag=exc.headers.get("ETag") if exc.headers else None,
                last_modified=(exc.headers.get("Last-Modified")
                               if exc.headers else None),
            )
        return Response(
            status=int(exc.code),
            text="",
            etag=exc.headers.get("ETag") if exc.headers else None,
            last_modified=exc.headers.get("Last-Modified") if exc.headers else None,
        )


def _human_report(report: Report) -> str:
    lines = []
    for result in report.results:
        if result.status == "changed":
            lines.append(f"[changed] {result.source}: {result.severity}")
            if result.summary:
                for line in result.summary.splitlines():
                    lines.append(f"    {line}")
        elif result.status == "error":
            lines.append(f"[error]   {result.source}: {result.error}")
        else:
            lines.append(f"[{result.status}] {result.source}")
    lines.append(
        f"Итого: {len(report.results)} источников, "
        f"изменений {sum(1 for r in report.results if r.status == 'changed')}, "
        f"ошибок {len(report.errors)}"
        + (" (dry-run, ничего не записано)" if report.dry_run else "")
    )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Отслеживание изменений документации вендоров.",
    )
    parser.add_argument("--check", action="store_true",
                        help="проверить все источники (поведение по умолчанию)")
    parser.add_argument("--source", action="append", default=[], metavar="ID",
                        help="проверить только указанный источник (можно повторять)")
    parser.add_argument("--dry-run", action="store_true",
                        help="ничего не записывать на диск")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="вывести отчёт в JSON")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"таймаут запроса в секундах (по умолчанию {DEFAULT_TIMEOUT:g})")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES,
                        help=f"максимальный размер ответа (по умолчанию {DEFAULT_MAX_BYTES})")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                        help="путь к watch.json")
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR,
                        help="каталог снапшотов и events.jsonl")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    fetch = partial(http_fetch, timeout=args.timeout, max_bytes=args.max_bytes)
    try:
        report = run(
            args.config,
            args.runs_dir,
            fetch,
            timeout=args.timeout,
            max_bytes=args.max_bytes,
            source_ids=args.source or None,
            dry_run=args.dry_run,
        )
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(_human_report(report))
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
