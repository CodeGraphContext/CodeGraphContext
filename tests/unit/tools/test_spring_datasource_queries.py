import os
from types import SimpleNamespace

import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.core.database_ladybug import LadybugDBManager
from codegraphcontext.tools.handlers.analysis_handlers import (
    find_datasource_nodes,
    find_java_spring_beans,
    find_java_spring_endpoints,
)
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.languages.java import JavaTreeSitterParser
from codegraphcontext.tools.query_tool_languages.java_toolkit import JavaToolkit
from codegraphcontext.utils.tree_sitter_manager import get_tree_sitter_manager


@pytest.fixture
def graph(tmp_path, monkeypatch):
    # Run each native engine in a separate process: their C++ symbols collide.
    manager_type = (
        LadybugDBManager
        if os.getenv("CGC_TEST_EMBEDDED_BACKEND") == "ladybugdb"
        else KuzuDBManager
    )
    pytest.importorskip(manager_type.BACKEND_SPEC.python_module)
    monkeypatch.setenv("CGC_EMBEDDED_BUFFER_POOL_MB", "1024")
    manager = manager_type(str(tmp_path / "db"))
    driver = manager.get_driver()
    yield manager, GraphWriter(driver, manager), SimpleNamespace(driver=driver)
    manager.close_driver()


@pytest.mark.parametrize(
    "method_path,prefix,expected",
    [
        ('"/hello"', '"/api"', "/api/hello"),
        ('"hello"', '"/api/"', "/api/hello"),
        ("", '"/api"', "/api"),
    ],
)
def test_spring_parser_writer_and_query_agree(
    graph, tmp_path, method_path, prefix, expected
):
    manager, writer, finder = graph
    source = tmp_path / "Demo.java"
    source.write_text(f"""@RestController @RequestMapping({prefix})
class Demo {{ @GetMapping({method_path}) public String hello() {{ return "ok"; }} }}
@Service class ServiceBean {{}}
""")
    ts = get_tree_sitter_manager()
    parser = JavaTreeSitterParser(
        SimpleNamespace(
            language_name="java",
            language=ts.get_language_safe("java"),
            parser=ts.create_parser("java"),
        )
    )
    parsed = parser.parse(source)
    parsed["repo_path"] = str(tmp_path)
    writer.add_repository_to_graph(tmp_path)
    writer.add_file_to_graph(parsed, tmp_path.name, {}, str(tmp_path))
    endpoint = find_java_spring_endpoints(
        finder, http_method="GET", path_pattern="/api"
    )
    assert endpoint["success"] is True
    assert [(r["handler"], r["path"]) for r in endpoint["endpoints"]] == [
        ("hello", expected)
    ]
    beans = find_java_spring_beans(finder, stereotype="SERVICE")
    assert beans["success"] is True
    assert [(r["name"], r["stereotype"]) for r in beans["beans"]] == [
        ("ServiceBean", "SERVICE")
    ]


def test_empty_datasource_graph_and_all_filters(graph):
    _, _, finder = graph
    for kind in (None, "mysql", "cassandra", "redis"):
        result = find_datasource_nodes(finder, **({"kind": kind} if kind else {}))
        assert result == {"success": True, "datasources": [], "count": 0}


def test_populated_datasource_graph_filters_order_and_columns(graph):
    _, writer, finder = graph
    for name in ("zeta", "alpha"):
        writer.write_datasource_graph(
            {
                "datasource": {
                    "name": name,
                    "kind": "mysql",
                    "host": "localhost",
                    "env": "test",
                },
                "tables": [
                    {"fqn": name + ".users", "name": "users", "datasource_name": name}
                ],
                "columns": [
                    {
                        "name": "id",
                        "table_fqn": name + ".users",
                        "type": "INT",
                        "nullable": False,
                        "datasource_name": name,
                        "is_primary_key": True,
                    }
                ],
            }
        )
    result = find_datasource_nodes(finder, include_columns=True)
    assert result["success"] is True
    assert [r["datasource"] for r in result["datasources"]] == ["alpha", "zeta"]
    assert result["datasources"][0]["columns"]["alpha.users"][0]["name"] == "id"
    assert find_datasource_nodes(finder, kind="redis")["datasources"] == []
    assert find_datasource_nodes(finder, name="alpha")["count"] == 1


def test_transactional_methods_indexed_and_queried(graph, tmp_path):
    _, writer, finder = graph
    source = tmp_path / "OrderService.java"
    source.write_text("""@Service
public class OrderService {
    @Transactional
    public void createOrder() {}

    @Transactional(readOnly = true)
    public String getOrder() { return "ok"; }

    @org.springframework.transaction.annotation.Transactional
    public void updateOrder() {}

    public void helperWithoutTx() {}
}

@Service
@Transactional
class BatchService {
    public void runBatch() {}
    private void internalHelper() {}
}

@RestController
@RequestMapping("/api/orders")
class OrderController {
    @PostMapping
    @Transactional
    public String create() { return "created"; }

    @GetMapping
    public String list() { return "list"; }
}
""")
    ts = get_tree_sitter_manager()
    parser = JavaTreeSitterParser(
        SimpleNamespace(
            language_name="java",
            language=ts.get_language_safe("java"),
            parser=ts.create_parser("java"),
        )
    )
    parsed = parser.parse(source)
    parsed["repo_path"] = str(tmp_path)
    writer.add_repository_to_graph(tmp_path)
    writer.add_file_to_graph(parsed, tmp_path.name, {}, str(tmp_path))

    toolkit = JavaToolkit()._init_with(finder)
    tx_methods = toolkit.find_transactional_methods()
    assert [r["name"] for r in tx_methods] == [
        "createOrder",
        "getOrder",
        "updateOrder",
        "runBatch",
        "create",
    ]
    assert all(r["file"] == str(source) for r in tx_methods)

    # Repo-scoped query includes this repo and excludes an unrelated path
    scoped = toolkit.find_transactional_methods(repo_path=str(tmp_path))
    assert [r["name"] for r in scoped] == [
        "createOrder",
        "getOrder",
        "updateOrder",
        "runBatch",
        "create",
    ]
    assert toolkit.find_transactional_methods(repo_path=str(tmp_path / "other")) == []

    # Combined @PostMapping + @Transactional method is also queryable as an endpoint
    endpoints = find_java_spring_endpoints(
        finder, http_method="POST", path_pattern="/api/orders"
    )
    assert [(r["handler"], r["path"]) for r in endpoints["endpoints"]] == [
        ("create", "/api/orders")
    ]


def test_write_spring_endpoint_properties_sets_transactional(graph, tmp_path):
    _, writer, finder = graph
    source = tmp_path / "TxRepo.java"
    source.write_text("""class TxRepo {
    public void saveItem() {}
    public void ping() {}
}
""")
    ts = get_tree_sitter_manager()
    parser = JavaTreeSitterParser(
        SimpleNamespace(
            language_name="java",
            language=ts.get_language_safe("java"),
            parser=ts.create_parser("java"),
        )
    )
    parsed = parser.parse(source)
    parsed["repo_path"] = str(tmp_path)
    writer.add_repository_to_graph(tmp_path)
    writer.add_file_to_graph(parsed, tmp_path.name, {}, str(tmp_path))

    save_fn = next(f for f in parsed["functions"] if f["name"] == "saveItem")
    ping_fn = next(f for f in parsed["functions"] if f["name"] == "ping")

    # Exercise both transactional-only rows and endpoint-only rows without a transactional key
    writer.write_spring_endpoint_properties(
        [
            {
                "func_name": save_fn["name"],
                "path": str(source),
                "line_number": save_fn["line_number"],
                "http_method": None,
                "http_path": None,
                "transactional": True,
            },
            {
                "func_name": ping_fn["name"],
                "path": str(source),
                "line_number": ping_fn["line_number"],
                "http_method": "GET",
                "http_path": "/ping",
            },
        ]
    )

    toolkit = JavaToolkit()._init_with(finder)
    tx_methods = toolkit.find_transactional_methods()
    assert [r["name"] for r in tx_methods] == ["saveItem"]
    endpoints = find_java_spring_endpoints(finder, http_method="GET")
    assert [(r["handler"], r["path"]) for r in endpoints["endpoints"]] == [
        ("ping", "/ping")
    ]


def test_provides_bean_for_configuration_methods(graph, tmp_path):
    manager, writer, _ = graph
    repo_src = tmp_path / "OrderRepository.java"
    repo_src.write_text("""@Repository
public class OrderRepository {}

@Repository
public class PaymentRepository {}
""")
    cfg_src = tmp_path / "AppConfig.java"
    cfg_src.write_text("""@Configuration
public class AppConfig {
    @Bean
    public OrderRepository orderRepository() { return new OrderRepository(); }

    @Bean("customPaymentRepo")
    public PaymentRepository customBean() { return new PaymentRepository(); }

    @Bean
    public String appTitle() { return "demo"; }
}

@Service
public class NonConfigService {
    @Bean
    public OrderRepository ignoredBean() { return new OrderRepository(); }
}

@Configuration
public class OuterConfig {
    static class NestedNonConfig {
        @Bean
        public OrderRepository nestedIgnoredBean() { return new OrderRepository(); }
    }
}
""")
    ts = get_tree_sitter_manager()
    parser = JavaTreeSitterParser(
        SimpleNamespace(
            language_name="java",
            language=ts.get_language_safe("java"),
            parser=ts.create_parser("java"),
        )
    )
    writer.add_repository_to_graph(tmp_path)
    bean_batch = []
    for src in (repo_src, cfg_src):
        parsed = parser.parse(src)
        parsed["repo_path"] = str(tmp_path)
        writer.add_file_to_graph(parsed, tmp_path.name, {}, str(tmp_path))
        bean_batch.extend(parsed.get("spring_bean_provisions") or [])

    writer.write_spring_bean_links(bean_batch)

    with manager.get_driver().session() as session:
        rows = session.run("""
            MATCH (fn:Function)-[r:PROVIDES_BEAN]->(cls:Class)
            RETURN fn.name AS func, cls.name AS target, r.bean_name AS bean_name
            ORDER BY func
            """).data()

    assert rows == [
        {
            "func": "customBean",
            "target": "PaymentRepository",
            "bean_name": "customPaymentRepo",
        },
        {
            "func": "orderRepository",
            "target": "OrderRepository",
            "bean_name": "orderRepository",
        },
    ]


def test_ambiguous_autowired_interface_does_not_pick_arbitrary_bean(graph, tmp_path):
    manager, writer, _ = graph
    src = tmp_path / "Checkout.java"
    src.write_text("""public interface PaymentGateway { void pay(); }

@Service
public class StripeGateway implements PaymentGateway {
    public void pay() {}
}

@Service
public class PaypalGateway implements PaymentGateway {
    public void pay() {}
}

@Repository
public class OrderRepository {}

@Service
public class CheckoutService {
    @Autowired
    private PaymentGateway gateway;

    @Autowired
    private OrderRepository orderRepo;
}
""")
    ts = get_tree_sitter_manager()
    parser = JavaTreeSitterParser(
        SimpleNamespace(
            language_name="java",
            language=ts.get_language_safe("java"),
            parser=ts.create_parser("java"),
        )
    )
    parsed = parser.parse(src)
    parsed["repo_path"] = str(tmp_path)
    writer.add_repository_to_graph(tmp_path)
    writer.add_file_to_graph(parsed, tmp_path.name, {}, str(tmp_path))
    writer.write_spring_inject_links(parsed.get("spring_injections") or [])

    with manager.get_driver().session() as session:
        rows = session.run("""
            MATCH (src:Class)-[r:INJECTS]->(dst:Class)
            RETURN src.name AS injector, dst.name AS injected, r.field_name AS field_name
            ORDER BY injector, injected
            """).data()

    assert rows == [
        {
            "injector": "CheckoutService",
            "injected": "OrderRepository",
            "field_name": "orderRepo",
        },
    ]


def _index_java_files(writer, parser, repo_dir, files):
    writer.add_repository_to_graph(repo_dir)
    inject_batch = []
    bean_batch = []
    for src in files:
        parsed = parser.parse(src)
        parsed["repo_path"] = str(repo_dir)
        writer.add_file_to_graph(parsed, repo_dir.name, {}, str(repo_dir))
        inject_batch.extend(parsed.get("spring_injections") or [])
        bean_batch.extend(parsed.get("spring_bean_provisions") or [])
    writer.write_spring_inject_links(inject_batch, repo_path=str(repo_dir))
    writer.write_spring_bean_links(bean_batch, repo_path=str(repo_dir))


def test_spring_bean_and_injects_scoped_across_repos_and_packages(graph, tmp_path):
    manager, writer, _ = graph
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"

    def _write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    a_files = [
        _write(
            repo_a / "billing" / "PaymentService.java",
            "package com.acme.billing;\n@Service public class PaymentService {}\n",
        ),
        _write(
            repo_a / "legacy" / "PaymentService.java",
            "package com.acme.legacy;\n@Service public class PaymentService {}\n",
        ),
        _write(
            repo_a / "config" / "BillingConfig.java",
            """package com.acme.config;
@Configuration
public class BillingConfig {
    @Bean
    public com.acme.billing.PaymentService billingPaymentService() { return null; }
}
""",
        ),
        _write(
            repo_a / "config" / "LegacyConfig.java",
            """package com.acme.config;
import com.acme.legacy.PaymentService;
@Configuration
public class LegacyConfig {
    @Bean
    public PaymentService legacyPaymentService() { return null; }
}
""",
        ),
        _write(
            repo_a / "other" / "AmbiguousConfig.java",
            """package com.acme.other;
import com.acme.billing.*;
import com.acme.legacy.*;
@Configuration
public class AmbiguousConfig {
    @Bean
    public PaymentService ambiguousPaymentService() { return null; }
}
""",
        ),
        _write(
            repo_a / "other" / "UnimportedConfig.java",
            """package com.acme.other;
@Configuration
public class UnimportedConfig {
    @Bean
    public PaymentService unimportedPaymentService() { return null; }
}
""",
        ),
        _write(
            repo_a / "checkout" / "BillingCheckout.java",
            """package com.acme.checkout;
import com.acme.billing.PaymentService;
@Service
public class BillingCheckout {
    @Autowired
    private PaymentService billingSvc;
}
""",
        ),
        _write(
            repo_a / "checkout" / "QualifiedCheckout.java",
            """package com.acme.checkout;
@Service
public class QualifiedCheckout {
    @Autowired
    private com.acme.legacy.PaymentService legacySvc;
}
""",
        ),
        _write(
            repo_a / "checkout" / "AmbiguousCheckout.java",
            """package com.acme.checkout;
import com.acme.billing.*;
import com.acme.legacy.*;
@Service
public class AmbiguousCheckout {
    @Autowired
    private PaymentService ambiguousSvc;
}
""",
        ),
    ]

    b_files = [
        _write(
            repo_b / "billing" / "PaymentService.java",
            "package com.acme.billing;\n@Service public class PaymentService {}\n",
        ),
    ]

    ts = get_tree_sitter_manager()
    parser = JavaTreeSitterParser(
        SimpleNamespace(
            language_name="java",
            language=ts.get_language_safe("java"),
            parser=ts.create_parser("java"),
        )
    )
    _index_java_files(writer, parser, repo_a, a_files)
    _index_java_files(writer, parser, repo_b, b_files)

    with manager.get_driver().session() as session:
        bean_rows = session.run("""
            MATCH (fn:Function)-[r:PROVIDES_BEAN]->(cls:Class)
            OPTIONAL MATCH (f:File)-[:CONTAINS]->(cls)
            RETURN fn.name AS func, f.package_name AS pkg, cls.path AS target_path
            ORDER BY func
            """).data()
        inject_rows = session.run("""
            MATCH (src:Class)-[r:INJECTS]->(dst:Class)
            OPTIONAL MATCH (f:File)-[:CONTAINS]->(dst)
            RETURN src.name AS injector, f.package_name AS pkg, dst.path AS target_path
            ORDER BY injector
            """).data()

    assert bean_rows == [
        {
            "func": "billingPaymentService",
            "pkg": "com.acme.billing",
            "target_path": str(repo_a / "billing" / "PaymentService.java"),
        },
        {
            "func": "legacyPaymentService",
            "pkg": "com.acme.legacy",
            "target_path": str(repo_a / "legacy" / "PaymentService.java"),
        },
    ]
    assert inject_rows == [
        {
            "injector": "BillingCheckout",
            "pkg": "com.acme.billing",
            "target_path": str(repo_a / "billing" / "PaymentService.java"),
        },
        {
            "injector": "QualifiedCheckout",
            "pkg": "com.acme.legacy",
            "target_path": str(repo_a / "legacy" / "PaymentService.java"),
        },
    ]


def test_spring_provides_bean_and_injects_relate_parity(tmp_path):
    pytest.importorskip("relate")
    import importlib.util
    import json
    import subprocess
    import sys
    from codegraphcontext.core.database_relate import RelateDBManager

    if importlib.util.find_spec("kuzu") is None:
        pytest.skip("Kuzu reference backend is not installed")

    repo = tmp_path / "repo"
    (repo / "billing").mkdir(parents=True)
    (repo / "config").mkdir(parents=True)
    files = [
        repo / "billing" / "PaymentService.java",
        repo / "config" / "AppConfig.java",
    ]
    files[0].write_text(
        "package com.acme.billing;\n@Service public class PaymentService {}\n",
        encoding="utf-8",
    )
    files[1].write_text(
        """package com.acme.config;
import com.acme.billing.PaymentService;
@Configuration
public class AppConfig {
    @Autowired
    private PaymentService injected;
    @Bean
    public PaymentService provided() { return null; }
}
""",
        encoding="utf-8",
    )

    ts = get_tree_sitter_manager()
    parser = JavaTreeSitterParser(
        SimpleNamespace(
            language_name="java",
            language=ts.get_language_safe("java"),
            parser=ts.create_parser("java"),
        )
    )
    relate_mgr = RelateDBManager(str(tmp_path / "relate_db"))
    try:
        relate_writer = GraphWriter(relate_mgr.get_driver(), relate_mgr)
        _index_java_files(relate_writer, parser, repo, files)
        with relate_mgr.get_driver().session() as session:
            relate_snap = {
                "beans": session.run(
                    "MATCH (fn:Function)-[:PROVIDES_BEAN]->(c:Class) "
                    "RETURN fn.name AS method, c.name AS cls ORDER BY method"
                ).data(),
                "injects": session.run(
                    "MATCH (a:Class)-[:INJECTS]->(b:Class) "
                    "RETURN a.name AS src, b.name AS dst ORDER BY src"
                ).data(),
            }
    finally:
        relate_mgr.close_driver()

    script = """
import json, sys
from pathlib import Path
from types import SimpleNamespace
from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.languages.java import JavaTreeSitterParser
from codegraphcontext.utils.tree_sitter_manager import get_tree_sitter_manager
repo = Path(sys.argv[2])
files = [repo / "billing" / "PaymentService.java", repo / "config" / "AppConfig.java"]
ts = get_tree_sitter_manager()
parser = JavaTreeSitterParser(SimpleNamespace(language_name="java", language=ts.get_language_safe("java"), parser=ts.create_parser("java")))
mgr = KuzuDBManager(db_path=sys.argv[1])
try:
    w = GraphWriter(mgr.get_driver(), mgr)
    w.add_repository_to_graph(repo)
    inj, beans = [], []
    for src in files:
        p = parser.parse(src); p["repo_path"] = str(repo)
        w.add_file_to_graph(p, repo.name, {}, str(repo))
        inj.extend(p.get("spring_injections") or [])
        beans.extend(p.get("spring_bean_provisions") or [])
    w.write_spring_inject_links(inj, repo_path=str(repo))
    w.write_spring_bean_links(beans, repo_path=str(repo))
    with mgr.get_driver().session() as s:
        snap = {
            "beans": s.run("MATCH (fn:Function)-[:PROVIDES_BEAN]->(c:Class) RETURN fn.name AS method, c.name AS cls ORDER BY method").data(),
            "injects": s.run("MATCH (a:Class)-[:INJECTS]->(b:Class) RETURN a.name AS src, b.name AS dst ORDER BY src").data(),
        }
    print("SNAP:" + json.dumps(snap, sort_keys=True))
finally:
    mgr.close_driver()
"""
    res = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "kuzu_db"), str(repo)],
        env={**os.environ, "CGC_EMBEDDED_BUFFER_POOL_MB": "128"},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    kuzu_snap = json.loads(
        next(
            line.removeprefix("SNAP:")
            for line in res.stdout.splitlines()
            if line.startswith("SNAP:")
        )
    )
    assert relate_snap == kuzu_snap == {
        "beans": [{"method": "provided", "cls": "PaymentService"}],
        "injects": [{"src": "AppConfig", "dst": "PaymentService"}],
    }
