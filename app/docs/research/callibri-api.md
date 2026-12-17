# Callibri API (снято 2026-12-02)

Источник: https://callibri.ru/help/api_webhook/kak_vospolzovatsya_api (EV-40).

- База: `https://api.callibri.ru/`; авторизация `user_email` + `user_token` в query.
- Лимит: **1 запрос/сек**; при превышении `callibri_too_many_requests`.
- `GET /get_sites` → `sites[]`: `site_id`, `sitename`, `domains`, `active`.
- `GET /site_get_statistics?site_id=&date1=&date2=` (dd.mm.yyyy, окно ≤7 дней):
  `channels_statistics[]` с `calls[]`, `feedbacks[]`, `chats[]`.
- `GET /chat/history?id=`, `/crm/contact`, `/metrika_visitor_info`, `/oko_statistics`.
- Полезные поля: `is_lid`, `region`, `utm_*`, `ym_uid`, `metrika_client_id`, `clbvid`.
- PII (`phone`, `email`, `name`, `comment`) в нашем адаптере маскируется.

Проекты по токену (тест): Демо-сайт `100001` (berit.ru, active), СИМАТ `94396`,
Теплит `33489`, Бетон Экспресс `47689`, БЗМП `83441`, ИЗБА `94396` и др.
