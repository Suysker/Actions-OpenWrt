#!/usr/bin/env python3
"""Exercise real package-info/manifest and CycloneDX correlation without firmware compilation."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import installed_sources as inventory


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = {
            "openwrt": {"url": "https://github.com/coolsnowwolf/lede.git", "commit": "a" * 40},
            "feeds": {"packages": {"url": "https://github.com/openwrt/packages.git", "commit": "b" * 40}},
            "source_overlays": {"official": {"url": "https://github.com/openwrt/openwrt.git",
                "commit": "c" * 40, "mappings": [{"kind": "tree", "source": "package/libs/gmp",
                "target": "package/libs/gmp"}]}},
            "profiles": {"board": {"kernel_version": "6.18.69", "kernel_source_sha256": "d" * 64}},
        }
        for relative in ("package/libs/gmp", "feeds/packages/net/curl", "package/utils/other"):
            path = self.root / relative
            path.mkdir(parents=True)
            (path / "Makefile").write_text("PKG_VERSION:=1\nPKG_SOURCE_URL:=https://example.invalid/\n")
        feed_link = self.root / "package/feeds/packages/curl"
        feed_link.parent.mkdir(parents=True)
        feed_link.symlink_to(self.root / "feeds/packages/net/curl", target_is_directory=True)
        (self.root / "tmp").mkdir()
        (self.root / "tmp/.packageinfo").write_text(
            "Source-Makefile: package/libs/gmp/Makefile\n"
            "Package: libgmp\nABI-Version: 10\nVersion: 1-r1\nSource: gmp-1.tar.gz\n"
            "Source-Makefile: package/feeds/packages/curl/Makefile\n"
            "Package: curl\nVersion: 1-1\nSource: curl-1.tar.gz\n"
            "Package: libcurl\nVersion: 1-1\nSource: curl-1.tar.gz\n"
        )
        self.manifest = (
            "kernel - 6.18.69-1-abc\n"
            "libgmp10 - 1-r1\n"
            "curl - 1-1\n"
            "libcurl - 1-1\n"
            "unresolved - 1-2\n"
        )
        self.sbom = self.root / "firmware.bom.cdx.json"
        self.sbom.write_text(json.dumps({"bomFormat": "CycloneDX", "components": [
            {"name": "kernel", "version": "6.18.69"},
            {"name": "libgmp", "version": "1"},
            {"name": "curl", "version": "1-1"},
            {"name": "libcurl", "version": "wrong"},
        ]}))

    def build(self):
        return inventory.build_inventory(self.root, self.manifest, [self.sbom], self.lock, "board")

    def verify(self, report):
        return inventory.verify_inventory(report, self.manifest, [self.sbom], self.lock, "board")

    def test_full_manifest_coverage_aliases_dedup_and_unknown(self):
        report = self.build()
        self.verify(report)
        self.assertEqual(set(report["packages"]), {"kernel", "libgmp10", "curl", "libcurl", "unresolved"})
        self.assertEqual(len(report["sources"]), 3)
        pkg = report["packages"]
        sources = report["sources"]
        self.assertEqual(pkg["curl"]["source"], pkg["libcurl"]["source"])
        self.assertEqual(sources[pkg["curl"]["source"]]["origin"]["kind"], "feed")
        self.assertEqual(sources[pkg["libgmp10"]["source"]]["origin"]["kind"], "overlay")
        self.assertEqual(pkg["libgmp10"]["metadata_name"], "libgmp")
        self.assertEqual(pkg["libgmp10"]["sbom"]["status"], "matched")
        self.assertEqual(pkg["libcurl"]["sbom"]["status"], "version-differs")
        self.assertEqual(pkg["unresolved"]["status"], "unresolved-recipe")
        self.assertEqual(pkg["unresolved"]["sbom"]["status"], "missing")

    def test_manifest_and_provenance_tampering(self):
        original = self.build()
        for edit in (
            lambda r: r["packages"].pop("curl"),
            lambda r: r["packages"]["curl"].update(version="9"),
            lambda r: r["packages"]["unresolved"].update(status="recipe-identified"),
            lambda r: r["sources"]["feeds/packages/net/curl/Makefile"]["origin"].update(commit="e" * 40),
            lambda r: r["packages"]["libcurl"]["sbom"].update(status="matched"),
        ):
            report = copy.deepcopy(original)
            edit(report)
            with self.assertRaises(ValueError):
                self.verify(report)
        with self.assertRaises(ValueError):
            inventory.manifest_packages(self.manifest + "curl - 1-1\n")

    def test_mixed_security_origin_and_direct_artifact(self):
        self.lock["source_overlays"]["official"]["mappings"][0].update(
            kind="recipe-source", recipe_contract={"local_sha256": "0"*64, "upstream_sha256": "1"*64}, patch_policy={},
        )
        self.lock["source_overlays"]["official"]["security_content_sha256"] = "2"*64
        release = {"policy":"direct-stable", "version":"1", "tag":"v1",
                   "latest_version":"1", "latest_tag":"v1", "tag_commit":"e"*40,
                   "url":"https://codeload.github.com/curl/curl/tar.gz/refs/tags/v1?", "sha256":"f"*64}
        self.lock["upstream_artifacts"] = {"curl": release, "not-installed": release}
        recipe = self.root / "feeds/packages/net/curl/Makefile"
        recipe.write_text(f"PKG_VERSION:=1\nPKG_SOURCE_URL:={release['url']}\nPKG_HASH:={release['sha256']}\n")
        patches = recipe.parent / "patches"
        patches.mkdir()
        (patches / "001-test.patch").write_text("test patch")
        artifact_report = {"components":{"curl": {"provider":"feeds/packages/net/curl/Makefile"}}}
        report = inventory.build_inventory(self.root, self.manifest, [self.sbom], self.lock, "board", artifact_report)
        inventory.verify_inventory(report, self.manifest, [self.sbom], self.lock, "board", artifact_report)
        source = report["sources"]["package/libs/gmp/Makefile"]["origin"]
        self.assertEqual(source["kind"], "mixed-recipe-source")
        self.assertEqual(source["base"]["commit"], "a"*40)
        self.assertEqual(source["overlay"]["security_content_sha256"], "2"*64)
        curl = report["sources"]["feeds/packages/net/curl/Makefile"]
        self.assertEqual(curl["canonical_artifacts"], {"curl": release})
        self.assertIn("patches/001-test.patch", curl["patches_sha256"])
        with self.assertRaises(ValueError):
            inventory.verify_inventory(report, self.manifest, [self.sbom], self.lock, "board", {})
        recipe.write_text(recipe.read_text().replace("f"*64, "a"*64))
        with self.assertRaises(ValueError):
            inventory.build_inventory(self.root, self.manifest, [self.sbom], self.lock, "board", artifact_report)

    def test_native_toolchain_wrapper_and_explicit_index_observation(self):
        wrapper = self.root / "package/libs/toolchain/Makefile"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text("PKG_NAME:=toolchain\n")
        (self.root / ".config").write_text("CONFIG_USE_MUSL=y\n")
        for name, text in (
            ("gcc", "PKG_VERSION:=$(GCC_VERSION)\n"),
            ("musl", "PKG_VERSION:=1.2.5\nPKG_SOURCE_URL:=https://musl.libc.org/releases/\n"),
        ):
            source = self.root / f"toolchain/{name}/common.mk"
            source.parent.mkdir(parents=True)
            source.write_text(text)
        path = self.root / "tmp/.packageinfo"
        path.write_text(path.read_text() + "Source-Makefile: package/libs/toolchain/Makefile\nPackage: libc\nVersion: 1.2.5-1\n")
        self.manifest += "libc - 1.2.5-1\n"
        report = self.build()
        self.verify(report)
        musl = report["sources"]["package/libs/toolchain/Makefile"]["toolchain_sources"]["musl"]
        self.assertEqual(musl["assignments"]["PKG_VERSION"], ["1.2.5"])
        current = copy.deepcopy(self.lock)
        current["upstream_artifacts"] = {"musl":{"policy":"observe-index-stable","version":"1.2.6", "latest_version":"1.2.6", "latest_tag":"musl-1.2.6.tar.gz"}}
        policy = {"musl":{"mode":"observe-index","repository":"https://musl.libc.org/releases.html"}}
        audit = inventory.freshness_audit(current, {}, {"board":report}, policy, "complete", day=0, query_limit=0, api_json=lambda _:None)
        row, = audit["explicit_upstream_sources"]
        self.assertEqual(row["status"], "installed-source-differs")
        self.assertEqual(row["installed"]["board"]["libc"]["source_version"], "1.2.5")

    def test_candidate_detection_observation_budget_and_error_distinctions(self):
        calls = []
        lock = copy.deepcopy(self.lock)
        lock["upstream_artifacts"] = {}
        report = self.build()
        for i in range(10):
            key = f"feeds/packages/net/sample{i}/Makefile"
            report["sources"][key] = {"source_hints":{"github_candidates":[f"Project{i}/Repo"]},
                                      "assignments":{"PKG_VERSION":["1.2.3"]}, "origin":{}}
        def api(url):
            calls.append(url)
            if "Project1/" in url:
                return []
            if "Project2/" in url:
                raise RuntimeError("remote unavailable")
            return [{"tag_name":"v1.3.0","draft":False,"prerelease":False,"published_at":"2026-01-01"}]
        audit = inventory.freshness_audit(lock, {}, {"board":report, "board2":report}, {}, "complete", day=0, query_limit=8, api_json=api)
        self.assertEqual(len(calls), 8)
        self.assertEqual(audit["candidate_repository_count"], 10)
        self.assertEqual(audit["unqueried_generic_repositories"], 2)
        self.assertEqual(audit["installed_package_profile_entries"], 10)
        self.assertEqual(audit["unresolved_or_ambiguous_package_entries"], 2)
        rows = {x["repository"]:x["observation"]["status"] for x in audit["candidate_repositories"]}
        self.assertEqual(rows["Project1/Repo"], "no-releases-published")
        self.assertEqual(rows["Project2/Repo"], "query-failed")
        self.assertEqual(rows["Project9/Repo"], "not-queried-budget")
        self.assertTrue(all(url.startswith("https://api.github.com/repos/") for url in calls))
        calls.clear()
        inventory.freshness_audit(lock, {}, {"board":report}, {}, "complete", day=1, query_limit=8, api_json=api)
        self.assertTrue(any("Project9/" in url for url in calls))

    def test_ambiguous_recipe_not_promoted_to_a_match(self):
        path = self.root / "tmp/.packageinfo"
        path.write_text(path.read_text() + "Source-Makefile: package/utils/other/Makefile\nPackage: curl\nVersion: 1-1\n")
        report = self.build()
        self.verify(report)
        self.assertEqual(report["packages"]["curl"]["status"], "ambiguous-recipe")


if __name__ == "__main__":
    unittest.main()
