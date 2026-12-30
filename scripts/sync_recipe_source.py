#!/usr/bin/env python3
"""Synchronize canonical source identity and audited patch sets, not packaging policy.

The enclosing source-overlay transport already pins and verifies the upstream Git
commit. This operation retains downstream integration (Init/UCI, package ABI,
feature choices), allowing only source/version/hash fields and official patches
to change. Any other recipe or unaudited patch drift fails for human review.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

SOURCE_FIELDS = frozenset({
    "PKG_VERSION", "PKG_UPSTREAM_VERSION", "PKG_RELEASE", "PKG_HASH",
    "PKG_MIRROR_HASH", "PKG_SOURCE_DATE", "PKG_SOURCE_VERSION",
})
ASSIGNMENT = re.compile(r"^(PKG_[A-Z0-9_]+)\s*:?=\s*(.*?)\s*$")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
PATCH_NAME = re.compile(r"[A-Za-z0-9_.+-]+\.patch\Z")


class RecipeError(ValueError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def recipe_parts(text: str) -> tuple[list[str], dict[str, tuple[int, str]], str]:
    lines = text.splitlines(keepends=True)
    mutable = {}
    contract = []
    for index, line in enumerate(lines):
        match = ASSIGNMENT.fullmatch(line.rstrip("\n\r"))
        if match and match[1] in SOURCE_FIELDS:
            name, value = match.groups()
            if name in mutable or value.endswith("\\") or not value:
                raise RecipeError(f"ambiguous or multiline source field {name}")
            mutable[name] = (index, value)
        elif not line.strip() or line.lstrip().startswith("#"):
            continue
        else:
            # Preserve indentation and text: Make recipe/tab semantics matter.
            contract.append(line.rstrip("\r\n"))
    return lines, mutable, sha256(("\n".join(contract) + "\n").encode())


def source_digest(fields: dict) -> str:
    return sha256(json.dumps({name: value for name, (_, value) in fields.items()}, sort_keys=True, separators=(",", ":")).encode())


def check_source_transition(local: dict, upstream: dict, contract: dict) -> None:
    actual, canonical = source_digest(local), source_digest(upstream)
    if actual not in {contract["local_source_sha256"], canonical}:
        raise RecipeError("downstream source identity changed; review before replacing potentially newer or fixed source")
    if "PKG_SOURCE_VERSION" in upstream:
        # An audited stable Git backport may deliberately have an older source
        # date while including fixes as recipe patches; dates are not ancestry.
        return
    field = "PKG_UPSTREAM_VERSION" if "PKG_UPSTREAM_VERSION" in upstream else "PKG_VERSION"
    before, after = local[field][1], upstream[field][1]
    numeric = r"[0-9]+(?:\.[0-9]+)+"
    if re.fullmatch(numeric, before) and re.fullmatch(numeric, after):
        before_version, after_version = tuple(map(int, before.split("."))), tuple(map(int, after.split(".")))
        if after_version < before_version or (after_version == before_version and int(upstream["PKG_RELEASE"][1]) < int(local["PKG_RELEASE"][1])):
            raise RecipeError("canonical archive version/release would downgrade downstream package")


def patch_files(directory: Path) -> dict[str, bytes]:
    if not directory.exists():
        return {}
    if not directory.is_dir() or directory.is_symlink():
        raise RecipeError(f"not a real patch directory: {directory}")
    result = {}
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink() or not entry.is_file() or not PATCH_NAME.fullmatch(entry.name):
            raise RecipeError(f"unexpected patch directory entry: {entry}")
        result[entry.name] = entry.read_bytes()
    return result


def valid_source_fields(local: dict, upstream: dict) -> None:
    if set(local) != set(upstream):
        raise RecipeError("source field set changed; inspect recipe compatibility")
    if "PKG_RELEASE" not in upstream or not ({"PKG_HASH", "PKG_MIRROR_HASH"} & upstream.keys()):
        raise RecipeError("canonical recipe lacks package release/source hash")
    if "PKG_SOURCE_VERSION" in upstream:
        if not {"PKG_SOURCE_DATE", "PKG_MIRROR_HASH"} <= upstream.keys():
            raise RecipeError("Git source lacks immutable date/mirror hash")
    elif not {"PKG_VERSION", "PKG_UPSTREAM_VERSION"} & upstream.keys():
        raise RecipeError("archive source lacks version")
    for name, (_, value) in upstream.items():
        if name in {"PKG_HASH", "PKG_MIRROR_HASH"}:
            valid = HEX64.fullmatch(value)
        elif name == "PKG_SOURCE_VERSION":
            valid = re.fullmatch(r"[0-9a-f]{40}", value)
        elif name == "PKG_SOURCE_DATE":
            valid = re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
        elif name == "PKG_RELEASE":
            valid = re.fullmatch(r"[0-9]+", value)
        elif name == "PKG_VERSION" and value.startswith("$("):
            # Never introduce executable make expressions from the canonical side.
            valid = value == local[name][1]
        else:
            valid = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+~-]*", value)
        if not valid:
            raise RecipeError(f"unsafe or unsupported source field {name}={value!r}")


def plan_overlay(source: Path, target: Path, policy: dict) -> tuple[str, dict[str, bytes], list[str]]:
    if not source.is_dir() or source.is_symlink() or not target.is_dir() or target.is_symlink():
        raise RecipeError("source and target must be real package directories")
    for directory in (source, target):
        if (directory / "Makefile").is_symlink():
            raise RecipeError("symbolic-link package Makefile is not supported")
    local_lines, local_fields, local_contract = recipe_parts((target / "Makefile").read_text())
    _, upstream_fields, upstream_contract = recipe_parts((source / "Makefile").read_text())
    contract = policy["recipe_contract"]
    if contract["local_sha256"] != local_contract or contract["upstream_sha256"] != upstream_contract:
        raise RecipeError("non-source recipe content drifted; inspect package ABI/dependencies/flags before upgrading")
    valid_source_fields(local_fields, upstream_fields)
    check_source_transition(local_fields, upstream_fields, contract)
    for name, (index, value) in local_fields.items():
        replacement = upstream_fields[name][1]
        if replacement != value:
            local_lines[index] = re.sub(r"(:?=\s*).*?(\r?\n)?$", lambda m: m[1] + replacement + (m[2] or ""), local_lines[index], count=1)
    official = patch_files(source / "patches")
    local = patch_files(target / "patches")
    changes = []
    result = dict(official)
    for name, content in local.items():
        if official.get(name) == content:
            continue
        decision = policy["patch_policy"].get(name)
        if not decision or decision["sha256"] != sha256(content):
            raise RecipeError(f"unaudited local patch or contents drifted: {name}")
        action = decision["action"]
        if action == "replace" and name in official:
            changes.append(f"replaced:{name}")
        elif action == "drop" and name not in official:
            changes.append(f"retired:{name}")
        elif action == "keep" and name not in official:
            result[name] = content
            changes.append(f"retained:{name}")
        else:
            raise RecipeError(f"patch policy no longer matches canonical patch set: {name}")
    changes.extend(f"upstream-added:{name}" for name in sorted(official.keys() - local.keys()))
    return "".join(local_lines), result, changes


def apply_overlay(source: Path, target: Path, policy: dict) -> None:
    makefile, patches, changes = plan_overlay(source, target, policy)
    # All validation happens above, before the first mutation. Worktree is private
    # to this build; any I/O failure terminates the existing overlay pipeline.
    if patches:
        (target / "patches").mkdir(exist_ok=True)
    if (target / "patches").is_dir():
        for entry in (target / "patches").iterdir():
            if entry.name not in patches:
                entry.unlink()
    for name, data in patches.items():
        (target / "patches" / name).write_bytes(data)
    (target / "Makefile").write_text(makefile)
    print(f"Source identity and canonical patches synchronized: {target.name} ({', '.join(changes)})")


def main() -> int:
    if len(sys.argv) != 4:
        raise RecipeError("Usage: sync_recipe_source.py <canonical-package> <target-package> <validated-policy-json>")
    apply_overlay(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RecipeError, OSError, ValueError) as error:
        print(f"::error::Source recipe overlay failed: {error}", file=sys.stderr)
        raise SystemExit(1)
