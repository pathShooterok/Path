import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse, urlunparse

from core.models import Finding, new_report

from core.config import get_config
from core.http import request_budget
from core.cleanup import clean_report
from core.text import strip_controls
from core.correlate import correlate_profiles
from sources import run_search
from sources.web import fetch_url
from sources.profiles import PROBES, probe_profiles, github_api
from sources import discord as discord_source
from sources import breaches as breach_source

from extractors.email import extract_emails
from extractors.links import extract_links
from extractors.metadata import extract_metadata
from extractors.mail_provider import identify_provider
from extractors.email_classification import classify_email
from extractors.link_filter import is_interesting_link
from extractors.social import (
    extract_social_profiles,
    parse_social_url,
    find_social_in_text,
    match_level,
    _norm,
    match_at_least,
    confidence_for,
)
from extractors.public_identity import (
    extract_visible_text,
    extract_text_blocks,
    extract_usernames,
    extract_name_candidates,
    extract_structured_names,
)


def _normalize_url(url: str) -> str:
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        if netloc.startswith("["):
            if scheme == "http" and netloc.endswith("]:80"):
                netloc = netloc[:-4] + "]"
            elif scheme == "https" and netloc.endswith("]:443"):
                netloc = netloc[:-5] + "]"
        else:
            if (scheme == "http" and netloc.endswith(":80")) or (scheme == "https" and netloc.endswith(":443")):
                netloc = netloc.rsplit(":", 1)[0]
        path = parsed.path
        query = parsed.query
        normalized = urlunparse((scheme, netloc, path, parsed.params, query, ""))
        return normalized
    except Exception:
        return url


def _finding_keys(finding):
    source = _normalize_url(finding.source) if finding.source else finding.source

    keys = [(finding.kind, finding.value, source)]

    if finding.kind == "email":
        keys.append(("email", finding.value.lower()))

    return keys


def _index_state(report):
    findings = report.findings

    return (
        id(findings),
        len(findings),
        id(findings[-1]) if findings else None,
    )


def _add_finding(report, finding):
    index = report.__dict__.get("_finding_index")

    if index is None or index[0] != _index_state(report):
        keys = set()

        for existing in report.findings:
            keys.update(_finding_keys(existing))

        index = (_index_state(report), keys)

    keys = index[1]
    new_keys = _finding_keys(finding)

    if finding.kind == "email":
        if new_keys[1] in keys:
            return
    elif new_keys[0] in keys:
        return

    report.findings.append(finding)
    keys.update(new_keys)
    report.__dict__["_finding_index"] = (_index_state(report), keys)


def _add_metadata_findings(
    report,
    metadata,
    source,
    source_type,
    confidence,
    linked=False,
):
    redundant = {
        "og_title": metadata.get("title"),
        "og_description": metadata.get("description"),
        "og_url": source,
    }

    for key, value in metadata.items():
        if not value:
            continue

        if key in redundant and redundant[key] and (
            value.strip() == redundant[key].strip()
            or (key == "og_url" and _normalize_url(value) == _normalize_url(source))
        ):
            continue

        kind = f"linked_{key}" if linked else key

        evidence = (
            "Metadata extracted from a linked public page"
            if linked
            else "Page metadata extracted directly from scanned public URL"
        )

        _add_finding(
            report,
            Finding(
                kind=kind,
                value=value,
                source=source,
                evidence=evidence,
                confidence=confidence,
                source_type=source_type,
            ),
        )


def _add_email_findings(
    report,
    emails,
    source,
    source_type,
    confidence,
    linked=False,
):
    for email in emails:
        provider = identify_provider(email)
        classification = classify_email(email)

        evidence = (
            "Email found on a linked public page"
            if linked
            else "Email found directly on scanned public URL"
        )

        _add_finding(
            report,
            Finding(
                kind="email",
                value=email,
                source=source,
                evidence=evidence,
                confidence=confidence,
                source_type=source_type,
                provider=provider,
                classification=classification,
            ),
        )


def _add_identity_findings(
    report,
    html,
    links,
    source,
    source_type,
    confidence,
    linked=False,
):
    text = extract_visible_text(html)

    if not text:
        return

    text_blocks = extract_text_blocks(html)

    for block in text_blocks:
        if not any(
            marker in block
            for marker in ("@", "http://", "https://")
        ):
            continue

        kind = "linked_text" if linked else "text"

        _add_finding(
            report,
            Finding(
                kind=kind,
                value=block,
                source=source,
                evidence="Identity-relevant text extracted from the visible page content",
                confidence=confidence,
                source_type=source_type,
            ),
        )

    usernames = extract_usernames(text)

    for username in usernames:
        kind = "linked_username" if linked else "username"

        _add_finding(
            report,
            Finding(
                kind=kind,
                value=username,
                source=source,
                evidence="Public username mention extracted from visible page content",
                confidence="low",
                source_type=source_type,
            ),
        )

    name_candidates = extract_name_candidates(text)

    for name in name_candidates:
        kind = "linked_name_candidate" if linked else "name_candidate"

        _add_finding(
            report,
            Finding(
                kind=kind,
                value=name,
                source=source,
                evidence="Possible person-name pattern found in public page content",
                confidence="low",
                source_type=source_type,
            ),
        )

    structured_names = extract_structured_names(html)

    for name in structured_names:
        kind = "linked_name" if linked else "name"

        _add_finding(
            report,
            Finding(
                kind=kind,
                value=name,
                source=source,
                evidence="Person name extracted from public structured metadata",
                confidence="high",
                source_type=source_type,
            ),
        )

    _add_social_findings(report, links, source, source_type, linked=linked, outbound_only=True)


MAX_SOCIAL_PER_PAGE = 20
COMPOUND_ZONES = ("co", "com", "org", "net", "gov", "edu", "ac")


def _host(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _host_matches(url: str, domains: tuple) -> bool:
    host = _host(url)
    return any(host == d or host.endswith("." + d) for d in domains)


def _is_site_account(username: str, brand: str) -> bool:
    plain = re.sub(r"[^a-z0-9]", "", username.lower())

    if plain == brand:
        return True

    suffixes = ("com", "ru", "org", "net", "io", "official", "app", "team", "support", "news", "hq")

    return plain.startswith(brand) and plain[len(brand):] in suffixes


def _site_brand(url: str) -> str:
    parts = _host(url).split(".")

    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in COMPOUND_ZONES:
        return parts[-3]

    return parts[-2] if len(parts) >= 2 else ""


def _add_social_findings(
    report,
    links,
    source,
    source_type,
    linked=False,
    target=None,
    outbound_only=False,
):
    profiles = extract_social_profiles(links)

    if outbound_only:
        own = parse_social_url(source)

        if own:
            profiles = [p for p in profiles if p["platform"] != own["platform"]]

        brand = _site_brand(source)
        profiles = [
            p for p in profiles
            if brand and not _is_site_account(p["username"], brand)
        ]

    profiles = profiles[:MAX_SOCIAL_PER_PAGE]
    kind = "linked_social" if linked else "social"

    for profile in profiles:
        level = match_level(profile["username"], target) if target else "none"
        evidence = "Public social-media profile link extracted from page"
        confidence = "high"

        if target:
            evidence = f"Profile username '{profile['username']}' vs target: {level}"
            confidence = confidence_for(level) if level != "none" else "low"

        _add_finding(
            report,
            Finding(
                kind=kind,
                value=f"{profile['platform']}: {profile['url']}",
                source=source,
                evidence=evidence,
                confidence=confidence,
                source_type=source_type,
            ),
        )

    return profiles


def _analyze_page(report, html, url, source_type, confidence, linked):
    _add_metadata_findings(report, extract_metadata(html), url, source_type, confidence, linked=linked)
    _add_email_findings(report, extract_emails(html), url, source_type, confidence, linked=linked)
    page_links = extract_links(html, url)
    _add_identity_findings(report, html, page_links, url, source_type, confidence, linked=linked)
    return page_links


@request_budget
def run_trace(target: str, only_sources: list[str] | None = None):
    cfg = get_config()
    trace_cfg = cfg["trace"]
    report = new_report(target)

    source_names = only_sources or [
        name for name in cfg["sources"]["order"]
        if cfg["sources"].get(name, {}).get("enabled", True)
    ]
    external_services = [f"search engines: {', '.join(source_names)}"]
    if cfg["profiles"].get("enabled"):
        platforms = [p for p in cfg["profiles"].get("platforms", []) if p in PROBES]
        external_services.append(f"profile probes: {', '.join(platforms)}")
    if cfg["breaches"].get("enabled"):
        external_services.append("XposedOrNot may receive eligible email addresses")
    print("[*] External lookups may receive the target identifier: " + "; ".join(external_services))
    print(f"[*] Tracing: {target}")

    queries = [q.replace("{target}", target) for q in trace_cfg["queries"]]
    results = run_search(target, queries, only=only_sources)

    profiles = []

    if cfg["profiles"]["enabled"]:
        _probe_known_platforms(report, target)

    norm_target = _norm(target)
    dropped = 0
    ignored = tuple(d.lower() for d in trace_cfg.get("ignore_domains", []))

    for result in results:
        url, title, snippet = result["url"], result["title"], result.get("snippet", "")

        if ignored and _host_matches(url, ignored):
            dropped += 1
            continue

        if trace_cfg["require_target_in_result"] and len(norm_target) >= 3:
            if norm_target not in _norm(f"{url} {title} {snippet}"):
                dropped += 1
                continue

        _add_finding(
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

        _add_email_findings(
            report, extract_emails(f"{title} {snippet}"),
            url, "search_engine", "medium",
        )

        candidates = [url] + [p["found_as"] for p in find_social_in_text(snippet)]
        for profile in _add_social_findings(
            report, candidates, url, "search_engine", target=target
        ):
            level = match_level(profile["username"], target)
            profiles.append((level, profile))

    if dropped:
        print(f"[*] Dropped {dropped} search results that do not mention the target")

    if trace_cfg["scan_social_profiles"]:
        _scan_profiles(report, target, profiles, trace_cfg)

    _add_discord_invites(report)
    _add_breach_findings(report)
    correlate_profiles(report, target)
    clean_report(report)

    return report


def _github_fields(data):
    blog = data.get("blog") or ""

    if blog and not blog.startswith("http"):
        blog = "https://" + blog

    links = []

    if data.get("twitter_username"):
        links.append(f"https://x.com/{data['twitter_username']}")

    return {
        "name": data.get("name"),
        "bio": data.get("bio"),
        "location": data.get("location"),
        "company": data.get("company"),
        "website": blog,
        "email": data.get("email"),
        "links": links,
    }


def _add_profile_fields(report, profile, fields, source_type, confidence, extra_links=()):
    url = profile["url"]
    platform = profile["platform"]

    def add(kind, value, label, level=confidence):
        if not value:
            return

        _add_finding(
            report,
            Finding(
                kind=kind,
                value=value,
                source=url,
                evidence=f"{label} from {platform} public profile",
                confidence=level,
                source_type=source_type,
            ),
        )

    add("name", fields.get("name"), "Display name")
    add("text", fields.get("bio"), "Bio")
    add("text", fields.get("location"), "Location")
    add("text", fields.get("company"), "Company")

    website = fields.get("website")

    if website:
        if not website.startswith("http"):
            website = "https://" + website

        add("link", website, "Website")

    emails = []

    if fields.get("email"):
        emails.append(fields["email"])

    emails.extend(extract_emails(fields.get("bio") or ""))

    if emails:
        _add_email_findings(report, list(dict.fromkeys(emails)), url, source_type, confidence)

    links = list(extra_links) + list(fields.get("links") or [])

    if fields.get("bio"):
        links.extend(item["url"] for item in find_social_in_text(fields["bio"]))

    if links:
        _add_social_findings(report, links, url, source_type, linked=True)


def _probe_known_platforms(report, target):
    print(f"[*] Probing known platforms for username: {target}")
    found = probe_profiles(target)
    cfg = get_config()

    for profile in found:
        variant = profile.get("variant")
        level = "low" if variant else "medium"
        _add_finding(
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
                fields = _github_fields(data)
                level = "low" if variant else "high"
        if fields:
            _add_profile_fields(report, profile, fields, "profile_probe", level,
                                extra_links=profile.get("proofs") or ())

        if profile.get("html"):
            _analyze_page(report, profile["html"], profile["url"], "profile_probe",
                          "low" if variant else "medium", linked=True)


def _add_discord_invites(report):
    if not discord_source.enabled():
        return

    limit = get_config()["scan"].get("max_discord_invites", 3)
    seen = []

    for finding in list(report.findings):
        if len(seen) >= limit:
            break

        if finding.kind not in ("social", "linked_social"):
            continue

        parsed = parse_social_url(finding.value.split(": ", 1)[-1])

        if not parsed or parsed["platform"] != "Discord" or parsed.get("kind") != "invite":
            continue

        if parsed["username"] in seen:
            continue

        seen.append(parsed["username"])

        info = discord_source.invite_info(parsed["username"])

        if not info:
            continue

        url = parsed["url"]

        if info.get("server"):
            members = f" ({info['members']} members)" if info.get("members") else ""

            _add_finding(
                report,
                Finding(
                    kind="text",
                    value=f"Discord server: {info['server']}{members}",
                    source=url,
                    evidence="Public Discord invite metadata",
                    confidence="medium",
                    source_type="discord_invite",
                ),
            )

        if info.get("description"):
            _add_finding(
                report,
                Finding(
                    kind="text",
                    value=info["description"],
                    source=url,
                    evidence="Discord server description",
                    confidence="low",
                    source_type="discord_invite",
                ),
            )

        if info.get("inviter"):
            label = info["inviter"]

            if info.get("inviter_name"):
                label = f"{info['inviter_name']} (@{info['inviter']})"

            _add_finding(
                report,
                Finding(
                    kind="name",
                    value=label,
                    source=url,
                    evidence="Discord account that created the invite",
                    confidence="medium",
                    source_type="discord_invite",
                ),
            )


def _add_breach_findings(report):
    if not breach_source.enabled():
        return

    cfg = get_config()["breaches"]
    emails = []

    for finding in report.findings:
        if finding.kind != "email":
            continue

        if finding.value.lower() in [e.lower() for e in emails]:
            continue

        if cfg.get("only_personal", True) and finding.classification != "personal_candidate":
            continue

        emails.append(finding.value)

    emails = emails[:cfg.get("max_emails", 3)]

    if not emails:
        return

    print(f"[*] Checking {len(emails)} email(s) against public breach index (XposedOrNot)")

    sources = {f.value.lower(): f.source for f in report.findings if f.kind == "email"}

    for email, result in breach_source.check_emails(emails).items():
        source = sources.get(email.lower(), "")
        status = result["status"]

        if status == "limited":
            print("[-] XposedOrNot rate limit reached, try again later")
            break

        if status == "error":
            print(f"[-] Breach check failed for {email}: {result.get('error')}")
            continue

        if status == "none":
            continue

        breaches = result["breaches"]
        names = ", ".join(
            f"{b['name']} ({b['year']})" if b["year"] else b["name"]
            for b in breaches[:8]
        )
        more = f" and {len(breaches) - 8} more" if len(breaches) > 8 else ""
        classes = sorted({c for b in breaches for c in b["classes"]})

        evidence = "Email appears in public breach index (names only, no leaked data is fetched)"

        if classes:
            evidence += "; exposed data types: " + ", ".join(classes[:10])

        _add_finding(
            report,
            Finding(
                kind="breach",
                value=f"{email}: {len(breaches)} breach(es): {names}{more}",
                source=source,
                evidence=evidence,
                confidence="medium",
                source_type="breach_index",
            ),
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
        pages = list(pool.map(lambda item: fetch_url(item["url"]), chosen))

    for profile, page in zip(chosen, pages):
        print(f"[*] Reading profile: {profile['platform']} / {strip_controls(profile['username'])}")

        if page.get("error") or not page.get("text"):
            print(f"[-] Profile not readable: {page.get('error') or 'empty'}")
            continue

        if "text/html" not in page.get("content_type", "").lower():
            continue

        final_url = page.get("final_url", profile["url"])

        _analyze_page(report, page["text"], final_url, "social_profile", "medium", linked=True)


def scan_linked_pages(links: list[str], max_links: int | None = None, seen: set | None = None,
                      always: set | None = None):
    results = []
    attempts = 0
    if max_links is None:
        max_links = get_config()["scan"]["max_linked_pages"]
    if seen is None:
        seen = set()

    for link in links:
        norm_link = _normalize_url(link)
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


@request_budget
def run_url_scan(url: str):
    report = new_report(url)

    print(f"[*] Fetching URL: {url}")

    page = fetch_url(url)

    if page.get("error"):
        _add_finding(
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
    status = page.get("status")
    content_type = page.get("content_type", "")
    html = page.get("text", "")

    print(f"[*] HTTP status: {status}")
    print(f"[*] Final URL: {final_url}")

    if "text/html" not in content_type.lower():
        _add_finding(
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

    metadata = extract_metadata(html)

    _add_metadata_findings(
        report,
        metadata,
        final_url,
        "direct_page",
        "high",
    )

    emails = extract_emails(html)

    _add_email_findings(
        report,
        emails,
        final_url,
        "direct_page",
        "high",
    )

    links = extract_links(html, final_url)

    for link in links:
        _add_finding(
            report,
            Finding(
                kind="link",
                value=link,
                source=final_url,
                evidence="Link extracted directly from scanned public URL",
                confidence="medium",
                source_type="direct_page",
            ),
        )

    _add_identity_findings(
        report,
        html,
        links,
        final_url,
        "direct_page",
        "medium",
    )

    seen = {_normalize_url(final_url)}

    always = set()
    if get_config()["scan"]["follow_social_links"]:
        always = {p["found_as"] for p in extract_social_profiles(links)}

    linked_pages = scan_linked_pages(links, seen=seen, always=always)

    for linked_page in linked_pages:
        _analyze_page(
            report, linked_page["html"], linked_page["url"],
            "linked_page", "medium", linked=True,
        )

    _add_discord_invites(report)
    _add_breach_findings(report)
    clean_report(report)
    return report
