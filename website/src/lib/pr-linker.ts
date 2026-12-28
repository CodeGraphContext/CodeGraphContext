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
type ReceiverType = { type: string; file: string; imported?: Binding };
type Value = ReceiverType | { source: Call } | { fixture: string; file: string };
type Call = { via?: string; caller: Definition; name: string; line: number; receiver?: string; instance?: string; value?: Value };
type Binding = { isDefault?: boolean; path: string; name?: string; relative: boolean };
type CallEdge = {
  type: "CALLS"; source: number; target: number;
  line_number: number; confidence: "inferred" | "resolved"; chained?: boolean;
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
        if (item.type === "identifier") bindings.set(item.text, { ...importBinding(file, specifier, false, item.text), isDefault: true });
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

function isTest(node: SyntaxNode, name: string, lang: string, file: string, qualified: string) {
  if (lang === "python") {
    // A public factory like Service.test_client is not a collected test.
    return /^test(?:_|$)/.test(name) && (name === qualified || /^Test/.test(qualified) ||
      /(?:^|\/)(?:tests?\/|test_[^/]*\.py$|[^/]*_test\.py$)/i.test(file));
  }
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
const directory = (file: string) => file.slice(0, file.lastIndexOf("/") + 1);

// A single local class or struct name. Compound results, type unions and
// qualified Go types need more information than this index provides.
function simpleType(node: SyntaxNode | null, file: string): ReceiverType | undefined {
  const text = node?.text.trim().replace(/^\*|^["']|["']$/g, "");
  if (!text || !/^[A-Za-z_]\w*$/.test(text)) return;
  return { type: text, file };
}

function fixtureName(node: SyntaxNode, name: string) {
  if (node.parent?.type !== "decorated_definition") return;
  const mark = node.parent.namedChildren.find(d => d?.type === "decorator" &&
    /^@(?:pytest\.)?fixture(?:\s*\(|$)/.test(d.text));
  if (mark) return mark.text.match(/\bname\s*=\s*['"](\w+)['"]/)?.[1] ?? name;
}

export class PRLinker {
  private symbols = new Map<string, Definition[]>();
  private imports = new Map<string, Map<string, Binding>>();
  private calls: Call[] = [];
  private reexports = new Map<string, { path: string; name?: string; alias?: string }[]>();
  private exported = new Set<number>();
  private returns = new Map<number, Value>();
  private fixtures = new Map<string, Definition | null>();
  private packages = new Map<string, string>();
  private embedded = new Map<string, string[]>();

  private goPackage(root: SyntaxNode, file: string) {
    const pkg = root.namedChildren.find(n => n?.type === "package_clause")?.firstNamedChild?.text;
    if (!pkg) return;
    const key = directory(file) + pkg;
    this.packages.set(file, key);
    for (const declaration of root.namedChildren) {
      if (declaration?.type !== "type_declaration") continue;
      for (const spec of declaration.namedChildren) {
        const type = spec?.childForFieldName("type");
        if (type?.type !== "struct_type") continue;
        const names: string[] = [];
        for (const field of type.firstNamedChild?.namedChildren ?? []) {
          if (field?.type !== "field_declaration" || field.childForFieldName("name")) continue;
          const base = simpleType(field.childForFieldName("type"), file);
          if (base) names.push(base.type);
        }
        if (names.length) this.embedded.set(key + ":" + nameOf(spec), names);
      }
    }
  }

  // Go promotes the shallowest unambiguous embedded method. Keep lookups
  // inside the same directory and package, including for *_test packages.
  private goMethod(type: string, name: string, file: string, peers: Definition[]) {
    const pkg = this.packages.get(file);
    const visited = new Set<string>();
    let level = [type];
    while (level.length && visited.size + level.length <= 64) {
      const matches: Definition[] = [];
      const next: string[] = [];
      for (const candidate of level) {
        if (visited.has(candidate)) return; // cycle or ambiguous promotion
        visited.add(candidate);
        matches.push(...peers.filter(c => c.qualifiedName === candidate + "." + name));
        next.push(...this.embedded.get(pkg + ":" + candidate) ?? []);
      }
      if (matches.length) return unique(matches);
      level = next;
    }
  }

  // Resolve only the nearest visible pytest fixture. Do this after all
  // files are indexed since the test may have been parsed before conftest.
  private fixture(file: string, name: string) {
    if (this.fixtures.has(file + ":" + name)) return this.fixtures.get(file + ":" + name);
    for (let dir = directory(file); ; dir = directory(dir.slice(0, -1))) {
      const key = dir + "conftest.py:" + name;
      if (this.fixtures.has(key)) return this.fixtures.get(key);
      if (!dir) return;
    }
  }

  private receiverType(value: Value | undefined, depth = 0): ReceiverType | undefined {
    if (!value || depth > 8) return;
    if ("type" in value) return value;
    if ("fixture" in value) {
      const fn = this.fixture(value.file, value.fixture);
      return fn && this.receiverType(this.returns.get(fn.id), depth + 1);
    }
    const call = value.source;
    const fn = this.resolve(call, depth + 1)?.target;
    if (fn) return this.receiverType(this.returns.get(fn.id), depth + 1);
    if (call.caller.file.endsWith(".py") && /^[A-Z]/.test(call.name)) {
      const file = call.caller.file;
      const imported = this.imports.get(file)?.get(call.receiver ?? call.name);
      if (call.receiver && !imported) return;
      return { type: call.name, file, imported };
    }
  }

  // A default export may be an instance made by a local factory. Match only
  // methods attached directly to the returned local. For a chained call the
  // inner method must also return an invocation of that very same factory.
  private factories = new Map<string, Map<string, { fn: Definition; fluent: boolean }> | null>();
  private readFactory(root: SyntaxNode, file: string, functions: Map<number, Definition>,
    register: (node: SyntaxNode, name: string) => void) {
    const key = modulePath(file);
    const exports = root.namedChildren.filter(n => n?.type === "export_statement" &&
      n.children.some(c => c?.type === "default"));
    const item = unique(exports)?.lastNamedChild;
    if (!item || item.type !== "identifier") return;
    const declarations = root.namedChildren.flatMap(n => n?.type === "lexical_declaration" ? n.namedChildren : []);
    const local = (name: string) => unique(declarations.filter(n =>
      n?.childForFieldName("name")?.text === name))?.childForFieldName("value");
    const init = local(item.text);
    const factory = init?.childForFieldName("function");
    if (init?.type !== "call_expression" || factory?.type !== "identifier") return;
    const make = local(factory.text);
    const body = make?.childForFieldName("body");
    if (!make || !functions.has(make.id) || body?.type !== "statement_block") return;
    const statements = body.namedChildren;
    const last = statements.at(-1);
    if (last?.type !== "return_statement") return;
    const expr = last.firstNamedChild;
    const returned = expr?.type === "as_expression" ? expr.firstNamedChild : expr;
    if (returned?.type !== "identifier" || !statements.some(s => s?.type === "lexical_declaration" &&
      s.firstChild?.text === "const" && s.namedChildren.some(n => n?.childForFieldName("name")?.text === returned.text))) return;
    const methods = new Map<string, { fn: Definition; fluent: boolean }>();
    const seen = new Set<string>();
    for (const statement of statements) {
      const assign = statement?.firstNamedChild;
      if (statement?.type !== "expression_statement" || assign?.type !== "assignment_expression") continue;
      const left = assign.childForFieldName("left"), right = assign.childForFieldName("right");
      const property = left?.childForFieldName("property");
      if (left?.type !== "member_expression" || left.childForFieldName("object")?.text !== returned.text ||
          property?.type !== "property_identifier") continue;
      const name = property.text;
      if (seen.has(name)) { methods.delete(name); continue; }
      seen.add(name);
      if (!right || !["arrow_function","function_expression"].includes(right.type)) continue;
      register(right, returned.text + "." + name);
      const fn = functions.get(right.id);
      if (!fn) continue;
      const value = right.childForFieldName("body");
      const expression = value?.type === "statement_block" ? value.lastNamedChild : value;
      const result = expression?.type === "return_statement" ? expression.firstNamedChild : expression;
      const fluent = result?.type === "call_expression" && result.childForFieldName("function")?.text === factory.text;
      methods.set(name, {fn, fluent});
    }
    if (methods.size) this.factories.set(key, this.factories.has(key) ? null : methods);
  }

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
    if (lang === "go") this.goPackage(root, file);
    const functions = new Map<number, Definition>();
    const values = new Map<string, Value>();
    const fixtureResults = new Map<Definition, SyntaxNode>();
    const register = (node: SyntaxNode, name: string, test = false) => {
      if (this.nodes.length >= maxNodes) { this.truncated = true; return; }
      if (functions.has(node.id)) return;
      const span = node.parent?.type === "decorated_definition" || node.parent?.type === "variable_declarator"
        ? node.parent : node;
      const qualifiedName = qualify(node, name, functions);
      const fn: Definition = {
        id: this.nodes.length + 1, type: "Function", name, file,
        qualifiedName,
        line_number: span.startPosition.row + 1, end_line: span.endPosition.row + 1,
        isTest: test || isTest(node, name, lang, file, qualifiedName), sourceHash: sourceHash(span.text),
      };
      if (lang === "python" || lang === "go") {
        const result = simpleType(node.childForFieldName(lang === "go" ? "result" : "return_type"), file);
        if (result) this.returns.set(fn.id, result);
        const fixture = lang === "python" && name === qualifiedName && fixtureName(node, name);
        if (fixture) {
          const key = file + ":" + fixture;
          this.fixtures.set(key, this.fixtures.has(key) ? null : fn);
          if (!result) {
            const exits = node.childForFieldName("body")?.descendantsOfType(["yield", "return_statement"])
              .filter(n => n?.isNamed);
            const expr = exits?.length === 1 && exits[0]?.firstNamedChild;
            if (expr) fixtureResults.set(fn, expr);
          }
        }
        const receiver = node.childForFieldName("receiver")?.firstNamedChild;
        const params = node.childForFieldName("parameters")?.namedChildren ?? [];
        for (const p of [receiver, ...params]) {
          if (!p) continue;
          const param = p.childForFieldName("name") ??
            (p.type === "typed_parameter" ? p.firstNamedChild : p);
          if (param?.type !== "identifier") continue;
          const key = fn.id + ":" + param.text;
          const type = simpleType(p.childForFieldName("type"), file);
          if (type) values.set(key, type);
          else if (lang === "python" && (fn.isTest || fixture) && p.type === "identifier") {
            values.set(key, { fixture: param.text, file });
          }
        }
      }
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

    // Retain small, file-independent value descriptions. Assignments take
    // effect only after the RHS, and a reassignment discards stale evidence.
    const expressions = new Map<number, Value>();
    const writes = lang === "python" ? root.descendantsOfType("assignment")
      : lang === "go" ? root.descendantsOfType(["short_var_declaration", "assignment_statement", "var_spec"]) : [];
    const assignments = writes.map(node => ({ node, end: node.endIndex })).sort((a,b) => a.end - b.end);
    let cursor = 0;
    const applyAssignments = (before: number) => {
      while (cursor < assignments.length && assignments[cursor].end <= before) {
        const assignment = assignments[cursor++].node;
        const left = assignment.childForFieldName("left") ?? assignment.childForFieldName("name");
        const right = assignment.childForFieldName("right") ?? assignment.childForFieldName("value");
        const names = left?.type === "expression_list" ? left.namedChildren : [left];
        const rhs = right?.type === "expression_list" ? right.firstNamedChild : right;
        const fn = owner(assignment, functions);
        if (!fn) continue;
        for (const ident of names) {
          if (ident?.type !== "identifier") continue;
          const key = fn.id + ":" + ident.text;
          const value = simpleType(assignment.childForFieldName("type"), file)
            ?? (names.length === 1 && rhs ? expressions.get(rhs.id) : undefined);
          if (value) values.set(key, value);
          else values.delete(key);
        }
      }
    };
    if (js.test(file)) this.readFactory(root, file, functions, register);
    // Avoid import-based guesses for a parameter or locally redeclared name.
    const shadows = new Map<number, Set<string>>();
    if (js.test(file)) {
      for (const node of root.descendantsOfType(["formal_parameters","variable_declarator"])) {
        if (!node) continue;
        const fn = owner(node,functions);
        if (!fn) continue;
        const names = node.type === "formal_parameters" ? node.namedChildren : [node.childForFieldName("name")];
        for (const name of names) {
          const id = name?.childForFieldName("pattern") ?? name;
          if (id?.type !== "identifier" || !this.imports.get(file)?.has(id.text)) continue;
          if (!shadows.has(fn.id)) shadows.set(fn.id,new Set());
          shadows.get(fn.id)!.add(id.text);
        }
      }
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
      applyAssignments(call.startIndex);
      const assignment = call.parent;
      if (lang !== "python" && assignment && /^(assignment|variable_declarator)$/.test(assignment.type)) {
        const variable = assignment.childForFieldName("left") ?? assignment.childForFieldName("name");
        if (variable?.type === "identifier") {
          const key = caller.id + ":" + variable.text;
          if (/^[A-Z]/.test(name)) instances.set(key, name);
          else instances.delete(key);
        }
      }
      const receiverNode = parent.childForFieldName("object") ?? parent.childForFieldName("operand") ??
        parent.childForFieldName("expression") ?? parent.childForFieldName("receiver");
      if (js.test(file) && receiverNode?.type === "call_expression") {
        const method = receiverNode.childForFieldName("function");
        const root = method?.childForFieldName("object");
        const via = method?.childForFieldName("property");
        if (root?.type === "identifier" && via?.type === "property_identifier" && !shadows.get(caller.id)?.has(root.text)) {
          this.calls.push({caller, name, receiver:root.text, via:via.text, line:cap.node.startPosition.row + 1});
        }
        continue;
      }
      const receiver = receiverNode?.text;
      if (receiver && !/^[\w$]+$/.test(receiver)) continue;
      if (shadows.get(caller.id)?.has(receiver ?? name)) continue;
      const key = caller.id + ":" + receiver;
      const record = { caller, name, receiver, instance: instances.get(key), value: values.get(key),
        line: cap.node.startPosition.row + 1 };
      this.calls.push(record);
      if (lang === "python" || lang === "go") expressions.set(call.id, { source: record });
    }
    applyAssignments(Infinity);
    for (const [fn, expr] of fixtureResults) {
      const value = expr.type === "identifier" ? values.get(fn.id + ":" + expr.text) : expressions.get(expr.id);
      if (value) this.returns.set(fn.id, value);
    }
    this.files.push(file);
  }

  private resolve({ caller, name, receiver, instance, value, via }: Call, depth = 0): { target: Definition; inferred: boolean } | undefined {
    if (depth > 8) return;
    const file = caller.file;
    const bindings = this.imports.get(file)!;
    const binding = bindings.get(receiver ?? name);
    if (js.test(file) && receiver && binding?.relative && binding.isDefault) {
      const methods = this.factories.get(binding.path.replace(/\/index$/, ""));
      const method = methods?.get(name);
      if (method && (!via || methods?.get(via)?.fluent)) return {target:method.fn, inferred:true};
    }
    if (via) return;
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
    if (file.endsWith(".go")) {
      const pkg = this.packages.get(file);
      if (!pkg) return;
      const local = candidates.filter(c => this.packages.get(c.file) === pkg);
      if (!receiver) {
        const target = unique(local.filter(c => c.qualifiedName === name));
        return target && { target, inferred: target.file !== file };
      }
      const type = this.receiverType(value, depth);
      const target = type && this.goMethod(type.type, name, file, local);
      return target && { target, inferred: !value || !("type" in value) || type.type !== own };
    }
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
      const type = this.receiverType(value, depth);
      if (type) {
        const imported = type.imported ?? this.imports.get(type.file)?.get(type.type);
        const cls = imported?.name ?? type.type;
        const matches = peers.filter(c => c.qualifiedName === cls + "." + name);
        const target = unique(matches.filter(c => imported ? bindingMatches(imported, c.file) : c.file === type.file))
          ?? unique(matches.filter(c => !imported || ("/" + modulePath(c.file)).includes("/" + imported.path + "/")));
        return target && { target, inferred: true };
      }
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
        ...(call.via ? {chained:true} : {}),
      });
    }
    return { nodes: this.nodes, links, files: this.files, truncated: this.truncated };
  }
}
