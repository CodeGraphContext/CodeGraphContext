# src/codegraphcontext/tools/handlers/analysis_handlers.py
from typing import Any, Dict
from ...core.read_timeout import ReadQueryTimeout, timeout_error
from ..code_finder import CodeFinder
from ...utils.debug_log import debug_log
from ...utils.tool_limits import get_tool_result_limit, resolve_tool_result_limit


def _attach_repo_path_warning(response: Dict[str, Any], code_finder: CodeFinder, repo_path: Any, graph_name: Any = None) -> Dict[str, Any]:
    if repo_path and hasattr(code_finder, "_resolve_repo_scope") and isinstance(response, dict) and "error" not in response:
        try:
            _, warning = code_finder._resolve_repo_scope(str(repo_path), graph_name=graph_name)
            if warning:
                response["repo_path_warning"] = warning
        except Exception:
            pass
    return response


def find_dead_code(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to find potentially dead code across the entire project."""
    exclude_decorated_with = args.get("exclude_decorated_with", [])
    repo_path = args.get("repo_path")
    graph_name = args.get("graph_name")
    has_result_limit = "result_limit" in args
    requested_limit = args.get("result_limit")
    if has_result_limit and requested_limit is None:
        return {"error": "Invalid 'result_limit' value. Must be a positive integer."}
    try:
        limit = resolve_tool_result_limit("find_dead_code", requested_limit if has_result_limit else None)
    except ValueError as error:
        return {"error": str(error)}

    try:
        debug_log(f"Finding dead code. repo_path={repo_path}")
        results = code_finder.find_dead_code(exclude_decorated_with=exclude_decorated_with, repo_path=repo_path, graph_name=graph_name)

        # find_dead_code no longer caps its own query, so this truncation is
        # now reached with the real result set behind it. It previously never
        # saw more than the 50 rows the query itself returned, which made
        # raising TOOL_RESULT_LIMITS above 50 a no-op (#1606).
        unused = results.get("potentially_unused_functions", [])
        truncated = bool(limit and len(unused) > limit)
        if truncated:
            unused = unused[:limit]

        response: Dict[str, Any] = {
            "success": True,
            "query_type": "dead_code",
            "results": {**results, "potentially_unused_functions": unused},
            "result_limit": limit,
            "truncated": truncated,
        }
        if has_result_limit and limit is not None and requested_limit > limit:
            response["result_limit_requested"] = requested_limit
            response["result_limit_notice"] = (
                f"Reduced result_limit to the configured ceiling of {limit}. "
                "Use execute_cypher_query for the full list."
            )
        return _attach_repo_path_warning(response, code_finder, repo_path, graph_name)
    except ReadQueryTimeout as e:
        return timeout_error(e, query_type="dead_code")
    except Exception as e:
        debug_log(f"Error finding dead code: {str(e)}")
        return {"error": f"Failed to find dead code: {str(e)}"}


def get_repository_map(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Graph-ranked, token-budgeted repository map (#1976).

    Read-only. A read timeout is re-raised so the MCP server can return its
    uniform timeout error; every other failure is a structured error.
    """
    from ..repository_map import (
        DEFAULT_BUDGET,
        DEFAULT_MAX_FILES,
        DEFAULT_MAX_RELATIONSHIPS,
        DEFAULT_MAX_SYMBOLS,
        RepositoryMapError,
        build_repository_map,
    )

    try:
        return build_repository_map(
            code_finder.db_manager,
            repo_path=args.get("repo_path"),
            budget=args.get("budget", DEFAULT_BUDGET),
            focus=args.get("focus"),
            graph_name=args.get("graph_name"),
            max_files=args.get("max_files", DEFAULT_MAX_FILES),
            max_symbols=args.get("max_symbols", DEFAULT_MAX_SYMBOLS),
            max_relationships=args.get("max_relationships", DEFAULT_MAX_RELATIONSHIPS),
        )
    except ReadQueryTimeout:
        raise
    except RepositoryMapError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001 - the tool must return an error payload, not crash the server
        backend = getattr(code_finder.db_manager, "get_backend_type", lambda: "unknown")()
        return {
            "error": f"Repository map failed on backend {backend}: {exc}",
            "code": "query_failed",
            "backend": backend,
            "hint": "Verify the repository is indexed and the backend supports the relationship types used.",
        }


def calculate_cyclomatic_complexity(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to calculate cyclomatic complexity for a given function."""
    function_name = args.get("function_name")
    path = args.get("path")
    repo_path = args.get("repo_path")
    graph_name = args.get("graph_name")

    try:
        debug_log(f"Calculating cyclomatic complexity for function: {function_name}, repo_path={repo_path}")
        results = code_finder.get_cyclomatic_complexity(function_name, path, repo_path=repo_path, graph_name=graph_name)

        response = {
            "success": True,
            "function_name": function_name,
            "results": results
        }
        if path:
            response["path"] = path

        return _attach_repo_path_warning(response, code_finder, repo_path, graph_name)
    except Exception as e:
        debug_log(f"Error calculating cyclomatic complexity: {str(e)}")
        return {"error": f"Failed to calculate cyclomatic complexity: {str(e)}"}


def find_most_complex_functions(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to find the most complex functions."""
    limit = get_tool_result_limit("find_most_complex_functions", default=args.get("limit", 10))
    repo_path = args.get("repo_path")
    graph_name = args.get("graph_name")
    try:
        debug_log(f"Finding the top {limit} most complex functions. repo_path={repo_path}")
        results = code_finder.find_most_complex_functions(limit, repo_path=repo_path, graph_name=graph_name)
        response = {
            "success": True,
            "limit": limit,
            "results": results
        }
        return _attach_repo_path_warning(response, code_finder, repo_path, graph_name)
    except Exception as e:
        debug_log(f"Error finding most complex functions: {str(e)}")
        return {"error": f"Failed to find most complex functions: {str(e)}"}


def analyze_code_relationships(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to analyze code relationships"""
    query_type = args.get("query_type")
    target = args.get("target")
    context = args.get("context")
    repo_path = args.get("repo_path")
    graph_name = args.get("graph_name")

    if not query_type or not target:
        return {
            "error": "Both 'query_type' and 'target' are required",
            "supported_query_types": [
                "find_callers", "find_callees", "find_all_callers", "find_all_callees", "find_importers", "who_modifies",
                "class_hierarchy", "overrides", "dead_code", "call_chain",
                "module_deps", "variable_scope", "find_complexity", "find_functions_by_argument", "find_functions_by_decorator"
            ]
        }

    try:
        depth = args.get("depth")
        if depth is not None:
            try:
                depth = max(1, min(int(depth), 20))
            except (TypeError, ValueError):
                return {"error": f"Invalid 'depth' value: {depth!r}. Must be an integer between 1 and 20."}
        debug_log(f"Analyzing relationships: {query_type} for {target}, repo_path={repo_path}, depth={depth}")
        limit_args = {"result_limit": args["result_limit"]} if "result_limit" in args else {}
        if limit_args and limit_args["result_limit"] is None:
            return {"error": "Invalid 'result_limit' value. Must be a positive integer."}
        results = code_finder.analyze_code_relationships(
            query_type, target, context, repo_path=repo_path, depth=depth,
            graph_name=graph_name, **limit_args,
        )
        if isinstance(results, dict) and results.get("error"):
            # CodeFinder reports a failed query as {"error": …}: an error, never "success"
            return {**results, "query_type": query_type, "target": target, "context": context}

        response = {
            "success": True, "query_type": query_type, "target": target,
            "context": context, "results": results,
        }
        if isinstance(results, dict) and "truncated" in results:
            response["truncated"] = results["truncated"]
            response["result_limit"] = results.get("result_limit")
            if "result_limit_requested" in results:
                response["result_limit_requested"] = results["result_limit_requested"]
                response["result_limit_notice"] = results["result_limit_notice"]
        return _attach_repo_path_warning(response, code_finder, repo_path, graph_name)

    except ReadQueryTimeout as e:
        return timeout_error(e, query_type=query_type, target=target, context=context)
    except Exception as e:
        debug_log(f"Error analyzing relationships: {str(e)}")
        return {"error": f"Failed to analyze relationships: {str(e)}"}


def _bound_find_code_results(results: Dict[str, Any], ranked: list, limit):
    """Bound every list in a find_code payload, not only ``ranked_results`` (#1855).

    ``ranked_results`` is the answer, so it is emitted first: a text-cap preview
    is a prefix of the JSON and would otherwise cut it off. The per-source lists
    it was built from are capped at *limit* (a cut list gains ``<key>_total``),
    and a row that ``ranked_results`` already carries is replaced by
    ``{"ranked_results_index": i}`` so no row is serialized twice. Positions
    and list lengths are kept. Returns the payload and whether any list was cut.
    """
    ranked_index = {id(row): i for i, row in enumerate(ranked)}
    bounded: Dict[str, Any] = {"ranked_results": ranked}
    cut = False
    for key, value in results.items():
        if key == "ranked_results":
            continue
        if isinstance(value, list):
            if limit and len(value) > limit:
                if f"{key}_total" not in results:
                    # Each query fetches one extra candidate, not a full count.
                    bounded[f"{key}_total"] = len(value)
                    bounded[f"{key}_total_is_lower_bound"] = True
                value = value[:limit]
                cut = True
            value = [{"ranked_results_index": ranked_index[id(row)]} if id(row) in ranked_index else row
                     for row in value]
        bounded[key] = value
    return bounded, cut


def find_code(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to find relevant code snippets"""
    query = args.get("query")
    DEFAULT_EDIT_DISTANCE = 2
    DEFAULT_FUZZY_SEARCH = False

    fuzzy_search = args.get("fuzzy_search", DEFAULT_FUZZY_SEARCH)
    edit_distance = args.get("edit_distance", DEFAULT_EDIT_DISTANCE)
    repo_path = args.get("repo_path")
    graph_name = args.get("graph_name")

    requested = args.get("result_limit")
    if "result_limit" in args and requested is None:
        return {"error": "Invalid 'result_limit' value. Must be a positive integer."}
    try:
        limit = (
            get_tool_result_limit("find_code")
            if requested is None else resolve_tool_result_limit("find_code", requested)
        )
    except ValueError as error:
        return {"error": str(error)}

    try:
        # Keep the legacy 15 ranked / 20 per-source split when no override
        # is supplied. Fetch one extra per source so an exact fit is visible.
        rank_limit = min(15, limit) if requested is None else limit
        results = code_finder.find_related_code(
            query, fuzzy_search, edit_distance, repo_path=repo_path, graph_name=graph_name,
            source_limit=limit + 1, ranked_limit=rank_limit + 1,
        )
        ranked = results.get("ranked_results", [])
        bounded, cut = _bound_find_code_results(results, ranked[:rank_limit], limit)
        if cut:
            bounded["total_matches_is_lower_bound"] = True
        response = {
            "success": True, "query": query, "results": bounded,
            "result_limit": limit, "truncated": cut or len(ranked) > rank_limit,
        }
        if rank_limit != limit:
            response["ranked_result_limit"] = rank_limit
        if requested is not None and requested > limit:
            response["result_limit_requested"] = requested
            response["result_limit_notice"] = (
                f"Reduced result_limit to the configured ceiling of {limit}. "
                "Use execute_cypher_query for the full list."
            )
        return _attach_repo_path_warning(response, code_finder, repo_path, graph_name)

    except Exception as e:
        debug_log(f"Error finding code: {str(e)}")
        return {"error": f"Failed to find code: {str(e)}"}


# ── Spring-aware handlers (#887 / #889) ───────────────────────────────────────

#: Row cap shared by the Java/Spring tools; surfaced via `truncated`.
_SPRING_ROW_LIMIT = 100


def find_java_spring_endpoints(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Return all Spring HTTP endpoint functions, optionally filtered by method or path."""
    http_method = args.get("http_method")
    path_pattern = args.get("path_pattern")
    repo_path = args.get("repo_path")

    conditions = ["fn.http_method IS NOT NULL"]
    params: Dict[str, Any] = {}

    if http_method:
        conditions.append("fn.http_method = $http_method")
        params["http_method"] = http_method.upper()

    if path_pattern:
        conditions.append("fn.http_path CONTAINS $path_pattern")
        params["path_pattern"] = path_pattern

    if repo_path:
        conditions.append("fn.path CONTAINS $repo_path")
        params["repo_path"] = repo_path

    where_clause = " AND ".join(conditions)
    params["spring_row_limit"] = _SPRING_ROW_LIMIT
    query = f"""
        MATCH (fn:Function)
        WHERE {where_clause}
        RETURN fn.http_method AS method, fn.http_path AS path,
               fn.name AS handler, fn.path AS file, fn.line_number AS line_number
        ORDER BY fn.http_path, fn.http_method
        LIMIT $spring_row_limit
    """

    try:
        with code_finder.driver.session() as session:
            result = session.run(query, **params)
            rows = [dict(r) for r in result]
        response = {"success": True, "endpoints": rows, "count": len(rows)}
        if len(rows) >= _SPRING_ROW_LIMIT:
            response["result_limit"] = _SPRING_ROW_LIMIT
            response["truncated"] = True
        return _attach_repo_path_warning(response, code_finder, repo_path)
    except Exception as exc:
        debug_log(f"Error finding Spring endpoints: {exc}")
        return {"error": str(exc)}


def find_java_spring_beans(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Return Spring bean classes, optionally filtered by stereotype."""
    stereotype = args.get("stereotype")
    repo_path = args.get("repo_path")

    conditions = ["c.spring_stereotype IS NOT NULL"]
    params: Dict[str, Any] = {}

    if stereotype:
        conditions.append("c.spring_stereotype = $stereotype")
        params["stereotype"] = stereotype.upper()

    if repo_path:
        conditions.append("c.path CONTAINS $repo_path")
        params["repo_path"] = repo_path

    where_clause = " AND ".join(conditions)
    params["spring_row_limit"] = _SPRING_ROW_LIMIT
    query = f"""
        MATCH (c:Class)
        WHERE {where_clause}
        OPTIONAL MATCH ()-[inj:INJECTS]->(c)
        WITH c, count(inj) AS injection_count
        RETURN c.name AS name, c.spring_stereotype AS stereotype,
               c.path AS file, c.line_number AS line_number, injection_count
        ORDER BY stereotype, name
        LIMIT $spring_row_limit
    """

    try:
        with code_finder.driver.session() as session:
            result = session.run(query, **params)
            rows = [dict(r) for r in result]
        response = {"success": True, "beans": rows, "count": len(rows)}
        if len(rows) >= _SPRING_ROW_LIMIT:
            response["result_limit"] = _SPRING_ROW_LIMIT
            response["truncated"] = True
        return _attach_repo_path_warning(response, code_finder, repo_path)
    except Exception as exc:
        debug_log(f"Error finding Spring beans: {exc}")
        return {"error": str(exc)}


def find_datasource_nodes(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Return Datasource nodes and their tables / key-patterns from the code graph (#843)."""
    kind = args.get("kind")
    name_filter = args.get("name")
    include_columns = args.get("include_columns", False)

    ds_conditions = []
    params: Dict[str, Any] = {}

    if kind:
        ds_conditions.append("d.kind = $kind")
        params["kind"] = kind

    if name_filter:
        ds_conditions.append("d.name CONTAINS $name_filter")
        params["name_filter"] = name_filter

    where_clause = ("WHERE " + " AND ".join(ds_conditions)) if ds_conditions else ""

    # Base datasource + table query
    table_query = f"""
        MATCH (d:Datasource)
        {where_clause}
        OPTIONAL MATCH (tbl:DbTable)-[:STORED_IN]->(d)
        RETURN d.name AS datasource, d.kind AS kind, d.host AS host, d.env AS env,
               collect(tbl.fqn) AS tables
        ORDER BY kind, datasource
    """

    # Redis key patterns
    kp_conditions = list(ds_conditions)
    kp_conditions.append("d.kind = 'redis'")
    kp_where = ("WHERE " + " AND ".join(kp_conditions)) if kp_conditions else "WHERE d.kind = 'redis'"
    kp_query = f"""
        MATCH (d:Datasource)
        {kp_where}
        OPTIONAL MATCH (kp:RedisKeyPattern)-[:STORED_IN]->(d)
        RETURN d.name AS datasource,
               [x IN collect(kp) | {{pattern: x.pattern, key_type: x.key_type,
                                     count: x.count}}] AS key_patterns
    """

    try:
        with code_finder.driver.session() as session:
            ds_rows = [dict(r) for r in session.run(table_query, **params)]

        redis_kp: Dict[str, Any] = {}
        try:
            with code_finder.driver.session() as session:
                for r in session.run(kp_query, **params):
                    redis_kp[r["datasource"]] = r["key_patterns"]
        except Exception:
            pass  # Redis key-pattern query is best-effort

        # Optionally attach columns
        columns_by_table: Dict[str, Any] = {}
        if include_columns:
            col_query = f"""
                MATCH (d:Datasource) {where_clause}
                MATCH (tbl:DbTable)-[:STORED_IN]->(d)
                MATCH (tbl)-[:HAS_COLUMN]->(col:DbColumn)
                RETURN tbl.fqn AS table_fqn, col.name AS col_name, col.type AS col_type,
                       col.nullable AS nullable, col.is_primary_key AS is_pk
                ORDER BY table_fqn, col_name
            """
            try:
                with code_finder.driver.session() as session:
                    for r in session.run(col_query, **params):
                        fqn = r["table_fqn"]
                        columns_by_table.setdefault(fqn, []).append({
                            "name": r["col_name"],
                            "type": r["col_type"],
                            "nullable": r["nullable"],
                            "is_primary_key": r["is_pk"],
                        })
            except Exception:
                pass

        # Merge into response
        for row in ds_rows:
            ds_name = row["datasource"]
            if ds_name in redis_kp:
                row["key_patterns"] = redis_kp[ds_name]
            if include_columns:
                for tbl_fqn in row.get("tables", []):
                    if tbl_fqn in columns_by_table:
                        row.setdefault("columns", {})[tbl_fqn] = columns_by_table[tbl_fqn]

        return {"success": True, "datasources": ds_rows, "count": len(ds_rows)}
    except Exception as exc:
        debug_log(f"Error finding datasource nodes: {exc}")
        return {"error": str(exc)}


def analyze_impact(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to analyze code impact and change propagation."""
    target = args.get("target")
    target_type = args.get("target_type")
    repo_path = args.get("repo_path")
    depth = args.get("depth", 3)

    if not target:
        return {"error": "'target' is a required argument"}

    try:
        debug_log(f"Analyzing semantic impact for: {target}, target_type={target_type}, depth={depth}, repo_path={repo_path}")
        results = code_finder.analyze_impact(
            target=target,
            target_type=target_type,
            repo_path=repo_path,
            depth=depth
        )
        return {
            "success": True,
            "results": results
        }
    except Exception as e:
        debug_log(f"Error analyzing impact: {str(e)}")
        return {"error": f"Failed to analyze impact: {str(e)}"}
