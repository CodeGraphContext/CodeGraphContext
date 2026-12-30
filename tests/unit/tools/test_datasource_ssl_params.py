"""#1094: SSL parameters reach the drivers with verification-on defaults."""
import ssl as ssl_mod
import sys
from unittest.mock import MagicMock, patch

import pytest


def test_mysql_connect_builds_verified_ssl_kwargs():
    from codegraphcontext.tools.datasources.mysql_ingester import _connect
    fake_pymysql = MagicMock()
    fake_pymysql.cursors.DictCursor = object
    with patch.dict(sys.modules, {"pymysql": fake_pymysql}):
        _connect("h", 3306, "u", "p", "db", ssl_verify=True, ssl_ca_certs="/ca.pem")
    kwargs = fake_pymysql.connect.call_args.kwargs
    assert kwargs["ssl"]["ca"] == "/ca.pem"
    assert kwargs["ssl"]["check_hostname"] is True
    assert kwargs["ssl"]["verify_mode"] == "REQUIRED"


def test_mysql_connect_omits_ssl_by_default():
    from codegraphcontext.tools.datasources.mysql_ingester import _connect
    fake_pymysql = MagicMock()
    fake_pymysql.cursors.DictCursor = object
    with patch.dict(sys.modules, {"pymysql": fake_pymysql}):
        _connect("h", 3306, "u", "p", "db")
    assert "ssl" not in fake_pymysql.connect.call_args.kwargs


@pytest.mark.parametrize("ca", [None, "/ca.pem"])
def test_connector_verifies_server_identity(ca):
    from codegraphcontext.tools.datasources.mysql_ingester import _connect

    mysql = MagicMock()
    with patch.dict(sys.modules, {"pymysql": None, "mysql": mysql, "mysql.connector": mysql.connector}):
        _connect("h", 3306, "u", "p", "db", ssl_verify=ca is None, ssl_ca_certs=ca)
    kwargs = mysql.connector.connect.call_args.kwargs
    assert kwargs["ssl_ca"] == ca
    assert kwargs["ssl_verify_cert"] is True
    assert kwargs["ssl_verify_identity"] is True


def test_pymysql_ca_alone_enables_tls_and_verification_errors_propagate():
    from codegraphcontext.tools.datasources.mysql_ingester import _connect

    pymysql, mysql = MagicMock(), MagicMock()
    pymysql.connect.side_effect = ssl_mod.SSLCertVerificationError("untrusted")
    with patch.dict(sys.modules, {"pymysql": pymysql, "mysql": mysql, "mysql.connector": mysql.connector}):
        with pytest.raises(ssl_mod.SSLCertVerificationError):
            _connect("h", 3306, "u", "p", "db", ssl_ca_certs="/ca.pem")
    assert pymysql.connect.call_args.kwargs["ssl"]["ca"] == "/ca.pem"
    mysql.connector.connect.assert_not_called()


def test_cassandra_ssl_context_requires_verification():
    from codegraphcontext.tools.datasources import cassandra_ingester

    cluster = MagicMock()
    drivers = {"cassandra": MagicMock(), "cassandra.cluster": cluster, "cassandra.auth": MagicMock()}
    with patch.dict(sys.modules, drivers):
        cassandra_ingester.ingest(hosts=["h"], port=9042, keyspace="k", ssl_verify=True)
        ctx = cluster.Cluster.call_args.kwargs["ssl_context"]
        assert ctx.verify_mode == ssl_mod.CERT_REQUIRED
        assert ctx.check_hostname is True

        with patch("ssl.create_default_context") as make_context:
            cassandra_ingester.ingest(hosts=["h"], port=9042, keyspace="k", ssl_ca_certs="/ca.pem")
            make_context.assert_called_once_with(cafile="/ca.pem")
            assert cluster.Cluster.call_args.kwargs["ssl_context"] is make_context.return_value


def test_cassandra_bad_ca_aborts_before_connecting(tmp_path):
    from codegraphcontext.tools.datasources import cassandra_ingester

    cluster = MagicMock()
    drivers = {"cassandra": MagicMock(), "cassandra.cluster": cluster, "cassandra.auth": MagicMock()}
    with patch.dict(sys.modules, drivers), pytest.raises(FileNotFoundError):
        cassandra_ingester.ingest(hosts=["h"], port=9042, keyspace="k",
                                  ssl_ca_certs=str(tmp_path / "missing.pem"))
    cluster.Cluster.assert_not_called()
