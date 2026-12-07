import re
from urllib.parse import urlparse, urlunparse

from core.config import get_config
from core.models import Finding
from extractors.email import extract_emails
from extractors.email_classification import classify_email
from extractors.links import extract_links
from extractors.mail_provider import identify_provider
from extractors.metadata import extract_metadata
from extractors.public_identity import (
    extract_name_candidates,
    extract_structured_names,
    extract_text_blocks,
    extract_usernames,
    extract_visible_text,
)
from extractors.social import (
    confidence_for,
    extract_social_profiles,
    find_social_in_text,
    match_level,
    parse_social_url,
)
from sources import breaches as breach_source
from sources import discord as discord_source

MAX_SOCIAL_PER_PAGE = 20
COMPOUND_ZONES = ("co", "com", "org", "net", "gov", "edu", "ac")
SITE_ACCOUNT_SUFFIXES = ("com", "ru", "org", "net", "io", "official", "app", "team", "support", "news", "hq")


def normalize_url(url: str) -> str:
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

        return urlunparse((scheme, netloc, parsed.path, parsed.params, parsed.query, ""))
    except ValueError:
        return url


def host(url: str) -> str:
    try:
        name = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""

    return name[4:] if name.startswith("www.") else name


def host_matches(url: str, domains: tuple) -> bool:
    name = host(url)

    return any(name == d or name.endswith("." + d) for d in domains)


def site_brand(url: str) -> str:
    parts = host(url).split(".")

    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in COMPOUND_ZONES:
        return parts[-3]

    return parts[-2] if len(parts) >= 2 else ""


def is_site_account(username: str, brand: str) -> bool:
    plain = re.sub(r"[^a-z0-9]", "", username.lower())

    if plain == brand:
        return True

    return plain.startswith(brand) and plain[len(brand):] in SITE_ACCOUNT_SUFFIXES


def _finding_keys(finding):
    source = normalize_url(finding.source) if finding.source else finding.source

    keys = [(finding.kind, finding.value, source)]

    if finding.kind == "email":
        keys.append(("email", finding.value.lower()))

    return keys


def add_finding(report, finding):
    if report.seen_count != len(report.findings):
        report.seen_keys = set()

        for existing in report.findings:
            report.seen_keys.update(_finding_keys(existing))

    new_keys = _finding_keys(finding)

    if finding.kind == "email":
        if new_keys[1] in report.seen_keys:
            return
    elif new_keys[0] in report.seen_keys:
        return

    report.findings.append(finding)
    report.seen_keys.update(new_keys)
    report.seen_count = len(report.findings)


def add_metadata_findings(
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
            or (key == "og_url" and normalize_url(value) == normalize_url(source))
        ):
            continue

        kind = f"linked_{key}" if linked else key

        evidence = (
            "Metadata extracted from a linked public page"
            if linked
            else "Page metadata extracted directly from scanned public URL"
        )

        add_finding(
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


def add_email_findings(
    report,
    emails,
    source,
    source_type,
    confidence,
    linked=False,
):
    evidence = (
        "Email found on a linked public page"
        if linked
        else "Email found directly on scanned public URL"
    )

    for email in emails:
        add_finding(
            report,
            Finding(
                kind="email",
                value=email,
                source=source,
                evidence=evidence,
                confidence=confidence,
                source_type=source_type,
                provider=identify_provider(email),
                classification=classify_email(email),
            ),
        )


def _add_values(report, values, kind, evidence, confidence, source, source_type):
    for value in values:
        add_finding(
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


def add_identity_findings(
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

    blocks = [
        block for block in extract_text_blocks(html)
        if any(marker in block for marker in ("@", "http://", "https://"))
    ]

    groups = (
        ("text", blocks, "Identity-relevant text extracted from the visible page content", confidence),
        ("username", extract_usernames(text), "Public username mention extracted from visible page content", "low"),
        ("name_candidate", extract_name_candidates(text), "Possible person-name pattern found in public page content", "low"),
        ("name", extract_structured_names(html), "Person name extracted from public structured metadata", "high"),
    )

    for kind, values, evidence, level in groups:
        _add_values(
            report,
            values,
            f"linked_{kind}" if linked else kind,
            evidence,
            level,
            source,
            source_type,
        )

    add_social_findings(report, links, source, source_type, linked=linked, outbound_only=True)


def add_social_findings(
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

        brand = site_brand(source)
        profiles = [
            p for p in profiles
            if brand and not is_site_account(p["username"], brand)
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

        add_finding(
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


def analyze_page(report, html, url, source_type, confidence, linked):
    add_metadata_findings(report, extract_metadata(html), url, source_type, confidence, linked=linked)
    add_email_findings(report, extract_emails(html), url, source_type, confidence, linked=linked)

    page_links = extract_links(html, url)

    add_identity_findings(report, html, page_links, url, source_type, confidence, linked=linked)

    return page_links


def github_fields(data):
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


def add_profile_fields(report, profile, fields, source_type, confidence, extra_links=()):
    url = profile["url"]
    platform = profile["platform"]

    def add(kind, value, label, level=confidence):
        if not value:
            return

        add_finding(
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
        add_email_findings(report, list(dict.fromkeys(emails)), url, source_type, confidence)

    links = list(extra_links) + list(fields.get("links") or [])

    if fields.get("bio"):
        links.extend(item["url"] for item in find_social_in_text(fields["bio"]))

    if links:
        add_social_findings(report, links, url, source_type, linked=True)


def _discord_invites(report, limit):
    seen = []
    invites = []

    for finding in report.findings:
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
        invites.append(parsed)

    return invites


def _add_invite_findings(report, url, info):
    details = []

    if info.get("server"):
        members = f" ({info['members']} members)" if info.get("members") else ""

        details.append(
            ("text", f"Discord server: {info['server']}{members}", "Public Discord invite metadata", "medium")
        )

    if info.get("description"):
        details.append(("text", info["description"], "Discord server description", "low"))

    if info.get("inviter"):
        label = info["inviter"]

        if info.get("inviter_name"):
            label = f"{info['inviter_name']} (@{info['inviter']})"

        details.append(("name", label, "Discord account that created the invite", "medium"))

    for kind, value, evidence, confidence in details:
        add_finding(
            report,
            Finding(
                kind=kind,
                value=value,
                source=url,
                evidence=evidence,
                confidence=confidence,
                source_type="discord_invite",
            ),
        )


def add_discord_invites(report):
    if not discord_source.enabled():
        return

    limit = get_config()["scan"].get("max_discord_invites", 3)

    for parsed in _discord_invites(report, limit):
        info = discord_source.invite_info(parsed["username"])

        if info:
            _add_invite_findings(report, parsed["url"], info)


def _breach_candidates(report, cfg):
    emails = []

    for finding in report.findings:
        if finding.kind != "email":
            continue

        if finding.value.lower() in [e.lower() for e in emails]:
            continue

        if cfg.get("only_personal", True) and finding.classification != "personal_candidate":
            continue

        emails.append(finding.value)

    return emails[:cfg.get("max_emails", 3)]


def _breach_value(email, breaches):
    names = ", ".join(
        f"{b['name']} ({b['year']})" if b["year"] else b["name"]
        for b in breaches[:8]
    )
    more = f" and {len(breaches) - 8} more" if len(breaches) > 8 else ""

    return f"{email}: {len(breaches)} breach(es): {names}{more}"


def _breach_evidence(breaches):
    evidence = "Email appears in public breach index (names only, no leaked data is fetched)"
    classes = sorted({c for b in breaches for c in b["classes"]})

    if classes:
        evidence += "; exposed data types: " + ", ".join(classes[:10])

    return evidence


def add_breach_findings(report):
    if not breach_source.enabled():
        return

    emails = _breach_candidates(report, get_config()["breaches"])

    if not emails:
        return

    print(f"[*] Checking {len(emails)} email(s) against public breach index (XposedOrNot)")

    sources = {f.value.lower(): f.source for f in report.findings if f.kind == "email"}

    for email, result in breach_source.check_emails(emails).items():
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

        add_finding(
            report,
            Finding(
                kind="breach",
                value=_breach_value(email, breaches),
                source=sources.get(email.lower(), ""),
                evidence=_breach_evidence(breaches),
                confidence="medium",
                source_type="breach_index",
            ),
        )
