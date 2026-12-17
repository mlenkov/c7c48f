# Smoke checklist (P0) — MAIS MCP

Цель: подтвердить, что сервис рабочий (см. `docs/SPEC.md` раздел 4).

## 1. Preflight (окружение)
- [ ] `MAIS_MCP_PUBLIC_BASE` задан
- [ ] `MAIS_MCP_SECRET_KEY` задан
- [ ] `MAIS_MCP_TOKEN_ENCRYPTION_KEY` задан
- [ ] DB доступна (`/srv/data/mcp/...` или `MAIS_MCP_DB_PATH`)
- [ ] `/healthz` возвращает 200

## 2. Auth / кабинет
- [ ] Логин в кабинет работает
- [ ] Создание MCP токена работает
- [ ] `/admin/*` доступен только админу
- [ ] Impersonation start/stop работает и пишет audit

## 3. MCP контракт (обязательно)
- [ ] `tools/list` возвращает ровно 4 инструмента
- [ ] `list_integrations` работает
- [ ] `search_actions` работает
- [ ] `get_action_knowledge` работает
- [ ] `execute_action` read-сценарий работает
- [ ] `knowledge_required` возвращается при пропуске knowledge (негативный тест)

## 4. Источники (live smoke по каждому)
Для каждого источника: `direct`, `metrica`, `wordstat`, `callibri`, `disk`, `audience`, `max`
- [ ] Подключение/наличие connection
- [ ] Статус без секрета в ответе
- [ ] 1 read action успешен (или `blocked` с причиной)
- [ ] Ошибка reauth/permission понятна

## 5. Безопасность / наблюдаемость
- [ ] В ответах/логах нет токенов/секретов
- [ ] audit_events пишутся
- [ ] usage_events пишутся (если включено)
- [ ] rate limit отрабатывает

## 6. Эксплуатация
- [ ] Backup создан
- [ ] Restore проверен
- [ ] systemd restart проверен
- [ ] runbook актуален

## Evidence (заполнить при прогоне)
- Дата:
- Окружение:
- Версия/коммит:
- Результат по источникам:
  - direct: (подключение через code-flow: получить код на Яндексе → вставить код → проверить статус в Интеграциях)
  - metrica:
  - wordstat:
  - callibri:
  - disk:
  - audience:
  - max:
- Блокеры:
