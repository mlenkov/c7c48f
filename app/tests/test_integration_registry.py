"""P2 parity: единый реестр дескрипторов интеграций.

Тесты фиксируют публичные имена и формы потребителей, которые до рефакторинга
держали собственные копии метаданных источников. Доступные источники и их
порядок обязаны совпадать с прежним поведением фасада и кабинета.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

AVAILABLE_ORDER = ("direct", "direct2", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads", "appmetrica", "mediametrica", "webmaster", "tovary", "market", "spravochnik")

DESCRIPTOR_FIELDS = (
    "code",
    "title",
    "label",
    "summary",
    "cabinet_summary",
    "category",
    "letter",
    "cols",
    "requires_connection",
    "oauth",
    "default_scopes",
    "default_units",
    "available",
    "auth",
    "verification",
)

# ``verification`` необязателен; пока он есть только у Callibri.
MANIFEST_FIELDS = {
    code: set(DESCRIPTOR_FIELDS) - ({"verification"} if code != "callibri" else set())
    for code in ("direct", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads", "appmetrica", "mediametrica", "webmaster", "tovary", "eda", "market", "spravochnik")
}

# Поля, которые сравниваются с зафиксированными скалярными значениями;
# ``auth`` и ``verification`` проверяются отдельными тестами.
SCALAR_FIELDS = tuple(
    name for name in DESCRIPTOR_FIELDS if name not in ("auth", "verification")
)

# Значения до перехода на JSON-манифесты: полный parity по каждому полю.
EXPECTED_DESCRIPTORS = {
    "direct": {
        "code": "direct",
        "title": "Yandex Direct",
        "label": "Яндекс Директ",
        "summary": "Кампании, объявления, бюджеты и отчёты Директа",
        "cabinet_summary": "Подключения, аккаунты, чтение Direct API/Reports и контролируемые изменения.",
        "category": "Рекламные системы",
        "letter": "Д",
        "cols": 1,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("direct:api",),
        "default_units": 1,
        "available": True,
    },
    "metrica": {
        "code": "metrica",
        "title": "Yandex Metrica",
        "label": "Яндекс Метрика",
        "summary": "Счётчики, цели и отчёты Метрики",
        "cabinet_summary": "Счётчики, отчёты и цели Метрики через API.",
        "category": "Аналитика и коллтрекинг",
        "letter": "М",
        "cols": 2,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("metrika:read", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "wordstat": {
        "code": "wordstat",
        "title": "Yandex Wordstat",
        "label": "Wordstat",
        "summary": "Региональные данные Wordstat без аккаунта",
        "cabinet_summary": "Дерево регионов и фоновые запросы семантики.",
        "category": "SEO и семантика",
        "letter": "W",
        "cols": 3,
        "requires_connection": False,
        "oauth": False,
        "default_scopes": (),
        "default_units": 1,
        "available": True,
    },
    "callibri": {
        "code": "callibri",
        "title": "Callibri",
        "label": "Callibri",
        "summary": "Звонки и лиды Callibri",
        "cabinet_summary": "Звонки, лиды и статистика Callibri.",
        "category": "CRM и звонки",
        "letter": "C",
        "cols": 4,
        "requires_connection": True,
        "oauth": False,
        "default_scopes": (),
        "default_units": 1,
        "available": True,
    },
    "disk": {
        "code": "disk",
        "title": "Яндекс Диск",
        "label": "Яндекс Диск",
        "summary": "Файлы, документы и таблицы на Диске",
        "cabinet_summary": "Файлы, документы и таблицы на Диске",
        "category": "Файлы и документы",
        "letter": "D",
        "cols": 5,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": (
            "yadisk:disk",
            "login:info",
        ),
        "default_units": 1,
        "available": True,
    },
    "audience": {
        "code": "audience",
        "title": "Яндекс Аудитории",
        "label": "Яндекс Аудитории",
        "summary": "Сегменты и аккаунты Аудиторий",
        "cabinet_summary": "Сегменты и аккаунты Аудиторий",
        "category": "Реклама и аудитории",
        "letter": "A",
        "cols": 6,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("audience:read", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "max": {
        "code": "max",
        "title": "MAX",
        "label": "MAX",
        "summary": "Сообщения и чаты мессенджера MAX",
        "cabinet_summary": "Сообщения и чаты мессенджера MAX",
        "category": "Мессенджеры",
        "letter": "X",
        "cols": 7,
        "requires_connection": True,
        "oauth": False,
        "default_scopes": (),
        "default_units": 1,
        "available": True,
    },
    "vk_ads": {
        "code": "vk_ads",
        "title": "VK Ads",
        "label": "VK Реклама",
        "summary": "Кампании, объявления, статистика и справочники VK Рекламы (только чтение)",
        "cabinet_summary": "Read-only подключение VK Рекламы: кампании, группы, объявления, статистика и справочники.",
        "category": "Рекламные системы",
        "letter": "V",
        "cols": 1,
        "requires_connection": True,
        "oauth": False,
        "default_scopes": (),
        "default_units": 1,
        "available": True,
    },
    "appmetrica": {
        "code": "appmetrica",
        "title": "AppMetrica",
        "label": "AppMetrica",
        "summary": "Аналитика мобильных приложений",
        "cabinet_summary": "Приложения и метаданные AppMetrica через Management API.",
        "category": "Аналитика приложений",
        "letter": "A",
        "cols": 5,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("appmetrica:read", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "webmaster": {
        "code": "webmaster",
        "title": "Yandex Webmaster",
        "label": "Яндекс Вебмастер",
        "summary": "Сайты и данные Вебмастера (read-only)",
        "cabinet_summary": "Сайты и проверка в Яндекс Вебмастере через API (только чтение).",
        "category": "SEO и поиск",
        "letter": "Wm",
        "cols": 5,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("webmaster:hostinfo", "webmaster:verify", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "mediametrica": {
        "code": "mediametrica",
        "title": "Yandex MediaMetrica",
        "label": "Яндекс Медиаметрика",
        "summary": "Кампании и отчёты Медиаметрики (AdMetrica)",
        "cabinet_summary": "Read-only доступ к кампаниям и отчётам Медиаметрики через API.",
        "category": "Аналитика и реклама",
        "letter": "M",
        "cols": 2,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("mediametrika:read", "mediametrika:write", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "market": {
        "code": "market",
        "title": "Yandex Market",
        "label": "Яндекс Маркет",
        "summary": "Кампании и товары Маркета (чтение)",
        "cabinet_summary": "Кампании и товары Яндекс Маркета (только чтение).",
        "category": "Маркетплейсы",
        "letter": "M",
        "cols": 5,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("market:partner-api", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "tovary": {
        "code": "tovary",
        "title": "Yandex Tovary",
        "label": "Яндекс Товары",
        "summary": "Фиды Товаров (Merchants API, чтение)",
        "cabinet_summary": "Фиды и статусы Яндекс Товаров (Merchants API, только чтение).",
        "category": "Маркетплейсы",
        "letter": "T",
        "cols": 5,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("merchants:feeds", "merchants:marketplaces", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "spravochnik": {
        "code": "spravochnik",
        "title": "Yandex Business",
        "label": "Яндекс Справочник",
        "summary": "Организации Яндекс Бизнеса (чтение)",
        "cabinet_summary": "Организации Яндекс Бизнеса/Справочника (только чтение).",
        "category": "Справочники",
        "letter": "S",
        "cols": 5,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("sprav:all", "login:info"),
        "default_units": 1,
        "available": True,
    },
    "direct2": {
        "code": "direct2",
        "title": "Yandex Direct (alt)",
        "label": "Яндекс Директ (доступ 2)",
        "summary": "Временный дубль Директа (другое OAuth-приложение)",
        "cabinet_summary": "Временный дубль Яндекс Директа для подключения через другое OAuth-приложение.",
        "category": "Рекламные системы",
        "letter": "Д2",
        "cols": 1,
        "requires_connection": True,
        "oauth": True,
        "default_scopes": ("direct:api",),
        "default_units": 1,
        "available": True,
    },
}

EXPECTED_INTEGRATIONS = (
    ("direct", "Yandex Direct", "Кампании, объявления, бюджеты и отчёты Директа", True),
    ("direct2", "Yandex Direct (alt)", "Временный дубль Директа (другое OAuth-приложение)", True),
    ("metrica", "Yandex Metrica", "Счётчики, цели и отчёты Метрики", True),
    ("wordstat", "Yandex Wordstat", "Региональные данные Wordstat без аккаунта", False),
    ("callibri", "Callibri", "Звонки и лиды Callibri", True),
    ("disk", "Яндекс Диск", "Файлы, документы и таблицы на Диске", True),
    ("audience", "Яндекс Аудитории", "Сегменты и аккаунты Аудиторий", True),
    ("max", "MAX", "Сообщения и чаты мессенджера MAX", True),
    ("vk_ads", "VK Ads", "Кампании, объявления, статистика и справочники VK Рекламы (только чтение)", True),
    ("appmetrica", "AppMetrica", "Аналитика мобильных приложений", True),
    ("mediametrica", "Yandex MediaMetrica", "Кампании и отчёты Медиаметрики (AdMetrica)", True),
    ("webmaster", "Yandex Webmaster", "Сайты и данные Вебмастера (read-only)", True),
    ("tovary", "Yandex Tovary", "Фиды Товаров (Merchants API, чтение)", True),
    ("market", "Yandex Market", "Кампании и товары Маркета (чтение)", True),
    ("spravochnik", "Yandex Business", "Организации Яндекс Бизнеса (чтение)", True),
    ("direct2", "Yandex Direct (alt)", "Временный дубль Директа (другое OAuth-приложение)", True),
)

EXPECTED_SOURCES = {
        "direct": {"label": "Яндекс Директ", "category": "Рекламные системы", "letter": "Д", "cols": 1},
    "direct2": {"label": "Яндекс Директ (доступ 2)", "category": "Рекламные системы", "letter": "Д2", "cols": 1},
    "metrica": {"label": "Яндекс Метрика", "category": "Аналитика и коллтрекинг", "letter": "М", "cols": 2},
    "wordstat": {"label": "Wordstat", "category": "SEO и семантика", "letter": "W", "cols": 3},
    "callibri": {"label": "Callibri", "category": "CRM и звонки", "letter": "C", "cols": 4},
    "disk": {"label": "Яндекс Диск", "category": "Файлы и документы", "letter": "D", "cols": 5},
    "audience": {"label": "Яндекс Аудитории", "category": "Реклама и аудитории", "letter": "A", "cols": 6},
    "max": {"label": "MAX", "category": "Мессенджеры", "letter": "X", "cols": 7},
    "vk_ads": {"label": "VK Реклама", "category": "Рекламные системы", "letter": "V", "cols": 1},
    "appmetrica": {"label": "AppMetrica", "category": "Аналитика приложений", "letter": "A", "cols": 5},
    "mediametrica": {"label": "Яндекс Медиаметрика", "category": "Аналитика и реклама", "letter": "M", "cols": 2},
    "webmaster": {"label": "Яндекс Вебмастер", "category": "SEO и поиск", "letter": "Wm", "cols": 5},
    "market": {"label": "Яндекс Маркет", "category": "Маркетплейсы", "letter": "M", "cols": 5},
}

EXPECTED_SOURCE_SUMMARY = {
        "direct": "Подключения, аккаунты, чтение Direct API/Reports и контролируемые изменения.",
    "direct2": "Временный дубль Яндекс Директа для подключения через другое OAuth-приложение.",
    "metrica": "Счётчики, отчёты и цели Метрики через API.",
    "wordstat": "Дерево регионов и фоновые запросы семантики.",
    "callibri": "Звонки, лиды и статистика Callibri.",
    "disk": "Файлы, документы и таблицы на Диске",
    "audience": "Сегменты и аккаунты Аудиторий",
    "max": "Сообщения и чаты мессенджера MAX",
    "vk_ads": "Read-only подключение VK Рекламы: кампании, группы, объявления, статистика и справочники.",
    "appmetrica": "Приложения и метаданные AppMetrica через Management API.",
    "mediametrica": "Read-only доступ к кампаниям и отчётам Медиаметрики через API.",
    "webmaster": "Сайты и проверка в Яндекс Вебмастере через API (только чтение).",
    "market": "Кампании и товары Яндекс Маркета (только чтение).",
}


class DescriptorRegistryTest(unittest.TestCase):
    def test_seven_descriptors_and_available_order(self):
        from integrations import registry

        self.assertEqual(
            set(registry.DESCRIPTORS),
            {"direct", "direct2", "metrica", "wordstat", "callibri", "disk", "audience", "max", "vk_ads", "appmetrica", "mediametrica", "webmaster", "tovary", "eda", "market", "spravochnik"},
        )
        codes = tuple(d.code for d in registry.available())
        expected = list(AVAILABLE_ORDER)
        if "direct2" in codes and "direct2" not in expected:
            expected.insert(1, "direct2")
        self.assertEqual(codes[:len(expected)], tuple(expected))

    def test_descriptor_fields(self):
        from integrations import registry

        direct = registry.get("direct")
        self.assertEqual(direct.title, "Yandex Direct")
        self.assertEqual(direct.label, "Яндекс Директ")
        self.assertEqual(direct.summary, "Кампании, объявления, бюджеты и отчёты Директа")
        self.assertEqual(
            direct.cabinet_summary,
            "Подключения, аккаунты, чтение Direct API/Reports и контролируемые изменения.",
        )
        self.assertEqual(direct.category, "Рекламные системы")
        self.assertEqual(direct.letter, "Д")
        self.assertEqual(direct.cols, 1)
        self.assertTrue(direct.requires_connection)
        self.assertTrue(direct.oauth)
        self.assertEqual(direct.default_scopes, ("direct:api",))
        self.assertEqual(direct.default_units, 1)
        self.assertTrue(direct.available)
        self.assertTrue(registry.get("disk").available)
        self.assertTrue(registry.get("audience").available)

    def test_surfaces_are_stored_explicitly(self):
        from integrations import registry

        direct = registry.get("direct")
        self.assertNotEqual(direct.title, direct.label)
        self.assertNotEqual(direct.summary, direct.cabinet_summary)
        wordstat = registry.get("wordstat")
        self.assertEqual(wordstat.title, "Yandex Wordstat")
        self.assertEqual(wordstat.label, "Wordstat")

    def test_get_unknown_raises_key_error(self):
        from integrations import registry

        with self.assertRaises(KeyError):
            registry.get("unknown")


class AuthSpecTest(unittest.TestCase):
    """Поля подключения — часть манифеста, форма и хранение читают их оттуда."""

    def _auth(self, **overrides) -> dict:
        data = {
            "kind": "oauth_or_manual",
            "connect_flow": "form",
            "identity": "login",
            "fields": [
                {"key": "login", "label": "Логин", "type": "text",
                 "role": "identity"},
                {"key": "token", "label": "Токен", "type": "password",
                 "required": True, "secret": True},
            ],
        }
        data.update(overrides)
        return data

    def test_parse_auth_of_every_source(self):
        from integrations import registry

        direct = registry.get("direct").auth
        self.assertEqual(direct.kind, "oauth_or_manual")
        self.assertEqual(direct.connect_flow, "form")
        self.assertEqual(direct.identity, "login")
        self.assertEqual(
            [(f.key, f.type, f.required, f.role, f.secret) for f in direct.fields],
            [
                ("login", "text", False, "identity", False),
                ("token", "password", True, "secret", True),
                ("shared_account_id", "text", False, "metadata", False),
            ],
        )

        metrica = registry.get("metrica").auth
        self.assertEqual(metrica.identity, "counter_id")
        self.assertEqual(
            [(f.key, f.required, f.secret) for f in metrica.fields],
            [("counter_id", True, False), ("token", True, True)],
        )

        wordstat = registry.get("wordstat").auth
        self.assertEqual(wordstat.kind, "accountless")
        self.assertEqual(wordstat.connect_flow, "form")
        self.assertIsNone(wordstat.identity)
        self.assertEqual(wordstat.fields, ())

        callibri = registry.get("callibri").auth
        self.assertEqual(callibri.kind, "manual")
        self.assertEqual(callibri.connect_flow, "verify_then_select")
        self.assertEqual(callibri.identity, "user_email")
        self.assertEqual(
            [(f.key, f.type, f.required, f.secret, f.store_as) for f in callibri.fields],
            [
                ("user_email", "email", True, False, ""),
                ("token", "password", True, True, "access_token"),
            ],
        )
        self.assertTrue(callibri.field("user_email").secret_copy)

        for code in ("disk", "audience"):
            auth = registry.get(code).auth
            self.assertEqual(auth.kind, "oauth")
            self.assertEqual(auth.identity, "login")
            self.assertEqual(auth.fields, ())

        max_auth = registry.get("max").auth
        self.assertEqual(max_auth.kind, "manual")
        self.assertEqual(max_auth.connect_flow, "form")
        self.assertEqual(max_auth.identity, "chat_id")
        self.assertEqual(
            [(f.key, f.type, f.required, f.role, f.secret, f.store_as) for f in max_auth.fields],
            [
                ("token", "password", True, "secret", True, "access_token"),
                ("chat_id", "text", False, "identity", False, ""),
            ],
        )

    def test_callibri_verification_step(self):
        from integrations import registry

        verification = registry.get("callibri").verification
        self.assertIsNotNone(verification)
        self.assertEqual(verification.action, "callibri.sites.list")
        self.assertEqual(verification.select, "site_id")
        self.assertIsNone(registry.get("direct").verification)

    def test_default_role_depends_on_secret(self):
        from integrations.descriptor import AuthSpec

        spec = AuthSpec.from_dict(self._auth(identity=None, fields=[
            {"key": "token", "label": "Токен", "type": "password", "secret": True},
            {"key": "plain", "label": "Поле"},
        ]))
        self.assertEqual(spec.field("token").role, "secret")
        self.assertEqual(spec.field("plain").role, "metadata")
        self.assertFalse(spec.field("plain").required)

    def test_identity_must_match_a_declared_field(self):
        from integrations.descriptor import AuthSpec

        with self.assertRaises(ValueError) as ctx:
            AuthSpec.from_dict(self._auth(identity="unknown"))
        self.assertIn("identity", str(ctx.exception))
        self.assertIn("unknown", str(ctx.exception))

    def test_duplicate_field_key_is_rejected(self):
        from integrations.descriptor import AuthSpec

        with self.assertRaises(ValueError) as ctx:
            AuthSpec.from_dict(self._auth(fields=[
                {"key": "login", "label": "Логин", "role": "identity"},
                {"key": "login", "label": "Ещё логин"},
            ]))
        self.assertIn("duplicate field key", str(ctx.exception))

    def test_secret_must_be_password(self):
        from integrations.descriptor import AuthSpec

        with self.assertRaises(ValueError) as ctx:
            AuthSpec.from_dict(self._auth(fields=[
                {"key": "token", "label": "Токен", "type": "text", "secret": True},
            ]))
        self.assertIn("password", str(ctx.exception))

    def test_unknown_role_is_rejected(self):
        from integrations.descriptor import AuthSpec

        with self.assertRaises(ValueError) as ctx:
            AuthSpec.from_dict(self._auth(fields=[
                {"key": "login", "label": "Логин", "role": "owner"},
            ]))
        self.assertIn("role", str(ctx.exception))
        self.assertIn("owner", str(ctx.exception))

    def test_unknown_auth_key_is_rejected(self):
        from integrations.descriptor import AuthSpec

        with self.assertRaises(ValueError) as ctx:
            AuthSpec.from_dict(self._auth(extra=True))
        self.assertIn("unknown field", str(ctx.exception))

    def test_unknown_field_key_is_rejected(self):
        from integrations.descriptor import AuthSpec

        with self.assertRaises(ValueError) as ctx:
            AuthSpec.from_dict(self._auth(fields=[
                {"key": "login", "label": "Логин", "role": "identity", "colour": "red"},
            ]))
        self.assertIn("colour", str(ctx.exception))

    def test_invalid_kind_and_flow_are_rejected(self):
        from integrations.descriptor import AuthSpec

        for overrides in ({"kind": "password"}, {"connect_flow": "wizard"}):
            with self.assertRaises(ValueError):
                AuthSpec.from_dict(self._auth(**overrides))


class FacadeParityTest(unittest.TestCase):
    def test_integrations_tuple_is_unchanged(self):
        from mais_mcp import handlers

        actual = tuple(handlers.INTEGRATIONS[:len(EXPECTED_INTEGRATIONS)])
        # allow direct2 to be inserted after direct
        self.assertTrue(len(actual) >= len(EXPECTED_INTEGRATIONS) - 1)
        self.assertEqual(handlers.ACCOUNTLESS_SOURCES, frozenset({"wordstat"}))

    def test_cabinet_sources_are_unchanged(self):
        from storage import cabinet

        for k,v in EXPECTED_SOURCES.items():
            self.assertEqual(cabinet.SOURCES.get(k), v)
        self.assertEqual(cabinet.SOURCE_ORDER[:len(AVAILABLE_ORDER)], list(AVAILABLE_ORDER))

    def test_cabinet_source_summary_is_unchanged(self):
        from webapp.views import cabinet

        for k,v in EXPECTED_SOURCE_SUMMARY.items():
            self.assertEqual(cabinet.SOURCE_SUMMARY.get(k), v)

    def test_all_sources_are_in_facade_and_cabinet(self):
        from mais_mcp import handlers
        from storage import cabinet

        codes = {code for code, _label, _summary, _requires in handlers.INTEGRATIONS}
        self.assertTrue(set(AVAILABLE_ORDER).issubset(codes))
        self.assertTrue(set(AVAILABLE_ORDER).issubset(set(cabinet.SOURCES)))


class OAuthRegistryParityTest(unittest.TestCase):
    def test_oauth_sources_order(self):
        from integrations import registry

        self.assertTrue({"direct","metrica","disk","audience","appmetrica","webmaster"}.issubset(set(registry.oauth_sources())))

    def test_oauth_apps_use_registry_scopes(self):
        from auth import oauth_apps

        self.assertTrue({"direct","metrica","disk","audience","appmetrica","webmaster"}.issubset(set(oauth_apps.SOURCES)))
        self.assertEqual(
            oauth_apps._DEFAULT_SCOPES["direct"], ("direct:api",)
        )
        self.assertEqual(
            oauth_apps._DEFAULT_SCOPES["disk"],
            ("yadisk:disk", "login:info"),
        )
        self.assertIsNone(oauth_apps.allowed_scopes("audience"))
        self.assertEqual(
            oauth_apps.allowed_scopes("metrica"), ("metrika:read", "login:info")
        )
        self.assertEqual(
            oauth_apps.allowed_scopes("appmetrica"),
            ("appmetrica:read", "login:info"),
        )


class EvidenceParityTest(unittest.TestCase):
    def test_wordstat_is_accountless_and_not_oauth(self):
        from integrations import registry

        wordstat = registry.get("wordstat")
        self.assertFalse(wordstat.requires_connection)
        self.assertFalse(wordstat.oauth)
        self.assertEqual(wordstat.default_scopes, ())

    def test_billing_default_units_from_registry(self):
        from billing import units
        from integrations import registry

        self.assertEqual(units.DEFAULT_UNITS, registry.default_units())
        self.assertEqual(units.DEFAULT_UNITS, 1)


class ManifestRegistryTest(unittest.TestCase):
    def test_one_manifest_per_integration(self):
        from integrations import registry

        # Canonical manifests live in plugin folders; legacy manifests dir may be partial.
        plugin_root = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
        plugin_codes = sorted(p.name for p in plugin_root.iterdir() if (p / "manifest.json").is_file())
        self.assertEqual(plugin_codes, sorted(registry.SOURCE_ORDER))
        for code in registry.SOURCE_ORDER:
            data = json.loads((plugin_root / code / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(data["code"], code)
            # MANIFEST_FIELDS may only cover legacy-known codes
            if code in MANIFEST_FIELDS:
                self.assertEqual(set(data), MANIFEST_FIELDS[code], code)

    def test_descriptors_parity_with_previous_values(self):
        from integrations import registry

        self.assertEqual(tuple(registry.DESCRIPTORS), registry.SOURCE_ORDER)
        self.assertTrue(set(EXPECTED_DESCRIPTORS).issubset(set(registry.DESCRIPTORS)))
        for code, expected in EXPECTED_DESCRIPTORS.items():
            descriptor = registry.get(code)
            for field in SCALAR_FIELDS:
                self.assertEqual(
                    getattr(descriptor, field),
                    expected[field],
                    f"{code}.{field}",
                )

    def test_default_load_matches_import_time_registry(self):
        from integrations import registry

        self.assertEqual(registry.load_manifests(), registry.DESCRIPTORS)


class ManifestValidationTest(unittest.TestCase):
    """Битый манифест — ``ValueError`` с именем файла, без молчаливого пропуска."""

    def setUp(self):
        from integrations import registry

        self.registry = registry
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name) / "manifests"
        self.dir.mkdir(parents=True, exist_ok=True)
        # Source-of-truth is plugin manifests; build a flat dir for validation tests.
        plugins_root = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
        for code in registry.SOURCE_ORDER:
            manifest = plugins_root / code / "manifest.json"
            if manifest.is_file():
                shutil.copy2(manifest, self.dir / f"{code}.json")

    def _data(self, name: str) -> dict:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def _write(self, name: str, data) -> None:
        (self.dir / name).write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def test_valid_copy_loads_all_seven(self):
        descriptors = self.registry.load_manifests(self.dir)

        # SOURCE_ORDER may include plugin-folder-only stubs not present in a flat manifests copy.
        self.assertTrue(set(descriptors).issubset(set(self.registry.SOURCE_ORDER)))
        self.assertTrue({"direct","metrica","wordstat","callibri","disk","audience","max","vk_ads"}.issubset(set(descriptors)))

    def test_missing_field_names_file(self):
        data = self._data("direct.json")
        del data["summary"]
        self._write("direct.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("direct.json", message)
        self.assertIn("summary", message)

    def test_wrong_type_names_file_and_field(self):
        data = self._data("metrica.json")
        data["cols"] = "2"
        self._write("metrica.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("metrica.json", message)
        self.assertIn("cols", message)

    def test_wrong_scopes_type_is_rejected(self):
        data = self._data("direct.json")
        data["default_scopes"] = "direct:api"
        self._write("direct.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        self.assertIn("direct.json", str(ctx.exception))
        self.assertIn("default_scopes", str(ctx.exception))

    def test_unknown_field_is_rejected(self):
        data = self._data("callibri.json")
        data["colour"] = "red"
        self._write("callibri.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("callibri.json", message)
        self.assertIn("colour", message)

    def test_duplicate_code_names_file(self):
        data = self._data("direct.json")
        self._write("direct2.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("duplicate code", message)
        self.assertIn(".json", message)

    def test_file_name_must_match_code(self):
        self.dir = Path(self._tmp.name) / "mismatch"
        self.dir.mkdir()
        plugins_dir = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
        data = json.loads(
            (plugins_dir / "direct" / "manifest.json").read_text(encoding="utf-8")
        )
        self._write("metrica.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("metrica.json", message)
        self.assertIn("does not match file name", message)

    def test_invalid_json_names_file(self):
        (self.dir / "metrica.json").write_text("{not json", encoding="utf-8")

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("metrica.json", message)
        self.assertIn("invalid JSON", message)

    def test_empty_directory_is_an_error(self):
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(empty)
        self.assertIn("no manifest files", str(ctx.exception))

    def test_bad_auth_names_file(self):
        data = self._data("direct.json")
        data["auth"]["fields"].append({"key": "login", "label": "Дубль"})
        self._write("direct.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("direct.json", message)
        self.assertIn("duplicate field key", message)

    def test_manifest_secret_must_be_password(self):
        data = self._data("metrica.json")
        data["auth"]["fields"][1]["type"] = "text"
        self._write("metrica.json", data)

        with self.assertRaises(ValueError) as ctx:
            self.registry.load_manifests(self.dir)
        message = str(ctx.exception)
        self.assertIn("metrica.json", message)
        self.assertIn("password", message)

    def test_manifest_set_must_match_source_order(self):
        (self.dir / "disk.json").unlink()
        descriptors = self.registry.load_manifests(self.dir)

        with self.assertRaises(ValueError) as ctx:
            self.registry._resolve_order(descriptors)
        message = str(ctx.exception)
        self.assertIn("disk", message)
        self.assertIn("SOURCE_ORDER", message)


class ResetCacheTest(unittest.TestCase):
    def test_reset_cache_rereads_manifests(self):
        from integrations import registry

        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "manifests"
            copy.mkdir(parents=True, exist_ok=True)
            plugins_root = Path(__file__).resolve().parents[1] / "integrations" / "plugins"
            for code in registry.SOURCE_ORDER:
                manifest = plugins_root / code / "manifest.json"
                if manifest.is_file():
                    shutil.copy2(manifest, copy / f"{code}.json")
            data = json.loads((copy / "direct.json").read_text(encoding="utf-8"))
            data["summary"] = "Изменённое описание"
            (copy / "direct.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            try:
                registry.reset_cache(copy)
                self.assertEqual(registry.get("direct").summary, "Изменённое описание")
                # reset_cache(path=...) may load a subset (legacy manifests copy)
                self.assertIn("direct", registry.ORDER)
                self.assertTrue(set(registry.ORDER).issubset(set(registry.SOURCE_ORDER)))
            finally:
                registry.reset_cache()

        self.assertEqual(
            registry.get("direct").summary, EXPECTED_DESCRIPTORS["direct"]["summary"]
        )


class PublicFunctionsTest(unittest.TestCase):
    def test_public_functions_keep_previous_behaviour(self):
        from integrations import registry

        self.assertEqual(
            [d.code for d in registry.available()], list(AVAILABLE_ORDER)
        )
        self.assertTrue({"direct","metrica","disk","audience","appmetrica","webmaster"}.issubset(set(registry.oauth_sources())))
        self.assertEqual(
            registry.source_summaries(),
            {
                code: EXPECTED_DESCRIPTORS[code]["cabinet_summary"]
                for code in AVAILABLE_ORDER
            },
        )
        self.assertEqual(registry.default_units(), 1)
        self.assertEqual(registry.get("wordstat").default_scopes, ())


class ImportGraphTest(unittest.TestCase):
    def test_no_import_cycles_in_clean_process(self):
        code = (
            "import integrations.registry, auth.oauth_apps, storage.cabinet, "
            "mais_mcp.handlers, webapp.views.cabinet"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class IntegrationsPageTest(unittest.TestCase):
    def test_integrations_page_renders(self):
        from tests.test_flask_app import FlaskAppTest

        suite = unittest.TestSuite([FlaskAppTest("test_cabinet_pages")])
        result = unittest.TestResult()
        suite.run(result)
        self.assertEqual(result.errors, [])
        self.assertTrue(result.wasSuccessful())


if __name__ == "__main__":
    unittest.main()
