"""Camera policy scoped to an Annotator command or a single GUI draw."""

from contextlib import contextmanager
from contextvars import ContextVar
import re


camera_fixed = ContextVar("review_camera_fixed", default=False)
# Keep quoted label text and command arguments intact in compound PyMOL lines.
_SEGMENTS = re.compile(r"""(?:[^;"'\\]|\\.|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')+""")
_CAMERA = re.compile(
    r"^\s*(?:_\s+)?(?:/?(?:pymol\.)?cmd\.)?"
    r"(?:zoom|center|orient|reset|set_view|origin|turn|move|clip|rock|window_zoom)"
    r"(?=\s|,|\(|$)", re.IGNORECASE,
)


def without_camera_commands(line):
    """Remove camera instructions while retaining display commands on the same line."""
    parts = _SEGMENTS.findall(line)
    kept = [part for part in parts if not _CAMERA.match(part)]
    return line if len(kept) == len(parts) else ";".join(kept).strip()


@contextmanager
def review_camera(api, locked):
    """Protect the latest manual view only while synchronous scene work runs."""
    if not locked or camera_fixed.get():
        yield
        return
    before = tuple(api.get_view())
    token = camera_fixed.set(True)
    try:
        yield
    finally:
        camera_fixed.reset(token)
        # Some native display commands implicitly reframe newly created objects.
        if tuple(api.get_view()) != before:
            api.set_view(before, animate=0)
