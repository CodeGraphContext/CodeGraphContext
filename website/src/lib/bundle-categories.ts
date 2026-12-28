import popularRepos from '../data/popular-repos.json';

interface PopularRepo {
  repo: string;
  /** Names the repository had before a rename. Bundles published under them still count. */
  formerly?: string[];
  /** False for repositories that are too large for the weekly indexing job. */
  weekly?: boolean;
}

/**
 * Well-known repositories shown in the registry's Popular tab when a bundle exists for them.
 * The registry manifest records how a bundle was produced, not how popular its repository is.
 * .github/workflows/index-popular-repos.yml keeps their bundles up to date from the same list.
 */
export const POPULAR_REPOS: PopularRepo[] = popularRepos.repos;

const popular = new Set(
  POPULAR_REPOS.flatMap(({ repo, formerly = [] }) => [repo, ...formerly]).map(name => name.toLowerCase()),
);

export type BundleCategory = 'all' | 'popular' | 'server-indexed' | 'community';

export function matchesBundleCategory(
  bundle: { repo?: string; source?: string },
  category: BundleCategory,
): boolean {
  switch (category) {
    case 'popular': return popular.has(bundle.repo?.toLowerCase() ?? '');
    case 'server-indexed': return bundle.source === 'server-indexed';
    // Uploads arrive as "web-upload"; anything the server did not index is a contribution.
    case 'community': return bundle.source !== 'server-indexed';
    default: return true;
  }
}
