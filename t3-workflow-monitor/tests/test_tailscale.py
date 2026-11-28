"""HTTP boundary checks for explicitly configured private Tailscale access."""

import argparse
import json
import threading
import unittest

import test_monitor as fixtures
from test_monitor import FixtureCase, m


ORIGIN = "https://example-host.example-tail.ts.net:8876"
HOST = "example-host.example-tail.ts.net:8876"


class TailscaleOriginTests(unittest.TestCase):
    def test_accepts_only_an_exact_https_tailnet_origin(self):
        self.assertEqual(m.tailscale_origin(ORIGIN), ORIGIN)
        self.assertEqual(m.tailscale_origin("https://host.tail.ts.net:443"), "https://host.tail.ts.net")
        invalid = ["http://host.tail.ts.net", "https://host.example", "https://*.tail.ts.net",
                   ORIGIN + "/", ORIGIN + "\n", ORIGIN + "?x=1", ORIGIN + "#x",
                   "https://user@host.tail.ts.net", "https://host.tail.ts.net:0",
                   "https://host.tail.ts.net:65536", "https://host.tail.ts.net.evil.example",
                   "https://-host.tail.ts.net", "https://host..ts.net"]
        for value in invalid:
            with self.subTest(origin=value), self.assertRaises(argparse.ArgumentTypeError):
                m.tailscale_origin(value)

    def test_cli_requires_explicit_configuration(self):
        self.assertIsNone(m.parse_args([]).tailscale_origin)
        self.assertEqual(m.parse_args(["--tailscale-origin", ORIGIN]).tailscale_origin, ORIGIN)


class TailscaleHttpTests(FixtureCase):
    request = fixtures.HttpTests.request

    def setUp(self):
        super().setUp()
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.commit()
        index = self.dir / "index.html"
        index.write_text("<!doctype html><title>Private monitor</title>")
        self.server = m.MonitorServer(
            0, m.StateSampler(self.fx.path, self.dir), m.ThemeCache(self.dir),
            trusted_tailscale_origin=ORIGIN,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        super().tearDown()

    def test_tailnet_page_and_same_origin_api_work_with_loopback_binding(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("GET", "/", host=HOST)[0], 200)
        status, headers, body = self.request(
            "GET", "/api/state", {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}, host=HOST,
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["agents"][0]["id"], "t3-local:thread:root")
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(self.request("GET", "/health")[0], 200)

    def test_other_hosts_origins_and_cross_site_api_requests_stay_forbidden(self):
        for host in ("other.example-tail.ts.net:8876", HOST + ".evil.example", "example-host.example-tail.ts.net"):
            self.assertEqual(self.request("GET", "/api/state", host=host)[0], 403)
        for origin in ("http://" + HOST, ORIGIN + ".evil.example", "null"):
            self.assertEqual(self.request("GET", "/api/state", {"Origin": origin}, host=HOST)[0], 403)
        for site in ("same-site", "cross-site"):
            self.assertEqual(self.request("GET", "/api/state", {"Sec-Fetch-Site": site}, host=HOST)[0], 403)
        self.assertEqual(self.request("POST", "/api/state", host=HOST)[0], 405)

    def test_external_link_can_open_the_page_but_cannot_fetch_data(self):
        navigation = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate",
                      "Sec-Fetch-Dest": "document"}
        for path in ("/", "/index.html"):
            self.assertEqual(self.request("GET", path, navigation, host=HOST)[0], 200)
        for path in ("/api/state", "/api/theme", "/health"):
            self.assertEqual(self.request("GET", path, navigation, host=HOST)[0], 403)
        for destination in ("iframe", "empty"):
            headers = dict(navigation, **{"Sec-Fetch-Dest": destination})
            self.assertEqual(self.request("GET", "/", headers, host=HOST)[0], 403)
        fetch = dict(navigation, **{"Sec-Fetch-Mode": "cors"})
        self.assertEqual(self.request("GET", "/", fetch, host=HOST)[0], 403)
        self.assertEqual(self.request("GET", "/", navigation, host="evil.example")[0], 403)
        foreign_origin = dict(navigation, Origin="https://evil.example")
        self.assertEqual(self.request("GET", "/", foreign_origin, host=HOST)[0], 403)


if __name__ == "__main__":
    unittest.main()
