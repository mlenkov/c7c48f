# Подключение AI-клиентов к MAIS MCP

Документация по подключению (сверяется с `docs/SPEC.md`, раздел 8).

## 1. Что подключаем

MCP-сервер MAIS MCP с публичным фасадом из 4 инструментов:
`list_integrations`, `search_actions`, `get_action_knowledge`, `execute_action`.

Текущий scope источников (код): `direct`, `metrica`, `wordstat`, `callibri`, `disk`, `audience`, `max`  
(фактическая готовность live зависит от credentials/подключений; см. `README.md` и `docs/live-readiness.md`).

Секреты провайдеров в ответы MCP не возвращаются.

## 2. Что нужно пользователю

1. Аккаунт в кабинете MAIS MCP.
2. Подключённая интеграция (источник) в кабинете.
3. MCP API token (из кабинета / API токенов).
4. MCP URL: `https://<your-host>/mcp` (в preview: `https://ocs-vps.tailde2bf2.ts.net/mcp`).

## 3. Быстрый smoke-test (HTTP)

```bash
curl -sS https://<your-host>/mcp \
  -H "Authorization: Bearer <MCP_API_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Ожидаемо: в `tools` только 4 инструмента фасада.

## 4. Подключение клиентов

### OpenCode (remote HTTP, рекомендуемый формат)
Пример (через MCP-конфиг OpenCode / `opencode mcp add` в зависимости от версии клиента):

```bash
opencode mcp add mais-mcp --url https://<your-host>/mcp --header "Authorization: Bearer <MCP_API_TOKEN>"
```

Если ваш клиент OpenCode использует другой формат команды, используйте эквивалент: URL + заголовок `Authorization: Bearer ...`.

### Codex (`~/.codex/config.toml`)
```toml
[mcp_servers.mais-mcp]
url = "https://<your-host>/mcp"
http_headers = { Authorization = "Bearer <MCP_API_TOKEN>" }
```

### Claude Code
```bash
claude mcp add --transport http --scope user mais-mcp \
  https://<your-host>/mcp --header "Authorization: Bearer <MCP_API_TOKEN>"
```

### Cursor / VS Code MCP-клиент (generic JSON)
```json
{
  "mcpServers": {
    "mais-mcp": {
      "url": "https://<your-host>/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_API_TOKEN>"
      }
    }
  }
}
```

### ChatGPT (если доступен custom MCP connector)
- Тип: MCP/HTTP
- URL: `https://<your-host>/mcp`
- Auth: Bearer token (`Authorization: Bearer <MCP_API_TOKEN>`)

> Названия полей в UI клиентов отличаются. Важно передать именно MCP URL и Bearer token.

## 5. Локальный debug (для разработки)

```bash
cd /srv/mais/mcp/app
cp .env.example .env
# задать MAIS_MCP_API_TOKEN и MAIS_MCP_OWNER для локального stdio/debug
../venv/bin/python -m unittest discover -s tests -v
```

HTTP локально:
```bash
MAIS_MCP_API_TOKEN=test-token MAIS_MCP_OWNER=test-owner \
  ../venv/bin/python -m mais_mcp --transport http --host 127.0.0.1 --port 18765
```

## 6. Обязательный порядок вызовов (для агента)

1. `list_integrations` — получить `connection_id` (для `wordstat` обычно `null`).
2. `search_actions` — найти `action_id`.
3. `get_action_knowledge` — прочитать схему/ограничения/подтверждения.
4. `execute_action` — выполнить (`read`/`prepare`/`execute`/`status`/`reconcile` по политике).

Без `get_action_knowledge` выполнение может вернуть `knowledge_required`.

## 7. Проверочный prompt (после подключения)

Скопируйте в AI-клиент:

```text
Подключись к MCP mais-mcp. Покажи список инструментов, затем вызови list_integrations и кратко перечисли доступные источники и их статус. Ничего не изменяй (только read).
```

## 8. Частые проблемы

- **401/403**: неверный токен или нет доступа к кабинету/интеграции.
- **reauth_required**: нужно переподключить источник в кабинете (OAuth/токен истёк или отозван).
- **knowledge_required**: агент пропустил `get_action_knowledge`.
- **write_disabled**: запись отключена политикой окружения (нормально для read-only режима).

## 9. Ограничения (честно)

- Write-операции по умолчанию выключены (`MAIS_MCP_WRITE_ENABLED=false`).
- Часть источников может быть в статусе `blocked` без live credentials/доступов.
- Для production-готовности используется live smoke и runbook (см. `docs/SPEC.md`, `docs/ROADMAP.md`).
