"""Installing Immich and Paperless on the family's Ubuntu server. Docker and the services are faked.

Run: python -m unittest discover -s tests
"""

import importlib
import json
import os
import tempfile
import unittest
from unittest import mock

HOME = os.environ.get("MILES_HOME") or tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

from miles import config, homeserver, net  # noqa: E402

tf = importlib.import_module("test_family")

EXAMPLE_ENV = b"UPLOAD_LOCATION=./library\nDB_DATA_LOCATION=./postgres\nIMMICH_VERSION=v3\nDB_PASSWORD=postgres\n" \
              b"DB_USERNAME=postgres\nDB_DATABASE_NAME=immich\n# TZ=Etc/UTC\n"


class FakeServices:
    def __init__(self, admin_exists=False):
        self.calls, self.admin_exists = [], admin_exists

    def __call__(self, method, url, json_body=None, raw=False, timeout=None, headers=None, **kw):
        self.calls.append((method, url, json_body, headers))
        if url.endswith("docker-compose.yml"):
            return b"services:\n  immich-server: {}\n", {}
        if url.endswith("example.env"):
            return EXAMPLE_ENV, {}
        if url.endswith("/api/server/ping"):
            return b'{"res":"pong"}', {}
        if url.endswith("/api/auth/admin-sign-up"):
            if self.admin_exists:
                raise net.HttpError(400, "The server already has an admin")
            return {"id": "u1"}
        if url.endswith("/api/auth/login"):
            return {"accessToken": "tok"}
        if url.endswith("/api/api-keys"):
            return {"secret": "immich-key", "apiKey": {}}
        if url.endswith(":8000/api/"):
            raise net.HttpError(401, "login required")      # up, just wants a login
        if url.endswith("/api/token/"):
            return {"token": "paperless-token"}
        raise AssertionError(url)


class HomeServerTests(unittest.TestCase):
    def setUp(self):
        tf.fresh()
        self.dir = tempfile.mkdtemp(prefix="miles-hs-")
        config.update(homeserver={"data_dir": self.dir}, family_name="The Jensens")
        self.runs = []
        self.p = [mock.patch.object(homeserver, "_run", side_effect=lambda cmd, **kw: self.runs.append((cmd, kw.get("cwd"))) or ""),
                  mock.patch.object(homeserver, "docker_ready", return_value=(True, "ok")),
                  mock.patch.object(homeserver, "_lan_host", return_value="100.64.1.2"),
                  mock.patch("time.sleep")]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_immich_small_server(self):
        fake = FakeServices()
        with mock.patch("miles.net.request", side_effect=fake), mock.patch.object(homeserver, "memory_gb", return_value=8), \
                mock.patch("miles.photos.connect", return_value=0) as connect:
            out = []
            result = homeserver.install_immich(out)
        env = (homeserver.data_dir() / "immich" / ".env").read_text()
        self.assertIn("IMMICH_VERSION=v3", env)                       # Immich's own pin, from example.env
        self.assertIn(f"UPLOAD_LOCATION={self.dir}/immich/library", env)
        self.assertNotIn("DB_PASSWORD=postgres", env)                 # a random database password
        self.assertEqual(oct(os.stat(homeserver.data_dir() / "immich" / ".env").st_mode)[-3:], "600")
        pull = [c for c, _ in self.runs if c[:3] == ["docker", "compose", "pull"]][0]
        self.assertNotIn("immich-machine-learning", pull)             # 8 GB: no face recognition
        self.assertIn("immich-server", pull)
        key_call = [c for c in fake.calls if c[1].endswith("/api/api-keys")][0]
        self.assertEqual(key_call[2]["permissions"], ["asset.read", "asset.view"])   # read-only
        connect.assert_called_with("http://127.0.0.1:2283", "immich-key")
        admin = homeserver.admin_logins()["immich"]
        self.assertEqual(admin["email"], "admin@jensens.home")
        self.assertEqual(result["url"], "http://100.64.1.2:2283")
        self.assertIn("face recognition", " ".join(out))

    def test_immich_existing_admin_without_our_login(self):
        with mock.patch("miles.net.request", side_effect=FakeServices(admin_exists=True)), \
                mock.patch.object(homeserver, "memory_gb", return_value=32):
            with self.assertRaisesRegex(homeserver.SetupError, "already has an admin"):
                homeserver.install_immich([])

    def test_paperless(self):
        with mock.patch("miles.net.request", side_effect=FakeServices()), \
                mock.patch("miles.paperless.connect", return_value=0) as connect:
            homeserver.install_paperless([])
        home = homeserver.data_dir() / "paperless"
        env = (home / "docker-compose.env").read_text()
        self.assertIn("PAPERLESS_ADMIN_USER=admin", env)
        self.assertIn(f"USERMAP_UID={os.getuid()}", env)
        self.assertIn("PAPERLESS_URL=http://100.64.1.2:8000", env)
        self.assertIn("${DB_PASSWORD}", (home / "docker-compose.yml").read_text())
        self.assertIn("DB_PASSWORD=", (home / ".env").read_text())
        connect.assert_called_with("http://127.0.0.1:8000", "paperless-token")
        self.assertEqual(homeserver.admin_logins()["paperless"]["username"], "admin")
        self.assertTrue(homeserver.installed("paperless"))

    def test_update_only_what_is_installed(self):
        (homeserver.data_dir() / "paperless").mkdir(parents=True)
        (homeserver.data_dir() / "paperless" / "docker-compose.yml").write_text("x")
        result = homeserver.update_all([])
        self.assertEqual(result, {"updated": ["paperless"]})
        self.assertEqual({str(cwd).rsplit("/", 1)[1] for _, cwd in self.runs}, {"paperless"})

    def test_logins_never_in_config(self):
        homeserver._save_admin("paperless", {"username": "admin", "password": "s3cret-pass"})
        self.assertNotIn("s3cret-pass", config.paths.config_file().read_text())


class DockerCheckTests(unittest.TestCase):
    def test_plain_explanations(self):
        with mock.patch("shutil.which", return_value=None):
            self.assertIn("sudo miles server-setup", homeserver.docker_ready()[1])
        with mock.patch("shutil.which", return_value="/usr/bin/docker"), \
                mock.patch.object(homeserver, "_run", side_effect=homeserver.SetupError("permission denied while trying to connect")):
            ok, why = homeserver.docker_ready()
        self.assertFalse(ok)
        self.assertIn("isn't allowed to use Docker", why)


class RemoteSettingsTests(unittest.TestCase):
    """The settings page also answers on the Tailscale address (headless servers), still behind the key."""

    def test_hosts_and_links(self):
        from miles import server
        tf.fresh()
        app = server.App(47999, install=False)
        app.remote_hosts = {"100.64.1.2"}
        H = server.make_handler(app)
        h = H.__new__(H)
        h.headers = {"Host": "100.64.1.2:47999"}
        self.assertTrue(h._host_ok())
        h.headers = {"Host": "evil.example:47999"}
        self.assertFalse(h._host_ok())
        h.headers = {"Host": "miles-box.tail1234.ts.net:47999"}
        self.assertTrue(h._host_ok())
        with mock.patch("miles.pages.tailscale_ip", return_value="100.64.1.2"):
            links = server.setup_links(47999)
        self.assertEqual(links["another device on Tailscale"], f"http://100.64.1.2:47999/?k={config.control_key()}")


if __name__ == "__main__":
    unittest.main()
