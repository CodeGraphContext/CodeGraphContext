/**
 * Which method or class a Java call reaches, from the types the code declares.
 *
 * The browser's counterpart of `tools/indexing/resolution/java_targets.py`; keep the two in
 * step. The receiver and the arguments of a call are typed from the facts of `java-scopes.ts`,
 * across files, and the method is chosen the way Java does it: looked up along the receiver's
 * supertypes, then among its overloads by the number and types of the arguments. A call
 * without a receiver belongs to the innermost enclosing class that has a method of that name.
 *
 * Nothing is guessed. A type that cannot be worked out is null. Such an argument fits any
 * parameter, but where it would decide between two overloads the call stays unresolved.
 */
import type { Binding, CallFacts, Expression, FunctionFacts, JavaScopes, TypeFacts, TypeParams } from "./java-scopes";

const OBJECT = "java.lang.Object";
const STRING = "java.lang.String";
const CLASS = "java.lang.Class";
const STREAM = "java.util.stream.Stream";
const OPTIONAL = "java.util.Optional";
/** Nested evaluations followed for one value; a chained call takes two. */
const MAX_DEPTH = 200;

const words = (text: string) => text.trim().split(/\s+/);

const WIDER = new Map<string, string[]>([
  ["byte", ["short", "int", "long", "float", "double"]], ["short", ["int", "long", "float", "double"]],
  ["char", ["int", "long", "float", "double"]], ["int", ["long", "float", "double"]],
  ["long", ["float", "double"]], ["float", ["double"]], ["double", []], ["boolean", []],
]);
const BOXES = new Map([
  ["byte", "java.lang.Byte"], ["short", "java.lang.Short"], ["char", "java.lang.Character"], ["int", "java.lang.Integer"],
  ["long", "java.lang.Long"], ["float", "java.lang.Float"], ["double", "java.lang.Double"], ["boolean", "java.lang.Boolean"],
]);
const UNBOXED = new Map([...BOXES].map(([primitive, box]) => [box, primitive]));
const VALUE_SUPERS = [OBJECT, "java.lang.Comparable", "java.io.Serializable"];
/** JDK types whose supertypes are all listed, so "is not a" can be told from "do not know". */
const JDK_SUPERS = new Map<string, Set<string>>([
  [OBJECT, new Set()], [STRING, new Set([...VALUE_SUPERS, "java.lang.CharSequence"])],
  ...words(`java.lang.Comparable java.lang.CharSequence java.lang.Cloneable java.lang.Iterable java.lang.Runnable
    java.lang.AutoCloseable java.io.Serializable`).map((name): [string, Set<string>] => [name, new Set()]),
  ...[...BOXES].map(([primitive, box]): [string, Set<string>] => [
    box, new Set(primitive === "char" || primitive === "boolean" ? VALUE_SUPERS : [...VALUE_SUPERS, "java.lang.Number"]),
  ]),
]);
/** JDK classes nothing can extend. */
const FINAL = new Set([STRING, CLASS, ...BOXES.values()]);
const JAVA_LANG = new Set(words(`
  Appendable ArithmeticException ArrayIndexOutOfBoundsException AssertionError AutoCloseable Boolean Byte
  CharSequence Character Class ClassCastException ClassLoader ClassNotFoundException CloneNotSupportedException
  Cloneable Comparable Double Enum Error Exception Float IllegalAccessException IllegalArgumentException
  IllegalStateException IndexOutOfBoundsException InstantiationException Integer InterruptedException Iterable
  LinkageError Long Math NoSuchFieldException NoSuchMethodException NullPointerException Number
  NumberFormatException Object Process Readable Record ReflectiveOperationException Runnable Runtime
  RuntimeException SecurityException Short StackTraceElement StrictMath String StringBuffer StringBuilder System
  Thread ThreadLocal Throwable UnsupportedOperationException Void`));
/** Methods every object has, by name and number of arguments, with the same return type everywhere. */
const OBJECT_RETURNS = new Map([["toString/0", STRING], ["hashCode/0", "int"], ["equals/1", "boolean"]]);
const returning = (type: string, names: string) => words(names).map((name): [string, string] => [name, type]);
const STRING_RETURNS = new Map([
  ...returning("int", "length indexOf lastIndexOf compareTo compareToIgnoreCase codePointAt"),
  ...returning("boolean", "isEmpty isBlank contains startsWith endsWith equalsIgnoreCase matches"),
  ...returning(STRING, `substring trim strip toLowerCase toUpperCase replace replaceAll replaceFirst concat intern
    repeat valueOf format join`),
  ...returning("char", "charAt"), ...returning("char[]", "toCharArray"), ...returning(`${STRING}[]`, "split"),
  ...returning("byte[]", "getBytes"),
]);
const CLASS_NAMES = new Set(words("getName getSimpleName getTypeName getCanonicalName"));
/** JDK generic types that hold values of their first type argument. */
const CONTAINERS = new Set([
  "java.lang.Iterable", STREAM,
  ...words(`Collection List Set Queue Deque SortedSet NavigableSet ArrayList LinkedList HashSet LinkedHashSet TreeSet
    ArrayDeque Iterator ListIterator Optional`).map(name => `java.util.${name}`),
]);
const MAPS = new Set(words(`Map HashMap LinkedHashMap TreeMap SortedMap NavigableMap concurrent.ConcurrentMap
  concurrent.ConcurrentHashMap`).map(name => `java.util.${name}`));
/** What the names of all types in java.util.function end with. */
const FUNCTIONAL = /(?:Function|Consumer|Predicate|Supplier|Operator)$/;
const GIVES_ELEMENT = new Set(words(`get next previous remove getFirst getLast removeFirst removeLast peek poll pop element
  first last orElse orElseThrow orElseGet`));
const GIVES_SAME = new Set(words("filter sorted distinct limit skip peek takeWhile dropWhile"));
const TAKES_ELEMENT = new Set(words(`forEach forEachOrdered filter map mapToInt mapToLong mapToDouble flatMap anyMatch
  allMatch noneMatch peek removeIf ifPresent takeWhile dropWhile`));
const COMPARES_ELEMENTS = new Set(words("sort sorted min max reduce"));

/** A type by qualified name; for a primitive, its keyword. Null stands for an unknown type. */
class JavaType {
  /** Equal types have equal keys. */
  readonly key: string;

  constructor(readonly name: string, readonly args: readonly Known[] = [], readonly dims = 0) {
    this.key = `${name}${args.length ? `<${args.map(a => a?.key ?? "?").join()}>` : ""}${"[]".repeat(dims)}`;
  }

  get isPrimitive() { return !this.dims && WIDER.has(this.name); }
  resized(by: number) { return new JavaType(this.name, this.args, this.dims + by); }
  /** The same type, whatever its type arguments. */
  is(other: JavaType) { return this.name === other.name && this.dims === other.dims; }
}

type Known = JavaType | null;
type Variables = ReadonlyMap<string, Known>;

const NULL = new JavaType("<null>");
/** A lambda or a method reference: fits any interface, says nothing about which. */
const FUNCTION = new JavaType("<function>");

/** How an argument fits a parameter. */
enum Fit { No, Exact, Boxed, Unknown }

interface SourceFile {
  id: number;
  /** The source root the package directories start in. */
  root: string;
  scopes: JavaScopes;
  imports: Map<string, string>;
  wildcards: string[];
  staticMembers: { type: string; member: string }[];
  bindings: Map<string, Binding[]>;
}

interface DeclaredType {
  file: SourceFile;
  facts: TypeFacts;
  methods: Map<string, FunctionFacts[]>;
  fields: Map<string, Binding>;
}

interface Method {
  owner: DeclaredType;
  facts: FunctionFacts;
  params: Known[];
  /** Type parameters of the owner, as the receiver fixes them. */
  variables: Variables;
  receiver: JavaType;
}

interface Outcome { method: Method | null; value: Known }

export interface CallTargets {
  /** The method or class the call names. */
  exact: FunctionFacts | TypeFacts | null;
  /** Implementations that may run instead of an interface's or an abstract method. */
  possible: FunctionFacts[];
}

const push = <K, V>(map: Map<K, V[]>, key: K, value: V) => {
  const list = map.get(key);
  if (list) list.push(value);
  else map.set(key, [value]);
};

const parsedTypes = new Map<string, { name: string; args: string[]; dims: number }>();

/** `Map<K, List<V>>[]` -> Map, [K, List<V>], 1 */
function parseType(source: string): { name: string; args: string[]; dims: number } {
  let parsed = parsedTypes.get(source);
  if (!parsed) parsedTypes.set(source, parsed = readType(source));
  return parsed;
}

function readType(source: string) {
  let text = source.replace(/@[\w.]+(?:\([^)]*\))?\s*/g, "").trim().replace(/^\?\s*extends\s+/, "");
  let dims = 0;
  while (text.endsWith("]") && text.includes("[")) {
    text = text.slice(0, text.lastIndexOf("[")).trimEnd();
    dims++;
  }
  const start = text.indexOf("<");
  if (start < 0) return { name: text.replace(/\s+/g, ""), args: [], dims };
  const args: string[] = [];
  let depth = 0, current = "", end = text.length;
  for (let i = start + 1; i < text.length; i++) {
    const char = text[i];
    if (char === ">" && !depth) { end = i; break; }
    if (char === "," && !depth) { args.push(current.trim()); current = ""; continue; }
    depth += Number(char === "<") - Number(char === ">");
    current += char;
  }
  if (current.trim()) args.push(current.trim());
  const rest = text.slice(end + 1).trim(); // `Outer<T>.Inner`
  if (rest.startsWith(".")) {
    const inner = parseType(text.slice(0, start).trim() + rest);
    return { name: inner.name, args: inner.args, dims };
  }
  return { name: text.slice(0, start).replace(/\s+/g, ""), args, dims };
}

export class JavaTargets {
  private files = new Map<string, SourceFile>();
  private types = new Map<string, DeclaredType[]>();
  private packages = new Set<string>();
  private declaredCache = new Map<string, DeclaredType | null>();
  private qualifiedCache = new Map<string, string | null>();
  private supertypesCache = new Map<string, JavaType[]>();
  private outcomes = new Map<SourceFile, Map<number, Outcome>>();
  private subtypes: Map<DeclaredType, DeclaredType[]> | null = null;

  addFile(path: string, scopes: JavaScopes) {
    const folder = path.replace(/\\/g, "/").split("/").slice(0, -1).join("/");
    const packageFolder = scopes.package.replace(/\./g, "/");
    const inPackage = packageFolder && `/${folder}`.endsWith(`/${packageFolder}`);
    const file: SourceFile = {
      id: this.files.size, root: inPackage ? folder.slice(0, -packageFolder.length) : folder, scopes,
      imports: new Map(), wildcards: [], staticMembers: [], bindings: new Map(),
    };
    for (const { name, isStatic } of scopes.imports) {
      const dot = name.lastIndexOf(".");
      const owner = name.slice(0, Math.max(dot, 0)), last = name.slice(dot + 1);
      if (isStatic) file.staticMembers.push({ type: owner, member: last });
      else if (last === "*") file.wildcards.push(owner);
      else file.imports.set(last, name);
    }
    const own = new Map<string | null, DeclaredType>();
    for (const facts of scopes.types) {
      const declared = { file, facts, methods: new Map(), fields: new Map() };
      own.set(facts.fqn, declared);
      push(this.types, facts.fqn, declared);
    }
    for (const facts of scopes.functions) {
      const owner = own.get(facts.owner);
      if (owner && !facts.isConstructor) push(owner.methods, facts.name, facts);
    }
    for (const binding of scopes.bindings) {
      own.get(binding.fieldOf)?.fields.set(binding.name, binding);
      push(file.bindings, binding.name, binding);
    }
    this.files.set(path, file);
    this.outcomes.set(file, new Map());
    this.packages.add(scopes.package);
  }

  /** What one call of the file at `path` reaches. */
  targets(path: string, key: number): CallTargets {
    const file = this.files.get(path);
    const facts = file?.scopes.calls.get(key);
    if (!file || !facts) return { exact: null, possible: [] };
    const { method, value } = this.call(file, key, 0);
    if (method) return { exact: method.facts, possible: this.implementations(method, file) };
    if (facts.expression.kind === "new" && value) {
      const declared = this.declared(value.name, file);
      // `new Reader() {…}` on an interface runs no constructor of it.
      if (declared && declared.facts.label !== "Interface") return { exact: declared.facts, possible: [] };
    }
    return { exact: null, possible: [] };
  }

  /** The declarations of this repository that a type directly extends or implements. */
  bases(path: string, facts: TypeFacts): TypeFacts[] {
    const file = this.files.get(path);
    if (!file) return [];
    return facts.bases.flatMap(base => {
      const type = this.type(base, file, facts.outer, new Map());
      const declared = type && this.declared(type.name, file);
      return declared ? [declared.facts] : [];
    });
  }

  // -- types ---------------------------------------------------------------------------

  /** The repository's declaration of a type, as `file` sees it. */
  private declared(name: string | null, file: SourceFile): DeclaredType | null {
    const all = name === null ? undefined : this.types.get(name);
    if (!all) return null;
    const key = `${file.id}|${name}`;
    let result = this.declaredCache.get(key);
    if (result === undefined) {
      let found = all;
      for (const closer of [(t: DeclaredType) => t.file === file, (t: DeclaredType) => t.file.root === file.root]) {
        // Another source root may hold a class of the same name, such as a test double.
        const near = found.filter(closer);
        if (near.length) found = near;
      }
      this.declaredCache.set(key, result = found.length === 1 ? found[0] : null);
    }
    return result;
  }

  /** The type `owner` and the types it is written in, innermost first. */
  private outward(owner: string | null, file: SourceFile): DeclaredType[] {
    const result: DeclaredType[] = [];
    for (let current = this.declared(owner, file); current; current = this.declared(current.facts.outer, file)) {
      result.push(current);
    }
    return result;
  }

  private qualify(name: string, file: SourceFile, owner: string | null): string | null {
    const key = `${file.id}|${owner}|${name}`;
    let result = this.qualifiedCache.get(key);
    if (result === undefined) {
      this.qualifiedCache.set(key, null); // a type that is looked up through itself
      this.qualifiedCache.set(key, result = this.findQualified(name, file, owner));
    }
    return result;
  }

  private findQualified(name: string, file: SourceFile, owner: string | null): string | null {
    const dot = name.indexOf(".");
    if (dot >= 0) {
      const head = name.slice(0, dot);
      if (/^\p{Ll}/u.test(head)) return name; // a package
      const outer = this.qualify(head, file, owner);
      return outer && outer + name.slice(dot);
    }
    for (const scope of this.outward(owner, file)) {
      if (scope.facts.name === name) return scope.facts.fqn;
      for (const base of this.supertypes(new JavaType(scope.facts.fqn), file)) {
        if (this.declared(`${base.name}.${name}`, file)) return `${base.name}.${name}`;
      }
    }
    const imported = file.imports.get(name);
    if (imported) return imported;
    for (const { type, member } of file.staticMembers) {
      if ((member === name || member === "*") && this.declared(`${type}.${name}`, file)) return `${type}.${name}`;
    }
    const local = file.scopes.package ? `${file.scopes.package}.${name}` : name;
    if (this.declared(local, file)) return local;
    const declared = file.wildcards.map(p => `${p}.${name}`).filter(c => this.declared(c, file));
    if (declared.length) return declared.length === 1 ? declared[0] : null;
    if (JAVA_LANG.has(name)) return `java.lang.${name}`;
    // The packages of this repository are known not to have it.
    const library = file.wildcards.filter(p => !this.packages.has(p)).map(p => `${p}.${name}`);
    const known = library.filter(c => CONTAINERS.has(c) || MAPS.has(c) || c === "java.util.Comparator" ||
      (c.startsWith("java.util.function.") && FUNCTIONAL.test(name)));
    const options = known.length ? known : library;
    return options.length === 1 ? options[0] : null;
  }

  private type(source: string, file: SourceFile, owner: string | null, variables: Variables): Known {
    const { name, args, dims } = parseType(source);
    if (!name || name.startsWith("?")) return null;
    if (variables.has(name)) return variables.get(name)?.resized(dims) ?? null;
    if (WIDER.has(name) || name === "void" || name === NULL.name) return new JavaType(name, [], dims);
    const qualified = this.qualify(name, file, owner);
    return qualified === null ? null
      : new JavaType(qualified, args.map(arg => this.type(arg, file, owner, variables)), dims);
  }

  /** Type parameters as the types their bounds allow for certain. */
  private bounds(params: TypeParams, file: SourceFile, owner: string | null, known: Variables): Variables {
    if (!params.size) return known;
    const result = new Map(known);
    for (const [name, bound] of params) {
      result.set(name, new JavaType(OBJECT)); // `T extends Comparable<T>`
      result.set(name, this.type(bound, file, owner, result));
    }
    return result;
  }

  private variables(declared: DeclaredType, args: readonly Known[]): Variables {
    const { typeParams, outer } = declared.facts;
    const result = new Map(this.bounds(typeParams, declared.file, outer, new Map()));
    if (args.length === typeParams.size) [...typeParams.keys()].forEach((name, i) => result.set(name, args[i]));
    return result;
  }

  /** A type and everything it extends or implements, nearest first, with type arguments. */
  private supertypes(of: JavaType, file: SourceFile): JavaType[] {
    const key = `${file.id}|${of.key}`;
    const cached = this.supertypesCache.get(key);
    if (cached) return cached;
    this.supertypesCache.set(key, [of]);
    const found = new Map<string, JavaType>();
    const queue = [of];
    for (let i = 0; i < queue.length; i++) {
      const current = queue[i];
      if (found.has(current.name)) continue;
      found.set(current.name, current);
      const declared = this.declared(current.name, file);
      if (!declared) continue;
      const variables = this.variables(declared, current.args);
      for (const base of declared.facts.bases) {
        const type = this.type(base, declared.file, declared.facts.outer, variables);
        if (type) queue.push(type);
      }
    }
    const result = [...found.values()];
    this.supertypesCache.set(key, result);
    return result;
  }

  private knowsSupertypes(of: JavaType, file: SourceFile): boolean {
    return this.supertypes(of, file).every(current => {
      const declared = this.declared(current.name, file);
      return declared
        ? declared.facts.bases.every(base => this.type(base, declared.file, declared.facts.outer, new Map()))
        : JDK_SUPERS.has(current.name);
    });
  }

  private fit(actual: Known, formal: Known, file: SourceFile): Fit {
    if (!actual || !formal) return Fit.Unknown;
    if (actual === FUNCTION) {
      const declared = this.declared(formal.name, file);
      const impossible = formal.dims || formal.isPrimitive || JDK_SUPERS.has(formal.name) ||
        (declared && declared.facts.label !== "Interface");
      return impossible ? Fit.No : Fit.Unknown;
    }
    if (actual.is(formal)) return Fit.Exact;
    if (actual.key === NULL.key) return formal.isPrimitive ? Fit.No : Fit.Exact;
    if (actual.isPrimitive) {
      if (formal.isPrimitive) return WIDER.get(actual.name)!.includes(formal.name) ? Fit.Exact : Fit.No;
      const boxed = this.fit(new JavaType(BOXES.get(actual.name)!), formal, file);
      return boxed === Fit.Exact ? Fit.Boxed : boxed;
    }
    if (formal.isPrimitive) {
      const unboxed = actual.dims ? undefined : UNBOXED.get(actual.name);
      return unboxed && (unboxed === formal.name || WIDER.get(unboxed)!.includes(formal.name)) ? Fit.Boxed : Fit.No;
    }
    if (formal.name === OBJECT && formal.dims <= actual.dims && !(formal.dims === actual.dims && WIDER.has(actual.name))) {
      return Fit.Exact;
    }
    if (FINAL.has(formal.name) && !formal.dims) return Fit.No;
    if (actual.dims || formal.dims) {
      if (actual.dims === formal.dims && !WIDER.has(actual.name) && !WIDER.has(formal.name)) {
        return this.fit(new JavaType(actual.name, actual.args), new JavaType(formal.name, formal.args), file);
      }
      const arrays = formal.name === "java.lang.Cloneable" || formal.name === "java.io.Serializable";
      return !formal.dims && arrays ? Fit.Exact : Fit.No;
    }
    if (this.supertypes(actual, file).some(t => t.name === formal.name || JDK_SUPERS.get(t.name)?.has(formal.name))) {
      return Fit.Exact;
    }
    // A library type does not extend one of ours.
    if (this.declared(formal.name, file) && !this.declared(actual.name, file)) return Fit.No;
    return this.knowsSupertypes(actual, file) ? Fit.No : Fit.Unknown;
  }

  // -- members -------------------------------------------------------------------------

  private methods(of: JavaType, name: string, file: SourceFile): Method[] {
    const found: Method[] = [];
    if (of.dims) return found; // an array has none of its elements' methods
    for (const current of this.supertypes(of, file)) {
      const owner = this.declared(current.name, file);
      for (const facts of owner?.methods.get(name) ?? []) {
        const variables = this.variables(owner!, current.args);
        const params = this.parameters(owner!, facts, variables);
        const overridden = found.some(m => m.params.length === params.length &&
          m.params.every((a, i) => a && params[i] && a.is(params[i]!)));
        if (!overridden) found.push({ owner: owner!, facts, params, variables, receiver: of });
      }
    }
    return found;
  }

  private parameters(owner: DeclaredType, facts: FunctionFacts, variables: Variables): Known[] {
    const scope = this.bounds(facts.typeParams, owner.file, owner.facts.fqn, variables);
    return facts.params.map(source => this.type(source, owner.file, owner.facts.fqn, scope));
  }

  /** The overload Java picks for `args`, or null when a missing type leaves it open. */
  private choose(methods: Method[], args: Known[], file: SourceFile): Method | null {
    const count = args.length;
    const options = methods.filter(m => m.params.length === count).map(method => ({ method, params: method.params }));
    const spread = methods.filter(m => m.facts.varargs && count >= m.params.length - 1).map(method => {
      const fixed = method.params.slice(0, -1);
      const last = method.params[method.params.length - 1]?.resized(-1) ?? null;
      return { method, params: [...fixed, ...Array<Known>(count - fixed.length).fill(last)] };
    });
    const all = new Set([...options, ...spread].map(o => o.method));
    if (all.size === 1) return [...all][0]; // the code compiles, so it is this one
    for (const group of [options, spread]) {
      let fits = group
        .map(option => ({ ...option, fit: option.params.map((p, i) => this.fit(args[i], p, file)) }))
        .filter(option => !option.fit.includes(Fit.No));
      if (!fits.length) continue;
      if (fits.length === 1) return fits[0].method;
      const deciding = args.map((_, i) => i)
        .filter(i => new Set(fits.map(({ params }) => params[i] && params[i]!.name + "[]".repeat(params[i]!.dims))).size > 1);
      // No overload is more specific than one that takes exactly the argument's type.
      const exact = fits.filter(({ params }) => deciding.every(i => args[i] && params[i] && args[i]!.is(params[i]!)));
      if (exact.length === 1) return exact[0].method;
      if (fits.some(({ fit }) => deciding.some(i => fit[i] === Fit.Unknown))) return null;
      if (fits.some(({ fit }) => !fit.includes(Fit.Boxed))) fits = fits.filter(({ fit }) => !fit.includes(Fit.Boxed));
      const best = fits.filter(({ params }) =>
        fits.every(other => params.every((p, i) => this.fit(p, other.params[i], file) === Fit.Exact)));
      return best.length === 1 ? best[0].method : null;
    }
    return null;
  }

  private returned({ facts, owner, variables }: Method, args: Known[]): Known {
    const inferred = new Map<string, Known>();
    const match = (formal: string, actual: Known) => {
      const { name, args: formalArgs, dims } = parseType(formal);
      if (!actual || actual.key === NULL.key || actual === FUNCTION || actual.dims < dims) return;
      if (facts.typeParams.has(name)) {
        const element = actual.resized(-dims);
        if (!inferred.has(name)) inferred.set(name, element.isPrimitive ? new JavaType(BOXES.get(element.name)!) : element);
      } else if (formalArgs.length === actual.args.length) {
        formalArgs.forEach((arg, i) => match(arg, actual.args[i]));
      }
    };
    facts.params.slice(0, args.length).forEach((formal, i) => match(formal, args[i]));
    const scope = this.bounds(facts.typeParams, owner.file, owner.facts.fqn, variables);
    return this.type(facts.returns, owner.file, owner.facts.fqn, new Map([...scope, ...inferred]));
  }

  private field(of: Known, name: string, file: SourceFile): Known {
    if (!of) return null;
    if (of.dims) return name === "length" ? new JavaType("int") : null;
    for (const current of this.supertypes(of, file)) {
      const declared = this.declared(current.name, file);
      const binding = declared?.fields.get(name);
      if (binding) {
        return this.type(binding.type, declared!.file, declared!.facts.fqn, this.variables(declared!, current.args));
      }
    }
    return null;
  }

  private element(of: Known, file: SourceFile): Known {
    if (!of) return null;
    if (of.dims) return of.resized(-1);
    return this.supertypes(of, file).find(t => CONTAINERS.has(t.name))?.args[0] ?? null;
  }

  // -- expressions ---------------------------------------------------------------------

  /** The method a call reaches (null for `new`) and the type of its value. */
  private call(file: SourceFile, key: number, depth: number): Outcome {
    const cache = this.outcomes.get(file)!;
    let outcome = cache.get(key);
    if (!outcome) {
      outcome = { method: null, value: null };
      const facts = file.scopes.calls.get(key);
      if (!facts || depth > MAX_DEPTH) return outcome;
      cache.set(key, outcome); // a value that depends on itself
      cache.set(key, outcome = this.evaluateCall(file, facts, depth));
    }
    return outcome;
  }

  private evaluateCall(file: SourceFile, facts: CallFacts, depth: number): Outcome {
    const expression = facts.expression;
    if (expression.kind === "new") {
      const outer = this.value(file, facts, expression.outer, depth + 1);
      for (const holder of outer ? this.supertypes(outer, file) : []) {
        const inner = `${holder.name}.${parseType(expression.type).name}`;
        if (this.declared(inner, file)) return { method: null, value: new JavaType(inner) };
      }
      return { method: null, value: this.written(expression.type, file, facts) };
    }
    if (expression.kind !== "invoke") return { method: null, value: null };
    const { name } = expression;
    const args = expression.args.map(argument => this.value(file, facts, argument, depth + 1));
    let receiver: Known = null;
    let methods: Method[] = [];
    if (expression.receiver) {
      receiver = this.value(file, facts, expression.receiver, depth + 1);
      if (receiver) methods = this.methods(receiver, name, file);
    } else {
      for (const scope of this.outward(facts.owner, file)) {
        methods = this.methods(new JavaType(scope.facts.fqn), name, file);
        if (methods.length) break;
      }
      if (!methods.length) {
        methods = file.staticMembers.filter(({ member }) => member === name || member === "*")
          .flatMap(({ type }) => this.methods(new JavaType(type), name, file));
      }
    }
    const method = this.choose(methods, args, file);
    return { method, value: method ? this.returned(method, args) : this.libraryResult(receiver, name, args.length, file) };
  }

  /** What a JDK method returns, for the few that calls are commonly chained on. */
  private libraryResult(receiver: Known, name: string, count: number, file: SourceFile): Known {
    const text = OBJECT_RETURNS.get(`${name}/${count}`) ??
      (receiver?.name === STRING ? STRING_RETURNS.get(name) : undefined) ??
      (receiver?.name === CLASS && CLASS_NAMES.has(name) ? STRING : undefined);
    if (text) {
      const { name: base, dims } = parseType(text);
      return new JavaType(base, [], dims);
    }
    if (!receiver) return null;
    if (UNBOXED.has(receiver.name)) {
      if (name === "valueOf") return receiver;
      if (name.endsWith("Value") && WIDER.has(name.slice(0, -5))) return new JavaType(name.slice(0, -5));
    }
    if (name === "getClass" && !count) return new JavaType(CLASS, [receiver]);
    if (MAPS.has(receiver.name) && receiver.args.length === 2) {
      const [key, value] = receiver.args;
      switch (name) {
        case "get": case "getOrDefault": case "remove": case "put": case "computeIfAbsent": return value;
        case "values": return new JavaType("java.util.Collection", [value]);
        case "keySet": return new JavaType("java.util.Set", [key]);
        case "entrySet": return new JavaType("java.util.Set", [new JavaType("java.util.Map.Entry", [key, value])]);
        default: return null;
      }
    }
    if (receiver.name === "java.util.Map.Entry" && receiver.args.length === 2) {
      return name === "getKey" ? receiver.args[0] : name === "getValue" ? receiver.args[1] : null;
    }
    const element = this.element(receiver, file);
    if (!element) return null;
    if (name === "stream" || name === "parallelStream") return new JavaType(STREAM, [element]);
    if (name === "iterator" || name === "listIterator") return new JavaType("java.util.Iterator", [element]);
    if (receiver.name === STREAM) {
      if (GIVES_SAME.has(name)) return receiver;
      if (["findFirst", "findAny", "min", "max"].includes(name)) return new JavaType(OPTIONAL, [element]);
      return name === "toList" ? new JavaType("java.util.List", [element]) : null;
    }
    if (receiver.name === OPTIONAL && name === "filter") return receiver;
    return GIVES_ELEMENT.has(name) && CONTAINERS.has(receiver.name) ? element : null;
  }

  /** A type as it is written where the call `facts` describes is. */
  private written(source: string, file: SourceFile, facts: CallFacts): Known {
    return this.type(source, file, facts.owner, this.bounds(facts.typeParams, file, facts.owner, new Map()));
  }

  /** The type of an expression written where the call `facts` describes is. */
  private value(file: SourceFile, facts: CallFacts, expression: Expression | null, depth: number): Known {
    if (!expression || depth > MAX_DEPTH) return null;
    const value = (inner: Expression) => this.value(file, facts, inner, depth + 1);
    switch (expression.kind) {
      case "typed": return this.written(expression.type, file, facts);
      case "call": return this.call(file, expression.key, depth + 1).value;
      case "name": return this.named(file, facts, expression.name, depth);
      case "function": return FUNCTION;
      case "class_literal": return new JavaType(CLASS, [this.written(expression.type, file, facts)]);
      case "field":
        if (expression.name === "this") return value(expression.of);
        return this.field(value(expression.of), expression.name, file) ?? this.namedType(file, facts, expression);
      case "element": return this.element(value(expression.of), file);
      case "lambda_parameter": {
        const { method, count } = expression;
        if (!(TAKES_ELEMENT.has(method) && count === 1) && !COMPARES_ELEMENTS.has(method)) return null;
        const holder = value(expression.of);
        return holder && CONTAINERS.has(holder.name) ? this.element(holder, file) : null;
      }
      case "functional_parameter": { // `Function<Option, String> f = o -> …`
        const holder = this.written(expression.type, file, facts);
        if (!holder?.args.length) return null;
        if (!holder.name.startsWith("java.util.function.") && holder.name !== "java.util.Comparator") return null;
        return holder.args[Math.min(expression.index, holder.args.length - 1)];
      }
      case "either": return this.common(expression.options.map(value), file);
      case "arithmetic": return arithmetic(expression.operator, expression.operands.map(value));
      default: return null;
    }
  }

  /** `a.b.Type` or `Outer.Inner`, where it stands for a type. */
  private namedType(file: SourceFile, facts: CallFacts, expression: Expression): Known {
    const names: string[] = [];
    let current = expression;
    for (; current.kind === "field"; current = current.of) names.unshift(current.name);
    if (current.kind !== "name") return null;
    const qualified = this.qualify([current.name, ...names].join("."), file, facts.owner);
    return qualified && this.declared(qualified, file) ? new JavaType(qualified) : null;
  }

  private named(file: SourceFile, facts: CallFacts, name: string, depth: number): Known {
    if (name === "this" || name === "super") {
      const owner = this.declared(facts.owner, file);
      const self = owner && new JavaType(owner.facts.fqn);
      return self && name === "super" ? this.supertypes(self, file)[1] ?? null : self;
    }
    let binding: Binding | null = null; // the innermost one that is visible
    for (const b of file.bindings.get(name) ?? []) {
      if (b.start > facts.offset || facts.offset > b.end) continue;
      const wider = binding ? (b.end - b.start) - (binding.end - binding.start) : -1;
      if (wider < 0 || (!wider && b.start > binding!.start)) binding = b;
    }
    if (binding) {
      return binding.type
        ? this.written(binding.type, file, facts)
        : this.value(file, { ...facts, offset: binding.start - 1 }, binding.value, depth + 1);
    }
    for (const scope of this.outward(facts.owner, file)) {
      const found = this.field(new JavaType(scope.facts.fqn), name, file);
      if (found) return found;
    }
    for (const { type, member } of file.staticMembers) {
      const found = member === name || member === "*" ? this.field(new JavaType(type), name, file) : null;
      if (found) return found;
    }
    const qualified = /^\p{Lu}/u.test(name) ? this.qualify(name, file, facts.owner) : null;
    return qualified ? new JavaType(qualified) : null;
  }

  /** The type of `c ? a : b`: the wider of the two. */
  private common([first, second]: Known[], file: SourceFile): Known {
    if (!first || !second) return null;
    if (first.key === second.key || second.key === NULL.key) return first;
    if (first.key === NULL.key || this.fit(first, second, file) === Fit.Exact) return second;
    return this.fit(second, first, file) === Fit.Exact ? first : null;
  }

  // -- implementations -----------------------------------------------------------------

  private implementations({ owner, facts, receiver }: Method, file: SourceFile): FunctionFacts[] {
    if (owner.facts.label !== "Interface" && !facts.isAbstract) return [];
    const result: FunctionFacts[] = [];
    for (const declared of this.subtypesOf(this.declared(receiver.name, file) ?? owner)) {
      const base = this.supertypes(new JavaType(declared.facts.fqn), declared.file).find(t => t.name === owner.facts.fqn);
      if (!base) continue;
      const wanted = this.parameters(owner, facts, this.variables(owner, base.args));
      for (const candidate of declared.methods.get(facts.name) ?? []) {
        const actual = this.parameters(declared, candidate, this.variables(declared, []));
        if (!candidate.isAbstract && actual.length === wanted.length &&
          actual.every((a, i) => !a || !wanted[i] || a.is(wanted[i]!))) result.push(candidate);
      }
    }
    return result;
  }

  private subtypesOf(type: DeclaredType): DeclaredType[] {
    if (!this.subtypes) {
      this.subtypes = new Map();
      for (const declared of [...this.types.values()].flat()) {
        for (const base of this.supertypes(new JavaType(declared.facts.fqn), declared.file).slice(1)) {
          const parent = this.declared(base.name, declared.file);
          if (parent) push(this.subtypes, parent, declared);
        }
      }
    }
    return this.subtypes.get(type) ?? [];
  }
}

function arithmetic(operator: string, operands: Known[]): Known {
  if (operator === "+" && operands.some(t => t?.key === STRING)) return new JavaType(STRING);
  const sides = operator === "<<" || operator === ">>" || operator === ">>>" ? operands.slice(0, 1) : operands;
  const names = sides.map(t => (t && !t.dims ? UNBOXED.get(t.name) ?? t.name : ""));
  if (!names.every(name => WIDER.has(name))) return null;
  if (names.includes("boolean")) return new JavaType("boolean");
  return new JavaType(["double", "float", "long"].find(wide => names.includes(wide)) ?? "int");
}
