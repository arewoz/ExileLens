"""ExileLens — Path of Exile 2 build-value overlay for Windows."""

from exilelens._version import __version__

__all__ = ["SUPPORTED_POB_HEAD", "TESTED_POB_VERSION", "__version__"]

SUPPORTED_POB_HEAD = "9a094f80853e72e5ca4a71530363dd5ea478dcb0"
# The manifest.xml version of the PoB2 release at SUPPORTED_POB_HEAD. Informational only: it is shown when PoB fails to start
# so a player who just updated PoB learns that this ExileLens build was tested against another release. Update both together.
TESTED_POB_VERSION = "0.25.0"
