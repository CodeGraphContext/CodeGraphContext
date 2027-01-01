/** Return the most recently generated bundle of `repo` ("owner/name"), or undefined if there is none. */
export function findNewestBundle(manifest, repo) {
  const time = bundle => Date.parse(bundle.generated_at) || 0;
  return (manifest?.bundles ?? [])
    .filter(bundle => bundle.repo === repo)
    .reduce((newest, bundle) => (newest && time(newest) >= time(bundle) ? newest : bundle), undefined);
}
