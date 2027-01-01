/**
 * What a Java file declares, and where, for resolving its calls by type.
 *
 * The browser's counterpart of `tools/languages/java_scopes.py`. It records plain facts and
 * resolves nothing; `java-targets.ts` evaluates them once every file is parsed.
 */
import type { Node } from "web-tree-sitter";

/** An expression. A nested call only refers to its own entry in `JavaScopes.calls`. */
export type Expression =
  | { kind: "unknown" | "function" }
  | { kind: "call"; key: number }
  | { kind: "new"; type: string; outer: Expression | null }
  | { kind: "invoke"; name: string; args: Expression[]; receiver: Expression | null }
  | { kind: "name"; name: string }
  | { kind: "field"; of: Expression; name: string }
  | { kind: "element"; of: Expression }
  | { kind: "typed" | "class_literal"; type: string }
  | { kind: "either"; options: Expression[] }
  | { kind: "arithmetic"; operator: string; operands: Expression[] }
  | { kind: "lambda_parameter"; of: Expression; method: string; count: number }
  | { kind: "functional_parameter"; type: string; index: number };

/** Type parameters and their bounds: `<T extends Base, U>` -> T: Base, U: java.lang.Object */
export type TypeParams = Map<string, string>;

export interface TypeFacts {
  fqn: string;
  outer: string | null;
  bases: string[];
  /** Null for an anonymous class. */
  name: string | null;
  line: number;
  label: "Class" | "Interface" | "Enum" | "Record" | "Annotation";
  typeParams: TypeParams;
  /** The graph node of this declaration, set by the worker. */
  nodeId?: number;
}

export interface FunctionFacts {
  owner: string | null;
  name: string;
  line: number;
  isConstructor: boolean;
  isAbstract: boolean;
  params: string[];
  varargs: boolean;
  typeParams: TypeParams;
  returns: string;
  nodeId?: number;
}

/** A variable, and the span it is visible in. */
export interface Binding {
  name: string;
  type: string;
  value: Expression | null;
  start: number;
  end: number;
  fieldOf: string | null;
}

export interface CallFacts {
  expression: Expression;
  offset: number;
  line: number;
  owner: string | null;
  typeParams: TypeParams;
  /** The method or constructor the call is written in, if any. */
  caller: FunctionFacts | null;
}

export interface JavaScopes {
  package: string;
  imports: { name: string; isStatic: boolean }[];
  types: TypeFacts[];
  functions: FunctionFacts[];
  bindings: Binding[];
  calls: Map<number, CallFacts>;
}

const TYPES: Record<string, TypeFacts["label"]> = {
  class_declaration: "Class",
  interface_declaration: "Interface",
  enum_declaration: "Enum",
  record_declaration: "Record",
  annotation_type_declaration: "Annotation",
};
const FUNCTIONS = new Set(["method_declaration", "constructor_declaration", "compact_constructor_declaration"]);
const CALLS = new Set(["method_invocation", "object_creation_expression"]);
const BLOCKS = new Set([
  "block", "constructor_body", "switch_block_statement_group", "switch_rule", "for_statement", "lambda_expression",
  "try_with_resources_statement", "enhanced_for_statement", "catch_clause",
]);
const TYPE_NODES = new Set([
  "type_identifier", "scoped_type_identifier", "generic_type", "array_type", "integral_type",
  "floating_point_type", "boolean_type", "void_type", "annotated_type",
]);
const COMPARISONS = new Set(["==", "!=", "<", ">", "<=", ">=", "&&", "||"]);
const UNKNOWN: Expression = { kind: "unknown" };
const MAX_EXPRESSION_DEPTH = 40;

interface Span { start: number; end: number }

/** What surrounds a node. */
interface Context {
  /** Qualified name and span of the innermost type. */
  type: (Span & { fqn: string }) | null;
  block: Span | null;
  /** Where a parameter is visible; `record` is set for the components of a record. */
  parameters: (Span & { record: string | null }) | null;
  caller: FunctionFacts | null;
  typeParams: TypeParams;
}

const text = (node: Node | null | undefined): string => node?.text ?? "";
const field = (node: Node, name: string): Node | null => node.childForFieldName(name);
const named = (node: Node | null | undefined): Node[] => (node?.namedChildren ?? []).filter((n): n is Node => !!n);
const span = (node: Node): Span => ({ start: node.startIndex, end: node.endIndex });

/** `a.b().c()` starts where `a.b()` does, so the position of its own name identifies a call. */
const callKey = (node: Node): number => (field(node, "name") ?? field(node, "type") ?? node).startIndex;

export function collectJavaScopes(root: Node): JavaScopes {
  const scopes: JavaScopes = { package: "", imports: [], types: [], functions: [], bindings: [], calls: new Map() };
  const stack: { node: Node; parent: Node | null; context: Context }[] = [{
    node: root, parent: null,
    context: { type: null, block: null, parameters: null, caller: null, typeParams: new Map() },
  }];
  while (stack.length) {
    const { node, parent, context } = stack.pop()!;
    const kind = node.type;
    let inner = context;
    if (kind === "package_declaration") {
      scopes.package = text(named(node).find(n => n.type === "scoped_identifier" || n.type === "identifier"));
      continue;
    }
    if (kind === "import_declaration") {
      const name = text(named(node).find(n => n.type === "scoped_identifier" || n.type === "identifier"));
      const wildcard = named(node).some(n => n.type === "asterisk");
      scopes.imports.push({
        name: wildcard ? `${name}.*` : name, isStatic: node.children.some(n => n?.type === "static"),
      });
      continue;
    }
    const anonymous = kind === "class_body" &&
      (parent?.type === "object_creation_expression" || parent?.type === "enum_constant");
    if (anonymous || kind in TYPES) {
      const facts = typeFacts(node, anonymous ? parent : null, context, scopes.package);
      scopes.types.push(facts);
      const type = { ...span(node), fqn: facts.fqn };
      inner = { ...context, type, caller: null };
      if (!anonymous) {
        inner.parameters = { ...span(node), record: kind === "record_declaration" ? facts.fqn : null };
        inner.typeParams = within(facts.typeParams, context.typeParams);
      }
    } else if (FUNCTIONS.has(kind)) {
      const facts = functionFacts(node, context);
      scopes.functions.push(facts);
      inner = {
        ...context, caller: facts, parameters: { ...span(node), record: null },
        typeParams: within(facts.typeParams, context.typeParams),
      };
    } else if (CALLS.has(kind)) {
      scopes.calls.set(callKey(node), {
        expression: expressionOf(node, 0, false), offset: node.startIndex, line: node.startPosition.row + 1,
        owner: context.type?.fqn ?? null, typeParams: context.typeParams, caller: context.caller,
      });
    }
    addBindings(scopes.bindings, node, parent, context);
    if (BLOCKS.has(kind)) inner = { ...inner, block: span(node) };
    if (kind === "lambda_expression") inner = { ...inner, parameters: { ...span(node), record: null } };
    const children = named(node);
    for (let i = children.length - 1; i >= 0; i--) stack.push({ node: children[i], parent: node, context: inner });
  }
  return scopes;
}

/** Type parameters seen from inside a declaration: its own first, as they hide the outer ones. */
function within(own: TypeParams, outer: TypeParams): TypeParams {
  if (!own.size) return outer;
  const result = new Map(own);
  for (const [name, bound] of outer) if (!result.has(name)) result.set(name, bound);
  return result;
}

function typeParameters(node: Node): TypeParams {
  const result: TypeParams = new Map();
  const list = field(node, "type_parameters") ?? named(node).find(n => n.type === "type_parameters");
  for (const parameter of named(list)) {
    const match = /^(?:@\w+\s+)*(\w+)(?:\s+extends\s+([^&]+))?/.exec(text(parameter));
    if (match) result.set(match[1], (match[2] ?? "java.lang.Object").trim());
  }
  return result;
}

/** The types a declaration extends and implements, the superclass first. */
function basesOf(node: Node): string[] {
  const result: string[] = [];
  for (const clause of named(node)) {
    if (!["superclass", "super_interfaces", "extends_interfaces"].includes(clause.type)) continue;
    const lists = named(clause).filter(n => n.type === "type_list" || n.type === "interface_type_list");
    for (const source of lists.length ? lists : [clause]) {
      result.push(...named(source).filter(n => TYPE_NODES.has(n.type)).map(text));
    }
  }
  return result;
}

/** `creation` is the `new Base() {…}` or the enum constant that an anonymous class belongs to. */
function typeFacts(node: Node, creation: Node | null, context: Context, packageName: string): TypeFacts {
  const outer = context.type?.fqn ?? null;
  const name = creation ? null : text(field(node, "name"));
  const prefix = outer ?? packageName;
  const ownName = name ?? `<anonymous@${node.startIndex}>`;
  return {
    fqn: prefix ? `${prefix}.${ownName}` : ownName, outer, name,
    bases: !creation ? basesOf(node) : creation.type === "enum_constant" ? [outer ?? ""] : [text(field(creation, "type"))],
    line: node.startPosition.row + 1,
    label: TYPES[node.type] ?? "Class",
    typeParams: creation ? new Map() : typeParameters(node),
  };
}

function parameterType(node: Node): string {
  const type = field(node, "type") ?? named(node).find(n => TYPE_NODES.has(n.type));
  return text(type) + text(field(node, "dimensions")) + (node.type === "spread_parameter" ? "[]" : "");
}

function functionFacts(node: Node, context: Context): FunctionFacts {
  const owner = context.type?.fqn ?? null;
  const parameters = named(field(node, "parameters"))
    .filter(n => n.type === "formal_parameter" || n.type === "spread_parameter");
  const returns = field(node, "type");
  const isMethod = node.type === "method_declaration";
  return {
    owner, name: text(field(node, "name")), line: node.startPosition.row + 1,
    isConstructor: !isMethod, isAbstract: isMethod && !field(node, "body"),
    params: parameters.map(parameterType), varargs: parameters[parameters.length - 1]?.type === "spread_parameter",
    typeParams: typeParameters(node),
    returns: returns ? text(returns) + text(field(node, "dimensions")) : owner ?? "",
  };
}

function addBindings(bindings: Binding[], node: Node, parent: Node | null, context: Context) {
  const bind = (
    name: Node | null | undefined, scope: Span | null, type: string, value: Expression | null = null,
    start = scope?.start, fieldOf: string | null = null,
  ) => {
    if (!name || !scope) return;
    bindings.push({ name: text(name), type: type === "var" ? "" : type, value, start: start!, end: scope.end, fieldOf });
  };
  const owner = context.type?.fqn ?? null;

  switch (node.type) {
    case "variable_declarator": {
      const local = parent?.type === "local_variable_declaration";
      if (!parent || (!local && parent.type !== "field_declaration" && parent.type !== "constant_declaration")) return;
      const type = text(field(parent, "type")) + text(field(node, "dimensions"));
      const value = expressionOf(field(node, "value"));
      if (local) bind(field(node, "name"), context.block, type, value, node.startIndex);
      else bind(field(node, "name"), context.type, type, value, undefined, owner);
      return;
    }
    case "enum_constant":
      bind(field(node, "name"), context.type, owner ?? "", null, undefined, owner);
      return;
    case "formal_parameter":
    case "spread_parameter": {
      const declarator = named(node).find(n => n.type === "variable_declarator");
      const name = field(node, "name") ?? (declarator && field(declarator, "name"));
      bind(name, context.parameters, parameterType(node));
      const record = context.parameters?.record;
      if (record) bind(name, context.parameters, parameterType(node), null, undefined, record); // a component is a field too
      return;
    }
    case "catch_formal_parameter": {
      const caught = named(node).find(n => n.type === "catch_type");
      bind(field(node, "name"), parent && span(parent), named(caught).length === 1 ? text(caught) : "");
      return;
    }
    case "resource":
      bind(field(node, "name"), context.block, text(field(node, "type")), expressionOf(field(node, "value")), node.startIndex);
      return;
    case "enhanced_for_statement": {
      const body = field(node, "body");
      bind(field(node, "name"), body && span(body), text(field(node, "type")),
        { kind: "element", of: expressionOf(field(node, "value")) });
      return;
    }
    case "instanceof_expression":
      bind(field(node, "name"), context.block, text(field(node, "right")), null, node.startIndex);
      return;
    case "lambda_expression": {
      const list = field(node, "parameters");
      const untyped = list?.type === "identifier" ? [list] : named(list).filter(n => n.type === "identifier");
      if (!untyped.length) return;
      const call = parent?.type === "argument_list" ? parent.parent : null;
      const receiver = call?.type === "method_invocation" ? field(call, "object") : null;
      const declaration = parent?.type === "variable_declarator" ? parent.parent : null;
      untyped.forEach((name, index) => {
        // `values.forEach(v -> …)` hands over the elements; the resolver decides whether it knows the method.
        const value: Expression = receiver
          ? { kind: "lambda_parameter", of: expressionOf(receiver), count: untyped.length, method: text(field(call!, "name")) }
          : declaration
            ? { kind: "functional_parameter", index, type: text(field(declaration, "type")) }
            : UNKNOWN;
        bind(name, span(node), "", value);
      });
    }
  }
}

function expressionOf(node: Node | null | undefined, depth = 0, nested = true): Expression {
  if (!node || depth > MAX_EXPRESSION_DEPTH) return UNKNOWN;
  const child = (name: string) => expressionOf(field(node, name), depth + 1);
  const typed = (type: string): Expression => ({ kind: "typed", type });

  switch (node.type) {
    case "object_creation_expression": {
      if (nested) return { kind: "call", key: callKey(node) };
      // `outer.new Inner()` starts with the instance the new object belongs to.
      const first = node.child(0);
      const outer = first && first.type !== "new" ? expressionOf(first, depth + 1) : null;
      return { kind: "new", type: text(field(node, "type")), outer };
    }
    case "method_invocation": {
      if (nested) return { kind: "call", key: callKey(node) };
      const receiver = field(node, "object");
      const args = named(field(node, "arguments")).filter(n => n.type !== "line_comment" && n.type !== "block_comment");
      return {
        kind: "invoke", name: text(field(node, "name")), args: args.map(n => expressionOf(n, depth + 1)),
        receiver: receiver && expressionOf(receiver, depth + 1),
      };
    }
    case "identifier": case "type_identifier": case "this": case "super":
      return { kind: "name", name: text(node) };
    case "parenthesized_expression":
      return expressionOf(named(node)[0], depth + 1);
    case "field_access":
      return { kind: "field", of: child("object"), name: text(field(node, "field")) };
    case "array_access":
      return { kind: "element", of: child("array") };
    case "cast_expression": case "array_creation_expression": {
      const dimensions = named(node).filter(n => n.type === "dimensions" || n.type === "dimensions_expr");
      return typed(text(field(node, "type")) + "[]".repeat(dimensions.map(text).join("").split("[").length - 1));
    }
    case "class_literal":
      return { kind: "class_literal", type: text(named(node)[0]) };
    case "ternary_expression":
      return { kind: "either", options: [child("consequence"), child("alternative")] };
    case "assignment_expression":
      return child("left");
    case "binary_expression": {
      const operator = text(field(node, "operator"));
      if (COMPARISONS.has(operator)) return typed("boolean");
      return { kind: "arithmetic", operator, operands: [child("left"), child("right")] };
    }
    case "instanceof_expression": case "true": case "false":
      return typed("boolean");
    case "unary_expression": case "update_expression":
      return text(node).startsWith("!") ? typed("boolean") : expressionOf(named(node).pop(), depth + 1);
    case "lambda_expression": case "method_reference":
      return { kind: "function" };
    case "null_literal":
      return typed("<null>");
    case "string_literal":
      return typed("java.lang.String");
    case "character_literal":
      return typed("char");
  }
  if (node.type.endsWith("integer_literal")) return typed(/l$/i.test(text(node)) ? "long" : "int");
  if (node.type.endsWith("floating_point_literal")) return typed(/f$/i.test(text(node)) ? "float" : "double");
  return UNKNOWN;
}
