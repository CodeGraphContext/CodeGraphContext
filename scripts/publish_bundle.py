#!/usr/bin/env python3
"""Publish .cgc bundles and their manifest entries to the Hugging Face registry.

Run directly, it publishes the one bundle described by environment variables, as
.github/workflows/generate-bundle-on-demand.yml does. To publish several at once,
import it and call publish() with all entries and files, as popular_bundles.py does.

The manifest lists every published bundle, so this script stops rather than write
one it cannot prove is based on the current version. Workflows must also run it
under the `hf-registry-manifest` concurrency group.
"""
import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from huggingface_hub import CommitOperationAdd, HfApi
from huggingface_hub.errors import HfHubHTTPError

MANIFEST = "manifest.json"
MAX_ATTEMPTS = 5


class PublishError(RuntimeError):
    """The registry or the bundle is not in a state that is safe to publish."""


def fetch_manifest(api, registry, revision):
    """Return the manifest at *revision*, or an empty one for a brand-new registry.

    Absence is decided from the file listing, not from a failed download: the
    client also reports network failures as "entry not found".
    """
    files = api.list_repo_files(registry, repo_type="dataset", revision=revision)
    if MANIFEST not in files:
        if any(name.startswith("bundles/") for name in files):
            raise PublishError(f"{registry} has bundles but no {MANIFEST}; refusing to start a new one")
        print(f"{registry} has no {MANIFEST} yet; creating the first one.")
        return {"bundles": []}

    path = api.hf_hub_download(registry, MANIFEST, repo_type="dataset", revision=revision)
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("bundles"), list):
        raise PublishError(f"{MANIFEST} in {registry} does not have the expected structure")
    return manifest


def merge_entries(manifest, entries):
    """Return a copy of *manifest* with *entries* added.

    An entry replaces an older one for the same repository and version. If
    *entries* itself has such a pair, the last one wins.

    An entry marked "weekly" also replaces the repository's previous weekly entry,
    whatever its version, so that new releases do not pile up. It never replaces a
    bundle that somebody uploaded.
    """
    def repo(entry):
        return entry.get("repo", "").lower()

    def key(entry):
        return repo(entry), entry.get("version")

    new = {key(entry): entry for entry in entries}
    weekly = {repo(entry) for entry in entries if entry.get("weekly")}

    def is_replaced(old):
        if repo(old) in weekly and (old.get("weekly") or old.get("source") == "web-upload"):
            return bool(old.get("weekly"))
        return key(old) in new

    return {**manifest, "bundles": [old for old in manifest["bundles"] if not is_replaced(old)] + list(new.values())}


def upload(api, registry, manifest, files, revision, message):
    """Commit *files* (path in the registry -> bytes or local path) and *manifest* together.

    *revision* is the commit the manifest was read from. The registry answers
    412 if that is no longer the latest one.
    """
    contents = {**files, MANIFEST: json.dumps(manifest, indent=2).encode()}
    api.create_commit(
        registry,
        repo_type="dataset",
        commit_message=message,
        operations=[CommitOperationAdd(name, content) for name, content in contents.items()],
        parent_commit=revision,
    )


def publish(api, registry, entries, files):
    """Fetch, merge and upload, starting over if the registry changed in between."""
    message = f"Publish {entries[0]['repo']} ({entries[0]['version']})" if len(entries) == 1 else f"Publish {len(entries)} bundles"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        revision = api.dataset_info(registry).sha
        manifest = merge_entries(fetch_manifest(api, registry, revision), entries)
        try:
            return upload(api, registry, manifest, files, revision, message)
        except HfHubHTTPError as error:
            # 412: something else (such as a website upload) committed since `revision`
            if error.response.status_code != 412 or attempt == MAX_ATTEMPTS:
                raise
            print(f"The registry changed while publishing; retrying ({attempt}/{MAX_ATTEMPTS}).")
            time.sleep(attempt)


def make_entry(registry, owner, repo, version, size, bundle):
    """Return the manifest entry for the file *bundle*, after checking that the details belong together.

    They come from a job that handled third-party code, so they are not trusted.
    """
    if (not re.fullmatch(r"[A-Za-z0-9._-]+", version)
            or not re.fullmatch(r"[0-9.]+[A-Za-z]?", size)
            or not re.fullmatch(re.escape(f"cgc__{owner}__{repo}__{version}__") + r"[0-9a-f]{4,40}\.cgc", bundle)):
        raise PublishError("The bundle details do not match the requested repository")

    bundle_name = f"{bundle}.base64"
    return {
        "name": repo,
        "repo": f"{owner}/{repo}",
        "bundle_name": bundle_name,
        "version": version,
        "size": size,
        "download_url": f"https://huggingface.co/datasets/{registry}/resolve/main/bundles/{bundle_name}",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "server-indexed",
    }


def main():
    token = os.environ.get("HF_TOKEN") or os.environ.get("HF_ADMIN_WRITE_TOKEN")
    if not token:
        raise PublishError("Hugging Face token is missing. Set HF_TOKEN or HF_ADMIN_WRITE_TOKEN in secrets.")

    registry, bundle = os.environ["HF_REGISTRY_REPO"], os.environ["BUNDLE_NAME"]
    entry = make_entry(
        registry, os.environ["TARGET_OWNER"], os.environ["TARGET_REPO"],
        os.environ["BUNDLE_VERSION"], os.environ["BUNDLE_SIZE"], bundle,
    )
    path = Path(os.environ["BUNDLE_DIR"]) / bundle
    if path.is_symlink() or not path.is_file():
        raise PublishError(f"Bundle file not found: {path}")

    files = {f"bundles/{entry['bundle_name']}": base64.b64encode(path.read_bytes())}
    publish(HfApi(token=token), registry, [entry], files)
    print(f"Published {entry['bundle_name']} to {registry}.")


if __name__ == "__main__":
    try:
        main()
    except PublishError as error:
        print(f"::error::{error}")
        sys.exit(1)
