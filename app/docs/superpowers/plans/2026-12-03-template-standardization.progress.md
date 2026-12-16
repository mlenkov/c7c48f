ledger: 2026-12-03T10:52:55Z
Baseline: 99 tests OK; theme.css hash recorded.
## Task 1: complete
- Deleted 7 dead root templates (base_public, cabinet, login, token_login, legal, docs, error).
- Added tests/test_templates.py with StrictUndefined for public/cabinet/admin/error.
- Fixed optional vars: theme_toggle `inline|default(false)`, cabinet nav `item.get('section')`.
- Tests: 103 OK.
## Task 2: complete
- Added components/{ui,forms,modals}.html; refactored cabinet and admin pages.
- Tests: tests/test_components.py (8), all pages still render.

## Task 3: complete
- Extracted partials: public header/footer, cabinet topbar/sidebar, status header/footer, flash.
- Split status page into layouts/status.html + public/status.html.
- Landing CTAs and token login use macros.

## Task 4: complete
- webapp/navigation.py (build_nav, page_context, PROMPTS); cabinet() uses it.
- Context processor: site_name, current_year; footers use current_year.

## Task 5: complete
- CSS split: tokens, base, components, pages/{landing,cabinet,status,data}.
- scripts/build_css.py; initial split byte-identical (sha 059de13...).
- Component extraction: 472 rules -> 477 (merged .modal-actions, 4 utilities);
  final declaration per selector identical; visual diff login/docs 0 px,
  landing 14 px antialias, status only dynamic timestamps.

## Task 6: complete
- Removed inline styles (classes: modal-actions-start, btn-block, inline-form,
  panel-narrow, api-login-sep). Dynamic chart legend color kept.
- stylelint config (correctness) + scripts/lint_css.sh; npx stylelint passes.

## Task 7: complete
- docs/templates.md, ADR D054.
- Full suite: 113 OK; build --check OK; stylelint OK.
- Public check: /, /login, /docs, /status 200; mllenkov cabinet/admin 200.

## Rulings
- No git repository: native execution without commits; ledger is the record.
- StrictUndefined: optional `inline` in theme_toggle -> `|default(false)`;
  nav section check -> `item.get('section')`.
- CsrfTest depended on MAIS_MCP_OWNER from ambient env; test now sets it.
- CSS component extraction validated by rule multiset/final declarations and
  pixel diff, not byte-identical (order intentionally changed).

## Final review (subagent) + fix pass
- Review: no Critical; no refactor-induced visual/JS regressions.
- Fixed Important 1: tests/test_templates.py now seeds connection/token/project/
  feedback/audit; test_populated_branches covers non-empty branches.
- Fixed Important 2: token/activity/source-category filters now work
  (data-token-row, data-outcome, category handler, `[hidden]{display:none!important}`);
  verified headless: token 2→1, activity 50→40/27, sources 4→1.
- Fixed Important 3: added --success/--warning tokens; onboarding checkmarks
  now green (rgb(74,222,128)); step-status text uses var(--card).
- Hardened tests: CSS source coverage + drift negative test; template path/
  attribute parsing; button/checkbox/escaping/badge tests.
- Docs/plan aligned (D054, docs/templates.md, plan status).
- Standard fixes: badge data-tone (JS filter no longer uses .badge-warning),
  status theme toggle uses partial, checkbox macro used in agent,
  dead .modal-backdrop removed.
- Deferred minors (pre-existing): token-details double revoke (#4);
  unstyled .panel, auth .form-input, .lead, .muted/.small, .data-empty,
  .token-header (#5).
- Final: 120 tests OK; build --check OK; stylelint OK; public/cabinet 200.
