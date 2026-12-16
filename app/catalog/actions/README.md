# Каталог действий

Один action = один JSON-файл. В P1 каталог пуст по дизайну: `search_actions`
возвращает пустой список, `get_action_knowledge` и `execute_action` отвергают
неизвестные `action_id` предсказуемой ошибкой.

В P2 появятся только файлы `direct.*`, `metrica.*`, `wordstat.*`.
Источники вне Яндекса добавлять запрещено (см. `docs/SCOPE.md`).
