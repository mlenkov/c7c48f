# Статус интеграций (по SPEC)

Дата обновления: 2026-12-14  
Правило: статус меняется только после проверки (код/тест/smoke/live). См. `docs/SPEC.md` раздел 6.1.

## Статусы
- `planned` — только в roadmap
- `stubbed` — каталог/контракт есть, без live
- `live-beta` — live read работает на ограниченных аккаунтах
- `ga-read` — стабильный read
- `ga-write` — безопасные write-сценарии с подтверждением

## Текущая матрица

| Integration | В коде/каталоге | Статус | Что подтверждено | Блокер / следующий шаг |
|---|---:|---|---|---|
| direct (Яндекс Директ) | yes | stubbed/live-unknown | actions+provider code есть, unit/e2e тесты есть | Нужен live smoke на реальных credentials |
| metrica (Яндекс Метрика) | yes | stubbed/live-unknown | actions+provider code есть | Нужен live smoke + подтверждение счётчиков |
| wordstat | yes | stubbed/live-unknown | actions+provider code есть | Нужен live smoke (Wordstat API) |
| callibri | yes | stubbed/live-unknown | actions+provider code есть | Нужен live token/site_id + smoke |
| disk (Яндекс Диск) | yes | stubbed/live-unknown | actions+provider code есть | Нужен OAuth connect + smoke |
| audience (Яндекс Аудитории) | yes | stubbed/live-unknown | actions+provider code есть | Нужен OAuth connect + smoke |
| max | yes | stubbed/live-unknown | actions+provider code есть | Нужен live token/доступ + smoke |
| webmaster (Яндекс Вебмастер) | no | planned | только roadmap | Спроектировать actions/provider/auth |
| vk_ads | no | planned | только roadmap | Спроектировать actions/provider/auth |
| vkontakte | no | planned | только roadmap | Спроектировать actions/provider/auth |
| telegram | no | planned | только roadmap | Определить scope (бот/канал) и auth |
| avito | no | planned | только roadmap | Спроектировать actions/provider/auth |
| avito_ads | no | planned | только roadmap | Спроектировать actions/provider/auth |
| appmetrica | no | planned | только roadmap | Спроектировать actions/provider/auth |
| yandex_products | no | planned | только roadmap | Спроектировать actions/provider/auth |
| yandex_eda | no | planned | только roadmap | Спроектировать actions/provider/auth |

## Следующее обновление
После P0 smoke прогона заполнить колонку “Что подтверждено” фактическими результатами и обновить статусы.
