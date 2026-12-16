# Дизайн-система opencode.ai (снято 2026-12-01)

Локальный архив ассетов: `runs/opencode-research/` (не в git): `index.html`,
`assets/shell-*.css`, `assets/home-*.css`, `assets/entry-*.js`.

## Токены (из CSS)

| Токен | Light | Dark |
| --- | --- | --- |
| `--color-bg` | `#fff` (html `#fbfbfb`) | `#0c0c0e` |
| `--color-bg-surface` | `#f5f5f7` | `#161618` |
| `--color-bg-elevated` | `#fff` | `#1c1c1f` |
| `--color-text` | `#1d1d1f` | `#fff` |
| `--color-text-secondary` | `#424245` | `#c7c7cc` |
| `--color-text-muted` | `#6e6e73` | `#a1a1a6` |
| `--color-border` | `#d2d2d7` | `#38383a` |
| `--color-border-muted` | `#e5e5ea` | `#2c2c2e` |
| `--color-accent` | `#007aff` | `#007aff` |
| `--color-success` | `#30d158` | `#30d158` |

Шрифты: **OpenMono** (заголовки, навигация, код; есть cyrillic-подмножество)
и **Inter** (текст). Размеры: `2xs .6875rem` … `9xl 8rem`; базовый текст 16px.

## Компоненты

- **Рейл**: фиксированный слева, 201px, нумерованные пункты `[1] … [7]` моноширинным.
- **H1**: OpenMono 400, clamp ~46px, `letter-spacing:-1.3px`, line-height 1.05.
- **Кнопки**: 36px высота, без скруглений; primary — чёрный фон/белый текст
  (в тёмной теме инвертируется), secondary — прозрачный с рамкой.
- **Карточки продуктов**: чёрные, без скруглений, минимум ~250px, текст/терминал
  внизу; в тёмной теме — `#161618`.
- **Ссылки**: только акцент `#007aff`.
- **Тема**: три состояния System → Light → Dark, кнопка в футере рейла,
  `localStorage`, `prefers-color-scheme` как системный дефолт.
- **AI-режим**: ссылка «View this page as Markdown» ведёт на `/index.md`;
  мы используем `?format=markdown` и `Content-Type: text/markdown`.

## Что перенесено

`ui/render.py` — токены, рейл, кнопки, карточки, сетки, тёмная тема,
переключатель и AI-ссылка. `ui/markdown.py` — Markdown-версии страниц.
`admin.py` — логин и админка в той же системе. Шрифты не копировались:
используется системный `ui-monospace`/`Inter` с теми же метриками.
