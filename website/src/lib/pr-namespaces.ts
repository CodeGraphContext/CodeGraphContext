type Source = { path: string; content: string };
const cpp = /\.(?:h|hh|hpp|hxx|cc|cpp|cxx|ipp|tpp|inl)$/i;

// Parse the default, literal C++ namespace wrapper only. Preserve source line
// numbers and never invoke a preprocessor or evaluate repository code. Reject
// conflicting definitions and incomplete pairs instead of guessing a prefix.
export function expandNamespaces(files: Source[]): Source[] {
  const definitions = new Map<string, {file:string; value:string} | null>();
  const headers = new Map<string, Source[]>();
  for (const file of files) {
    if (!cpp.test(file.path)) continue;
    const leaf = file.path.split("/").pop()!;
    if (!headers.has(leaf)) headers.set(leaf, []);
    headers.get(leaf)!.push(file);
    for (const match of file.content.matchAll(/^[ \t]*#[ \t]*(define|undef)[ \t]+([A-Z_]\w*)\b([^\n]*)/gm)) {
      const [,op,name,body] = match;
      const value = body.split("//")[0].trim();
      definitions.set(name, op === "undef" || definitions.has(name) ? null : {file:file.path, value});
    }
  }
  const wrappers = new Map<string, {close:string; scope:string; token:string; file:string}>();
  for (const [name,def] of definitions) {
    if (!def || !/(?:^|_)BEGIN(?:_|$)/.test(name)) continue;
    const close = name.replace(/(^|_)BEGIN(?=_|$)/,"$1END");
    const end = definitions.get(close);
    const token = /^namespace\s+([a-zA-Z_]\w*)\s*\{$/.exec(def.value)?.[1];
    if (!token || end?.value !== "}" || end.file !== def.file) continue;
    const alias = definitions.get(token);
    if (definitions.has(token) && (!alias || alias.file !== def.file)) continue;
    const scope = alias?.value ?? token;
    if (/^[a-zA-Z_]\w*$/.test(scope)) wrappers.set(name,{close,scope,token,file:def.file});
  }
  if (!wrappers.size) return files;
  const closing = new Set([...wrappers.values()].map(pair => pair.close));

  // Restrict each expansion to macros in the file's local include graph.
  const includes = new Map<string, Source[]>();
  function visible(start: Source, path: string) {
    const seen = new Set<Source>([start]);
    for (const file of seen) {
      if (file.path === path) return true;
      if (!includes.has(file.path)) {
        const direct: Source[] = [];
        for (const match of file.content.matchAll(/^[ \t]*#[ \t]*include[ \t]*[<"]([^>"\n]+)[>"]/gm)) {
          const spec = match[1];
          const local = file.path.split("/").slice(0,-1);
          for (const part of spec.split("/")) {
            if (part === "..") local.pop();
            else if (part !== ".") local.push(part);
          }
          const choices = headers.get(local.at(-1)!) ?? [];
          const exact = choices.find(f => f.path === local.join("/"));
          const suffix = exact ? [exact] : choices.filter(f => f.path === spec || f.path.endsWith("/"+spec));
          if (suffix.length === 1) direct.push(suffix[0]);
        }
        includes.set(file.path,direct);
      }
      for (const next of includes.get(file.path)!) if (seen.size < 256) seen.add(next);
    }
    return false;
  }
  return files.map(file => {
    if (!cpp.test(file.path) || !file.content.includes("BEGIN")) return file;
    const names = new Map<string, string>();
    const stack: string[] = [];
    const marker = /^([ \t]*)([A-Z_]\w*)[ \t]*(?:\/\/[^\n]*)?$/gm;
    for (const [, ,name] of file.content.matchAll(marker)) {
      const pair = wrappers.get(name);
      if (pair && (names.has(name) || visible(file,pair.file))) {
        names.set(name,"namespace "+pair.scope+" {");
        names.set(pair.close,"}");
        stack.push(pair.close);
      } else if (closing.has(name) && stack.pop() !== name) return file;
    }
    if (!names.size || stack.length) return file;
    // A wrapper may also qualify names outside the namespace (templates,
    // formatter specializations). Only substitute identifiers before ::.
    const aliases = new Map<string,string>();
    for (const name of names.keys()) {
      const pair = wrappers.get(name);
      if (pair && pair.token !== pair.scope) aliases.set(pair.token,pair.scope);
    }
    const content = file.content.replace(marker,(line, indent, name) =>
      names.has(name) ? indent + names.get(name) : line)
      .replace(/\/\/[^\n]*|"(?:\\[^\n]|[^"\\\n])*"|\b[A-Z_]\w*(?=::)/g, name => aliases.get(name) ?? name);
    return {path:file.path, content};
  });
}
