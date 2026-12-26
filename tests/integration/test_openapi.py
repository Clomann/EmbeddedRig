"""Device APIs imported from an OpenAPI document instead of written by hand."""

from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab

DOCUMENT = Path(__file__).with_name("dummy-device.openapi.yaml")


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    (root / "apis" / "openapi").mkdir()
    return root


def test_imported_api_acts_like_the_hand_written_one(root, env, state_dir):
    """A/B: the dummy device's OpenAPI document, with the serial interface and the names of the
    hand-written profile added to it, against that profile."""
    by_hand = yaml.safe_load((root / "apis" / "dummy-device.yaml").read_text())["operations"]
    version, status, mode = (by_hand[op] for op in ("get_version", "get_status", "set_mode"))
    shutil.copy(DOCUMENT, root / "apis" / "openapi" / "dummy.yaml")
    (root / "apis" / "imported.yaml").write_text(yaml.safe_dump({
        "api": "imported", "provider": "openapi", "document": "openapi/dummy.yaml",
        "operations": {
            "get_version": {
                "result": version["result"],
                "bindings": {"rest": {"result": version["bindings"]["rest"]["result"]},
                             "test_api": version["bindings"]["test_api"]},
            },
            "get_status": {"bindings": {"test_api": status["bindings"]["test_api"]}},
            "setMode": {"name": "set_mode", "bindings": {"test_api": mode["bindings"]["test_api"]}},
            "measurement": by_hand["measurement"],
        },
    }))
    target = yaml.safe_load((root / "targets" / "dummy-device.yaml").read_text())
    (root / "targets" / "imported.yaml").write_text(yaml.safe_dump({**target, "target": "imported", "api": "imported"}))

    answers = {}
    for name in ("dummy-device", "imported"):
        lab = Lab(root, env=env, state_dir=state_dir, holder="test-lab")
        try:
            out = answers[name] = []
            for via in ("rest", "test_api"):
                for op, args in (("get_version", {}), ("set_mode", {"mode": "sleep"}), ("get_status", {}),
                                 ("set_mode", {"mode": "turbo"}), ("set_mode", {}), ("set_mode", {"mode": "idle"})):
                    result = lab.device_call(name, op, args, via=via)
                    data = result.data["result"] if result.ok else result.error["message"]
                    if op == "get_status":
                        data.pop("uptime_s")
                    out.append((via, op, data))
        finally:
            lab.close()
    assert answers["imported"] == answers["dummy-device"]
    assert ("rest", "get_version", {"fw": "0.9.0", "hw": 1}) in answers["imported"]
    assert ("rest", "get_status", {"mode": "sleep", "temp_c": 21, "hum_pct": 40}) in answers["imported"]


class Echo(BaseHTTPRequestHandler):
    """Answers every request with what it was."""

    def _echo(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        answer = {"request": f"{self.command} {self.path}", "body": json.loads(body) if body else None,
                  "tag": self.headers.get("X-Tag")}
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = _echo

    def log_message(self, *args) -> None:
        pass


OK = {"200": {"description": "ok"}}
NODE = {"type": "object", "required": ["name"], "properties": {
    "name": {"type": "string"},
    "id": {"type": "integer", "readOnly": True},
    "gain": {"type": "number", "minimum": 0, "exclusiveMinimum": True, "nullable": True},
    "children": {"type": "array", "items": {"$ref": "#/components/schemas/Node"}},
}}
ODD = {
    "openapi": "3.0.0",
    "paths": {
        "/nodes/{node-id}": {
            "parameters": [{"name": "node-id", "in": "path", "required": True, "schema": {"type": "integer"}}],
            "get": {"operationId": "readNode", "responses": OK, "parameters": [
                {"name": "field", "in": "query", "schema": {"type": "array", "items": {"type": "string"}}},
                {"name": "deep", "in": "query", "schema": {"type": "boolean"}},
                {"name": "depth", "in": "query", "schema": {"type": "integer", "default": 2}},
                {"name": "X-Tag", "in": "header", "schema": {"type": "string"}},
            ]},
            "patch": {"operationId": "changeNode", "responses": OK, "requestBody": {
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Node"}}}}},
        },
        "/order": {"post": {"operationId": "order", "responses": OK, "requestBody": {
            "content": {"application/json": {"schema": {"type": "array", "items": {"type": "integer"}}}}}}},
        "/upload": {"post": {"responses": OK, "requestBody": {"content": {"multipart/form-data": {}}}}},
        "/metrics": {"get": {"responses": {"200": {"description": "ok", "content": {"text/plain": {}}}}}},
    },
    "components": {"schemas": {"Node": NODE}},
}


def test_optional_arguments_and_what_cannot_be_imported(root, sim, state_dir):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    document = root / "apis" / "openapi" / "odd.json"
    document.write_text(json.dumps(ODD))
    (root / "apis" / "odd.yaml").write_text("{ api: odd, provider: openapi, document: openapi/odd.json }")
    (root / "benches" / "odd.yaml").write_text(yaml.safe_dump({"bench": "odd", "resources": {
        "net": {"type": "network_endpoint", "host": "127.0.0.1", "port": server.server_port}}}))
    (root / "targets" / "odd.yaml").write_text(yaml.safe_dump({
        "target": "odd", "board": "dummy-board", "bench": "odd", "api": "odd",
        "interfaces": {"rest": {"transport": "http", "resource": "net", "protocol": "rest-json"}}}))
    lab = Lab(root, env=sim.env(), state_dir=state_dir, holder="test-lab")
    try:
        warnings = [w for w in lab.profiles.warnings if "odd" in w]
        assert warnings == [
            "apis/odd.yaml: openapi/odd.json: POST /upload left out: its body is multipart/form-data, not JSON",
            "apis/odd.yaml: openapi/odd.json: GET /metrics left out: it answers text/plain, not JSON",
        ]

        def call(op, **args):
            out = lab.device_call("odd", op, args)
            return out.data["result"] if out.ok else out.error["message"]

        assert call("readNode", node_id=7) == {"request": "GET /nodes/7?depth=2", "body": None, "tag": None}
        assert call("readNode", node_id=7, field=["a", "b c"], deep=True, depth=1, X_Tag="t") == {
            "request": "GET /nodes/7?field=a&field=b+c&deep=true&depth=1", "body": None, "tag": "t"}
        assert "'node_id' is a required property" in call("readNode")

        # an optional field that is null is sent, one that isn't given is not
        assert call("changeNode", node_id=7, name="x")["body"] == {"name": "x"}
        assert call("changeNode", node_id=7, name="x", gain=None, children=[{"name": "y"}])["body"] == {
            "name": "x", "gain": None, "children": [{"name": "y"}]}
        assert "gain" in call("changeNode", node_id=7, name="x", gain=0)
        assert "'id' was unexpected" in call("changeNode", node_id=7, name="x", id=1)
        assert call("order", body=[3, 1])["body"] == [3, 1]
        assert call("order")["body"] is None
    finally:
        lab.close()
        server.shutdown()
        server.server_close()

    document.write_text(json.dumps({"swagger": "2.0", "paths": {}}))
    lab = Lab(root, env=sim.env(), state_dir=state_dir)
    try:
        assert any("odd.json has version 2.0; OpenAPI 3 is needed" in e for e in lab.profiles.errors), lab.profiles.errors
    finally:
        lab.close()
