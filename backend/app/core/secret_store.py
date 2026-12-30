"""Secrets that Depl0y has to be able to read again, encrypted in the database.

Values are marked with a prefix, so rows written by older versions (plain text) stay readable;
they are encrypted at the next start. The key is ENCRYPTION_KEY, as for host passwords.
"""
import logging

from cryptography.fernet import InvalidToken
from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

from app.core.security import decrypt_data, encrypt_data

logger = logging.getLogger(__name__)

PREFIX = "enc:v1:"
MASK = "********"

# System settings that hold a credential, alone or inside JSON
SECRET_SETTINGS = frozenset({"smtp_password", "slack_webhook_url", "webhooks", "pagerduty_settings", "pagerduty_routing_key"})
# These encrypt their own fields; they are only masked here
_MASKED_SETTINGS = SECRET_SETTINGS | {"influxdb_settings", "oidc_settings"}


def seal(value: str) -> str:
    return value if value.startswith(PREFIX) else PREFIX + encrypt_data(value)


def unseal(value: str) -> str:
    if not value.startswith(PREFIX):
        return value
    try:
        return decrypt_data(value[len(PREFIX):])
    except InvalidToken:
        # A database restored without its key: act as if the secret was never set
        logger.error("A stored secret cannot be decrypted with the current ENCRYPTION_KEY")
        return ""


def masked(key: str, value: str) -> str:
    """The value as the settings page may show it."""
    return MASK if value and key in _MASKED_SETTINGS else value


class EncryptedString(TypeDecorator):
    """A text column that is encrypted at rest and plain text in Python."""
    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return seal(value) if value else value

    def process_result_value(self, value, dialect):
        return unseal(value) if value else value
