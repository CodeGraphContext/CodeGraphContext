"""Platform policy for new installations and contexts.

Saved backend choices take precedence; this does not migrate existing stores.
"""

import platform
import sys


def default_database() -> str:
    """Use Relate on Windows or Python 3.10/3.11; FalkorDB Lite otherwise."""
    return "relate" if platform.system() == "Windows" or sys.version_info < (3, 12) else "falkordb"
