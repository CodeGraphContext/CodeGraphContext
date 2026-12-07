"""A failed BINDS write must not be reported as successfully processed."""

from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.indexing.persistence.writer import GraphWriter


@pytest.mark.parametrize("message", [
    "Binder exception: Create rel r bound by multiple node labels is not supported.",
    "Binder exception: Cannot find property confidence_label for r.",
    "Cannot find a valid label for relationship BINDS.",
])
def test_binds_schema_errors_propagate(message):
    driver = MagicMock()
    driver.get_backend_type.return_value = "kuzudb"
    session = driver.session.return_value.__enter__.return_value
    session.run.side_effect = RuntimeError(message)

    with pytest.raises(RuntimeError, match="Binder exception|Cannot find"):
        GraphWriter(driver).write_binds_links([{
            "source_name": "Service", "source_path": "/repo/Types.kt",
            "target_name": "ServiceImpl", "target_path": "/repo/Types.kt",
        }])

    # All three pairs are in the schema; a wrong label with no matching node
    # returns no rows. An actual binder failure is not a reason to try again.
    assert session.run.call_count == 1
