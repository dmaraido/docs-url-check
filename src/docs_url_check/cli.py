#!/usr/bin/env python3
"""docs-url-check - live-verify documentation URLs, and check Red Hat KCS
articles for broken/rotted doc links (docs.redhat.com reorg damage).

Usage:
    docs-url-check --url URL [URL ...]   # live-verify URL(s); a reorg-broken
                                             # one also gets a new, live-verified
                                             # replacement proposed (anything not
                                             # from docs.redhat.com is discarded,
                                             # with a note on stderr)
    docs-url-check --kcs ID [ID ...]     # check KCS article(s) for links
                                             # broken by the reorg (products
                                             # migrated to the new flat docs
                                             # platform); lists the article's
                                             # docs URLs ([OK]/[NEW] green, [NOTOK]
                                             # red, [N/A] orange)
    --sso-user USERNAME (or env RHKB_SSO_USER):
                                             # Red Hat username, auto-filled
                                             # on the SSO form when a login
                                             # is needed; mandatory at login
                                             # time (the tool exits asking
                                             # for it if the session is gone)

The --kcs/--url flags are OPTIONAL: bare positional arguments are
dispatched by shape (a URL-like argument runs like --url, a KCS ID runs
like --kcs):
    docs-url-check 7049796               # == --kcs 7049796
    docs-url-check '<url>'               # == --url '<url>'

Internal options (hidden from --help):
    docs-url-check --full 7142081        # full live check of every link
    docs-url-check --full 7142081 --json # machine-readable output
    --toc red_hat_openshift_service_mesh/3.5 # list a docs book's topics
    --wayback URL                            # list Wayback Machine captures
    --no-remap                               # with --kcs: detection only
    --agent                                  # human-format output that also
                                             # prints the agent-facing fallback
                                             # line for unresolved hits (human
                                             # default and --json handle the
                                             # fallback differently: --json
                                             # carries it per unresolved entry,
                                             # human output never mentions it)
    --remap-all                              # with --kcs: widen the candidate
                                             # search to the whole book
    --verify URL...                          # legacy alias of --url
    --reorg ID...                            # legacy alias of --kcs

Verdicts:
    OK                2xx, path kept, anchor present (or no anchor)
    PATH_CHANGED      redirected to a different path (e.g. product rename,
                      latest -> new major) - inspect FINAL
    PATH_DROPPED      redirected to an ancestor path (book root) - the docs
                      reorg signature: the target page no longer exists
    ANCHOR_MISSING    page loads but id="#fragment" is not in the DOM
    BROKEN            404/410 or connection failed
    AKAMAI_BLOCKED    docs.redhat.com refused this client - retry later,
                      verify via --wayback instead
    MANUAL            401/403 on non-docs hosts (auth-walled, not broken)

docs.redhat.com pages are checked with windowed Chrome (headless is
Akamai-blocked); other hosts go through the browser context's request API.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from urllib.parse import urljoin, urlsplit

from docs_url_check import portal as rhkb

DOCS_HOST = "docs.redhat.com"
ACCESS_HOST = "access.redhat.com"
ANCHOR_WAIT_MS = 8000  # SPA pages need time to render section ids


def _use_color():
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("CLICOLOR_FORCE") is not None:
        return True
    return sys.stdout.isatty()


USE_COLOR = _use_color()
GREEN, RED, ORANGE, RESET = "\x1b[32m", "\x1b[31m", "\x1b[38;5;208m", "\x1b[0m"


def color(text, code):
    return f"{code}{text}{RESET}" if USE_COLOR else text

# Agent-facing only (never printed in human CLI output): the pointer an
# agent needs for the hits the tool cannot auto-remap. Human output stays
# free of any docs-MCP references.
AGENT_FALLBACK = ("docs-MCP remap phase: redhat_docs_fetch(url=<old url>, "
                  "query=<hint>) -> redhat_docs_search(<old section heading>) "
                  "-> verify candidates with docs-url-check --url "
                  "(skill: kcs-linkcheck)")


def extract_links(data):
    """Walk the article JSON, collect (url -> {texts, sections, count})."""
    links = {}

    def walk(node, field):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, k if field is None else f"{field}.{k}")
        elif isinstance(node, list):
            for v in node:
                walk(v, field)
        elif isinstance(node, str):
            for m in re.finditer(r'<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                                 node, re.S | re.I):
                raw = m.group(1).strip()
                if raw.startswith(("#", "mailto:", "tel:")):
                    continue
                url = urljoin(f"https://{ACCESS_HOST}/", raw)
                text = re.sub(r"<[^>]+>", "", m.group(2))
                e = links.setdefault(url, {"texts": set(), "sections": set(),
                                           "count": 0})
                e["texts"].add(" ".join(text.split()))
                e["sections"].add(field or "?")
                e["count"] += 1

    walk(data, None)
    return links


def check_docs_page(page, url):
    """Load a docs.redhat.com page in a real tab; check status, path, anchor."""
    out = {"url": url}
    parts = urlsplit(url)
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(ANCHOR_WAIT_MS)
    except Exception as e:
        out.update(verdict="BROKEN", note=f"navigation failed: {e}")
        return out

    out["status"] = resp.status if resp else None
    out["title"] = page.title()
    out["final_url"] = page.url.split("#")[0]
    if out["status"] == 403 or "Access Denied" in out["title"]:
        out["verdict"] = "AKAMAI_BLOCKED"
        return out
    if out["status"] == 404:
        out["verdict"] = "BROKEN"
        return out

    op = [p for p in parts.path.split("/") if p]
    fp = [p for p in urlsplit(out["final_url"]).path.split("/") if p]
    if fp == op:
        out["verdict_path"] = "kept"
    elif not op:
        out["verdict_path"] = "kept"  # bare domain -> language root is fine
    elif op[:len(fp)] == fp:
        out["verdict_path"] = "dropped_ancestor"
    else:
        out["verdict_path"] = "changed"

    if parts.fragment:
        try:
            found = page.evaluate(
                "f => document.getElementById(f) !== null", parts.fragment)
        except Exception as e:
            found = None
            out["anchor_note"] = f"evaluate failed: {e}"
        out["anchor"] = "present" if found else "absent"
    else:
        out["anchor"] = "none"

    if out["verdict_path"] == "dropped_ancestor":
        out["verdict"] = "PATH_DROPPED"
    elif out["verdict_path"] == "changed":
        out["verdict"] = ("PATH_CHANGED" if out["anchor"] in ("none", "present")
                          else "PATH_CHANGED/ANCHOR_MISSING")
    elif out["anchor"] == "absent":
        out["verdict"] = "ANCHOR_MISSING"
    else:
        out["verdict"] = "OK"
    return out


def check_other(context, url):
    """Non-docs hosts via the browser context's request API (follows refs)."""
    out = {"url": url}
    try:
        resp = context.request.get(url, timeout=30000)
        out["status"] = resp.status
        out["final_url"] = resp.url
        if 200 <= resp.status < 400:
            out["verdict"] = "OK"
        elif resp.status in (401, 403):
            out["verdict"] = "MANUAL"
        else:
            out["verdict"] = "BROKEN"
    except Exception as e:
        out["status"] = None
        out["verdict"] = "BROKEN"
        out["note"] = f"request failed: {e}"
    return out


def check_url(context, page, url):
    if urlsplit(url).netloc == DOCS_HOST:
        return check_docs_page(page, url)
    return check_other(context, url)


def fetch_article(pw, aid, sso_user=None):
    """api_get with SSO login on demand (mirrors rhkb main())."""
    context = rhkb.launch(pw, headless=False)
    try:
        data = rhkb.api_get(context, aid)
        restricted = rhkb.is_restricted(data)
    finally:
        context.close()
    if restricted:
        data = rhkb.login_and_wait(pw, aid, sso_user)
        context = rhkb.launch(pw, headless=False)
        try:
            data = rhkb.api_get(context, aid)
        finally:
            context.close()
    if rhkb.is_restricted(data):
        sys.exit("error: could not authenticate against access.redhat.com")
    return data


# ---- reorg detection -------------------------------------------------------

# Products migrated to the new flat docs platform (docs.redhat.com reorg
# 2026-11).  old product slug -> (new slug, first flat version,
# old-anchor policy on flat pages).  Policy "drop": each old section became
# its own page, old #fragment ids do not survive.  Policy "keep": topic pages
# keep old section ids (minus the trailing '_<assembly>' suffix).
# Add rows here as further products migrate (signals: flat URLs in docs
# search results, page_type "aem_topic" in fetched pages, and old-style
# /html/ links PATH_DROPPED to the book root in --verify).  Not yet migrated:
# red_hat_openshift_data_foundation (<=4.17 old-style), OCP <=4.19,
# OSSM <=3.3, RHEL <=9.
MIGRATIONS = {
    "openshift_container_platform": ("red_hat_openshift", (4, 20), "drop"),
    "openshift_service_mesh": ("red_hat_openshift_service_mesh", (3, 4), "keep"),
    "red_hat_enterprise_linux": ("red_hat_enterprise_linux", (10,), "keep"),
}


def parse_doc_url(url):
    """Split a documentation URL into product / version / rest / fragment,
    or None if it is not a docs.redhat.com (or legacy access.redhat.com)
    documentation URL."""
    parts = urlsplit(url)
    if parts.netloc == DOCS_HOST:
        segs = [s for s in parts.path.split("/") if s]
        # /en/documentation/<product>/<version>/...
        if len(segs) < 4 or segs[1] != "documentation":
            return None
        prod_i = 2
    elif parts.netloc == ACCESS_HOST:
        segs = [s for s in parts.path.split("/") if s]
        # legacy /documentation/<lang>/<product>/<version>/...
        if len(segs) < 5 or segs[0] != "documentation":
            return None
        prod_i = 2
    else:
        return None
    return {"product": segs[prod_i], "version": segs[prod_i + 1],
            "rest": segs[prod_i + 2:], "fragment": parts.fragment}


def version_num(v):
    """'4.20' -> (4, 20); None for non-numeric versions like 'latest'."""
    try:
        return tuple(int(x) for x in v.split("."))
    except ValueError:
        return None


def reorg_status(info):
    """Classify a parsed doc URL for reorg damage, any migrated product.

    Returns (kind, note) or None if the URL is out of scope:
      BROKEN_REORG    old-style assembly URL (html/html-single/...) under
                      EITHER slug (pre- or post-migration) for a version
                      at/after the product's flat migration (or 'latest') -
                      redirected to the book root in a browser; the target
                      page no longer exists.  Old-style URLs under the NEW
                      slug occur in published articles: the product rename
                      rolled out independently of the flat migration, so
                      docs URLs got the new slug while keeping the old
                      html/<book>/<assembly> path (verified on KCS 7151016).
      SUSPECT_SLUG    flat-style link under a pre-migration product slug
      SUSPECT_ANCHOR  flat page of a product whose flat pages drop old
                      anchors, carrying a #fragment
    """
    v = info["version"]
    ver = version_num(v) or (0,)
    for old, (new, first, policy) in MIGRATIONS.items():
        if info["product"] not in (old, new) or not info["rest"]:
            continue
        is_new = v == "latest" or ver >= first
        if not is_new:
            continue
        if info["rest"][0].startswith("html"):
            return ("BROKEN_REORG",
                    f"migrated to {new}/{v} flat URLs "
                    f"(anchors on flat pages: {policy})")
        if info["product"] == old and old != new:
            return ("SUSPECT_SLUG",
                    f"flat-style link under pre-migration slug; use {new}/{v}")
        continue  # new slug, flat path: the valid new form
    for old, (new, first, policy) in MIGRATIONS.items():
        if (info["product"] == new and policy == "drop"
                and info["fragment"] and info["rest"]):
            return ("SUSPECT_ANCHOR",
                    "flat page; this product's flat pages keep no old anchors")
    return None


def search_hint(texts, info):
    """Best guess of the old section title (a search hint for manual mapping)."""
    for t in texts:
        if t:
            return t
    if info["fragment"]:
        # anchors carry a trailing '_<assembly>' suffix - the section id is
        # the part before the first '_'
        sec = info["fragment"].split("_")[0].replace("-", " ").strip()
        if sec:
            return sec[0].upper() + sec[1:]
    if info["rest"]:
        return info["rest"][-1].split(".")[0].replace("-", " ").capitalize()
    return ""


# ---- automated remap (keep-policy products) -------------------------------
#
# For BROKEN_REORG hits of products whose flat pages KEEP old anchor ids
# (MIGRATIONS policy "keep": OSSM >=3.4, RHEL >=10), the new URL can be
# found WITHOUT any external lookup: the old #fragment (minus the trailing
# '_<assembly>' suffix) survives as an in-page section id on the new flat
# page.  So: list the book's topic pages, shortlist by anchor-derived
# tokens (with a stem fallback), then live-verify each candidate in Chrome
# (path kept + id present in DOM).  Products with policy "drop" (OCP: each
# old section became its own page, no anchors) still need manual mapping -
# for those the tool reports no automatic replacement.

REMAP_STOP_TOKENS = {"ossm", "istio", "openshift", "red", "hat", "rhel"}
REMAP_MAX_CANDIDATES = 30


def book_topics(context, page, product, version):
    """(product, version, [(url, title), ...]) of a docs book's topic pages.

    'latest' resolves to the concrete version via the redirect."""
    base = f"https://{DOCS_HOST}/en/documentation/{product}/{version}"
    page.goto(base, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(ANCHOR_WAIT_MS)
    segs = [s for s in urlsplit(page.url.split("#")[0]).path.split("/") if s]
    if len(segs) >= 4 and segs[1] == "documentation":
        product, version = segs[-2], segs[-1]
    html = page.content()
    pat = (rf'href="(/en/documentation/{re.escape(product)}/{re.escape(version)}'
           rf'/[^"]+)"[^>]*>([^<]+)<')
    out, seen = [], set()
    for m in re.finditer(pat, html):
        href, title = m.group(1), m.group(2).strip()
        if href.endswith((".css", ".js", ".png")) or any(
                s in href for s in ("html-single", "html-index")):
            continue
        url = f"https://{DOCS_HOST}{href}"
        if url in seen:
            continue
        seen.add(url)
        out.append((url, title))
    return product, version, out


def remap_tokens(anchor):
    """Distinctive word tokens of the old section id."""
    return [t for t in re.split(r"[-_]", anchor)
            if len(t) >= 3 and t.lower() not in REMAP_STOP_TOKENS]


def shortlist_candidates(topics, anchor):
    """Candidate flat pages ranked by anchor-token match (exact, then stem)."""
    tokens = remap_tokens(anchor)
    haystack = [(u, f"{u} {t}".lower()) for u, t in topics]
    exact = [u for u, hay in haystack if any(t.lower() in hay for t in tokens)]
    if exact:
        return exact, "anchor tokens"
    stems = [t[:6] for t in tokens if len(t) >= 8] or \
            [t[:4] for t in tokens if len(t) >= 4]
    if len(tokens) == 1:
        stems = [tokens[0][:max(4, len(tokens[0]) - 2)]]
    if not stems:
        return [], "no anchor tokens"
    stemmed = [u for u, hay in haystack if any(s.lower() in hay for s in stems)]
    return stemmed, f"anchor stems {stems}"


def remap_tokens_src(rec):
    """Token source for candidate scoring: the old section id if a fragment
    exists, else the last path segment of the old URL (its slug usually
    derives from the old section title)."""
    if rec["fragment"]:
        return rec["fragment"].split("_")[0]
    path = rec.get("path") or ""
    return path.rstrip("/").split("/")[-1]


TITLE_STOP = {"the", "a", "an", "of", "for", "to", "and", "in", "on",
              "your", "with", "using", "by"}


def _title_words(title):
    """Title words with compound CamelCase split (NodeNetworkConfigurationPolicy
    -> node network configuration policy)."""
    words = []
    for w in title.split():
        words.extend(re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", w) or [w])
    return words


def _stems(words):
    """Light stemming: strip plural/gerund suffixes and a trailing 'e' so
    that replacing~replace, changing~change, migration~migrate match."""
    out = set()
    for w in words:
        w = w.lower().strip(".,()")
        for suf in ("ations", "ation", "ings", "ing", "ies", "es", "ed", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[:-len(suf)]
                break
        out.add(w.rstrip("e"))
    return out


def _stem_match(a, b):
    return a == b or (len(a) >= 4 and len(b) >= 4
                      and (b.startswith(a) or a.startswith(b)))


def _match_count(needle, haystack):
    n = 0
    for a in needle:
        if any(_stem_match(a, b) for b in haystack):
            n += 1
    return n


def shortlist_by_score(topics, src, context_src=""):
    """Rank all topic pages by word overlap between src (an old section id
    or slug) and each topic's slug+title. Returns [(score, url, title)],
    best first.  Ranking key, in order:
    - matched section-id tokens (stemmed; boilerplate tokens like k8s/
      nmstate/virt are stopped)
    - matched tokens in the title specifically (favors the page named like
      the old section over pages that merely mention it in the slug)
    - fewest extra title words (verbatim title outranks 'Prerequisites
      for ...')
    - non-clone pages (no trailing _2/_3...) before same-content clones
    - context matches: context_src (rest of the old fragment + parent
      path, e.g. '..._ipi-install-installation-workflow') disambiguates
      remaining ties (ipi vs upi page)
    - shorter URL
    """
    src_tokens = [t for t in remap_tokens(src)
                  if t.lower() not in REMAP_STOP_TOKENS
                  and t.lower() not in TITLE_STOP]
    sec = _stems(src_tokens)
    if not sec:
        return []
    ctx = _stems(t for t in remap_tokens(context_src)
                 if t.lower() not in REMAP_STOP_TOKENS
                 and t.lower() not in TITLE_STOP) - sec
    # successors of an "about ..." section are concept pages, not
    # procedures with a contradicting verb ("Uninstalling the operator"
    # must not replace "About the operator")
    is_about_src = any(t.lower() == "about" for t in src_tokens)
    act_start = ("install", "uninstall", "configure", "configuring",
                 "create", "update", "delete", "remove", "disable",
                 "enable", "migrate", "migrating", "monitor", "manage",
                 "view", "upgrade", "downgrade", "scale", "rotate",
                 "restore", "back up", "replace", "replacing")
    scored = []
    for url, title in topics:
        if is_about_src and title.lower().startswith(act_start):
            continue
        slug = url.rsplit("/", 1)[1]
        words = _stems([w for w in re.split(r"[-_ /]", f"{slug} {title}") if w])
        primary = _match_count(sec, words)
        if not primary:
            continue
        title_stems = _stems(_title_words(title))
        in_title = _match_count(sec, title_stems)
        matched = {a for a in sec if any(_stem_match(a, b) for b in words)}
        extra = len({w for w in title_stems - matched
                     if len(w) >= 3 and w not in TITLE_STOP})
        clone = 1 if re.search(r"_[2-9]$", slug) else 0
        ctx_hits = _match_count(ctx, words) if ctx else 0
        scored.append((-primary, -in_title, extra, clone, -ctx_hits,
                       len(url), url, title))
    scored.sort(key=lambda s: s[:-2])
    # minimum confidence: the best candidate must match >= 60% of the
    # section tokens ("about_jobset"-style generic matches are rejected)
    required = max(2, -(-len(sec) * 3 // 5))
    return [(-s[0], s[6], s[7]) for s in scored if -s[0] >= required]


def remap_broken_reorg(context, page, rec, remap_all=False):
    """Find + live-verify the new URL for a BROKEN_REORG hit.

    Two strategies:
    - fragment + anchor-keep product (policy "keep"): the old #fragment
      (minus '_<assembly>') survives as a section id on the new flat page;
      candidates are verified by anchor-in-DOM.  confidence "anchor".
      Every other case falls through to title matching:
    - no fragment (or anchors dropped): rank the book's topics by word
      overlap of the old section slug / fragment id with topic slug+title,
      live-check the best pages load.  confidence "title" - a CANDIDATE,
      not an anchor-verified match.

    Returns {"url": ..., "basis": ..., "confidence": "anchor"|"title",
    "checked"/"shortlist"/"topics": n} on success, or {"error": ...},
    or None when the product is not in MIGRATIONS."""
    if rec["kind"] != "BROKEN_REORG":
        return None
    row = next((r for old, r in MIGRATIONS.items()
                if rec["product"] in (old, r[0])), None)
    if not row:
        return None
    new_slug = row[0]
    if rec["fragment"] and row[2] == "keep":
        anchor = rec["fragment"].split("_")[0]
        prod, ver, topics = book_topics(context, page, new_slug,
                                        rec["version"])
        if not topics:
            return {"error": f"no topics found for {prod}/{ver}"}
        cand, basis = shortlist_candidates(topics, anchor)
        if not cand and not remap_all:
            return {"error": "no token-matched candidate (retry with "
                             "--remap-all)",
                    "checked": 0, "shortlist": 0, "topics": len(topics),
                    "basis": basis}
        scope = cand[:REMAP_MAX_CANDIDATES] if cand else \
                [u for u, _ in topics] if remap_all else []
        checked = 0
        for u in scope:
            checked += 1
            res = check_docs_page(page, f"{u}#{anchor}")
            if res.get("verdict") == "OK":
                return {"url": f"{u}#{anchor}", "basis":
                        f"old anchor id '{anchor}' live on flat page ({basis})",
                        "confidence": "anchor", "checked": checked,
                        "shortlist": len(scope), "topics": len(topics)}
        return {"error": "anchor not found on any checked candidate",
                "checked": checked, "shortlist": len(scope),
                "topics": len(topics), "basis": basis}

    # title-match strategy: fragment ids dropped by the reorg (or absent)
    src = remap_tokens_src(rec)
    if not src:
        return {"error": "old URL has neither fragment nor path to derive "
                         "a section title from"}
    prod, ver, topics = book_topics(context, page, new_slug, rec["version"])
    if not topics:
        return {"error": f"no topics found for {prod}/{ver}"}
    scored = shortlist_by_score(topics, src,
                                context_src=f"{rec['fragment']} "
                                            f"{rec.get('path', '')}")
    if not scored:
        return {"error": "no confident candidate among the book's "
                         f"{len(topics)} topics (the old section may have "
                         "no direct successor)",
                "checked": 0, "shortlist": 0, "topics": len(topics)}
    checked = 0
    for _score, u, _title in scored[:REMAP_MAX_CANDIDATES]:
        checked += 1
        res = check_docs_page(page, u)
        if res.get("verdict") == "OK":
            return {"url": u, "basis":
                    f"title-matched candidate ({src!r} -> page; the old URL "
                    "carries no verifiable anchor)",
                    "confidence": "title", "checked": checked,
                    "shortlist": min(len(scored), REMAP_MAX_CANDIDATES),
                    "topics": len(topics)}
    return {"error": "title-matched candidate(s) failed the live check",
            "checked": checked, "shortlist": min(len(scored),
                                                 REMAP_MAX_CANDIDATES),
            "topics": len(topics)}


def suggest_replacement(context, page, url, remap_all=False):
    """For a docs URL whose live check did not pass, try to produce a
    live-verified replacement, derived from the URL alone.

    Returns {"url": new_url, "basis": ...} on success,
    {"error": reason} when a replacement exists but could not be derived
    automatically, or None when the URL is not reorg-damaged."""
    info = parse_doc_url(url)
    if not info:
        return None
    st = reorg_status(info)
    if not st:
        return None
    kind, _note = st
    if kind == "BROKEN_REORG":
        rec = {"kind": kind, "product": info["product"],
               "version": info["version"], "fragment": info["fragment"],
               "path": "/".join(info["rest"])}
        rem = remap_broken_reorg(context, page, rec, remap_all=remap_all)
        return rem or {"error": "product not supported by the "
                                "automatic remapper"}
    if kind == "SUSPECT_ANCHOR":
        bare = url.split("#")[0]
        r = check_docs_page(page, bare)
        if r.get("verdict") == "OK":
            return {"url": bare, "basis":
                    "flat pages of this product keep no old anchors - "
                    "fragment dropped"}
        return {"error": f"page without fragment did not verify "
                         f"({r.get('verdict')})"}
    if kind == "SUSPECT_SLUG":
        row = MIGRATIONS[info["product"]]
        cand = url.replace(f"/{info['product']}/", f"/{row[0]}/", 1)
        if row[2] == "drop":
            cand = cand.split("#")[0]
        r = check_docs_page(page, cand)
        if r.get("verdict") == "OK":
            return {"url": cand, "basis": f"product slug renamed to {row[0]}"}
        return {"error": f"slug-swapped candidate did not verify "
                         f"({r.get('verdict')})"}
    return None


def cmd_reorg(pw, args):
    articles, unique = [], {}
    for a in args.reorg:
        aid = rhkb.article_id(a)
        data = fetch_article(pw, aid, args.sso_user)
        title = data.get("kbase", {}).get("title", "?")
        links = extract_links(data)
        n_docs, hits, doc_urls = 0, [], []
        for url, e in sorted(links.items()):
            info = parse_doc_url(url)
            if not info:
                continue
            n_docs += 1
            doc_urls.append(url)
            st = reorg_status(info)
            if not st:
                continue
            kind, note = st
            rec = {"url": url, "kind": kind,
                   "product": info["product"], "version": info["version"],
                   "book": info["rest"][1] if kind == "BROKEN_REORG"
                   and len(info["rest"]) > 1 else
                   (info["rest"][0] if info["rest"] else ""),
                   "path": "/".join(info["rest"]),
                   "fragment": info["fragment"],
                   "hint": search_hint(e["texts"], info),
                   "note": note,
                   "texts": sorted(e["texts"]), "sections": sorted(e["sections"]),
                   "count": e["count"]}
            hits.append(rec)
            u = unique.setdefault(url, {k: rec[k] for k in
                                        ("url", "kind", "product", "version",
                                         "book", "path", "fragment", "hint",
                                         "note", "texts")})
            u.setdefault("articles", []).append(aid)
        articles.append({"id": aid, "title": title,
                         "links_total": len(links), "doc_links": n_docs,
                         "doc_urls": doc_urls,
                         "hits": hits})

    # automated remap+verify, unless disabled or nothing to remap
    todo = [r for art in articles for r in art["hits"]
            if r["kind"] == "BROKEN_REORG" and r["fragment"]]
    if todo and not args.no_remap:
        context = rhkb.launch(pw, headless=False)
        try:
            page = context.new_page()
            for rec in todo:
                key = (rec["url"])
                try:
                    rem = remap_broken_reorg(context, page, rec,
                                             remap_all=args.remap_all)
                except Exception as ex:
                    rem = {"error": f"remap failed: {ex}"}
                rec["remap"] = rem
                for art in articles:
                    for r in art["hits"]:
                        if r["url"] == key:
                            r["remap"] = rem
        finally:
            context.close()
        for u in unique.values():
            for art in articles:
                for r in art["hits"]:
                    if r["url"] == u["url"] and "remap" in r:
                        u["remap"] = r["remap"]

    if args.json:
        for art in articles:
            for r in art["hits"]:
                if not (r.get("remap") or {}).get("url"):
                    r["fallback"] = AGENT_FALLBACK
        for u in unique.values():
            if not (u.get("remap") or {}).get("url"):
                u["fallback"] = AGENT_FALLBACK
        print(json.dumps({"articles": articles,
                          "unique": sorted(unique.values(),
                                           key=lambda r: r["url"])}, indent=2))
        return

    def fix_replacement(r):
        """(new_url, None) when a replacement was found, else
        (None, reason) saying why there is no automatic one."""
        rem = r.get("remap")
        if rem and rem.get("url"):
            return rem["url"], None
        if rem and rem.get("error"):
            return None, rem["error"]
        if r["kind"] == "SUSPECT_ANCHOR":
            return None, ("drop the #fragment -> "
                          + r["url"].split("#", 1)[0])
        if r["kind"] == "SUSPECT_SLUG":
            return None, r.get("note") or "wrong product slug"
        return None, "no automatic replacement (manual mapping needed)"

    for art in articles:
        print(f"\nKCS {art['id']} - {art['title']}")
        print(f"{art['links_total']} unique links · {art['doc_links']} doc · "
              f"{len(art['hits'])} reorg hit(s)")
        hits_by_url = {r["url"]: r for r in art["hits"]}
        if art["doc_urls"]:
            print(f"Existing docs URLs ({len(art['doc_urls'])}):")
            for url in art["doc_urls"]:
                r = hits_by_url.get(url)
                if r is None:
                    print(f"  {color('[OK]', GREEN)} {url}")
                    print()
                    continue
                print(f"  {color('[NOTOK]', RED)} {url}")
                new_url, reason = fix_replacement(r)
                if new_url:
                    print(f"  {color('[NEW]', GREEN)} {new_url}")
                else:
                    print(f"  {color('[N/A]', ORANGE)} {reason}")
                print()
    n = sum(len(a["hits"]) for a in articles)
    nu = len(unique)
    total_docs = sum(a["doc_links"] for a in articles)
    print()
    print(f"# {n} hit(s) across {len(articles)} article(s)"
          + (f" ({nu} unique URL(s))" if len(articles) > 1 else ""))
    if n:
        print(f"# {n} of {total_docs} existing doc URL(s) need to be fixed")
    unmapped = sum(1 for a in articles for r in a["hits"]
                   if not (r.get("remap") or {}).get("url"))
    if n == 0:
        print(f"# all {total_docs} existing doc URL(s) are ok - nothing to fix")
    elif unmapped:
        print(f"# {unmapped} hit(s) without an automatically verified "
              "replacement (manual mapping needed)")
    if args.agent and unmapped:
        print(f"# fallback: {AGENT_FALLBACK}")


def fmt_result(r):
    bits = [r["verdict"]]
    if r.get("status") is not None:
        bits.append(f"HTTP {r['status']}")
    if r.get("final_url") and r["final_url"] != r["url"]:
        bits.append(f"FINAL {r['final_url']}")
    if r.get("title"):
        bits.append(f"TITLE {r['title'].strip()[:80]}")
    if r.get("anchor") and r["anchor"] not in ("none",):
        bits.append(f"ANCHOR {r['anchor']}")
    if r.get("note"):
        bits.append(f"NOTE {r['note']}")
    return " | ".join(bits)


def print_report(results, links=None, article=None):
    if article:
        print(f"# {article}")
        print(f"# {len(results)} links checked"
              + (f" ({len(links)} unique)" if links else ""))
        print()
    for url, r in results:
        e = (links or {}).get(url, {})
        if e:
            text = next(iter(t for t in e["texts"] if t), "")
            secs = ",".join(sorted(e["sections"]))
            print(f"[{r['verdict']}] {url}")
            print(f"    text: {text!r}  sections: {secs}  x{e['count']}")
        else:
            print(f"[{r['verdict']}] {url}")
        extra = fmt_result(r)
        print(f"    {extra}")
        print()


def cmd_check(pw, args):
    aid = rhkb.article_id(args.article)
    data = fetch_article(pw, aid, args.sso_user)
    links = extract_links(data)
    print(f"[docs-url-check] {len(links)} unique links found", file=sys.stderr)

    context = rhkb.launch(pw, headless=False)
    results = []
    try:
        page = context.new_page()
        for i, url in enumerate(sorted(links), 1):
            print(f"[docs-url-check] ({i}/{len(links)}) {url}", file=sys.stderr)
            results.append((url, check_url(context, page, url)))
    finally:
        context.close()

    if args.json:
        print(json.dumps(
            [{"url": u, "text": sorted(links[u]["texts"]),
              "sections": sorted(links[u]["sections"]), **r}
             for u, r in results], indent=2))
        return
    slim = [(u, {k: v for k, v in r.items() if k != "title"})
            for u, r in results]
    print_report(slim, links,
                 article=f"KCS {aid}: {data.get('kbase', {}).get('title', '?')}")
    bad = [u for u, r in results
           if r["verdict"] not in ("OK", "MANUAL", "AKAMAI_BLOCKED")]
    print(f"# {len(bad)} link(s) need attention")
    for u in bad:
        print(f"#   - {u}")


def cmd_verify(pw, args):
    urls = []
    for url in args.verify:
        if urlsplit(url).netloc == DOCS_HOST:
            urls.append(url)
        else:
            print(f"[docs-url-check] skipping non-docs.redhat.com URL: "
                  f"{url}", file=sys.stderr)
    if not urls:
        sys.exit("error: no docs.redhat.com URLs to check")

    context = rhkb.launch(pw, headless=False)
    results, remaps = [], {}
    try:
        page = context.new_page()
        for url in urls:
            res = check_url(context, page, url)
            results.append((url, res))
            if res.get("verdict") not in ("OK", "MANUAL", "AKAMAI_BLOCKED"):
                sugg = suggest_replacement(
                    context, page, url, remap_all=args.remap_all)
                if sugg:
                    remaps[url] = sugg
    finally:
        context.close()

    if args.json:
        print(json.dumps([
            {"url": u, "verdict": r.get("verdict"),
             "new": (remaps.get(u) or {}).get("url"),
             "new_basis": (remaps.get(u) or {}).get("basis"),
             **({} if (remaps.get(u) or {}).get("url")
                else {"fallback": AGENT_FALLBACK}),
             "detail": {k: v for k, v in r.items() if k != "title"}}
            for u, r in results], indent=2))
        return

    # old/new output: the old URL first, then the new one (user rule)
    for url, res in results:
        rem = remaps.get(url)
        if rem and rem.get("url"):
            print(f"** OLD ** {url}")
            print(f"** NEW ** {rem['url']}")
        elif res.get("verdict") == "OK":
            print(f"OK: {url}")   # ok URL - just say so, no old/new pair
        else:
            why = rem.get("error") if rem else res.get("verdict")
            print(f"** OLD ** {url}")
            print(f"** NEW ** no new URL found ({why})")
        if rem and rem.get("confidence") == "title":
            print("      (title-matched candidate - the old URL carries "
                  "no anchor to verify; confirm the page)")
        print()
    if args.agent:
        unresolved = [u for u, r in results
                      if not (remaps.get(u) or {}).get("url")
                      and r.get("verdict") != "OK"]
        if unresolved:
            print(f"# fallback for {len(unresolved)} unresolved URL(s): "
                  f"{AGENT_FALLBACK}")


def cmd_toc(pw, args):
    prod_in, _, ver_in = args.toc.partition("/")
    context = rhkb.launch(pw, headless=False)
    try:
        page = context.new_page()
        prod, ver, topics = book_topics(context, page, prod_in, ver_in)
    finally:
        context.close()
    if not topics:
        print("(no topic links found - check product/version)", file=sys.stderr)
        return
    if (prod, ver) != (prod_in, ver_in):
        print(f"# resolved to {prod}/{ver}")
    for url, title in topics:
        print(f"{title}\n    {url}")


def cmd_wayback(args):
    url = args.wayback
    u = (f"https://web.archive.org/cdx/search/cdx?url="
         f"{urlsplit(url).netloc}{urlsplit(url).path}"
         "&output=text&collapse=timestamp:8&limit=50")
    with urllib.request.urlopen(u, timeout=30) as r:
        for line in r.read().decode().splitlines():
            f = line.split(" ")
            if len(f) >= 5:
                print(f"{f[1]}  HTTP {f[4]}  {f[2]}")
    # closest snapshot:
    u2 = f"https://archive.org/wayback/available?url={url}"
    try:
        with urllib.request.urlopen(u2, timeout=30) as r:
            snap = json.load(r).get("archived_snapshots", {}).get("closest")
            if snap:
                print(f"\nclosest: {snap['timestamp']}  {snap['url']}")
    except Exception:
        pass


def _is_kcs_arg(a):
    """A bare argument that denotes a KCS article (vs a URL)."""
    return bool(re.fullmatch(r"\d+", a)
                or re.search(r"(?:kb|solutions|articles)/\d+", a))


def _looks_like_url(a):
    """A bare argument that denotes a URL."""
    a = a.lower()
    return ("://" in a or a.startswith(("www.", "docs.redhat.com/",
                                        "access.redhat.com/")))


class _CapitalizedSectionsArgumentParser(argparse.ArgumentParser):
    """Capitalize the first word of each help section header."""
    def format_help(self):
        text = super().format_help()
        for old_hdr, new_hdr in (("usage:", "Usage:"),
                                 ("positional arguments:",
                                  "Positional arguments:"),
                                 ("optional arguments:",
                                  "Optional arguments:"),
                                 ("options:", "Options:")):
            text = text.replace(old_hdr, new_hdr, 1)
        return text


def main():
    ap = _CapitalizedSectionsArgumentParser(
        prog="docs-url-check",
        description="Live-verify documentation URLs, and check Red Hat KCS "
                    "articles for broken/reorg-damaged doc links.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  docs-url-check <kcs-id or kcs-url>  # flags optional: same as --kcs\n"
               "  docs-url-check '<url>'            # flags optional: same as --url\n"
               "  docs-url-check --kcs <kcs-id or kcs-url> --sso-user <redhat-user>, e.g. rhn-support-<username>\n"
               "  docs-url-check --url '<candidate-url>'")
    # public interface (all that shows in --help)
    ap.add_argument("--url", nargs="+", metavar="URL", dest="verify",
                    help="live-verify URL(s); a reorg-broken one also gets "
                         "a new, live-verified replacement proposed")
    ap.add_argument("--kcs", nargs="+", metavar="KCS", dest="reorg",
                    help="check KCS article(s) for reorg-broken links; "
                         "prints new, live-verified URL(s) when found")
    ap.add_argument("items", nargs="*", metavar="KCS|URL",
                    help="KCS ID(s) and/or URL(s), exactly as with "
                         "--kcs/--url - the flags are optional; a bare "
                         "value is dispatched by shape (an ID runs like "
                         "--kcs, a URL like --url)")
    ap.add_argument("--sso-user", metavar="USERNAME",
                    help="Red Hat username for the SSO login (required "
                         "when the saved session is expired; fallback: "
                         "env RHKB_SSO_USER)")
    # internal options: kept working, but hidden from --help
    ap.add_argument("--full", nargs="+", metavar="KCS", dest="full",
                    help=argparse.SUPPRESS)
    ap.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--agent", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--toc", metavar="PRODUCT/VERSION",
                    help=argparse.SUPPRESS)
    ap.add_argument("--wayback", metavar="URL", help=argparse.SUPPRESS)
    ap.add_argument("--no-remap", action="store_true",
                    help=argparse.SUPPRESS)
    ap.add_argument("--remap-all", action="store_true",
                    help=argparse.SUPPRESS)
    # legacy aliases of the public flags (pre-rename invocations)
    ap.add_argument("--verify", nargs="+", metavar="URL", dest="verify",
                    help=argparse.SUPPRESS)
    ap.add_argument("--reorg", nargs="+", metavar="KCS", dest="reorg",
                    help=argparse.SUPPRESS)
    args = ap.parse_args()
    if not args.sso_user:
        args.sso_user = os.environ.get("RHKB_SSO_USER")

    # bare positional arguments: dispatch by shape (the --kcs/--url flags
    # are optional)
    if args.items:
        urls, ids, bad = [], [], []
        for item in args.items:
            if _is_kcs_arg(item):
                ids.append(item)
            elif _looks_like_url(item):
                urls.append(item if "://" in item else f"https://{item}")
            else:
                bad.append(item)
        if bad:
            ap.error(f"cannot interpret as a KCS ID or a URL: "
                     f"{', '.join(bad)}")
        if args.json and urls and ids:
            ap.error("--json does not support mixed bare KCS/URL arguments; "
                     "use --kcs and --url separately")
        args.reorg = (args.reorg or []) + ids
        args.verify = (args.verify or []) + urls

    ran = False
    with __import__("playwright.sync_api",
                    fromlist=["sync_playwright"]).sync_playwright() as pw:
        if args.reorg:
            cmd_reorg(pw, args)
            ran = True
        if args.verify:
            cmd_verify(pw, args)
            ran = True
        if args.toc:
            cmd_toc(pw, args)
            ran = True
        if args.full:
            for a in args.full:
                args.article = rhkb.article_id(a)
                cmd_check(pw, args)
            ran = True
    if args.wayback:
        cmd_wayback(args)
        ran = True
    if not ran:
        ap.error("a KCS ID or a URL is required "
                 "(e.g. docs-url-check 7049796 or docs-url-check <url>)")


if __name__ == "__main__":
    main()
