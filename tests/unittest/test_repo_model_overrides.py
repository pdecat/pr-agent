import pytest

from pr_agent.algo.cli_args import CliArgs
from pr_agent.config_loader import get_settings
from pr_agent.config_security import is_repo_host_only_key
from pr_agent.git_providers import utils as provider_utils


class Provider:
    def __init__(self, repo):
        self.repo = repo

    def get_pr_identity(self):
        return {"repo": self.repo}


@pytest.fixture
def settings():
    """Start each test from a known host model and restore the touched keys afterwards."""
    current = get_settings(use_context=False)
    saved = {key: current.get(f"config.{key}") for key in ("model", "repo_model_overrides", "use_repo_settings_file")}
    current.set("config.model", "host-model")
    yield current
    for key, value in saved.items():
        current.set(f"config.{key}", value)


def _apply(settings, overrides, repo):
    settings.set("config.repo_model_overrides", overrides)
    provider_utils._apply_repo_model_override(Provider(repo))
    return settings.get("config.model")


@pytest.mark.parametrize(("overrides", "repo", "expected"), [
    ({"grp/proj": "m1"}, "grp/proj", "m1"),
    ({"grp": "m1"}, "grp/sub/proj", "m1"),
    ({"grp": "m1", "grp/sub": "m2"}, "grp/sub/proj", "m2"),
    ({"Grp/Proj/": "m1"}, "grp/proj", "m1"),
    ({"grp/proj": "m1"}, "Grp/Proj", "m1"),
    ({"grp/pro": "m1"}, "grp/proj", "host-model"),
    ({"other": "m1"}, "grp/proj", "host-model"),
    ({}, "grp/proj", "host-model"),
    ({"grp/proj": "m1"}, "", "host-model"),
])
def test_longest_matching_path_or_group_wins(settings, overrides, repo, expected):
    assert _apply(settings, overrides, repo) == expected


@pytest.mark.parametrize("value", ['{"grp/proj": "m1"}', '{ "grp/proj" = "m1" }', ' {"grp": "m1"} '])
def test_env_style_string_values_are_parsed(settings, value):
    assert _apply(settings, value, "grp/proj") == "m1"


@pytest.mark.parametrize("value", ["not a table", '["grp/proj"]', '{"grp/proj": 3}', '{"": "m1"}', 42])
def test_invalid_values_leave_the_model_alone(settings, value):
    assert _apply(settings, value, "grp/proj") == "host-model"


def test_provider_errors_leave_the_model_alone(settings):
    class BrokenProvider:
        def get_pr_identity(self):
            raise RuntimeError("no identity")

    settings.set("config.repo_model_overrides", {"grp/proj": "m1"})
    provider_utils._apply_repo_model_override(BrokenProvider())
    assert settings.get("config.model") == "host-model"


def test_repositories_and_comments_cannot_set_it():
    assert is_repo_host_only_key("config", "repo_model_overrides")
    allowed, offending = CliArgs.validate_user_args(['--config.repo_model_overrides={"grp/proj": "m1"}'])
    assert not allowed
    assert "repo_model_overrides" in offending


def test_apply_repo_settings_applies_the_override_last(settings, monkeypatch):
    monkeypatch.setattr(provider_utils, "apply_host_settings", lambda: None)
    monkeypatch.setattr(provider_utils, "get_git_provider_with_context", lambda pr_url: Provider("grp/proj"))
    settings.set("config.use_repo_settings_file", False)
    settings.set("config.repo_model_overrides", {"grp": "m1"})

    provider = provider_utils.apply_repo_settings("https://example.com/grp/proj/-/merge_requests/1")

    assert provider.repo == "grp/proj"
    assert settings.get("config.model") == "m1"
