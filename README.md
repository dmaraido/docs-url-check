# docs-url-check

Live-verify Red Hat documentation URLs, and check KCS articles for links
broken by the docs.redhat.com reorg (2026-11): products like OpenShift 4.20+
moved to a new flat docs platform, silently breaking deep links — old URLs
redirect to the book root with HTTP 200, so naive checkers report them fine.
The tool detects such links and, where possible, proposes a **new,
live-verified replacement URL**.

## Requirements

- [uv](https://docs.astral.sh/uv/) (or pip + Python ≥3.9)
- Google Chrome — the tool drives the system Chrome (`channel="chrome"`)
  through a persistent profile at `~/.cache/rhkb-chrome-profile`, so the SSO
  session survives across runs. access.redhat.com is Akamai-blocked for
  headless/CLI clients; headful is required.

## Install

```console
$ uv tool install git+https://github.com/dmaraido/docs-url-check.git
```

or run straight from a clone without installing:

```console
$ uv run docs-url-check --url '<candidate-url>'
```

## Uninstall

```console
$ uv tool uninstall docs-url-check
```

(The run-from-a-clone flow installs nothing — just delete the clone
directory.)

## Usage

```console
$ docs-url-check --url URL [URL ...]   # live-verify URL(s); a reorg-broken one
                                        # also gets a new, live-verified
                                        # replacement proposed
$ docs-url-check --kcs 7049796 [ID ...]  # check KCS article(s) for reorg-broken
                                        # links; lists the article's docs URLs
                                        # (ok/FIX) and prints new, live-verified
                                        # replacement URL(s) when found
```

The `--url`/`--kcs` flags are optional — bare values are dispatched by
shape: a KCS ID runs like `--kcs`, a URL like `--url` (`--sso-user` still
applies). An ok URL prints just `OK: <url>`.

```console
$ docs-url-check 7049796                # same as --kcs 7049796
$ docs-url-check '<url>'                # same as --url '<url>'
```

Article fetching may need a Red Hat SSO login. Pass your username with
`--sso-user <redhat-user>` or set `RHKB_SSO_USER` in the environment: the
username is auto-filled on the SSO page, the password + 2FA are always typed
by the human. On a missing/expired session the tool opens Chrome on the
login page and continues automatically once you log in.

Chrome windows start minimized (only the SSO login window is visible). Never
run two Chrome-profile-sharing tools at once (profile SingletonLock).

`docs-url-check --help` shows the public interface. Internal modes (`--toc`,
`--wayback`, `--full <id>` for a live check of every link in an article,
`--json`) exist but are hidden; read
the module docstring (`src/docs_url_check/cli.py`) for details.

## Tests

```console
$ uv run python tests/test_docs_url_check.py
```
