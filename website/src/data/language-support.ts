/**
 * Language coverage of each indexing engine. tests/language-support.test.mjs checks this
 * table against the Python registry, the SCIP configuration and the browser's file filters.
 */
export interface LanguageSupport {
  /** Parser key in GraphBuilder.parsers. */
  key: string;
  label: string;
  /** "default" languages are in SCIP_LANGUAGES; "opt-in" ones must be added to it. */
  scip?: 'default' | 'opt-in';
  /** "classes" languages have no function or call extraction in the browser. */
  browser?: 'full' | 'classes';
}

export const LANGUAGES: LanguageSupport[] = [
  { key: 'python', label: 'Python', scip: 'default', browser: 'full' },
  { key: 'javascript', label: 'JavaScript', scip: 'default', browser: 'full' },
  { key: 'typescript', label: 'TypeScript', scip: 'default', browser: 'full' },
  { key: 'tsx', label: 'TSX', scip: 'default', browser: 'full' },
  { key: 'c', label: 'C', scip: 'default', browser: 'full' },
  { key: 'cpp', label: 'C++', scip: 'default', browser: 'full' },
  { key: 'c_sharp', label: 'C#', scip: 'default', browser: 'full' },
  { key: 'go', label: 'Go', scip: 'default', browser: 'full' },
  { key: 'rust', label: 'Rust', scip: 'default', browser: 'full' },
  { key: 'dart', label: 'Dart', scip: 'default', browser: 'classes' },
  { key: 'java', label: 'Java', scip: 'default', browser: 'full' },
  { key: 'php', label: 'PHP', scip: 'opt-in', browser: 'full' },
  { key: 'ruby', label: 'Ruby', browser: 'full' },
  { key: 'swift', label: 'Swift', browser: 'full' },
  { key: 'kotlin', label: 'Kotlin', browser: 'full' },
  { key: 'scala', label: 'Scala' },
  { key: 'solidity', label: 'Solidity' },
  { key: 'hcl', label: 'HCL / Terraform' },
  { key: 'svelte', label: 'Svelte' },
  { key: 'vue', label: 'Vue' },
  { key: 'html', label: 'HTML' },
  { key: 'css', label: 'CSS' },
  { key: 'elixir', label: 'Elixir' },
  { key: 'haskell', label: 'Haskell' },
  { key: 'lua', label: 'Lua' },
  { key: 'perl', label: 'Perl' },
  { key: 'elisp', label: 'Emacs Lisp' },
];
