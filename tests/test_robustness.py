import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import path as cli
from core import __version__, cache
from core.config import load_config, validate_config, DEFAULTS
from core.models import Finding, new_report
from output.console import print_report
from output.html_report import render_html
from output.summary import format_summary, summarize
from sources import profiles
import copy


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(argv)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


def finding(kind, value, source="https://github.com/bob", evidence="e", **kw):
    return Finding(kind=kind, value=value, source=source, evidence=evidence, **kw)


class CLI(unittest.TestCase):
    def test_version(self):
        code, out, _ = run(["--version"])
        self.assertEqual(code, 0)
        self.assertIn(__version__, out)

    def test_empty_and_bad_targets(self):
        for target in ("", "   ", "x" * 200, "bad\x07name"):
            with self.subTest(target=target):
                code, _, err = run(["trace", target])
                self.assertEqual(code, 2)
                self.assertIn("[-]", err)

    def test_url_without_scheme_gets_https(self):
        seen = {}

        def scan(url):
            seen["url"] = url
            return new_report(url)

        with mock.patch.object(cli, "run_url_scan", side_effect=scan), mock.patch.object(cli, "print_banner"):
            code, _, _ = run(["-url", "example.com/page"])
        self.assertEqual(code, 0)
        self.assertEqual(seen["url"], "https://example.com/page")

    def test_invalid_config_is_reported_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"http": {"timeout": -1}, "trace": {"queries": []}}))
            code, _, err = run(["--config", str(bad), "trace", "bob"])
        self.assertEqual(code, 2)
        self.assertIn("http.timeout", err)
        self.assertIn("trace.queries", err)

    def test_missing_config_file(self):
        code, _, err = run(["--config", "/nonexistent/none.json", "trace", "bob"])
        self.assertEqual(code, 2)
        self.assertIn("Config not found", err)

    def test_keyboard_interrupt(self):
        with mock.patch.object(cli, "run_trace", side_effect=KeyboardInterrupt), \
             mock.patch.object(cli, "print_banner"):
            code, _, err = run(["trace", "bob"])
        self.assertEqual(code, 130)
        self.assertIn("Interrupted", err)

    def test_failure_returns_one(self):
        with mock.patch.object(cli, "run_trace", side_effect=RuntimeError("boom")), \
             mock.patch.object(cli, "print_banner"):
            code, _, err = run(["trace", "bob"])
        self.assertEqual(code, 1)
        self.assertIn("boom", err)

    def test_outputs_are_written_and_errors_reported(self):
        report = new_report("bob")
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(cli, "run_trace", return_value=report), mock.patch.object(cli, "print_banner"):
            json_path = Path(tmp) / "sub" / "r.json"
            html_path = Path(tmp) / "r.html"
            code, _, _ = run(["trace", "bob", "--json", str(json_path), "--html", str(html_path)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(json_path.read_text(encoding="utf-8"))["version"], __version__)
            self.assertIn("<html", html_path.read_text(encoding="utf-8"))
            code, _, err = run(["trace", "bob", "--json", tmp])
            self.assertEqual(code, 1)
            self.assertIn("Could not save", err)

    def test_clear_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            load_config(overrides={"cache": {"enabled": True, "dir": tmp + "/c"}})
            cache.store("https://a.example/", None, {"ok": True, "status": 200, "final_url": "x",
                                                     "headers": {}, "data": b"hi", "truncated": False})
            self.assertIsNotNone(cache.load("https://a.example/", None))
            with mock.patch("path.load_config", return_value=None):
                code, out, _ = run(["--clear-cache"])
            self.assertEqual(code, 0)
            self.assertIn("1 entries", out)
            self.assertIsNone(cache.load("https://a.example/", None))

    def test_clear_cache_never_touches_foreign_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / "notes.txt"
            keep.write_text("keep")
            nested = Path(tmp) / "docs" / "a.json"
            nested.parent.mkdir()
            nested.write_text("{}")
            load_config(overrides={"cache": {"dir": tmp}})
            self.assertEqual(cache.clear(), 0)
            self.assertTrue(keep.exists() and nested.exists())


class ConfigValidation(unittest.TestCase):
    def test_defaults_are_valid(self):
        self.assertEqual(validate_config(copy.deepcopy(DEFAULTS)), [])

    def test_catches_type_and_range_mistakes(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["http"]["retries"] = 1.5
        cfg["cache"]["enabled"] = "yes"
        cfg["profiles"]["platforms"] = "GitHub"
        cfg["trace"]["min_profile_match"] = "close"
        cfg["profiles"]["workers"] = True
        text = " ".join(validate_config(cfg))
        for key in ("http.retries", "cache.enabled", "profiles.platforms", "min_profile_match", "profiles.workers"):
            self.assertIn(key, text)


class Probes(unittest.TestCase):
    def test_blocked_label(self):
        label = profiles._api_label({"ok": False, "status": 403, "error": "HTTP 403: Forbidden"}, False)
        self.assertIn("blocked", label)
        self.assertTrue(profiles._api_label({"ok": False, "status": 500, "error": "HTTP 500"}, False).startswith("?"))
        self.assertEqual(profiles._api_label({"ok": False, "status": 404, "error": "x"}, False), "-")

    def test_codeberg_is_not_probed_by_default(self):
        self.assertNotIn("Codeberg", DEFAULTS["profiles"]["platforms"])
        self.assertIn("Codeberg", profiles.PROBES)


class Summary(unittest.TestCase):
    def report(self):
        r = new_report("bob")
        r.findings = [
            finding("social", "GitHub: https://github.com/bob"),
            finding("linked_social", "GitHub: https://github.com/Bob"),
            finding("social", "X: https://x.com/bob"),
            finding("email", "a@b.dev"), finding("email", "A@b.dev"),
            finding("name", "Bob B"),
            finding("link", "https://bob.dev", evidence="Website from GitHub public profile"),
            finding("correlation", "GitHub, X"),
        ]
        return r

    def test_counts(self):
        counts = summarize(self.report())
        self.assertEqual(counts, {"profiles": 2, "emails": 1, "names": 1, "websites": 1,
                                  "breaches": 0, "same_person_groups": 1})
        self.assertEqual(format_summary(counts),
                         "2 profiles, 1 email, 1 name, 1 website, 1 likely same-person group")
        self.assertEqual(format_summary(summarize(new_report("x"))), "")

    def test_shown_in_console_and_html(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            print_report(self.report())
        self.assertIn("Summary:  2 profiles", buffer.getvalue())
        self.assertIn("Summary: 2 profiles", render_html(self.report()))


class AuditFixes(unittest.TestCase):
    def setUp(self):
        load_config(overrides={"cache": {"enabled": False}})

    def test_email_regex_is_not_quadratic(self):
        import time
        from extractors.email import extract_emails
        started = time.monotonic()
        extract_emails("!a" * 200_000 + "@")
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(extract_emails("x John.Doe+x@mail.example.co.uk y"),
                         ["John.Doe+x@mail.example.co.uk"])

    def test_findings_strip_terminal_escapes(self):
        f = finding("text", "a\x1b]52;c;ZXZpbA==\x07b\x9b31m\u202ec", source="https://x.dev/\x1b[2J")
        self.assertEqual(f.value, "a]52;c;ZXZpbA==b31mc")
        self.assertEqual(f.source, "https://x.dev/[2J")
        self.assertEqual(finding("text", "line1\nline2\ttab").value, "line1\nline2\ttab")

    def test_links_with_control_characters_are_dropped(self):
        from extractors.links import extract_links
        html = '<a href="https://ok.dev/a">a</a><a href="https://bad.dev/\x1b[31m">b</a>'
        self.assertEqual(extract_links(html, "https://ok.dev/"), ["https://ok.dev/a"])

    def test_json_stdout_contains_only_json(self):
        report = new_report("bob")
        with mock.patch.object(cli, "run_trace", return_value=report):
            code, out, err = run(["trace", "bob", "--json", "-"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["target"], "bob")
        self.assertIn("Target: bob", err)

    def test_url_and_trace_together_is_exit_code_2(self):
        code, _, err = run(["-url", "https://a.dev/", "trace", "bob"])
        self.assertEqual(code, 2)
        self.assertIn("not allowed", err)

    def test_url_too_long(self):
        code, _, err = run(["-url", "https://a.dev/" + "x" * 3000])
        self.assertEqual(code, 2)
        self.assertIn("too long", err)

    def test_config_in_working_directory_is_ignored(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "config.json").write_text(json.dumps({"breaches": {"enabled": True}}))
            previous = os.getcwd()
            os.chdir(tmp)
            try:
                cfg = load_config()
            finally:
                os.chdir(previous)
        self.assertFalse(cfg["breaches"]["enabled"])

    def test_config_section_types_are_validated(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["trace"] = 1
        self.assertIn("trace must be a JSON object", " ".join(validate_config(cfg)))
        cfg = copy.deepcopy(DEFAULTS)
        cfg["sources"]["bing"]["limit"] = "ten"
        cfg["cache"]["dir"] = ""
        text = " ".join(validate_config(cfg))
        self.assertIn("sources.bing.limit", text)
        self.assertIn("cache.dir", text)

    def test_local_config_must_be_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "config.local.json").write_text("[1, 2]")
            with mock.patch("core.config.DEFAULT_CONFIG_PATH", Path(tmp) / "config.json"):
                with self.assertRaises(SystemExit) as ctx:
                    load_config()
        self.assertIn("must contain a JSON object", str(ctx.exception.code))

    def test_relative_cache_dir_is_inside_project(self):
        load_config(overrides={"cache": {"dir": ".path_cache"}})
        self.assertEqual(cache.cache_root(), cache.PROJECT_ROOT / ".path_cache")

    def test_clear_cache_keeps_unrelated_two_letter_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "go").mkdir()
            load_config(overrides={"cache": {"dir": tmp}})
            cache.clear()
            self.assertTrue((Path(tmp) / "go").is_dir())

    def test_technical_email_is_not_a_strong_link(self):
        from core.correlate import correlate_profiles
        r = new_report("bob")
        r.findings = [
            finding("social", "GitHub: https://github.com/bob", source="https://github.com/bob"),
            finding("social", "X: https://x.com/bob", source="https://x.com/bob"),
            finding("email", "support@host.dev", source="https://github.com/bob", classification="technical"),
            finding("email", "support@host.dev", source="https://x.com/bob", classification="technical"),
        ]
        correlate_profiles(r, "bob")
        self.assertFalse([f for f in r.findings if f.kind == "correlation"])

    def test_linked_pages_limit_counts_failed_fetches(self):
        from core import engine
        load_config(overrides={"cache": {"enabled": False}, "scan": {"max_linked_pages": 2}})
        failing = {"error": "HTTP 404", "final_url": "", "content_type": "", "text": ""}
        links = [f"https://a.dev/about{i}" for i in range(10)]
        with mock.patch("core.engine.fetch_url", return_value=failing) as fetch:
            with contextlib.redirect_stdout(io.StringIO()):
                engine.scan_linked_pages(links)
        self.assertEqual(fetch.call_count, 2)

    def test_finding_index_survives_list_replacement(self):
        from core import engine
        r = new_report("bob")
        engine._add_finding(r, finding("text", "one"))
        r.findings = [finding("text", "two"), finding("text", "three")]
        engine._add_finding(r, finding("text", "one"))
        self.assertEqual([f.value for f in r.findings], ["two", "three", "one"])

    def test_discord_code_rejects_trailing_newline(self):
        from sources import discord
        with mock.patch("sources.discord.fetch") as fetch:
            self.assertIsNone(discord.invite_info("abc\n"))
        fetch.assert_not_called()



class AuditFixTests(unittest.TestCase):
    def test_site_brand_multipart_tld(self):
        from core.engine import _site_brand
        self.assertEqual(_site_brand("https://www.bbc.co.uk/news"), "bbc")
        self.assertEqual(_site_brand("https://github.com/x"), "github")

    def test_add_finding_dedup_and_index(self):
        from core.engine import _add_finding
        from core.models import Finding, Report
        report = Report(target="t", started_at="now", findings=[])
        make = lambda kind, value, source: Finding(kind=kind, value=value, source=source, source_type="web", confidence="high", evidence="e")
        _add_finding(report, make("email", "A@x.com", "https://a.example/"))
        _add_finding(report, make("email", "a@x.com", "https://b.example/"))
        _add_finding(report, make("link", "https://x.example", "https://a.example/#frag"))
        _add_finding(report, make("link", "https://x.example", "https://a.example/"))
        _add_finding(report, make("link", "https://y.example", "https://a.example/"))
        self.assertEqual(len(report.findings), 3)

    def test_cache_load_survives_broken_payload(self):
        import json, tempfile
        from core import cache
        from core.config import load_config
        with tempfile.TemporaryDirectory() as tmp:
            load_config(None, {"cache": {"enabled": True, "dir": tmp}})
            path = cache._path("https://example.com/", None)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"stored_at": 9999999999}), encoding="utf-8")
            self.assertIsNone(cache.load("https://example.com/", None))
            path.write_text("[1, 2]", encoding="utf-8")
            self.assertIsNone(cache.load("https://example.com/", None))

    def test_result_key_keeps_path_case(self):
        from sources import _result_key
        self.assertNotEqual(_result_key("https://a.com/Abc"), _result_key("https://a.com/abc"))
        self.assertEqual(_result_key("https://A.com/x/"), _result_key("https://a.com/x"))


class RepeatCleanupTests(unittest.TestCase):
    def _report(self, findings):
        from core.models import Report
        return Report(target="durov", started_at="now", findings=findings)

    def _f(self, kind, value, source):
        from core.models import Finding
        return Finding(kind=kind, value=value, source=source, evidence="e", confidence="medium", source_type="social_profile")

    def _clean(self, findings):
        from core.cleanup import clean_report
        from core.config import load_config
        load_config(None, {"cache": {"enabled": False}})
        report = self._report(findings)
        clean_report(report)
        return report.findings

    def test_og_title_repeating_title_is_dropped(self):
        items = self._clean([
            self._f("linked_title", "Pavel Durov (@durov) / X", "https://x.com/durov"),
            self._f("linked_og_title", "Pavel Durov (@durov) on X", "https://x.com/durov"),
        ])
        self.assertEqual([f.kind for f in items], ["linked_title"])

    def test_different_og_title_is_kept(self):
        items = self._clean([
            self._f("linked_title", "Telegram: View @Durov", "https://t.me/Durov"),
            self._f("linked_og_title", "Pavel Durov", "https://t.me/Durov"),
        ])
        self.assertEqual(len(items), 2)

    def test_search_result_for_listed_profile_is_dropped(self):
        items = self._clean([
            self._f("social", "X: https://x.com/durov", "https://x.com/durov"),
            self._f("web_result", "Pavel Durov (@durov) / X", "https://x.com/durov"),
            self._f("web_result", "Pavel Durov - Wikipedia", "https://en.wikipedia.org/wiki/Pavel_Durov"),
        ])
        self.assertEqual([f.kind for f in items], ["social", "web_result"])

    def test_merged_text_block_is_cut_before_next_block(self):
        first = "Pavel Durov @durov Nov 25 He paid $1,000,000 for @liar and I think he is trustworthy " \
                "Pavel Durov @durov Nov 24 Someone offered me $1M for the @liar username but it'…"
        second = "Pavel Durov @durov Nov 24 Someone offered me $1M for the @liar username on Telegram"
        items = self._clean([
            self._f("linked_text", first, "https://x.com/durov"),
            self._f("linked_text", second, "https://x.com/durov"),
        ])
        self.assertEqual(len(items), 2)
        self.assertNotIn("Nov 24", items[0].value)
        self.assertIn("Nov 25", items[0].value)

    def test_boilerplate_and_dangling_titles_are_junk(self):
        items = self._clean([
            self._f("linked_description", "GitHub is where durov builds software.", "https://github.com/durov"),
            self._f("linked_og_title", "Durov -", "https://habr.com/ru/users/Durov/"),
        ])
        self.assertEqual(items, [])

    def test_site_own_accounts_are_recognised(self):
        from core.engine import _is_site_account
        self.assertTrue(_is_site_account("Habr_com", "habr"))
        self.assertTrue(_is_site_account("habr", "habr"))
        self.assertFalse(_is_site_account("habrfan", "habr"))
        self.assertFalse(_is_site_account("durov", "habr"))


if __name__ == "__main__":
    unittest.main()
