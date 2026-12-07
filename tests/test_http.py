import io
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import load_config
from core.http import (
    _SafeRedirectHandler,
    _release_response_bytes,
    _reserve_response_bytes,
    _take_request_slot,
    bind_context,
    _validate_public_url,
    fetch,
    request_budget,
)


class URLValidation(unittest.TestCase):
    def setUp(self):
        load_config()

    def test_rejects_non_http_schemes(self):
        self.assertIsNotNone(_validate_public_url("file:///etc/passwd"))

    def test_rejects_credentials(self):
        self.assertIsNotNone(_validate_public_url("https://user:pass@example.com/"))

    def test_rejects_non_public_ip_literals(self):
        for address in ("127.0.0.1", "10.0.0.1", "169.254.1.1", "::1", "fc00::1", "::ffff:127.0.0.1"):
            with self.subTest(address=address):
                self.assertIsNotNone(_validate_public_url(f"http://{address}/"))

    @mock.patch("core.http.socket.getaddrinfo")
    def test_rejects_hostname_with_non_public_resolution(self, resolve):
        resolve.return_value = [
            (2, 1, 6, "", ("93.184.216.34", 80)),
            (2, 1, 6, "", ("192.168.1.2", 80)),
        ]
        self.assertIsNotNone(_validate_public_url("http://example.com/"))

    @mock.patch("core.http.socket.getaddrinfo")
    def test_accepts_public_hostname_resolution(self, resolve):
        resolve.return_value = [(2, 1, 6, "", ("93.184.216.34", 80))]
        self.assertIsNone(_validate_public_url("http://example.com/"))

    def test_redirect_handler_rejects_private_destination(self):
        handler = _SafeRedirectHandler()
        with self.assertRaises(URLError):
            handler.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1/")

    def test_fetch_rejects_private_destination_before_network_access(self):
        with mock.patch("core.http.build_opener") as build_opener, \
             mock.patch("core.http.cache.load", return_value=None):
            result = fetch("http://127.0.0.1/")
        self.assertFalse(result["ok"])
        self.assertIn("non-public", result["error"])
        build_opener.assert_not_called()

    def test_request_budget_limits_requests_and_response_bytes(self):
        load_config(overrides={"http": {
            "max_requests_per_run": 1,
            "max_total_response_bytes": 8,
        }})

        @request_budget
        def check_budget():
            self.assertIsNone(_take_request_slot())
            self.assertEqual(_take_request_slot(), "Maximum HTTP requests per scan reached")
            reserved = _reserve_response_bytes(6)
            self.assertEqual(reserved, 6)
            _release_response_bytes(reserved, 4)
            self.assertEqual(_reserve_response_bytes(6), 4)
            self.assertEqual(_reserve_response_bytes(6), 0)

        check_budget()

    def test_request_budget_stops_after_deadline(self):
        load_config(overrides={"http": {"max_run_seconds": 1}})

        @request_budget
        def check_deadline():
            self.assertEqual(_take_request_slot(), "Maximum scan time reached")

        with mock.patch("core.http.time.monotonic", side_effect=[100.0, 102.0]):
            check_deadline()


class BudgetIsolation(unittest.TestCase):
    def setUp(self):
        load_config(overrides={"http": {"max_requests_per_run": 2}})

    def test_parallel_runs_keep_separate_counters(self):
        ready = threading.Barrier(2)
        outcomes = []

        @request_budget
        def run():
            ready.wait(timeout=5)
            first = _take_request_slot()
            second = _take_request_slot()
            third = _take_request_slot()
            outcomes.append((first, second, third))

        threads = [threading.Thread(target=run) for _ in range(2)]

        with mock.patch("builtins.print"):
            for thread in threads:
                thread.start()

            for thread in threads:
                thread.join()

        self.assertEqual(len(outcomes), 2)

        for first, second, third in outcomes:
            self.assertIsNone(first)
            self.assertIsNone(second)
            self.assertEqual(third, "Maximum HTTP requests per scan reached")

    def test_budget_reaches_pool_threads_only_when_bound(self):
        @request_budget
        def run():
            with ThreadPoolExecutor(max_workers=1) as pool:
                bound = pool.submit(bind_context(_take_request_slot)).result()
                bound_again = pool.submit(bind_context(_take_request_slot)).result()
                bound_over = pool.submit(bind_context(_take_request_slot)).result()
                unbound = pool.submit(_take_request_slot).result()

            return bound, bound_again, bound_over, unbound

        with mock.patch("builtins.print"):
            bound, bound_again, bound_over, unbound = run()

        self.assertIsNone(bound)
        self.assertIsNone(bound_again)
        self.assertEqual(bound_over, "Maximum HTTP requests per scan reached")
        self.assertIsNone(unbound)


class FetchBody(unittest.TestCase):
    def setUp(self):
        load_config(overrides={"cache": {"enabled": False}})

    def response(self, payload):
        def reply_for(*_, **__):
            body = io.BytesIO(payload)
            reply = mock.MagicMock()
            reply.__enter__.return_value = reply
            reply.status = 200
            reply.geturl.return_value = "https://example.com/"
            reply.headers = {}
            reply.read1.side_effect = body.read1
            return reply

        opener = mock.MagicMock()
        opener.open.side_effect = reply_for
        return opener

    @mock.patch("core.http._validate_public_url", return_value=None)
    def test_reads_body_and_flags_truncation(self, _):
        load_config(overrides={"cache": {"enabled": False}, "http": {"max_response_bytes": 10}})
        with mock.patch("core.http.build_opener", return_value=self.response(b"x" * 10)):
            result = fetch("https://example.com/")
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"], b"x" * 10)
        self.assertFalse(result["truncated"])
        with mock.patch("core.http.build_opener", return_value=self.response(b"x" * 25)):
            result = fetch("https://example.com/")
        self.assertEqual(result["data"], b"x" * 10)
        self.assertTrue(result["truncated"])

    @mock.patch("core.http._validate_public_url", return_value=None)
    def test_budget_counts_fetches(self, _):
        load_config(overrides={"cache": {"enabled": False}, "http": {"max_requests_per_run": 2}})

        @request_budget
        def run():
            with mock.patch("core.http.build_opener", return_value=self.response(b"ok")):
                return [fetch("https://example.com/")["ok"] for _ in range(3)], \
                       fetch("https://example.com/")["error"]

        results, error = run()
        self.assertEqual(results, [True, True, False])
        self.assertEqual(error, "Maximum HTTP requests per scan reached")

    @mock.patch("core.http._validate_public_url", return_value=None)
    def test_slow_body_stops_at_run_deadline(self, _):
        load_config(overrides={"cache": {"enabled": False}, "http": {"max_run_seconds": 5}})
        reply = mock.MagicMock()
        reply.__enter__.return_value = reply
        reply.status = 200
        reply.geturl.return_value = "https://example.com/"
        reply.headers = {}
        reply.read1.return_value = b"x"
        opener = mock.MagicMock()
        opener.open.return_value = reply
        clock = iter([0.0, 0.0, 0.0, 1.0, 2.0, 10.0] + [10.0] * 20)

        @request_budget
        def run():
            with mock.patch("core.http.build_opener", return_value=opener):
                return fetch("https://example.com/")

        with mock.patch("core.http.time.monotonic", side_effect=lambda: next(clock)):
            result = run()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "Maximum scan time reached")
        self.assertLessEqual(reply.read1.call_count, 3)

    @mock.patch("core.http._validate_public_url", return_value=None)
    def test_http_error_is_closed(self, _):
        load_config(overrides={"cache": {"enabled": False}, "http": {"retries": 0}})
        error = HTTPError("https://example.com/", 404, "Not Found", {}, io.BytesIO(b""))
        opener = mock.MagicMock()
        opener.open.side_effect = error
        with mock.patch("core.http.build_opener", return_value=opener), \
             mock.patch.object(error, "close") as close:
            result = fetch("https://example.com/")
        self.assertEqual(result["status"], 404)
        close.assert_called_once()

    @mock.patch("core.http._validate_public_url", return_value=None)
    def test_cache_failure_keeps_good_response(self, _):
        load_config(overrides={"cache": {"enabled": False}})
        with mock.patch("core.http.build_opener", return_value=self.response(b"ok")), \
             mock.patch("core.http.cache.store", side_effect=RuntimeError("disk")):
            result = fetch("https://example.com/")
        self.assertTrue(result["ok"])
        self.assertIsNone(result["error"])


class DNSPinning(unittest.TestCase):
    def test_connection_uses_validated_address_only(self):
        from core import http as core_http

        answers = iter([
            [(2, 1, 6, "", ("93.184.216.34", 443))],
            [(2, 1, 6, "", ("127.0.0.1", 443))],
        ])
        with mock.patch("core.http.socket.getaddrinfo", side_effect=lambda *a, **k: next(answers)), \
             mock.patch("core.http.socket.create_connection") as connect:
            core_http._pinned_connection(("rebind.example", 443), 5)
            connect.assert_called_once_with(("93.184.216.34", 443), 5)
            with self.assertRaises(OSError):
                core_http._pinned_connection(("rebind.example", 443), 5)
        self.assertEqual(connect.call_count, 1)

    def test_opener_uses_pinned_connections(self):
        from core import http as core_http

        req = mock.MagicMock()
        req.has_proxy.return_value = False
        req._tunnel_host = None
        handler = core_http._SafeHTTPSHandler()
        with mock.patch.object(handler, "do_open") as do_open:
            handler.https_open(req)
        self.assertIs(do_open.call_args[0][0], core_http._PinnedHTTPSConnection)
        handler = core_http._SafeHTTPHandler()
        with mock.patch.object(handler, "do_open") as do_open:
            handler.http_open(req)
        self.assertIs(do_open.call_args[0][0], core_http._PinnedHTTPConnection)


if __name__ == "__main__":
    unittest.main()
