#!/usr/bin/env python3
"""Exercise the narrow source sync independently of Git transport."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from sync_recipe_source import (RecipeError, apply_overlay, recipe_parts, sha256, source_digest)


class RecipeSourceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.local, self.official = root / "local", root / "official"
        for directory in (self.local, self.official):
            (directory / "patches").mkdir(parents=True)
        self.local_recipe = f"PKG_NAME:=dnsmasq\nPKG_UPSTREAM_VERSION:=2.93\nPKG_VERSION:=$(PKG_UPSTREAM_VERSION)\nPKG_RELEASE:=1\nPKG_HASH:={'a'*64}\nDEPENDS:=+libubus\n"
        self.official_recipe = self.local_recipe.replace("PKG_RELEASE:=1", "PKG_RELEASE:=6").replace("+libubus", "+libubus +nftables")
        (self.local / "Makefile").write_text(self.local_recipe)
        (self.official / "Makefile").write_text(self.official_recipe)
        (self.local / "patches/100.patch").write_bytes(b"old")
        (self.local / "patches/210.patch").write_bytes(b"nft-only")
        (self.official / "patches/001.patch").write_bytes(b"security fix")
        (self.official / "patches/100.patch").write_bytes(b"rebased")
        self.policy = {"recipe_contract": {"local_sha256": recipe_parts(self.local_recipe)[2], "upstream_sha256": recipe_parts(self.official_recipe)[2], "local_source_sha256": source_digest(recipe_parts(self.local_recipe)[1])}, "patch_policy": {"100.patch": {"action": "replace", "sha256": sha256(b"old")}, "210.patch": {"action": "drop", "sha256": sha256(b"nft-only")}}}

    def test_preserves_integration_adopts_source_and_is_idempotent(self):
        for _ in range(2):
            apply_overlay(self.official, self.local, self.policy)
        recipe = (self.local / "Makefile").read_text()
        self.assertIn("PKG_RELEASE:=6\n", recipe)
        self.assertIn("DEPENDS:=+libubus\n", recipe)
        self.assertNotIn("nftables", recipe)
        self.assertEqual(sorted(p.name for p in (self.local / "patches").iterdir()), ["001.patch", "100.patch"])
        self.assertEqual((self.local / "patches/100.patch").read_bytes(), b"rebased")

    def test_new_source_version_works_but_non_source_drift_does_not(self):
        (self.official / "Makefile").write_text(self.official_recipe.replace("2.93", "2.94").replace("a"*64, "b"*64))
        apply_overlay(self.official, self.local, self.policy)
        self.assertIn("PKG_UPSTREAM_VERSION:=2.94\n", (self.local / "Makefile").read_text())
        (self.official / "Makefile").write_text(self.official_recipe + "DEPENDS+=+new\n")
        with self.assertRaisesRegex(RecipeError, "non-source recipe"):
            apply_overlay(self.official, self.local, self.policy)

    def test_unknown_local_patch_fails_before_mutation(self):
        (self.local / "patches/300.patch").write_bytes(b"unknown")
        with self.assertRaisesRegex(RecipeError, "unaudited"):
            apply_overlay(self.official, self.local, self.policy)
        self.assertEqual((self.local / "Makefile").read_text(), self.local_recipe)
        self.assertFalse((self.local / "patches/001.patch").exists())

    def test_shared_patch_drift_requires_new_review(self):
        (self.local / "patches/100.patch").write_bytes(b"unreviewed change")
        with self.assertRaisesRegex(RecipeError, "unaudited"):
            apply_overlay(self.official, self.local, self.policy)

    def test_dropped_patch_reappearing_upstream_requires_review(self):
        (self.official / "patches/210.patch").write_bytes(b"new upstream feature")
        with self.assertRaisesRegex(RecipeError, "patch policy"):
            apply_overlay(self.official, self.local, self.policy)

    def test_equivalent_patch_uses_canonical_copy(self):
        (self.local / "patches/100.patch").write_bytes(b"rebased")
        apply_overlay(self.official, self.local, copy.deepcopy(self.policy))
        self.assertEqual((self.local / "patches/100.patch").read_bytes(), b"rebased")

    def test_newer_local_source_cannot_be_overwritten(self):
        (self.local / "Makefile").write_text(self.local_recipe.replace("2.93", "2.95"))
        with self.assertRaisesRegex(RecipeError, "identity changed"):
            apply_overlay(self.official, self.local, self.policy)

    def test_canonical_archive_downgrade_rejected(self):
        (self.official / "Makefile").write_text(self.official_recipe.replace("2.93", "2.92"))
        with self.assertRaisesRegex(RecipeError, "downgrade"):
            apply_overlay(self.official, self.local, self.policy)

    def test_invalid_hash_is_rejected(self):
        (self.official / "Makefile").write_text(self.official_recipe.replace("a"*64, "skip"))
        with self.assertRaisesRegex(RecipeError, "unsafe"):
            apply_overlay(self.official, self.local, self.policy)


if __name__ == "__main__":
    unittest.main()
