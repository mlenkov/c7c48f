"""Дескриптор интеграции: единственная запись метаданных источника.

Кроме паспорта источника манифест описывает поля подключения (``auth``):
кабинет рисует форму из этого описания, а ``storage.cabinet.add_connection``
раскладывает присланные значения по тем же правилам. Так UI и хранение не
расходятся: новое поле добавляется только в манифест.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

# Допустимые значения ``auth``. Порядок и состав — часть контракта: значения
# проверяются строго, чтобы опечатка в манифесте была ошибкой, а не тихим
# изменением формы.
AUTH_KINDS = ("oauth", "manual", "oauth_or_manual", "accountless")
CONNECT_FLOWS = ("form", "verify_then_select")
FIELD_ROLES = ("identity", "metadata", "secret")
FIELD_TYPES = ("text", "password", "email")

_FIELD_KEYS = (
    "key",
    "label",
    "type",
    "required",
    "role",
    "secret",
    "secret_copy",
    "store_as",
    "max_length",
    "inputmode",
)
_AUTH_KEYS = ("kind", "connect_flow", "identity", "fields")
_VERIFICATION_KEYS = ("action", "select")


def _require_non_empty_string(data: dict, name: str, where: str) -> str:
    value = data[name]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: field {name!r} must be a non-empty string")
    return value


@dataclass(frozen=True)
class AuthField:
    """Описание одного поля формы подключения.

    ``role`` — смысл значения: ``identity`` (попадает в ``account_ref``),
    ``metadata`` (обычные метаданные) или ``secret`` (шифруется). ``secret`` —
    сокращённый признак секрета: такое поле обязано быть ``password`` и
    получает роль ``secret``. ``store_as`` задаёт имя ключа в SecretStore
    (нужно для совместимости: Callibri хранит токен как ``access_token``).
    ``secret_copy`` дублирует не-секретное значение (например, email) в
    SecretStore под именем ``store_as`` или ``key`` — это сохраняет прежний
    набор секретов у Callibri. ``max_length`` ограничивает сохраняемое
    значение так же, как это делал старый код по источникам, а ``inputmode``
    переносит подсказку клавиатуры в форму.
    """

    key: str
    label: str
    type: str = "text"
    required: bool = False
    role: str = "metadata"
    secret: bool = False
    secret_copy: bool = False
    store_as: str = ""
    max_length: int | None = None
    inputmode: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any], index: int) -> "AuthField":
        where = f"auth.fields[{index}]"
        if not isinstance(data, dict):
            raise ValueError(f"{where} must be a JSON object")
        unknown = sorted(set(data) - set(_FIELD_KEYS))
        if unknown:
            raise ValueError(f"{where}: unknown field(s): " + ", ".join(unknown))

        key = _require_non_empty_string(data, "key", where)
        label = _require_non_empty_string(data, "label", where)

        field_type = data.get("type", "text")
        if field_type not in FIELD_TYPES:
            raise ValueError(
                f"{where}: field 'type' must be one of {', '.join(FIELD_TYPES)}"
            )

        required = data.get("required", False)
        if not isinstance(required, bool):
            raise ValueError(f"{where}: field 'required' must be a boolean")

        secret = data.get("secret", False)
        if not isinstance(secret, bool):
            raise ValueError(f"{where}: field 'secret' must be a boolean")

        secret_copy = data.get("secret_copy", False)
        if not isinstance(secret_copy, bool):
            raise ValueError(f"{where}: field 'secret_copy' must be a boolean")
        if secret and secret_copy:
            raise ValueError(
                f"{where}: a field cannot be both 'secret' and 'secret_copy'"
            )

        role = data.get("role", "secret" if secret else "metadata")
        if role not in FIELD_ROLES:
            raise ValueError(
                f"{where}: field 'role' must be one of {', '.join(FIELD_ROLES)};"
                f" got {role!r}"
            )
        if secret and role != "secret":
            raise ValueError(f"{where}: secret field must have role 'secret'")
        if role == "secret" and not secret:
            raise ValueError(f"{where}: role 'secret' requires 'secret': true")

        if secret and field_type != "password":
            raise ValueError(f"{where}: secret fields must have type 'password'")

        store_as = data.get("store_as", "")
        if not isinstance(store_as, str):
            raise ValueError(f"{where}: field 'store_as' must be a string")
        if store_as and not (secret or secret_copy):
            raise ValueError(
                f"{where}: field 'store_as' is only allowed for secret or secret_copy fields"
            )

        max_length = data.get("max_length")
        if max_length is not None:
            if isinstance(max_length, bool) or not isinstance(max_length, int) or max_length < 1:
                raise ValueError(
                    f"{where}: field 'max_length' must be a positive integer"
                )

        inputmode = data.get("inputmode", "")
        if not isinstance(inputmode, str):
            raise ValueError(f"{where}: field 'inputmode' must be a string")

        return cls(
            key=key,
            label=label,
            type=field_type,
            required=required,
            role=role,
            secret=secret,
            secret_copy=secret_copy,
            store_as=store_as,
            max_length=max_length,
            inputmode=inputmode,
        )


@dataclass(frozen=True)
class AuthSpec:
    """Как источник получает доступ и какие поля спрашивает кабинет."""

    kind: str
    connect_flow: str
    identity: str | None
    fields: tuple[AuthField, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuthSpec":
        if not isinstance(data, dict):
            raise ValueError("auth must be a JSON object")
        unknown = sorted(set(data) - set(_AUTH_KEYS))
        if unknown:
            raise ValueError("auth: unknown field(s): " + ", ".join(unknown))
        for name in ("kind", "connect_flow", "fields"):
            if name not in data:
                raise ValueError(f"auth: missing required field {name!r}")

        kind = data["kind"]
        if kind not in AUTH_KINDS:
            raise ValueError(
                "auth: field 'kind' must be one of " + ", ".join(AUTH_KINDS)
            )
        connect_flow = data["connect_flow"]
        if connect_flow not in CONNECT_FLOWS:
            raise ValueError(
                "auth: field 'connect_flow' must be one of " + ", ".join(CONNECT_FLOWS)
            )

        identity = data.get("identity")
        if identity is not None:
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError("auth: field 'identity' must be a non-empty string")

        raw_fields = data["fields"]
        if not isinstance(raw_fields, list):
            raise ValueError("auth: field 'fields' must be an array")
        parsed: list[AuthField] = []
        seen: set[str] = set()
        for index, item in enumerate(raw_fields):
            field = AuthField.from_dict(item, index)
            if field.key in seen:
                raise ValueError(f"auth: duplicate field key {field.key!r}")
            seen.add(field.key)
            parsed.append(field)

        # Особый случай: у OAuth-only приложений (disk, audience) identity
        # объявлена, но полей формы нет — логин приходит из OAuth.
        if parsed and identity is not None and identity not in seen:
            raise ValueError(
                f"auth: identity {identity!r} does not match any field key"
            )

        return cls(
            kind=kind,
            connect_flow=connect_flow,
            identity=identity,
            fields=tuple(parsed),
        )

    def field(self, key: str) -> AuthField | None:
        return next((item for item in self.fields if item.key == key), None)


@dataclass(frozen=True)
class AuthVerification:
    """Шаг проверки доступа: действие провайдера и поле выбора."""

    action: str
    select: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuthVerification":
        if not isinstance(data, dict):
            raise ValueError("verification must be a JSON object")
        unknown = sorted(set(data) - set(_VERIFICATION_KEYS))
        if unknown:
            raise ValueError(
                "verification: unknown field(s): " + ", ".join(unknown)
            )
        for name in _VERIFICATION_KEYS:
            if name not in data:
                raise ValueError(f"verification: missing required field {name!r}")
        return cls(
            action=_require_non_empty_string(data, "action", "verification"),
            select=_require_non_empty_string(data, "select", "verification"),
        )


@dataclass(frozen=True)
class IntegrationDescriptor:
    """Неизменяемое описание источника.

    ``title`` — публичный заголовок MCP-фасада, ``label`` — подпись кабинета,
    ``summary`` — описание источника в фасаде, ``cabinet_summary`` — текст
    карточки источника в кабинете. Поверхности различаются исторически,
    поэтому хранятся явно, а не выводятся одна из другой.

    ``available`` отделяет источники фасада и кабинета (direct, metrica,
    wordstat, callibri) от тех, что пока живут только в OAuth-реестре
    (disk, audience): у них есть приложение и scopes, но нет действий.
    ``default_units`` — стоимость read-действия по умолчанию; конкретные
    тяжёлые действия задаются в ``billing.units.ACTION_UNITS``.

    ``auth`` — поля подключения и способ получения доступа; ``verification`` —
    необязательный следующий шаг (у Callibri — проверка доступа и выбор
    проекта).
    """

    code: str
    title: str
    label: str
    summary: str
    cabinet_summary: str
    category: str
    letter: str
    cols: int
    requires_connection: bool
    oauth: bool
    auth: AuthSpec
    default_scopes: tuple[str, ...] = ()
    default_units: int = 1
    available: bool = True
    verification: AuthVerification | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IntegrationDescriptor":
        """Собрать дескриптор из JSON-манифеста с проверкой всех полей.

        Манифест обязан содержать ровно поля дескриптора: пропуск и лишний
        ключ одинаково опасны (опечатка в поле молча выключила бы метаданные),
        поэтому оба случая — ``ValueError``. Исключение — необязательный
        ``verification``. ``default_scopes`` в JSON — массив строк, в
        дескрипторе — кортеж.

        Имя файла здесь не проверяется: это делает ``integrations.registry``,
        который добавляет его к сообщению об ошибке.
        """
        if not isinstance(data, dict):
            raise ValueError(
                f"manifest must be a JSON object, got {type(data).__name__}"
            )
        expected = tuple(field.name for field in fields(cls))
        required = tuple(name for name in expected if name != "verification")
        missing = [name for name in required if name not in data]
        if missing:
            raise ValueError("missing required field(s): " + ", ".join(missing))
        unknown = sorted(set(data) - set(expected))
        if unknown:
            raise ValueError("unknown field(s): " + ", ".join(unknown))

        for name in (
            "code",
            "title",
            "label",
            "summary",
            "cabinet_summary",
            "category",
            "letter",
        ):
            value = data[name]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"field {name!r} must be a non-empty string")

        cols = data["cols"]
        if isinstance(cols, bool) or not isinstance(cols, int) or cols < 1:
            raise ValueError("field 'cols' must be a positive integer")

        for name in ("requires_connection", "oauth", "available"):
            if not isinstance(data[name], bool):
                raise ValueError(f"field {name!r} must be a boolean")

        scopes = data["default_scopes"]
        if not isinstance(scopes, (list, tuple)):
            raise ValueError("field 'default_scopes' must be an array of strings")
        for scope in scopes:
            if not isinstance(scope, str) or not scope.strip():
                raise ValueError(
                    "field 'default_scopes' must contain non-empty strings"
                )

        units = data["default_units"]
        if isinstance(units, bool) or not isinstance(units, int) or units < 0:
            raise ValueError("field 'default_units' must be a non-negative integer")

        verification = data.get("verification")
        if verification is not None:
            verification = AuthVerification.from_dict(verification)

        return cls(
            code=data["code"],
            title=data["title"],
            label=data["label"],
            summary=data["summary"],
            cabinet_summary=data["cabinet_summary"],
            category=data["category"],
            letter=data["letter"],
            cols=cols,
            requires_connection=data["requires_connection"],
            oauth=data["oauth"],
            auth=AuthSpec.from_dict(data["auth"]),
            default_scopes=tuple(scopes),
            default_units=units,
            available=data["available"],
            verification=verification,
        )
