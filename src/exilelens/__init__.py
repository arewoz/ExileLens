"""ExileLens — Path of Exile 2 build-value overlay for Windows."""

from exilelens._version import __version__

__all__ = ["SUPPORTED_POB_HEAD", "TESTED_POB_VERSION", "__version__"]

SUPPORTED_POB_HEAD = "3d6df1a6600976d50131baa5698e606f31e51db5"
# The manifest.xml version of the PoB2 release at SUPPORTED_POB_HEAD. Informational only: it is shown when PoB fails to start
# so a player who just updated PoB learns that this ExileLens build was tested against another release. Update both together.
TESTED_POB_VERSION = "0.26.0"
