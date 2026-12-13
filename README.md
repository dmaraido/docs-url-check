# Red Hat docs link checker — in KCS articles and plain URLs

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

Either install it as a persistent command:

```console
$ uv tool install git+https://github.com/dmaraido/docs-url-check.git
$ docs-url-check --help
```

(or run `uv tool upgrade docs-url-check` later to update it), or run it
straight from a clone — nothing is installed, uv resolves the dependencies
on the first run:

```console
$ git clone https://github.com/dmaraido/docs-url-check.git
$ cd docs-url-check
$ uv run docs-url-check '<candidate-url>'
```

## Uninstall

```console
$ uv tool uninstall docs-url-check
```

(The run-from-a-clone flow installs nothing — just delete the clone
directory.)

## Usage

```console
$ docs-url-check 7049796   # check KCS article 7049796 for reorg-broken doc links
$ docs-url-check '<url>'   # live-verify a docs.redhat.com URL (proposes a fix)
$ docs-url-check --help    # all options, output formats and examples
```

A URL check prints: an ok URL prints just `OK: <url>`; otherwise the URL is
followed by its replacement:

```console
** OLD ** https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/advanced_networking/changing-cluster-network-mtu
** NEW ** https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/optimize-nw_cluster_mtu_change__tune_network_performance
```

An article check lists the article's existing docs URLs one per line —
`[OK] <url>` when ok, or `[NOTOK] <old-url>` followed by `[NEW] <new-url>`
(auto-verified replacement) or `[N/A] <reason>` when none can be found —
plus a footer line stating how many of the existing docs URLs need to be
fixed:

```console
Existing docs URLs (20):
  [OK] https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html-single/configuring_and_managing_networking/index

  [NOTOK] https://docs.redhat.com/en/documentation/openshift_container_platform/4.20/html/advanced_networking/changing-cluster-network-mtu
  [NEW] https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/optimize-nw_cluster_mtu_change__tune_network_performance

# 16 of 20 existing doc URL(s) need to be fixed
```

The markers are colored when stdout is a terminal (`[OK]`/`[NEW]` green,
`[NOTOK]` red, `[N/A]` orange; `NO_COLOR` disables, `CLICOLOR_FORCE`
forces); piped output carries no escape codes.

Article fetching may need a Red Hat SSO login. Pass your username with
`--sso-user <redhat-user>` or set `RHKB_SSO_USER` in the environment: the
username is auto-filled on the SSO page, the password + 2FA are always typed
by the human. On a missing/expired session the tool opens Chrome on the
login page and continues automatically once you log in.

Chrome windows start minimized (only the SSO login window is visible). Never
run two Chrome-profile-sharing tools at once (profile SingletonLock).

`docs-url-check --help` shows the full option list, the output formats and examples. Internal modes (`--toc`,
`--wayback`, `--full <id>` for a live check of every link in an article,
`--json`, `--agent`) exist but are hidden; read
the module docstring (`src/docs_url_check/cli.py`) for details. For agents:
`--json` carries a `fallback` field per unresolved entry, and `--agent`
appends a one-line fallback pointer to the human-format output — the human
default output never mentions it.

## Tests

```console
$ uv run python tests/test_docs_url_check.py
```
