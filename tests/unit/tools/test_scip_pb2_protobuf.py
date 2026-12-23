from pathlib import Path

from codegraphcontext.tools import scip_pb2


def test_scip_pb2_parses_fixture_with_modern_protobuf():
    fixture = Path(__file__).resolve().parents[2] / "fixtures" / "sample_projects" / "sample_project_typescript" / "dump.scip"
    index = scip_pb2.Index()
    index.ParseFromString(fixture.read_bytes())
    assert len(index.documents) > 0
