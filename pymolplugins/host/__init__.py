"""Windows Host PyMOL bootstrap, command manifest, and diagnostics."""

import sys

# Bump when live toolkit objects cannot be reused across an update.
RELOAD_PROTOCOL = 3

# Legacy loaders skip their own source. This dependency-free package runs
# before host.plugin's dependencies, while reload can still roll back.
_loader = sys.modules.get(__name__ + ".hot_reload")
if getattr(_loader, "running", False) and getattr(_loader, "RELOAD_PROTOCOL", None) != RELOAD_PROTOCOL:
    raise RuntimeError(
        "PymolPlugins reload stopped: this update is incompatible with live toolkit "
        "objects in this session. Save your work and restart PyMOL to load the update."
    )
