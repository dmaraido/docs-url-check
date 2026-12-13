#!/usr/bin/env python3
"""Unit tests for docs-url-check's reorg classifier (reorg_status/parse_doc_url)
and the title-match scorer (shortlist_by_score).

Run:  uv run python tests/test_docs_url_check.py   (repo root)

Covers the MIGRATIONS-driven classification of doc URLs for damage from the
2026-11 docs.redhat.com flat-platform migration, including old-style paths
under the NEW product slug (product rename rolled out independently of the
flat migration - found as a false PASS on published KCS 7151016).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from docs_url_check import cli as mod  # noqa: E402

reorg_status, parse_doc_url = mod.reorg_status, mod.parse_doc_url


def st(url):
    info = parse_doc_url(url)
    if info is None:
        return "NOT_A_DOC_URL"
    r = reorg_status(info)
    return r[0] if r else None


CASES = [
    # OCP: old slug, old path
    ("https://docs.redhat.com/en/documentation/openshift_container_platform/latest/html/installing/installing-bare-metal", "BROKEN_REORG"),
    ("https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/nodes/nodes-nodes-working", "BROKEN_REORG"),
    # OCP: NEW slug, old path (false PASS before the 2026-12-12 fix)
    ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/html/nodes/nodes-nodes-working", "BROKEN_REORG"),
    # OCP <=4.19: old-style still live, out of scope
    ("https://docs.redhat.com/en/documentation/openshift_container_platform/4.19/html/installing/installing-bare-metal", None),
    # OCP: flat link under old slug -> wrong slug; under new slug -> valid
    ("https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/configure-nw_hostprefix_about", "SUSPECT_SLUG"),
    ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/configure-nw_hostprefix_about", None),
    # OCP flat pages drop old anchors -> fragment is suspect
    ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/administer-etcd#some-anchor", "SUSPECT_ANCHOR"),
    # OSSM: the KCS 7151016 case - old-style path under NEW slug
    ("https://docs.redhat.com/en/documentation/red_hat_openshift_service_mesh/3.5/html/installing/ossm-spire_ossm-cert-manager#ossm-SPIRE-istio-integrate_ossm-SPIRE", "BROKEN_REORG"),
    ("https://docs.redhat.com/en/documentation/openshift_service_mesh/3.5/html/installing/ossm-spire_ossm-cert-manager", "BROKEN_REORG"),
    # OSSM <=3.3: old-style still live, out of scope
    ("https://docs.redhat.com/en/documentation/openshift_service_mesh/3.2/html/installing/ossm-spire", None),
    # OSSM: valid new flat link with kept anchor (policy "keep")
    ("https://docs.redhat.com/en/documentation/red_hat_openshift_service_mesh/3.5/secure-spire_within_a_single_cluster#ossm-SPIRE-istio-integrate", None),
    ("https://docs.redhat.com/en/documentation/openshift_service_mesh/3.5/secure-spire_within_a_single_cluster", "SUSPECT_SLUG"),
    # RHEL: slug unchanged; >=10 old-style broken, <=9 out of scope
    ("https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/10/html/configuring-basic-system-settings", "BROKEN_REORG"),
    ("https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/configuring-basic-system-settings", None),
    # ODF: not migrated
    ("https://docs.redhat.com/en/documentation/red_hat_openshift_data_foundation/4.17/html/installing", None),
    # non-doc URL: parse_doc_url guards before reorg_status is called
    ("https://docs.redhat.com/solutions/7151016", "NOT_A_DOC_URL"),
    ("https://access.redhat.com/documentation/en-us/openshift_container_platform/4.20/html/installing/index", "BROKEN_REORG"),  # legacy access.redhat.com URL
]


# scorer: title-similarity tie-break (real 4.20 data - the prerequisites
# page ties the procedure page on matched tokens; the title with fewer
# extra words must win)
SCORER_TESTS = [
    ([
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/optimize-nw_cluster_mtu_change_prerequisites",
         "Prerequisites for changing the cluster network MTU"),
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/optimize-nw_cluster_mtu_change__tune_network_performance",
         "Changing the cluster network MTU"),
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/optimize-nw_cluster_mtu_migration__tune_network_performance",
         "Begin the MTU migration"),
     ],
     "changing-cluster-network-mtu",
     "https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/optimize-nw_cluster_mtu_change__tune_network_performance"),
    # etcd: the troubleshoot-restore _2 clone's title ('Replacing the
    # unhealthy etcd member') matches the old fragment words exactly, but
    # the canonical administer- opener ('Replace an unhealthy etcd member')
    # must win via stemming + the clone penalty
    ([
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/troubleshoot-restore_replace_unhealthy_etcd_member_2",
         "Replacing the unhealthy etcd member"),
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/administer-replace_unhealthy_etcd_member_intro",
         "Replace an unhealthy etcd member"),
     ],
     "replacing-unhealthy-etcd-member",
     "https://docs.redhat.com/en/documentation/red_hat_openshift/4.20/administer-replace_unhealthy_etcd_member_intro"),
    # the no-fragment nmstate assembly: the manifest-file page must beat the
    # form/YAML variants (more section tokens in its title, camelCase split)
    # and the operator-name pages (k8s/nmstate are stopped tokens)
    ([
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/networking-k8s_nmstate_about_alternative_names",
         "Configure alternative network interface names"),
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/networking-virt_updating_node_network_configuration_policy_file",
         "Update the NodeNetworkConfigurationPolicy manifest file"),
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/networking-virt_update_node_network_config_form",
         "Update the policy by using form"),
        ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/networking-virt_update_node_network_config_yaml",
         "Update the policy by using YAML"),
     ],
     "k8s-nmstate-updating-node-network-config",
     "https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/networking-virt_updating_node_network_configuration_policy_file"),
]


# bare-argument dispatch (the --kcs/--url flags are optional)
DISPATCH_TESTS = [
    ("7049796", "kcs"),
    ("https://access.redhat.com/solutions/7049796", "kcs"),
    ("kb/1234567", "kcs"),
    ("articles/9876543", "kcs"),
    ("https://docs.redhat.com/en/documentation/red_hat_openshift/4.22/administer-etcd", "url"),
    ("docs.redhat.com/en/documentation/red_hat_openshift/4.22/administer-etcd", "url"),
    ("https://access.redhat.com/documentation/en-us/openshift_container_platform/4.20/html/installing/index", "url"),
    ("https://example.com/some/page", "url"),
    ("foobar", None),
]


def main():
    fails = 0
    for url, want in CASES:
        got = st(url)
        ok = got == want
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'} {url[:100]}\n     got={got} want={want}")
    for topics, src, expected in SCORER_TESTS:
        ranked = mod.shortlist_by_score(topics, src)
        got = ranked[0][1] if ranked else None
        ok = got == expected
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'} scorer {src!r}\n     got {got}")
    for arg, want in DISPATCH_TESTS:
        got = ("kcs" if mod._is_kcs_arg(arg)
               else "url" if mod._looks_like_url(arg) else None)
        ok = got == want
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'} dispatch {arg!r}\n     got={got} want={want}")
    total = len(CASES) + len(SCORER_TESTS) + len(DISPATCH_TESTS)
    print(f"\n{total - fails}/{total} pass")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
