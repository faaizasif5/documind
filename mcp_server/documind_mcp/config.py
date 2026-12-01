"""Settings from environment variables."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DEFAULT_API_URL = "http://127.0.0.1:8000/api/v1"
_KEY_PREFIX = "dm_"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class ConfigError(Exception):
    """A setting is missing or unsafe. The message is safe to show: it never holds the key."""


@dataclass(frozen=True, slots=True)
class Config:
    api_url: str
    api_key: str = field(repr=False)


def load_config(env: Mapping[str, str]) -> Config:
    api_key = env.get("DOCUMIND_API_KEY", "").strip()
    if not api_key:
        raise ConfigError("Set DOCUMIND_API_KEY to a key from DocuMind's user menu > API keys.")
    if not api_key.startswith(_KEY_PREFIX):
        raise ConfigError(f"DOCUMIND_API_KEY should start with {_KEY_PREFIX!r}.")

    api_url = (env.get("DOCUMIND_API_URL", "").strip() or DEFAULT_API_URL).rstrip("/")
    parts = urlsplit(api_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("DOCUMIND_API_URL must be a full http(s) URL.")
    # Plain http would send the key unencrypted over the network.
    if parts.scheme == "http" and parts.hostname not in _LOCAL_HOSTS:
        raise ConfigError("DOCUMIND_API_URL must use https unless it is on this computer.")
    return Config(api_url=api_url, api_key=api_key)
