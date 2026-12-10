"""Evidence-based repository-local Java targets; no global member-name fallback."""
from collections import defaultdict
from pathlib import Path
import re

PRIMITIVES = {"byte", "short", "int", "long", "float", "double", "boolean", "char", "void"}
BOX = dict(zip(("byte", "short", "int", "long", "float", "double", "boolean", "char"),
               ("Byte", "Short", "Integer", "Long", "Float", "Double", "Boolean", "Character")))
WIDEN = {"byte": ["short", "int", "long", "float", "double"], "short": ["int", "long", "float", "double"],
         "char": ["int", "long", "float", "double"], "int": ["long", "float", "double"],
         "long": ["float", "double"], "float": ["double"]}
JAVA_LANG = set(BOX.values()) | {"Object", "String", "Number", "Class", "StringBuilder", "StringBuffer", "Enum", "Throwable"}


def parts(typ):
    typ = (typ or "").strip()
    base, sep, tail = typ.partition("<")
    args, current, depth = [], [], 0
    if sep:
        for char in tail.rsplit(">", 1)[0] + ",":
            if char == "," and depth == 0:
                args.append("".join(current).strip())
                current = []
            else:
                current.append(char)
                depth += (char == "<") - (char == ">")
    return base.strip(), args


class JavaTargets:
    def __init__(self, files):
        self.files = [fd for fd in files if fd.get("lang") == "java"]
        self.types = defaultdict(list)
        self.methods = defaultdict(list)
        self.fields = defaultdict(dict)
        for fd in self.files:
            for key, label in (("classes", "Class"), ("interfaces", "Interface"), ("enums", "Enum")):
                for item in fd.get(key, []):
                    fqn = item.get("qualified_name") or ".".join(filter(None, [fd.get("package_name"), item["name"]]))
                    record = dict(item, label=label, fd=fd, fqn=fqn)
                    self.types[fqn].append(record)
            for fn in fd.get("functions", []):
                context = fn.get("java_owner") or ".".join(filter(None, [fd.get("package_name"), fn.get("class_context")]))
                self.methods[(context, fn["name"])].append(dict(fn, fd=fd, owner=context))
            for binding in fd.get("java_bindings", []):
                if binding.get("field"):
                    self.fields[(fd["path"], binding["owner"])][binding["name"]] = dict(binding, fd=fd)

    def candidates(self, fd, fqn):
        rows = self.types.get(fqn, [])
        repo = fd.get("repo_path")
        if repo:
            rows = [r for r in rows if r["fd"].get("repo_path") == repo]
        # A source root may contain a test double with the same FQN as main.
        package = (fd.get("package_name") or "").replace(".", "/")
        root = Path(fd["path"]).parent.as_posix()
        if package and root.endswith("/" + package):
            root = root[:-len(package)-1]
            same = [r for r in rows if Path(r["path"]).as_posix().startswith(root + "/")]
            if same:
                rows = same
        return rows

    def declaration(self, fd, typ):
        base, _ = parts(typ)
        rows = self.candidates(fd, base)
        return rows[0] if len(rows) == 1 else None

    def type(self, fd, name, type_bounds=None):
        if not name:
            return None
        name = re.sub(r"^\?\s*(?:extends|super)\s+", "", name.strip())
        if name.endswith("[]"):
            inner = self.type(fd, name[:-2], type_bounds)
            return inner + "[]" if inner else None
        base, args = parts(name)
        if type_bounds and base in type_bounds:
            base = type_bounds[base]
        if base in PRIMITIVES or base == "<null>":
            return base
        chosen = None
        if "." in base:
            chosen = base
        else:
            explicit = [imp["name"] for imp in fd.get("imports", [])
                        if not imp.get("is_static") and imp.get("name", "").rsplit(".", 1)[-1] == base]
            if explicit:
                chosen = explicit[0] if len(set(explicit)) == 1 else None
            else:
                local = ".".join(filter(None, [fd.get("package_name"), base]))
                nested = [c.get("qualified_name") for key in ("classes", "interfaces", "enums")
                          for c in fd.get(key, []) if c["name"] == base and c.get("qualified_name")]
                if len(nested) == 1:
                    chosen = nested[0]
                elif self.candidates(fd, local):
                    chosen = local
                else:
                    wildcard = [imp["name"][:-1]+base for imp in fd.get("imports", [])
                                if not imp.get("is_static") and imp.get("name", "").endswith(".*")]
                    matches = [n for n in wildcard if self.candidates(fd, n)]
                    if len(matches) == 1:
                        chosen = matches[0]
                    elif base in JAVA_LANG:
                        chosen = "java.lang." + base
                    elif len(wildcard) == 1:
                        chosen = wildcard[0]  # an external type, never a local namesake
        if not chosen:
            return None
        if args:
            normalized = [self.type(fd, arg, type_bounds) or arg for arg in args]
            return chosen + "<" + ",".join(normalized) + ">"
        return chosen

    def hierarchy(self, fd, typ):
        queue, seen = [typ], set()
        while queue:
            current = queue.pop(0)
            base, args = parts(current)
            if base in seen:
                continue
            seen.add(base)
            record = self.declaration(fd, base)
            if record is None:
                continue
            substitutions = dict(zip(record.get("java_type_parameters", {}), args))
            yield record, substitutions
            for parent in record.get("bases", []):
                resolved = self.type(record["fd"], parent, substitutions)
                if resolved:
                    queue.append(resolved)

    def field(self, fd, typ, name):
        for record, substitutions in self.hierarchy(fd, typ):
            binding = self.fields[(record["fd"]["path"], record["fqn"])].get(name)
            if binding:
                return self.type(binding["fd"], binding["type"], substitutions)
        return None

    def conversion(self, fd, actual, expected):
        if not actual or not expected:
            return 100
        a, _ = parts(actual)
        e, _ = parts(expected)
        if a == e:
            return 0
        if a == "<null>":
            return 1 if e not in PRIMITIVES else None
        if a in PRIMITIVES and e in WIDEN.get(a, []):
            return 1 + WIDEN[a].index(e)
        if a in BOX and e == "java.lang." + BOX[a]:
            return 20
        if a in BOX and e == "java.lang.Object":
            return 30
        if a in BOX and a not in {"boolean", "char"} and e == "java.lang.Number":
            return 25
        if a in {"java.lang."+BOX[p] for p in BOX if p not in {"boolean", "char"}} and e == "java.lang.Number":
            return 5
        unbox = {"java.lang."+v:k for k,v in BOX.items()}.get(a)
        if unbox and (e == unbox or e in WIDEN.get(unbox, [])):
            return 20 + (0 if e == unbox else 1 + WIDEN[unbox].index(e))
        if e == "java.lang.Object" and a not in PRIMITIVES:
            return 10
        if any(record["fqn"] == e for record, _ in self.hierarchy(fd, a)):
            return 5
        return None

    def method(self, fd, typ, name, arguments):
        options, signatures = [], set()
        for record, substitutions in self.hierarchy(fd, typ):
            for fn in self.methods.get((record["fqn"], name), []):
                if fn["fd"] is not record["fd"]:
                    continue
                inferred = dict(substitutions)
                generic_bounds = fn.get("java_type_parameters", {})
                def unify(formal, actual):
                    formal_base, formal_args = parts(formal)
                    actual_base, actual_args = parts(actual)
                    if formal_base in generic_bounds and actual:
                        bound = self.type(fn["fd"], generic_bounds[formal_base])
                        if self.conversion(fd, actual, bound) is not None:
                            inferred.setdefault(formal_base, actual)
                    elif formal_base and actual_base and len(formal_args) == len(actual_args):
                        for f, a in zip(formal_args, actual_args):
                            unify(f, a)
                formal_types = fn.get("java_parameter_types", fn.get("arg_types", []))
                signature = tuple(self.type(fn["fd"], p, {**generic_bounds, **substitutions}) for p in formal_types)
                if signature in signatures:
                    continue
                signatures.add(signature)
                expanded = False
                if fn.get("java_varargs") and formal_types and len(arguments) >= len(formal_types)-1:
                    if len(arguments) != len(formal_types) or not (arguments[-1] or "").endswith("[]"):
                        formal_types = formal_types[:-1] + [formal_types[-1][:-2]] * (len(arguments)-len(formal_types)+1)
                        expanded = True
                for formal, actual in zip(formal_types, arguments):
                    unify(formal, actual)
                params = [self.type(fn["fd"], p, {**generic_bounds, **inferred})
                          for p in formal_types]
                if len(params) != len(arguments):
                    continue
                costs = [self.conversion(fd, a, p) for a,p in zip(arguments, params)]
                if any(c is None for c in costs):
                    continue
                options.append((40 if expanded else max(costs, default=0), sum(costs), fn, inferred))
        if not options:
            return None, None
        best = min((phase, cost) for phase,cost,_,_ in options)
        selected = [o for o in options if o[:2] == best]
        if len(selected) != 1:
            return None, None
        _, _, fn, substitutions = selected[0]
        return fn, self.type(fn["fd"], fn.get("return_type"), {**fn.get("java_type_parameters", {}), **substitutions})

    def infer(self, fd, call, expr, depth=0):
        if not expr or depth > 40:
            return None, None
        kind = expr.get("kind")
        bounds = call.get("java_type_parameters", {})
        implicit = self.type(fd, call.get("java_implicit_type")) or call.get("java_owner")
        if kind in {"new", "typed"}:
            return None, self.type(fd, expr.get("type"), bounds)
        if kind == "class_literal":
            value = self.type(fd, expr.get("type"), bounds)
            return None, "java.lang.Class<" + value + ">" if value else None
        if kind == "name":
            name = expr["name"]
            if name == "this":
                return None, implicit
            if name == "super":
                record = self.declaration(fd, implicit)
                return None, self.type(fd, record["bases"][0]) if record and record.get("bases") else None
            offset = call.get("java_offset", -1)
            bindings = [b for b in fd.get("java_bindings", []) if b["name"] == name
                        and b["start"] <= offset <= b["end"] and b["visible"] <= offset]
            if bindings:
                b = min(bindings, key=lambda b:(b["end"]-b["start"], -b["visible"]))
                typ = self.type(fd, b["type"], bounds) if b["type"] != "var" else None
                if typ:
                    return None, typ
                return self.infer(fd, call, b.get("value"), depth+1)
            field_type = self.field(fd, implicit, name)
            if field_type:
                return None, field_type
            for imp in fd.get("imports", []):
                spec = imp.get("name", "")
                if imp.get("is_static") and (spec.endswith("."+name) or spec.endswith(".*")):
                    imported_field = self.field(fd, spec.rsplit(".",1)[0], name)
                    if imported_field:
                        return None, imported_field
            typ = self.type(fd, name, bounds)
            known_type = self.declaration(fd, typ) or name in JAVA_LANG or any(
                not imp.get("is_static") and imp.get("name", "").endswith("."+name)
                for imp in fd.get("imports", []))
            return None, typ if known_type else None
        if kind == "field":
            _, typ = self.infer(fd, call, expr.get("receiver"), depth+1)
            return None, self.field(fd, typ, expr["name"])
        if kind == "element":
            _, typ = self.infer(fd, call, expr.get("value"), depth+1)
            if typ and typ.endswith("[]"):
                return None, typ[:-2]
            _, args = parts(typ)
            return None, args[0] if args else None
        if kind != "call":
            return None, None
        receiver = expr.get("receiver", {})
        _, typ = self.infer(fd, call, receiver, depth+1)
        if receiver.get("kind") == "unknown":
            typ = implicit
        args = [self.infer(fd, call, e, depth+1)[1] for e in expr.get("args", [])]
        fn, returned = self.method(fd, typ, expr["name"], args)
        if fn:
            return fn, returned
        if receiver.get("kind") == "unknown":
            for imp in fd.get("imports", []):
                spec = imp.get("name", "")
                if imp.get("is_static") and (spec.endswith("."+expr["name"]) or spec.endswith(".*")):
                    target, value = self.method(fd, spec.rsplit(".",1)[0], expr["name"], args)
                    if target:
                        return target, value
        base, generic = parts(typ)
        short = base.rsplit(".",1)[-1]
        # Small JDK generic contracts. These infer values, never invent local CALLS targets.
        if base.startswith("java.util."):
            if generic and ((short == "Optional" and expr["name"] in {"get", "orElse", "orElseThrow"})
                            or (short in {"List", "ArrayList", "LinkedList", "Map", "HashMap"} and expr["name"] == "get")
                            or (short == "Iterator" and expr["name"] == "next")):
                return None, generic[-1] if short in {"Map", "HashMap"} else generic[0]
            if short in {"Collection", "List", "Set", "ArrayList", "LinkedList", "HashSet"} and expr["name"] in {"stream", "parallelStream"} and generic:
                return None, "java.util.stream.Stream<" + generic[0] + ">"
            if short == "Stream" and expr["name"] in {"findFirst", "findAny"} and generic:
                return None, "java.util.Optional<" + generic[0] + ">"
            if short == "Stream" and expr["name"] in {"filter", "sorted", "distinct", "peek", "limit", "skip"}:
                return None, typ
            if short == "Stream" and expr["name"] == "toList" and generic:
                return None, "java.util.List<" + generic[0] + ">"
        return None, None

    def resolve_call(self, fd, call, diagnostics=None):
        expr = call["java_expression"]
        if expr["kind"] == "new":
            typ = self.type(fd, expr["type"], call.get("java_type_parameters"))
            target = self.declaration(fd, typ)
            if target:
                target = dict(target, context=None)
        else:
            target, _ = self.infer(fd, call, expr)
        if not target:
            if diagnostics is not None:
                diagnostics.append(dict(reason="java_target_unresolved", caller_file_path=fd["path"],
                                        line_number=call["line_number"], full_call_name=call.get("full_name")))
            return None
        context = call.get("context") or (None,None,0)
        field = call.get("java_source_variable")
        named_function = context[1] in {"method_declaration", "constructor_declaration"}
        return dict(type="function" if named_function or field else "file",
                    caller_label="Variable" if field else "Function",
                    caller_name=field["name"] if field else context[0], caller_file_path=fd["path"],
                    caller_line_number=field["line"] if field else context[2],
                    caller_occurrence_index=field["occurrence"] if field else call.get("java_source_occurrence_index", -1),
                    called_name=target["name"], called_file_path=target["path"],
                    called_line_number=target.get("line_number"),
                    called_occurrence_index=target.get("java_occurrence_index", -1),
                    called_context=target.get("class_context") or target.get("context"),
                    target_label=target.get("label", "Function"), line_number=call["line_number"],
                    full_call_name=call.get("full_name", call["name"]), args=call.get("args", []),
                    confidence=0.95, confidence_label="INFERRED", resolution_tier=4)

    def implementation_calls(self, fd, resolved):
        """Preserve interface dispatch expansion within the actual Java type scope."""
        owner = next((record for records in self.types.values() for record in records
                      if record["label"] == "Interface" and record["path"] == resolved["called_file_path"]
                      and any(fn["line_number"] == resolved["called_line_number"]
                              for fn in self.methods[(record["fqn"], resolved["called_name"]) ])), None)
        if owner is None:
            return []
        declaration = next(fn for fn in self.methods[(owner["fqn"], resolved["called_name"])]
                           if fn["path"] == resolved["called_file_path"]
                           and fn["line_number"] == resolved["called_line_number"])
        signature = [self.type(declaration["fd"], p) for p in declaration.get("java_parameter_types", declaration.get("arg_types", []))]
        rows = []
        for name, records in self.types.items():
            for record in self.candidates(fd, name):
                if record["label"] != "Class" or not any(base["fqn"] == owner["fqn"]
                                                          for base, _ in self.hierarchy(fd, name)):
                    continue
                for fn in self.methods[(name, resolved["called_name"])]:
                    if fn["fd"] is not record["fd"]:
                        continue
                    impl_signature = [self.type(fn["fd"], p) for p in fn.get("java_parameter_types", fn.get("arg_types", []))]
                    if impl_signature != signature:
                        continue
                    rows.append(dict(resolved, called_file_path=fn["path"], called_line_number=fn["line_number"],
                                     called_context=fn.get("class_context"), confidence=0.72,
                                     called_occurrence_index=fn.get("java_occurrence_index", -1)))
        return rows

    def import_links(self):
        files, symbols = [], []
        for fd in self.files:
            for imp in fd.get("imports", []):
                name = imp.get("name", "")
                if name.endswith(".*"):
                    continue  # availability is resolved at each use, not a fabricated dependency on every package member
                targets = []
                if imp.get("is_static"):
                    typ, _, member = name.rpartition(".")
                    owner = self.declaration(fd, typ)
                    if owner:
                        targets = [fn for fn in self.methods[(typ, member)] if fn["fd"] is owner["fd"]]
                        targets = [dict(fn, label="Function") for fn in targets]
                        targets += [dict(v, label="Variable") for v in owner["fd"].get("variables", [])
                                    if v["name"] == member and v.get("class_context") == owner["name"]]
                else:
                    target = self.declaration(fd, name)
                    if target:
                        targets = [target]
                for target in targets:
                    row = dict(source_path=Path(fd["path"]).resolve().as_posix(),
                               target_path=Path(target["path"]).resolve().as_posix(),
                               line_number=imp.get("line_number") or 0, imported_name=name, alias="", lang="java")
                    files.append(row)
                    symbols.append(dict(row, target_name=target["name"], target_label=target["label"],
                                        target_line=target["line_number"], target_occurrence_index=target.get("java_occurrence_index", 0)))
        return files, symbols
