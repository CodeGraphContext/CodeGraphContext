#!/usr/bin/env python3
"""Publish a generated .cgc bundle and its manifest entry to the Hugging Face registry.

Used by .github/workflows/generate-bundle-on-demand.yml. The manifest lists every
published bundle, so this script stops rather than write one it cannot prove is
based on the current version.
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


def load_manifest(api, registry, revision):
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


def publish(api, registry, entry, payload):
    """Commit the bundle and the updated manifest together, on top of the manifest that was read."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        head = api.dataset_info(registry).sha
        manifest = load_manifest(api, registry, head)
        manifest["bundles"] = [
            bundle for bundle in manifest["bundles"]
            if not (bundle.get("repo", "").lower() == entry["repo"].lower()
                    and bundle.get("version") == entry["version"])
        ] + [entry]
        try:
            api.create_commit(
                registry,
                repo_type="dataset",
                commit_message=f"Publish {entry['repo']} ({entry['version']})",
                operations=[
                    CommitOperationAdd(f"bundles/{entry['bundle_name']}", payload),
                    CommitOperationAdd(MANIFEST, json.dumps(manifest, indent=2).encode()),
                ],
                parent_commit=head,
            )
            return
        except HfHubHTTPError as error:
            # 412: something else (such as a website upload) committed since `head`
            if error.response.status_code != 412 or attempt == MAX_ATTEMPTS:
                raise
            print(f"The registry changed while publishing; retrying ({attempt}/{MAX_ATTEMPTS}).")
            time.sleep(attempt)


def main():
    token = os.environ.get("HF_TOKEN") or os.environ.get("HF_ADMIN_WRITE_TOKEN")
    if not token:
        raise PublishError("Hugging Face token is missing. Set HF_TOKEN or HF_ADMIN_WRITE_TOKEN in secrets.")

    registry = os.environ["HF_REGISTRY_REPO"]
    owner, repo = os.environ["TARGET_OWNER"], os.environ["TARGET_REPO"]
    version, size = os.environ["BUNDLE_VERSION"], os.environ["BUNDLE_SIZE"]
    bundle = os.environ["BUNDLE_NAME"]

    # These come from the job that handled third-party code, so check them again
    if (not re.fullmatch(r"[A-Za-z0-9._-]+", version)
            or not re.fullmatch(r"[0-9.]+[A-Za-z]?", size)
            or not re.fullmatch(re.escape(f"cgc__{owner}__{repo}__{version}__") + r"[0-9a-f]{4,40}\.cgc", bundle)):
        raise PublishError("The bundle details do not match the requested repository")
    path = Path(os.environ["BUNDLE_DIR"]) / bundle
    if path.is_symlink() or not path.is_file():
        raise PublishError(f"Bundle file not found: {path}")

    bundle_name = f"{bundle}.base64"
    entry = {
        "name": repo,
        "repo": f"{owner}/{repo}",
        "bundle_name": bundle_name,
        "version": version,
        "size": size,
        "download_url": f"https://huggingface.co/datasets/{registry}/resolve/main/bundles/{bundle_name}",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "server-indexed",
    }
    publish(HfApi(token=token), registry, entry, base64.b64encode(path.read_bytes()))
    print(f"Published {bundle_name} to {registry}.")


if __name__ == "__main__":
    try:
        main()
    except PublishError as error:
        print(f"::error::{error}")
        sys.exit(1)
