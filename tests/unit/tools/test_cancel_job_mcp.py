import asyncio
import json
import threading

from codegraphcontext.core.jobs import JobManager, JobStatus
from codegraphcontext.server import MCPServer
from codegraphcontext.tools.handlers.management_handlers import cancel_job
from codegraphcontext.tool_definitions import TOOLS


def _server(job_manager=None):
    server = MCPServer.__new__(MCPServer)
    server.disabled_tools = set()
    server._context_note_pending = False
    server.job_manager = job_manager or JobManager()
    return server


def test_cancel_job_handler_pending():
    manager = JobManager()
    job_id = manager.create_job("/tmp/pending")

    result = cancel_job(manager, job_id=job_id)

    assert result["success"] is True
    assert result["job_id"] == job_id
    assert result["cancelled"] is True
    assert result["cancel_requested"] is True
    assert result["status"] == "cancelled"
    assert manager.get_job(job_id).status == JobStatus.CANCELLED
    json.dumps(result)


def test_cancel_job_handler_running():
    manager = JobManager()
    job_id = manager.create_job("/tmp/running")
    manager.begin_job(job_id)

    result = cancel_job(manager, job_id=job_id)

    assert result["success"] is True
    assert result["cancelled"] is True
    assert result["cancel_requested"] is True
    assert result["status"] == "running"
    assert manager.get_job(job_id).cancel_requested is True
    json.dumps(result)


def test_cancel_job_handler_unknown():
    manager = JobManager()

    result = cancel_job(manager, job_id="missing")

    assert result["success"] is True
    assert result["cancelled"] is False
    assert result["cancel_requested"] is False
    assert result["status"] == "not_found"
    assert "not found" in result["message"]


def test_cancel_job_handler_already_cancelled():
    manager = JobManager()
    job_id = manager.create_job("/tmp/cancelled")
    manager.cancel_job(job_id)

    result = cancel_job(manager, job_id=job_id)

    assert result["success"] is True
    assert result["cancelled"] is False
    assert result["cancel_requested"] is True
    assert result["status"] == "cancelled"
    assert "already been cancelled" in result["message"].lower()


def test_cancel_job_handler_completed():
    manager = JobManager()
    job_id = manager.create_job("/tmp/completed")
    manager.begin_job(job_id)
    manager.finish_job(job_id)

    result = cancel_job(manager, job_id=job_id)

    assert result["success"] is True
    assert result["cancelled"] is False
    assert result["cancel_requested"] is False
    assert result["status"] == "completed"


def test_cancel_job_handler_repeated():
    manager = JobManager()
    job_id = manager.create_job("/tmp/repeated")
    manager.begin_job(job_id)

    first = cancel_job(manager, job_id=job_id)
    second = cancel_job(manager, job_id=job_id)

    assert first["cancelled"] is True
    assert first["cancel_requested"] is True
    assert first["status"] == "running"
    assert second["cancelled"] is False
    assert second["cancel_requested"] is True
    assert second["status"] == "running"
    assert "already pending" in second["message"].lower()


def test_cancel_job_handler_missing_job_id():
    manager = JobManager()

    result = cancel_job(manager, job_id="")

    assert "error" in result
    assert "required" in result["error"].lower()


def test_cancel_job_handler_invalid_job_id_type():
    manager = JobManager()

    result = cancel_job(manager, job_id=123)

    assert "error" in result
    assert "required" in result["error"].lower()


def test_cancel_job_handler_unexpected_arguments_are_ignored_by_handler():
    manager = JobManager()
    job_id = manager.create_job("/tmp/extra")
    manager.begin_job(job_id)

    result = cancel_job(manager, job_id=job_id, extra=True)

    assert result["success"] is True
    assert result["cancelled"] is True
    assert result["job_id"] == job_id


def test_cancel_job_tool_registration_and_discoverability():
    assert "cancel_job" in TOOLS
    assert TOOLS["cancel_job"]["inputSchema"]["required"] == ["job_id"]
    assert TOOLS["cancel_job"]["inputSchema"]["properties"]["job_id"]["type"] == "string"


def test_cancel_job_mcp_invocation():
    manager = JobManager()
    job_id = manager.create_job("/tmp/mcp")
    server = _server(manager)

    response = asyncio.run(server.handle_tool_call("cancel_job", {"job_id": job_id}))

    assert response["success"] is True
    assert response["cancelled"] is True
    assert response["job_id"] == job_id
    assert response["status"] == "cancelled"


def test_cancel_job_disabled_tool():
    server = _server()
    server.disabled_tools = {"cancel_job"}

    response = asyncio.run(server.handle_tool_call("cancel_job", {"job_id": "abc"}))

    assert "disabled" in response["error"]


def test_cancel_job_race_preserves_lifecycle():
    manager = JobManager()
    job_id = manager.create_job("/tmp/race")
    manager.begin_job(job_id)

    assert cancel_job(manager, job_id=job_id)["cancelled"] is True
    manager.finish_job(job_id)
    manager.update_job(job_id, status=JobStatus.COMPLETED, processed_files=99)
    job = manager.get_job(job_id)
    assert job.status == JobStatus.CANCELLED
    assert job.processed_files == 0


def test_cancel_job_final_status_reporting():
    manager = JobManager()
    job_id = manager.create_job("/tmp/final")
    manager.begin_job(job_id)
    cancel_job(manager, job_id=job_id)
    manager.finish_job(job_id)

    job = manager.get_job(job_id)
    assert job.status == JobStatus.CANCELLED
    assert job.cancel_requested is True
    assert job.end_time is not None


def test_cancel_job_retry_after_lost_response_while_running():
    """Lost MCP response: retry observes pending cancellation, then final cancelled state."""
    manager = JobManager()
    job_id = manager.create_job("/tmp/lost-response")
    assert manager.begin_job(job_id) is True

    release = threading.Event()
    finished = threading.Event()

    def worker():
        release.wait(timeout=5)
        manager.finish_job(job_id)
        finished.set()

    t = threading.Thread(target=worker)
    t.start()
    try:
        first = cancel_job(manager, job_id=job_id)
        assert first["cancelled"] is True
        assert first["cancel_requested"] is True
        assert first["status"] == "running"

        second = cancel_job(manager, job_id=job_id)
        assert second["cancelled"] is False
        assert second["cancel_requested"] is True
        assert second["status"] == "running"
        assert "already pending" in second["message"].lower()

        release.set()
        assert finished.wait(timeout=5)
        t.join(timeout=5)

        final = manager.get_job(job_id)
        assert final.status == JobStatus.CANCELLED
        assert final.cancel_requested is True

        after = cancel_job(manager, job_id=job_id)
        assert after["cancelled"] is False
        assert after["cancel_requested"] is True
        assert after["status"] == "cancelled"
        assert "already been cancelled" in after["message"].lower()
    finally:
        release.set()
        t.join(timeout=5)
