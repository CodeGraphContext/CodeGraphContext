"""Safety checks for the on-demand bundle workflow and its publish script. Runs offline."""
import base64
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
BUNDLE_WORKFLOW = ROOT / ".github" / "workflows" / "generate-bundle-on-demand.yml"
REGISTRY = "org/registry"


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def scripts(workflow):
    """Yield every piece of text in a workflow that is executed as code."""
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            yield step.get("run", "")
            yield str(step.get("with", {}).get("script", ""))


# --- Workflow definitions ---------------------------------------------------

# Values that people outside the project can choose. Numbers, SHAs and the
# repository's own name are not in this list because they cannot carry code.
UNTRUSTED = re.compile(
    r"\$\{\{[^}]*(\binputs\.|github\.head_ref|github\.ref_name|github\.event\.(?!repository\.name\b|pull_request\.number\b))"
)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_no_workflow_puts_untrusted_values_into_code(path):
    for script in scripts(load(path)):
        assert not UNTRUSTED.search(script)


def test_bundle_workflow_puts_no_expression_into_code():
    for script in scripts(load(BUNDLE_WORKFLOW)):
        assert "${{" not in script


def test_only_the_publish_job_gets_secrets_and_nothing_can_write_to_github():
    workflow = load(BUNDLE_WORKFLOW)
    assert workflow["permissions"] == {"contents": "read"}
    for name, job in workflow["jobs"].items():
        assert "write" not in str(job.get("permissions", {}))
        assert ("secrets." in json.dumps(job)) == (name == "publish")
        assert name == "validate" or "github.event" not in json.dumps(job)


def test_publishing_is_serialized_and_waiting_runs_are_kept():
    publish = load(BUNDLE_WORKFLOW)["jobs"]["publish"]
    assert publish["concurrency"] == {"group": "hf-registry-manifest", "queue": "max"}


# --- Input validation inside the workflow -----------------------------------

@pytest.fixture
def validate(tmp_path):
    bash = shutil.which("bash")
    if bash is None or sys.platform == "win32":
        pytest.skip("needs bash")
    (step,) = load(BUNDLE_WORKFLOW)["jobs"]["validate"]["steps"]

    def run(url, email=""):
        output = tmp_path / "output"
        output.write_text("")
        env = {"REPO_URL": url, "EMAIL": email, "GITHUB_OUTPUT": str(output), "PATH": "/usr/bin:/bin"}
        assert set(step["env"]) <= set(env)
        result = subprocess.run([bash, "-e", "-c", step["run"]], env=env, cwd=tmp_path, capture_output=True, text=True)
        assert [path.name for path in tmp_path.iterdir()] == ["output"]
        return result.returncode, output.read_text()

    return run


@pytest.mark.parametrize("url, owner, repo", [
    ("https://github.com/psf/requests", "psf", "requests"),
    ("https://github.com/psf/requests/", "psf", "requests"),
    ("https://github.com/psf/requests.git", "psf", "requests"),
    ("https://github.com/psf/requests.git/", "psf", "requests"),
    ("http://www.github.com/Org-1/foo_bar.js", "Org-1", "foo_bar.js"),
    ("https://github.com/octocat/octocat.github.io", "octocat", "octocat.github.io"),
])
def test_workflow_accepts_repository_urls(validate, url, owner, repo):
    assert validate(url, "a.b+c@mail.example.org") == (0, f"owner={owner}\nrepo={repo}\nemail=a.b+c@mail.example.org\n")


@pytest.mark.parametrize("url", [
    "", "https://github.com/o", "https://github.com/o/r/tree/main", "https://github.com/o/r#x", "https://github.com/o/r?x=y",
    "https://github.com/o/r#$(touch x)", "https://github.com/o/$(touch x)", "https://github.com/o/`touch x`",
    'https://github.com/o/r";touch x;"', "https://github.com/o/r;touch", "https://github.com/o/$HOME",
    " https://github.com/o/r", "https://github.com/o/r ", "https://github.com/o/r r",
    "https://github.com/o/r\n", "https://github.com/o/r\nowner=x", "x\nhttps://github.com/o/r",
    "https://github.com/o/.", "https://github.com/o/..", "https://github.com/o/.git", "https://github.com/o/r.git.git",
    "https://github.com/-o/r", "https://github.com/ö/r", f"https://github.com/o/{'r' * 101}",
    "https://github.com.example/o/r", "https://user@github.com/o/r", "github.com/o/r",
])
def test_workflow_rejects_everything_else(validate, url):
    assert validate(url) == (1, "")


@pytest.mark.parametrize("email", [
    "a", "a@b", "a@b.co,c@d.co", "a@b.co\nBcc: c@d.co", "a@b.co\n", " a@b.co", "N <a@b.co>", "$(touch x)@b.co", "`touch x`@b.co",
])
def test_workflow_rejects_invalid_email(validate, email):
    assert validate("https://github.com/o/r", email) == (1, "")


# --- Publishing to the registry ---------------------------------------------

class HubError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = SimpleNamespace(status_code=status)


class FakeHub:
    """An in-memory registry with the few client calls the script uses."""

    def __init__(self, tmp_path, files):
        self.tmp_path, self.files = tmp_path, dict(files)
        self.sha, self.commits, self.fail, self.race = "sha0", [], {}, []

    def _call(self, name, revision=None):
        if name in self.fail:
            raise self.fail[name]
        assert revision in (None, self.sha)

    def dataset_info(self, repo_id):
        self._call("dataset_info")
        return SimpleNamespace(sha=self.sha)

    def list_repo_files(self, repo_id, *, repo_type, revision):
        self._call("list_repo_files", revision)
        return list(self.files)

    def hf_hub_download(self, repo_id, filename, *, repo_type, revision):
        self._call("hf_hub_download", revision)
        path = self.tmp_path / "download"
        path.write_bytes(self.files[filename])
        return str(path)

    def create_commit(self, repo_id, operations, *, commit_message, repo_type, parent_commit):
        if self.race:
            self.race.pop(0)()
        if parent_commit != self.sha:
            raise HubError(412)
        self._call("create_commit")
        self.files.update(operations)
        self.commits.append(dict(operations))
        self.sha = f"sha{len(self.commits)}"

    @property
    def bundles(self):
        return json.loads(self.files["manifest.json"])["bundles"]


@pytest.fixture
def script(monkeypatch, tmp_path):
    """The publish script, with a stand-in for the Hugging Face client (not a test dependency)."""
    hub, errors = ModuleType("huggingface_hub"), ModuleType("huggingface_hub.errors")
    hub.CommitOperationAdd = lambda path_in_repo, path_or_fileobj: (path_in_repo, path_or_fileobj)
    hub.HfApi = lambda token: script.api
    errors.HfHubHTTPError = HubError
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.errors", errors)
    spec = importlib.util.spec_from_file_location("publish_bundle", ROOT / "scripts" / "publish_bundle.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script.time, "sleep", lambda seconds: None)

    bundle = "cgc__o__r__main__abc1234.cgc"
    (tmp_path / bundle).write_bytes(b"bundle")
    for name, value in {
        "HF_TOKEN": "test", "HF_REGISTRY_REPO": REGISTRY, "TARGET_OWNER": "o", "TARGET_REPO": "r", "BUNDLE_VERSION": "main",
        "BUNDLE_SIZE": "1.2M", "BUNDLE_NAME": bundle, "BUNDLE_DIR": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HF_ADMIN_WRITE_TOKEN", raising=False)
    return script


def manifest(*entries):
    return {"manifest.json": json.dumps({"bundles": list(entries), "other": 1}).encode()}


OTHER = {"repo": "someone/else", "version": "main"}


def test_publish_keeps_other_entries_and_replaces_its_own(script, tmp_path):
    script.api = FakeHub(tmp_path, manifest(OTHER, {"repo": "O/R", "version": "main"}, {"repo": "o/r", "version": "v1"}))
    script.main()
    assert [(b["repo"], b["version"]) for b in script.api.bundles] == [("someone/else", "main"), ("o/r", "v1"), ("o/r", "main")]
    assert json.loads(script.api.files["manifest.json"])["other"] == 1
    assert set(script.api.bundles[-1]) == {"name", "repo", "bundle_name", "version", "size", "download_url", "generated_at", "source"}
    # The bundle and the manifest that points at it arrive in one commit
    (commit,) = script.api.commits
    assert base64.b64decode(commit["bundles/cgc__o__r__main__abc1234.cgc.base64"]) == b"bundle"


def test_merge_adds_many_entries_and_replaces_older_ones(script):
    old = {"bundles": [OTHER, {"repo": "O/R", "version": "main", "size": "old"}, {"repo": "o/r", "version": "v1"}], "other": 1}
    before = json.dumps(old)
    new = [{"repo": "o/r", "version": "main", "size": "first"}, {"repo": "a/b", "version": "main"},
           {"repo": "o/r", "version": "main", "size": "last"}]
    assert script.merge_entries(old, new) == {
        "bundles": [OTHER, {"repo": "o/r", "version": "v1"}, {"repo": "o/r", "version": "main", "size": "last"},
                    {"repo": "a/b", "version": "main"}],
        "other": 1,
    }
    assert script.merge_entries(old, []) == old
    assert json.dumps(old) == before


def test_publish_sends_many_bundles_in_one_commit(script, tmp_path):
    api = FakeHub(tmp_path, manifest(OTHER))
    entries = [script.make_entry(REGISTRY, "o", f"r{n}", "main", "1M", f"cgc__o__r{n}__main__abc1234.cgc") for n in range(3)]
    files = {f"bundles/{entry['bundle_name']}": b"x" for entry in entries}
    script.publish(api, REGISTRY, entries, files)
    assert [b["repo"] for b in api.bundles] == ["someone/else", "o/r0", "o/r1", "o/r2"]
    (commit,) = api.commits
    assert set(commit) == {*files, "manifest.json"}


def test_publish_starts_a_manifest_only_for_a_new_registry(script, tmp_path):
    script.api = FakeHub(tmp_path, {"README.md": b""})
    script.main()
    assert [b["repo"] for b in script.api.bundles] == ["o/r"]


@pytest.mark.parametrize("call", ["dataset_info", "list_repo_files", "hf_hub_download"])
@pytest.mark.parametrize("error", [HubError(401), HubError(404), HubError(429), HubError(500), FileNotFoundError(), TimeoutError()], ids=str)
def test_publish_aborts_when_the_manifest_cannot_be_read(script, tmp_path, call, error):
    script.api = FakeHub(tmp_path, manifest(OTHER))
    script.api.fail[call] = error
    with pytest.raises(type(error)):
        script.main()
    assert script.api.commits == []


@pytest.mark.parametrize("files", [
    {"bundles/x.cgc.base64": b""},
    {"manifest.json": b"<html>"}, {"manifest.json": b""}, {"manifest.json": b"[]"},
    {"manifest.json": b"{}"}, {"manifest.json": b'{"bundles": null}'},
])
def test_publish_aborts_on_a_missing_or_damaged_manifest(script, tmp_path, files):
    script.api = FakeHub(tmp_path, files)
    with pytest.raises((script.PublishError, ValueError)):
        script.main()
    assert script.api.commits == []


def test_publish_keeps_an_entry_added_by_someone_else_meanwhile(script, tmp_path):
    api = script.api = FakeHub(tmp_path, manifest(OTHER))

    def website_upload():
        api.files.update(manifest(OTHER, {"repo": "web/upload", "version": "1"}))
        api.sha = "changed"

    api.race.append(website_upload)
    script.main()
    assert [b["repo"] for b in api.bundles] == ["someone/else", "web/upload", "o/r"]


def test_publish_gives_up_when_the_registry_keeps_changing_or_the_commit_fails(script, tmp_path):
    api = script.api = FakeHub(tmp_path, manifest(OTHER))
    api.race = [lambda n=n: setattr(api, "sha", f"changed{n}") for n in range(script.MAX_ATTEMPTS)]
    with pytest.raises(HubError, match="412"):
        script.main()
    assert api.race == [] and api.commits == []
    api.fail["create_commit"] = HubError(500)
    with pytest.raises(HubError, match="500"):
        script.main()


@pytest.mark.parametrize("name, value", [
    ("BUNDLE_NAME", "cgc__someone__else__main__abc1234.cgc"), ("BUNDLE_NAME", "../cgc__o__r__main__abc1234.cgc"),
    ("BUNDLE_NAME", "cgc__o__r__main__def5678.cgc"), ("BUNDLE_NAME", ""), ("BUNDLE_VERSION", "a/b"), ("BUNDLE_SIZE", "1M\nx"),
])
def test_publish_rejects_a_bundle_that_does_not_match_the_request(script, tmp_path, monkeypatch, name, value):
    script.api = FakeHub(tmp_path, manifest(OTHER))
    monkeypatch.setenv(name, value)
    with pytest.raises(script.PublishError):
        script.main()
    assert script.api.commits == []
