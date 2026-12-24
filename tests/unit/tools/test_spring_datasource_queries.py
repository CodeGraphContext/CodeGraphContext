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
