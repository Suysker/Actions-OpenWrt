"""Inventory the *actual* firmware packages from native package-info and SBOM.

This is provenance, not another source resolver. Recipe origins refer to the
same immutable source-lock (including overlay/feed selection); uncertainty is
explicit rather than inventing a source version from a binary package suffix.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any

HEX = re.compile(r"sha256:[a-f0-9]{64}")
NAME = re.compile(r"[A-Za-z0-9_.+@-]+")
FIELDS = ("PKG_NAME", "PKG_VERSION", "PKG_RELEASE", "PKG_SOURCE",
          "PKG_SOURCE_URL", "PKG_SOURCE_PROTO", "PKG_SOURCE_DATE",
          "PKG_SOURCE_VERSION", "PKG_HASH", "PKG_MIRROR_HASH")
ASSIGN = re.compile(r"^(" + "|".join(FIELDS) + r")\s*(?::=|\?=|\+=|=)\s*(.*?)\s*$")
GITHUB_SOURCE = re.compile(r"https://(?:github\.com|codeload\.github\.com)/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?=/|[?\s]|$)")


def sha(file: Path) -> str:
    return "sha256:" + hashlib.sha256(file.read_bytes()).hexdigest()


def manifest_packages(text: str) -> dict[str, str]:
    result = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) == 3 and fields[1] == "-":
            name, _, version = fields
        elif len(fields) == 2:
            name, version = fields
        else:
            raise ValueError(f"malformed firmware manifest entry: {line}")
        if not NAME.fullmatch(name) or name in result or not version:
            raise ValueError(f"duplicate or invalid manifest package: {name}")
        result[name] = version
    if not result:
        raise ValueError("firmware manifest is empty")
    return result


def package_info(text: str) -> list[dict[str, str]]:
    source = None
    package = None
    source_fields: dict[str, str] = {}
    result = []
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.strip()
        if key == "Source-Makefile":
            source, package = value, None
            source_fields = {}
        elif key in {"Build-Depends", "Build-Depends/host", "Build-Types"} and source:
            source_fields[key] = value
        elif key == "Package" and source:
            package = {"recipe": source, "name": value, **source_fields}
            result.append(package)
        elif package is not None and key in {
            "Version", "Source", "Build-Variant", "ABI-Version", "ABIVersion", "Depends",
            "Build-Depends", "Build-Depends/host",
        }:
            package[key] = value
    return result


def recipe_path(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or path.name != "Makefile":
        raise ValueError(f"unsafe source Makefile: {relative!r}")
    candidates = [root / path, root / "package" / path]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root) or resolved.relative_to(root).parts[0] not in {"package", "feeds"}:
            raise ValueError(f"source Makefile outside locked source trees: {relative!r}")
        return resolved
    raise FileNotFoundError(relative)


def recipe_origin(relative: str, lock: dict[str, Any]) -> dict[str, Any]:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or path.name != "Makefile" or path.parts[0] not in {"package", "feeds"}:
        raise ValueError(f"invalid installed source recipe path: {relative!r}")
    for overlay_id, entry in lock.get("source_overlays", {}).items():
        for mapping in entry["mappings"]:
            target = PurePosixPath(mapping["target"])
            if mapping["kind"] == "recipe-source" and path.is_relative_to(target):
                base = lock["openwrt"]
                return {
                    "kind": "mixed-recipe-source",
                    "base": {"url": base["url"], "commit": base["commit"], "path": relative},
                    "overlay": {"id": overlay_id, "url": entry["url"], "commit": entry["commit"],
                                "path": (PurePosixPath(mapping["source"]) / path.relative_to(target)).as_posix(),
                                "security_content_sha256": entry["security_content_sha256"]},
                    "recipe_contract": mapping["recipe_contract"], "patch_policy": mapping["patch_policy"],
                }
            if (mapping["kind"] == "file" and path == target) or (
                mapping["kind"] == "tree" and path.is_relative_to(target)
            ):
                return {"kind": "overlay", "id": overlay_id,
                        "url": entry["url"], "commit": entry["commit"],
                        "path": (PurePosixPath(mapping["source"]) / path.relative_to(target)).as_posix()}
    if path.parts[0] == "feeds":
        feed_id = path.parts[1]
        entry = lock["feeds"][feed_id]
        return {"kind": "feed", "id": feed_id, "url": entry["url"],
                "commit": entry["commit"], "path": PurePosixPath(*path.parts[2:]).as_posix()}
    entry = lock["openwrt"]
    return {"kind": "openwrt", "id": "openwrt", "url": entry["url"],
            "commit": entry["commit"], "path": relative}


def recipe_fields(recipe: Path) -> dict[str, list[str]]:
    # Do not pretend arbitrary Make expressions have been evaluated. These are
    # raw assignments; Source/Version in native package-info are expanded.
    fields: dict[str, list[str]] = {}
    for line in recipe.read_text(errors="replace").replace("\\\n", " ").splitlines():
        match = ASSIGN.fullmatch(line)
        if match:
            fields.setdefault(match[1], []).append(match[2])
    return fields


def recipe_patches(recipe: Path) -> dict[str, str]:
    """Digest actual local package patch files after overlays/applicator."""
    result = {}
    for directory in sorted(recipe.parent.glob("patches*")):
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                if not path.resolve().is_relative_to(recipe.parent):
                    raise ValueError(f"package patch outside recipe tree: {path}")
                result[path.relative_to(recipe.parent).as_posix()] = sha(path)
    return result


def toolchain_sources(root: Path, lock: dict[str, Any]) -> dict[str, Any]:
    """The native toolchain package emits runtime libraries, not their source."""
    result = {}
    config = (root / ".config").read_text()
    known = {"gcc": "toolchain/gcc/common.mk"}
    if re.search(r"^CONFIG_USE_MUSL=y$", config, re.M):
        known["musl"] = "toolchain/musl/common.mk"
    for component, relative in known.items():
        path = root / relative
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise ValueError(f"selected native toolchain source recipe missing: {relative}")
        assignments = recipe_fields(path)
        base = lock["openwrt"]
        result[component] = {"kind": "toolchain-recipe", "path": relative, "makefile_sha256": sha(path),
                             "origin": {"url": base["url"], "commit": base["commit"]},
                             "assignments": assignments,
                             "source_hints": source_hints(assignments)}
    return result


def direct_artifact_proofs(packages: dict[str, Any], sources: dict[str, Any],
                           lock: dict[str, Any], artifact_report: dict[str, Any]) -> dict[str, str]:
    """Return direct component -> actual recipe; reject drift or missing proof."""
    matched = {}
    for name, entry in lock.get("upstream_artifacts", {}).items():
        if entry.get("policy") != "direct-stable" or name not in packages:
            continue
        row = packages[name]
        key = row.get("source")
        provider = artifact_report.get("components", {}).get(name, {}).get("provider")
        if key is None or row.get("status") != "recipe-identified" or key != provider:
            raise ValueError(f"{name}: installed canonical artifact missing selected recipe evidence")
        assignments = sources[key]["assignments"]
        if assignments.get("PKG_VERSION") != [entry["version"]] or (
            assignments.get("PKG_SOURCE_URL") != [entry["url"]]
            or assignments.get("PKG_HASH") != [entry["sha256"].removeprefix("sha256:")]
        ):
            raise ValueError(f"{name}: installed recipe does not equal locked upstream source version/URL/hash")
        version = row["version"]
        if version != entry["version"] and not version.startswith(entry["version"] + "-"):
            raise ValueError(f"{name}: installed package version differs from locked canonical source")
        matched[name] = key
    return matched


def source_hints(assignments: dict[str, list[str]]) -> dict[str, Any]:
    # These locations come from selected recipes, not a globally trusted
    # registry. A monitor may compare approved official sources; never fetch
    # arbitrary Make variables/URLs or claim a guessed tag is verified.
    urls = assignments.get("PKG_SOURCE_URL", [])
    repositories = sorted({
        match.group(1).removesuffix(".git")
        for url in urls for match in GITHUB_SOURCE.finditer(url)
    })
    return {"source_url_assignments": urls, "github_candidates": repositories}


def sbom_components(paths: list[Path]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for path in paths:
        sbom = json.loads(path.read_text())
        if sbom.get("bomFormat") != "CycloneDX":
            raise ValueError(f"invalid CycloneDX document {path.name}")
        for item in sbom.get("components", []):
            if isinstance(item.get("name"), str):
                result.setdefault(item["name"], set()).add(str(item.get("version", "")))
    return result


def sbom_version(name: str, version: str) -> str:
    # Match OpenWrt's cyclonedx_version(), which intentionally normalizes
    # kernel version and APK package revisions; keep the raw manifest as truth.
    if name.startswith("kmod-") and re.match(r"^\d+\.\d+(?:\.\d+(?:[-_]rc\d+)?|[-_]rc\d+)[.+]", version):
        return version
    version = re.sub(r"-r\d+$", "", version)
    if name == "kernel" or name.startswith("kmod-"):
        match = re.match(r"^(\d+\.\d+\.\d+)", version)
        if match:
            return match[1]
    return version


def build_inventory(root: Path, manifest: str, sboms: list[Path], lock: dict[str, Any],
                    profile: str, artifact_report: dict[str, Any] | None = None) -> dict[str, Any]:
    root = root.resolve()
    records = package_info((root / "tmp/.packageinfo").read_text(errors="replace"))
    by_name = {}
    for row in records:
        name = row["name"]
        by_name.setdefault(name, []).append(row)
        # Native ABI aliases, when advertised by OpenWrt metadata.
        abi = row.get("ABI-Version", row.get("ABIVersion"))
        if abi and not name.startswith("kmod-"):
            by_name.setdefault(name + ("-" if name[-1:].isdigit() else "") + abi, []).append(row)
    components = sbom_components(sboms)
    packages = {}
    sources = {}
    for name, version in sorted(manifest_packages(manifest).items()):
        result: dict[str, Any] = {"version": version}
        candidates = by_name.get(name, [])
        exact = [c for c in candidates if c.get("Version") == version]
        candidates = exact or candidates
        choices = {}
        for row in candidates:
            try:
                recipe = recipe_path(root, row["recipe"])
            except FileNotFoundError:
                continue
            choices.setdefault(recipe, []).append(row)
        if name == "kernel":
            key = "@kernel"
            info = lock["profiles"][profile]
            if not (version == info["kernel_version"] or version.startswith(info["kernel_version"] + "-")):
                raise ValueError("manifest kernel version differs from source lock")
            sources[key] = {"kind": "kernel", "version": info["kernel_version"],
                            "source_sha256": info["kernel_source_sha256"]}
            result.update(source=key, status="locked-kernel")
        elif len(choices) == 1:
            recipe, rows = next(iter(choices.items()))
            key = recipe.relative_to(root).as_posix()
            row = rows[0]
            result.update(source=key, metadata_name=row["name"],
                          metadata_version=row.get("Version"), source_archive=row.get("Source"),
                          build_variant=row.get("Build-Variant"),
                          package_depends=row.get("Depends"), status="recipe-identified")
            if key not in sources:
                assignments = recipe_fields(recipe)
                sources[key] = {"kind": "recipe", "origin": recipe_origin(key, lock),
                                "makefile_sha256": sha(recipe), "patches_sha256": recipe_patches(recipe),
                                "assignments": assignments, "source_hints": source_hints(assignments),
                                "native_build_depends": {}}
                if key == "package/kernel/linux/Makefile":
                    info = lock["profiles"][profile]
                    sources[key]["kernel_source"] = {k: info[k] for k in ("kernel_version", "kernel_source_sha256")}
                elif key == "package/libs/toolchain/Makefile":
                    sources[key]["toolchain_sources"] = toolchain_sources(root, lock)
            for field in ("Build-Depends", "Build-Depends/host", "Build-Types"):
                if row.get(field):
                    previous_values = sources[key]["native_build_depends"].get(field, [])
                    sources[key]["native_build_depends"][field] = sorted(set(previous_values) | set(row[field].split()))
        else:
            result.update(source=None, status="unresolved-recipe" if not choices else "ambiguous-recipe")
        sbom_name = result.get("metadata_name", name)
        observed = components.get(sbom_name, set())
        expected = sbom_version(name, version)
        result["sbom"] = {
            "name": sbom_name,
            "versions": sorted(observed),
            "status": "matched" if expected in observed or version in observed else (
                "version-differs" if observed else "missing"),
        }
        packages[name] = result
    direct = direct_artifact_proofs(packages, sources, lock, artifact_report or {})
    for name, key in direct.items():
        sources[key].setdefault("canonical_artifacts", {})[name] = lock["upstream_artifacts"][name]
    return {"schema": 1, "packages": packages, "sources": sources}


def verify_inventory(inventory: dict[str, Any], manifest: str, sboms: list[Path],
                     lock: dict[str, Any], profile: str, artifact_report: dict[str, Any] | None = None) -> None:
    if not isinstance(inventory, dict) or inventory.get("schema") != 1:
        raise ValueError("installed source inventory missing or unsupported")
    packages, sources = inventory.get("packages"), inventory.get("sources")
    expected = manifest_packages(manifest)
    if not isinstance(packages, dict) or set(packages) != set(expected):
        raise ValueError("installed source inventory differs from actual firmware manifest")
    if not isinstance(sources, dict):
        raise ValueError("invalid installed source records")
    components = sbom_components(sboms)
    used = set()
    for name, version in expected.items():
        row = packages[name]
        if row.get("version") != version:
            raise ValueError(f"installed source inventory version mismatch: {name}")
        key = row.get("source")
        status = row.get("status")
        if key is not None:
            if key not in sources:
                raise ValueError(f"installed source missing: {name}")
            used.add(key)
            record = sources[key]
            if key == "@kernel":
                info = lock["profiles"][profile]
                if name != "kernel" or status != "locked-kernel" or not (version == info["kernel_version"] or version.startswith(info["kernel_version"] + "-")) or record != {
                    "kind": "kernel", "version": info["kernel_version"],
                    "source_sha256": info["kernel_source_sha256"],
                }:
                    raise ValueError("invalid locked kernel source provenance")
            elif status != "recipe-identified" or record.get("kind") != "recipe" or (
                record.get("origin") != recipe_origin(key, lock)
                or not HEX.fullmatch(record.get("makefile_sha256", ""))
                or not isinstance(record.get("patches_sha256"), dict)
                or any(not HEX.fullmatch(value) for value in record["patches_sha256"].values())
                or record.get("source_hints") != source_hints(record.get("assignments", {}))
            ):
                raise ValueError(f"invalid recipe origin or digest: {name}")
            if key == "package/kernel/linux/Makefile":
                info = lock["profiles"][profile]
                expected_kernel = {k: info[k] for k in ("kernel_version", "kernel_source_sha256")}
                if record.get("kernel_source") != expected_kernel:
                    raise ValueError(f"kernel source recipe differs from lock: {name}")
            if key == "package/libs/toolchain/Makefile":
                native = record.get("toolchain_sources")
                if not isinstance(native, dict) or "gcc" not in native:
                    raise ValueError("native runtime toolchain source evidence missing")
                for component, data in native.items():
                    base = lock["openwrt"]
                    if component not in {"gcc", "musl"} or data.get("path") != f"toolchain/{component}/common.mk" or (
                        data.get("origin") != {"url": base["url"], "commit": base["commit"]}
                        or not HEX.fullmatch(data.get("makefile_sha256", ""))
                        or data.get("source_hints") != source_hints(data.get("assignments", {}))
                    ):
                        raise ValueError(f"invalid native runtime source: {component}")
        elif status not in {"unresolved-recipe", "ambiguous-recipe"}:
            raise ValueError(f"unresolved source falsely marked verified: {name}")
        sbom_name = row.get("metadata_name", name)
        observed = components.get(sbom_name, set())
        state = "matched" if sbom_version(name, version) in observed or version in observed else (
            "version-differs" if observed else "missing")
        if row.get("sbom") != {"name": sbom_name, "versions": sorted(observed), "status": state}:
            raise ValueError(f"invalid SBOM correlation for installed package: {name}")
    if used != set(sources):
        raise ValueError("unreferenced source records in installed firmware provenance")
    direct = direct_artifact_proofs(packages, sources, lock, artifact_report or {})
    expected_artifacts = {}
    for name, key in direct.items():
        expected_artifacts.setdefault(key, {})[name] = lock["upstream_artifacts"][name]
    for key, entry in sources.items():
        if entry.get("canonical_artifacts", {}) != expected_artifacts.get(key, {}):
            raise ValueError(f"invalid selected canonical artifact evidence: {key}")


def load_released_inventories(directory: Path) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Verify the published *metadata* subset without retrieving firmware bytes."""
    import tempfile
    import release_assets
    import source_lock

    lock_path = directory / "source-lock.json"
    old = source_lock.read_lock(lock_path)
    index_path = directory / "release-index.json"
    sums = release_assets.read_top_sums(directory)
    for path in (index_path, lock_path):
        if release_assets.sha256(path) != sums.get(path.name):
            raise ValueError(f"published metadata checksum mismatch: {path.name}")
    index = json.loads(index_path.read_text())
    profiles = index.get("profiles")
    if not isinstance(profiles, dict) or set(profiles) != set(old["profiles"]):
        raise ValueError("published metadata profile identities differ from source-lock")
    if index.get("source_lock_sha256") != sums["source-lock.json"]:
        raise ValueError("published release index source-lock checksum mismatch")
    if index.get("schema") == 2 and all("full_bundle" in entry and "metadata_bundle" not in entry for entry in profiles.values()):
        # Historic full archives include image bytes; never retrieve them just
        # for the audit. Missing prior inventory is evidence unavailable.
        return old, {}, "legacy-no-metadata"
    if index.get("schema") != 3 or any("metadata_bundle" not in entry for entry in profiles.values()):
        raise ValueError("unsupported or incomplete metadata-only release index")
    inventories = {}
    with tempfile.TemporaryDirectory() as scratch:
        for profile, entry in sorted(profiles.items()):
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", profile):
                raise ValueError("invalid published profile")
            bundle = release_assets.checked_asset(directory, entry["metadata_bundle"], f"{profile} metadata", sums)
            if not bundle.name.endswith("-metadata.tar.gz") or release_assets.sha256(bundle) != sums[bundle.name]:
                raise ValueError(f"published profile metadata checksum/name mismatch: {bundle.name}")
            reconstructed = Path(scratch) / profile
            reconstructed.mkdir()
            release_assets.extract_metadata_bundle(bundle, reconstructed)
            if source_lock.lock_digest(source_lock.read_lock(reconstructed / "source-lock.json")) != source_lock.lock_digest(old):
                raise ValueError("embedded source lock differs from published source lock")
            provenance = json.loads((reconstructed / "build-provenance.json").read_text())
            if provenance.get("profile") != profile or provenance.get("source_lock_digest") != source_lock.lock_digest(old):
                raise ValueError("published build provenance identity mismatch")
            inputs = provenance["build_inputs"]
            report = inputs.get("installed_sources")
            if report is None:
                continue
            manifest_path, = reconstructed.glob("*.manifest")
            sbom_paths = sorted(set(reconstructed.glob("*.bom.cdx.json")) | set(reconstructed.glob("*sbom*.json")))
            verify_inventory(report, manifest_path.read_text(), sbom_paths, old, profile, inputs.get("artifact_overrides", {}))
            inventories[profile] = report
    status = "complete" if set(inventories) == set(profiles) else "partial-no-inventory"
    return old, inventories, status


def explicit_release_audit(current: dict[str, Any], previous: dict[str, Any],
                           inventories: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for name, contract in sorted(policy.items()):
        entry = current["upstream_artifacts"][name]
        observed = {}
        versions = set()
        for profile, inv in inventories.items():
            packages = inv["packages"]
            matching = {}
            for package_name, row in packages.items():
                key = row.get("source")
                source = inv["sources"].get(key, {})
                names = source.get("assignments", {}).get("PKG_NAME", [])
                by_recipe = key is not None and key != "@kernel" and (
                    PurePosixPath(key).parent.name.casefold() == name.casefold()
                    or name.casefold() in {value.casefold() for value in names}
                )
                if package_name == name or by_recipe or (name == "musl" and package_name == "libc"):
                    source = source.get("toolchain_sources", {}).get(name, source)
                    fields = source.get("assignments", {}).get("PKG_VERSION", [])
                    # Only literal upstream source versions are comparable.
                    value = fields[0] if len(fields) == 1 and re.fullmatch(r"\d+(?:\.\d+){1,2}", fields[0]) else None
                    versions.add(value)
                    matching[package_name] = {"manifest_version": row["version"],
                                              "source_version": value, "source_status": row["status"]}
            if matching:
                observed[profile] = matching
        if not versions or None in versions:
            state = "unverified-installed-version"
        elif versions == {entry["version"]}:
            state = "matches-selected-source"
        else:
            state = "installed-source-differs"
        rows.append({
            "name": name, "repository": contract["repository"], "mode": contract["mode"],
            "selected_version": entry["version"], "latest_version": entry["latest_version"],
            "latest_tag": entry["latest_tag"], "previous_locked_version": previous.get("upstream_artifacts", {}).get(name, {}).get("version"),
            "installed": observed, "status": state,
            "newer_line_deferred": entry["version"] != entry["latest_version"],
        })
    return rows


def candidate_release_observation(repo: str, api_json) -> dict[str, Any]:
    # Fixed GitHub API host, constrained path; no requests to arbitrary recipe
    # URLs. Listing distinguishes no releases from an unavailable repository.
    parts = repo.split("/")
    if len(parts) != 2 or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", item) or item in {".", ".."} for item in parts):
        return {"status": "invalid-candidate"}
    try:
        response = api_json(f"https://api.github.com/repos/{repo}/releases?per_page=10")
        if not isinstance(response, list):
            return {"status": "query-failed"}
        if not response:
            return {"status": "no-releases-published"}
        releases = [entry for entry in response if isinstance(entry, dict)
                    and not entry.get("draft") and not entry.get("prerelease")
                    and isinstance(entry.get("tag_name"), str)]
        if not releases:
            return {"status": "no-stable-in-observed-window"}
        latest = max(releases, key=lambda entry: str(entry.get("published_at", "")))
        return {"status": "recent-stable-observed", "tag": latest["tag_name"],
                "published_at": latest.get("published_at"), "url": latest.get("html_url")}
    except (RuntimeError, ValueError, OSError):
        # Network/API failures are not evidence of no release or of freshness.
        return {"status": "query-failed"}


def freshness_audit(current: dict[str, Any], previous: dict[str, Any],
                    inventories: dict[str, Any], policy: dict[str, Any],
                    status: str, *, day: int, query_limit: int, api_json) -> dict[str, Any]:
    """Bounded observations; generic candidates never become build inputs."""
    if not 0 <= query_limit <= 8:
        raise ValueError("release observation query limit must be 0..8")
    declared = {value["repository"].casefold() for value in policy.values()
                if value["mode"] != "observe-index"}
    # Existing artifact resolvers already handle these release sources; no
    # duplicate observation requests. Candidate discovery is still reported.
    for name, entry in current.get("upstream_artifacts", {}).items():
        src = entry.get("source", entry)
        url = src.get("url", "")
        declared.update(match.group(1).removesuffix(".git").casefold()
                        for match in GITHUB_SOURCE.finditer(url))
    sources_by_identity = {}
    unresolved, missing_sbom, differing_sbom, packages = 0, 0, 0, 0
    for profile, inv in inventories.items():
        packages += len(inv["packages"])
        for package in inv["packages"].values():
            if package["status"] in {"unresolved-recipe", "ambiguous-recipe"}:
                unresolved += 1
            missing_sbom += package["sbom"]["status"] == "missing"
            differing_sbom += package["sbom"]["status"] == "version-differs"
        for key, record in inv["sources"].items():
            # Same recipe on two targets must not cause repeated upstream work.
            identity = (key, json.dumps(record.get("origin", {}), sort_keys=True))
            sources_by_identity.setdefault(identity, {"record": record, "profiles": []})["profiles"].append(profile)
    candidates = {}
    no_candidates = []
    for (key, _), data in sorted(sources_by_identity.items()):
        record = data["record"]
        repos = record.get("source_hints", {}).get("github_candidates", [])
        if not repos:
            no_candidates.append({"recipe": key, "profiles": data["profiles"],
                                  "reason": "non-github-or-no-literal-source"})
        for repo in repos:
            item = candidates.setdefault(repo.casefold(), {"repository": repo, "recipes": set(), "versions": set()})
            item["recipes"].add(key)
            item["versions"].update(record.get("assignments", {}).get("PKG_VERSION", []))
    review = sorted(key for key in candidates if key not in declared)
    count = min(query_limit, len(review))
    # Rotate deterministically each calendar day; no additional persistent state.
    selected = set()
    if count:
        offset = (day * count) % len(review)
        selected = {review[(offset + i) % len(review)] for i in range(count)}
    from concurrent.futures import ThreadPoolExecutor
    observations = {}
    # At most eight calls, four in flight, using the existing request/timeout
    # policy. A failed observation has no effect on published version state.
    with ThreadPoolExecutor(max_workers=4) as executor:
        pending = {key: executor.submit(candidate_release_observation, candidates[key]["repository"], api_json)
                   for key in selected}
        observations = {key: future.result() for key, future in pending.items()}
    rows = []
    for key, item in sorted(candidates.items()):
        observation = {"status": "existing-explicit-resolver"} if key in declared else observations.get(key, {"status":"not-queried-budget"})
        observed_tag = observation.get("tag")
        versions = sorted(item["versions"])
        if (isinstance(observed_tag, str) and len(versions) == 1 and
            re.fullmatch(r"v?\d+(?:\.\d+){1,2}", observed_tag)
            and re.fullmatch(r"\d+(?:\.\d+){1,2}", versions[0])):
            installed = tuple(map(int, versions[0].split(".")))
            candidate = tuple(map(int, observed_tag.removeprefix("v").split(".")))
            observation["numeric_version_comparison"] = (
                "candidate-newer" if candidate > installed else
                "candidate-older" if candidate < installed else "candidate-equal"
            )
        # An inferred source URL may refer to just one of several downloads.
        # It is never a trusted recipe/source update policy.
        rows.append({"repository": item["repository"],
                     "recipes": sorted(item["recipes"]), "recipe_version_assignments": sorted(item["versions"]),
                     "confidence": "explicit-policy" if key in declared else "recipe-candidate-only",
                     "observation": observation})
    return {
        "inventory_status": status, "profiles": sorted(inventories),
        "installed_package_profile_entries": packages,
        "unresolved_or_ambiguous_package_entries": unresolved,
        "sbom_missing_entries": missing_sbom, "sbom_version_differences": differing_sbom,
        "distinct_recipe_source_records": len(sources_by_identity),
        "explicit_upstream_sources": explicit_release_audit(current, previous, inventories, policy),
        "candidate_repository_count": len(candidates),
        "generic_candidate_queries": count,
        "generic_candidate_repositories": len(review),
        "unqueried_generic_repositories": len(review) - count,
        "candidate_repositories": rows,
        "sources_without_github_candidate_count": len(no_candidates),
        "sources_without_github_candidate": no_candidates,
        "freshness_claim": "explicit source comparison only; generic and unsupported sources remain unverified",
    }


def main(argv: list[str]) -> int:
    import datetime as dt
    import source_lock
    if not 4 <= len(argv) <= 5 or argv[1] != "audit-release":
        raise ValueError("Usage: installed_sources.py audit-release <current-lock> <released-metadata-directory> [query-limit]")
    current = source_lock.load_lock(Path(argv[2]))
    previous, inventories, status = load_released_inventories(Path(argv[3]))
    policy = source_lock.load_source_upstreams(Path(__file__).resolve().parent.parent)
    report = freshness_audit(current, previous, inventories, policy, status,
                             day=dt.datetime.now(dt.timezone.utc).date().toordinal(),
                             query_limit=int(argv[4]) if len(argv) == 5 else 8,
                             api_json=source_lock.api_json)
    print(json.dumps(report, sort_keys=True, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    try:
        raise SystemExit(main(sys.argv))
    except (ValueError, RuntimeError, KeyError, OSError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        raise SystemExit(1)
