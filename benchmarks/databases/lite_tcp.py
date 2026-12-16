"""Benchmark-only TCP launcher for hosts that cannot create Unix sockets.

Uses the installed FalkorDB Lite binaries and CGC's production query wrapper.
Select explicitly with --lite-transport tcp; it is never an automatic fallback.
"""

from pathlib import Path
import socket
import subprocess
import time


class TCPManager:
    name = "FalkorDB Lite (benchmark TCP launcher)"

    def __init__(self, path):
        self.path = Path(path)
        self.server = self.client = self.driver = None
        self.log = None

    def get_backend_type(self):
        return "falkordb"

    def get_driver(self, graph_name=None):
        if self.driver is not None:
            return self.driver
        from falkordb import FalkorDB
        from redislite import configuration
        import redislite.client
        from codegraphcontext.core.database_falkordb import FalkorDBDriverWrapper

        self.path.mkdir(parents=True, exist_ok=True)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bound:
            bound.bind(("127.0.0.1", 0))
            port = bound.getsockname()[1]
        config = configuration.config(
            unixsocket=None,
            daemonize="no",
            bind="127.0.0.1",
            port=str(port),
            dbdir=str(self.path),
            dbfilename="graph.rdb",
            pidfile=str(self.path / "redis.pid"),
            logfile=str(self.path / "redis.log"),
        )
        config_path = self.path / "redis.conf"
        config_path.write_text(config, encoding="utf-8")
        self.log = (self.path / "launcher.log").open("w", encoding="utf-8")
        self.server = subprocess.Popen(
            [
                redislite.client.__redis_executable__,
                str(config_path),
                "--loadmodule",
                redislite.client.__falkordb_module__,
            ],
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.server.poll() is not None:
                raise RuntimeError(f"Lite TCP launcher exited {self.server.returncode}; see {self.path}")
            try:
                self.client = FalkorDB(host="127.0.0.1", port=port, socket_timeout=120)
                graph = self.client.select_graph(graph_name or "codegraph")
                graph.query("RETURN 1")
                self.driver = FalkorDBDriverWrapper(graph)
                return self.driver
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("Lite TCP launcher did not become ready")

    def close_driver(self):
        try:
            if self.client is not None:
                try:
                    self.client.connection.shutdown(save=True)
                except Exception:
                    pass  # A successful SHUTDOWN normally closes the connection.
            if self.server is not None:
                try:
                    self.server.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    self.server.terminate()
                    self.server.wait(timeout=10)
        finally:
            if self.client is not None:
                self.client.connection.close()
            if self.log is not None:
                self.log.close()
