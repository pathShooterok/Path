# PATH

### OSINT & Identity Intelligence

> Because sometimes "who the fuck is this guy?" deserves a proper investigation.

PATH is a small command-line OSINT tool for digging through publicly available information about usernames, identifiers and public URLs.

It searches.  
It extracts.  
It follows links.  
It occasionally finds something useful.

And sometimes Bing returns 120 KB of HTML just to tell you absolutely nothing.

That's life.

## What does it actually do?

PATH currently supports:

- tracing usernames and identifiers
- searching public web results
- scanning public URLs
- extracting email addresses
- detecting email providers
- classifying email addresses
- extracting links
- recursively scanning interesting linked pages
- extracting page metadata
- detecting public identity information
- deduplicating findings
- retrying temporary network failures
- caching static data that doesn't need to be read from disk 700 times
- probing 13 platforms through public APIs and pages
- correlating profiles by names, cross-links, shared websites and emails
- saving a standalone HTML report
- merging duplicate findings and dropping junk (placeholder emails, "404" titles)
- reading public Discord invite metadata
- checking found emails against a public breach index (names of breaches only)

No magic.  
No private databases.  
No FBI mainframe.

Just public information and an unhealthy amount of Python.

## Requirements

- Python 3.10+
- Internet connection
- approximately 30 seconds of patience when the network decides to become sentient

PATH currently uses only the Python standard library.

There is no:

```text
pip install 47 packages
```

followed by:

```text
ERROR: Microsoft Visual C++ Build Tools not found
```

## Installation

Clone the repository:

```bash
git clone https://github.com/pathShooterok/Path.git
cd Path
```

Then:

```bash
python path.py --help
```

That's it.

To get a `path` command that works from any folder:

```bash
pip install -e .
path --version
```

If it doesn't work, congratulations, you've discovered a bug.

## Usage

### Trace a username

```bash
python path.py trace username
```

For example:

```bash
python path.py trace github
```

PATH searches public web sources and tries to find anything related to the target. The target is sent to enabled search engines and, when enabled, to the configured profile platforms; the CLI prints the destinations before a trace starts.

Example:

```text
[*] Searching public web for: github
[*] Searching Bing...
[*] Bing HTML received: 121069 chars

Target: github
────────────────────────────────────────
Findings: 10
```

Yes, it really does tell you how much HTML Bing threw at it.

## Scan a URL

```bash
python path.py -url https://example.com
```

PATH can extract things like:

- page title
- metadata
- email addresses
- links
- public identity information

It can also follow selected links and scan them.

Only public HTTP(S) destinations are allowed. PATH rejects URLs that resolve to local or private IP addresses and applies the same check to redirects.

Because apparently opening one webpage wasn't enough.

## Config

`config.json` (all keys optional, missing ones fall back to defaults in `core/config.py`):

- `sources.parallel` — query search engines concurrently; `profiles.workers` — threads for platform probes and profile reads
- `sources.order` / `sources.<name>.enabled|limit` — which search engines run and in what order
- `trace.queries` — search queries, `{target}` is substituted
- `trace.scan_social_profiles`, `max_profiles`, `min_profile_match` (`exact|normalized|partial`)
- `trace.ignore_domains` — domains (dictionaries and the like) dropped from search results
- `trace.require_target_in_result` — drop search results that don't mention the target
- `profiles.enabled|platforms|github_api|try_variants` — probe GitHub, GitLab, Habr, Keybase, DEV, Pikabu, Telegram, HackerNews, DockerHub, Bluesky, Lichess, Chess.com, Mastodon, Gravatar directly for the username (Codeberg is supported too, but it blocks automated requests, so it is off by default; add `"Codeberg"` to `profiles.platforms` to try it) and read public fields (name, bio, location, company, website, email, Keybase proofs)
- `cleanup.enabled|drop_test_emails|drop_junk_text|max_value_length` — report cleanup, `--raw` turns it off for one run
- `breaches.enabled|max_emails|only_personal` — optional breach exposure check via XposedOrNot (free, no key; limits: 25 requests per hour per IP). Only breach names, years and data types are reported, never the leaked data. Enable per run with `--breaches`
- `scan.discord_invites|max_discord_invites` — look up public Discord invites found on pages
- `cache.enabled|ttl|dir` — on-disk cache of successful HTTP responses (default 1 hour, `.path_cache/`)
- `scan.max_linked_pages`, `scan.follow_social_links`
- `http.timeout|retries|backoff|user_agents`
- `http.max_requests_per_run|max_total_response_bytes|max_run_seconds` — safety limits for each trace or URL scan

Without `--config`, PATH reads only the project's own `config.json`; a `config.json` in the current working directory is not picked up. `config.local.json` next to it is merged on top for personal overrides; it is skipped when `--config` is given.

A broken `config.json` is reported with the exact key and what is wrong with it instead of a traceback; unknown top-level sections are flagged as likely typos.

CLI: `-u`/`--url` (same as `-url`), `--version`, `--config FILE`, `--json FILE|-`, `--html FILE`, `--no-cache`, `--clear-cache`, `--raw`, `--breaches`, `--no-breaches`, `--no-profiles` (`--no-profile-pages`), `--no-probe` (`--no-profile-probes`), `trace --sources duckduckgo,bing`.

Exit codes: `0` success, `1` the scan or saving a report failed, `2` bad input or configuration, `130` interrupted with Ctrl+C.

`--no-probe` prevents the target username from being sent to direct profile probes. `--no-breaches` prevents eligible email addresses from being sent to XposedOrNot. Breach checks remain disabled by default.

```bash
python path.py trace username --html report.html
```

If a search engine answers with a captcha or bot check, PATH says so and suggests waiting, changing network or using another source.

Discord has no public username lookup, so Path does not probe it by nickname: it recognises invite and user-ID links found on pages and reads the public invite metadata.

Google is disabled by default: it almost always serves a JS-only page to non-browser clients.

## Privacy and safety

- Only public `http(s)` destinations are fetched. Addresses that resolve to local or private networks (also after redirects) and URLs with embedded credentials are rejected.
- Every trace or scan has a budget: number of requests, total downloaded bytes and run time (`http.max_*`). The used budget is printed at the end.
- Before a trace starts, PATH prints which outside services may receive the target (search engines, profile platforms, the breach index when enabled).
- The breach check is off by default (`--breaches`) and never fetches leaked data: it reports breach names, years and kinds of data only.
- The request cache lives in `.path_cache/` inside the project folder (a relative `cache.dir` is resolved against the project, not the current directory); cache files are created readable by the owner only. `path --clear-cache` empties it. Reports, JSON files and the cache are ignored by git so personal results do not end up in the repository.
- Text taken from remote pages is stripped of terminal control characters before it is printed or saved.
- With `--json -` standard output carries only the JSON document; progress and the readable report go to standard error.

## Limitations

- A username that exists on a platform is not proof that the profile belongs to the person you are looking for. Common words and short nicknames produce many unrelated people; PATH marks such profiles as unconfirmed unless names, links, websites or emails connect them.
- Search engines may answer automated requests with fewer results, a captcha or a "no results" page; PATH reports that and keeps going with the other sources. Google is disabled by default.
- Some platforms block automated requests (HTTP 403/429); the probe line says `blocked` and the platform is skipped.
- Private accounts, deleted pages and anything behind a login are out of scope.

## Social profile parser

`extractors/social.py` recognises ~50 platforms (GitHub, GitLab, X, Telegram, VK, YouTube, TikTok,
Instagram, Reddit, Steam, Habr, Hacker News, Docker Hub, Lichess, Codeberg, ...), filters out non-profile pages (`/login`, `/status/..`, repos),
canonicalises URLs and scores how close the profile username is to the traced target.

Tests: `python -m unittest discover -s tests -t .`

## Help

```bash
python path.py --help
```

Output:

```text
usage: path [-h] [-V] [-url URL] [--clear-cache] {trace} ...

Path — OSINT & Identity Intelligence
```

## How it works

The general idea is pretty simple:

```text
             target
                |
                v
        +---------------+
        |     PATH      |
        +---------------+
                |
       +--------+--------+
       |        |        |
       v        v        v
     Bing     Web       DDG
       |        |        |
       +--------+--------+
                |
                v
          extractors
                |
       +--------+--------+
       |        |        |
       v        v        v
     Email    Links   Metadata
       |        |        |
       +--------+--------+
                |
                v
            findings
```

The project is intentionally modular, so sources and extractors can be expanded without turning `path.py` into a 2000-line crime scene.

## Findings

Every finding contains information about where it came from and why it was collected.

For example:

```text
[MEDIUM] WEB_RESULT
  Value:       GitHub
  Source:      https://github.com/github
  Source type: search_engine
  Evidence:    Search result returned for identifier: github
```

Confidence reflects evidence strength, not verified identity. A matching username or an existing profile is not proof that the profile belongs to the person being investigated.

PATH isn't supposed to magically decide that a random search result is definitely the person you're looking for.

It collects evidence.

You decide what the evidence means.

## Project structure

```text
Path/
├── core/
│   ├── blocks.py
│   ├── cache.py
│   ├── config.py
│   ├── cleanup.py
│   ├── correlate.py
│   ├── engine.py
│   ├── http.py
│   └── models.py
│
├── extractors/
│   ├── email.py
│   ├── email_classification.py
│   ├── link_filter.py
│   ├── links.py
│   ├── mail_provider.py
│   ├── metadata.py
│   └── public_identity.py
│
├── sources/
│   ├── bing.py
│   ├── breaches.py
│   ├── discord.py
│   ├── duckduckgo.py
│   ├── google.py
│   ├── profiles.py
│   └── web.py
│
├── output/
│   ├── console.py
│   ├── html_report.py
│   └── summary.py
│
├── core/data/
│
├── tools/
│   └── import_mailcat.py
│
└── path.py
```

## Current state

`v0.5.1` — working release, 1.0.0 will mark it stable.

The core workflow (trace a username, scan a URL, read public profile data, correlate, clean up, export JSON/HTML) is covered by tests and works end to end. Platform probes depend on third-party sites, so individual ones can break when those sites change; PATH says so in the output instead of failing.

If PATH suddenly starts reporting that your microwave has a GitHub account, please open an issue instead of trusting it.

## Roadmap

Some things I'd like to add eventually:

- more search sources
- better result ranking
- stronger identity correlation (more signals than names, links, websites and emails)
- live-verified field mappings for more platforms
- probably several bugs I haven't discovered yet

The roadmap is subject to change because this project is being developed by one person who occasionally gets distracted by completely unrelated shit.

## Disclaimer

PATH is intended for legitimate OSINT, research, security testing and educational purposes.

Only investigate information you are legally allowed to access.

Publicly available does not automatically mean "do whatever the fuck you want with it."

Don't use this tool for stalking, harassment, doxxing or other illegal activity.

## Contributing

Found a bug?

Open an issue.

Made something better?

Pull request.

Found a critical vulnerability?

Please don't post:

```text
lol ur tool is fucked
```

and disappear.

Tell me what happened and, preferably, how to reproduce it.

## License

See `LICENSE`.

---

### Built because manually checking 15 tabs at once gets old.

**PATH — OSINT & Identity Intelligence**