## T-5.3 — Per-source status/SLO page (feat/T-5.3-status-page)

### Что сделано
- Добавлен агрегатор `app/storage/telemetry_health.py` (`source_statuses`/`overview`) для per-source статуса без owner/account_id/connection_id/секретов.
- `/status` показывает по каждому источнику: `backend_mode` (`live|fixture|disabled`), последний успешный read, класс последней ошибки, состояние OAuth/конфига (агрегат), состояние здоровья.
- `public_status.sources()/overview()` переведены на агрегатор; сохранена совместимость полей (`state`, `last_ok`, `last_error`, `credential`, `live`) для существующих потребителей.

### Метрики (что показываем)
- `backend_mode`: live / fixture / disabled (из `MAIS_MCP_PROVIDER_BACKEND` + `MAIS_MCP_LIVE_SOURCES`; незарегистрированный источник -> disabled).
- `last_successful_read_at`: время последнего успешного `audit_events.outcome='ok'` по `action_id LIKE '<source>.%'` в окне.
- `last_error_class`: последний `audit_events.outcome` из класса ошибок провайдера/выполнения в окне (только класс, без сообщения).
- `oauth_config_state`: агрегат без владельца (`not_required` / `not_configured` / `configured` / `oauth`); определяется по наличию connection/config, без account_id/connection_id.
- `health_state`: `not_checked` (нет данных в окне), `ok/operational` (есть успехи без ошибок), `degraded` (смешанное/ошибка после успеха), `error` (только ошибки), `blocked` (live без подтверждённой конфигурации), `disabled`.
- Дополнительно в UI/агрегате: счётчики окна (`total/ok/errors`) и окно наблюдения.

### Окно агрегации
- Текущее здоровье источника считается по `audit_events` за ограниченное окно: **24 часа** (`DEFAULT_WINDOW_HOURS=24`).
- История/полосы на странице остаются фактическими дневными событиями за 90 дней (существующий механизм `public_status.history()`), т.к. это SLO/история, а не текущее состояние.
- При отсутствии наблюдений в окне состояние = `not_checked/unknown` (не `ok`), чтобы не показывать ложнозелёный статус.

### Безопасность
- Публичная страница не публикует токены, `token_ref`, `account_ref`, `connection_id`, owner email/id.
- Тест фиксирует отсутствие секретов/идентификаторов и наличие только агрегированных полей.

### Совместимость/ограничения
- Существующий тест `tests/test_public_data.py::test_status_states` обновлён под новый контракт: fixture-источник с реальными успешными событиями в окне = `operational` (не `demo`), а `not_checked` применяется при отсутствии данных.
- `test_status_blocked_without_credential` сохранён по смыслу (metrica blocked без credential); общий level допускает `degraded`, если другой источник реально деградирован в том же окне.
- Не менялись OAuth-flow/billing/mcp/providers/intents/evidence бизнес-логика.
