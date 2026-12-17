# Подключить агента к MAIS MCP за 5 минут

Цель: самостоятельно подключить свой аккаунт Яндекса и получить рабочий MCP-конфиг.

## Быстрый путь (5 минут)

1. **Создайте токен** в кабинете: «Подключения» → «Создать токен». Токен показывается один раз — сохраните его.
2. **Скопируйте конфиг** для вашего клиента (ниже) и подставьте токен вместо `YOUR_MAIS_TOKEN`.
3. **Вставьте конфиг в клиент** (Claude Desktop / Cursor / OpenCode) и перезапустите/обновите MCP.
4. **Проверьте подключение**: вызовите инструмент `list_integrations` — в ответе должны быть ваши подключённые источники.

> Безопасность: не коммитьте токен в git и не отправляйте его в общие чаты/тикеты. Используйте заголовок `Authorization: Bearer <YOUR_MAIS_TOKEN>`.

## Endpoint

- MCP endpoint: `https://<YOUR_MAIS_HOST>/mcp`
- Авторизация: `Authorization: Bearer YOUR_MAIS_TOKEN`

(Для локальной установки используйте ваш реальный base URL, например `http://127.0.0.1:8000/mcp`.)

## Конфиги клиентов

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "mais": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://<YOUR_MAIS_HOST>/mcp",
        "--header",
        "Authorization: Bearer YOUR_MAIS_TOKEN"
      ]
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "mais": {
      "url": "https://<YOUR_MAIS_HOST>/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_MAIS_TOKEN"
      }
    }
  }
}
```

### OpenCode (`opencode.json`)

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "mais": {
      "type": "remote",
      "url": "https://<YOUR_MAIS_HOST>/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_MAIS_TOKEN"
      }
    }
  }
}
```

## Direct (Яндекс Директ): ограничение и рабочий путь

- **В v1 для Direct используется code-flow (код подтверждения), а не browser OAuth.**
- Кнопка «Войти через Яндекс» (browser OAuth redirect) для Direct **не обещается** и не является рабочим путём v1.
- Рабочий путь: в «Интеграции» выберите Direct → «Подключить по коду», откройте страницу Яндекса, скопируйте код подтверждения и вставьте его в MAIS. Альтернатива — ручной OAuth-токен («Через токен»).
- Это осознанное ограничение v1: Direct API-приложение не использует web browser redirect callback.

## Troubleshooting (проблемы и решения)

- **401 / Unauthorized** — токен неверный/отозван/истёк. Создайте новый токен и обновите конфиг.
- **Инструменты не видны / клиент не подключается** — проверьте endpoint (`/mcp`), заголовок `Authorization: Bearer ...`, и что клиент поддерживает remote MCP по HTTP.
- **Direct не подключается «через Яндекс»** — это ожидаемо для v1: используйте code-flow («Подключить по коду») или ручной токен. Browser OAuth для Direct не поддерживается.
- **Подключение есть, но данных нет** — в кабинете нажмите «Проверить подключение» (безопасный read-probe). Если статус `reauth_required`/ошибка — переподключите источник.
- **Проверка после настройки** — вызовите `list_integrations`; затем безопасный read-вызов по нужному источнику.
- **Секрет в логах/чате** — перевыпустите токен, старый отзовите.
