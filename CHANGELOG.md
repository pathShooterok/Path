# Changelog

## 0.5.3
- Building findings moved out of `core/engine.py` into the new `core/findings.py`; the engine now only describes the order of steps
- Long functions split into smaller ones (`run_url_scan`, `run_trace`, identity and Discord invite findings, breach findings)
- The request budget belongs to one run instead of module globals, so two runs in one process no longer share counters; worker threads get it through `bind_context`
- `normalize_name` is public in `extractors.social` instead of the private `_norm`
- `_normalize_url` catches only `ValueError`
- 136 tests

## 0.5.2
- Cleanup removes more repeats: an og title/description that says the same as the page title, search results for a profile that is already listed, and text blocks that swallowed the next block
- Titles with a dangling separator ("Durov -") and GitHub's "is where ... builds software" line are treated as junk
- A site's own accounts found on its pages (for example `habr_com` on habr.com) are no longer listed as findings
- README rewritten, shorter
- Duplicate-finding index is now an explicit field of the report instead of a hidden attribute
- README: the address check is weaker when a proxy is used
- Code style made uniform, comments and docstrings removed, unused imports dropped
- 134 tests

## 0.5.1
- Fixed: duplicate-finding check no longer re-normalizes every finding on each insert (was quadratic on big pages)
- Fixed: a damaged cache file no longer crashes a run, it is treated as a cache miss
- Fixed: the Discord invite limit is checked before the invite is queued
- Fixed: `bbc.co.uk`-style domains are recognised correctly when filtering a site's own links
- Fixed: search results that differ only by path case are no longer merged
- Fixed: Codeberg was listed twice in the built-in platform order
- CLI: `-u` and `--url` work as aliases of `-url`; configuration errors carry the `[-]` prefix
- README: `config.local.json` is read only when `--config` is not given
- Security: connections go only to the IP addresses that passed the public-address check (closes DNS rebinding around the check)
- Security: the email regex has bounded lengths, so a crafted page can no longer stall a scan for seconds or minutes
- Security: terminal control and bidi characters from remote pages are stripped from findings, links, final URLs and errors
- Security: `config.json` in the current directory is no longer loaded implicitly; `config.local.json` must be a JSON object
- Security: a relative cache dir is resolved inside the project; cache files and folders are owner-only
- Fixed: a slow response body is cut off at `http.max_run_seconds`; retry waits never sleep past the deadline
- Fixed: HTTP error responses are closed; a cache write error no longer turns a good response into a failure
- Fixed: `--json -` prints only JSON on stdout
- Fixed: `scan.max_linked_pages` counts fetch attempts, not only successful pages
- Fixed: technical and test emails no longer mark profiles as the same person
- Fixed: `-url` together with `trace` returns exit code 2; URLs longer than 2048 characters are rejected
- Fixed: config sections and `sources.*.limit`, `cache.dir` are type-checked instead of crashing
- Fixed: `--clear-cache` removes only hex-named cache folders
- Packaging: classifier changed to Beta
- 128 tests

## 0.5.0
- CLI: `--version`, `--clear-cache` (removes only PATH's own cache files), target and URL validation (empty, too long, control characters; a URL without scheme gets `https://`), clean Ctrl+C (exit code 130), documented exit codes (0, 1, 2, 130), report files are created with their folders and write errors are reported
- Configuration is validated: wrong types and ranges are reported with the key name, unknown sections are flagged as likely typos
- Output is forced to UTF-8 with replacement, so unusual characters no longer crash a legacy Windows console
- Report summary line in the console and HTML ("2 profiles, 1 email, ..."); JSON reports carry the tool version
- Probes: HTTP 401/403/429 is shown as `blocked` instead of a bare error; Codeberg (blocks automated requests) is no longer in the default platform list
- README: install as a command, privacy and safety, limitations, exit codes
- Packaging: Stable classifier, project URLs, `.gitattributes` for consistent line endings
- 104 tests

## 0.4.5
- Network safety: only public http(s) destinations are fetched; URLs that resolve to local or private addresses (including redirect targets) and URLs with embedded credentials are rejected
- Per-run limits: `http.max_requests_per_run`, `max_total_response_bytes`, `max_run_seconds`; the used budget is printed after each trace or URL scan
- A notice lists which external services may receive the target before a trace starts
- New flags `--no-breaches`, `--no-profile-probes` and `--no-profile-pages` (the old `--no-probe` and `--no-profiles` still work)
- Reports state that confidence reflects evidence strength, not verified identity
- Response bodies exactly at the size limit are no longer marked truncated

## 0.4.4
- Bing: the "There are no results for ..." page is now recognised and reported as such (it was shown as a layout problem); a quoted query is retried once without quotes

## 0.4.3
- Bing: if the standard result blocks are missing, a fallback parser reads result headings from the page instead of returning 0 results (captcha pages are still reported, not parsed)

## 0.4.2
- Less noise on common-word nicknames: dictionary sites are skipped in search results (`trace.ignore_domains`)
- A site's own accounts linked from its pages (for example t.me/pikabu on a Pikabu profile) are no longer reported as the person's profiles
- Cleanup drops platform boilerplate descriptions and titles ("N repositories available...", "Profile X on Pikabu"), names that are just the nickname, and og:url duplicates that differ only in case

## 0.4.1
- Breach exposure check (`--breaches`, `breaches.*`, off by default): personal emails found by Path are looked up in the free public XposedOrNot index. The report shows breach names, years and the kinds of data exposed; leaked data itself is never fetched or shown
- Free tier limits are respected (a few emails per run, stops on HTTP 429)

## 0.4.0
- Report cleanup (`cleanup.*`, `--raw` to disable): duplicate findings are merged ("seen N times"), the same profile found through several routes is shown once, placeholder emails (`example@example.com`) and junk page titles ("Just a moment...", "404") are dropped, overlong values are truncated
- Discord: invite links (`discord.gg/...`, `discord.com/invite/...`) and user-ID links are recognised; public invite metadata (server name, member count, the account that created the invite) is added to the report (`scan.discord_invites`)
- Social parser: 18 more platforms (Spotify, SoundCloud, Last.fm, Flickr, Vimeo, Patreon, Ko-fi, Threads, Snapchat, Roblox, Gravatar, About.me, Pastebin, Bitbucket, HackerOne, Kaggle, Dribbble, VSCO, Product Hunt)
- Direct probes for Mastodon (mastodon.social) and Gravatar; API field paths can now index into lists, bios can be stripped of HTML
- Banner credit line (`By Path_Team`)

## 0.3.0
- HTML report: `--html FILE` writes a self-contained page (escaped, dark mode, http/https links only)
- 13 platforms probed through public APIs/pages: GitHub, GitLab, Habr, Keybase, DEV, Pikabu, Telegram, Hacker News, Docker Hub, Bluesky, Lichess, Chess.com, Codeberg
- Public profile fields (name, bio, location, company, website, email) become findings; links in bios and Keybase proofs are followed as cross-links
- Social parser knows 12 more platforms (Hacker News, Docker Hub, Lichess, Chess.com, Codeberg, PyPI, npm, Replit, Codeforces, LeetCode, Linktree, Mastodon)
- Correlation uses shared websites and shared emails as strong signals (social-network hosts ignored)
- On-disk request cache (`cache.enabled|ttl|dir`, `--no-cache`); block pages and errors are never cached
- Captcha / bot-check pages are detected in every search source and reported with a hint instead of "0 results"
- More tests (cache, block detection, API probes, new platforms, correlation, HTML escaping)

## 0.2.1
- Search sources, platform probes and profile reads now run concurrently (`sources.parallel`, `profiles.workers`)
- A failing source no longer breaks the whole trace
- Removed comments and docstrings from the code

## 0.2.0
- Social profile parser (~20 platforms): canonical URLs, non-profile filtering, username match scoring
- Direct profile probing by username (GitHub, GitLab, Habr, Keybase, DEV, Pikabu, Telegram) with
  spelling variants, plus public GitHub API fields
- Profile correlation: groups profiles that likely belong to one person, flags the rest as unconfirmed
- `config.json` (+ git-ignored `config.local.json`): sources, queries, limits, http, profiles
- Shared HTTP layer with retry/backoff; DuckDuckGo redirect decoding fixed; Bing locale fixed
- Relevance filter for search results (with Cyrillic transliteration)
- Email extractor no longer reports `icon@2x.png`-style asset names
- CLI: `--config`, `--json`, `--no-profiles`, `--no-probe`, `trace --sources`
- Tests and CI

## 0.1.0
- Initial release
