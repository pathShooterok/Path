# PATH

OSINT & Identity Intelligence

PATH is a command-line tool that collects public information about a username or a URL. You give it a nickname, it searches the web, checks a set of platforms directly, reads the profiles it finds and puts everything into one report: names, links, emails, websites, and which profiles look like the same person.

It only uses public data. No accounts, no API keys, no private databases. Written in plain Python with no third-party packages.

## What it does

- searches DuckDuckGo and Bing for the username
- checks GitHub, GitLab, Habr, Keybase, DEV, Pikabu, Telegram, Hacker News, Docker Hub, Bluesky, Lichess, Chess.com, Mastodon and Gravatar directly
- scans any public URL: title, metadata, emails, links
- recognises about 50 platforms in links and follows the interesting ones
- reads public Discord invite info
- groups profiles that are probably the same person (shared names, cross-links, websites, emails)
- removes duplicates and junk from the results
- optionally checks found emails against the XposedOrNot breach index (breach names and years only)
- saves the result as JSON or a standalone HTML page

## Installation

You need Python 3.10 or newer.

```bash
git clone https://github.com/pathShooterok/Path.git
cd Path
python path.py --help
```

If you want the `path` command to work from any folder:

```bash
pip install -e .
path --version
```

## Usage

Trace a username:

```bash
python path.py trace username
```

Scan a URL:

```bash
python path.py -url https://example.com
```

Save a report:

```bash
python path.py trace username --html report.html
python path.py trace username --json report.json
```

Use `--json -` to print the JSON to stdout. The progress log goes to stderr in that case, so the output can be piped.

Options:

| Option | What it does |
| --- | --- |
| `--config FILE` | use a different config file |
| `--html FILE`, `--json FILE` | save a report |
| `--breaches` | check found emails in the breach index (off by default) |
| `--no-probe` | don't query platforms directly |
| `--no-profiles` | don't open profile pages found in search results |
| `--sources duckduckgo,bing` | choose search engines (only for `trace`) |
| `--no-cache`, `--clear-cache` | skip the cache, or delete it and exit |
| `--raw` | keep duplicates and junk, no cleanup |
| `-V`, `--version` | show the version |

Exit codes: `0` ok, `1` scan or saving failed, `2` bad input or config, `130` Ctrl+C.

## Config

Settings live in `config.json` in the project folder. Every key is optional, defaults are in `core/config.py`. Things you will probably want to change: search queries (`trace.queries`), the list of platforms (`profiles.platforms`), limits (`http.max_requests_per_run`, `http.max_run_seconds`), and cache time (`cache.ttl`).

Personal overrides go into `config.local.json` next to it. It is ignored by git. A `config.json` in the folder you run the command from is not read, use `--config` for that.

## Things to know

- A found username is not proof that the profile belongs to the person you are looking for. PATH shows how strong the evidence is, you decide what it means.
- Before a trace starts, PATH prints which outside services will get the target. Requests are limited by number, size and time.
- Only public http(s) addresses are fetched. Local and private addresses are blocked, also after redirects. If you use a proxy (`HTTP_PROXY`, `HTTPS_PROXY`), the proxy opens the connection and PATH can only check the address it resolves itself, so this protection is weaker. Don't run PATH through a proxy you don't trust.
- Bing and Google sometimes return captchas or empty pages to scripts. PATH says so and goes on with the other sources. Google is off by default.
- Some sites block automated requests. They show up as `blocked` in the output.
- Private accounts and anything behind a login are not covered.
- Cache is stored in `.path_cache/`. Reports and cache are in `.gitignore`.

Tests:

```bash
python -m unittest discover -s tests -t .
```

## Disclaimer

PATH is meant for legitimate OSINT, research, security testing and learning. Only look at information you are legally allowed to access. Public does not mean you can do anything with it. Don't use the tool for stalking, harassment, doxxing or anything illegal.

The tool is provided as is, without any warranty. You are responsible for how you use it and for what you do with the results.

## Contributing

Found a bug? Open an issue and write what you ran and what happened. Have a fix? Send a pull request.

## License

See [LICENSE](LICENSE).
