"""Safety checks for the bundle workflows and their scripts. Runs offline."""
import base64
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
BUNDLE_WORKFLOW = ROOT / ".github" / "workflows" / "generate-bundle-on-demand.yml"
WEEKLY_WORKFLOW = ROOT / ".github" / "workflows" / "index-popular-repos.yml"
both_workflows = pytest.mark.parametrize("path", [BUNDLE_WORKFLOW, WEEKLY_WORKFLOW], ids=lambda path: path.stem)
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


@both_workflows
def test_bundle_workflows_put_no_expression_into_code(path):
    for script in scripts(load(path)):
        assert "${{" not in script


@both_workflows
def test_only_the_publish_job_gets_secrets_and_nothing_can_write_to_github(path):
    workflow = load(path)
    assert workflow["permissions"] == {"contents": "read"}
    for name, job in workflow["jobs"].items():
        assert "write" not in str(job.get("permissions", {}))
        assert ("secrets." in json.dumps(job)) == (name == "publish")
        assert name == "validate" or "github.event" not in json.dumps(job)


@both_workflows
def test_publishing_is_serialized_and_waiting_runs_are_kept(path):
    publish = load(path)["jobs"]["publish"]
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


def test_weekly_entry_replaces_the_previous_one_but_never_an_upload(script):
    kept = [OTHER, {"repo": "o/r", "version": "v2", "source": "web-upload"}, {"repo": "o/r", "version": "main", "source": "server-indexed"},
            {"repo": "someone/else", "version": "v1", "weekly": True}]
    replaced = [{"repo": "O/R", "version": "v1", "source": "server-indexed", "weekly": True},
                {"repo": "o/r", "version": "v2", "source": "server-indexed"}]
    new = {"repo": "o/r", "version": "v2", "source": "server-indexed", "weekly": True}
    assert script.merge_entries({"bundles": kept + replaced}, [new]) == {"bundles": [*kept, new]}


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


# --- Weekly indexing of popular repositories --------------------------------

COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def popular(script, monkeypatch):
    monkeypatch.setitem(sys.modules, "publish_bundle", script)
    spec = importlib.util.spec_from_file_location("popular_bundles", ROOT / "scripts" / "popular_bundles.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return module


def http_error(code):
    return urllib.error.HTTPError("https://api.github.com", code, "error", None, None)


def fake_github(monkeypatch, popular, tags, release=None, error=None):
    def github(path):
        if path.endswith("/releases/latest"):
            if error or not release:
                raise error or http_error(404)
            return {"tag_name": release}
        return {"stargazers_count": 7}

    monkeypatch.setattr(popular, "github", github)
    monkeypatch.setattr(popular, "list_tags", lambda repo: tags)


def test_weekly_list_leaves_out_repositories_that_are_too_large(popular):
    repos = popular.weekly_repos()
    assert "gin-gonic/gin" in repos and "react/react" not in repos
    assert popular.weekly_repos("Gin-Gonic/GIN") == ["gin-gonic/gin"]
    for repo in ("react/react", "someone/else", "gin"):
        with pytest.raises(popular.BundleError):
            popular.weekly_repos(repo)


def test_list_tags_uses_the_commit_behind_an_annotated_tag(popular, monkeypatch):
    output = "aaa\trefs/tags/v1\nbbb\trefs/tags/v1^{}\nccc\trefs/tags/v2\n"
    monkeypatch.setattr(popular.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=output))
    assert popular.list_tags("o/r") == {"v1": "bbb", "v2": "ccc"}


def test_newest_stable_compares_numbers_and_skips_prereleases(popular):
    assert popular.newest_stable(["6.0.9", "6.0.10", "6.1rc1", "stable/7.0.x", "v5.9"]) == "6.0.10"
    with pytest.raises(popular.BundleError):
        popular.newest_stable(["nightly", "6.1rc1"])


def test_plan_makes_a_bundle_name_that_can_be_published(popular, script, monkeypatch):
    fake_github(monkeypatch, popular, {"pkg@1.0/$(id)": COMMIT}, release="pkg@1.0/$(id)")
    item = popular.plan_repo("o/r", None)
    assert item == {"owner": "o", "repo": "r", "version": "pkg-1.0---id-", "commit": COMMIT, "stars": 7,
                    "bundle": "cgc__o__r__pkg-1.0---id-__0123456.cgc"}
    script.make_entry(REGISTRY, "o", "r", item["version"], "1.0M", item["bundle"])


def test_plan_skips_a_release_that_is_already_published(popular, monkeypatch):
    fake_github(monkeypatch, popular, {"1.0": "old", "1.1": COMMIT})
    assert popular.plan_repo("o/r", COMMIT) is None
    assert popular.plan_repo("o/r", COMMIT, force=True)["version"] == "1.1"
    assert popular.plan_repo("o/r", "old")["version"] == "1.1"


@pytest.mark.parametrize("failure", [
    {"tags": {}}, {"tags": {}, "release": "v1"}, {"tags": {"v1": COMMIT}, "error": http_error(500)},
    {"tags": {"v1": COMMIT}, "error": TimeoutError()},
], ids=["no version", "release without tag", "server error", "timeout"])
def test_plan_marks_a_repository_that_cannot_be_looked_up(popular, monkeypatch, failure):
    fake_github(monkeypatch, popular, **failure)
    assert popular.plan_repo("o/r", None) == {"owner": "o", "repo": "r", "commit": ""}


def test_plan_writes_the_job_matrix(popular, script, monkeypatch, tmp_path):
    published = {"repo": "O/Same", "commit": COMMIT, "weekly": True}
    upload = {"repo": "o/new", "commit": COMMIT, "source": "web-upload"}
    script.api = FakeHub(tmp_path, manifest(published, upload))
    fake_github(monkeypatch, popular, {"v1.0": COMMIT}, release="v1.0")
    monkeypatch.setattr(popular, "weekly_repos", lambda only: ["o/same", "o/new"])
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    popular.plan()
    output = dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
    assert output["count"] == "1"
    assert [item["repo"] for item in json.loads(output["items"])] == ["new"]
    assert script.api.commits == []


def files(count, suffix):
    return {f"src/{n}{suffix}" for n in range(count)}


def test_check_accepts_a_complete_bundle(popular):
    source = files(100, ".py") | {"setup.js", "config.js"}
    assert popular.find_problems(source, source, source, files(90, ".py"), 500) == []


@pytest.mark.parametrize("listed, parsed, definitions, problem", [
    (files(100, ".py") | files(30, ".svelte"), files(100, ".py") | files(30, ".svelte"), 3, "only 3 functions and classes"),
    (files(90, ".py"), files(90, ".py") | files(30, ".svelte"), 500, "lists only 90 of 130 code files"),
    # One language failed completely, which the repository's overall numbers hide
    (files(100, ".py") | files(30, ".svelte"), files(100, ".py"), 500, "only 0 of 30 .svelte files have any symbols"),
])
def test_check_reports_what_is_missing(popular, listed, parsed, definitions, problem):
    source = files(100, ".py") | files(30, ".svelte")
    (found,) = popular.find_problems(source, source, listed, parsed, definitions)
    assert problem in found


@pytest.mark.parametrize("name, text, expected", [
    ("a.rs", "// nothing\n", True),  # Other languages are always expected to define something
    ("a.ts", "export default async function* walk() {}\n", True),
    ("a.ts", "export const add = (a: number, b: number) => a + b;\n", True),
    ("a.mjs", "class A {}\n", True),
    ("a.js", "var f = function () {};\n", True),
    ("vitest.config.mts", "export default mergeConfig(\n  shared,\n  defineProject({ test: { name: 'x' } }),\n);\n", False),
    ("Icon.mjs", 'export default createSvgIcon(/*#__PURE__*/_jsx("path", {\n  d: "M22 11h"\n}), "Icon");\n', False),
    ("Data_TRAIN.ts", "#For each class one actor\n#class of motion\n@classLabel true 1 2\n@data\n-0.64,-0.63:1\n", False),
])
def test_check_expects_symbols_only_where_something_is_declared(popular, tmp_path, name, text, expected):
    (tmp_path / name).write_text(text)
    assert popular.should_have_symbols(tmp_path / name) is expected


def test_check_ignores_scripts_without_declarations_but_not_a_failed_language(popular, monkeypatch, tmp_path):
    monkeypatch.setattr(popular, "installed_version", lambda name: "1.2.3")
    bundle, checkout = make_repo(tmp_path, functions=12)
    with zipfile.ZipFile(bundle) as archive:
        nodes, stats = archive.read("nodes.jsonl").decode(), archive.read("stats.json")
    for n in range(30):
        (checkout / f"{n}.mts").write_text("export default defineConfig({});\n")
        nodes += "\n" + json.dumps({"_labels": ["File"], "path": f"./{n}.mts"})
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("nodes.jsonl", nodes)
        archive.writestr("stats.json", stats)
    popular.check(str(bundle), str(checkout))
    for n in range(30):
        (checkout / f"{n}.mts").write_text("export function f() {}\n")
    with pytest.raises(popular.BundleError, match="only 0 of 30 .mts files have any symbols"):
        popular.check(str(bundle), str(checkout))


def make_repo(tmp_path, functions):
    """Create a repository with one file, and a bundle of it with *functions* functions."""
    checkout, bundle = tmp_path / "checkout", tmp_path / "r.cgc"
    checkout.mkdir()
    (checkout / "a.py").write_text("x = 1\n")
    nodes = [{"_labels": ["Repository"], "path": "."}, {"_labels": ["File"], "path": "./a.py"}, {"_labels": ["Module"], "name": "os"},
             *({"_labels": ["Function"], "path": "./a.py"} for _ in range(functions))]
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("nodes.jsonl", "\n".join(map(json.dumps, nodes)))
        archive.writestr("stats.json", json.dumps({"files": 1, "nodes_by_type": {"File": 1, "Function": functions}}))
    return bundle, checkout


def test_check_writes_details_only_for_a_good_bundle(popular, monkeypatch, tmp_path):
    monkeypatch.setattr(popular, "installed_version", lambda name: "1.2.3")
    bundle, checkout = make_repo(tmp_path, functions=12)
    assert popular.read_bundle(bundle)[1:] == ({"a.py"}, {"a.py"})
    popular.check(str(bundle), str(checkout))
    details = Path(f"{bundle}.json")
    assert json.loads(details.read_text()) == {"files": 1, "functions": 12, "cgc_version": "1.2.3"}
    details.unlink()
    monkeypatch.setattr(popular, "MIN_DEFINITIONS", 13)
    with pytest.raises(popular.BundleError, match="looks incomplete"):
        popular.check(str(bundle), str(checkout))
    assert not details.exists()


def publish_weekly(popular, monkeypatch, tmp_path, items, built):
    for item in built:
        (tmp_path / item["bundle"]).write_bytes(b"bundle")
        (tmp_path / f"{item['bundle']}.json").write_text(json.dumps({"files": 3, "functions": 12, "cgc_version": "1.2.3"}))
    monkeypatch.setenv("ITEMS", json.dumps(items))
    popular.publish()


def test_weekly_publish_goes_on_without_the_repositories_that_failed(popular, script, monkeypatch, tmp_path):
    fake_github(monkeypatch, popular, {"v2": COMMIT}, release="v2")
    good, bad = popular.plan_repo("o/good", None), popular.plan_repo("o/bad", None)
    previous = [{"repo": f"o/{name}", "version": "v1", "weekly": True} for name in ("good", "bad")]
    script.api = FakeHub(tmp_path, manifest(OTHER, *previous))
    publish_weekly(popular, monkeypatch, tmp_path, [good, bad, {"owner": "o", "repo": "unknown", "commit": ""}], built=[good])
    # The one that failed keeps the bundle it had
    assert [(b["repo"], b["version"]) for b in script.api.bundles] == [("someone/else", "main"), ("o/bad", "v1"), ("o/good", "v2")]
    entry = script.api.bundles[-1]
    assert (entry["commit"], entry["stars"], entry["files"], entry["functions"], entry["size"]) == (COMMIT, 7, 3, 12, "0.1M")
    assert (entry["cgc_version"], entry["weekly"], entry["source"]) == ("1.2.3", True, "server-indexed")
    # ...and next week's plan skips the one that was published
    assert popular.plan_repo("o/good", entry["commit"]) is None


def test_weekly_publish_leaves_the_registry_alone_when_everything_failed(popular, script, monkeypatch, tmp_path):
    script.api = FakeHub(tmp_path, manifest(OTHER))
    publish_weekly(popular, monkeypatch, tmp_path, [{"owner": "o", "repo": "r", "commit": ""}], built=[])
    assert script.api.commits == []
