"""Pure PyMOL command-template formatting and validation."""

from __future__ import annotations

from string import Formatter


STEP_FIELDS = {
    "object",
    "selection",
    "candidate",
    "file",
    "index",
    "count",
    "entry_id",
    "row_number",
}
BUCKET_FIELDS = STEP_FIELDS | {"label", "value"}


def format_commands(template, context):
    """Return numbered commands; reject incomplete or unknown placeholders."""
    values = dict(context)
    if "object" in values:
        values["selection"] = values["object"]
        values["candidate"] = values["object"]
    lines = []
    for number, raw in enumerate(str(template or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            for _, name, spec, conversion in Formatter().parse(line):
                if name is not None:
                    if name not in values:
                        raise ValueError(
                            "unknown placeholder {%s}; use {object} for the current structure"
                            % name
                        )
                    if spec or conversion:
                        raise ValueError("placeholders do not accept format specifications")
                    if name in {"object", "selection"} and not values[name]:
                        raise ValueError("no current structure for {%s}" % name)
            rendered = line.format(**values)
            if any(char in rendered for char in "\x00\r\n"):
                raise ValueError("a command must remain on one line")
        except ValueError as exc:
            raise ValueError("Command line %d: %s\n%s" % (number, exc, line)) from exc
        lines.append((number, rendered))
    return lines


def validate_commands(step, buckets, object_names=()):
    """Validate step and per-bucket command templates before execution."""
    format_commands(
        step,
        {name: "sa_current_structure" for name in STEP_FIELDS | set(object_names)},
    )
    for label, template in buckets.items():
        try:
            format_commands(
                template,
                {
                    name: "sa_current_structure"
                    for name in BUCKET_FIELDS | set(object_names)
                },
            )
        except ValueError as exc:
            raise ValueError("After annotation %r: %s" % (label, exc)) from exc


__all__ = [
    "BUCKET_FIELDS",
    "STEP_FIELDS",
    "format_commands",
    "validate_commands",
]
