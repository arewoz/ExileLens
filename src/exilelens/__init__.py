"""ExileLens — Path of Exile 2 build-value overlay for Windows."""

from exilelens._version import __version__

__all__ = ["SUPPORTED_POB_HEAD", "TESTED_POB_VERSION", "__version__"]

SUPPORTED_POB_HEAD = "97cb973f8a114d32010bc1a4195c170628771714"
# The manifest.xml version of the PoB2 release at SUPPORTED_POB_HEAD. Informational only: it is shown when PoB fails to start
# so a player who just updated PoB learns that this ExileLens build was tested against another release. Update both together.
TESTED_POB_VERSION = "0.23.1"
