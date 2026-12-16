"""Минимальный Markdown → HTML для страницы документации."""

from __future__ import annotations

import html
import re


def e(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def md_inline(value: str) -> str:
    s = e(value)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    return s


def _plain(value: str) -> str:
    return re.sub(r"[`*]", "", value).strip()


def md_toc(text: str) -> list[dict]:
    toc: list[dict] = []
    section = 0
    fenced = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        if line.startswith("## ") or line.startswith("### "):
            section += 1
            title = line.lstrip("#").strip()
            toc.append({"id": f"section-{section}", "title": _plain(title),
                        "level": len(line) - len(line.lstrip("#"))})
    return toc


def _md_to_html(text: str, toc: list[dict]) -> str:
    out: list[str] = []
    section = 0
    para: list[str] = []
    buf: list[str] = []
    lst: str | None = None
    code: str | None = None

    def flush_para() -> None:
        nonlocal para
        if para:
            out.append("<p>" + " ".join(md_inline(x) for x in para) + "</p>")
            para = []

    def close_list() -> None:
        nonlocal lst
        if lst:
            out.append(f"</{lst}>")
            lst = None

    def flush_code() -> None:
        nonlocal buf
        if code is not None:
            out.append("<pre><code>" + e("\n".join(buf)) + "</code></pre>")
            buf = []

    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            if code is None:
                flush_para()
                close_list()
                code = line[3:].strip()
                buf = []
            else:
                flush_code()
                code = None
            continue
        if code is not None:
            buf.append(raw)
            continue
        if not line.strip():
            flush_para()
            close_list()
            continue
        if line.startswith("#"):
            flush_para()
            close_list()
            level = len(line) - len(line.lstrip("#"))
            tag = "h1" if level == 1 else "h2" if level == 2 else "h3"
            if level == 1:
                out.append(f"<h1>{md_inline(line[level:].strip())}</h1>")
            else:
                section += 1
                title = line[level:].strip()
                toc.append({"id": f"section-{section}", "title": _plain(title),
                            "level": level})
                out.append(f'<{tag} id="section-{section}">'
                           f"{md_inline(title)}</{tag}>")
            continue
        numbered = re.match(r"^(\d+)\.\s+(.*)$", line)
        if numbered:
            flush_para()
            if lst != "ol":
                close_list()
                out.append("<ol>")
                lst = "ol"
            out.append(f"<li>{md_inline(numbered.group(2))}</li>")
            continue
        if line.startswith("- "):
            flush_para()
            if lst != "ul":
                close_list()
                out.append("<ul>")
                lst = "ul"
            out.append(f"<li>{md_inline(line[2:])}</li>")
            continue
        if lst and raw[:1] in (" ", "\t") and out and out[-1].endswith("</li>"):
            out[-1] = out[-1][:-5] + " " + md_inline(line.strip()) + "</li>"
            continue
        close_list()
        para.append(line)
    flush_para()
    close_list()
    flush_code()
    return "\n".join(out)




def md_render(text: str) -> tuple[str, list[dict]]:
    toc: list[dict] = []
    return _md_to_html(text, toc), toc


def md_to_html(text: str) -> str:
    return _md_to_html(text, [])
