"""Инспектор стандарта интеграций: документ и cross-файловые связи."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from integrations.registry import DESCRIPTORS

ROOT = Path(__file__).resolve().parents[1]
STANDARD = ROOT / "docs" / "integration-standard.md"
REQUIRED_SECTIONS = (
    "## Инварианты",
    "## Скелет манифеста",
    "## Точки вариативности",
    "## Чеклист добавления источника",
    "## Антипаттерны",
)


REPO_PATH_PACKAGES = (
    "auth", "billing", "catalog", "context", "docs", "integrations", "mais_mcp", "mcp",
    "providers", "reports", "skills", "storage", "tests", "webapp",
)


def _standard_text() -> str:
    return STANDARD.read_text(encoding="utf-8")


def _repo_links(text: str) -> set[str]:
    """Пути репозитория в обратных кавычках; суффикс ``::symbol`` отброшен."""
    import re

    packages = "|".join(REPO_PATH_PACKAGES)
    found = re.findall(rf"`((?:{packages})/[^`\s]+)`", text)
    return {raw.split("::", 1)[0].rstrip("/") for raw in found}


def _accountless_violations(code: str, descriptor) -> list[str]:
    """Нарушения инварианта accountless в обе стороны.

    ``requires_connection: false`` обязан означать ``auth.kind ==
    "accountless"`` и наоборот: фасад строит ``ACCOUNTLESS_SOURCES`` по
    ``requires_connection``, а форма кабинета — по ``auth.kind``/``fields``.
    """
    problems: list[str] = []
    accountless = descriptor.auth.kind == "accountless"
    if accountless != (not descriptor.requires_connection):
        problems.append(
            f"{code}: requires_connection={descriptor.requires_connection},"
            f" auth.kind={descriptor.auth.kind}"
        )
    if not accountless:
        return problems
    if descriptor.oauth:
        problems.append(f"{code}: accountless с oauth")
    if descriptor.auth.fields:
        problems.append(f"{code}: accountless с полями подключения")
    if descriptor.default_scopes:
        problems.append(f"{code}: accountless со scopes")
    if descriptor.auth.identity is not None:
        problems.append(f"{code}: accountless с identity")
    if descriptor.verification is not None:
        problems.append(f"{code}: accountless с verification")
    return problems


class StandardDocumentTest(unittest.TestCase):
    def test_standard_document_exists(self):
        self.assertTrue(STANDARD.is_file(), f"нет {STANDARD}")

    def test_required_sections_present(self):
        text = _standard_text()
        for section in REQUIRED_SECTIONS:
            self.assertIn(section, text, f"нет раздела {section}")

    def test_every_manifest_code_is_documented(self):
        text = _standard_text()
        for code in DESCRIPTORS:
            self.assertIn(f"`{code}`", text, f"источник {code} не упомянут")

    def test_referenced_repo_paths_exist(self):
        links = _repo_links(_standard_text())
        self.assertTrue(links, "в документе нет ссылок на пути репозитория")
        missing = sorted(link for link in links if not (ROOT / link).exists())
        self.assertEqual(missing, [], f"битые пути: {missing}")

class AgentsPointerTest(unittest.TestCase):
    def test_agents_md_points_to_the_standard(self):
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("docs/integration-standard.md", agents)

    def test_agents_pointer_is_a_numbered_rule(self):
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        block = agents[agents.index("docs/integration-standard.md") - 400:
                       agents.index("docs/integration-standard.md") + 200]
        self.assertRegex(block, r"\n1[0-9]\.\s", "указатель должен быть пунктом правил")

class CrossFileInspectorTest(unittest.TestCase):
    def _catalog_actions(self) -> dict[str, dict]:
        actions = {}
        action_paths = list(sorted((ROOT / "catalog" / "actions").glob("*.json")))
        plugins_root = ROOT / "integrations" / "plugins"
        if plugins_root.exists():
            for plugin_dir in sorted(plugins_root.iterdir(), key=lambda p: p.name):
                actions_dir = plugin_dir / "actions"
                if actions_dir.is_dir():
                    action_paths.extend(sorted(actions_dir.glob("*.json")))
        for path in action_paths:
            data = json.loads(path.read_text(encoding="utf-8"))
            action_id = data["action_id"]
            if action_id in actions:
                raise AssertionError(f"duplicate action_id in test scan: {action_id}")
            actions[action_id] = data
        return actions

    def test_every_manifest_has_a_live_backend(self):
        from providers.registry import _BACKENDS

        # Available/actionable sources must have a backend; planned stubs may not.
        actions = self._catalog_actions()
        action_sources = {data["source"] for data in actions.values()}
        required = {code for code, d in DESCRIPTORS.items() if d.available or code in action_sources}
        missing = sorted(required - set(_BACKENDS))
        self.assertEqual(missing, [], f"нет backend: {missing}")

    def test_backends_have_no_sources_without_manifest(self):
        from providers.registry import _BACKENDS

        extra = sorted(set(_BACKENDS) - set(DESCRIPTORS))
        self.assertEqual(extra, [], f"backend без манифеста: {extra}")

    def test_catalog_sources_are_manifest_codes(self):
        actions = self._catalog_actions()
        sources = {data["source"] for data in actions.values()}
        self.assertEqual(sorted(sources - set(DESCRIPTORS)), [],
                         "действие ссылается на неизвестный source")

    def test_available_source_has_at_least_one_action(self):
        actions = self._catalog_actions()
        sources = {data["source"] for data in actions.values()}
        for code, descriptor in DESCRIPTORS.items():
            if descriptor.available:
                self.assertIn(code, sources, f"available {code} без действий")

    def test_accountless_source_has_no_connection_fields(self):
        from integrations.descriptor import AUTH_KINDS

        self.assertIn("accountless", AUTH_KINDS)
        for code, descriptor in DESCRIPTORS.items():
            self.assertEqual(_accountless_violations(code, descriptor), [], code)

    def test_oauth_and_scopes_agree(self):
        for code, descriptor in DESCRIPTORS.items():
            if descriptor.oauth:
                self.assertTrue(descriptor.default_scopes,
                                f"{code}: oauth без scopes")
            else:
                self.assertEqual(descriptor.default_scopes, (),
                                 f"{code}: scopes без oauth")

    def test_action_units_reference_existing_actions(self):
        from billing.units import ACTION_UNITS

        actions = self._catalog_actions()
        missing = sorted(set(ACTION_UNITS) - set(actions))
        self.assertEqual(missing, [], f"units для несуществующих действий: {missing}")

    def test_action_method_covers_catalog_actions(self):
        """Read-действия идут через `ACTION_METHOD`.

        Две категории резолвятся иначе и в реестре не нужны:
        `wordstat.xmlriver.*` — отдельный backend (выбор метода в
        `mcp.handlers.call_provider`), а change-действия (`prepare` в
        `modes`) идут через `prepare → execute` и `write_disabled`.
        """
        from providers.registry import ACTION_METHOD

        actions = self._catalog_actions()
        expected = {
            action_id
            for action_id, data in actions.items()
            if not action_id.startswith("wordstat.xmlriver.")
            and "prepare" not in (data.get("modes") or [])
        }
        missing = sorted(expected - set(ACTION_METHOD))
        self.assertEqual(missing, [], f"нет live-метода: {missing}")

    def test_identity_field_role_matches_identity(self):
        """Поле, на которое ссылается auth.identity, обязано иметь role=identity."""
        for code, descriptor in DESCRIPTORS.items():
            identity = descriptor.auth.identity
            if identity is None:
                continue
            for field in descriptor.auth.fields:
                if field.key == identity:
                    self.assertEqual(
                        field.role,
                        "identity",
                        f"{code}.{field.key} is auth.identity but role={field.role!r}",
                    )

    def test_backended_sources_are_in_read_dispatch_sources(self):
        """Каждый backended source (кроме wordstat special-case) должен быть в dispatch."""
        from mais_mcp.handlers import READ_DISPATCH_SOURCES
        from providers.registry import _BACKENDS

        expected = frozenset(_BACKENDS) - {"wordstat"}
        self.assertEqual(
            READ_DISPATCH_SOURCES,
            expected,
            "READ_DISPATCH_SOURCES must cover every backended source except "
            "wordstat (special xmlriver branch); update both sides together",
        )


class RepoLinkExtractionTest(unittest.TestCase):
    def test_extracts_paths_from_all_packages(self):
        links = _repo_links("`billing/units.py` `auth/oauth_apps.py` `mais_mcp/handlers.py`")
        self.assertEqual(
            links,
            {"billing/units.py", "auth/oauth_apps.py", "mais_mcp/handlers.py"},
        )

    def test_symbol_suffix_is_stripped(self):
        self.assertEqual(
            _repo_links("`mais_mcp/handlers.py::_backend_mode`"), {"mais_mcp/handlers.py"}
        )

    def test_document_links_cover_checklist_packages(self):
        links = _repo_links(_standard_text())
        for expected in (
            "billing/units.py",
            "auth/oauth_apps.py",
            "mais_mcp/handlers.py",
            "storage/migrations.py",
        ):
            self.assertIn(expected, links, f"ссылка на {expected} не проверяется")


class AccountlessInvariantTest(unittest.TestCase):
    def test_real_descriptors_have_no_violations(self):
        for code, descriptor in DESCRIPTORS.items():
            self.assertEqual(_accountless_violations(code, descriptor), [], code)

    def test_manual_source_without_connection_is_a_violation(self):
        from dataclasses import replace

        broken = replace(DESCRIPTORS["callibri"], requires_connection=False)
        self.assertTrue(_accountless_violations("callibri", broken))

    def test_accountless_source_with_fields_is_a_violation(self):
        from dataclasses import replace
        from integrations.descriptor import AuthField, AuthSpec

        broken = replace(
            DESCRIPTORS["wordstat"],
            auth=AuthSpec(
                kind="accountless",
                connect_flow="form",
                identity=None,
                fields=(AuthField(key="token", label="Токен", type="password",
                                  secret=True),),
            ),
        )
        self.assertTrue(_accountless_violations("wordstat", broken))


class ManifestConsumptionTest(unittest.TestCase):
    def test_verify_then_select_sources_have_verification_and_backend_consults_it(self):
        """Manifest declares verification; backend must read it (not ignore)."""
        for code, descriptor in DESCRIPTORS.items():
            if descriptor.auth.connect_flow == "verify_then_select":
                self.assertIsNotNone(
                    descriptor.verification,
                    f"{code}: verify_then_select without verification",
                )

        api = (ROOT / "webapp" / "views" / "api.py").read_text(encoding="utf-8")
        self.assertIn('registry.get("callibri")', api)
        self.assertIn("verification.action", api)
        self.assertIn("verification.select", api)

    def test_metadata_manifest_fields_map_to_known_account_meta_columns(self):
        """Metadata fields stored in account_meta must be in the supported set."""
        from storage.cabinet import ACCOUNT_META_FIELD_KEYS

        # Only real account_meta columns may be mapped from manifest fields.
        self.assertEqual(ACCOUNT_META_FIELD_KEYS, frozenset({"shared_account_id"}))
        known_account_meta_columns = {
            "connection_id", "context_md", "goals", "shared_account_id",
            "validation_state", "validation_message", "checked_at",
        }
        self.assertTrue(ACCOUNT_META_FIELD_KEYS.issubset(known_account_meta_columns))
        for code, descriptor in DESCRIPTORS.items():
            for field in descriptor.auth.fields:
                if field.key in ACCOUNT_META_FIELD_KEYS:
                    self.assertEqual(field.role, "metadata", code)
                    self.assertFalse(field.secret, code)
                    self.assertFalse(field.secret_copy, code)
                    self.assertNotEqual(field.key, descriptor.auth.identity, code)


if __name__ == "__main__":
    unittest.main()
