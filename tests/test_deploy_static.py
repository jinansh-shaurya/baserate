"""Static deploy verification (Docker unavailable in dev env).

Asserts the Dockerfile/compose/healthcheck contract without building:
non-root, healthcheck wired, mock-by-default, batch run-to-completion
behind a profile, no secrets, scale-to-zero shape. Also exercises
healthcheck.check() against a real local HTTP server and a dead port.
"""
import functools
import http.server
import importlib.util
import json
import re
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(name):
    return (ROOT / name).read_text()


def load_healthcheck():
    spec = importlib.util.spec_from_file_location(
        "healthcheck", ROOT / "deploy" / "healthcheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestDockerfile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.df = read("Dockerfile")

    def test_non_root_user(self):
        self.assertIn("USER baserate", self.df)
        self.assertNotRegex(self.df, r"(?m)^USER root")

    def test_healthcheck_wired(self):
        self.assertIn("HEALTHCHECK", self.df)
        self.assertIn("deploy/healthcheck.py", self.df)

    def test_mock_default_and_no_secrets(self):
        self.assertIn("NEBIUS_MODE=mock", self.df)
        self.assertNotRegex(self.df, r"NEBIUS_API_KEY\s*=\s*\S")
        self.assertNotIn("COPY .env", self.df)
        self.assertNotIn("COPY . .", self.df)

    def test_copies_demo_and_batch_code(self):
        for path in ("frontend/", "src/", "deploy/healthcheck.py"):
            self.assertIn(f"COPY {path}", self.df)

    def test_cmd_serves_frontend_on_port(self):
        self.assertIn("http.server", self.df)
        self.assertIn("--directory frontend", self.df)
        self.assertIn("EXPOSE 8000", self.df)


class TestCompose(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cx = read("docker-compose.yml")

    def test_demo_and_batch_services(self):
        self.assertRegex(self.cx, r"(?m)^  demo:")
        self.assertRegex(self.cx, r"(?m)^  batch:")

    def test_batch_is_profile_gated_run_to_completion(self):
        self.assertIn('profiles: ["batch"]', self.cx)
        self.assertIn('restart: "no"', self.cx)
        self.assertIn("--mock-demo", self.cx)  # safe default, no spend

    def test_demo_healthcheck_and_hardening(self):
        self.assertIn("healthcheck:", self.cx)
        self.assertIn("read_only: true", self.cx)
        self.assertIn("no-new-privileges:true", self.cx)

    def test_no_live_default(self):
        self.assertNotIn("NEBIUS_MODE: live", self.cx)
        self.assertIn("${NEBIUS_MODE:-mock}", self.cx)


class TestDockerignore(unittest.TestCase):
    def test_secrets_and_fetched_data_excluded(self):
        lines = {l.strip() for l in read(".dockerignore").splitlines()}
        for entry in (".env", ".git", "build/", "proof_output/"):
            self.assertIn(entry, lines)


class TestHealthcheckBehaviour(unittest.TestCase):
    def serve(self, files):
        tmp = tempfile.TemporaryDirectory()
        for name, content in files.items():
            (Path(tmp.name) / name).write_text(content)
        handler = functools.partial(
            http.server.SimpleHTTPRequestHandler, directory=tmp.name)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(tmp.cleanup)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_healthy_demo(self):
        base = self.serve({
            "index.html": "<title>BaseRate</title>",
            "data.json": json.dumps({"tickers": {"NVDA": {}}}),
        })
        ok, _ = load_healthcheck().check(base)
        self.assertTrue(ok)

    def test_broken_data_is_unhealthy(self):
        base = self.serve({
            "index.html": "<title>BaseRate</title>",
            "data.json": json.dumps({"tickers": {}}),
        })
        ok, _ = load_healthcheck().check(base)
        self.assertFalse(ok)

    def test_dead_port_is_unhealthy(self):
        ok, _ = load_healthcheck().check("http://127.0.0.1:1", timeout=1)
        self.assertFalse(ok)

    def test_real_frontend_is_healthy(self):
        handler = functools.partial(
            http.server.SimpleHTTPRequestHandler,
            directory=str(ROOT / "frontend"))
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        ok, msg = load_healthcheck().check(
            f"http://127.0.0.1:{srv.server_address[1]}")
        self.assertTrue(ok, msg)


if __name__ == "__main__":
    unittest.main()
