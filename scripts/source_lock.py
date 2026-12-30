#!/usr/bin/env python3
"""Resolve and validate every mutable OpenWrt build input exactly once."""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import html.parser
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterable

from bbr3_module_version import BBRModuleVersionError, validate_policy_compatibility
from kernel_patch import KernelPatchError, inspect_patch
from bbr3_patch import adapt_bbr_patch
from kernel_selection import (
    KernelSelectionError,
    CHANNEL_VARIABLES,
    channel_candidates,
    exact_version_and_hash,
)

from profile_model import ProfileModelError, ProfileRepository


SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
FEED_RE = re.compile(r"^(src-git(?:-full)?)\s+([A-Za-z0-9_.-]+)\s+(\S+)$")
ACTION_USE_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*([^@\s]+)@([^\s#]+)")
SOURCE_LOCK_SCHEMA = 5
IN_TREE_BBR = "in-tree"


class ResolutionError(RuntimeError):
    pass


def run(*args: str, cwd: pathlib.Path | None = None) -> str:
    result = subprocess.run(
        args,
        cwd=cwd,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        raise ResolutionError(
            f"command failed ({result.returncode}): {' '.join(args)}\n{result.stderr.strip()}"
        )
    return result.stdout


def request(url: str, *, accept: str | None = None) -> urllib.response.addinfourl:
    headers = {"User-Agent": "Actions-OpenWrt-source-lock/1"}
    if accept:
        headers["Accept"] = accept
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and urllib.parse.urlparse(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"

    last_error: Exception | None = None
    for attempt in range(4):
        try:
            return urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=90
            )
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt == 3:
                break
            time.sleep(2**attempt)
    raise ResolutionError(f"cannot download {url}: {last_error}")


def download_bytes(url: str) -> bytes:
    with request(url) as response:
        return response.read()


def download_text(url: str) -> str:
    try:
        return download_bytes(url).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ResolutionError(f"response from {url} is not UTF-8: {exc}") from exc


def download_sha256(url: str) -> str:
    digest = hashlib.sha256()
    with request(url) as response:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def api_json(url: str) -> Any:
    try:
        return json.loads(
            download_bytes(url).decode("utf-8")
        )
    except json.JSONDecodeError as exc:
        raise ResolutionError(f"GitHub API returned invalid JSON for {url}: {exc}") from exc


def require_sha1(value: str, label: str) -> str:
    value = value.lower()
    if not SHA1_RE.fullmatch(value):
        raise ResolutionError(f"{label} is not a full Git SHA-1: {value!r}")
    return value


def require_sha256(value: str, label: str) -> str:
    value = value.removeprefix("sha256:").lower()
    if not SHA256_RE.fullmatch(value):
        raise ResolutionError(f"{label} is not a SHA256 digest: {value!r}")
    return value


def resolve_git_ref(url: str, requested_ref: str) -> dict[str, str]:
    if SHA1_RE.fullmatch(requested_ref):
        # Exact commits are already immutable. They are used only by consumers,
        # while resolver inputs remain branches/tags.
        return {
            "url": url,
            "requested_ref": requested_ref,
            "resolved_ref": requested_ref,
            "commit": requested_ref,
        }

    if requested_ref in ("", "HEAD"):
        output = run("git", "ls-remote", "--symref", url, "HEAD")
        resolved_ref = "HEAD"
        commit = ""
        for line in output.splitlines():
            if line.startswith("ref:") and line.endswith("\tHEAD"):
                resolved_ref = line.split()[1]
            elif line.endswith("\tHEAD"):
                commit = line.split()[0]
        return {
            "url": url,
            "requested_ref": "HEAD",
            "resolved_ref": resolved_ref,
            "commit": require_sha1(commit, f"{url} HEAD"),
        }

    if requested_ref.startswith("refs/"):
        resolved_ref = requested_ref
    elif requested_ref.startswith("v") or re.fullmatch(r"[0-9][A-Za-z0-9._-]*", requested_ref):
        # Profiles and feeds express branches. Release tags use resolve_tag_commit.
        resolved_ref = f"refs/heads/{requested_ref}"
    else:
        resolved_ref = f"refs/heads/{requested_ref}"

    output = run("git", "ls-remote", "--refs", url, resolved_ref)
    matches = [line.split()[0] for line in output.splitlines() if line.strip()]
    if len(matches) != 1:
        raise ResolutionError(
            f"expected one ref for {url} {resolved_ref}, found {len(matches)}"
        )
    return {
        "url": url,
        "requested_ref": requested_ref,
        "resolved_ref": resolved_ref,
        "commit": require_sha1(matches[0], f"{url} {resolved_ref}"),
    }


def resolve_tag_commit(url: str, tag: str) -> str:
    peeled = run("git", "ls-remote", url, f"refs/tags/{tag}^{{}}")
    values = [line.split()[0] for line in peeled.splitlines() if line.strip()]
    if not values:
        direct = run("git", "ls-remote", "--refs", url, f"refs/tags/{tag}")
        values = [line.split()[0] for line in direct.splitlines() if line.strip()]
    if len(values) != 1:
        raise ResolutionError(f"expected one Git tag {url} {tag}, found {len(values)}")
    return require_sha1(values[0], f"{url} tag {tag}")


def repository_raw_url(repo_url: str, commit: str, path: str) -> str:
    host, slug = repository_location(repo_url)
    if host == "gitlab.com":
        project = urllib.parse.quote(slug, safe="")
        encoded_path = urllib.parse.quote(path, safe="")
        return f"https://gitlab.com/api/v4/projects/{project}/repository/files/{encoded_path}/raw?ref={commit}"
    return f"https://raw.githubusercontent.com/{slug}/{commit}/{path}"


def split_feed_url(spec: str) -> tuple[str, str]:
    if ";" in spec:
        url, ref = spec.rsplit(";", 1)
        if not ref:
            raise ResolutionError(f"feed has an empty branch: {spec}")
        return url, ref
    return spec, "HEAD"


def parse_feeds(text: str, label: str) -> list[dict[str, str]]:
    result = []
    names: set[str] = set()
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = FEED_RE.fullmatch(line)
        if not match:
            raise ResolutionError(f"unsupported feed syntax in {label}:{line_no}: {raw}")
        feed_type, name, spec = match.groups()
        if name in names:
            raise ResolutionError(f"duplicate feed name {name!r} in {label}")
        names.add(name)
        url, requested_ref = split_feed_url(spec)
        result.append(
            {
                "type": feed_type,
                "name": name,
                "url": url,
                "requested_ref": requested_ref,
            }
        )
    return result


def merge_feed_specs(
    custom_specs: list[dict[str, str]], default_specs: list[dict[str, str]]
) -> list[tuple[str, int, dict[str, str]]]:
    custom_names = {spec["name"] for spec in custom_specs}
    return [
        *[("custom", order, spec) for order, spec in enumerate(custom_specs)],
        *[
            ("default", order, spec)
            for order, spec in enumerate(default_specs)
            if spec["name"] not in custom_names
        ],
    ]


def require_overlay_path(
    value: Any,
    label: str,
    *,
    target: bool = False,
    target_kind: str = "tree",
) -> str:
    if not isinstance(value, str):
        raise ResolutionError(f"{label} must be a string")
    path = pathlib.PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or len(path.parts) < 2
        or ".." in path.parts
        or any(not re.fullmatch(r"[A-Za-z0-9_.+-]+", part) for part in path.parts)
    ):
        raise ResolutionError(f"unsafe {label}: {value!r}")
    if target:
        if target_kind in {"tree", "recipe-source"}:
            supported = (
                path.parts[0] == "package" and len(path.parts) >= 3
            ) or (
                path.parts[0] == "feeds" and len(path.parts) >= 4
            )
        elif target_kind == "file":
            supported = (
                len(path.parts) == 3
                and path.parts[:2] == ("scripts", "openwrt-sbom")
            )
        else:
            raise ResolutionError(f"unsupported source overlay kind: {target_kind!r}")
        if not supported:
            raise ResolutionError(f"unsupported source overlay target: {value!r}")
    return value


def load_source_overlay_contracts(
    repo_root: pathlib.Path,
) -> tuple[dict[str, Any], ...]:
    path = repo_root / "profiles/common/source-overlays.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResolutionError(f"cannot read source overlay contract {path}: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {"schema", "repositories"}:
        raise ResolutionError(
            "source overlay contract must contain schema and repositories"
        )
    repositories = document["repositories"]
    if document["schema"] != 2 or not isinstance(repositories, list):
        raise ResolutionError("unsupported source overlay contract schema")
    if not repositories:
        raise ResolutionError("source overlay contract declares no repositories")

    result: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    targets: set[str] = set()
    for index, repository in enumerate(repositories, start=1):
        label = f"source overlay repository {index}"
        if not isinstance(repository, dict) or set(repository) != {
            "id",
            "url",
            "ref",
            "mappings",
        }:
            raise ResolutionError(f"{label} has invalid fields")
        identifier = repository["id"]
        if not isinstance(identifier, str) or not re.fullmatch(
            r"[a-z0-9]+(?:-[a-z0-9]+)*", identifier
        ):
            raise ResolutionError(f"{label} has an invalid id")
        if identifier in identifiers:
            raise ResolutionError(f"duplicate source overlay id: {identifier}")
        identifiers.add(identifier)

        url = repository["url"]
        if not isinstance(url, str):
            raise ResolutionError(f"{label} URL must be a string")
        parsed = urllib.parse.urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.username
            or parsed.password
            or parsed.port
            or parsed.params
            or parsed.query
            or parsed.fragment
            or not re.fullmatch(
                r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git", parsed.path
            )
        ):
            raise ResolutionError(f"{label} is not an exact GitHub repository URL")

        requested_ref = repository["ref"]
        if (
            not isinstance(requested_ref, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", requested_ref)
            or ".." in requested_ref
            or "//" in requested_ref
        ):
            raise ResolutionError(f"{label} has an unsafe ref")

        raw_mappings = repository["mappings"]
        if not isinstance(raw_mappings, list) or not raw_mappings:
            raise ResolutionError(f"{label} has no mappings")
        sources: set[str] = set()
        mappings: list[dict[str, str]] = []
        for mapping_index, mapping in enumerate(raw_mappings, start=1):
            mapping_label = f"{label} mapping {mapping_index}"
            if not isinstance(mapping, dict):
                raise ResolutionError(f"{mapping_label} has invalid fields")
            kind = mapping.get("kind")
            fields = {"kind", "source", "target"}
            if kind == "recipe-source":
                fields |= {"patch_policy", "recipe_contract"}
            if set(mapping) != fields:
                raise ResolutionError(f"{mapping_label} has invalid fields")
            if kind not in {"tree", "file", "recipe-source"}:
                raise ResolutionError(f"{mapping_label} has an invalid kind")
            source = require_overlay_path(mapping["source"], f"{mapping_label} source")
            target_path = require_overlay_path(
                mapping["target"],
                f"{mapping_label} target",
                target=True,
                target_kind=kind,
            )
            if source in sources:
                raise ResolutionError(f"{label} repeats source path {source!r}")
            if any(
                target_path == existing
                or target_path.startswith(existing + "/")
                or existing.startswith(target_path + "/")
                for existing in targets
            ):
                raise ResolutionError(
                    f"source overlay target overlaps another mapping: {target_path}"
                )
            sources.add(source)
            targets.add(target_path)
            if kind == "recipe-source":
                if not (source.startswith("package/") and target_path.startswith("package/")):
                    raise ResolutionError(f"{mapping_label}: recipe-source is restricted to core packages")
                policy, recipe = mapping["patch_policy"], mapping["recipe_contract"]
                if not isinstance(policy, dict) or not isinstance(recipe, dict) or set(recipe) != {
                    "local_sha256", "upstream_sha256", "local_source_sha256"
                }:
                    raise ResolutionError(f"{mapping_label}: invalid recipe/patch policy")
                for digest in recipe.values():
                    require_sha256(digest, mapping_label)
                for name, entry in policy.items():
                    if (not re.fullmatch(r"[A-Za-z0-9_.+-]+\.patch", name)
                        or not isinstance(entry, dict) or set(entry) != {"sha256", "action"}
                        or entry["action"] not in {"replace", "drop", "keep"}):
                        raise ResolutionError(f"{mapping_label}: invalid patch policy for {name!r}")
                    require_sha256(entry["sha256"], mapping_label)
            mappings.append(mapping)
        result.append(
            {
                "id": identifier,
                "url": url,
                "requested_ref": requested_ref,
                "mappings": mappings,
            }
        )
    return tuple(result)


def load_geodata_contracts(repo_root: pathlib.Path) -> tuple[dict[str, str], ...]:
    path = repo_root / "profiles/common/geodata-sources.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResolutionError(f"cannot read geodata source contract {path}: {exc}") from exc

    if not isinstance(document, dict) or set(document) != {"schema", "components"}:
        raise ResolutionError("geodata source contract must contain schema and components")
    if document["schema"] != 1 or not isinstance(document["components"], list):
        raise ResolutionError("unsupported geodata source contract schema")
    if not document["components"]:
        raise ResolutionError("geodata source contract must declare at least one component")

    fields = {
        "id",
        "display_name",
        "repository",
        "release_asset",
        "override_env",
        "package_version_field",
        "package_download_block",
    }
    unique_fields = (
        "id",
        "override_env",
        "package_version_field",
        "package_download_block",
    )
    seen = {field: set() for field in unique_fields}
    contracts: list[dict[str, str]] = []

    for index, raw in enumerate(document["components"], start=1):
        if not isinstance(raw, dict) or set(raw) != fields:
            raise ResolutionError(
                f"geodata component {index} must contain exactly: {', '.join(sorted(fields))}"
            )
        if not all(isinstance(raw[field], str) and raw[field] for field in fields):
            raise ResolutionError(f"geodata component {index} contains an empty field")
        contract = {field: raw[field] for field in fields}

        if not re.fullmatch(r"[a-z][a-z0-9_-]*", contract["id"]):
            raise ResolutionError(f"invalid geodata component id: {contract['id']!r}")
        if not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", contract["repository"]
        ):
            raise ResolutionError(
                f"invalid geodata GitHub repository: {contract['repository']!r}"
            )
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", contract["release_asset"]):
            raise ResolutionError(
                f"invalid geodata release asset: {contract['release_asset']!r}"
            )
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", contract["override_env"]):
            raise ResolutionError(
                f"invalid geodata override environment name: {contract['override_env']!r}"
            )
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", contract["package_version_field"]):
            raise ResolutionError(
                f"invalid geodata package version field: {contract['package_version_field']!r}"
            )
        if not re.fullmatch(
            r"[A-Za-z0-9_.-]+", contract["package_download_block"]
        ):
            raise ResolutionError(
                f"invalid geodata package download block: {contract['package_download_block']!r}"
            )

        for field in unique_fields:
            value = contract[field]
            if value in seen[field]:
                raise ResolutionError(f"duplicate geodata {field}: {value!r}")
            seen[field].add(value)
        contracts.append(contract)

    return tuple(contracts)


def merged_profile_env(repo_root: pathlib.Path, profile: str) -> dict[str, str]:
    try:
        return ProfileRepository(repo_root / "profiles").environment(profile)
    except ProfileModelError as exc:
        raise ResolutionError(str(exc)) from exc


def version_tuple(value: str) -> tuple[int, int, int]:
    match = SEMVER_RE.fullmatch(value)
    if not match:
        raise ResolutionError(f"invalid semantic version: {value!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def haproxy_lts_branches(index_html: str) -> list[str]:
    branches = {
        match.group(1)
        for match in re.finditer(r'href=["\']([0-9]+\.[0-9]+)/["\']', index_html)
        if int(match.group(1).split(".")[1]) % 2 == 0
    }
    if not branches:
        raise ResolutionError("HAProxy download index contains no LTS branch")
    return sorted(branches, key=lambda item: tuple(map(int, item.split("."))), reverse=True)


def select_haproxy_release(releases: dict[str, Any], override: str | None) -> str:
    stable = [version for version in releases if SEMVER_RE.fullmatch(version)]
    if not stable:
        raise ResolutionError("HAProxy releases.json contains no stable release")
    if override:
        version_tuple(override)
        if override not in releases:
            raise ResolutionError(f"HAProxy override is absent from releases.json: {override}")
        return override
    return max(stable, key=version_tuple)


def haproxy_release_sha256(release: Any, filename: str) -> str:
    if not isinstance(release, dict) or release.get("file") != filename:
        raise ResolutionError(f"invalid HAProxy release record for {filename}")
    sha256 = release.get("sha256")
    if not isinstance(sha256, str):
        raise ResolutionError(f"missing HAProxy release hash for {filename}")
    return require_sha256(sha256, "HAProxy release hash")


def resolve_haproxy() -> dict[str, Any]:
    override = os.environ.get("HAPROXY_VERSION", "").strip() or None
    if override:
        if version_tuple(override)[1] % 2:
            raise ResolutionError("HAPROXY_VERSION must select an even-numbered LTS branch")
        branches = [".".join(override.split(".")[:2])]
    else:
        branches = haproxy_lts_branches(download_text("https://www.haproxy.org/download/"))

    for branch in branches:
        base_url = f"https://www.haproxy.org/download/{branch}/src"
        metadata_url = f"{base_url}/releases.json"
        try:
            metadata = json.loads(download_text(metadata_url))
        except json.JSONDecodeError as exc:
            raise ResolutionError(f"invalid HAProxy release JSON for branch {branch}") from exc
        if not isinstance(metadata, dict) or metadata.get("branch") != branch:
            raise ResolutionError(f"invalid HAProxy release metadata for branch {branch}")
        releases = metadata.get("releases")
        if not isinstance(releases, dict) or not releases:
            raise ResolutionError(f"invalid HAProxy release metadata for branch {branch}")

        if not override and not any(SEMVER_RE.fullmatch(version) for version in releases):
            # A published, verifiable development branch is not yet eligible.
            latest = metadata.get("latest_release")
            if not isinstance(latest, str) or latest not in releases:
                raise ResolutionError(f"invalid HAProxy latest release for branch {branch}")
            for version, release in releases.items():
                if not re.fullmatch(rf"{re.escape(branch)}-(?:dev|rc)[0-9]+", version):
                    raise ResolutionError(f"invalid HAProxy prerelease version: {version!r}")
                haproxy_release_sha256(release, f"devel/haproxy-{version}.tar.gz")
            continue

        version = select_haproxy_release(releases, override)
        if version.rsplit(".", 1)[0] != branch:
            raise ResolutionError(f"HAProxy release {version} does not belong to branch {branch}")
        filename = f"haproxy-{version}.tar.gz"
        return {
            "policy": "exact-override" if override else "latest-lts",
            "branch": branch,
            "version": version,
            "url": f"{base_url}/{filename}",
            "sha256": haproxy_release_sha256(releases[version], filename),
            "metadata_url": metadata_url,
        }

    raise ResolutionError("HAProxy download index contains no LTS branch with a stable release")


def github_release(repo: str, override: str | None) -> dict[str, Any]:
    if override:
        tag = urllib.parse.quote(override, safe="")
        url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    else:
        url = f"https://api.github.com/repos/{repo}/releases/latest"
    release = api_json(url)
    if not isinstance(release, dict):
        raise ResolutionError(f"invalid GitHub release response for {repo}")
    if release.get("draft") or release.get("prerelease"):
        raise ResolutionError(f"selected release for {repo} is draft or prerelease")
    if not release.get("tag_name"):
        raise ResolutionError(f"selected release for {repo} has no tag")
    return release


def asset_by_name(release: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [asset for asset in release.get("assets", []) if asset.get("name") == name]
    if len(matches) != 1:
        raise ResolutionError(
            f"release {release.get('tag_name')} must contain exactly one {name}; found {len(matches)}"
        )
    asset = matches[0]
    require_sha256(asset.get("digest", ""), f"GitHub asset digest for {name}")
    if not asset.get("browser_download_url"):
        raise ResolutionError(f"release asset {name} has no immutable URL")
    return asset


def resolve_adguardhome() -> dict[str, Any]:
    override = os.environ.get("ADGUARDHOME_VERSION", "").strip()
    if override and not override.startswith("v"):
        override = f"v{override}"
    release = github_release("AdguardTeam/AdGuardHome", override or None)
    tag = release["tag_name"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise ResolutionError(f"unexpected AdGuardHome stable tag: {tag!r}")
    version = tag.removeprefix("v")
    frontend = asset_by_name(release, "AdGuardHome_frontend.tar.gz")
    frontend_hash = require_sha256(frontend["digest"], "AdGuardHome frontend digest")
    source_url = (
        f"https://codeload.github.com/AdguardTeam/AdGuardHome/tar.gz/refs/tags/{tag}?"
    )
    source_hash = download_sha256(source_url)
    tag_commit = resolve_tag_commit(
        "https://github.com/AdguardTeam/AdGuardHome.git", tag
    )
    return {
        "policy": "exact-override" if override else "latest-stable",
        "version": version,
        "tag": tag,
        "tag_commit": tag_commit,
        "source": {"url": source_url, "sha256": source_hash},
        "frontend": {
            "url": frontend["browser_download_url"],
            "sha256": frontend_hash,
        },
    }


def resolve_geodata(
    *, repo: str, asset_name: str, override_env: str
) -> dict[str, Any]:
    override = os.environ.get(override_env, "").strip() or None
    release = github_release(repo, override)
    tag = release["tag_name"]
    data_asset = asset_by_name(release, asset_name)
    return {
        "policy": "exact-override" if override else "latest-stable",
        "tag": tag,
        "url": data_asset["browser_download_url"],
        "sha256": require_sha256(data_asset["digest"], f"{asset_name} digest"),
    }


def load_source_upstreams(repo_root: pathlib.Path) -> dict[str, dict[str, Any]]:
    policy = json.loads((repo_root / "profiles/common/source-upstreams.json").read_text())
    if not isinstance(policy, dict) or set(policy) != {"schema", "sources"} or policy["schema"] != 1:
        raise ResolutionError("invalid source-upstreams policy")
    sources = policy["sources"]
    if not isinstance(sources, dict) or not sources:
        raise ResolutionError("source-upstreams has no entries")
    for name, item in sources.items():
        if (not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
            or not isinstance(item, dict)
            or item.get("mode") not in {"direct", "observe", "observe-index"}
            or set(item) != ({"repository", "mode", "tag_prefix", "version_line", "tag_version_separator"}
                | ({"archive_suffix"} if item["mode"] == "observe-index" else set()))
            or not re.fullmatch(r"[A-Za-z0-9_-]*", item["tag_prefix"])
            or item["tag_version_separator"] not in {".", "_"}
            or (item["version_line"] is not None and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", item["version_line"]))):
            raise ResolutionError(f"invalid canonical source policy for {name}")
        if item["mode"] == "observe-index":
            parsed = urllib.parse.urlparse(item["repository"])
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.port or parsed.query or parsed.fragment
                or item["archive_suffix"] not in {".tar.gz", ".tar.bz2", ".tar.xz"}):
                raise ResolutionError(f"invalid official source index for {name}")
        elif not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", item["repository"]):
            raise ResolutionError(f"invalid upstream repository for {name}")
        if item["mode"] == "direct" and item["tag_version_separator"] != ".":
            raise ResolutionError(f"direct source must match the current tarball recipe: {name}")
    return sources


def canonical_release_version(tag: str, policy: dict[str, Any]) -> str | None:
    prefix = policy["tag_prefix"]
    separator = policy["tag_version_separator"]
    if not isinstance(tag, str) or not tag.startswith(prefix):
        return None
    value = tag[len(prefix):]
    suffix = policy.get("archive_suffix")
    if suffix:
        if not value.endswith(suffix):
            return None
        value = value.removesuffix(suffix)
    value = value.replace(separator, ".")
    return value if re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", value) else None


def source_archive_url(policy: dict[str, Any], tag: str) -> str:
    return f"https://codeload.github.com/{policy['repository']}/tar.gz/refs/tags/{tag}?"


def matches_version_line(version: str, line: str | None) -> bool:
    return line is None or version.startswith(line + ".")


def resolve_source_index(policy: dict[str, Any]) -> dict[str, Any]:
    class Links(html.parser.HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags: set[str] = set()
        def handle_starttag(self, tag, attrs):
            if tag == "a":
                href = dict(attrs).get("href") or ""
                self.tags.add(urllib.parse.urlparse(href).path.rsplit("/", 1)[-1])
    parser = Links()
    parser.feed(download_text(policy["repository"]))
    releases = []
    for tag in parser.tags:
        version = canonical_release_version(tag, policy)
        if version:
            releases.append((tuple(map(int, version.split("."))), version, tag))
    if not releases:
        raise ResolutionError(f"official source index contains no stable releases: {policy['repository']}")
    _, latest_version, latest_tag = max(releases)
    candidates = [item for item in releases if matches_version_line(item[1], policy["version_line"])]
    if not candidates:
        raise ResolutionError(f"official source index has no supported version line: {policy['repository']}")
    _, version, tag = max(candidates)
    return {"policy": "observe-index-stable", "version": version, "tag": tag,
            "latest_version": latest_version, "latest_tag": latest_tag, "index_url": policy["repository"]}


def resolve_canonical_source(policy: dict[str, Any]) -> dict[str, Any]:
    if policy["mode"] == "observe-index":
        return resolve_source_index(policy)
    repo = policy["repository"]
    # GitHub's latest release is not necessarily compatible with the
    # installed client/API. Record it even if a newer major is deferred.
    release = github_release(repo, None)
    latest_tag = release["tag_name"]
    latest_version = canonical_release_version(latest_tag, policy)
    if latest_version is None:
        raise ResolutionError(f"unrecognized official stable tag for {repo}: {latest_tag}")
    line = policy["version_line"]
    version, tag = latest_version, latest_tag
    if not matches_version_line(latest_version, line):
        releases = api_json(f"https://api.github.com/repos/{repo}/releases?per_page=100")
        if not isinstance(releases, list):
            raise ResolutionError(f"invalid release listing for {repo}")
        candidates = []
        for item in releases:
            if not isinstance(item, dict) or item.get("draft") or item.get("prerelease"):
                continue
            candidate = canonical_release_version(item.get("tag_name"), policy)
            if candidate is not None and matches_version_line(candidate, line):
                candidates.append((tuple(map(int, candidate.split("."))), candidate, item["tag_name"]))
        if not candidates:
            raise ResolutionError(f"no verified stable release for {repo} line {line}; do not jump major")
        _, version, tag = max(candidates)
    entry = {
        "policy": "direct-stable" if policy["mode"] == "direct" else "observe-stable",
        "version": version, "tag": tag, "latest_version": latest_version, "latest_tag": latest_tag,
        "tag_commit": resolve_tag_commit(f"https://github.com/{repo}.git", tag),
    }
    if policy["mode"] == "direct":
        entry["url"] = source_archive_url(policy, tag)
        entry["sha256"] = download_sha256(entry["url"])
    return entry


def validate_canonical_source(name: str, entry: Any, policy: dict[str, Any]) -> None:
    fields = {"policy", "version", "tag", "latest_version", "latest_tag"}
    mode = policy["mode"]
    fields |= {"index_url"} if mode == "observe-index" else {"tag_commit"}
    if mode == "direct":
        fields |= {"url", "sha256"}
    if not isinstance(entry, dict) or set(entry) != fields or entry["policy"] != mode + "-stable":
        raise ResolutionError(f"invalid canonical release entry for {name}")
    for tag_field, version_field in (("tag", "version"), ("latest_tag", "latest_version")):
        if canonical_release_version(entry[tag_field], policy) != entry[version_field]:
            raise ResolutionError(f"invalid canonical release tag/version for {name}")
    line = policy["version_line"]
    if not matches_version_line(entry["version"], line):
        raise ResolutionError(f"canonical source {name} jumped supported version line")
    if mode == "observe-index":
        if entry["index_url"] != policy["repository"]:
            raise ResolutionError(f"canonical source {name} index differs from contract")
    else:
        require_sha1(entry["tag_commit"], f"{name} tag commit")
    if mode == "direct":
        if entry["url"] != source_archive_url(policy, entry["tag"]):
            raise ResolutionError(f"canonical source {name} url differs from official release")
        require_sha256(entry["sha256"], f"{name} source archive")

def tree_digest(paths: Iterable[pathlib.Path], root: pathlib.Path) -> str:
    digest = hashlib.sha256()
    seen: set[str] = set()
    for base in paths:
        if not base.exists():
            raise ResolutionError(f"digest input does not exist: {base}")
        entries = [base] if base.is_file() else [p for p in base.rglob("*") if p.is_file()]
        for path in sorted(entries, key=lambda item: item.as_posix()):
            relative = path.relative_to(root).as_posix()
            if relative in seen:
                continue
            seen.add(relative)
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def profile_digest(repo_root: pathlib.Path, profile: str) -> str:
    try:
        device = ProfileRepository(repo_root / "profiles").device(profile)
    except ProfileModelError as exc:
        raise ResolutionError(str(exc)) from exc
    return tree_digest(
        [
            repo_root / "profiles/common",
            device,
            repo_root / "feeds.custom.conf",
        ],
        repo_root,
    )


def repository_location(repo_url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(repo_url)
    slug = parsed.path.strip("/").removesuffix(".git")
    if (
        parsed.scheme != "https" or parsed.netloc not in ("github.com", "www.github.com", "gitlab.com")
        or parsed.params or parsed.query or parsed.fragment
        or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug)
        or any(part in (".", "..") for part in slug.split("/"))
    ):
        raise ResolutionError(f"invalid source repository URL: {repo_url}")
    return parsed.netloc, slug


def repository_tree_files(repo_url: str, commit: str) -> set[str]:
    host, slug = repository_location(repo_url)
    if host == "gitlab.com":
        # Inspect the exact immutable tree; no pagination gaps count as absence.
        with tempfile.TemporaryDirectory() as directory:
            run("git", "init", "--bare", "--quiet", directory)
            run("git", "-C", directory, "fetch", "--no-tags", "--depth=1", "--filter=blob:none", repo_url, commit)
            tree = run("git", "-C", directory, "ls-tree", "-rz", commit)
        return {entry.split("\t", 1)[1] for entry in tree.split("\0") if entry and entry.split(" ", 2)[1] == "blob"}
    return set(github_tree_blobs(repo_url, commit))


def github_tree_blobs(repo_url: str, commit: str) -> dict[str, str]:
    host, slug = repository_location(repo_url)
    if host not in {"github.com", "www.github.com"}:
        raise ResolutionError("recipe-source requires a GitHub immutable tree")
    tree = api_json(
        f"https://api.github.com/repos/{slug}/git/trees/{commit}?recursive=1"
    )
    if (
        not isinstance(tree, dict) or not isinstance(tree.get("tree"), list)
        or not isinstance(tree.get("truncated"), bool)
    ):
        raise ResolutionError(f"invalid Git tree response for {repo_url}@{commit}")
    if tree["truncated"]:
        raise ResolutionError(f"Git tree is truncated for {repo_url}@{commit}")
    files = {}
    for entry in tree["tree"]:
        if (
            not isinstance(entry, dict) or entry.get("type") not in ("blob", "tree", "commit")
            or not isinstance(entry.get("path"), str) or not entry["path"]
        ):
            raise ResolutionError(f"invalid Git tree entry for {repo_url}@{commit}")
        if entry["type"] == "blob":
            files[entry["path"]] = entry.get("sha", "")
    return files


def recipe_source_digest(mappings: list[dict[str, Any]], blobs: dict[str, str]) -> str:
    # Only the explicitly selected upstream package trees affect the daily
    # urgent boundary. Unrelated core commits do not cause builds.
    paths = {path: digest for path, digest in blobs.items() if any(
        mapping["kind"] == "recipe-source" and path.startswith(mapping["source"] + "/")
        for mapping in mappings
    )}
    for mapping in mappings:
        if mapping["kind"] == "recipe-source" and mapping["source"] + "/Makefile" not in paths:
            raise ResolutionError(f"recipe-source misses Makefile: {mapping['source']}")
    for path, digest in paths.items():
        require_sha1(digest, path)
    return hashlib.sha256(json.dumps(paths, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def expand_series_template(value: str, kernel_series: str, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ResolutionError(f"BBRv3 {label} must be a non-empty string")
    expanded = value.replace("{series}", kernel_series)
    if "{" in expanded or "}" in expanded:
        raise ResolutionError(f"BBRv3 {label} contains an unknown template: {value}")
    return expanded


def load_bbr_policy(repo_root: pathlib.Path) -> dict[str, Any]:
    path = repo_root / "patchsets/common/kernel/bbr3-sources.json"
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResolutionError(f"cannot read BBRv3 source policy {path}: {exc}") from exc
    if not isinstance(policy, dict) or policy.get("schema") != 2:
        raise ResolutionError("BBRv3 source policy schema must be 2")
    algorithm = policy.get("algorithm")
    providers = policy.get("providers")
    if not isinstance(algorithm, dict) or not isinstance(providers, list) or not providers:
        raise ResolutionError("BBRv3 source policy needs algorithm and providers")
    if algorithm.get("module_version") != 3 or algorithm.get("runtime_name") != "bbr":
        raise ResolutionError("BBRv3 algorithm identity policy is invalid")
    try:
        validate_policy_compatibility(repo_root, policy)
    except BBRModuleVersionError as exc:
        raise ResolutionError(str(exc)) from exc
    return policy


def resolve_bbr_algorithm(policy: dict[str, Any]) -> dict[str, Any]:
    algorithm = policy["algorithm"]
    resolved = resolve_git_ref(algorithm.get("url", ""), algorithm.get("ref", ""))
    resolved["module_version"] = algorithm["module_version"]
    resolved["runtime_name"] = algorithm["runtime_name"]
    return resolved


def bbr_provider_lookup(provider: dict[str, Any], kernel_series: str) -> dict[str, str]:
    name = provider.get("name", "")
    path = expand_series_template(
        provider.get("path_template", ""), kernel_series, f"provider {name} path"
    ).strip("/")
    if not path or ".." in pathlib.PurePosixPath(path).parts:
        raise ResolutionError(f"unsafe BBRv3 provider path for {name}: {path}")
    return {"name": name, "url": provider.get("url", ""), "ref": provider.get("ref", ""), "path": path}


def resolve_bbr_port(
    policy: dict[str, Any],
    kernel_series: str,
    snapshots: dict[tuple[str, str], tuple[dict[str, Any], set[str]]] | None = None,
) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+", kernel_series):
        raise ResolutionError(f"invalid BBRv3 kernel series: {kernel_series}")

    if snapshots is None:
        snapshots = {}
    checked: list[dict[str, str]] = []
    for provider in policy["providers"]:
        if not isinstance(provider, dict):
            raise ResolutionError("BBRv3 provider entries must be objects")
        lookup = bbr_provider_lookup(provider, kernel_series)
        name, repo_url, requested_ref = (lookup[key] for key in ("name", "url", "ref"))
        mode = provider.get("mode", "")
        if name == IN_TREE_BBR or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
            raise ResolutionError(f"invalid BBRv3 provider name: {name!r}")
        if mode not in {"single", "directory"}:
            raise ResolutionError(f"invalid BBRv3 provider mode for {name}: {mode!r}")
        identity = (repo_url, requested_ref)
        if identity not in snapshots:
            resolved = resolve_git_ref(repo_url, requested_ref)
            snapshots[identity] = (resolved, repository_tree_files(repo_url, resolved["commit"]))
        resolved, files = snapshots[identity]
        source_path = lookup["path"]

        if mode == "single":
            origin_paths = [source_path] if source_path in files else []
        else:
            try:
                pattern = re.compile(provider.get("file_pattern", ""))
            except re.error as exc:
                raise ResolutionError(
                    f"invalid BBRv3 file pattern for {name}: {exc}"
                ) from exc
            prefix = source_path + "/"
            origin_paths = sorted(
                path
                for path in files
                if path.startswith(prefix)
                and "/" not in path[len(prefix) :]
                and pattern.fullmatch(pathlib.PurePosixPath(path).name)
            )
            if not origin_paths and any(path.startswith(prefix) for path in files):
                raise ResolutionError(
                    f"BBRv3 provider directory contains no recognized patches: {name}:{source_path}"
                )
        if not origin_paths:
            checked.append(lookup | {"commit": resolved["commit"]})
            continue

        install_directory = expand_series_template(
            provider.get("install_directory_template", ""),
            kernel_series,
            f"provider {name} install directory",
        )
        if not re.fullmatch(rf"(?:hack|backport)-{re.escape(kernel_series)}", install_directory):
            raise ResolutionError(
                f"unsafe BBRv3 install directory for {name}: {install_directory}"
            )

        patches: list[dict[str, Any]] = []
        for index, origin_path in enumerate(origin_paths, start=1):
            raw_url = repository_raw_url(repo_url, resolved["commit"], origin_path)
            payload = download_bytes(raw_url)
            origin_sha256 = hashlib.sha256(payload).hexdigest()
            payload = adapt_bbr_patch(payload)
            artifact_sha256 = hashlib.sha256(payload).hexdigest()
            try:
                inspect_patch(payload)
            except KernelPatchError as exc:
                raise ResolutionError(
                    f"BBRv3 provider returned an invalid patch {origin_path}: {exc}"
                ) from exc
            origin_name = pathlib.PurePosixPath(origin_path).name
            if mode == "single":
                artifact_name = expand_series_template(
                    provider.get("artifact_name_template", "0001-bbrv3.patch"),
                    kernel_series,
                    f"provider {name} artifact name",
                )
                install_name = expand_series_template(
                    provider.get("install_name_template", "995-bbrv3.patch"),
                    kernel_series,
                    f"provider {name} install name",
                )
            else:
                artifact_name = origin_name
                install_name = origin_name
            for label, value in (
                ("artifact name", artifact_name),
                ("install name", install_name),
            ):
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.patch", value):
                    raise ResolutionError(
                        f"unsafe BBRv3 {label} for {name}: {value!r}"
                    )
            patches.append(
                {
                    "order": index,
                    "origin_path": origin_path,
                    "raw_url": raw_url,
                    "sha256": artifact_sha256,
                    "artifact_path": f"bbr3/{kernel_series}/{artifact_name}",
                    "install_name": install_name,
                    **(
                        {"origin_sha256": origin_sha256}
                        if origin_sha256 != artifact_sha256 else {}
                    ),
                }
            )

        return {
            "provider": name,
            "origin_url": repo_url,
            "origin_ref": requested_ref,
            "origin_resolved_ref": resolved["resolved_ref"],
            "origin_commit": resolved["commit"],
            "install_directory": install_directory,
            "patches": patches,
        }

    return {"provider": IN_TREE_BBR, "checked_providers": checked}


def safe_artifact_path(value: str, kernel_series: str) -> pathlib.PurePosixPath:
    path = pathlib.PurePosixPath(value)
    if (
        path.is_absolute()
        or ".." in path.parts
        or path.parts[:2] != ("bbr3", kernel_series)
        or len(path.parts) != 3
    ):
        raise ResolutionError(f"unsafe BBRv3 artifact path: {value!r}")
    return path


def materialize_bbr_patches(lock: dict[str, Any], output: pathlib.Path) -> int:
    validate_lock(lock)
    output.mkdir(parents=True, exist_ok=True)
    output = output.resolve()
    count = 0
    ports = lock["kernel_features"]["bbr3"]["ports"]
    for kernel_series, port in sorted(ports.items()):
        if port["provider"] == IN_TREE_BBR:
            continue
        origin_url = port["origin_url"]
        origin_commit = port["origin_commit"]
        for patch in port["patches"]:
            expected_url = repository_raw_url(
                origin_url, origin_commit, patch["origin_path"]
            )
            if patch.get("raw_url") != expected_url:
                raise ResolutionError(
                    f"BBRv3 immutable URL mismatch for {patch.get('origin_path')}"
                )
            relative = safe_artifact_path(patch.get("artifact_path", ""), kernel_series)
            payload = download_bytes(expected_url)
            actual = hashlib.sha256(payload).hexdigest()
            expected = require_sha256(
                patch.get("origin_sha256", patch.get("sha256", "")),
                f"BBRv3 origin patch {patch.get('origin_path')}"
            )
            if actual != expected:
                raise ResolutionError(
                    f"BBRv3 patch hash mismatch for {patch.get('origin_path')}: "
                    f"expected {expected}, got {actual}"
                )
            if "origin_sha256" in patch:
                payload = adapt_bbr_patch(payload)
            if hashlib.sha256(payload).hexdigest() != patch["sha256"]:
                raise ResolutionError(
                    f"BBRv3 materialized patch hash mismatch for {patch['origin_path']}"
                )
            try:
                inspect_patch(payload)
            except KernelPatchError as exc:
                raise ResolutionError(
                    f"materialized BBRv3 patch is invalid {patch.get('origin_path')}: {exc}"
                ) from exc
            destination = output.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
            count += 1
    return count


def canonical_payload(lock: dict[str, Any]) -> bytes:
    stable = copy.deepcopy(lock)
    stable.pop("resolved_at", None)
    return json.dumps(
        stable, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def lock_digest(lock: dict[str, Any]) -> str:
    return f"sha256:{hashlib.sha256(canonical_payload(lock)).hexdigest()}"


def _git_source_identity(entry: Any) -> Any:
    if not isinstance(entry, dict):
        return entry
    return {key: value for key, value in entry.items() if key != "commit"}


def _artifact_compatibility_identity(entry: Any) -> Any:
    if not isinstance(entry, dict):
        return entry
    identity: dict[str, Any] = {"policy": entry.get("policy")}
    version = entry.get("version")
    if isinstance(version, str) and (match := re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)?", version)):
        identity["semantic_line"] = f"{match.group(1)}.{match.group(2)}"
    return identity


def _bbr_port_topology(entry: Any) -> Any:
    if not isinstance(entry, dict):
        return entry
    if entry.get("provider") == IN_TREE_BBR:
        return {"provider": IN_TREE_BBR}
    patches = entry.get("patches")
    if isinstance(patches, list):
        patch_topology = [
            {
                key: patch.get(key)
                for key in ("order", "origin_path", "artifact_path", "install_name")
            }
            if isinstance(patch, dict)
            else patch
            for patch in patches
        ]
    else:
        patch_topology = patches
    return {
        key: entry.get(key)
        for key in ("provider", "origin_url", "origin_ref", "install_directory")
    } | {"patches": patch_topology}


def update_compatibility_projection(lock: dict[str, Any]) -> dict[str, Any]:
    """Return only upstream changes that should bypass the weekly build cadence."""
    profiles = lock.get("profiles", {})
    bbr = lock.get("kernel_features", {}).get("bbr3", {})
    return {
        "openwrt-source-identity": _git_source_identity(lock.get("openwrt")),
        "feed-source-identity": {
            name: _git_source_identity(entry)
            for name, entry in sorted(lock.get("feeds", {}).items())
        },
        "source-overlay-identity": {
            name: _git_source_identity(entry)
            for name, entry in sorted(lock.get("source_overlays", {}).items())
        },
        "artifact-compatibility-line": {
            name: _artifact_compatibility_identity(entry)
            for name, entry in sorted(lock.get("upstream_artifacts", {}).items())
            if not (isinstance(entry, dict) and entry.get("policy") in {
                "observe-stable", "observe-index-stable"
            })
        },
        "profile-kernel-compatibility": {
            name: {
                key: value
                for key, value in entry.items()
                if key not in {"kernel_version", "kernel_source_sha256"}
            }
            for name, entry in sorted(profiles.items())
        },
        "bbr3-compatibility": {
            "algorithm": bbr.get("algorithm"),
            "ports": {
                series: _bbr_port_topology(entry)
                for series, entry in sorted(bbr.get("ports", {}).items())
            },
        },
    }


def update_impact(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    old_projection = update_compatibility_projection(old)
    new_projection = update_compatibility_projection(new)
    reasons = [
        domain
        for domain in sorted(new_projection)
        if old_projection.get(domain) != new_projection[domain]
    ]
    reasons.extend(
        domain for domain in sorted(set(old_projection) - set(new_projection))
    )
    return {
        "classification": "significant" if reasons else "routine",
        "reasons": reasons,
    }


def validate_upstream_artifacts(
    artifacts: Any, geodata_contracts: tuple[dict[str, str], ...],
    source_upstreams: dict[str, dict[str, Any]],
) -> None:
    expected_components = {"haproxy", "adguardhome"} | {
        contract["id"] for contract in geodata_contracts
    } | set(source_upstreams)
    if not isinstance(artifacts, dict) or set(artifacts) != expected_components:
        raise ResolutionError(
            "source-lock controlled artifact set differs from the source contract"
        )

    for name, policy in source_upstreams.items():
        validate_canonical_source(name, artifacts[name], policy)

    haproxy = artifacts["haproxy"]
    version = haproxy.get("version", "")
    branch = haproxy.get("branch", "")
    if (
        haproxy.get("policy") not in {"latest-lts", "exact-override"}
        or not SEMVER_RE.fullmatch(version)
        or not re.fullmatch(r"\d+\.\d+", branch)
        or not version.startswith(branch + ".")
    ):
        raise ResolutionError("HAProxy source-lock policy/version is invalid")
    expected_haproxy_url = (
        f"https://www.haproxy.org/download/{branch}/src/haproxy-{version}.tar.gz"
    )
    if haproxy.get("url") != expected_haproxy_url:
        raise ResolutionError("HAProxy source-lock URL is not the exact official release")
    require_sha256(haproxy.get("sha256", ""), "HAProxy source")

    adguard = artifacts["adguardhome"]
    version = adguard.get("version", "")
    tag = adguard.get("tag", f"v{version}")
    if (
        adguard.get("policy") not in {"latest-stable", "exact-override"}
        or not SEMVER_RE.fullmatch(version)
        or tag != f"v{version}"
    ):
        raise ResolutionError("AdGuardHome source-lock policy/version is invalid")
    require_sha1(adguard.get("tag_commit", ""), "AdGuardHome tag commit")
    source = adguard.get("source", {})
    frontend = adguard.get("frontend", {})
    if source.get("url") != (
        f"https://codeload.github.com/AdguardTeam/AdGuardHome/tar.gz/refs/tags/{tag}?"
    ):
        raise ResolutionError("AdGuardHome source URL is not the exact official tag")
    if frontend.get("url") != (
        f"https://github.com/AdguardTeam/AdGuardHome/releases/download/{tag}/"
        "AdGuardHome_frontend.tar.gz"
    ):
        raise ResolutionError("AdGuardHome frontend URL is not the exact official asset")
    require_sha256(source.get("sha256", ""), "AdGuardHome source")
    require_sha256(frontend.get("sha256", ""), "AdGuardHome frontend")

    for contract in geodata_contracts:
        name = contract["id"]
        repo = contract["repository"]
        asset = contract["release_asset"]
        entry = artifacts[name]
        tag = entry.get("tag", "")
        policy_is_valid = entry.get("policy") in {
            "latest-stable",
            "exact-override",
        }
        if not policy_is_valid or not re.fullmatch(r"[A-Za-z0-9._-]+", tag):
            raise ResolutionError(f"{name} source-lock policy/tag is invalid")
        release_root = f"https://github.com/{repo}/releases/download/{tag}"
        if entry.get("url") != f"{release_root}/{asset}":
            raise ResolutionError(f"{name} URL is not the exact {repo} release asset")
        require_sha256(entry.get("sha256", ""), f"{name} payload")


def validate_source_overlays(value: Any, repo_root: pathlib.Path) -> None:
    overlay_contracts = load_source_overlay_contracts(repo_root)
    if not isinstance(value, dict):
        raise ResolutionError("source-lock source_overlays entry must be an object")
    expected_overlay_ids = {contract["id"] for contract in overlay_contracts}
    if set(value) != expected_overlay_ids:
        raise ResolutionError("source-lock overlay repository set differs from the contract")
    for contract in overlay_contracts:
        identifier = contract["id"]
        entry = value[identifier]
        expected = {"url", "requested_ref", "resolved_ref", "commit", "mappings"}
        if any(mapping["kind"] == "recipe-source" for mapping in contract["mappings"]):
            expected.add("security_content_sha256")
        if not isinstance(entry, dict) or set(entry) != expected:
            raise ResolutionError(f"source overlay {identifier} has invalid lock fields")
        if "security_content_sha256" in expected:
            require_sha256(entry["security_content_sha256"], f"source overlay {identifier} content")
        if entry["url"] != contract["url"]:
            raise ResolutionError(f"source overlay {identifier} repository differs")
        if entry["requested_ref"] != contract["requested_ref"]:
            raise ResolutionError(f"source overlay {identifier} ref differs")
        if not isinstance(entry["resolved_ref"], str) or not entry[
            "resolved_ref"
        ].startswith("refs/"):
            raise ResolutionError(f"source overlay {identifier} resolved ref is invalid")
        require_sha1(entry["commit"], f"source overlay {identifier} commit")
        if entry["mappings"] != contract["mappings"]:
            raise ResolutionError(f"source overlay {identifier} mappings differ")


def validate_locked_feeds(value: Any, repo_root: pathlib.Path) -> None:
    if not isinstance(value, dict) or not value:
        raise ResolutionError("source-lock contains no feeds")

    custom_specs = parse_feeds(
        (repo_root / "feeds.custom.conf").read_text(encoding="utf-8"),
        "feeds.custom.conf",
    )
    expected_custom = {
        spec["name"]: (order, spec) for order, spec in enumerate(custom_specs)
    }
    locked_custom: set[str] = set()
    seen_orders: dict[str, set[int]] = {"custom": set(), "default": set()}
    expected_fields = {
        "type",
        "url",
        "requested_ref",
        "resolved_ref",
        "commit",
        "origin",
        "order",
    }

    for name, feed in value.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            raise ResolutionError(f"invalid locked feed name: {name!r}")
        if not isinstance(feed, dict) or set(feed) != expected_fields:
            raise ResolutionError(f"feed {name} has invalid lock fields")
        if feed["type"] not in {"src-git", "src-git-full"}:
            raise ResolutionError(f"feed {name} has unsupported type")
        if not isinstance(feed["url"], str) or not feed["url"].startswith("https://"):
            raise ResolutionError(f"feed {name} has an invalid URL")
        if not isinstance(feed["requested_ref"], str) or not feed["requested_ref"]:
            raise ResolutionError(f"feed {name} has an invalid requested ref")
        resolved_ref = feed["resolved_ref"]
        if not isinstance(resolved_ref, str) or not (
            resolved_ref.startswith("refs/") or SHA1_RE.fullmatch(resolved_ref)
        ):
            raise ResolutionError(f"feed {name} has an invalid resolved ref")
        require_sha1(feed["commit"], f"feed {name} commit")
        origin = feed["origin"]
        order = feed["order"]
        if (
            origin not in seen_orders
            or isinstance(order, bool)
            or not isinstance(order, int)
            or order < 0
        ):
            raise ResolutionError(f"feed {name} has invalid origin/order")
        if order in seen_orders[origin]:
            raise ResolutionError(f"feed origin {origin} reuses order {order}")
        seen_orders[origin].add(order)

        if name in expected_custom:
            expected_order, expected = expected_custom[name]
            for field, wanted in (
                ("type", expected["type"]),
                ("url", expected["url"]),
                ("requested_ref", expected["requested_ref"]),
                ("origin", "custom"),
                ("order", expected_order),
            ):
                if feed[field] != wanted:
                    raise ResolutionError(
                        f"custom feed {name} {field} differs from feeds.custom.conf"
                    )
            locked_custom.add(name)
        elif origin != "default":
            raise ResolutionError(f"source-lock contains undeclared custom feed {name}")

    missing_custom = sorted(set(expected_custom) - locked_custom)
    if missing_custom:
        raise ResolutionError(
            "source-lock misses custom feeds: " + ", ".join(missing_custom)
        )


def ordered_locked_feeds(lock: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    feeds = lock["feeds"]
    return sorted(
        feeds.items(),
        key=lambda item: (
            0 if item[1]["origin"] == "custom" else 1,
            item[1]["order"],
            item[0],
        ),
    )


def render_locked_feeds(lock: dict[str, Any]) -> str:
    lines = ["# Generated from source-lock.json; every feed is immutable."]
    lines.extend(
        f"{feed['type']} {name} {feed['url']}^{feed['commit']}"
        for name, feed in ordered_locked_feeds(lock)
    )
    return "\n".join(lines) + "\n"


def render_source_overlay_manifest(lock: dict[str, Any]) -> str:
    lines: list[str] = []
    for identifier in sorted(lock["source_overlays"]):
        entry = lock["source_overlays"][identifier]
        lines.append(
            "\t".join(("R", identifier, entry["url"], entry["commit"]))
        )
        lines.extend(
            "\t".join(
                (
                    "M",
                    identifier,
                    mapping["kind"],
                    mapping["source"],
                    mapping["target"],
                    json.dumps({key: mapping[key] for key in ("patch_policy", "recipe_contract")},
                               separators=(",", ":"), sort_keys=True)
                    if mapping["kind"] == "recipe-source" else "",
                )
            ).rstrip("\t")
            for mapping in entry["mappings"]
        )
    return "\n".join(lines) + "\n"


def locked_profile(lock: dict[str, Any], profile: str) -> dict[str, Any]:
    entry = lock["profiles"].get(profile)
    if not isinstance(entry, dict):
        raise ResolutionError(f"profile {profile} is absent from source-lock")
    return entry


def locked_profile_string(
    lock: dict[str, Any], profile: str, field: str
) -> str:
    value = locked_profile(lock, profile).get(field)
    if not isinstance(value, str) or not value:
        raise ResolutionError(f"profile {profile} has no locked {field}")
    return value


def locked_bbr_port(lock: dict[str, Any], profile: str) -> dict[str, Any]:
    series = locked_profile_string(lock, profile, "kernel_series")
    bbr = lock["kernel_features"]["bbr3"]
    if bbr["profile_kernel_series"].get(profile) != series:
        raise ResolutionError(
            f"profile and BBRv3 kernel series disagree in source-lock: {profile}"
        )
    port = bbr["ports"].get(series)
    if not isinstance(port, dict):
        raise ResolutionError(f"source-lock has no BBR selection for kernel {series}")
    return port


def render_profile_kernel_plan(lock: dict[str, Any], profile: str) -> str:
    """Render the fixed-order kernel/BBR plan consumed by shell orchestration."""

    entry = locked_profile(lock, profile)
    port = locked_bbr_port(lock, profile)
    values = (
        entry["kernel_channel"],
        entry["kernel_series"],
        entry["kernel_version"],
        entry["kernel_source_sha256"],
        entry["kernel_target"],
        port["provider"],
        port.get("origin_url", ""),
        port.get("origin_ref", ""),
        port.get("origin_commit", ""),
        port.get("install_directory", ""),
    )
    if any(not isinstance(value, str) or "\n" in value for value in values):
        raise ResolutionError(f"source-lock kernel plan is unsafe for profile {profile}")
    return "\n".join(values) + "\n"


def render_bbr_patch_plan(lock: dict[str, Any], profile: str) -> str:
    port = locked_bbr_port(lock, profile)
    lines: list[str] = []
    for patch in port.get("patches", []):
        values = (
            str(patch["order"]),
            patch["artifact_path"],
            patch["sha256"],
            patch["origin_path"],
            patch["raw_url"],
            patch["install_name"],
        )
        if any("\t" in value or "\n" in value for value in values):
            raise ResolutionError(
                f"source-lock BBRv3 patch plan is unsafe for profile {profile}"
            )
        lines.append("\t".join(values))
    return "\n".join(lines) + "\n"


def materialized_bbr_patch_paths(
    lock_path: pathlib.Path, kernel_version: str
) -> tuple[pathlib.Path, ...]:
    """Validate and return the frozen patch files for one exact Linux version."""

    lock_path = lock_path.resolve()
    lock = load_lock(lock_path)
    matching = [
        (series, port)
        for series, port in lock["kernel_features"]["bbr3"]["ports"].items()
        if port.get("version") == kernel_version
    ]
    if len(matching) != 1:
        raise ResolutionError(
            f"expected one BBRv3 port for Linux {kernel_version}, found {len(matching)}"
        )
    series, port = matching[0]
    if port["provider"] == IN_TREE_BBR:
        return ()
    paths: list[pathlib.Path] = []
    for patch in port["patches"]:
        relative = safe_artifact_path(patch["artifact_path"], series)
        path = lock_path.parent.joinpath(*relative.parts).resolve()
        try:
            path.relative_to(lock_path.parent)
        except ValueError as exc:
            raise ResolutionError(f"materialized BBRv3 path escapes lock: {relative}") from exc
        if not path.is_file():
            raise ResolutionError(f"materialized BBRv3 patch is missing: {relative}")
        payload = path.read_bytes()
        actual = hashlib.sha256(payload).hexdigest()
        if actual != patch["sha256"]:
            raise ResolutionError(f"materialized BBRv3 patch hash differs: {relative}")
        try:
            inspect_patch(payload)
        except KernelPatchError as exc:
            raise ResolutionError(
                f"materialized BBRv3 patch is invalid {relative}: {exc}"
            ) from exc
        paths.append(path)
    return tuple(paths)


def render_lock_summary(lock: dict[str, Any]) -> str:
    lines = [f"OpenWrt: {lock['openwrt']['commit']}"]
    lines.append(
        "Source overlays: "
        + ", ".join(
            f"{name}@{entry['commit']}"
            for name, entry in sorted(lock["source_overlays"].items())
        )
    )
    lines.extend(
        f"Feed {name}: {feed['commit']}"
        for name, feed in ordered_locked_feeds(lock)
    )
    lines.extend(
        f"Artifact {name}: {artifact.get('version', artifact.get('tag'))}"
        + (f" (observe only; latest {artifact['latest_version']})" if artifact.get("policy") in {"observe-stable", "observe-index-stable"}
           else f" (newer release {artifact['latest_version']} needs major-line review)"
           if artifact.get("latest_version") and artifact["latest_version"] != artifact.get("version") else "")
        for name, artifact in sorted(lock["upstream_artifacts"].items())
    )
    lines.extend(
        f"{profile}: Linux {locked_profile_string(lock, profile, 'kernel_version')} "
        f"({locked_profile_string(lock, profile, 'kernel_channel')})"
        for profile in sorted(lock["profiles"])
    )
    lines.extend(
        (f"BBR {series}: in-tree (no matching trusted BBRv3 port)"
         if port["provider"] == IN_TREE_BBR
         else f"BBRv3 {series}: {port['provider']}@{port['origin_commit']}")
        for series, port in sorted(
            lock["kernel_features"]["bbr3"]["ports"].items()
        )
    )
    return "\n".join(lines) + "\n"


def validate_lock(
    lock: dict[str, Any], repo_root: pathlib.Path | None = None
) -> None:
    if repo_root is None:
        repo_root = pathlib.Path(__file__).resolve().parent.parent
    geodata_contracts = load_geodata_contracts(repo_root)
    expected_fields = {
        "schema",
        "resolved_at",
        "repository_commit",
        "openwrt",
        "feeds",
        "source_overlays",
        "upstream_artifacts",
        "profiles",
        "kernel_features",
        "profile_digests",
        "patch_digest",
    }
    if set(lock) != expected_fields:
        raise ResolutionError(f"source-lock fields differ from schema {SOURCE_LOCK_SCHEMA}")
    if lock.get("schema") != SOURCE_LOCK_SCHEMA:
        raise ResolutionError(f"source-lock schema must be {SOURCE_LOCK_SCHEMA}")
    require_sha1(lock.get("repository_commit", ""), "repository commit")
    require_sha1(lock.get("openwrt", {}).get("commit", ""), "OpenWrt commit")
    validate_locked_feeds(lock.get("feeds"), repo_root)
    validate_source_overlays(lock.get("source_overlays"), repo_root)
    validate_upstream_artifacts(lock.get("upstream_artifacts"), geodata_contracts,
                                load_source_upstreams(repo_root))
    profiles = lock.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise ResolutionError("source-lock contains no profiles")
    profile_digests = lock.get("profile_digests")
    if not isinstance(profile_digests, dict) or set(profile_digests) != set(profiles):
        raise ResolutionError("source-lock profile digests differ from profiles")
    profile_fields = {
        "kernel_target",
        "kernel_channel",
        "kernel_series",
        "kernel_version",
        "kernel_source_sha256",
        "target_check_regex",
        "image_pattern",
    }
    for name, entry in profiles.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
            raise ResolutionError(f"invalid source-lock profile name: {name!r}")
        if not isinstance(entry, dict) or set(entry) != profile_fields:
            raise ResolutionError(f"source-lock profile fields are invalid for {name}")
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+", entry.get("kernel_target", "")):
            raise ResolutionError(f"invalid kernel target for profile {name}")
        if entry.get("kernel_channel") not in {"stable", "testing"}:
            raise ResolutionError(f"invalid kernel channel for profile {name}")
        series = entry.get("kernel_series", "")
        version = entry.get("kernel_version", "")
        if not re.fullmatch(r"[0-9]+\.[0-9]+", series):
            raise ResolutionError(f"invalid kernel series for profile {name}")
        if not re.fullmatch(rf"{re.escape(series)}\.[0-9]+", version):
            raise ResolutionError(f"invalid kernel version for profile {name}")
        require_sha256(
            entry.get("kernel_source_sha256", ""),
            f"profile {name} kernel source",
        )
        for field in ("target_check_regex", "image_pattern"):
            if not isinstance(entry.get(field), str) or not entry[field]:
                raise ResolutionError(f"profile {name} has invalid {field}")
    for name, value in profile_digests.items():
        require_sha256(value, f"profile {name} digest")
    require_sha256(lock.get("patch_digest", ""), "patch digest")

    bbr = lock.get("kernel_features", {}).get("bbr3", {})
    ports = bbr.get("ports")
    if not isinstance(ports, dict) or not ports:
        raise ResolutionError("source-lock contains no BBR selections")
    bbr_policy = None
    for kernel_series, port in ports.items():
        if not re.fullmatch(r"[0-9]+\.[0-9]+", kernel_series):
            raise ResolutionError(f"invalid locked BBRv3 series: {kernel_series}")
        if not isinstance(port, dict):
            raise ResolutionError(f"invalid BBRv3 port for {kernel_series}")
        if port.get("provider") == IN_TREE_BBR:
            checked = port.get("checked_providers")
            if (
                set(port) != {"provider", "version", "source_sha256", "checked_providers"}
                or not isinstance(checked, list) or not checked
            ):
                raise ResolutionError(f"in-tree BBR has no provider absence evidence for {kernel_series}")
            for item in checked:
                if not isinstance(item, dict) or set(item) != {"name", "url", "ref", "commit", "path"}:
                    raise ResolutionError(f"invalid BBR provider absence evidence for {kernel_series}")
                require_sha1(item["commit"], f"BBR provider lookup commit for {kernel_series}")
            if bbr_policy is None:
                bbr_policy = load_bbr_policy(repo_root)
            expected = [
                bbr_provider_lookup(provider, kernel_series)
                for provider in bbr_policy["providers"]
            ]
            sources = [{key: value for key, value in item.items() if key != "commit"} for item in checked]
            if sources != expected:
                raise ResolutionError(f"BBR provider absence evidence differs from policy for {kernel_series}")
            continue
        origin_url = port.get("origin_url", "")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", port.get("provider", "")):
            raise ResolutionError(f"invalid BBRv3 provider for {kernel_series}")
        if not isinstance(port.get("origin_ref"), str) or not port["origin_ref"]:
            raise ResolutionError(f"missing BBRv3 provider ref for {kernel_series}")
        origin_commit = require_sha1(
            port.get("origin_commit", ""), f"BBRv3 {kernel_series} provider commit"
        )
        repository_location(origin_url)
        install_directory = port.get("install_directory", "")
        if not re.fullmatch(
            rf"(?:hack|backport)-{re.escape(kernel_series)}", install_directory
        ):
            raise ResolutionError(
                f"invalid BBRv3 install directory for {kernel_series}: {install_directory}"
            )
        patches = port.get("patches")
        if not isinstance(patches, list) or not patches:
            raise ResolutionError(f"BBRv3 port {kernel_series} contains no patches")
        if [patch.get("order") for patch in patches if isinstance(patch, dict)] != list(
            range(1, len(patches) + 1)
        ):
            raise ResolutionError(f"BBRv3 patch order is invalid for {kernel_series}")
        artifact_paths: set[str] = set()
        install_names: set[str] = set()
        for patch in patches:
            if not isinstance(patch, dict):
                raise ResolutionError(f"invalid BBRv3 patch entry for {kernel_series}")
            origin_path = patch.get("origin_path", "")
            if not isinstance(origin_path, str):
                raise ResolutionError(f"unsafe BBRv3 origin path: {origin_path!r}")
            origin_parts = pathlib.PurePosixPath(origin_path)
            if origin_parts.is_absolute() or ".." in origin_parts.parts:
                raise ResolutionError(f"unsafe BBRv3 origin path: {origin_path!r}")
            expected_url = repository_raw_url(origin_url, origin_commit, origin_path)
            if patch.get("raw_url") != expected_url:
                raise ResolutionError(
                    f"BBRv3 immutable URL mismatch for {kernel_series}/{origin_path}"
                )
            require_sha256(
                patch.get("sha256", ""), f"BBRv3 {kernel_series}/{origin_path}"
            )
            if "origin_sha256" in patch:
                require_sha256(patch["origin_sha256"], f"BBRv3 origin {origin_path}")
            artifact_path = patch.get("artifact_path", "")
            safe_artifact_path(artifact_path, kernel_series)
            if artifact_path in artifact_paths:
                raise ResolutionError(f"duplicate BBRv3 artifact path: {artifact_path}")
            artifact_paths.add(artifact_path)
            install_name = patch.get("install_name", "")
            if not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]*\.patch", install_name
            ):
                raise ResolutionError(f"unsafe BBRv3 install name: {install_name!r}")
            if install_name in install_names:
                raise ResolutionError(f"duplicate BBRv3 install name: {install_name}")
            install_names.add(install_name)

    algorithm = bbr.get("algorithm")
    if any(port["provider"] != IN_TREE_BBR for port in ports.values()):
        if (
            not isinstance(algorithm, dict) or algorithm.get("requested_ref") != "v3"
            or algorithm.get("module_version") != 3 or algorithm.get("runtime_name") != "bbr"
        ):
            raise ResolutionError("source-lock BBRv3 algorithm identity is invalid")
        require_sha1(algorithm.get("commit", ""), "BBRv3 algorithm HEAD")
    elif algorithm is not None:
        raise ResolutionError("source-lock specifies a BBRv3 algorithm with no selected port")

    profile_kernel_series = bbr.get("profile_kernel_series")
    if not isinstance(profile_kernel_series, dict) or not profile_kernel_series:
        raise ResolutionError("source-lock contains no BBRv3 profile mapping")
    for profile, kernel_series in profile_kernel_series.items():
        profile_entry = lock.get("profiles", {}).get(profile, {})
        if kernel_series not in ports or profile_entry.get("kernel_series") != kernel_series:
            raise ResolutionError(
                f"BBRv3 profile/kernel mapping differs for {profile}: {kernel_series}"
            )
        port = ports[kernel_series]
        if (
            port.get("version") != profile_entry.get("kernel_version")
            or port.get("source_sha256")
            != profile_entry.get("kernel_source_sha256")
        ):
            raise ResolutionError(
                f"BBRv3 port/kernel metadata differs for profile {profile}"
            )
    if set(profile_kernel_series) != set(profiles):
        raise ResolutionError("BBRv3 profile mapping differs from locked profiles")


def collect_action_refs(
    workflow_paths: Iterable[pathlib.Path],
) -> dict[str, str]:
    observed: dict[str, str] = {}
    for workflow_path in workflow_paths:
        try:
            lines = workflow_path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise ResolutionError(f"cannot read workflow {workflow_path}: {exc}") from exc
        for line_no, line in enumerate(lines, start=1):
            match = ACTION_USE_RE.match(line)
            if not match:
                continue
            name, ref = match.groups()
            if name.startswith("./") or name.startswith("docker://"):
                continue
            if not re.fullmatch(r"actions/[A-Za-z0-9_.-]+", name):
                raise ResolutionError(
                    f"{workflow_path}:{line_no}: only official actions/* are allowed, got {name}"
                )
            if ref != "main":
                raise ResolutionError(
                    f"{workflow_path}:{line_no}: action {name} must track main, got {ref}"
                )
            previous = observed.get(name)
            if previous is not None and previous != ref:
                raise ResolutionError(
                    f"{workflow_path}:{line_no}: action {name} uses inconsistent refs"
                )
            observed[name] = ref

    if not observed:
        raise ResolutionError("workflows contain no reusable official actions")
    return dict(sorted(observed.items()))


def validate_action_refs(workflow_paths: Iterable[pathlib.Path]) -> None:
    collect_action_refs(workflow_paths)


def resolve(
    repo_root: pathlib.Path,
    profiles: list[str],
    kernel_channel: str | None = None,
) -> dict[str, Any]:
    if not profiles:
        raise ResolutionError("at least one profile is required")
    if len(profiles) != len(set(profiles)):
        raise ResolutionError("profile list contains duplicates")
    selection = kernel_channel or "latest"
    if selection not in {*CHANNEL_VARIABLES, "latest"}:
        raise ResolutionError(f"unsupported kernel channel: {selection!r}")
    validate_action_refs(sorted((repo_root / ".github/workflows").glob("*.yml")))

    geodata_contracts = load_geodata_contracts(repo_root)
    environments = {profile: merged_profile_env(repo_root, profile) for profile in profiles}
    repo_urls = {env["REPO_URL"] for env in environments.values()}
    repo_refs = {env["REPO_REF"] for env in environments.values()}
    if len(repo_urls) != 1 or len(repo_refs) != 1:
        raise ResolutionError("all maintained profiles must share one OpenWrt source/ref")
    openwrt_url = next(iter(repo_urls))
    openwrt_ref = next(iter(repo_refs))
    openwrt = resolve_git_ref(openwrt_url, openwrt_ref)

    default_feeds_text = download_text(
        repository_raw_url(openwrt_url, openwrt["commit"], "feeds.conf.default")
    )
    feed_specs = parse_feeds(default_feeds_text, "locked feeds.conf.default")
    custom_specs = parse_feeds(
        (repo_root / "feeds.custom.conf").read_text(encoding="utf-8"),
        "feeds.custom.conf",
    )
    feeds: dict[str, Any] = {}
    # A same-name custom feed is an explicit replacement for the corresponding
    # Lean default. Package-level conflicts remain governed by providers.tsv.
    for origin, order, spec in merge_feed_specs(custom_specs, feed_specs):
        name = spec["name"]
        resolved = resolve_git_ref(spec["url"], spec["requested_ref"])
        resolved["type"] = spec["type"]
        resolved["origin"] = origin
        resolved["order"] = order
        feeds[name] = resolved

    source_overlays: dict[str, Any] = {}
    for contract in load_source_overlay_contracts(repo_root):
        identifier = contract["id"]
        resolved = resolve_git_ref(contract["url"], contract["requested_ref"])
        if any(mapping["kind"] == "recipe-source" for mapping in contract["mappings"]):
            blobs = github_tree_blobs(resolved["url"], resolved["commit"])
            overlay_files = set(blobs)
            resolved["security_content_sha256"] = recipe_source_digest(contract["mappings"], blobs)
        else:
            overlay_files = repository_tree_files(resolved["url"], resolved["commit"])
        missing_sources = []
        for mapping in contract["mappings"]:
            source = mapping["source"]
            if mapping["kind"] == "file":
                exists = source in overlay_files
            else:
                exists = any(path.startswith(source + "/") for path in overlay_files)
            if not exists:
                missing_sources.append(source)
        if missing_sources:
            raise ResolutionError(
                f"source overlay {identifier} misses declared paths: "
                + ", ".join(missing_sources)
            )
        resolved["mappings"] = contract["mappings"]
        source_overlays[identifier] = resolved

    profile_entries: dict[str, Any] = {}
    profile_kernel_series: dict[str, str] = {}
    ports: dict[str, Any] = {}
    kernel_versions: dict[str, dict[str, str]] = {}
    bbr_policy = load_bbr_policy(repo_root)
    provider_snapshots: dict[tuple[str, str], tuple[dict[str, Any], set[str]]] = {}
    port_candidates: dict[str, Any] = {}
    for profile, env in environments.items():
        target = env["KERNEL_TARGET"]
        makefile = download_text(
            repository_raw_url(
                openwrt_url, openwrt["commit"], f"target/linux/{target}/Makefile"
            )
        )
        try:
            candidates = channel_candidates(makefile, selection)
        except KernelSelectionError as exc:
            raise ResolutionError(f"profile {profile}: {exc}") from exc
        selected_kernel_channel, kernel_series = candidates[0]
        if kernel_series not in port_candidates:
            port_candidates[kernel_series] = resolve_bbr_port(
                bbr_policy, kernel_series, provider_snapshots
            )
        port = port_candidates[kernel_series]
        if port["provider"] == IN_TREE_BBR:
            checked = ", ".join(f"{item['name']}@{item['commit']}" for item in port["checked_providers"])
            print(f"{profile}: {selected_kernel_channel} {kernel_series} uses in-tree BBR: "
                  f"no matching trusted port in {checked}", file=sys.stderr)
        if kernel_series not in kernel_versions:
            kernel_metadata = download_text(
                repository_raw_url(
                    openwrt_url,
                    openwrt["commit"],
                    f"include/kernel-{kernel_series}",
                )
            )
            try:
                kernel_version, source_sha256 = exact_version_and_hash(
                    kernel_metadata, kernel_series
                )
            except KernelSelectionError as exc:
                raise ResolutionError(f"profile {profile}: {exc}") from exc
            kernel_versions[kernel_series] = {
                "version": kernel_version,
                "source_sha256": source_sha256,
            }
        profile_kernel_series[profile] = kernel_series
        profile_entries[profile] = {
            "kernel_target": target,
            "kernel_channel": selected_kernel_channel,
            "kernel_series": kernel_series,
            "kernel_version": kernel_versions[kernel_series]["version"],
            "kernel_source_sha256": kernel_versions[kernel_series]["source_sha256"],
            "target_check_regex": env["TARGET_CHECK_REGEX"],
            "image_pattern": env["IMAGE_PATTERN"],
        }
        if kernel_series not in ports:
            ports[kernel_series] = port | kernel_versions[kernel_series]

    bbr_algorithm = (
        resolve_bbr_algorithm(bbr_policy)
        if any(port["provider"] != IN_TREE_BBR for port in ports.values()) else None
    )
    profile_digests = {
        profile: profile_digest(repo_root, profile) for profile in profiles
    }
    patch_digest = tree_digest([repo_root / "patchsets"], repo_root)
    geodata_artifacts = {
        contract["id"]: resolve_geodata(
            repo=contract["repository"],
            asset_name=contract["release_asset"],
            override_env=contract["override_env"],
        )
        for contract in geodata_contracts
    }

    repository_commit = require_sha1(
        run("git", "rev-parse", "HEAD", cwd=repo_root).strip(), "repository commit"
    )
    lock: dict[str, Any] = {
        "schema": SOURCE_LOCK_SCHEMA,
        "resolved_at": dt.datetime.now(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "repository_commit": repository_commit,
        "openwrt": openwrt,
        "feeds": dict(sorted(feeds.items())),
        "source_overlays": dict(sorted(source_overlays.items())),
        "upstream_artifacts": {
            "haproxy": resolve_haproxy(),
            "adguardhome": resolve_adguardhome(),
            **geodata_artifacts,
            **{name: resolve_canonical_source(policy) for name, policy in load_source_upstreams(repo_root).items()},
        },
        "profiles": profile_entries,
        "kernel_features": {
            "bbr3": {
                "algorithm": bbr_algorithm,
                "profile_kernel_series": profile_kernel_series,
                "ports": ports,
            }
        },
        "profile_digests": profile_digests,
        "patch_digest": patch_digest,
    }
    validate_lock(lock, repo_root)
    return lock


def read_lock(path: pathlib.Path) -> dict[str, Any]:
    """Read immutable historical evidence without asserting today's recipe set."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResolutionError(f"cannot read source lock {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ResolutionError(f"source lock {path} is not a JSON object")
    return value


def load_lock(path: pathlib.Path) -> dict[str, Any]:
    value = read_lock(path)
    validate_lock(value)
    return value


def historical_projection(path: pathlib.Path) -> dict[str, Any]:
    lock = read_lock(path)
    # Old Releases remain valid baseline evidence even after an intentional
    # policy change. Never apply historical inputs to a new build.
    if lock.get("schema") != SOURCE_LOCK_SCHEMA or not all(
        isinstance(lock.get(key), dict) for key in
        ("openwrt", "feeds", "source_overlays", "upstream_artifacts", "profiles", "kernel_features")
    ):
        raise ResolutionError("historical Release lock has an unsupported shape")
    return update_compatibility_projection(lock)


def parse_profiles(raw: str) -> list[str]:
    return [value for value in re.split(r"[\s,]+", raw.strip()) if value]


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(
            "Usage: source_lock.py resolve <profiles> <output> [kernel-channel] | "
            "materialize <lock> <output-dir> | digest <lock> | "
            "compare <old> <new> | update-impact <baseline> <current> | "
            "update-projection <lock> | "
            "list-feeds <lock> | "
            "render-feeds <lock> <output> | overlay-manifest <lock> | "
            "repository-commit <lock> | kernel-versions <lock> | "
            "profile-names <lock> | "
            "profile-kernel-plan <lock> <profile> | "
            "bbr-patch-plan <lock> <profile> | "
            "materialized-bbr-paths <lock> <kernel-version> | "
            "openwrt-source <lock> | summary <lock> | "
            "validate-actions <workflow>...",
            file=sys.stderr,
        )
        return 2
    command = argv[1]
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    if command == "resolve" and len(argv) in {4, 5}:
        channel = argv[4] if len(argv) == 5 else None
        lock = resolve(repo_root, parse_profiles(argv[2]), channel)
        output = pathlib.Path(argv[3])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(lock, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(lock_digest(lock))
        return 0
    if command == "materialize" and len(argv) == 4:
        lock = load_lock(pathlib.Path(argv[2]))
        count = materialize_bbr_patches(lock, pathlib.Path(argv[3]))
        print(f"Materialized {count} locked BBRv3 patch(es).")
        return 0
    if command == "digest" and len(argv) == 3:
        print(lock_digest(load_lock(pathlib.Path(argv[2]))))
        return 0
    if command == "compare" and len(argv) == 4:
        old = load_lock(pathlib.Path(argv[2]))
        new = load_lock(pathlib.Path(argv[3]))
        old_digest = lock_digest(old)
        new_digest = lock_digest(new)
        if old_digest == new_digest:
            print(f"unchanged {old_digest}")
            return 0
        print(f"changed {old_digest} -> {new_digest}")
        return 1
    if command == "update-projection" and len(argv) == 3:
        projection = historical_projection(pathlib.Path(argv[2]))
        print(json.dumps(projection, sort_keys=True, ensure_ascii=False, indent=2))
        return 0
    if command == "update-impact" and len(argv) == 4:
        impact = update_impact(
            load_lock(pathlib.Path(argv[2])), load_lock(pathlib.Path(argv[3]))
        )
        print(json.dumps(impact, sort_keys=True, ensure_ascii=False, indent=2))
        return 0
    if command == "list-feeds" and len(argv) == 3:
        lock = load_lock(pathlib.Path(argv[2]))
        print("\n".join(name for name, _ in ordered_locked_feeds(lock)))
        return 0
    if command == "render-feeds" and len(argv) == 4:
        lock = load_lock(pathlib.Path(argv[2]))
        output = pathlib.Path(argv[3])
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.name}.source-lock-{os.getpid()}")
        temporary.write_text(render_locked_feeds(lock), encoding="utf-8", newline="\n")
        os.replace(temporary, output)
        return 0
    if command == "overlay-manifest" and len(argv) == 3:
        lock = load_lock(pathlib.Path(argv[2]))
        print(render_source_overlay_manifest(lock), end="")
        return 0
    if command == "repository-commit" and len(argv) == 3:
        print(load_lock(pathlib.Path(argv[2]))["repository_commit"])
        return 0
    if command == "kernel-versions" and len(argv) == 3:
        lock = load_lock(pathlib.Path(argv[2]))
        print(
            "\n".join(
                sorted(
                    {
                        locked_profile_string(lock, profile, "kernel_version")
                        for profile in lock["profiles"]
                    }
                )
            )
        )
        return 0
    if command == "profile-names" and len(argv) == 3:
        print("\n".join(sorted(load_lock(pathlib.Path(argv[2]))["profiles"])))
        return 0
    if command == "profile-kernel-plan" and len(argv) == 4:
        print(
            render_profile_kernel_plan(load_lock(pathlib.Path(argv[2])), argv[3]),
            end="",
        )
        return 0
    if command == "bbr-patch-plan" and len(argv) == 4:
        print(
            render_bbr_patch_plan(load_lock(pathlib.Path(argv[2])), argv[3]),
            end="",
        )
        return 0
    if command == "materialized-bbr-paths" and len(argv) == 4:
        print(
            "\n".join(
                str(path)
                for path in materialized_bbr_patch_paths(
                    pathlib.Path(argv[2]), argv[3]
                )
            )
        )
        return 0
    if command == "openwrt-source" and len(argv) == 3:
        entry = load_lock(pathlib.Path(argv[2]))["openwrt"]
        url = entry.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ResolutionError("source-lock OpenWrt URL is invalid")
        print(f"{url}\n{entry['commit']}")
        return 0
    if command == "summary" and len(argv) == 3:
        print(render_lock_summary(load_lock(pathlib.Path(argv[2]))), end="")
        return 0
    if command == "validate-actions" and len(argv) >= 3:
        validate_action_refs(pathlib.Path(value) for value in argv[2:])
        print("Official actions/*@main validation passed.")
        return 0
    print("invalid source-lock command or arguments", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except ResolutionError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        raise SystemExit(1)
