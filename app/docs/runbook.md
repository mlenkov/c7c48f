# Runbook — mais-mcp

Эксплуатация production-контура на хабе `ocs-vps`. Сервис — `mais-mcp`, Waitress слушает
`127.0.0.1:18773`, наружу опубликован через Caddy/Tailscale Funnel. Production unit в
репозитории — `deploy/mais-mcp.service`, production-каталог — `/srv/mais/mcp/app`.
На 2026-12-05 unit `mais-mcp` в `/etc/systemd/system` ещё не установлен: там включён
legacy `mais-mcp-public.service`, который циклически падает с `Address already in use`,
а порт занимает Waitress, запущенный вручную. Перед первым запуском unit нужно
остановить оба (см. «Запуск»); не запускайте новый unit поверх занятого порта.

Секреты живут только в `.env` и `.secrets/` (права `600`, gitignored). Не выводите их в
чат, логи и тикеты. Все команды ниже выполняются из production-каталога, если не указано
иное.

## Предусловия

- Linux-пользователь `mais`, каталог `/srv/mais/mcp/app`, git-репозиторий.
- `.venv/` с зависимостями из `requirements.txt`; проверка:
  `/srv/mais/mcp/app/.venv/bin/python -c "import flask, waitress"`.
- `.env` с production-значениями; `.secrets/` с зашифрованными доступами провайдеров.
- `MAIS_MCP_COOKIE_SECURE=1` в `.env` (production за HTTPS; unit также задаёт
  `Environment=MAIS_MCP_COOKIE_SECURE=1`, но `.env` имеет приоритет).
- Каталоги `runs/` и `.secrets/` существуют и доступны пользователю `mais`:
  `install -d -m 700 runs .secrets`.
- Установлены `systemd`, `sqlite3`, `curl`, `tar`.
- Порты: приложение слушает только loopback `127.0.0.1:18773`; внешний HTTPS
  терминирует Caddy/Tailscale, не Waitress.
- Запись в `MAIS_MCP_WRITE_ENABLED` остаётся `false`, пока нет отдельного решения
  владельца (D-решение в `docs/DECISIONS.md`).

## Запуск

Сначала освободите порт `18773` от прежнего контура. На хабе это legacy unit и
ручной процесс; команды ниже только останавливают их, данные не трогают:

```bash
sudo systemctl disable --now mais-mcp-public 2>/dev/null || true
pgrep -af 'waitress-serve.*18773'   # убедиться, что это старый mais-mcp
sudo pkill -f 'waitress-serve.*18773' || true
ss -ltnp | grep 18773               # пусто — порт свободен
```

Затем установите production unit:

```bash
cd /srv/mais/mcp/app
install -d -m 700 runs .secrets
sudo cp deploy/mais-mcp.socket deploy/mais-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mais-mcp.socket
sudo systemctl enable --now mais-mcp
systemctl status mais-mcp --no-pager
```

Если `ss` всё ещё показывает занятый порт, не запускайте unit: найдите владельца
`sudo ss -ltnp | grep 18773` и остановите его.

Проверка, что процесс поднялся и слушает loopback:

```bash
ss -ltnp | grep 18773
journalctl -u mais-mcp -n 50 --no-pager
```

Остановка и перезапуск:

```bash
sudo systemctl stop mais-mcp
sudo systemctl restart mais-mcp
```

Для ручного запуска без systemd (диагностика) используйте `./deploy/public.sh`; скрипт
экспортирует production-значения по умолчанию (`.env` он не читает) и делает `exec` в
Waitress.

## Проверка `/healthz`

```bash
curl -fsS http://127.0.0.1:18773/healthz
```

Ожидается `200` и JSON `{"status":"ok","service":"mais-mcp","version":"0.1.0"}`.
Через публичный вход: `curl -fsS https://ocs-vps.tailde2bf2.ts.net/healthz`.
`/healthz` не требует авторизации и не должен отдавать данные провайдеров.

## Проверка `/mcp` и 401

`/mcp` без заголовка авторизации обязан вернуть `401` — это не авария, а ожидаемая
защита:

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18773/mcp
```

Ожидается `401`. Авторизованная проверка (значение не печатать):

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $(cat .secrets/preview-token.txt)" \
  http://127.0.0.1:18773/mcp
```

Если ожидался `200`, а пришёл `401` — см. раздел «Инциденты → 401». Не включайте
`set -x` и не копируйте заголовок в переписку.

## Live-smoke

Самый дешёвый read по каждому источнику, без печати секретов:

```bash
cd /srv/mais/mcp/app
.venv/bin/python scripts/live_smoke.py \
  --source direct --source metrica --source wordstat --source callibri --json
```

Статусы трактуются по `docs/live-readiness.md`: `live` — был успех за 24 часа,
`blocked` — нет credential или внешний блокер. `blocked` — честный результат, не
маскируйте его под успех. Для одного источника: `--source metrica`.

## Обновление

1. Сделайте backup (см. ниже) до изменений.
2. Обновите код до согласованного релиза/ветки:
   `git fetch --all --tags && git checkout <tag-or-branch> && git pull --ff-only`.
3. Обновите зависимости: `.venv/bin/python -m pip install -r requirements.txt`.
4. Прогоните тесты: `.venv/bin/python -m unittest discover -s tests -v`.
5. Перезапустите сервис: `sudo systemctl restart mais-mcp`.
6. Проверьте `/healthz`, `/mcp` 401 и один live-smoke по затронутому источнику.
7. Посмотрите `journalctl -u mais-mcp -n 100 --no-pager` на ошибки.

Миграции SQLite и legacy JSON выполняются при старте приложения; перед первым стартом
новой версии backup обязателен.

## Backup

### Локальный snapshot (минимум)

Скрипт `scripts/backup_db.sh` делает согласованную копию SQLite через `sqlite3 .backup`
(корректно при WAL) и архив `.secrets/` с правами `u+rwX,go-rwx` (каталоги остаются
проходимыми после restore). Содержимое секретов не печатается.

```bash
cd /srv/mais/mcp/app
sudo install -d -o mais -g mais -m 700 /var/backups/mais-mcp
scripts/backup_db.sh /var/backups/mais-mcp
```

Результат: `mais-mcp-<UTC>.sqlite3` и `secrets-<UTC>.tar.gz`, оба `600`. Если
`MAIS_MCP_DB_PATH` переопределён, скрипт использует его. Ежедневный запуск — через cron
или systemd timer, например:

```cron
30 3 * * * cd /srv/mais/mcp/app && scripts/backup_db.sh /var/backups/mais-mcp
```

### Litestream (непрерывная репликация, ADR-11)

Конфиг: `deploy/litestream.yml` (читает `MAIS_MCP_DB_PATH` и `LITESTREAM_REPLICA_URL`;
секреты только через env/secret store, не в репозитории). Systemd unit:
`deploy/mais-mcp-litestream.service`.

Флаг `MAIS_MCP_BACKUP_ENABLED`:
- по умолчанию **включён в prod** (`MAIS_MCP_ENV=prod|production`);
- в не-prod по умолчанию выключен;
- явное значение `1/0` переопределяет default.

Fail-fast: в prod-режиме (и вообще при включённом бэкапе) отсутствие
`LITESTREAM_REPLICA_URL` / требуемых credentials для s3-реплики
(`LITESTREAM_ACCESS_KEY_ID`/`LITESTREAM_SECRET_ACCESS_KEY` или `AWS_*`) — это явная
ошибка конфигурации, не «тихий no-backup». Проверка:

```bash
cd /srv/mais/mcp/app
MAIS_MCP_ENV=prod MAIS_MCP_BACKUP_ENABLED=1 \
  LITESTREAM_REPLICA_URL= LITESTREAM_ACCESS_KEY_ID= LITESTREAM_SECRET_ACCESS_KEY= \
  .venv/bin/python scripts/backup_restore_drill.py --check-config
# ожидается ненулевой exit и сообщение об отсутствующем DSN/credentials
```

Установка unit (секреты задаются в `/etc/mais/mcp.env` или secret store, не в unit):

```bash
sudo cp deploy/mais-mcp-litestream.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mais-mcp-litestream
systemctl status mais-mcp-litestream --no-pager
journalctl -u mais-mcp-litestream -n 50 --no-pager
```

Версия Litestream pinned: `0.3.13` (фикс silent replication failure при смене
generation/позиции реплики; см. DECISIONS T-4.2/ADR-11). Обновление версии — только с
повторным restore-drill.

### Restore-drill (обязательная проверка восстановимости)

`scripts/backup_restore_drill.py` восстанавливает/копирует БД во временный путь,
выполняет `PRAGMA integrity_check`, проверяет наличие ключевых таблиц
(`users`, `connections`, `usage_events`, `schema_migrations`) и печатает контрольные
счётчики. Любая ошибка — ненулевой exit.

Drill на локальной копии/бэкапе (без Litestream binary):

```bash
cd /srv/mais/mcp/app
.venv/bin/python scripts/backup_restore_drill.py --source /var/backups/mais-mcp/mais-mcp-<UTC>.sqlite3
```

Drill на текущей production-схеме (копия текущей БД в temp + проверка):

```bash
cd /srv/mais/mcp/app
.venv/bin/python scripts/backup_restore_drill.py --source "${MAIS_MCP_DB_PATH:-runs/mais-mcp.sqlite3}"
```

Ожидаемый результат: `restore-drill: OK`, `integrity_check: ok`, непустой
`schema_migrations`, контрольные счётчики users/connections/usage_events.

### RPO / RTO (малый VPS)

- **RPO (цель): ≤ 1 секунды** при включённом Litestream (`sync-interval: 1s`) и здоровой
  реплике. Фактический RPO = время последнего подтверждённого sync; контролировать по
  логам/метрикам Litestream. При работе только по локальному cron-backup RPO = период
  cron (например 24ч) — это деградация, не норма prod.
- **RTO (цель): ≤ 15 минут** для малого VPS: остановка сервиса + restore последнего
  снапшота/реплики + integrity-check + старт + smoke (`/healthz`, `/mcp` 401, один
  read). Время доминируется оператором и размером БД; для текущего размера SQLite (<100MB)
  restore/copy укладывается в минуты.

Проверка целостности копии (без раскрытия данных):

```bash
sqlite3 /var/backups/mais-mcp/mais-mcp-<UTC>.sqlite3 "PRAGMA integrity_check;"
```

Восстановление:

```bash
sudo systemctl stop mais-mcp
cp /var/backups/mais-mcp/mais-mcp-<UTC>.sqlite3 runs/mais-mcp.sqlite3
rm -f runs/mais-mcp.sqlite3-wal runs/mais-mcp.sqlite3-shm
.venv/bin/python scripts/backup_restore_drill.py --source runs/mais-mcp.sqlite3
sudo systemctl start mais-mcp
```

Архив `.secrets` восстанавливайте только в каталог с правами `700` и не распаковывайте
в общий каталог:

```bash
cd /srv/mais/mcp/app
chmod 700 .secrets
tar -xzf /var/backups/mais-mcp/secrets-<UTC>.tar.gz -C .
chmod 700 .secrets
chmod 600 .secrets/*
```

## Rollback

Откат кода:

```bash
cd /srv/mais/mcp/app
git checkout <previous-tag-or-commit>
.venv/bin/python -m pip install -r requirements.txt
sudo systemctl restart mais-mcp
curl -fsS http://127.0.0.1:18773/healthz
```

Откат данных (если новая версия повредила схему или данные) — только после остановки
сервиса, по процедуре «Backup → Восстановление». Сначала сохраните текущую базу, даже
если она сломана: `scripts/backup_db.sh /var/backups/mais-mcp/pre-rollback`.

После rollback проверьте `/mcp` 401, авторизованный вызов и live-smoke. Зафиксируйте
причину и версию в тикете/`reports/`.

## Инциденты

Общее: `journalctl -u mais-mcp -n 200 --no-pager`; healthcheck; `/status` в веб-интерфейсе;
`audit_events`. Не публикуйте заголовки авторизации и содержимое `.env`.

### 401

- `/mcp` без заголовка всегда `401` — норма.
- Если `401` у агента: проверьте формат `Authorization: Bearer <...>`, не истёк ли
  MCP API-токен, не отозван ли он, совпадает ли окружение (production vs preview).
- Проверьте `journalctl` и `audit_events` по событию `mcp_request`.
- Ротация описана ниже; после смены обновите конфиги агентов и перезапустите их.

### 429

- `429` означает quota/rate limit: собственные лимиты `MAIS_MCP_DAILY_REQUESTS`,
  `MAIS_MCP_WEEKLY_REQUESTS`, `MAIS_MCP_MONTHLY_REQUESTS` и `MAIS_MCP_DAILY_COST_RUB`
  либо ответ провайдера.
- Смотрите `retry_after` в ошибке и `usage_events`/`audit_events`.
- Не поднимайте лимиты вслепую: сначала поймите, кто и зачем исчерпал квоту. Для
  Wordstat учитывайте units и платный бюджет.

### 5xx

- Проверьте `journalctl -u mais-mcp`, `/healthz` и `curl` к `/mcp`.
- Если ошибка upstream — смотрите `providers/` и `docs/live-readiness.md`; различайте
  ошибку приложения и ответ провайдера.
- Перезапуск: `sudo systemctl restart mais-mcp`; если не помогает — rollback.
- Не скрывайте 5xx под фикстуру: фикстура помечается `authority: local-fixture`.

### Blocked

- `blocked` в `/status`/live-smoke означает отсутствие credential или внешний блокер
  (заявка Direct, 0 счётчиков Метрики, Cloud без оплаты, Callibri `site_id`).
- Сверьтесь с `docs/live-readiness.md`, выполните smoke по источнику, зафиксируйте
  `state` и дату. Не помечайте источник `live` без успешного ответа за 24 часа.

### Телеметрия

`telemetry_write_failed > 0` → разобрать причину; рост → P1-инцидент (потеря units/аудита).

### Где смотреть `audit_events`

Аудит — таблица `audit_events` в SQLite `runs/mais-mcp.sqlite3` (WAL). Хранятся
allowlisted-поля: время, событие, owner, инструмент, action, режим, connection, outcome
и SHA-256 входа; секретов и тел запросов там нет.

```bash
cd /srv/mais/mcp/app
sqlite3 runs/mais-mcp.sqlite3 \
  "SELECT at,event,owner,tool,action_id,outcome FROM audit_events ORDER BY id DESC LIMIT 50;"
```

Фильтр по owner/действию:

```bash
sqlite3 runs/mais-mcp.sqlite3 \
  "SELECT at,event,tool,outcome FROM audit_events WHERE owner='demo-owner' ORDER BY id DESC LIMIT 20;"
```

## OAuth-приложения (провайдерские)

Источник конфигурации — реестр `oauth_apps` (`/admin/oauth-apps`). Порядок
чтения: строка реестра → `YANDEX_<SOURCE>_CLIENT_ID/SECRET` → legacy
`YANDEX_PROVIDER_CLIENT_ID/SECRET` (direct/metrica) → `.secrets/yandex-oauth-app.enc`
(direct/metrica). Секреты в реестре — только Fernet-шифртекст; в UI поле не
перерисовывается, пустое значение сохраняет прежний секрет.

- **Callback.** Один адрес для всех приложений:
  `{MAIS_MCP_PUBLIC_BASE}/oauth/yandex-provider/callback`
  (переопределяется `YANDEX_PROVIDER_REDIRECT_URI`). Он должен быть добавлен в
  каждое Web-приложение Яндекс OAuth. В приложении обязателен scope
  `login:info`; без него реестр отклоняет сохранение включённого приложения, а
  согласие всё равно закончится `502`.
- **Миграция с legacy-файла.** Пока в реестре нет строки, direct/metrica берут
  приложение из `YANDEX_PROVIDER_*` или `.secrets/yandex-oauth-app.enc`. Старые
  подключения имеют пустой `oauth_client_id`; на первом refresh сервер сам
  пробует legacy-файл и записывает выбранный client_id в connection. Этот
  legacy-id резолвится в тот же файл и на всех последующих refresh. Не удаляйте
  файл и не меняйте ключ шифрования, пока старые подключения не обновятся или
  не будут переподключены. Выключенная строка реестра (`enabled=0`) блокирует
  refresh даже при живом legacy-файле.
- **После сохранения нового приложения.** Новые подключения сразу получают
  новый `oauth_client_id`. Старые с записанным id продолжают refresh через своё
  приложение; legacy-id — через legacy-файл. Если legacy-файл уже удалён, а id
  не записан или записан legacy-id, refresh вернёт `reauth_required`; тогда
  нужна волна переподключений: пользователь нажимает «Переподключить» у
  интеграции и заново проходит согласие. Проверьте `/status`, `audit_events`
  (`oauth_connect`, `oauth_reject`, `oauth_app_updated`) и один live-smoke по
  источнику.
- **Ротация ключа шифрования.** После смены `MAIS_MCP_TOKEN_ENCRYPTION_KEY`
  старые `secret_enc` не читаются. Заново введите секреты всех приложений в
  `/admin/oauth-apps` (включённое приложение без читаемого секрета не
  сохранится), затем переподключите OAuth-интеграции. Перед сменой — backup
  `.secrets/` и БД. Смена `client_id` с пустым секретом отклоняется: нужен
  секрет нового приложения.

## Ротация токенов

- MCP API-токены пользователей хранятся хешами в SQLite; выдайте новый токен в
  `/agent` (`POST /api/tokens`), обновите конфиг агента, затем отзовите старый
  (`DELETE /api/tokens/<token_id>`).
- Токены провайдеров (Direct/Metrica/Wordstat/Callibri) лежат зашифрованными в
  `.secrets/*.enc`. Ротация: переподключите интеграцию в `/admin` (новый доступ
  сохранится зашифрованным), проверьте live-smoke, затем удалите старый доступ.
- Перед ротацией сделайте backup `.secrets`; после — проверьте права: каталог `700`,
  файлы `600`.
- `MAIS_MCP_TOKEN_ENCRYPTION_KEY` не меняйте «на лету»: без перешифрования старые
  записи станут нечитаемыми. Смена ключа — отдельная процедура с backup и проверкой
  каждого подключения.
- Файл `.secrets/preview-token.txt` читается `deploy/public.sh`; при ротации обновите
  его атомарно (`install -m 600`) и перезапустите сервис.
- Никогда не печатайте значения: проверяйте только статус подключения и HTTP-код.

## Бесшовное обновление

Слушающий сокет `127.0.0.1:18773` принадлежит `mais-mcp.socket`, а не процессу.
При `systemctl restart mais-mcp` systemd не закрывает сокет: новые соединения
ждут в очереди ядра, старый процесс по `SIGTERM` дорабатывает текущие запросы,
новый уже принимает соединения. Клиент не получает `connection refused`.

```bash
./deploy/reload.sh          # pre-checks + restart + health-check
SKIP_CHECKS=1 ./deploy/reload.sh   # только restart + health-check
```

Эквивалент вручную:

```bash
sudo systemctl restart mais-mcp
for i in $(seq 1 30); do curl -fsS http://127.0.0.1:18773/healthz && break; sleep 1; done
```

Без systemd `deploy/serve.py` сам создаёт сокет с `SO_REUSEPORT`, поэтому два
процесса могут слушать один порт во время ручной замены: запустите новый,
дождитесь `/healthz`, затем остановите старый.

Проверка unit-файлов: `systemd-analyze verify deploy/mais-mcp.socket deploy/mais-mcp.service`.

## Concurrency smoke / watchdog (T-4.3)

Детерминированный in-process smoke (fixture backend, без реальной сети/БД prod)
проверяет базовую живость под малой параллельной нагрузкой:

```bash
cd /srv/mais/mcp/app
../.venv/bin/python scripts/load_smoke.py --json-out /tmp/mcp-smoke.json --csv-out /tmp/mcp-smoke.csv
```

Профиль по умолчанию: 30 параллельных `tools/list` + 10 параллельных
`execute_action` read (`direct.campaigns.list`, fixture). Отчёт печатает JSON со
сводкой (p50/p95/max latency, error rate, разрез по видам ошибок) и пишет CSV
по запросам. Скрипт выходит с кодом `!= 0` при любом 5xx/traceback/таймауте
(deadlock guard).

Интерпретация:
- `server_errors_5xx_or_traceback == 0` и нет `timeout_deadlock` — smoke PASS.
- `quota_exceeded` с `window=second` (rate limit) — предсказуемый ответ, не 500;
  для обычного smoke лимит задаётся большим (`--rate-limit 1000`).
- Любой `rpc_error:-32603`, traceback или timeout — FAIL (расследовать до релиза).

Systemd watchdog/ресурсы (production unit `deploy/mais-mcp.service`):
- `Restart=on-failure` (рекомендуемый watchdog-вариант; текущий unit: `Restart=always`) — перезапуск при падении, без маскировки штатной остановки.
- `RestartSec=3` — пауза перед рестартом, чтобы не спинлупить.
- `MemoryMax=512M` — верхняя граница RSS процесса; при утечке памяти процесс
  будет ограничен/остановлен systemd вместо тихой деградации хоста (подбирать
  по фактическому профилю).

Примечание по ёмкости: pre-sales gate «300 concurrent» отложен (ADR-11/WP-4 lite);
этот smoke подтверждает только базовую конкурентную живость (30/10 burst).
