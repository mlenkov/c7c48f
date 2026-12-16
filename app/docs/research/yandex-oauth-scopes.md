# Яндекс OAuth scopes (Доступ к API сервисов Яндекса)

Источник: список в UI создания приложения Яндекс OAuth (`https://oauth.yandex.ru/client/new/`, тип “Для доступа к API сервисов Яндекса”). Снимок из сообщения пользователя.

| Scope | Название |
|---|---|
| `cloud_api:disk.app_folder` | Доступ к папке приложения на Диске |
| `cloud_api:disk.read` | Чтение всего Диска |
| `cloud_api:disk.write` | Запись в любом месте на Диске |
| `cloud_api:disk.info` | Доступ к информации о Диске |
| `cloud_api:docs.read` | Просмотр документов |
| `cloud_api:docs.write` | Редактирование документов |
| `direct:api` | Использование API Яндекс.Директа |
| `mail:imap_full` | Чтение и удаление писем в почтовом ящике |
| `mail:imap_ro` | Доступ на чтение писем в почтовом ящике |
| `mail:smtp` | Отправка писем через Яндекс.Почту по протоколу SMTP |
| `mail:folders.read` | Чтение списка папок |
| `mail:folders.write` | Изменение списка папок |
| `mail:messages.read` | Чтение списка писем |
| `mail:labels.read` | Чтение списка меток |
| `mail:labels.write` | Изменение списка меток |
| `mail:tabs.read` | Чтение списка категорий |
| `mail:counters.read` | Чтение счетчиков писем |
| `mail:messages.write` | Изменение списка писем |
| `mail:filters.read` | Чтение списка фильтров |
| `mail:filters.write` | Изменение списка фильтров |
| `mail:senders.read` | Чтение белых и черных списков отправителей |
| `mail:senders.write` | Изменение белых и черных списков отправителей |
| `mail:autoreply.read` | Чтение настроек автоответа |
| `mail:autoreply.write` | Изменение настроек автоответа |
| `mail:signatures.read` | Чтение списка подписей |
| `mail:signatures.write` | Изменение списка подписей |
| `mail:shared_mailboxes.read` | Чтение списка доступных почтовых ящиков |
| `mail:drafts.write` | Создание и редактирование черновиков писем |
| `mail:info.read` | Просмотр информации о доступных ящиках |
| `mail:settings.read` | Просмотр почтовых настроек |
| `mail:settings.write` | Изменение почтовых настроек |
| `mail:messages.send` | Отправка писем |
| `market:partner-api` | API Яндекс.Маркета / Поиска по товарам для партнеров |
| `metrika:read` | Получение статистики, чтение параметров своих и доверенных счётчиков |
| `metrika:write` | Создание счётчиков, изменение параметров своих и доверенных счётчиков |
| `metrika:offline_data` | Загрузка офлайн данных |
| `metrika:expenses` | Загрузка расходов |
| `metrika:user_params` | Загрузка параметров пользователей |
| `metrika:segments` | Управление сегментами пользователей |
| `pi:all` | Использование API партнёрского интерфейса Яндекса |
| `pi:access-ad-inventory-api` | Доступ к API управления рекламным инвентарём |
| `webmaster:hostinfo` | Получение информации о внешних ссылках на сайт |
| `webmaster:verify` | Добавление сайтов в Яндекс.Вебмастер, получение информации о статусе индексирования |
| `webmaster:turbopages` | Добавление Турбо-страниц для сайта |
| `yadisk:disk` | Доступ к Яндекс.Диску для приложений |
| `yastore:publisher` | Доступ к API Яндекс.Store для Android-разработчиков |
| `tv:use` | Использование телепрограммы |
| `contest:submit` | Отправка и тестирование решений на соревнованиях |
| `contest:manage` | Управление соревнованиями и участниками |
| `distribution:all` | Использование API дистрибуции Яндекса |
| `bsapi:access` | Доступ к Хранилищу Баннеров |
| `appmetrica:read` | Доступ к статистике приложений в AppMetrica, получение параметров настройки приложений |
| `appmetrica:write` | Создание приложений в AppMetrica и изменение параметров их настройки |
| `calendar:all` | Чтение и изменение содержимого календарей и списков дел |
| `calendar:read_all` | Просмотр любых данных в Календаре |
| `calendar:write_all` | Изменение любых данных в Календаре |
| `calendar:events.read` | Просмотр событий в Календаре |
| `calendar:events.write` | Создание, изменение и удаление событий в Календаре |
| `calendar:calendars.read` | Просмотр списка календарей и их настроек |
| `calendar:calendars.write` | Создание, изменение и удаление календарей, управление доступом к ним |
| `calendar:free_busy.read` | Просмотр занятости пользователей и переговорок в Календаре |
| `calendar:resources.read` | Просмотр доступных офисов и переговорок организации в Календаре |
| `calendar:my_settings.read` | Просмотр пользовательских настроек Календаря |
| `calendar:my_settings.write` | Изменение пользовательских настроек Календаря |
| `xiva:use_api` | Использование API транспорта нотификаций |
| `audience:read` | Чтение параметров настройки своих и доверенных сегментов |
| `audience:write` | Создание сегментов, изменение параметров настройки своих и доверенных сегментов |
| `yamb:all` | Чтение и отправка сообщений в чатах |
| `directory:read_users` | Чтение данных о сотрудниках |
| `directory:write_users` | Управление сотрудниками |
| `directory:read_departments` | Чтение данных о подразделениях |
| `directory:write_departments` | Управление подразделениями |
| `directory:read_groups` | Чтение данных о группах |
| `directory:write_groups` | Управление группами |
| `directory:read_domains` | Чтение данных о доменах организации |
| `directory:write_domains` | Управление доменами организации |
| `directory:read_organization` | Чтение данных об организациях пользователя |
| `directory:write_organization` | Редактирование организации |
| `directory:manage_dns` | Управление DNS-записями |
| `directory:read_external_contacts` | Чтение внешних контактов |
| `directory:write_external_contacts` | Управление внешними контактами |
| `directory:read_offices` | Чтение офисов |
| `directory:write_offices` | Управление офисами |
| `directory:read_rooms` | Чтение переговорок |
| `directory:write_rooms` | Управление переговорками |
| `directory:read_federations` | Чтение данных о федерациях организаций |
| `directory:write_federations` | Управление федерациями организаций |
| `tracker:read` | Чтение из трекера |
| `tracker:write` | Запись в трекер |
| `cid:use` | Использование Яндекс.АОН |
| `courier:logistician` | Загрузка данных о курьерах и заказах, выгрузка результатов |
| `cloud:auth` | Аутентификация в Облаке |
| `vendors:model-bid.read` | Просмотр ставок на модели вендоров |
| `vendors:model-bid.write` | Выставление ставок на модели вендоров |
| `vendors:model-edit.params` | Просмотр параметров категорий и моделей |
| `vendors:model-edit.requests` | Работа с заявками на редактирование моделей |
| `botplatform:read` | Чтение ботом сообщений чата, данных по чатам, пользователям, группам и департаментам |
| `botplatform:write` | Отправка ботом сообщений и медиа данных в чат |
| `delivery:partner-api` | Использование API Яндекс.Доставки для партнеров |
| `sprav:all` | Использование Справочника |
| `clients:priority.api` | Использование API Приоритетного размещения организаций |
| `forms:read` | Просмотр настроек форм |
| `forms:write` | Изменение настроек форм |
| `iot:view` | Просмотр списка устройств умного дома |
| `iot:control` | Управление устройствами умного дома |
| `yandexpay:all` | Оплата через Yandex Pay |
| `yandexpay:merchant-api` | Управление заказами Yandex Pay Checkout |
| `split:api` | Создание заявок на оплату частями |
| `zen:promo.read` | Получение статистики по Дзен Промо |
| `passport:scim-api.all` | Управление федерациями |
| `passport:business` | Работа с организациями Яндекс ID |
| `ya360_admin:mail_read_routing_rules` | Чтение правил обработки почты для домена |
| `ya360_admin:mail_write_routing_rules` | Управление правилами обработки почты для домена |
| `ya360_admin:mail_read_antispam_settings` | Чтение настроек Антиспама для организации |
| `ya360_admin:mail_write_antispam_settings` | Управление настройками Антиспама для организации |
| `ya360_admin:mail_read_user_settings` | Чтение настроек почты пользователя |
| `ya360_admin:mail_write_user_settings` | Управление настройками почты пользователя |
| `ya360_admin:mail_read_shared_mailbox_inventory` | Чтение Реестра Общих Ящиков |
| `ya360_admin:mail_write_shared_mailbox_inventory` | Редактирование Реестра Общих Ящиков |
| `ya360_admin:mail_read_mail_list_permissions` | Просмотр разрешений на рассылку |
| `ya360_admin:mail_write_mail_list_permissions` | Изменение разрешений на рассылку |
| `ya360_admin:mail_read_organization_settings` | Чтение настроек почты организации |
| `ya360_admin:mail_write_organization_settings` | Управление настройками почты организации |
| `ya360_admin:mail_read_domain_routes` | Чтение правил маршрутизации организации |
| `ya360_admin:mail_write_domain_routes` | Управление правилами маршрутизации организации |
| `partner_office:advmarkup` | Использование API маркировки рекламы |
| `partner_office:api` | Использование API партнёрского кабинета для агентств |
| `promopages:api` | Использование API Яндекс.ПромоСтраниц |
| `ya360_security:service_applications_read` | Чтение списка сервисных приложений |
| `ya360_security:service_applications_write` | Управление списком сервисных приложений |
| `ya360_security:audit_log_disk` | Чтение событий аудит лога Диска |
| `ya360_security:audit_log_mail` | Чтение событий аудит лога Почты |
| `ya360_security:domain_2fa_write` | Управление обязательной 2FA для пользователей |
| `ya360_security:domain_passwords_read` | Чтение информации о настройках паролей пользователей |
| `ya360_security:domain_passwords_write` | Управление настройками паролей пользователей |
| `ya360_security:domain_sessions_read` | Чтение информации о настройках сессий пользователей |
| `ya360_security:domain_sessions_write` | Управление настройками и авторизационными сессиями пользователей |
| `ya360_security:domain_settings_read` | Чтение информации о настройках безопасности организации |
| `ya360_security:domain_settings_write` | Управление настройками безопасности организации |
| `ya360_security:read_auditlog` | Чтение событий аудитлога |
| `ya360_security:dlp_settings_read` | Просмотр настроек DLP |
| `ya360_security:dlp_settings_write` | Изменение настроек DLP |
| `masterpiecer:all` | Доступ к API Шедеврус |
| `products:partner-api` | API Поиска по товарам для партнеров |
| `adfox:api` | Использование API Adfox |
| `telemost-api:conferences.create` | Создание встреч и трансляций в Телемосте |
| `telemost-api:conferences.update` | Редактирование данных о встречах и трансляциях в Телемосте |
| `telemost-api:conferences.delete` | Удаление встреч и трансляций в Телемосте |
| `telemost-api:conferences.read` | Чтение данных о встречах и трансляциях в Телемосте |
| `telemost-api:organization_settings.read` | Чтение настроек видеовстреч организации в Телемосте |
| `telemost-api:organization_settings.update` | Изменение настроек видеовстреч организации в Телемосте |
| `telemost-api:chats.read` | Чтение чатов и сообщений в Телемосте |
| `telemost-api:chats.write` | Отправка сообщений и редактирование чатов в Телемосте |
| `telemost-api:settings.read` | Чтение настроек в Телемосте |
| `telemost-api:settings.write` | Редактирование настроек в Телемосте |
| `mediametrika:read` | Получение статистики, чтение параметров своих и доверенных рекламодателей и рекламных кампаний |
| `mediametrika:write` | Создание рекламных кампаний, изменение параметров своих и доверенных рекламодателей и рекламных кампаний |
| `addressbook:all` | Чтение и изменение содержимого адресной книги |
| `plus:use-opk-subscriptions` | Активация партнерской подписки |
| `plus:use-benefits-and-options` | Взаимодействие с функциональностью бенефитов и опций Плюса |
| `plus:benefits-and-options-api` | Взаимодействие с API бенефитов и опций |
| `smartdevicesinfrastructur:read` | Доступ к информации об устройстве |
| `smartdevicesinfrastructur:write_service_info` | Запись информации о ремонтах девайсов |
| `addappter:use` | Использование сервиса Addappter |
| `doctors-clinics:write_reports` | Передача отчётов |
| `neuro-expert:all` | Доступ к Нейроэксперту |
| `wiki:read` | Чтение из Вики |
| `wiki:write` | Запись в Вики |
| `ytm:read` | Получение информации о тегах, триггерах, переменных, шаблонах |
| `wordstat:api` | Использование API Вордстата |
| `suggest:read_web_history` | Чтение истории запросов |
| `ya360_data:read_reports` | Получения статистики использования продуктов Яндекс 360 |
| `chargers:write` | Использование зарядок |
| `messenger:vconf` | Использование чата Мессенджера |
| `scooters:write` | Аренда самокатов |
| `maps:public_bookmarks` | Доступ к закладкам в Картах |
| `b2btech-plugins-platform:contribute` | Создание и просмотр плагинов b2btech |
| `music:api-public` | Использование API Яндекс Музыки |
| `music:major-public-api` | Доступ к Music Major API |
| `merchants:feeds` | Управление фидами Я.Товаров |
| `merchants:marketplaces` | Работа с данными маркетплейсов |
| `fleet-repair:work-orders.read` | Чтение заказ-нарядов СТО |
| `settings_hub:read_policies` | Чтение групповых политик |
| `settings_hub:write_policies` | Изменение групповых политик |
| `lumen:profile` | Использование профиля Lumen |
| `travel:all` | Использование сервиса Путешествий |
| `dikidi:api` | Использование API Dikidi |
| `cloud_api.data:organization_settings.secure_domains.read` | Чтение списка secure_domains |
| `cloud_api.data:organization_settings.secure_domains.write` | Изменение списка secure_domains |
| `cloud_api.data:organization_settings.inactivity_timeout.read` | Чтение настройки времени неактивности организации |
| `cloud_api.data:organization_settings.inactivity_timeout.write` | Изменение настройки времени неактивности организации |
| `graphcustomizer:viewer` | Просмотр кастомного дорожного графа |
| `graphcustomizer:editor` | Редактирование кастомного дорожного графа |
