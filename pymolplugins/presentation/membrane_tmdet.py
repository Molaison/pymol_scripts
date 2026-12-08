"""Use an optional local TmDet installation to place a membrane in the input frame."""

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from .membrane import MembranePlacement


class TmDetUnavailable(RuntimeError):
    """Describe a solver startup failure and its recovery step."""

    def __init__(self, message, action, diagnostic=""):
        super().__init__(message)
        self.action = action
        self.diagnostic = diagnostic


# This runs on the same computer as PyMOL. It never stages inputs on a server.
_RUN_TMDET = """
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory

prefix = Path(os.environ.get('XDG_DATA_HOME') or (Path.home() / '.local' / 'share'))
prefix = prefix / 'pymolplugins' / 'tmdet-4.1.9'
binary = prefix / 'bin' / 'tmdet'
environment = prefix / 'tmdet.env'
ccd = prefix / 'data' / 'ccd' / 'Z' / 'Z' / 'ZZZ.cif'
if not (binary.is_file() and environment.is_file() and ccd.is_file()):
    sys.exit(127)

with TemporaryDirectory(prefix='pymol-tmdet-') as directory:
    source = Path(directory) / 'candidate.ent'
    output = Path(directory) / 'placement.xml'
    source.write_bytes(sys.stdin.buffer.read())
    result = subprocess.run([str(binary), '-e', str(environment), '-pi', str(source),
                             '-xo', str(output), '-r', '-xf3', '-nc'], cwd=directory,
                            capture_output=True, timeout=20)
    if result.returncode or not output.is_file():
        sys.stderr.buffer.write((result.stderr or result.stdout)[-1000:])
        sys.exit(result.returncode or 1)
    sys.stdout.buffer.write(output.read_bytes())
"""


def _local_runner():
    if os.name != "nt":
        return [sys.executable, "-c", _RUN_TMDET]
    wsl = shutil.which("wsl.exe")
    if wsl:
        return [wsl, "-d", "Debian", "-e", "python3", "-c", _RUN_TMDET]
    return []


def _parse_placement(xml):
    import numpy as np

    root = ElementTree.fromstring(xml)
    if root.get("TMP") == "no":
        return None
    membrane = root.find("{*}MEMBRANE")
    if root.get("TMP") != "yes" or membrane is None:
        raise ValueError("TmDet did not return a definite membrane classification")
    normal_node = membrane.find("{*}NORMAL")
    rows = [membrane.find("{*}TMATRIX/{*}ROW" + axis) for axis in "XYZ"]
    if normal_node is None or any(row is None for row in rows):
        raise ValueError("TmDet did not return a single planar membrane transform")
    axis = np.array([float(normal_node.attrib[key]) for key in "XYZ"])
    transform = np.array([[float(row.attrib[key]) for key in "XYZ"] for row in rows])
    translation = np.array([float(row.attrib["T"]) for row in rows])
    half_width = np.linalg.norm(axis)
    if (
        not 8 <= half_width <= 25
        or not np.all(np.isfinite(translation))
        or not np.allclose(transform @ transform.T, np.eye(3), atol=0.002)
    ):
        raise ValueError("TmDet returned an invalid planar membrane transform")
    # TmDet 4.1.9 applies the XML translation before the rotation.
    segments = tuple(
        (chain.get("CHAINID", ""), start, end)
        for chain in root.findall("{*}CHAIN")
        for region in chain.findall("{*}REGION")
        if region.get("type") in {"H", "B"}
        if (start := region.get("pdb_beg")) and (end := region.get("pdb_end"))
    )
    helical = root.findtext("{*}RAWRES/{*}TMTYPE", "").strip() == "Tm_Alpha"
    return MembranePlacement(
        -translation,
        transform.T @ axis / half_width,
        float(half_width),
        "TmDet 4.1.9",
        segments,
        helical,
    )


def _diagnostic_text(output):
    if output.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    else:
        encoding = "utf-16-le" if b"\x00" in output else "utf-8"
    return output.decode(encoding, errors="replace").strip()


def _failure_detail(result):
    details = [_diagnostic_text(output) for output in (result.stderr, result.stdout) if output]
    return "\n".join(filter(None, details))


def _windows_tmdet_home():
    if os.name != "nt":
        return None
    configured = os.environ.get("PYMOLPLUGINS_TMDET_HOME")
    if configured:
        return Path(configured).expanduser()
    local = os.environ.get("LOCALAPPDATA")
    if local:
        home = Path(local) / "PymolPlugins" / "tmdet-4.1.9"
        if home.is_dir():
            return home
    return None


def _run_windows_tmdet(pdb, home):
    binary = home / "bin" / "tmdet.exe"
    ccd = home / "data" / "ccd"
    if not (binary.is_file() and (ccd / "Z" / "Z" / "ZZZ.cif").is_file()):
        raise TmDetUnavailable(
            "Windows TmDet installation is incomplete",
            f"Check bin/tmdet.exe and data/ccd under {home}.",
        )
    with TemporaryDirectory(prefix="pymol-tmdet-") as directory:
        stage = Path(directory)
        (stage / "candidate.ent").write_bytes(pdb.encode("utf-8"))
        ccd_path = ccd.resolve().as_posix()
        (stage / "tmdet.env").write_text("TMDET_LOG_FILE=tmdet.log\n", encoding="utf-8")
        result = subprocess.run(
            [
                str(binary.resolve()),
                "-e",
                "tmdet.env",
                "-pi",
                "candidate.ent",
                "-xo",
                "placement.xml",
                "-r",
                "-xf3",
                "-nc",
            ],
            cwd=stage,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=24,
            env={**os.environ, "TMDET_CC_DIR": ccd_path, "TMDET_LOG_FILE": "tmdet.log"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        output = stage / "placement.xml"
        if result.returncode or not output.is_file():
            raise RuntimeError(
                _failure_detail(result)
                or f"Windows TmDet exited with code {result.returncode}"
            )
        return output.read_bytes()


@lru_cache(maxsize=8)
def tmdet_slab(pdb):
    """Return a slab or a negative classification from the installed solver."""
    native = _windows_tmdet_home()
    if native is not None:
        return _parse_placement(_run_windows_tmdet(pdb, native))
    runner = _local_runner()
    if not runner:
        raise TmDetUnavailable(
            "Local TmDet runner is unavailable",
            "Install the native Windows TmDet runtime, then retry Membrane.",
        )
    result = subprocess.run(
        runner,
        input=pdb.encode("utf-8"),
        capture_output=True,
        timeout=24,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode == 127:
        target = " in Debian WSL" if os.name == "nt" else ""
        raise TmDetUnavailable(
            "Local TmDet installation is incomplete",
            f"Check bin/tmdet, tmdet.env and the CCD data in the local TmDet installation{target}.",
        )
    if result.returncode:
        detail = _failure_detail(result)
        if os.name == "nt" and "0x80070422" in detail.lower():
            raise TmDetUnavailable(
                "WSL could not start (0x80070422)",
                "Open Windows Services, set WSL Service (WSLService) to Manual, start it, then retry Membrane.",
                detail,
            )
        raise RuntimeError(detail or f"Local TmDet exited with code {result.returncode}")
    return _parse_placement(result.stdout)
