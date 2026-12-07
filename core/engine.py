from concurrent.futures import ThreadPoolExecutor

from core.cleanup import clean_report
from core.config import get_config
from core.correlate import correlate_profiles
from core.findings import (
    add_breach_findings,
    add_discord_invites,
    add_email_findings,
    add_finding,
    add_identity_findings,
    add_metadata_findings,
    add_profile_fields,
    add_social_findings,
    analyze_page,
    github_fields,
    host_matches,
    normalize_url,
)
from core.http import bind_context, request_budget
from core.models import Finding, new_report
from core.text import strip_controls
from extractors.email import extract_emails
from extractors.link_filter import is_interesting_link
from extractors.links import extract_links
from extractors.metadata import extract_metadata
from extractors.social import (
    extract_social_profiles,
    find_social_in_text,
    match_at_least,
    match_level,
    normalize_name,
)
from sources import run_search
from sources.profiles import PROBES, github_api, probe_profiles
from sources.web import fetch_url


def _announce_lookups(cfg, source_names):
    services = [f"search engines: {', '.join(source_names)}"]

    if cfg["profiles"].get("enabled"):
        platforms = [p for p in cfg["profiles"].get("platforms", []) if p in PROBES]
        services.append(f"profile probes: {', '.join(platforms)}")

    if cfg["breaches"].get("enabled"):
        services.append("XposedOrNot may receive eligible email addresses")

    print("[*] External lookups may receive the target identifier: " + "; ".join(services))


def _add_search_results(report, results, target, trace_cfg):
    norm_target = normalize_name(target)
    ignored = tuple(d.lower() for d in trace_cfg.get("ignore_domains", []))
    profiles = []
    dropped = 0

    for result in results:
        url, title, snippet = result["url"], result["title"], result.get("snippet", "")

        if ignored and host_matches(url, ignored):
            dropped += 1
            continue

        if trace_cfg["require_target_in_result"] and len(norm_target) >= 3:
            if norm_target not in normalize_name(f"{url} {title} {snippet}"):
                dropped += 1
                continue

        add_finding(
            report,
            Finding(
                kind="web_result",
                value=title,
                source=url,
                evidence=f"Search result ({result['source']}) for: {target}",
                confidence="medium",
                source_type="search_engine",
            ),
        )

        add_email_findings(
            report,
            extract_emails(f"{title} {snippet}"),
            url,
            "search_engine",
            "medium",
        )

        candidates = [url] + [p["found_as"] for p in find_social_in_text(snippet)]

        for profile in add_social_findings(report, candidates, url, "search_engine", target=target):
            profiles.append((match_level(profile["username"], target), profile))

    if dropped:
        print(f"[*] Dropped {dropped} search results that do not mention the target")

    return profiles


@request_budget
def run_trace(target: str, only_sources: list[str] | None = None):
    cfg = get_config()
    trace_cfg = cfg["trace"]
    report = new_report(target)

    source_names = only_sources or [
        name for name in cfg["sources"]["order"]
        if cfg["sources"].get(name, {}).get("enabled", True)
    ]

    _announce_lookups(cfg, source_names)
    print(f"[*] Tracing: {target}")

    queries = [q.replace("{target}", target) for q in trace_cfg["queries"]]
    results = run_search(target, queries, only=only_sources)

    if cfg["profiles"]["enabled"]:
        _probe_known_platforms(report, target)

    profiles = _add_search_results(report, results, target, trace_cfg)

    if trace_cfg["scan_social_profiles"]:
        _scan_profiles(report, target, profiles, trace_cfg)

    add_discord_invites(report)
    add_breach_findings(report)
    correlate_profiles(report, target)
    clean_report(report)

    return report


def _probe_known_platforms(report, target):
    print(f"[*] Probing known platforms for username: {target}")

    found = probe_profiles(target)
    cfg = get_config()

    for profile in found:
        variant = profile.get("variant")
        level = "low" if variant else "medium"

        add_finding(
            report,
            Finding(
                kind="social",
                value=f"{profile['platform']}: {profile['url']}",
                source=profile["url"],
                evidence=(
                    f"Profile '{profile['username']}' exists; spelling variant of '{target}', "
                    "may be a different person"
                    if variant else
                    f"Profile page exists for username '{target}' "
                    "(existence only: not verified to be the same person)"
                ),
                confidence=level,
                source_type="profile_probe",
            ),
        )

        fields = profile.get("fields") or {}

        if profile["platform"] == "GitHub" and cfg["profiles"]["github_api"]:
            data = github_api(profile["username"])

            if data:
                fields = github_fields(data)
                level = "low" if variant else "high"

        if fields:
            add_profile_fields(
                report,
                profile,
                fields,
                "profile_probe",
                level,
                extra_links=profile.get("proofs") or (),
            )

        if profile.get("html"):
            analyze_page(
                report,
                profile["html"],
                profile["url"],
                "profile_probe",
                "low" if variant else "medium",
                linked=True,
            )


def _scan_profiles(report, target, profiles, trace_cfg):
    minimum = trace_cfg["min_profile_match"]
    rank = {"exact": 0, "normalized": 1, "partial": 2}
    chosen = []
    seen = set()

    for level, profile in sorted(profiles, key=lambda x: rank.get(x[0], 9)):
        if not match_at_least(level, minimum) or profile["url"] in seen:
            continue

        seen.add(profile["url"])
        chosen.append(profile)

        if len(chosen) >= trace_cfg["max_profiles"]:
            break

    if not chosen:
        return

    workers = max(1, min(get_config()["profiles"].get("workers", 6), len(chosen)))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(bind_context(fetch_url), item["url"]) for item in chosen]
        pages = [future.result() for future in futures]

    for profile, page in zip(chosen, pages):
        print(f"[*] Reading profile: {profile['platform']} / {strip_controls(profile['username'])}")

        if page.get("error") or not page.get("text"):
            print(f"[-] Profile not readable: {page.get('error') or 'empty'}")
            continue

        if "text/html" not in page.get("content_type", "").lower():
            continue

        final_url = page.get("final_url", profile["url"])

        analyze_page(report, page["text"], final_url, "social_profile", "medium", linked=True)


def scan_linked_pages(
    links: list[str],
    max_links: int | None = None,
    seen: set | None = None,
    always: set | None = None,
):
    results = []
    attempts = 0

    if max_links is None:
        max_links = get_config()["scan"]["max_linked_pages"]

    if seen is None:
        seen = set()

    for link in links:
        norm_link = normalize_url(link)

        if norm_link in seen:
            continue

        seen.add(norm_link)

        if not (always and link in always) and not is_interesting_link(link):
            continue

        if attempts >= max_links:
            break

        attempts += 1

        print(f"[*] Scanning linked page: {strip_controls(link)}")

        page = fetch_url(link)

        if page.get("error"):
            print(f"[-] Failed to fetch linked page: {page['error']}")
            continue

        final_url = page.get("final_url", link)
        content_type = page.get("content_type", "")
        html = page.get("text", "")

        if "text/html" not in content_type.lower():
            continue

        if not html:
            continue

        results.append(
            {
                "url": final_url,
                "html": html,
            }
        )

    return results


def _add_link_findings(report, links, source):
    for link in links:
        add_finding(
            report,
            Finding(
                kind="link",
                value=link,
                source=source,
                evidence="Link extracted directly from scanned public URL",
                confidence="medium",
                source_type="direct_page",
            ),
        )


def _follow_links(report, links, final_url):
    seen = {normalize_url(final_url)}
    always = set()

    if get_config()["scan"]["follow_social_links"]:
        always = {p["found_as"] for p in extract_social_profiles(links)}

    for linked_page in scan_linked_pages(links, seen=seen, always=always):
        analyze_page(
            report,
            linked_page["html"],
            linked_page["url"],
            "linked_page",
            "medium",
            linked=True,
        )


def _scan_page(report, html, final_url):
    add_metadata_findings(report, extract_metadata(html), final_url, "direct_page", "high")
    add_email_findings(report, extract_emails(html), final_url, "direct_page", "high")

    links = extract_links(html, final_url)

    _add_link_findings(report, links, final_url)
    add_identity_findings(report, html, links, final_url, "direct_page", "medium")
    _follow_links(report, links, final_url)


@request_budget
def run_url_scan(url: str):
    report = new_report(url)

    print(f"[*] Fetching URL: {url}")

    page = fetch_url(url)

    if page.get("error"):
        add_finding(
            report,
            Finding(
                kind="error",
                value=page["error"],
                source=url,
                evidence="URL fetch failed",
                confidence="high",
                source_type="direct_page",
            ),
        )
        return report

    final_url = page.get("final_url", url)
    content_type = page.get("content_type", "")
    html = page.get("text", "")

    print(f"[*] HTTP status: {page.get('status')}")
    print(f"[*] Final URL: {final_url}")

    if "text/html" not in content_type.lower():
        add_finding(
            report,
            Finding(
                kind="page_type",
                value=content_type or "unknown",
                source=final_url,
                evidence="URL did not return an HTML page",
                confidence="high",
                source_type="direct_page",
            ),
        )
        return report

    if not html:
        return report

    _scan_page(report, html, final_url)

    add_discord_invites(report)
    add_breach_findings(report)
    clean_report(report)

    return report
