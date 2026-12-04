"""Platform policy for new installations and contexts.

Saved backend choices take precedence; this does not migrate existing stores.
"""

import platform


def default_database() -> str:
    """Use Relate on Windows and FalkorDB Lite on Linux/macOS."""
    return "relate" if platform.system() == "Windows" else "falkordb"
