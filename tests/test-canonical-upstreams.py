#!/usr/bin/env python3
"""Canonical source resolver, compatibility boundaries and real applicator fixtures."""
from pathlib import Path
import copy
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import source_lock as s
from apply_source_lock_artifacts import apply_canonical_source, ApplyError


class CanonicalSources(unittest.TestCase):
    def setUp(self):
        self.policies = s.load_source_upstreams(ROOT)

    def test_direct_uses_official_stable_archive_and_hash(self):
        policy = self.policies["smartdns"]
        with patch.object(s, "github_release", return_value={"tag_name": "Release48.5"}), \
             patch.object(s, "resolve_tag_commit", return_value="a"*40), \
             patch.object(s, "download_sha256", return_value="b"*64) as download:
            entry = s.resolve_canonical_source(policy)
        s.validate_canonical_source("smartdns", entry, policy)
        download.assert_called_once_with("https://codeload.github.com/pymumu/smartdns/tar.gz/refs/tags/Release48.5?")
        self.assertEqual(entry["version"], "48.5")
        self.assertEqual(entry["policy"], "direct-stable")
        wrong = dict(entry, url="https://example.invalid/archive.tar.gz")
        with self.assertRaises(s.ResolutionError):
            s.validate_canonical_source("smartdns", wrong, policy)

    def test_major_line_observation_does_not_jump(self):
        policy = self.policies["openssl"]
        with patch.object(s, "github_release", return_value={"tag_name": "openssl-4.1.1"}), \
             patch.object(s, "api_json", return_value=[
                 {"tag_name": "openssl-3.5.11", "prerelease": True},
                 {"tag_name": "openssl-3.5.9"},
                 {"tag_name": "openssl-3.5.10"},
             ]), patch.object(s, "resolve_tag_commit", return_value="c"*40), \
             patch.object(s, "download_sha256", side_effect=AssertionError("observation downloads no archives")):
            entry = s.resolve_canonical_source(policy)
        self.assertEqual((entry["version"], entry["latest_version"]), ("3.5.10", "4.1.1"))
        s.validate_canonical_source("openssl", entry, policy)
        with patch.object(s, "github_release", return_value={"tag_name": "openssl-4.1.1"}), \
             patch.object(s, "api_json", return_value=[]):
            with self.assertRaises(s.ResolutionError):
                s.resolve_canonical_source(policy)

    def test_official_index_strict_stable_links(self):
        policy = self.policies["musl"]
        with patch.object(s, "download_text", return_value="""
          <a href='musl-1.2.5.tar.gz'>old</a>
          <a href='https://musl.libc.org/releases/musl-1.2.6.tar.gz'>new</a>
          <a href='musl-1.3.0-rc1.tar.gz'>rc</a>
          <a href='musl-2.0.0.tar.gz'>other supported decision</a>
          <a href='musl-1.9.9.tar.gz.asc'>signature</a>
        """):
            entry = s.resolve_canonical_source(policy)
        s.validate_canonical_source("musl", entry, policy)
        self.assertEqual((entry["version"],entry["latest_version"]), ("1.2.6", "2.0.0"))

    def test_recipe_preserves_integration_and_rejects_downgrade_or_drift(self):
        policy = self.policies["ddns-go"]
        entry = {"version": "7.0.4", "url": s.source_archive_url(policy, "v7.0.4"), "sha256": "d"*64}
        base = ("PKG_VERSION:=7.0.2\nPKG_SOURCE_URL:=https://codeload.github.com/jeessy2/ddns-go/tar.gz/v$(PKG_VERSION)?\n"
                "PKG_HASH:=" + "a"*64 + "\nPKG_RELEASE:=2\nGO_PKG:=github.com/jeessy2/ddns-go/v7\n")
        with tempfile.TemporaryDirectory() as d:
            recipe = Path(d) / "Makefile"
            recipe.write_text(base)
            apply_canonical_source(recipe, entry, policy)
            text = recipe.read_text()
            self.assertIn("PKG_VERSION:=7.0.4", text)
            self.assertIn("GO_PKG:=github.com/jeessy2/ddns-go/v7", text)
            self.assertIn("PKG_RELEASE:=2", text)
            for drift in (base.replace("7.0.2", "7.0.5"), base.replace("codeload.github.com", "example.invalid")):
                recipe.write_text(drift)
                with self.assertRaises(ApplyError):
                    apply_canonical_source(recipe, entry, policy)

    def test_security_fingerprint_ignores_unrelated_tree_change(self):
        mappings = [{"kind": "recipe-source", "source": "package/dns"}]
        blobs = {"package/dns/Makefile":"a"*40,"package/dns/patches/1.patch":"b"*40,"other":"c"*40}
        first = s.recipe_source_digest(mappings, blobs)
        self.assertEqual(first,s.recipe_source_digest(mappings, dict(blobs, other="d"*40)))
        blobs["package/dns/patches/1.patch"] = "e"*40
        self.assertNotEqual(first,s.recipe_source_digest(mappings, blobs))

    def test_observations_do_not_trigger_identical_build_inputs(self):
        old = {"upstream_artifacts": {"curl":{"policy":"observe-stable","version":"8.1.0"}}}
        new = copy.deepcopy(old)
        new["upstream_artifacts"]["curl"]["version"] = "9.1.0"
        self.assertEqual(s.update_impact(old,new)["classification"],"routine")


if __name__ == "__main__":
    unittest.main()
