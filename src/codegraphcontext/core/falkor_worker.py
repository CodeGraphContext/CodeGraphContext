# src/codegraphcontext/core/falkor_worker.py
import sys
import os
import select
import time
import signal
import hashlib
from pathlib import Path
import logging
import socket

def is_port_in_use(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("falkor_worker")

# Global to handle shutdown
db_instance = None

def _shutdown_owned_database():
    global db_instance
    database, db_instance = db_instance, None
    if database is not None:
        try:
            database.execute_command("SAVE")
        except Exception as exc:
            logger.warning(f"Could not save FalkorDB before shutdown: {exc}")


def handle_signal(signum, frame):
    logger.info(f"Received signal {signum}. Stopping FalkorDB worker...")
    database = db_instance
    _shutdown_owned_database()
    # Our owner may be signalled together with us and still be connected, in
    # which case redislite would leave the server running with nobody to stop it.
    if database is not None:
        try:
            _stop_server(database)
        except Exception as exc:
            logger.warning(f"Could not stop FalkorDB before exiting: {exc}")
    sys.exit(0)

def _owner_exited() -> bool:
    """Return True once the CGC process that launched this worker is gone.

    The manager holds the write end of our stdin and never writes to it, so the
    pipe reaches EOF however that process ends, including SIGKILL.
    """
    if os.getenv("CGC_FALKOR_OWNER_PIPE") != "1":
        return False
    readable, _, _ = select.select([0], [], [], 0)
    return bool(readable) and os.read(0, 1) == b""


def _has_other_clients() -> bool:
    """Return True while another CGC process is connected to our server."""
    return len(db_instance.client.client_list()) > 1


def _stop_server(database):
    """Close our server and make sure it is gone, whoever is still connected."""
    server_pid = database.client.pid
    try:
        database.close()
    finally:
        # redislite counts clients again while closing and leaves the server
        # running if there are others. Nobody would be left to stop it later.
        if server_pid:
            try:
                os.kill(server_pid, signal.SIGTERM)
            except ProcessLookupError:
                pass


def _stop_orphaned_server():
    """Stop our server for good once its owner is gone."""
    global db_instance
    database, db_instance = db_instance, None
    _stop_server(database)


def get_falkordb_port(socket_path: str | None = None) -> int:
    """Return an explicit port or a stable port unique to a Unix socket path."""
    configured_port = os.getenv("FALKORDB_PORT")
    if configured_port:
        return int(configured_port)
    if socket_path:
        digest = hashlib.sha256(socket_path.encode("utf-8")).digest()
        return 20_000 + int.from_bytes(digest[:4], "big") % 20_000
    return 6379

def run_worker():

    db_path = os.getenv('FALKORDB_PATH')
    socket_path = os.getenv('FALKORDB_SOCKET_PATH')
    port = get_falkordb_port(socket_path)

    global db_instance
    
    # Get configuration from env
    if not db_path or not socket_path:
        logger.error("Missing configuration. FALKORDB_PATH and FALKORDB_SOCKET_PATH must be set.")
        sys.exit(1)

    if is_port_in_use("127.0.0.1", port):
        logger.warning(f"Port {port} already in use. Checking FalkorDB instance...")

        try:
            from falkordb import FalkorDB

            client = FalkorDB(unix_socket_path=socket_path)
            test_graph = client.select_graph("__cgc_health_check")
            test_graph.query("RETURN 1")

            logger.info("Valid FalkorDB already running. Exiting worker.")
            sys.exit(0)

        except Exception as e:
            logger.error(
                f"Port {port} is already occupied by another service and cannot be reused by FalkorDB. "
                f"Please stop the conflicting service or configure a different port. "
                f"Underlying error: {e}"
            )
            sys.exit(1)
        
    # Ensure dir exists
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    
    logger.info("Starting FalkorDB Lite worker...")
    logger.info(f"DB Path: {db_path}")
    logger.info(f"Socket: {socket_path}")
    
    try:
        import platform
        
        if platform.system() == "Windows":
            raise RuntimeError(
                "CodeGraphContext uses redislite/FalkorDB, which does not support Windows.\n"
                "Please run the project using WSL or Docker."
            )
        
        from redislite.falkordb_client import FalkorDB
        
        # Determine module path for frozen bundles
        server_config = {}
        if getattr(sys, 'frozen', False):
            mei_pass = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
            exe_dir  = os.path.dirname(sys.executable)
            
            # All known locations PyInstaller may extract falkordb.so to
            potential_paths = [
                # Standard redislite layout
                os.path.join(mei_pass, 'redislite', 'bin', 'falkordb.so'),
                # falkordblite scripts layout
                os.path.join(mei_pass, 'falkordblite.scripts', 'falkordb.so'),
                # Root of the bundle (add_binary with '.' target)
                os.path.join(mei_pass, 'falkordb.so'),
                # Alongside the executable itself
                os.path.join(exe_dir, 'falkordb.so'),
                # redislite data dir variant
                os.path.join(mei_pass, 'redislite', 'falkordb.so'),
                # falkordblite.libs (shared-lib bundle)
                os.path.join(mei_pass, 'falkordblite.libs', 'falkordb.so'),
            ]
            
            module_path = None
            for p in potential_paths:
                if os.path.exists(p):
                    module_path = p
                    break
            
            if module_path:
                logger.info(f"Using FalkorDB module from bundle: {module_path}")
                server_config['loadmodule'] = module_path
            else:
                logger.error(
                    "Could not find falkordb.so in the PyInstaller bundle. "
                    "Searched: " + str(potential_paths)
                )
                # Exit with a distinct code so the parent can detect FalkorDB is
                # unavailable in this environment and fall back to KùzuDB.
                sys.exit(2)

        # Start Embedded DB
        if os.path.exists(socket_path):
            try:
                os.remove(socket_path)
            except OSError:
                pass

        server_config.setdefault("port", str(port))
        db_instance = FalkorDB(db_path, unix_socket_path=socket_path, serverconfig=server_config)
        logger.info("FalkorDB Lite is running.")
        logger.info(f"Using FalkorDB port: {port}")
        
        # Validate that FalkorDB module actually loaded by running a GRAPH.QUERY
        try:
            test_graph = db_instance.select_graph('__cgc_health_check')
            test_graph.query('RETURN 1')
            logger.info("FalkorDB GRAPH.QUERY OK.")
        except Exception as health_err:
            err_str = str(health_err).lower()
            if 'graph.query' in err_str or 'unknown command' in err_str:
                logger.error(
                    f"FalkorDB module not loaded — GRAPH.QUERY unavailable: {health_err}. "
                    "The Redis server started but the FalkorDB .so module was not loaded."
                )
                sys.exit(2)  # same exit code: parent will fall back to KùzuDB
            else:
                logger.warning(f"FalkorDB health-check warning (non-fatal): {health_err}")
        
        # Keep alive loop. An owner that is killed never runs its shutdown hooks,
        # so stop once it is gone and nobody else is using the server.
        while not _owner_exited() or _has_other_clients():
            time.sleep(1)
        logger.info("Owner process exited. Stopping FalkorDB worker...")
        _stop_orphaned_server()

    except ImportError as e:
        logger.error(f"Failed to import redislite.falkordb_client: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    except Exception as e:
        logger.error(f"FalkorDB Worker Critical Failure: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    finally:
        # sys.exit(2) after a failed GRAPH.QUERY used to abandon a live Redis
        # daemon. Release only the server this worker actually constructed;
        # early returns connecting to an existing server never set db_instance.
        _shutdown_owned_database()

if __name__ == '__main__':
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    run_worker()
