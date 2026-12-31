"""The name a CALLS endpoint is matched by must be the name its node was stored under,
so nodes (ScipIndexParser) and edges (scip_pipeline) share one function.
"""

import pytest

from codegraphcontext.tools import scip_indexer
from codegraphcontext.tools.indexing import scip_pipeline

JAVA = "scip-java maven . . org/apache/commons/cli/Option#"


@pytest.mark.parametrize(
    "symbol, name",
    [
        (JAVA, "Option"),
        (JAVA + "getKey().", "getKey"),
        (JAVA + "setType(+1).", "setType"),
        (JAVA + "`<init>`().", "<init>"),
        (JAVA + "`<init>`(+2).", "<init>"),
        (JAVA + "UNINITIALIZED.", "UNINITIALIZED"),
        ("scip-python python . . reranker/rank().", "rank"),
        ("cxx . . $ Dog#speak(83f5f38750778ac8).", "speak"),
        ("scip-php composer project 1.0.0 Animal#", "Animal"),
    ],
)
def test_edge_and_node_names_agree(symbol: str, name: str) -> None:
    assert scip_pipeline.name_from_symbol(symbol) == name
    assert scip_indexer.ScipIndexParser()._name_from_symbol(symbol) == name
