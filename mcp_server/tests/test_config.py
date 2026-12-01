import pytest

from documind_mcp.config import DEFAULT_API_URL, ConfigError, load_config

KEY = "dm_secret"


def test_defaults_to_the_local_api() -> None:
    config = load_config({"DOCUMIND_API_KEY": f" {KEY} "})
    assert (config.api_url, config.api_key) == (DEFAULT_API_URL, KEY)


def test_trailing_slash_is_dropped() -> None:
    env = {"DOCUMIND_API_KEY": KEY, "DOCUMIND_API_URL": "https://api.example.test/api/v1/"}
    assert load_config(env).api_url == "https://api.example.test/api/v1"


@pytest.mark.parametrize("key", [None, "", "   ", "sk-something"])
def test_missing_or_wrong_key_is_refused(key: str | None) -> None:
    with pytest.raises(ConfigError) as error:
        load_config({} if key is None else {"DOCUMIND_API_KEY": key})
    assert "sk-something" not in str(error.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.test/api/v1",
        "http://127.0.0.1.example.test",
        "http://localhost@example.test",
        "ftp://localhost",
        "api.example.test",
        "https://",
    ],
)
def test_unsafe_or_malformed_url_is_refused(url: str) -> None:
    with pytest.raises(ConfigError):
        load_config({"DOCUMIND_API_KEY": KEY, "DOCUMIND_API_URL": url})


def test_key_is_not_in_the_repr() -> None:
    assert KEY not in repr(load_config({"DOCUMIND_API_KEY": KEY}))
