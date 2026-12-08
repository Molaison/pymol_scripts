"""Pure, side-effect-free bundle manifest helpers (Layer 1, zero Qt)."""

from __future__ import annotations

import ntpath
import os

from pymolplugins.remote.ssh import is_ssh_path, parse_ssh_path


def bundle_table_name(raw):
    if not isinstance(raw, dict) or raw.get("mode") != "bundle":
        return ""
    name = raw.get("scores_file", "sum_scores.csv")
    if not isinstance(name, str) or not name.strip():
        return ""
    name = ntpath.normpath(name)
    return name if ntpath.basename(name) == name else ""


def bundle_matches_table(raw, table_path):
    source = parse_ssh_path(table_path).path if is_ssh_path(table_path) else table_path
    compare = ntpath.normcase if os.name == "nt" and not is_ssh_path(table_path) else str
    return compare(ntpath.basename(source)) == compare(bundle_table_name(raw))


__all__ = ["bundle_matches_table", "bundle_table_name"]
