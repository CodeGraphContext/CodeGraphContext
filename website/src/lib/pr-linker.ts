import type { Node as SyntaxNode, Query } from "web-tree-sitter";

/** Function-level projection of CGC's browser index. Never keep syntax nodes
 * beyond addFile — the worker deletes the tree after indexing each file. */
interface Definition {
  id: number;
  name: string;
  qualifiedName: string;
  file: string;
  line_number: number;
  end_line: number;
  type: "Function";
  isTest?: boolean;
  sourceHash: number;
}
type Call = { caller: Definition; name: string; line: number; receiver?: string; instance?: string };
type Binding = { path: string; name?: string; relative: boolean };
type CallEdge = {
  type: "CALLS"; source: number; target: number;
  line_number: number; confidence: "inferred" | "resolved";
};

// Used only to spot changes when GitHub omits a patch.
function sourceHash(text: string) {
  let result = 0;
  for (let i = 0; i < text.length; i++) result = (Math.imul(31, result) + text.charCodeAt(i)) | 0;
  return result;
}
function modulePath(file: string) {
  return file.replace(/\.[^./]+$/, "").replace(/\/(?:__init__|index)$/, "");
}
function importBinding(file: string, specifier: string, python: boolean, name?: string): Binding {
  let path = specifier;
  if (python) {
    const dots = specifier.match(/^\.+/)?.[0].length || 0;
    path = (dots ? "./" + "../".repeat(dots - 1) : "") + specifier.slice(dots).split(".").join("/");
  } else {
    path = path.replace(/\.[cm]?[jt]sx?$/, "");
  }
  const relative = path.startsWith(".");
  if (relative) {
    const dir = file.split("/").slice(0, -1);
    for (const part of path.split("/")) {
      if (part === "..") dir.pop();
      else if (part && part !== ".") dir.push(part);
    }
    path = dir.join("/");
  }
  return { path, name, relative };
}
function readImports(root: SyntaxNode, file: string, language: string) {
  const bindings = new Map<string, Binding>();
  for (const node of root.namedChildren) {
    if (!node) continue;
    if (language === "python" && ["import_from_statement", "import_statement"].includes(node.type)) {
      const from = node.childForFieldName("module_name")?.text;
      for (const item of node.childrenForFieldName("name")) {
        if (!item) continue;
        const name = item.childForFieldName("name")?.text ?? item.text;
        const alias = item.childForFieldName("alias")?.text;
        const local = alias ?? name.split(".")[0];
        bindings.set(local, importBinding(file, from ?? (alias ? name : local), true, from ? name : undefined));
      }
    } else if (node.type === "import_statement") {
      const specifier = node.childForFieldName("source")?.text.slice(1, -1);
      if (!specifier) continue;
      const clause = node.namedChildren.find(c => c?.type === "import_clause");
      for (const item of clause?.namedChildren ?? []) {
        if (!item) continue;
        if (item.type === "identifier") bindings.set(item.text, importBinding(file, specifier, false, item.text));
        if (item.type === "namespace_import") bindings.set(item.lastNamedChild.text, importBinding(file, specifier, false));
        for (const entry of item.namedChildren) {
          const name = entry?.childForFieldName("name")?.text;
          if (name) bindings.set(entry.childForFieldName("alias")?.text ?? name, importBinding(file, specifier, false, name));
        }
      }
    } else if (["lexical_declaration", "variable_declaration"].includes(node.type)) {
      for (const item of node.namedChildren) {
        const value = item?.childForFieldName("value");
        const variable = item?.childForFieldName("name");
        if (value?.childForFieldName("function")?.text !== "require" || !variable) continue;
        const arg = value.childForFieldName("arguments")?.firstNamedChild;
        if (arg?.type !== "string") continue;
        const path = arg.text.slice(1, -1);
        if (variable.type === "identifier") bindings.set(variable.text, importBinding(file, path, false));
        else for (const entry of variable.namedChildren) {
          if (!entry) continue;
          const key = entry.childForFieldName("key")?.text ?? entry.text;
          bindings.set(entry.childForFieldName("value")?.text ?? key, importBinding(file, path, false, key));
        }
      }
    }
  }
  return bindings;
}

function nameOf(node: SyntaxNode) {
  return node.childForFieldName("name")?.text ?? node.childForFieldName("type")?.text;
}
function owner(node: SyntaxNode, functions: Map<number, Definition>) {
  for (let parent = node.parent; parent; parent = parent.parent) {
    const fn = functions.get(parent.id);
    if (fn) return fn;
  }
}
function qualify(node: SyntaxNode, name: string, functions: Map<number, Definition>) {
  const receiver = node.childForFieldName("receiver")?.firstNamedChild?.childForFieldName("type")?.text;
  if (receiver) return receiver.replace(/^\*/, "") + "." + name;
  for (let parent = node.parent; parent; parent = parent.parent) {
    const fn = functions.get(parent.id);
    if (fn) return fn.qualifiedName + "." + name;
    if (/^(class(_declaration|_definition|_specifier)?|impl_item|struct_declaration|interface_declaration)$/.test(parent.type)) {
      const prefix = nameOf(parent);
      if (prefix) return prefix + "." + name;
    }
  }
  return name;
}

function isTest(node: SyntaxNode, name: string, lang: string) {
  if (lang === "python") return /^test(?:_|$)/.test(name);
  if (lang === "go") return /^Test(?:[^a-z]|$)/.test(name);
  if (lang === "rust") {
    const attr = node.previousNamedSibling;
    return attr?.type === "attribute_item" && /#\[(?:\w+::)?test\b/.test(attr.text);
  }
  if (["java", "kotlin", "csharp"].includes(lang)) {
    return /(?:@|\[)(?:\w+\.)*(?:ParameterizedTest|Test|Fact|Theory|TestMethod)\b/.test(node.firstNamedChild?.text ?? "");
  }
  return false;
}
function bindingMatches(binding: Binding, file: string) {
  const path = modulePath(file);
  return path === binding.path || (!binding.relative && path.endsWith("/" + binding.path));
}
const js = /\.[cm]?[jt]sx?$/;
const languageGroup = (file: string) => js.test(file) ? "js" : file.split(".").pop();
const unique = <T>(items: T[]) => items.length === 1 ? items[0] : undefined;

export class PRLinker {
  private symbols = new Map<string, Definition[]>();
  private imports = new Map<string, Map<string, Binding>>();
  private calls: Call[] = [];
  private reexports = new Map<string, { path: string; name?: string; alias?: string }[]>();
  private exported = new Set<number>();

  private readExports(root: SyntaxNode, file: string) {
    const key = modulePath(file);
    const entries = this.reexports.get(key) ?? [];
    for (const node of root.namedChildren) {
      if (node?.type !== "export_statement") continue;
      const source = node.childForFieldName("source")?.text.slice(1, -1);
      if (!source?.startsWith(".") || /^export\s+type\b/.test(node.text)) continue;
      const path = importBinding(file, source, false).path;
      if (node.children.some(c => c?.type === "*")) entries.push({ path });
      const clause = node.namedChildren.find(c => c?.type === "export_clause");
      for (const entry of clause?.namedChildren ?? []) {
        const name = entry?.childForFieldName("name")?.text;
        if (name && !/^type\s/.test(entry.text)) entries.push({ path, name, alias: entry.childForFieldName("alias")?.text ?? name });
      }
    }
    if (entries.length) this.reexports.set(key, entries);
  }

  private followExports(path: string, name: string) {
    const todo = [{ path, name }];
    const seen = new Set<string>();
    const matches = new Set<Definition>();
    while (todo.length) {
      const item = todo.pop()!;
      const key = item.path.replace(/\/index$/, "");
      const id = key + ":" + item.name;
      if (seen.has(id)) continue;
      if (seen.size >= 64) return;
      seen.add(id);
      for (const fn of this.symbols.get(item.name) ?? []) {
        if (fn.qualifiedName === item.name && this.exported.has(fn.id) && modulePath(fn.file) === key) matches.add(fn);
      }
      const entries = this.reexports.get(key) ?? [];
      const explicit = entries.filter(e => e.alias === item.name);
      for (const e of explicit.length ? explicit : entries.filter(e => !e.alias && item.name !== "default")) {
        if (todo.length >= 64) return;
        todo.push({ path: e.path, name: e.name ?? item.name });
      }
    }
    return unique([...matches]);
  }
  readonly nodes: Definition[] = [];
  readonly files: string[] = [];
  truncated = false;

  addFile(file: string, root: SyntaxNode, lang: string, definitions: Query, calls: Query, maxNodes: number) {
    this.imports.set(file, readImports(root, file, lang));
    if (js.test(file)) this.readExports(root, file);
    const functions = new Map<number, Definition>();
    const register = (node: SyntaxNode, name: string, test = false) => {
      if (this.nodes.length >= maxNodes) { this.truncated = true; return; }
      if (functions.has(node.id)) return;
      const span = node.parent?.type === "decorated_definition" || node.parent?.type === "variable_declarator"
        ? node.parent : node;
      const fn: Definition = {
        id: this.nodes.length + 1, type: "Function", name, file,
        qualifiedName: qualify(node, name, functions),
        line_number: span.startPosition.row + 1, end_line: span.endPosition.row + 1,
        isTest: test || isTest(node, name, lang), sourceHash: sourceHash(span.text),
      };
      if (js.test(file) && (node.parent?.type === "export_statement" ||
          (span.type === "variable_declarator" && span.parent?.parent?.type === "export_statement"))) this.exported.add(fn.id);
      this.nodes.push(fn);
      functions.set(node.id, fn);
      const bucket = this.symbols.get(name) ?? [];
      bucket.push(fn);
      this.symbols.set(name, bucket);
    };
    // Pair the captures of each match, including arrow functions whose name
    // is a sibling of the expression rather than a descendant.
    for (const match of definitions.matches(root)) {
      const node = match.captures.find(c => c.name === "def.node")?.node;
      const name = match.captures.find(c => c.name === "def.name")?.node.text;
      if (name && node && /function|method|subroutine|constructor/.test(node.type)) register(node, name);
    }

    const instances = new Map<string, string>();
    for (const cap of calls.captures(root)) {
      if (cap.name !== "call.name") continue;
      const name = cap.node.text;
      const parent = cap.node.parent;
      if (!parent) continue;
      const call = /^(attribute|member_expression|selector_expression|field_expression|member_access_expression)$/.test(parent.type)
        ? parent.parent : parent;
      if (!call) continue;
      if (js.test(file) && /^(test|it)$/.test(name)) {
        const args = call.childForFieldName("arguments")?.namedChildren ?? [];
        const cb = args.find(a => a && /^(arrow_function|function_expression)$/.test(a.type));
        if (cb && args[0] && args[0].id !== cb.id) {
          const label = args[0].type === "string" ? args[0].text.slice(1, -1) : name + "(" + args[0].text + ")";
          register(cb, label.replace(/\s+/g, " ").slice(0, 140), true);
        }
      }
      const caller = owner(call, functions);
      if (!caller) continue;
      const assignment = call.parent;
      if (assignment && /^(assignment|variable_declarator)$/.test(assignment.type)) {
        const variable = assignment.childForFieldName("left") ?? assignment.childForFieldName("name");
        if (variable?.type === "identifier") {
          const key = caller.id + ":" + variable.text;
          if (/^[A-Z]/.test(name)) instances.set(key, name);
          else instances.delete(key);
        }
      }
      const receiverNode = parent.childForFieldName("object") ?? parent.childForFieldName("operand") ??
        parent.childForFieldName("expression") ?? parent.childForFieldName("receiver");
      const receiver = receiverNode?.text;
      if (receiver && !/^[\w$]+$/.test(receiver)) continue;
      this.calls.push({ caller, name, receiver, instance: instances.get(caller.id + ":" + receiver),
        line: cap.node.startPosition.row + 1 });
    }
    this.files.push(file);
  }

  private resolve({ caller, name, receiver, instance }: Call) {
    const file = caller.file;
    const bindings = this.imports.get(file)!;
    const binding = bindings.get(receiver ?? name);
    const targetName = receiver ? name : binding?.name ?? name;
    if (js.test(file) && binding?.relative && (!receiver || !binding.name) &&
        this.reexports.has(binding.path.replace(/\/index$/, ""))) {
      const target = this.followExports(binding.path, targetName);
      return target && { target, inferred: false };
    }
    const candidates = this.symbols.get(targetName);
    if (!candidates) return;
    const own = caller.qualifiedName.split(".").slice(0, -1).join(".");
    const sameFile = candidates.filter(c => c.file === file);
    if (receiver && /^(self|cls|this|\$this)$/.test(receiver)) {
      if (!own) return;
      const target = unique(sameFile.filter(c => c.qualifiedName === own + "." + name));
      return target && { target, inferred: false };
    }
    if (!receiver && !binding) {
      const nested = sameFile.filter(c => c.qualifiedName === caller.qualifiedName + "." + name);
      // Java/PHP/etc. allow invoking sibling methods without a receiver in
      // some contexts. Bare calls in a Python/JS method use lexical lookup.
      const siblings = js.test(file) || file.endsWith(".py") ? [] :
        sameFile.filter(c => c.qualifiedName === own + "." + name);
      const target = unique(nested) ?? unique(siblings) ?? unique(sameFile.filter(c => c.qualifiedName === name));
      if (target) return { target, inferred: false };
    }
    const peers = candidates.filter(c => languageGroup(c.file) === languageGroup(file));
    if (binding) {
      const target = unique(peers.filter(c => bindingMatches(binding, c.file) &&
        ((!receiver || !binding.name) && c.qualifiedName === targetName ||
         receiver && c.qualifiedName === binding.name + "." + targetName)));
      if (target) return { target, inferred: false };
      // Package re-exports (e.g. import pkg; pkg.run()) and from pkg import module.
      if (file.endsWith(".py")) {
        const prefix = binding.path + (receiver && binding.name ? "/" + binding.name : "");
        const exported = unique(peers.filter(c => c.qualifiedName === targetName &&
          (modulePath(c.file) === prefix || modulePath(c.file).startsWith(prefix + "/"))));
        if (exported) return { target: exported, inferred: true };
      }
      return;
    }
    if (receiver) {
      const cls = instance ?? receiver;
      const exact = peers.filter(c => c.qualifiedName === cls + "." + name);
      if (exact.length) {
        const target = unique(exact.filter(c => c.file === file)) ?? unique(exact);
        return target && { target, inferred: true };
      }
      if (instance || receiver.length < 4) return;
      // An untyped factory result (adapter = self.get_adapter(...)) may refer
      // to an explicitly imported class ending in that noun. Never choose a
      // first match when multiple candidate implementations are available.
      const target = unique(peers.filter(c => {
        const type = c.qualifiedName.split(".")[0];
        const imported = bindings.get(type);
        return type.toLowerCase().endsWith(receiver.toLowerCase()) &&
          c.qualifiedName === type + "." + name && imported && bindingMatches(imported, c.file);
      }));
      if (target) return { target, inferred: true };
      return;
    }
    if (js.test(file) || file.endsWith(".py")) return;
    const target = unique(peers.filter(c => c.qualifiedName === name && c.file.split("/").slice(0,-1).join("/") === file.split("/").slice(0,-1).join("/")));
    return target && { target, inferred: true };
  }

  finish(maxEdges: number) {
    const links: CallEdge[] = [];
    const seen = new Set<string>();
    for (const call of this.calls) {
      const match = this.resolve(call);
      if (!match) continue;
      const key = call.caller.id + ":" + match.target.id;
      if (seen.has(key)) continue;
      if (links.length >= maxEdges) { this.truncated = true; break; }
      seen.add(key);
      links.push({
        source: call.caller.id, target: match.target.id, type: "CALLS",
        confidence: match.inferred ? "inferred" : "resolved", line_number: call.line,
      });
    }
    return { nodes: this.nodes, links, files: this.files, truncated: this.truncated };
  }
}
