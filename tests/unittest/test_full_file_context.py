import pytest

from pr_agent.algo import pr_processing, token_budget
from pr_agent.algo.pr_processing import (
    get_full_file_context_max_lines,
    get_pr_diff,
    get_pr_multi_diffs,
    pr_generate_extended_diff,
)
from pr_agent.algo.types import EDIT_TYPE, FilePatchInfo
from pr_agent.config_loader import get_settings

LINES = 30
BASE = "".join(f"l{i}\n" for i in range(1, LINES + 1))
HEAD = BASE.replace("l20\n", "L20\n")
PATCH = "@@ -20 +20 @@\n-l20\n+L20"


class WordTokenHandler:
    def __init__(self, prompt_tokens=0):
        self.prompt_tokens = prompt_tokens

    def count_tokens(self, text):
        return len(text.split())


class FakeProvider:
    def __init__(self, files):
        self.files = files

    def get_diff_files(self):
        return self.files

    def get_languages(self):
        return {"YAML": 100}


def _file(filename="tpl.yaml", base=BASE, head=HEAD, patch=PATCH, edit_type=EDIT_TYPE.MODIFIED):
    return FilePatchInfo(base_file=base, head_file=head, patch=patch, filename=filename, edit_type=edit_type)


def _render(files, full_file_max_lines, before=5, after=1):
    patches, _, _ = pr_generate_extended_diff(
        [{"files": files}], WordTokenHandler(), False,
        patch_extra_lines_before=before, patch_extra_lines_after=after,
        full_file_max_lines=full_file_max_lines)
    return patches


def _whole_file_patch(filename="tpl.yaml"):
    context_before = "".join(f" l{i}\n" for i in range(1, 20))
    context_after = "".join(f" l{i}\n" for i in range(21, LINES + 1))
    return (f"\n\n## File: '{filename}'\n\n@@ -1,{LINES} +1,{LINES} @@ \n"
            f"{context_before}-l20\n+L20\n{context_after}")


@pytest.fixture
def config():
    """Set config keys for one test and restore them afterwards."""
    settings = get_settings(use_context=False)
    saved = {}

    def _set(key, value):
        saved.setdefault(key, settings.get(f"config.{key}"))
        settings.set(f"config.{key}", value)

    _set("allow_dynamic_context", False)
    yield _set
    for key, value in saved.items():
        settings.set(f"config.{key}", value)


class TestWholeFileRendering:
    def test_small_file_is_sent_whole(self, config):
        assert _render([_file()], LINES) == [_whole_file_patch()]

    def test_file_over_the_threshold_keeps_the_regular_extension(self, config):
        assert _render([_file()], LINES - 1) == _render([_file()], 0)
        assert "l1\n" not in _render([_file()], LINES - 1)[0]

    def test_whole_file_bypasses_dynamic_context(self, config):
        config("allow_dynamic_context", True)
        config("max_extra_lines_before_dynamic_context", 10)
        base = BASE.replace("l15\n", "def foo():\n")
        head = HEAD.replace("l15\n", "def foo():\n")
        patch = "@@ -20 +20 @@ def foo():\n-l20\n+L20"

        regular = _render([_file(base=base, head=head, patch=patch)], 0)[0]
        whole = _render([_file(base=base, head=head, patch=patch)], LINES)[0]

        assert "@@ -15,7 +15,7 @@" in regular
        assert "@@ -1,30 +1,30 @@" in whole
        assert " l1\n" in whole and " l30\n" in whole

    def test_skipped_extensions_keep_their_hunk_only_patch(self, config):
        config("patch_extension_skip_types", [".md"])
        rendered = _render([_file(filename="doc.md")], LINES)[0]
        assert rendered == f"\n\n## File: 'doc.md'\n\n{PATCH}\n"

    @pytest.mark.parametrize(("base", "head", "edit_type"), [
        ("", HEAD, EDIT_TYPE.ADDED),
        (BASE, "", EDIT_TYPE.DELETED),
    ])
    def test_added_and_deleted_files_are_unaffected(self, config, base, head, edit_type):
        file = _file(base=base, head=head, edit_type=edit_type)
        assert _render([file], LINES) == _render([file], 0)

    def test_bytes_contents_are_counted(self, config):
        file = _file(base=BASE.encode(), head=HEAD.encode())
        assert _render([file], LINES) == [_whole_file_patch()]


@pytest.mark.parametrize(("value", "expected"), [
    (0, 0), (1500, 1500), ("1500", 1500), (-3, 0), ("many", 0), (True, 0), (None, 0), ([1500], 0),
])
def test_setting_value_is_parsed_defensively(config, value, expected):
    config("full_file_context_max_lines", value)
    assert get_full_file_context_max_lines() == expected


BIG = 3000
BIG_BASE = "".join(f"l{i}\n" for i in range(1, BIG + 1))
BIG_HEAD = BIG_BASE.replace("l2000\n", "L2000\n")
BIG_PATCH = "@@ -2000 +2000 @@\n-l2000\n+L2000"


def _big_file():
    return _file(base=BIG_BASE, head=BIG_HEAD, patch=BIG_PATCH)


def _no_compression(*args, **kwargs):
    pytest.fail("A diff that fits with the regular extension must not be compressed")


class TestBudgetFallback:
    def test_whole_file_is_sent_when_it_fits(self, config, monkeypatch):
        config("full_file_context_max_lines", BIG)
        monkeypatch.setattr(token_budget, "get_max_tokens", lambda model, **kwargs: 100_000)
        diff = get_pr_diff(FakeProvider([_big_file()]), WordTokenHandler(), "model")
        assert " l1\n" in diff and f" l{BIG}\n" in diff

    def test_get_pr_diff_falls_back_to_the_regular_extension(self, config, monkeypatch):
        config("full_file_context_max_lines", BIG)
        monkeypatch.setattr(token_budget, "get_max_tokens", lambda model, **kwargs: 2_000)
        monkeypatch.setattr(pr_processing, "pr_generate_compressed_diff", _no_compression)

        diff = get_pr_diff(FakeProvider([_big_file()]), WordTokenHandler(), "model")

        assert "-l2000\n+L2000" in diff
        assert " l1995\n" in diff and " l2001\n" in diff
        assert " l1\n" not in diff and f" l{BIG}\n" not in diff

    def test_get_pr_multi_diffs_falls_back_without_duplicating_deleted_files(self, config, monkeypatch):
        config("full_file_context_max_lines", BIG)
        monkeypatch.setattr(token_budget, "get_max_tokens", lambda model, **kwargs: 2_000)
        gone = _file(filename="gone.yaml", base="one\ntwo\n", head="", patch="@@ -1,2 +0,0 @@\n-one\n-two",
                     edit_type=EDIT_TYPE.DELETED)
        deleted = []

        chunks = get_pr_multi_diffs(FakeProvider([gone, _big_file()]), WordTokenHandler(), "model",
                                    deleted_files=deleted, include_filtered_file_names=False)

        assert deleted == ["gone.yaml"]
        assert len(chunks) == 1
        # get_pr_multi_diffs renders line-numbered hunks: regular context starts at line 1995.
        assert "@@ -1995,7 +1995,7 @@" in chunks[0] and "2000 +L2000" in chunks[0]
        assert "\n1  l1\n" not in chunks[0]
