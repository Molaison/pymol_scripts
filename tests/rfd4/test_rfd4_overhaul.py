"""Comprehensive automated test suite for the RFD4 PyMOL plugin overhaul."""

from __future__ import annotations

import gzip
import http.server
import json
import os
from pathlib import Path
import re
import socketserver
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from pymolplugins.rfd4.client import ApiClient, ApiError, EndpointPool, redact_secrets, sanitize_payload
from pymolplugins.rfd4.jobs import (
    BatchRun,
    JobManager,
    compute_fingerprint,
    plan_shards,
    suggest_next_seed,
)
from pymolplugins.rfd4.store import (
    ConditionPresetStore,
    RevisionTimeline,
    WorkspaceCacheStore,
    describe_edit_delta,
    diff_snapshots,
    extract_condition_snapshot,
    extract_preset_from_view,
    load_endpoint_pool,
    sanitize_batch_for_export,
    save_endpoint_pool,
)

SAMPLE_CIF = """data_demo
_cell.length_a 10.0
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_seq_id
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.auth_seq_id
_atom_site.auth_asym_id
_atom_site.pdbx_PDB_model_num
ATOM 1 N N ALA A 1 0.000 0.000 0.000 1.00 20.00 1 A 1
ATOM 2 C CA ALA A 1 1.458 0.000 0.000 1.00 20.00 1 A 1
ATOM 3 C C ALA A 1 2.009 1.420 0.000 1.00 20.00 1 A 1
ATOM 4 O O ALA A 1 1.251 2.390 0.000 1.00 20.00 1 A 1
ATOM 5 N N GLY B 1 5.000 0.000 0.000 1.00 20.00 1 B 1
ATOM 6 C CA GLY B 1 6.458 0.000 0.000 1.00 20.00 1 B 1
#
"""

SAMPLE_CIF_ALT = SAMPLE_CIF.replace("5.000 0.000 0.000", "5.500 0.000 0.000")


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class MockStudioServer:
    """Strict in-process mock RFD4 Studio Protocol-1/2 HTTP server with keep-alive, gzip, and fault injection."""

    def __init__(self, backend_ids=("gpu0", "gpu1"), support_batch=False, token="secret-tok"):
        self.backend_ids = list(backend_ids)
        self.support_batch = support_batch
        self.token = token
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str]] = []
        self.connection_ids: set[int] = set()
        self.sessions: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.redirect_target_url: str = "http://127.0.0.1:9999/evil"
        self.truncate_next_capabilities: bool = False
        self.drop_first_post_submit: bool = False
        self.accept_then_drop_next_post_submit: bool = False
        self.omit_design_indices: set[int] = set()
        self.short_design_count: int | None = None
        self.require_target_discard_once: bool = False
        self.discard_server_revision_override: int | None = None
        self.capabilities_delay: float = 0.0
        self.slow_headers_delay: float = 0.0
        self.slow_headers_count: int = 0
        self.truncate_next_error_status: int | None = None
        self.cancel_timeout: bool = False
        self.cancel_empty_response: bool = False
        self.cancel_accept_then_drop: bool = False
        self.drop_conditions_on_import: bool = False
        self.shift_coords_on_import: bool = False
        self.submit_delay: float = 0.0
        self.last_create_session_body: dict | None = None
        self.submit_barrier: threading.Barrier | None = None
        self.extra_job_warnings: list = []
        self.extra_job_progress: dict = {}
        self.extra_job_lineage: dict = {}
        self._server = None
        self._thread = None
        self.url = ""

    def start(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def _send_json(self, code: int, payload, use_gzip: bool = True):
                raw = json.dumps(payload).encode("utf-8")
                accept = self.headers.get("Accept-Encoding", "")
                if use_gzip and "gzip" in accept:
                    body = gzip.compress(raw)
                    self.send_response(code)
                    self.send_header("Content-Encoding", "gzip")
                else:
                    body = raw
                    self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                if not length:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def _check_auth(self):
                if parent.token:
                    auth = self.headers.get("Authorization", "")
                    if auth != f"Bearer {parent.token}":
                        self._send_json(401, {"detail": "unauthorized"}, use_gzip=False)
                        return False
                return True

            def do_GET(self):
                with parent.lock:
                    parent.requests.append(("GET", self.path))
                    parent.connection_ids.add(id(self.connection))
                if self.path == "/api/redirect-test":
                    self.send_response(302)
                    self.send_header("Location", parent.redirect_target_url)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if not self._check_auth():
                    return
                if self.path == "/api/slow-headers":
                    self.send_response(200)
                    for i in range(parent.slow_headers_count or 10):
                        time.sleep(parent.slow_headers_delay or 0.05)
                        self.send_header(f"X-Slow-{i}", "v")
                        self.wfile.flush()
                    body = b'{"ok": true}'
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/api/secret-error":
                    self._send_json(
                        500,
                        {
                            "detail": {
                                "message": f"failed for {parent.token}",
                                "access_token": "SECRET_NESTED_TOKEN",
                                "nested": {"api_key": "SECRET_KEY_2", "info": "ok"},
                            }
                        },
                        use_gzip=False,
                    )
                    return

                if self.path == "/api/truncated-error":
                    status = parent.truncate_next_error_status or 404
                    # Valid JSON prefix with mismatched Content-Length so only framing check catches truncation!
                    body = b'{"detail": {"code": "target_discard_confirmation_required", "revision": 1}}'
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body) + 40))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    self.close_connection = True
                    return

                if self.path == "/api/pymol/capabilities":
                    if parent.capabilities_delay > 0:
                        time.sleep(parent.capabilities_delay)
                    with parent.lock:
                        trunc = parent.truncate_next_capabilities
                        parent.truncate_next_capabilities = False
                    if trunc:
                        body = b'{"protocol": 1, "title": "cut'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body) + 50))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(body)
                        self.close_connection = True
                        return
                    self._send_json(
                        200,
                        {
                            "protocol": 2 if parent.support_batch else 1,
                            "title": "Mock RFD4 Studio",
                            "mode": "native",
                            "backend_ids": parent.backend_ids,
                            "default_backend": parent.backend_ids[0],
                            "backend_modes": {b: "native" for b in parent.backend_ids},
                            "features": ["candidate_rounds", "trajectories", "condition_assessment"],
                            "k_defaults": [16.0, 4.0],
                            "examples": [{"id": "partial_diffusion", "label": "Demo Partial"}],
                            "conditions": {
                                "sequence": {
                                    "kind": "mask",
                                    "category": "fix",
                                    "label": "序列固定",
                                    "scopes": ["atom", "residue", "chain"],
                                },
                                "coordinate": {
                                    "kind": "mask",
                                    "category": "fix",
                                    "label": "坐标固定",
                                    "scopes": ["atom", "residue", "chain"],
                                },
                                "hotspot": {
                                    "kind": "mask",
                                    "category": "interface",
                                    "label": "热点",
                                    "scopes": ["atom", "residue", "chain"],
                                },
                                "secondary_structure": {
                                    "kind": "enum",
                                    "category": "secondary_structure",
                                    "label": "二级结构",
                                    "values": {"HELIX": 1, "SHEET": 2, "LOOP": 3},
                                    "scopes": ["residue", "chain"],
                                },
                            },
                        },
                    )
                    return

                m = re.fullmatch(r"/api/pymol/sessions/([^/]+)/view", self.path)
                if m:
                    sid = m.group(1)
                    if sid not in parent.sessions:
                        self._send_json(404, {"detail": "session not found"})
                        return
                    self._send_json(200, parent._build_view(sid))
                    return

                m = re.fullmatch(r"/api/sessions/([^/]+)/cif", self.path)
                if m:
                    sid = m.group(1)
                    sess = parent.sessions.get(sid)
                    if not sess:
                        self._send_json(404, {"detail": "session not found"})
                        return
                    cif_text = sess.get("cif", SAMPLE_CIF)
                    if sess.get("conditions"):
                        cond_json = json.dumps(sess["conditions"], sort_keys=True)
                        cif_text = cif_text.rstrip() + f"\n# RFD4_CONDITIONS:{cond_json}\n"
                    raw = cif_text.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                m = re.fullmatch(r"/api/pymol/jobs/([^/]+)/results", self.path)
                if m:
                    jid = m.group(1)
                    job = parent.jobs.get(jid)
                    if not job:
                        self._send_json(404, {"detail": "job not found"})
                        return
                    self._send_json(
                        200,
                        {
                            "job_id": jid,
                            "status": job["status"],
                            "designs": job["designs"],
                            "warnings": [],
                        },
                    )
                    return

                m = re.fullmatch(r"/api/pymol/jobs/([^/]+)", self.path)
                if m:
                    jid = m.group(1)
                    job = parent.jobs.get(jid)
                    if not job:
                        self._send_json(404, {"detail": "job not found"})
                        return
                    with parent.lock:
                        job["polls"] += 1
                        if job["status"] in ("queued", "running") and job["polls"] >= 1:
                            job["status"] = "complete"
                    payload = {
                        "job_id": jid,
                        "status": job["status"],
                        "backend": job["backend"],
                        "samples": job["samples"],
                        "seed": job["seed"],
                        "input_session_id": job["session_id"],
                    }
                    if parent.extra_job_warnings:
                        payload["warnings"] = list(parent.extra_job_warnings)
                    if parent.extra_job_progress:
                        payload["progress"] = dict(parent.extra_job_progress)
                    if parent.extra_job_lineage:
                        payload["lineage"] = dict(parent.extra_job_lineage)
                    if job["status"] == "complete":
                        designs_out = [
                            None if idx in parent.omit_design_indices else cif
                            for idx, cif in enumerate(job["designs"])
                        ]
                        if parent.short_design_count is not None:
                            designs_out = designs_out[: parent.short_design_count]
                        payload["designs"] = designs_out
                    self._send_json(200, payload)
                    return

                self._send_json(404, {"detail": f"unknown GET {self.path}"})

            def do_POST(self):
                with parent.lock:
                    parent.requests.append(("POST", self.path))
                    parent.connection_ids.add(id(self.connection))
                if not self._check_auth():
                    return
                body = self._read_json()

                if self.path == "/api/pymol/sessions":
                    sid = "sess_" + uuid.uuid4().hex[:10]
                    raw_cif = body.get("cif") or SAMPLE_CIF
                    if parent.shift_coords_on_import:
                        raw_cif = raw_cif.replace("0.000 0.000 0.000", "9.000 0.000 0.000", 1)
                    parsed_conditions = {}
                    if not parent.drop_conditions_on_import:
                        for line in raw_cif.splitlines():
                            if line.startswith("# RFD4_CONDITIONS:"):
                                raw_map = json.loads(line.split("# RFD4_CONDITIONS:", 1)[1])
                                for cond_k, id_map in raw_map.items():
                                    parsed_conditions[cond_k] = {int(k): v for k, v in id_map.items()}
                    with parent.lock:
                        parent.last_create_session_body = dict(body)
                        parent.sessions[sid] = {
                            "name": body.get("name") or body.get("example_id") or "demo.cif",
                            "revision": 1,
                            "conditions": parsed_conditions,
                            "history": [],
                            "cif": raw_cif,
                        }
                    self._send_json(200, {"session_id": sid, "revision": 1})
                    return

                m = re.fullmatch(r"/api/pymol/sessions/([^/]+)/edit/batch", self.path)
                if m:
                    if not parent.support_batch:
                        self._send_json(404, {"detail": "batch unsupported"})
                        return
                    sid = m.group(1)
                    if sid not in parent.sessions:
                        self._send_json(404, {"detail": "session not found"})
                        return
                    req_rev = body.get("revision")
                    if req_rev is not None and int(req_rev) != parent.sessions[sid]["revision"]:
                        self._send_json(409, {"detail": "revision conflict"})
                        return
                    for item in body.get("operations", []):
                        parent._apply_edit(sid, item["operation"], item["payload"])
                    self._send_json(200, parent._build_view(sid))
                    return

                m = re.fullmatch(r"/api/pymol/sessions/([^/]+)/edit", self.path)
                if m:
                    sid = m.group(1)
                    if sid not in parent.sessions:
                        self._send_json(404, {"detail": "session not found"})
                        return
                    req_rev = body.get("revision")
                    cur_rev = parent.sessions[sid]["revision"]
                    if req_rev is not None and int(req_rev) != cur_rev:
                        self._send_json(409, {"detail": f"revision conflict: expected {cur_rev}, got {req_rev}"})
                        return
                    payload = body.get("payload", {})
                    if parent.require_target_discard_once and not payload.get("allow_target_discard"):
                        parent.require_target_discard_once = False
                        ret_rev = (
                            parent.discard_server_revision_override
                            if parent.discard_server_revision_override is not None
                            else cur_rev
                        )
                        parent.discard_server_revision_override = None
                        self._send_json(
                            409,
                            {
                                "detail": {
                                    "code": "target_discard_confirmation_required",
                                    "message": "将清除已有目标",
                                    "revision": ret_rev,
                                    "access_token": "SHOULD_STRIP_FROM_409",
                                }
                            },
                        )
                        return
                    parent._apply_edit(sid, body["operation"], payload)
                    rev = parent.sessions[sid]["revision"]
                    self._send_json(200, {"session_id": sid, "revision": rev, "structure": {"revision": rev}})
                    return

                if self.path == "/api/pymol/jobs":
                    with parent.lock:
                        should_drop = parent.drop_first_post_submit
                        parent.drop_first_post_submit = False
                        accept_then_drop = parent.accept_then_drop_next_post_submit
                        parent.accept_then_drop_next_post_submit = False
                        barrier = parent.submit_barrier
                        parent.submit_barrier = None
                    if barrier is not None:
                        try:
                            barrier.wait(timeout=3.0)
                        except threading.BrokenBarrierError:
                            pass
                    if should_drop:
                        # Abruptly drop socket without response to verify POST is NOT retried!
                        self.close_connection = True
                        self.connection.close()
                        return
                    if parent.submit_delay > 0:
                        time.sleep(parent.submit_delay)
                    sid = body.get("session_id")
                    if sid not in parent.sessions:
                        self._send_json(404, {"detail": "unknown session_id"})
                        return
                    # P2.9: Strictly REQUIRE production "revision" field on POST /api/pymol/jobs!
                    if "revision" not in body or body.get("revision") is None or isinstance(body.get("revision"), bool):
                        self._send_json(400, {"detail": "missing required integer field: revision"})
                        return
                    exp_rev = int(body["revision"])
                    cur_rev = parent.sessions[sid]["revision"]
                    if exp_rev != cur_rev:
                        self._send_json(409, {"detail": f"revision mismatch: {exp_rev} != {cur_rev}"})
                        return
                    jid = body["job_id"]
                    samples = int(body.get("options", {}).get("samples", 1))
                    seed = int(body.get("options", {}).get("seed", 42))
                    backend = body.get("options", {}).get("backend", parent.backend_ids[0])
                    with parent.lock:
                        parent.jobs[jid] = {
                            "job_id": jid,
                            "session_id": sid,
                            "status": "running",
                            "backend": backend,
                            "samples": samples,
                            "seed": seed,
                            "polls": 0,
                            "designs": [
                                SAMPLE_CIF.replace("data_demo", f"data_d{i}_s{seed}")
                                for i in range(samples)
                            ],
                        }
                    if accept_then_drop:
                        # Server accepted & stored the job, then socket dropped before client got HTTP reply!
                        self.close_connection = True
                        self.connection.close()
                        return
                    self._send_json(200, {"job_id": jid, "status": "running"})
                    return

                m = re.fullmatch(r"/api/pymol/jobs/([^/]+)/cancel", self.path)
                if m:
                    if parent.cancel_timeout:
                        self.close_connection = True
                        self.connection.close()
                        return
                    jid = m.group(1)
                    if jid not in parent.jobs:
                        self._send_json(404, {"detail": "job not found"})
                        return
                    parent.jobs[jid]["status"] = "cancelled"
                    if parent.cancel_accept_then_drop:
                        self.close_connection = True
                        self.connection.close()
                        return
                    if parent.cancel_empty_response:
                        self._send_json(200, {})
                        return
                    self._send_json(200, {"job_id": jid, "status": "cancelled"})
                    return

                m = re.fullmatch(r"/api/pymol/jobs/([^/]+)/candidates/(\d+)/fork", self.path)
                if m:
                    jid, cand_idx = m.group(1), int(m.group(2))
                    job = parent.jobs.get(jid)
                    if not job or not (0 <= cand_idx < len(job["designs"])):
                        self._send_json(404, {"detail": "candidate not found"})
                        return
                    new_sid = "fork_" + uuid.uuid4().hex[:8]
                    with parent.lock:
                        parent.sessions[new_sid] = {
                            "name": f"fork_{jid[:6]}_{cand_idx}",
                            "revision": 1,
                            "conditions": {},
                            "history": [],
                            "cif": job["designs"][cand_idx],
                        }
                    self._send_json(
                        200,
                        {
                            "session_id": new_sid,
                            "lineage": {"round": 2, "source_job": jid, "candidate_index": cand_idx},
                            "options": {"samples": job["samples"], "seed": job["seed"]},
                        },
                    )
                    return

                m = re.fullmatch(r"/api/sessions/([^/]+)/validate(?:\?.*)?", self.path)
                if m:
                    sid = m.group(1)
                    if sid not in parent.sessions:
                        self._send_json(404, {"detail": "session not found"})
                        return
                    self._send_json(200, {"issues": []})
                    return

                m = re.fullmatch(r"/api/sessions/([^/]+)/interactions/analyze", self.path)
                if m:
                    sid = m.group(1)
                    if sid not in parent.sessions:
                        self._send_json(404, {"detail": "session not found"})
                        return
                    self._send_json(200, {"pairs": [], "summary": {"total": 0}})
                    return

                self._send_json(404, {"detail": f"unknown POST {self.path}"})

        self._server = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def _apply_edit(self, sid: str, op: str, payload: dict):
        with self.lock:
            sess = self.sessions[sid]
            if op == "undo":
                if sess["history"]:
                    sess["conditions"] = sess["history"].pop()
                    sess["revision"] += 1
                return
            sess["history"].append({k: dict(v) for k, v in sess["conditions"].items()})
            if op == "conditions":
                cond = payload["condition"]
                indices = payload.get("atom_indices", [])
                enabled = payload.get("enabled", True)
                val = payload.get("value")
                bucket = sess["conditions"].setdefault(cond, {})
                for idx in indices:
                    if enabled:
                        bucket[idx] = True if val is None else val
                    else:
                        bucket.pop(idx, None)
                if not bucket:
                    sess["conditions"].pop(cond, None)
            sess["revision"] += 1

    def _build_view(self, sid: str) -> dict:
        with self.lock:
            sess = self.sessions[sid]
            annotations = []
            for cond, mapping in sess["conditions"].items():
                if not mapping:
                    continue
                by_val: dict = {}
                for idx, val in mapping.items():
                    by_val.setdefault(val, []).append(idx)
                values = [
                    {"value": val, "atom_indices": sorted(idxs), "count": len(idxs)}
                    for val, idxs in by_val.items()
                ]
                annotations.append(
                    {
                        "name": cond,
                        "label": cond,
                        "count": len(mapping),
                        "unit": "atoms",
                        "values": values,
                    }
                )
            return {
                "session_id": sid,
                "name": sess["name"],
                "revision": sess["revision"],
                "atom_ids": [1, 2, 3, 4, 5, 6],
                "cif": sess.get("cif", SAMPLE_CIF),
                "annotations": annotations,
                "structure": {
                    "atom_count": 6,
                    "chain_ids": ["A", "B"],
                    "revision": sess["revision"],
                    "condition_details": annotations,
                    "condition_editors": {"groups": {}, "centroids": {}, "restraints": []},
                    "segments": [],
                    "validation": [],
                },
            }

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class TestClientAndEndpointPool(unittest.TestCase):
    def setUp(self):
        self.s1 = MockStudioServer(backend_ids=("gpu0", "gpu1"), support_batch=False, token="tok-node-a").start()
        self.s2 = MockStudioServer(backend_ids=("gpu2", "gpu3"), support_batch=True, token="tok-node-b").start()

    def tearDown(self):
        self.s1.stop()
        self.s2.stop()

    def test_keepalive_gzip_and_redirect_never_hits_target(self):
        # Spin up a real redirect target server and verify ZERO requests reach it!
        self.s1.redirect_target_url = f"{self.s2.url}/api/pymol/capabilities"
        s2_hits_before = len(self.s2.requests)
        api = ApiClient(self.s1.url, token="tok-node-a")
        try:
            for _ in range(4):
                caps = api.capabilities()
                self.assertEqual(caps["backend_ids"], ["gpu0", "gpu1"])
            self.assertEqual(len(self.s1.connection_ids), 1)
            with self.assertRaises(ApiError) as ctx:
                api.request("GET", "/api/redirect-test")
            self.assertEqual(ctx.exception.status, 302)
            self.assertEqual(len(self.s2.requests), s2_hits_before)
        finally:
            api.close()

    def test_non_idempotent_post_never_retried_and_truncated_response_rejected(self):
        api = ApiClient(self.s1.url, token="tok-node-a")
        try:
            sid = api.create_session(example_id="partial_diffusion")["session_id"]
            # Truncated Content-Length MUST raise ApiError
            self.s1.truncate_next_capabilities = True
            with self.assertRaises(ApiError):
                api.capabilities()

            # P2.8: Truncated 4xx/5xx with valid JSON prefix MUST raise transport ApiError(status=None)!
            self.s1.truncate_next_error_status = 409
            with self.assertRaises(ApiError) as trunc_ctx:
                api.request("GET", "/api/truncated-error")
            self.assertIsNone(trunc_ctx.exception.status)

            # Dropped POST /api/pymol/jobs MUST NOT be retried!
            self.s1.drop_first_post_submit = True
            posts_before = sum(1 for m, p in self.s1.requests if m == "POST" and p == "/api/pymol/jobs")
            with self.assertRaises(ApiError):
                api.submit({"job_id": uuid.uuid4().hex, "session_id": sid, "revision": 1, "options": {"samples": 1}})
            posts_after = sum(1 for m, p in self.s1.requests if m == "POST" and p == "/api/pymol/jobs")
            self.assertEqual(posts_after - posts_before, 1)
        finally:
            api.close()

    def test_secret_redaction_closed_client_slow_headers_and_probe_race(self):
        redacted = redact_secrets("Auth failed Bearer super_secret_999 token=xyz", extra_tokens=("raw_tok_123",))
        self.assertNotIn("super_secret_999", redacted)
        self.assertNotIn("xyz", redacted)
        self.assertNotIn("raw_tok_123", redact_secrets("leaked raw_tok_123 here", extra_tokens=("raw_tok_123",)))

        # P1.2: Structured dict error detail MUST strip secret keys and redact known request token
        api = ApiClient(self.s1.url, token="tok-node-a")
        try:
            with self.assertRaises(ApiError) as err_ctx:
                api.request("GET", "/api/secret-error")
            detail_dump = json.dumps(err_ctx.exception.detail)
            self.assertNotIn("SECRET_NESTED_TOKEN", detail_dump)
            self.assertNotIn("SECRET_KEY_2", detail_dump)
            self.assertNotIn("tok-node-a", detail_dump)
            self.assertNotIn("tok-node-a", str(err_ctx.exception))

            # 409 detail keeps ONLY whitelisted {code, message, revision}
            sid = api.create_session(example_id="partial_diffusion")["session_id"]
            self.s1.require_target_discard_once = True
            with self.assertRaises(ApiError) as ctx409:
                api.edit(sid, 1, "conditions", {"condition": "sequence", "atom_indices": [0], "enabled": True})
            self.assertEqual(ctx409.exception.status, 409)
            self.assertEqual(set(ctx409.exception.detail.keys()), {"code", "message", "revision"})
            self.assertNotIn("SHOULD_STRIP_FROM_409", json.dumps(ctx409.exception.detail))
        finally:
            api.close()

        # P1.9: Closed ApiClient MUST refuse new requests without opening any socket!
        self.assertTrue(api.closed)
        reqs_before = len(self.s1.requests)
        with self.assertRaises(ApiError):
            api.capabilities()
        self.assertEqual(len(self.s1.requests), reqs_before)

        # P1.10: Slow HTTP headers MUST hit single absolute wall-clock deadline!
        self.s1.slow_headers_count = 12
        self.s1.slow_headers_delay = 0.05
        slow_api = ApiClient(self.s1.url, token="tok-node-a", timeout=0.18)
        try:
            t0 = time.monotonic()
            with self.assertRaises(ApiError):
                slow_api.request("GET", "/api/slow-headers")
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.42)
        finally:
            slow_api.close()

        # P1.8: Stale probe on closed pool OR older failing probe MUST NOT overwrite newer success!
        self.s2.capabilities_delay = 0.25
        pool = EndpointPool()
        pool.add_or_update(self.s2.url, token="tok-node-b", label="Slow", enabled=True)
        t = threading.Thread(target=pool.connect_endpoint, args=(self.s2.url,))
        t.start()
        time.sleep(0.05)
        pool.close_all()
        t.join(timeout=3.0)
        self.assertIsNone(pool.get_api(self.s2.url))

        # Probe race on same URL: probe1 starts slow & fails, probe2 succeeds first -> probe1 MUST NOT clear connected!
        self.s2.capabilities_delay = 0.22
        pool2 = EndpointPool()
        try:
            pool2.add_or_update(self.s2.url, token="wrong-tok", label="Race", enabled=True)
            t1 = threading.Thread(target=pool2.connect_endpoint, args=(self.s2.url,))
            t1.start()
            time.sleep(0.04)
            self.s2.capabilities_delay = 0.0
            pool2.add_or_update(self.s2.url, token="tok-node-b", label="Race", enabled=True)
            st2 = pool2.connect_endpoint(self.s2.url)
            self.assertTrue(st2.connected)
            t1.join(timeout=3.0)
            self.assertIsNotNone(pool2.get_api(self.s2.url))
            # Committed failure clears api & get_api returns None
            pool2.add_or_update(self.s2.url, token="bad-tok", label="Race", enabled=True)
            st_fail = pool2.connect_endpoint(self.s2.url)
            self.assertFalse(st_fail.connected)
            self.assertIsNone(st_fail.api)
            self.assertIsNone(pool2.get_api(self.s2.url))
        finally:
            pool2.close_all()

    def test_round3_transport_short_tokens_dns_deadline_and_truncated_404(self):
        import socket
        from pymolplugins.rfd4.client import _build_http_error, sanitize_payload
        from pymolplugins.rfd4.credentials import purge_all_legacy_token_files

        # P1.2: 3-char known token, dot-separated api.key, and 409 nested cookie/credential MUST be sanitized!
        short_tok = "abc"
        err_409 = _build_http_error(
            409,
            json.dumps({
                "detail": {
                    "code": "target_discard_confirmation_required",
                    "message": {"text": "token abc leaked", "cookie": "SID=123", "credential": "CRED_999"},
                    "revision": 2,
                }
            }).encode("utf-8"),
            None,
            extra_tokens=(short_tok,),
        )
        dump_409 = json.dumps(err_409.detail)
        for forbidden in ("SID=123", "CRED_999", "cookie", "credential", " abc "):
            self.assertNotIn(forbidden, dump_409)
        sanitized_dot = sanitize_payload(
            {"nested": {"api.key": "DOT_SECRET", "note": "short abc token"}},
            extra_tokens=(short_tok,),
        )
        self.assertNotIn("DOT_SECRET", json.dumps(sanitized_dot))
        self.assertNotIn("abc", json.dumps(sanitized_dot))

        # P1.3: purge_all_legacy_token_files purges ALL .bin files and reports OSError instead of swallowing
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir = Path(tmp)
            f1 = fake_dir / "old1.bin"
            f2 = fake_dir / "old2.bin"
            f1.write_bytes(b"secret")
            f2.write_bytes(b"secret")
            with patch("pymolplugins.rfd4.credentials.credentials_dir", return_value=fake_dir):
                errs = purge_all_legacy_token_files()
                self.assertEqual(errs, [])
                self.assertFalse(f1.exists())
                self.assertFalse(f2.exists())
                f3 = fake_dir / "locked.bin"
                f3.write_bytes(b"locked")
                with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
                    errs2 = purge_all_legacy_token_files()
                    self.assertTrue(errs2)

        # P1.4: Blocking DNS MUST obey single absolute wall-clock deadline!
        orig_getaddrinfo = socket.getaddrinfo
        def slow_dns(*args, **kwargs):
            time.sleep(0.25)
            return orig_getaddrinfo(*args, **kwargs)

        dns_api = ApiClient("http://127.0.0.1:17862", token="", timeout=0.05)
        try:
            with patch("socket.getaddrinfo", side_effect=slow_dns):
                t0 = time.monotonic()
                with self.assertRaises(ApiError):
                    dns_api.request("GET", "/api/pymol/capabilities")
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.18)
        finally:
            dns_api.close()

        # P1.5: Truncated 404 (missing header blank line, chunked missing final CRLF, truncated gzip) -> status=None!
        def serve_raw_once(raw_bytes: bytes) -> str:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]
            srv.listen(1)

            def _worker():
                try:
                    conn, _ = srv.accept()
                    conn.settimeout(1.0)
                    try:
                        conn.recv(4096)
                    except OSError:
                        pass
                    conn.sendall(raw_bytes)
                    conn.close()
                finally:
                    srv.close()

            threading.Thread(target=_worker, daemon=True).start()
            return f"http://127.0.0.1:{port}"

        gz_full = gzip.compress(b'{"detail":"missing"}')
        cases = [
            b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n",  # missing header terminating blank line
            b"HTTP/1.1 404 Not Found\r\nTransfer-Encoding: chunked\r\n\r\n4\r\ntest\r\n0\r\n",  # missing chunk trailer CRLF
            (
                b"HTTP/1.1 404 Not Found\r\nContent-Encoding: gzip\r\nContent-Length: "
                + str(len(gz_full) - 4).encode("ascii")
                + b"\r\n\r\n"
                + gz_full[:-4]
            ),  # truncated gzip trailer
        ]
        for raw_resp in cases:
            raw_url = serve_raw_once(raw_resp)
            c = ApiClient(raw_url, timeout=2.0)
            try:
                with self.assertRaises(ApiError) as ctx:
                    c.request("GET", "/api/pymol/jobs/deadbeef")
                self.assertIsNone(ctx.exception.status)
            finally:
                c.close()

    def test_edit_batch_protocol2_and_protocol1_fallback(self):
        api_p1 = ApiClient(self.s1.url, token="tok-node-a")
        api_p2 = ApiClient(self.s2.url, token="tok-node-b")
        try:
            sid1 = api_p1.create_session(example_id="partial_diffusion")["session_id"]
            ops = [
                ("conditions", {"condition": "rfd4_fix_sequence", "atom_indices": [0, 1], "enabled": True}),
                ("conditions", {"condition": "rfd4_hotspot", "atom_indices": [4, 5], "enabled": True}),
            ]
            res1 = api_p1.edit_batch(sid1, 1, ops)
            self.assertEqual(res1["revision"], 3)
            self.assertFalse(api_p1._batch_edit_supported)
            batch_hits_before = sum(1 for _, p in self.s1.requests if p.endswith("/edit/batch"))
            api_p1.edit_batch(sid1, 3, ops[:1])
            batch_hits_after = sum(1 for _, p in self.s1.requests if p.endswith("/edit/batch"))
            self.assertEqual(batch_hits_before, batch_hits_after)

            sid2 = api_p2.create_session(example_id="partial_diffusion")["session_id"]
            res2 = api_p2.edit_batch(sid2, 1, ops)
            self.assertEqual(res2["revision"], 3)
            self.assertTrue(api_p2._batch_edit_supported)
        finally:
            api_p1.close()
            api_p2.close()

    def test_endpoint_pool_parallel_connect_and_token_free_serialization(self):
        pool = EndpointPool()
        pool.add_or_update(self.s1.url, token="tok-node-a", label="Node-A", enabled=True)
        pool.add_or_update(self.s2.url, token="tok-node-b", label="Node-B", enabled=True)
        pool.set_primary(self.s1.url)
        try:
            states = pool.connect_all()
            self.assertEqual(len(states), 2)
            self.assertTrue(all(s.connected for s in states.values()))
            targets = pool.all_targets()
            self.assertEqual(len(targets), 4)
            serialized = pool.serialize_configs()
            self.assertEqual(len(serialized), 2)
            for item in serialized:
                self.assertNotIn("token", item)
                self.assertNotIn("tok-node-a", json.dumps(item))
                self.assertNotIn("tok-node-b", json.dumps(item))
        finally:
            pool.close_all()


class TestJobManagerMultiGpuSharding(unittest.TestCase):
    def setUp(self):
        self.s1 = MockStudioServer(backend_ids=("gpu0", "gpu1"), token="tok-node-a").start()
        self.s2 = MockStudioServer(backend_ids=("gpu2", "gpu3"), token="tok-node-b").start()
        self.pool = EndpointPool()
        self.pool.add_or_update(self.s1.url, token="tok-node-a", label="Primary", enabled=True)
        self.pool.add_or_update(self.s2.url, token="tok-node-b", label="Secondary", enabled=True)
        self.pool.set_primary(self.s1.url)
        self.pool.connect_all()

    def tearDown(self):
        self.pool.close_all()
        self.s1.stop()
        self.s2.stop()

    def test_fingerprint_sharding_and_parallel_execution(self):
        targets_2 = [(self.s1.url, "gpu0"), (self.s1.url, "gpu1")]
        targets_4 = [(ep, bk) for ep, bk, _ in self.pool.all_targets()]
        opts_a = {"backend": "gpu0", "thinking": "medium", "samples": 6, "seed": 42}
        opts_c = {"backend": "gpu0", "thinking": "medium", "samples": 6, "seed": 48}
        # Fingerprint incorporates actual shard plan!
        self.assertNotEqual(
            compute_fingerprint("s1", 2, opts_a, targets=targets_2),
            compute_fingerprint("s1", 2, opts_a, targets=targets_4),
        )
        self.assertNotEqual(
            compute_fingerprint("s1", 2, opts_a, targets=targets_4),
            compute_fingerprint("s1", 2, opts_c, targets=targets_4),
        )
        self.assertEqual(suggest_next_seed(42, 6), 48)

        plans = plan_shards(10, 100, targets_4, max_per_shard=4)
        self.assertEqual(sum(p["sample_count"] for p in plans), 10)
        self.assertEqual(len({p["seed"] for p in plans}), len(plans))
        self.assertEqual(len({(p["endpoint_url"], p["backend_id"]) for p in plans}), 4)

        mgr = JobManager()
        primary_api = self.pool.primary_api
        sid = primary_api.create_session(example_id="partial_diffusion")["session_id"]

        batch = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options=opts_a,
            targets=targets_4,
            input_endpoint_url=self.s1.url,
        )
        self.assertIsNotNone(mgr.find_duplicate(batch.fingerprint))
        self.assertEqual(batch.total_samples, 6)
        self.assertEqual(len(batch.shards), 4)

        submit_events = mgr.submit_batch_sync(
            batch,
            api_resolver=self.pool.get_api,
            input_cif_snapshot=SAMPLE_CIF,
            primary_endpoint_url=self.s1.url,
        )
        self.assertEqual(len(submit_events), 4)
        self.assertTrue(all(ev["status"] == "running" for ev in submit_events))
        # Secondary endpoint received exactly ONE create_session for both gpu2 & gpu3 shards
        s2_creates = sum(1 for m, p in self.s2.requests if m == "POST" and p == "/api/pymol/sessions")
        self.assertEqual(s2_creates, 1)

        poll_events = mgr.poll_active_sync(self.pool.get_api)
        self.assertEqual(sum(1 for e in poll_events if e["type"] == "shard_complete"), 4)
        self.assertEqual(batch.status, "complete")
        self.assertEqual(batch.completed_samples, 6)
        self.assertEqual(len(batch.all_candidates()), 6)

        exported = mgr.export_batches(include_cifs=False)
        mgr2 = JobManager()
        mgr2.load_batches(exported)
        self.assertIn(batch.batch_id, mgr2.batches)
        self.assertEqual(mgr2.batches[batch.batch_id].input_endpoint_url, self.s1.url)

    def test_candidate_index_preserved_when_design_missing_and_cancel_timeout_honest(self):
        mgr = JobManager()
        primary_api = self.pool.primary_api
        sid = primary_api.create_session(example_id="partial_diffusion")["session_id"]

        # Omit index 0 on server: index 1 MUST stay candidate_index=1 (never shift to 0!)
        self.s1.omit_design_indices = {0}
        batch = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options={"thinking": "medium", "samples": 2, "seed": 10},
            targets=[(self.s1.url, "gpu0")],
            input_endpoint_url=self.s1.url,
        )
        mgr.submit_batch_sync(batch, api_resolver=self.pool.get_api, primary_endpoint_url=self.s1.url)
        mgr.poll_active_sync(self.pool.get_api)
        shard = batch.shards[0]
        self.assertEqual(shard.missing_indices(), [0])
        cands = batch.all_candidates()
        self.assertEqual(len(cands), 2)
        self.assertEqual(cands[0]["candidate_index"], 0)
        self.assertTrue(cands[0]["missing"])
        self.assertIsNone(cands[0]["cif"])
        self.assertEqual(cands[1]["candidate_index"], 1)
        self.assertFalse(cands[1]["missing"])
        self.assertIsNotNone(cands[1]["cif"])

        # Cancel failure on network timeout MUST NOT falsely mark submitted shard as "cancelled"
        batch2 = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options={"thinking": "medium", "samples": 1, "seed": 99},
            targets=[(self.s1.url, "gpu0")],
            input_endpoint_url=self.s1.url,
        )
        mgr.submit_batch_sync(batch2, api_resolver=self.pool.get_api, primary_endpoint_url=self.s1.url)
        self.s1.cancel_timeout = True
        events = mgr.cancel_batch_sync(batch2.batch_id, self.pool.get_api)
        self.assertNotEqual(batch2.shards[0].status, "cancelled")
        self.assertTrue(any(ev.get("error") for ev in events))
        self.assertTrue(all(not ev.get("confirmed") for ev in events))

    def test_round2_jobs_races_cancel_after_drop_short_designs_and_secondary_equivalence(self):
        mgr = JobManager()
        primary_api = self.pool.primary_api
        sid = primary_api.create_session(example_id="partial_diffusion")["session_id"]
        primary_api.edit(sid, 1, "conditions", {"condition": "sequence", "atom_indices": [0, 1], "enabled": True})
        expected_view = primary_api.view(sid)
        cif_snap = primary_api.cif(sid)

        # P1.3: Freshly created pending shard (recovered_pending=False) MUST NOT be marked stale by poll_active_sync!
        b_race = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=2,
            round_number=1,
            options={"thinking": "medium", "samples": 1, "seed": 201},
            targets=[(self.s1.url, "gpu0")],
            input_endpoint_url=self.s1.url,
        )
        self.assertFalse(b_race.shards[0].recovered_pending)
        poll_before = mgr.poll_active_sync(self.pool.get_api)
        self.assertEqual(poll_before, [])
        self.assertEqual(b_race.shards[0].status, "pending")

        # P1.4: Cancel requested during in-flight POST where server accepts job then drops socket -> cancel MUST execute!
        barrier = threading.Barrier(2)
        self.s1.submit_barrier = barrier
        self.s1.accept_then_drop_next_post_submit = True
        t_sub = threading.Thread(
            target=mgr.submit_batch_sync,
            args=(b_race,),
            kwargs={"api_resolver": self.pool.get_api, "primary_endpoint_url": self.s1.url},
        )
        t_sub.start()
        barrier.wait(timeout=3.0)
        mgr.cancel_batch_sync(b_race.batch_id, self.pool.get_api)
        t_sub.join(timeout=5.0)
        # Poll if needed to consume pending cancel
        if b_race.shards[0].status != "cancelled":
            mgr.poll_active_sync(self.pool.get_api)
        cancel_posts = [p for m, p in self.s1.requests if m == "POST" and p == f"/api/pymol/jobs/{b_race.shards[0].job_id}/cancel"]
        self.assertGreaterEqual(len(cancel_posts), 1)
        self.assertEqual(b_race.shards[0].status, "cancelled")
        self.assertTrue(b_race.shards[0].cancel_confirmed)

        # P1.7 + P1.2 + P3.1: Short completed designs array MUST NOT shrink expected_designs; secrets sanitized; 1-based display_index
        self.s1.short_design_count = 1
        self.s1.extra_job_warnings = ["warn with tok-node-a and Bearer SECRET_WARN"]
        self.s1.extra_job_progress = {"step": 5, "access_token": "SECRET_PROG"}
        self.s1.extra_job_lineage = {"round": 1, "api_key": "SECRET_LIN"}
        b_short = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=2,
            round_number=1,
            options={"thinking": "medium", "samples": 3, "seed": 301},
            targets=[(self.s1.url, "gpu0")],
            input_endpoint_url=self.s1.url,
        )
        mgr.submit_batch_sync(b_short, api_resolver=self.pool.get_api, primary_endpoint_url=self.s1.url)
        evs = mgr.poll_active_sync(self.pool.get_api)
        sh = b_short.shards[0]
        self.assertEqual(sh.expected_designs, 3)
        self.assertEqual(sh.missing_indices(), [1, 2])
        self.assertTrue(any(ev.get("new_candidates") for ev in evs))
        # P3.1: 1-based display_index & global_index
        cands = b_short.all_candidates()
        self.assertEqual(cands[0]["display_index"], 1)
        self.assertEqual(cands[0]["global_index"], 1)
        self.assertEqual(cands[0]["candidate_index"], 0)
        # P1.2: Zero secret leakage in JobShard state & exported batch dict
        exported_dump = json.dumps(sanitize_batch_for_export(b_short.to_dict(include_cifs=False), extra_tokens=("tok-node-a",)))
        for leaked in ("tok-node-a", "SECRET_WARN", "SECRET_PROG", "SECRET_LIN"):
            self.assertNotIn(leaked, exported_dump)
        self.s1.short_design_count = None
        self.s1.extra_job_warnings = []
        self.s1.extra_job_progress = {}
        self.s1.extra_job_lineage = {}

        # P1.3: recover_job_sync rescues a locally misclassified terminal "stale" shard!
        sh.status = "stale"
        _, recovered_sh = mgr.recover_job_sync(primary_api, sh.job_id)
        self.assertEqual(recovered_sh.status, "complete")

        # P1.6: Secondary endpoint receives NO parse_options AND divergent secondary view fails ONLY secondary shard!
        self.s2.drop_conditions_on_import = True
        b_div = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=2,
            round_number=1,
            options={"thinking": "medium", "samples": 2, "seed": 401},
            targets=[(self.s1.url, "gpu0"), (self.s2.url, "gpu2")],
            input_endpoint_url=self.s1.url,
        )
        div_evs = mgr.submit_batch_sync(
            b_div,
            api_resolver=self.pool.get_api,
            input_cif_snapshot=cif_snap,
            expected_view=expected_view,
            primary_endpoint_url=self.s1.url,
        )
        self.assertIsNotNone(self.s2.last_create_session_body)
        self.assertNotIn("parse_options", self.s2.last_create_session_body)
        by_ep = {ev["endpoint_url"]: ev["status"] for ev in div_evs}
        self.assertEqual(by_ep[self.s1.url], "running")
        self.assertEqual(by_ep[self.s2.url], "failed")
        self.s2.drop_conditions_on_import = False

    def test_round3_jobs_cancel_persistence_equivalence_empty_designs_recover_and_stable_slots(self):
        primary_api = self.pool.get_api(self.s1.url)
        sid = primary_api.create_session(example_id="partial_diffusion")["session_id"]
        expected_view = primary_api.view(sid)
        cif_snap = primary_api.cif(sid)

        mgr = JobManager()
        # P1.6a: Empty {} cancel response MUST NOT set confirmed=True or status='cancelled'
        self.s1.cancel_empty_response = True
        b_cancel = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options={"thinking": "medium", "samples": 1, "seed": 501},
            targets=[(self.s1.url, "gpu0")],
            input_endpoint_url=self.s1.url,
        )
        mgr.submit_batch_sync(b_cancel, api_resolver=self.pool.get_api, primary_endpoint_url=self.s1.url)
        cevs = mgr.cancel_batch_sync(b_cancel.batch_id, self.pool.get_api)
        self.assertFalse(cevs[0].get("confirmed"))
        self.assertNotEqual(b_cancel.shards[0].status, "cancelled")
        self.s1.cancel_empty_response = False

        # P1.6b: Subsequent poll verifies via GET instead of blindly re-POSTing cancel!
        cancel_posts_before = sum(1 for m, p in self.s1.requests if m == "POST" and p.endswith("/cancel"))
        pevs = mgr.poll_active_sync(self.pool.get_api)
        cancel_posts_after = sum(1 for m, p in self.s1.requests if m == "POST" and p.endswith("/cancel"))
        self.assertEqual(cancel_posts_after, cancel_posts_before)
        self.assertEqual(b_cancel.shards[0].status, "cancelled")
        self.assertTrue(b_cancel.shards[0].cancel_confirmed)

        # P1.8: Shifted coordinates on secondary endpoint MUST fail secondary shard even with identical counts/chains/atom_ids!
        self.s2.shift_coords_on_import = True
        b_shift = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options={"thinking": "medium", "samples": 2, "seed": 510},
            targets=[(self.s1.url, "gpu0"), (self.s2.url, "gpu2")],
            input_endpoint_url=self.s1.url,
        )
        shift_evs = mgr.submit_batch_sync(
            b_shift,
            api_resolver=self.pool.get_api,
            input_cif_snapshot=cif_snap,
            expected_view=expected_view,
            primary_endpoint_url=self.s1.url,
        )
        by_ep = {e["endpoint_url"]: e["status"] for e in shift_evs}
        self.assertEqual(by_ep[self.s1.url], "running")
        self.assertEqual(by_ep[self.s2.url], "failed")
        self.s2.shift_coords_on_import = False

        # P1.7: Fast shard triggers on_shard_events BEFORE slow shard finishes!
        self.s2.submit_delay = 0.25
        callback_order = []
        b_fast = mgr.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options={"thinking": "medium", "samples": 2, "seed": 520},
            targets=[(self.s1.url, "gpu0"), (self.s2.url, "gpu2")],
            input_endpoint_url=self.s1.url,
        )
        mgr.submit_batch_sync(
            b_fast,
            api_resolver=self.pool.get_api,
            input_cif_snapshot=cif_snap,
            expected_view=expected_view,
            primary_endpoint_url=self.s1.url,
            on_shard_events=lambda evs: callback_order.append((time.monotonic(), evs[0]["endpoint_url"])),
        )
        self.s2.submit_delay = 0.0
        self.assertEqual([ep for _, ep in callback_order], [self.s1.url, self.s2.url])
        self.assertGreater(callback_order[1][0] - callback_order[0][0], 0.1)

        # P1.9: Empty designs: [] on first 'complete' poll MUST remain pollable and recover designs on poll 2!
        mgr2 = JobManager()
        self.s1.short_design_count = 0
        b_empty = mgr2.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options={"thinking": "medium", "samples": 2, "seed": 530},
            targets=[(self.s1.url, "gpu0")],
            input_endpoint_url=self.s1.url,
        )
        mgr2.submit_batch_sync(b_empty, api_resolver=self.pool.get_api, primary_endpoint_url=self.s1.url)
        mgr2.poll_active_sync(self.pool.get_api)  # poll 1: running
        mgr2.poll_active_sync(self.pool.get_api)  # poll 2: complete with designs: []
        self.assertNotEqual(b_empty.shards[0].status, "failed")
        self.assertTrue(b_empty.is_active)
        self.s1.short_design_count = None
        mgr2.poll_active_sync(self.pool.get_api)  # poll 3: designs now available
        self.assertEqual(b_empty.shards[0].status, "complete")
        self.assertEqual(b_empty.shards[0].missing_indices(), [])
        self.assertEqual(len(b_empty.all_candidates()), 2)

        # P2.1: Stale recover_job_sync returning 'running' MUST NOT regress an already-complete shard!
        sh_done = b_empty.shards[0]
        self.s1.jobs[sh_done.job_id]["status"] = "running"
        _, after_rec = mgr2.recover_job_sync(primary_api, sh_done.job_id)
        self.assertEqual(after_rec.status, "complete")

        # P3.1: Out-of-order shard completion MUST preserve deterministic pre-allocated 1-based display_index!
        mgr3 = JobManager()
        b_slots = mgr3.create_batch(
            input_session_id=sid,
            input_label="demo.cif",
            input_revision=1,
            round_number=1,
            options={"thinking": "medium", "samples": 4, "seed": 540},
            targets=[(self.s1.url, "gpu0"), (self.s1.url, "gpu1")],
            input_endpoint_url=self.s1.url,
        )
        # Shard 0 owns slots 1..2, Shard 1 owns slots 3..4; simulate Shard 1 completing FIRST!
        b_slots.shards[0].status = "running"
        b_slots.shards[1].status = "complete"
        b_slots.shards[1].designs = [SAMPLE_CIF, SAMPLE_CIF]
        cands_early = b_slots.all_candidates()
        self.assertEqual([c["display_index"] for c in cands_early], [3, 4])
        b_slots.shards[0].status = "complete"
        b_slots.shards[0].designs = [SAMPLE_CIF, SAMPLE_CIF]
        cands_all = b_slots.all_candidates()
        self.assertEqual([c["display_index"] for c in cands_all], [1, 2, 3, 4])
        self.assertEqual([c["global_index"] for c in cands_all], [1, 2, 3, 4])


class TestStoreTimelineAndPersistence(unittest.TestCase):
    def test_revision_diff_equal_count_move_secret_sanitization_and_windows_preset_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            view_a = {
                "session_id": "s1",
                "revision": 1,
                "atom_ids": [1, 2, 3, 4],
                "structure": {
                    "atom_count": 4,
                    "chain_ids": ["A"],
                    "condition_summaries": {"rfd4_fix_sequence": {"atom_indices": [0, 1], "count": 2}},
                    "condition_editors": {"groups": {}, "centroids": {}, "restraints": []},
                    "segments": [],
                },
            }
            view_b = {
                "session_id": "s1",
                "revision": 2,
                "atom_ids": [1, 2, 3, 4],
                "structure": {
                    "atom_count": 4,
                    "chain_ids": ["A"],
                    "condition_summaries": {"rfd4_fix_sequence": {"atom_indices": [2, 3], "count": 2}},
                    "condition_editors": {"groups": {}, "centroids": {}, "restraints": []},
                    "segments": [],
                },
            }
            # Moving same count (2 -> 2) to different atoms MUST be detected!
            diffs = diff_snapshots(extract_condition_snapshot(view_a), extract_condition_snapshot(view_b))
            self.assertTrue(diffs)
            self.assertTrue(any("变更" in d for d in diffs))

            # Preset store: collision-free & Windows reserved name safe ("con", "a/b" vs "a_b")
            pstore = ConditionPresetStore(base_dir=base)
            pstore.save_preset(
                "con",
                {"thinking": "high", "samples": 8, "api_key": "LEAK_1", "token": "LEAK_2"},
                [{"key": "sequence", "authorization": "Bearer SECRET_ABC"}],
            )
            pstore.save_preset("a/b", {"thinking": "low", "samples": 2}, [])
            pstore.save_preset("a_b", {"thinking": "medium", "samples": 4}, [])
            self.assertEqual(len(pstore.list_presets()), 3)
            self.assertEqual(pstore.load_preset("a/b")["generation_options"]["samples"], 2)
            self.assertEqual(pstore.load_preset("a_b")["generation_options"]["samples"], 4)
            # Zero secret leakage in persisted preset files!
            for pfile in (base / "presets").glob("*.json"):
                raw = pfile.read_text(encoding="utf-8")
                self.assertNotIn("LEAK_1", raw)
                self.assertNotIn("LEAK_2", raw)
                self.assertNotIn("SECRET_ABC", raw)

            # Cache store: reference CIF + strict manifest sanitization
            cache = WorkspaceCacheStore("http://127.0.0.1:17862", base_dir=base)
            cache.save_reference_cif("batch_01", SAMPLE_CIF)
            self.assertEqual(cache.load_reference_cif("batch_01"), SAMPLE_CIF)
            dirty_batches = [
                {
                    "batch_id": "batch_01",
                    "batch_number": 1,
                    "label": "第1批",
                    "input_session_id": "s1",
                    "input_endpoint_url": "http://127.0.0.1:17862",
                    "input_revision": 1,
                    "options": {"samples": 4, "access_token": "MUST_DROP_1"},
                    "secret_header": "Bearer MUST_DROP_2",
                    "shards": [
                        {
                            "job_id": "a" * 32,
                            "endpoint_url": "http://127.0.0.1:17862",
                            "backend_id": "gpu0",
                            "status": "failed",
                            "error": "Failed with Bearer MUST_DROP_3",
                            "token": "MUST_DROP_4",
                        }
                    ],
                }
            ]
            cache.save_manifest(dirty_batches, RevisionTimeline())
            raw_manifest = cache.manifest_path.read_text(encoding="utf-8")
            for forbidden in ("MUST_DROP_1", "MUST_DROP_2", "MUST_DROP_3", "MUST_DROP_4"):
                self.assertNotIn(forbidden, raw_manifest)

            save_endpoint_pool(
                [{"url": "http://127.0.0.1:17862", "label": "Main", "enabled": True, "token": "SHOULD_STRIP"}],
                base_dir=base,
            )
            loaded_pool = load_endpoint_pool(base_dir=base)
            self.assertEqual(len(loaded_pool), 1)
            self.assertNotIn("token", loaded_pool[0])

    def test_round3_store_token_redaction_and_monotonic_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            known = ("abc", "SECRET_NODE_TOK_99")
            # P1.1: Endpoint labels, revision labels, and recent_sessions MUST redact known tokens (including 3-char)!
            save_endpoint_pool(
                [{"url": "http://127.0.0.1:17862", "label": "Node abc SECRET_NODE_TOK_99", "enabled": True}],
                base_dir=base,
                extra_tokens=known,
            )
            pool_text = (base / "endpoints_pool.json").read_text(encoding="utf-8")
            self.assertNotIn("SECRET_NODE_TOK_99", pool_text)
            self.assertNotIn("abc", pool_text)

            store = WorkspaceCacheStore("http://127.0.0.1:17862", base_dir=base, token_provider=lambda: known)
            tl = RevisionTimeline()
            tl.record(
                "s1",
                {"revision": 1, "atom_ids": [1], "structure": {"atom_count": 1, "chain_ids": ["A"]}},
                operation="open",
                label="Session abc SECRET_NODE_TOK_99",
            )
            store.record_recent_session("s1", "Recent abc SECRET_NODE_TOK_99", 1, extra_tokens=known)
            store.save_manifest([], tl, extra_tokens=known)
            manifest_text = store.manifest_path.read_text(encoding="utf-8")
            self.assertNotIn("SECRET_NODE_TOK_99", manifest_text)
            self.assertNotIn("abc", manifest_text)

            # P1.7: Out-of-order stale 'pending' snapshot MUST NOT regress saved 'running' shard!
            running_batch = [{
                "batch_id": "b1",
                "batch_number": 1,
                "label": "B1",
                "input_session_id": "s1",
                "input_endpoint_url": "http://127.0.0.1:17862",
                "input_revision": 1,
                "round_number": 1,
                "created_at": 100.0,
                "shards": [{
                    "job_id": "a" * 32,
                    "shard_index": 0,
                    "endpoint_url": "http://127.0.0.1:17862",
                    "backend_id": "gpu0",
                    "sample_count": 2,
                    "seed": 42,
                    "status": "running",
                    "submitted_to_server": True,
                    "state_gen": 3,
                    "updated_at": 200.0,
                }],
            }]
            stale_pending_batch = [{
                "batch_id": "b1",
                "batch_number": 1,
                "label": "B1",
                "input_session_id": "s1",
                "input_endpoint_url": "http://127.0.0.1:17862",
                "input_revision": 1,
                "round_number": 1,
                "created_at": 100.0,
                "shards": [{
                    "job_id": "a" * 32,
                    "shard_index": 0,
                    "endpoint_url": "http://127.0.0.1:17862",
                    "backend_id": "gpu0",
                    "sample_count": 2,
                    "seed": 42,
                    "status": "pending",
                    "submitted_to_server": False,
                    "state_gen": 1,
                    "updated_at": 150.0,
                }],
            }]
            store.save_manifest(running_batch, tl, extra_tokens=known)
            store.save_manifest(stale_pending_batch, tl, extra_tokens=known)
            loaded = store.load_manifest()
            self.assertEqual(loaded["batches"][0]["shards"][0]["status"], "running")


def _has_qt_and_pymol() -> bool:
    try:
        from pymol import cmd  # noqa: F401
        from pymol.Qt import QtWidgets  # noqa: F401
        return True
    except Exception:
        return False


@unittest.skipUnless(_has_qt_and_pymol(), "Requires PyMOL + Qt runtime")
class TestPyMOLBridgePreviewAndQtPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from pymol import cmd
        from pymol.Qt import QtWidgets

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        try:
            cmd.reinitialize()
        except Exception:
            pass

    def _make_isolated_panel(self, tmpdir: Path):
        from pymol.Qt import QtCore
        from pymolplugins.rfd4.panel import WorkflowPanel

        ini_path = str(tmpdir / "test_settings.ini")
        settings = QtCore.QSettings(ini_path, QtCore.QSettings.IniFormat)
        tokens: dict[str, str] = {}
        panel = WorkflowPanel(
            settings=settings,
            cache_root=tmpdir / "cache",
            token_loader=lambda u: tokens.get(u, ""),
            token_saver=lambda u, t: tokens.__setitem__(u, t),
            auto_connect=False,
        )
        return panel, tokens

    def test_bridge_rigid_geometry_bond_detection_and_preview_baseline_restore(self):
        from pymol import cmd
        from pymolplugins.rfd4.bridge import DisplayBridge, _sanitize_object_name
        from pymolplugins.rfd4.preview import ConditionPreview, layers_for_view

        self.assertLessEqual(len(_sanitize_object_name("Very Long Protein Complex Name (2026) final.mmcif")), 36)
        self.assertTrue(_sanitize_object_name("test.cif").startswith("rfd4_"))

        cmd.reinitialize()
        bridge = DisplayBridge()
        view1 = {
            "session_id": "sid_fast",
            "revision": 1,
            "atom_ids": [1, 2, 3, 4, 5, 6],
            "cif": SAMPLE_CIF,
            "structure": {
                "atom_count": 6,
                "chain_ids": ["A", "B"],
                "condition_summaries": {},
                "condition_editors": {"groups": {}, "centroids": {}, "restraints": []},
                "segments": [],
            },
        }
        obj = bridge.load(view1, label="demo_complex.cif")
        self.assertIn(obj, cmd.get_names("objects"))
        self.assertEqual(cmd.count_atoms("model " + obj), 6)

        # Second load with identical geometry & placeholders hits zero-rebuild fast path
        view2 = dict(
            view1,
            revision=2,
            annotations=[
                {
                    "name": "sequence_fixed",
                    "label": "序列固定",
                    "count": 4,
                    "unit": "atoms",
                    "values": [{"value": True, "atom_indices": [0, 1, 2, 3], "count": 4}],
                }
            ],
        )
        with patch.object(cmd, "load", side_effect=AssertionError("cmd.load must not be called on fast path")):
            obj2 = bridge.load(view2, label="demo_complex.cif")
        self.assertEqual(obj, obj2)

        # Capture baseline color before ConditionPreview draw, apply preview, then clear -> exact restore!
        cmd.color("cyan", f"model {obj} and id 1")
        before_colors: list[int] = []
        cmd.iterate(f"model {obj}", "out.append(int(color))", space={"out": before_colors})
        preview = ConditionPreview(bridge)
        preview.enabled = True
        layers = layers_for_view(view2)
        self.assertEqual(len(layers), 1)
        preview.draw("sid_fast", view2, None, layers)
        self.assertIsNone(bridge.preview_object)
        self.assertFalse(any(n.startswith("rfd4_preview_") for n in cmd.get_names("objects")))
        preview.clear(restore_default_style=True)
        after_colors: list[int] = []
        cmd.iterate(f"model {obj}", "out.append(int(color))", space={"out": after_colors})
        self.assertEqual(before_colors, after_colors)

        # Rigid-body translation tolerated with allow_rigid_move=True, rejected when False
        cmd.translate([3.0, 0.0, 0.0], obj, camera=0)
        self.assertEqual(bridge.assert_current("sid_fast", allow_rigid_move=True), obj)
        with self.assertRaises(ValueError):
            bridge.assert_current("sid_fast", allow_rigid_move=False)

        # P2.4: Explicit object-level setting equal to global default (sphere_scale=1.0) MUST survive preview clear!
        cmd.set("sphere_scale", 1.0, obj)
        preview.draw("sid_fast", view2, None, layers)
        preview.clear(restore_default_style=True)
        obj_settings = cmd.get_object_settings(obj) or []
        self.assertTrue(any(abs(float(entry[2]) - 1.0) < 1e-4 for entry in obj_settings))

        # P2.5: Annotation-only CIF change (extra _rfd4_note loop) STILL hits zero-rebuild fast path!
        view3 = dict(
            view2,
            revision=3,
            cif=SAMPLE_CIF.rstrip() + "\nloop_\n_rfd4_note.id\n1\n#\n",
        )
        with patch.object(cmd, "load", side_effect=AssertionError("cmd.load must not run on annotation-only CIF change")):
            obj3 = bridge.load(view3, label="demo_complex.cif")
        self.assertEqual(obj3, obj)

        # P1.12: Proper-rotation Kabsch MUST reject mirror reflection (z -> -z) AND local non-rigid deformation!
        # First test 3D reflection on a non-planar structure
        cmd.alter_state(1, f"model {obj} and id 1", "z = z + 2.0")
        # Rebuild clean baseline with 3D atom 1 z=+2.0
        cif_3d = SAMPLE_CIF.replace("0.000 0.000 0.000", "0.000 0.000 2.000", 1)
        view_3d = dict(view1, session_id="sid_3d", cif=cif_3d)
        obj_3d = bridge.load(view_3d, label="nonplanar.cif")
        cmd.alter_state(1, f"model {obj_3d}", "z = -z")
        with self.assertRaises(ValueError):
            bridge.assert_current("sid_3d", allow_rigid_move=True)

        # P1.13: Mutating live object MUST invalidate fast path and rebuild cleanly from immutable CIF!
        cmd.alter_state(1, f"model {obj} and id 6", "x = x + 4.0")
        with self.assertRaises(ValueError):
            bridge.assert_current("sid_fast", allow_rigid_move=True)
        rebuilt_obj = bridge.load(view3, label="demo_complex.cif")
        self.assertIn(rebuilt_obj, cmd.get_names("objects"))
        self.assertEqual(bridge.assert_current("sid_fast", allow_rigid_move=False), rebuilt_obj)

        # P1.14: Failed load MUST preserve existing PyMOL object & bridge state via atomic staging!
        bad_view = dict(view3, revision=4, cif="not_valid_cif_data", atom_ids=[1, 2, 3, 4, 5, 6])
        with self.assertRaises(Exception):
            bridge.load(bad_view, label="demo_complex.cif", force_reload=True)
        self.assertIn(rebuilt_obj, cmd.get_names("objects"))
        self.assertFalse(any(n.startswith("_rfd4_stage_") for n in cmd.get_names("objects")))
        self.assertEqual(bridge.assert_current("sid_fast", allow_rigid_move=False), rebuilt_obj)

        # P2.2: Collinear branch MUST check exact 3D Euclidean residual (0.0019 axial + 0.0019 perp = 0.00269 > 0.002)
        from pymolplugins.rfd4.bridge import _is_proper_rigid_match, _is_proper_rigid_match_fallback
        col_ref = [(-2.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0)]
        col_bad = [(-2.0, -0.0019, 0.0), (-0.9981, 0.0019, 0.0), (0.9981, 0.0019, 0.0), (2.0, -0.0019, 0.0)]
        self.assertFalse(_is_proper_rigid_match(col_ref, col_bad, tol=2e-3))
        self.assertFalse(_is_proper_rigid_match_fallback(col_ref, col_bad, tol=2e-3))

        # P2.3a: Mutating atom element (CA atom id 2: C -> N) MUST invalidate assert_current!
        cmd.alter(f"model {rebuilt_obj} and id 2", 'elem="N"')
        with self.assertRaises(ValueError):
            bridge.assert_current("sid_fast", allow_rigid_move=True)
        rebuilt_obj = bridge.load(view3, label="demo_complex.cif")

        # P2.3b: All-atom _live_coord_checksum detects rotation around axis through sampled atoms!
        from pymolplugins.rfd4.preview import _live_coord_checksum
        cs_before = _live_coord_checksum(rebuilt_obj)
        cmd.alter_state(1, f"model {rebuilt_obj} and id 3", "z = z + 0.5")
        cs_after = _live_coord_checksum(rebuilt_obj)
        self.assertNotEqual(cs_before, cs_after)
        rebuilt_obj = bridge.load(view3, label="demo_complex.cif")

        # P2.5: Explicit per-atom sphere_scale=1.0 equal to object default MUST stay explicit after preview clear!
        cmd.set("sphere_scale", 1.0, f"model {rebuilt_obj} and id 1")
        preview.draw("sid_fast", view3, None, layers)
        preview.clear(restore_default_style=True)
        # Probe: changing object sphere_scale to 0.5 MUST leave explicit atom id 1 at 1.0!
        cmd.set("sphere_scale", 0.5, rebuilt_obj)
        scales = {}
        cmd.iterate(f"model {rebuilt_obj}", "scales[ID] = float(s.sphere_scale)", space={"scales": scales})
        self.assertAlmostEqual(scales[1], 1.0, places=3)
        self.assertAlmostEqual(scales[2], 0.5, places=3)
        cmd.unset("sphere_scale", rebuilt_obj)

    def test_dialog_env_token_isolation(self):
        from pymolplugins.rfd4.dialogs import ConnectionPoolDialog

        pool = EndpointPool()
        # P0.1 + P2.9: Inject isolated token_loader so host disk credentials are NEVER read!
        isolated_loader = lambda _u: ""
        with patch.dict(os.environ, {"RFD4_ACCESS_TOKEN": "ENV_SUPER_SECRET"}, clear=False):
            # When env_token_url is empty (RFD4_STUDIO_URL unset), env token MUST NOT be injected!
            dlg_unbound = ConnectionPoolDialog(
                None,
                primary_url="http://127.0.0.1:17862",
                primary_token="",
                remember=False,
                pool=pool,
                env_token_url="",
                token_loader=isolated_loader,
            )
            self.assertEqual(dlg_unbound.result_config()["primary_token"], "")
            dlg_unbound.close()

            # When explicitly bound via RFD4_STUDIO_URL, unedited matching URL allows env token
            dlg = ConnectionPoolDialog(
                None,
                primary_url="http://127.0.0.1:17862",
                primary_token="",
                remember=False,
                pool=pool,
                env_token_url="http://127.0.0.1:17862",
                token_loader=isolated_loader,
            )
            self.assertEqual(dlg.result_config()["primary_token"], "ENV_SUPER_SECRET")
            # Editing primary URL to a different host MUST NOT inject RFD4_ACCESS_TOKEN!
            dlg.url_edit.setText("http://127.0.0.1:19999")
            dlg.url_edit.textEdited.emit("http://127.0.0.1:19999")
            self.assertEqual(dlg.result_config()["primary_token"], "")
            dlg.close()

    def test_trajectory_strict_eval_and_cancel_guards(self):
        from pymolplugins.rfd4.trajectory import _is_valid_report, _parse_batch_eval_response

        all_frames = [0, 1, 2]
        # P1.16: Partial unindexed list MUST be rejected (not mapped positionally to frames 0..1!)
        valid_rep = {"passed": True, "counts": {"passed": 1, "failed": 0}, "total_conditions": 1}
        parsed_partial, _ = _parse_batch_eval_response({"results": [valid_rep, valid_rep]}, all_frames)
        self.assertEqual(parsed_partial, {})
        # Full ordered list matches length -> accepted
        parsed_full, rejected_full = _parse_batch_eval_response({"results": [valid_rep, valid_rep, valid_rep]}, all_frames)
        self.assertEqual(sorted(parsed_full.keys()), [0, 1, 2])
        self.assertEqual(rejected_full, set())
        # Conflicting duplicate frame_index -> rejected!
        bad_rep = {"passed": False, "counts": {"passed": 0, "failed": 1}, "total_conditions": 1}
        parsed_dup, rejected_dup = _parse_batch_eval_response(
            {"results": [{"frame_index": 1, **valid_rep}, {"frame_index": 1, **bad_rep}]},
            all_frames,
        )
        self.assertNotIn(1, parsed_dup)
        self.assertIn(1, rejected_dup)
        # Non-numeric count rejected by schema validator
        self.assertFalse(_is_valid_report({"passed": True, "counts": {"passed": "bad"}, "total_conditions": 1}))
        # P2.6: Conflicting frame_index vs index AND malformed evidence: [None] MUST be rejected!
        parsed_conf, rejected_conf = _parse_batch_eval_response(
            {"results": [{"frame_index": 0, "index": 2, **valid_rep}]},
            all_frames,
        )
        self.assertEqual(parsed_conf, {})
        self.assertTrue({0, 2} & rejected_conf)
        self.assertFalse(_is_valid_report({**valid_rep, "evidence": [None]}))

        # P2.7 + P2.9: Real TrajectoryDialog cross-round concurrency cap AND visibility restoration after A -> B switch!
        from pymol import cmd
        from pymol.Qt import QtWidgets
        from pymolplugins.rfd4.trajectory import TrajectoryDialog

        cmd.reinitialize()
        with tempfile.TemporaryDirectory() as tmp:
            panel, _ = self._make_isolated_panel(Path(tmp))
            cmd.load_raw(SAMPLE_CIF, "cif", "obj_A")
            cmd.load_raw(SAMPLE_CIF, "cif", "obj_B")
            panel.bridge.objects["sid_A"] = "obj_A"
            panel.bridge.objects["sid_B"] = "obj_B"
            panel.current = "sid_A"

            active_batch_posts = 0
            max_concurrent_batch_posts = 0
            post_lock = threading.Lock()

            class FakeTrajApi:
                def evaluate_trajectory_all(self, job_id, cand_idx, payload):
                    nonlocal active_batch_posts, max_concurrent_batch_posts
                    with post_lock:
                        active_batch_posts += 1
                        max_concurrent_batch_posts = max(max_concurrent_batch_posts, active_batch_posts)
                    try:
                        time.sleep(0.08)
                        return {"results": [
                            {"frame_index": 0, "passed": True, "counts": {"passed": 1, "failed": 0}, "total_conditions": 1},
                            {"frame_index": 1, "passed": True, "counts": {"passed": 1, "failed": 0}, "total_conditions": 1},
                        ]}
                    finally:
                        with post_lock:
                            active_batch_posts -= 1

            dlg = TrajectoryDialog(panel, {"job_id": "j" * 32, "candidate_index": 0, "label": "Test"})
            dlg.api = FakeTrajApi()
            dlg.metadata = {"frame_count": 2}
            frame_view = {
                "session_id": "traj_f0",
                "revision": 1,
                "atom_ids": [1, 2, 3, 4, 5, 6],
                "cif": SAMPLE_CIF,
                "structure": {"atom_count": 6, "chain_ids": ["A", "B"]},
            }
            # Show frame on obj_A, then switch panel to obj_B and show frame again -> both hidden, both MUST restore on close!
            dlg._show(0, frame_view)
            panel.current = "sid_B"
            dlg._show(0, frame_view)
            # Fire 5 rapid rounds -> cross-round semaphore MUST cap concurrent batch POSTs to 1!
            for _ in range(5):
                dlg.stop_evaluation()
                dlg._start_evaluation([0, 1], use_batch_endpoint=True, expected_batch_frames=[0, 1])
                time.sleep(0.01)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and dlg._eval_active:
                QtWidgets.QApplication.processEvents()
                time.sleep(0.02)
            self.assertLessEqual(max_concurrent_batch_posts, 1)
            dlg.close()
            QtWidgets.QApplication.processEvents()
            enabled_objs = set(cmd.get_names("objects", enabled_only=1))
            self.assertIn("obj_A", enabled_objs)
            self.assertIn("obj_B", enabled_objs)
            panel.cleanup_for_close()

    def test_editors_session_history_and_isolated_panel_e2e(self):
        from pymol import cmd
        from pymol.Qt import QtWidgets
        from pymolplugins.rfd4.editors import ConditionEditor
        from pymolplugins.rfd4.preview import Layer
        from pymolplugins.rfd4.session_history import SessionHistoryDialog

        cmd.reinitialize()
        s1 = MockStudioServer(backend_ids=("gpu0", "gpu1"), support_batch=False, token="tok-node-a").start()
        s2 = MockStudioServer(backend_ids=("gpu2", "gpu3"), support_batch=True, token="tok-node-b").start()

        def wait_until(pred, timeout=10.0):
            deadline = time.monotonic() + timeout
            while not pred():
                QtWidgets.QApplication.processEvents()
                if time.monotonic() > deadline:
                    raise TimeoutError("Timed out waiting for Qt condition")
                time.sleep(0.02)
            QtWidgets.QApplication.processEvents()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                # 1) ConditionEditor quick chips & ActiveModeChipBar removal
                ed = ConditionEditor()
                ed.configure(
                    {
                        "sequence": {"kind": "mask", "category": "fix", "label": "序列固定"},
                        "secondary_structure": {
                            "kind": "enum",
                            "category": "secondary_structure",
                            "label": "二级结构",
                            "values": {"HELIX": 1, "SHEET": 2, "LOOP": 3},
                        },
                    }
                )
                quick_calls = []
                remove_calls = []
                ed.quickApplyRequested.connect(lambda k, p: quick_calls.append((k, p)))
                ed.removeConditionRequested.connect(lambda k, lyr: remove_calls.append((k, lyr)))
                ed.quick_chips["sequence"].click()
                self.assertEqual(len(quick_calls), 1)
                self.assertTrue(ed.focus_condition("secondary_structure", raw_value=1))
                sample_layer = Layer("sequence", "序列约束", "4 原子", (0, 1, 2, 3), layer_id="sequence:TRUE")
                ed.set_selection_layers([(sample_layer, 4)])
                chip_btns = ed.selection_chip_bar.findChildren(QtWidgets.QPushButton)
                self.assertTrue(chip_btns)
                chip_btns[0].click()
                self.assertEqual(len(remove_calls), 1)
                with self.assertRaises(ValueError):
                    ed.build_remove_action("segment", [0, 1], "atom", 1)

                # 2) Master-Detail SessionHistoryDialog
                catalog = {"workspaces": [{"id": "ws1", "name": "Demo WS", "updated_at": 100}]}
                hist = SessionHistoryDialog(
                    None,
                    catalog,
                    workspace_loader=lambda ws_id, on_ok, _on_err: on_ok(
                        {"id": ws_id, "name": "Demo WS", "nodes": [{"id": "n1", "name": "round1_out", "kind": "output"}]}
                    ),
                )
                QtWidgets.QApplication.processEvents()
                sel = hist.selected()
                self.assertEqual(sel[0], "workspace_node")
                self.assertEqual(sel[2]["id"], "n1")
                hist.close()

                # 3) Fully isolated WorkflowPanel E2E across 2 endpoints (4 GPUs total) with distinct tokens
                panel, saved_tokens = self._make_isolated_panel(Path(tmp))
                # P0.1: Without RFD4_STUDIO_URL, RFD4_ACCESS_TOKEN MUST NEVER bind to any URL!
                with patch.dict(os.environ, {"RFD4_ACCESS_TOKEN": "ENV_ONLY_A", "RFD4_STUDIO_URL": ""}):
                    self.assertEqual(panel._env_token_for(s1.url), "")
                    self.assertEqual(panel._env_token_for(s2.url), "")

                panel.connect_to(
                    s1.url,
                    token="tok-node-a",
                    remember=True,
                    extra_nodes=[{"url": s2.url, "token": "tok-node-b", "label": "Node-B", "enabled": True}],
                    replace_extras=True,
                )
                wait_until(lambda: panel.api is not None and len(panel.pool.all_targets()) == 4)
                # P1.1: Zero token disk persistence — token_saver MUST NEVER receive non-empty tokens!
                self.assertTrue(all(v == "" for v in saved_tokens.values()))
                self.assertEqual(panel.tabs.count(), 4)
                self.assertEqual(len(panel.backend_chips.selected_ids()), 4)

                # P2.7: Manual zero-chip selection MUST NOT silently fall back OR snap back on refresh!
                panel.auto_all_backends.setChecked(False)
                panel.backend_chips.set_selected_ids([])
                self.assertEqual(panel._selected_generation_targets(), [])
                panel._refresh_backend_chips()
                self.assertEqual(panel._selected_generation_targets(), [])
                panel.auto_all_backends.setChecked(True)
                self.assertEqual(len(panel._selected_generation_targets()), 4)

                # Import example -> active session bound to s1.url
                panel.import_example()
                wait_until(lambda: panel.current is not None and not panel._busy)
                self.assertEqual(panel.sessions[panel.current]["endpoint_url"], s1.url)
                self.assertIsNone(panel.last_error)

                # Toggle Condition Layers on -> editing stays enabled
                panel.preview_button.setChecked(True)
                self.assertTrue(panel.apply_button.isEnabled())
                self.assertIsNone(panel.bridge.preview_object)

                # Apply 1-click quick condition -> revision bumps to r2
                panel.selection.setText("chain A")
                panel._on_quick_condition("sequence", {"condition": "sequence", "enabled": True, "value": None})
                wait_until(lambda: panel.sessions[panel.current]["view"]["revision"] == 2)
                self.assertEqual(len(panel.preview_layers), 1)

                # P1.11: 409 confirmation with mismatched server revision MUST refuse replay!
                s1.require_target_discard_once = True
                s1.discard_server_revision_override = 99
                with patch("pymolplugins.rfd4.panel.confirm_destructive", return_value=True) as mock_confirm:
                    panel._on_quick_condition("hotspot", {"condition": "hotspot", "enabled": True, "value": None})
                    wait_until(lambda: "edit" not in panel._busy_domains)
                    mock_confirm.assert_not_called()
                self.assertEqual(panel.sessions[panel.current]["view"]["revision"], 2)

                # P1.5: Pre-submit manifest write failure MUST abort BEFORE any POST!
                posts_before_fail = sum(1 for m, p in s1.requests if m == "POST" and p == "/api/pymol/jobs")
                with patch.object(panel.cache_store, "save_manifest", side_effect=OSError("disk full")):
                    panel.samples.setValue(2)
                    panel.generate()
                self.assertEqual(len(panel.job_manager.batches), 0)
                self.assertEqual(
                    sum(1 for m, p in s1.requests if m == "POST" and p == "/api/pymol/jobs"),
                    posts_before_fail,
                )

                # Background poll success MUST NOT clear active user error banner
                panel.tabs.setCurrentIndex(1)
                panel._error(ValueError("synthetic error"))
                self.assertEqual(panel.tabs.currentIndex(), 1)
                self.assertFalse(panel.error_banner.isHidden())

                # Parallel 4-GPU generation (6 samples across gpu0..gpu3) with pinned ref CIF
                panel.samples.setValue(6)
                panel.seed.setText("42")
                panel.generate()
                wait_until(lambda: len(panel.job_manager.batches) == 1 and "submit" not in panel._busy_domains)
                self.assertEqual(panel.seed.text(), "48")

                panel.poll_jobs()
                wait_until(lambda: not panel.job_active and not panel._polling)
                batch = next(iter(panel.job_manager.batches.values()))
                self.assertEqual(batch.status, "complete")
                self.assertEqual(batch.completed_samples, 6)
                self.assertIn(batch.batch_id, panel._batch_ref_cifs)

                # P3.1: First candidate displays as "设计 1" (1-based), never "设计 0"!
                b_item = panel.result_tree.topLevelItem(0)
                self.assertIn("设计 1", b_item.child(0).text(0))
                self.assertNotIn("设计 0", b_item.child(0).text(0))

                # Click candidate -> instant 0-HTTP local preview & input overlays cleared
                req_before = len(s1.requests) + len(s2.requests)
                panel.result_tree.setCurrentItem(b_item.child(0))
                QtWidgets.QApplication.processEvents()
                req_after = len(s1.requests) + len(s2.requests)
                self.assertEqual(req_before, req_after)
                self.assertIsNotNone(panel._active_local_key)
                self.assertEqual(panel.active_display_key(), panel._active_local_key)
                self.assertFalse(panel.preview_button.isChecked())

                # P1.15: Fork candidate from secondary node s2 -> ViewTools interaction analysis routes to s2, NOT s1!
                from pymol.Qt import QtCore
                s2_child = None
                for idx in range(b_item.childCount()):
                    rec = b_item.child(idx).data(0, QtCore.Qt.UserRole)
                    if rec and rec.get("endpoint_url") == s2.url:
                        s2_child = b_item.child(idx)
                        break
                self.assertIsNotNone(s2_child)
                panel.result_tree.setCurrentItem(s2_child)
                panel.next_round()
                wait_until(lambda: panel.current is not None and panel.sessions[panel.current]["endpoint_url"] == s2.url and not panel._busy)
                from pymolplugins.rfd4.tools import ViewTools

                s1_inter_before = sum(1 for _, p in s1.requests if p.endswith("/interactions/analyze"))
                s2_inter_before = sum(1 for _, p in s2.requests if p.endswith("/interactions/analyze"))
                vt = ViewTools(panel)
                vt.tool.setCurrentIndex(4)
                vt.apply()
                wait_until(lambda: "tools" not in panel._busy_domains and sum(1 for _, p in s2.requests if p.endswith("/interactions/analyze")) > s2_inter_before)
                self.assertEqual(sum(1 for _, p in s1.requests if p.endswith("/interactions/analyze")), s1_inter_before)
                vt.close()

                # Switching primary to s2 WITHOUT extra_nodes MUST atomically remove old primary s1!
                panel.connect_to(s2.url, token="tok-node-b", remember=False, extra_nodes=[], replace_extras=True)
                wait_until(lambda: panel.api is not None and panel.api.base_url == s2.url and not panel._busy)
                self.assertEqual([st.config.url for st in panel.pool.states()], [s2.url])

                # P1.10 + P2.8 + P2.9: Real plugin Dock lifecycle (open_panel / _Rfd4DockWidget),
                # reconnect polling restart, node-switch workspace isolation, ViewTools contact cleanup,
                # QSettings backend token redaction, and strict no-cache-store error!
                import pymolplugins.rfd4 as rfd4_pkg

                # QSettings backend write MUST NOT leak known token
                panel.backend.addItem("tok-node-b", "tok-node-b")
                panel.backend.setCurrentIndex(panel.backend.count() - 1)
                panel._remember_backend()
                saved_bk = str(panel.settings.value("backend:" + s2.url, ""))
                self.assertNotIn("tok-node-b", saved_bk)

                # ViewTools contact groups cleaned on Dock close
                panel.open_tools()
                panel._tools.contact_groups.append("rfd4_test_contact_grp")
                cleared_groups = []
                with patch("pymolplugins.rfd4.integrations.clear_contacts", side_effect=lambda g: cleared_groups.append(g)):
                    # Wire real plugin dock via open_panel replacement check
                    orig_dock = rfd4_pkg._DOCK
                    try:
                        # Submit an active batch on s1 first, persist it, then close & reopen Dock!
                        panel.connect_to(s1.url, token="tok-node-a", remember=True, extra_nodes=[], replace_extras=True)
                        wait_until(lambda: panel.api is not None and panel.api.base_url == s1.url and not panel._busy)
                        sid_iso = panel.api.create_session(example_id="partial_diffusion")["session_id"]
                        b_iso = panel.job_manager.create_batch(
                            input_session_id=sid_iso,
                            input_label="iso.cif",
                            input_revision=1,
                            round_number=1,
                            options={"thinking": "medium", "samples": 1, "seed": 777},
                            targets=[(s1.url, "gpu0")],
                            input_endpoint_url=s1.url,
                        )
                        b_iso.shards[0].status = "running"
                        panel._save_persisted_workspace(strict=True)

                        # Test real _Rfd4DockWidget via open_panel()
                        rfd4_pkg._DOCK = None
                        with patch("pymolplugins.rfd4.panel.WorkflowPanel", return_value=panel):
                            real_dock = rfd4_pkg.open_panel()
                        real_dock.show()
                        QtWidgets.QApplication.processEvents()
                        real_dock.close()
                        QtWidgets.QApplication.processEvents()
                        self.assertTrue(panel._closed)
                        self.assertIsNone(panel.api)
                        self.assertFalse(panel.timer.isActive())
                        self.assertIn("rfd4_test_contact_grp", cleared_groups)

                        # P1.7: strict=True with cache_store=None MUST raise!
                        with self.assertRaises(RuntimeError):
                            panel._save_persisted_workspace(strict=True)

                        # Reopen via real plugin entry -> reconnecting to original node s1 MUST restart poll timer!
                        rfd4_pkg.open_panel()
                        QtWidgets.QApplication.processEvents()
                        self.assertFalse(panel._closed)
                        panel.connect_to(s1.url, token="tok-node-a", remember=True, extra_nodes=[], replace_extras=True)
                        wait_until(lambda: panel.api is not None and panel.api.base_url == s1.url and not panel._busy)
                        self.assertTrue(panel.job_active)
                        self.assertTrue(panel.timer.isActive())

                        # Close again, reopen, and connect to DIFFERENT node s2 -> s1's batches MUST NOT leak into s2 manifest!
                        real_dock.close()
                        QtWidgets.QApplication.processEvents()
                        rfd4_pkg.open_panel()
                        QtWidgets.QApplication.processEvents()
                        panel.connect_to(s2.url, token="tok-node-b", remember=False, extra_nodes=[], replace_extras=True)
                        wait_until(lambda: panel.api is not None and panel.api.base_url == s2.url and not panel._busy)
                        self.assertEqual(len(panel.job_manager.batches), 0)
                        s2_manifest = panel.cache_store.load_manifest()
                        self.assertEqual(len(s2_manifest.get("batches", [])), 0)
                        real_dock.close()
                    finally:
                        rfd4_pkg._DOCK = orig_dock
        finally:
            s1.stop()
            s2.stop()


if __name__ == "__main__":
    unittest.main()
