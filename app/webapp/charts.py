"""SVG-графики для страницы данных (вектор, без HTML-страниц)."""

from __future__ import annotations

from markupsafe import Markup

def e(value):
    from markupsafe import escape
    return escape(value)


_MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн",
            "июл", "авг", "сен", "окт", "ноя", "дек"]


def _num(value: int) -> str:
    return f"{int(value):,}".replace(",", " ")


def _date_label(value) -> str:
    raw = str(value)
    try:
        d = __import__("datetime").date.fromisoformat(raw[:10])
        return f"{d.day} {_MONTHS[d.month - 1]}"
    except ValueError:
        return raw


def svg_stacked(rows: list[dict], labels: list[str], colors: dict, mode: str = "area") -> str:
    """Stacked vertical bars. mode: area (daily), bars (weekly), share (100%)."""
    width, height = 1000, 260
    n = max(1, len(rows))
    gap = width / max(1, n)
    bar_w = min(28.0, gap * (0.7 if mode == "bars" else 0.58))
    totals = [sum(r["sources"].values()) for r in rows]
    max_total = max(totals or [1]) or 1
    parts: list[str] = []
    for i, row in enumerate(rows):
        total = totals[i]
        date = str(row.get("week", row.get("date", "")))
        date_label = _date_label(date)
        x = gap * i + (gap - bar_w) / 2
        parts.append(f'<g class="chart-bar" data-date="{e(date)}" '
                     f'data-date-label="{e(date_label)}" data-total="{total}">')
        parts.append(f'<rect class="chart-hit" x="{gap * i:.2f}" y="0" width="{gap:.2f}" '
                     f'height="{height}" fill="transparent"/>')
        if not total:
            parts.append("</g>")
            continue
        stack = 0.0
        for code in labels:
            value = row["sources"].get(code, 0)
            if not value:
                continue
            if mode == "share":
                seg_h = value / total * height
            else:
                seg_h = value / max_total * height
            y = height - stack - seg_h
            share = value / total * 100
            parts.append(
                f'<rect class="chart-seg" x="{x:.2f}" y="{y:.2f}" width="{bar_w:.2f}" '
                f'height="{seg_h:.2f}" fill="{colors[code]}" data-share="{share:.1f}" '
                f'data-code="{e(code)}" data-value="{value}">'
                f'<title>{e(date_label)} · {e(code)}: {_num(value)}</title></rect>')
            stack += seg_h
        parts.append("</g>")
    parts.append(f'<line class="chart-baseline" x1="0" y1="{height}" x2="{width}" y2="{height}"/>')
    return "".join(parts)


def axis_labels(rows: list[dict], key: str = "date", count: int = 4,
                totals: bool = False) -> str:
    if not rows:
        return ""
    n = len(rows)
    idx = set(sorted({round(i * (n - 1) / (count - 1)) for i in range(count)}))
    out = []
    for i, row in enumerate(rows):
        label = _date_label(row[key])
        if i not in idx:
            out.append('<span class="axis-off"></span>')
            continue
        if totals:
            total = sum(row["sources"].values()) if "sources" in row else row.get("total", 0)
            out.append(f'<span class="axis-on"><b>{_num(total)}</b><small>{e(label)}</small></span>')
        else:
            out.append(f'<span class="axis-on">{e(label)}</span>')
    return "".join(out)
