# MAX Messenger API (снято 2026-12-07)

Источник: https://dev.max.ru/docs-api, OpenAPI —
https://github.com/max-messenger/api-schema. Все факты ниже — `OBSERVED` в
документации, сетевой прогон **не выполнялся**.

## Транспорт и авторизация

- База: `https://platform-api2.max.ru` (не `platform-api.max.ru`), JSON по HTTPS.
- Авторизация: заголовок `Authorization: <access_token>` без префикса
  Bearer/OAuth. Передача токена в query больше не поддерживается.
- Токен — бот-токен из кабинета MAX; в MAIS MCP он хранится в зашифрованном
  SecretStore подключения и в ответы/логи не попадает.

## Методы

| Метод | HTTP | Назначение |
|---|---|---|
| `/me` | GET | Информация о боте: `user_id`, `first_name`, `name`, `username`, `is_bot` |
| `/chats/{chatId}` | GET | Чат по ID |
| `/chats/{chatId}/members` | GET | Участники чата, `count` + `marker` |
| `/messages?chat_id=` | GET | Сообщения чата, `count` ≤ 100, `from`/`to` |
| `/messages?chat_id=` | POST | Отправка: JSON `{text}` |
| `/messages?message_id=` | PUT | Редактирование: JSON `{text}` |
| `/messages?message_id=` | DELETE | Удаление сообщения |
| `/subscriptions` | POST | Webhook-подписка (в контракт MAIS MCP не включена) |
| `/updates` | GET | Long polling (в контракт MAIS MCP не включена) |

`GET /chats` с июня 2026 не поддерживается: список чатов в контракт не входит,
доступен только чат по известному `chatId`.

## Ошибки

- HTTP 4xx с телом `{code,message}`; 5xx может быть без тела.
- HTTP 429 — превышен лимит; `Retry-After` переходит в `details.retry_after`.
- Часть методов отвечает HTTP 200 с `success:false` — это ошибка провайдера,
  а не успех. В публичную ошибку попадает только код MAX, пользовательский
  текст ответа не пересказывается.
- Маппинг MAIS MCP: 401 → `reauth_required`, 403 → `forbidden`,
  404 → `not_found`, 429 → `quota_exceeded`, 5xx → `provider_error`.

## Ограничения

- Домен использует сертификат Минцифры; на нашем Linux он может отсутствовать
  в доверенных. Поэтому live-тест не делается: адаптер проверен на mock-ответах,
  статус источника — `blocked` до появления токена и проверки TLS.
- Тексты сообщений — внешний недоверенный контент: в ответах
  `content_trust: untrusted`.
- Вложения, статистика просмотров и вложенные аватары в контракт не входят:
  поля проецируются по белому списку.
- Webhook и long polling не подключены: доставка событий — отдельное решение.

## Действия MAIS MCP

`max.me.get`, `max.chats.get`, `max.chats.members`, `max.messages.list` — чтение;
`max.messages.send`, `max.messages.edit`, `max.messages.delete` — запись только
через `prepare` → подтверждение в чате → `execute` с тем же `intent_id` и
`summary_hash`. По умолчанию `MAIS_MCP_WRITE_ENABLED=false` → `write_disabled`.
