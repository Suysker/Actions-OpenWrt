#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

python3 - "$repo_root" <<'PY'
import importlib.util
import hashlib
import json
import pathlib
import sys
import tempfile

root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root / "scripts"))
sys.path.insert(0, str(root / "tests"))
from source_lock_fixtures import current_source_overlays

spec = importlib.util.spec_from_file_location("source_lock", root / "scripts/source_lock.py")
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(module)
fixtures = root / "tests/fixtures/source-lock"

# Resolution consumes published metadata, not a second copy of every payload.
from unittest import mock
with mock.patch.dict(module.os.environ, {}, clear=True), \
     mock.patch.object(module, "download_sha256", side_effect=AssertionError("duplicate payload download")), \
     mock.patch.object(module, "download_text", side_effect=[
         (fixtures / "haproxy-index.html").read_text(),
         (fixtures / "haproxy-releases.json").read_text(),
     ]):
    resolved = module.resolve_haproxy()
    assert resolved["version"] == "3.4.2"
    assert resolved["sha256"] == "c" * 64

# A newly opened even branch is not stable until its first release.
haproxy_index = (fixtures / "haproxy-index.html").read_text()
haproxy_index += '<a href="3.6/">3.6</a>'
haproxy_stable = (fixtures / "haproxy-releases.json").read_text()
haproxy_devel = {
    "branch": "3.6",
    "latest_release": "3.6-dev0",
    "releases": {
        "3.6-dev0": {"file": "devel/haproxy-3.6-dev0.tar.gz", "sha256": "a" * 64},
    },
}
with mock.patch.dict(module.os.environ, {}, clear=True), \
     mock.patch.object(module, "download_text", side_effect=[
         haproxy_index, json.dumps(haproxy_devel), haproxy_stable,
     ]) as download:
    assert module.resolve_haproxy()["version"] == "3.4.2"
    assert [call.args[0] for call in download.call_args_list] == [
        "https://www.haproxy.org/download/",
        "https://www.haproxy.org/download/3.6/src/releases.json",
        "https://www.haproxy.org/download/3.4/src/releases.json",
    ]

haproxy_promoted = json.loads(json.dumps(haproxy_devel))
haproxy_promoted["latest_release"] = "3.6.0"
haproxy_promoted["releases"]["3.6.0"] = {
    "file": "haproxy-3.6.0.tar.gz", "sha256": "b" * 64,
}
with mock.patch.dict(module.os.environ, {}, clear=True), \
     mock.patch.object(module, "download_text", side_effect=[
         haproxy_index, json.dumps(haproxy_promoted),
     ]) as download:
    assert module.resolve_haproxy()["version"] == "3.6.0"
    assert download.call_count == 2

haproxy_corrupt = json.loads(json.dumps(haproxy_devel))
haproxy_corrupt["releases"]["3.6-dev0"]["sha256"] = "invalid"
for unavailable in (
    module.ResolutionError("HAProxy upstream unavailable"),
    "{invalid json",
    json.dumps({"branch": "3.6", "releases": {}}),
    json.dumps(haproxy_corrupt),
    json.dumps({"branch": "3.4", "releases": haproxy_devel["releases"]}),
):
    with mock.patch.dict(module.os.environ, {}, clear=True), \
         mock.patch.object(module, "download_text", side_effect=[
             haproxy_index, unavailable, haproxy_stable,
         ]) as download:
        try:
            module.resolve_haproxy()
        except module.ResolutionError:
            pass
        else:
            raise AssertionError("invalid higher branch metadata was silently bypassed")
        assert download.call_count == 2

with mock.patch.dict(module.os.environ, {"HAPROXY_VERSION": "3.4.1"}, clear=True), \
     mock.patch.object(module, "download_text", return_value=haproxy_stable) as download:
    assert module.resolve_haproxy()["version"] == "3.4.1"
    download.assert_called_once_with("https://www.haproxy.org/download/3.4/src/releases.json")

with mock.patch.dict(module.os.environ, {"HAPROXY_VERSION": "3.6.0"}, clear=True), \
     mock.patch.object(module, "download_text", return_value=json.dumps(haproxy_devel)) as download:
    try:
        module.resolve_haproxy()
    except module.ResolutionError:
        pass
    else:
        raise AssertionError("missing exact override was silently bypassed")
    download.assert_called_once_with("https://www.haproxy.org/download/3.6/src/releases.json")


release = {"tag_name": "202601010001", "assets": [{
    "name": "geoip.dat", "digest": "sha256:" + "d" * 64,
    "browser_download_url": "https://github.com/Loyalsoldier/geoip/releases/download/202601010001/geoip.dat",
}]}
with mock.patch.dict(module.os.environ, {}, clear=True), \
     mock.patch.object(module, "github_release", return_value=release), \
     mock.patch.object(module, "download_bytes", side_effect=AssertionError("unexpected checksum download")), \
     mock.patch.object(module, "download_sha256", side_effect=AssertionError("duplicate payload download")):
    resolved = module.resolve_geodata(repo="Loyalsoldier/geoip", asset_name="geoip.dat", override_env="GEOIP_TAG")
    assert resolved["sha256"] == "d" * 64
    assert set(resolved) == {"policy", "tag", "url", "sha256"}
    release["assets"][0]["digest"] = "invalid"
    try:
        module.resolve_geodata(repo="Loyalsoldier/geoip", asset_name="geoip.dat", override_env="GEOIP_TAG")
    except module.ResolutionError:
        pass
    else:
        raise AssertionError("invalid upstream hash was accepted")

release = {"tag_name": "v0.107.78", "assets": [{
    "name": "AdGuardHome_frontend.tar.gz", "digest": "sha256:" + "e" * 64,
    "browser_download_url": "https://github.com/AdguardTeam/AdGuardHome/releases/download/v0.107.78/AdGuardHome_frontend.tar.gz",
}]}
with mock.patch.dict(module.os.environ, {}, clear=True), \
     mock.patch.object(module, "github_release", return_value=release), \
     mock.patch.object(module, "resolve_tag_commit", return_value="a" * 40), \
     mock.patch.object(module, "download_sha256", return_value="f" * 64) as download:
    resolved = module.resolve_adguardhome()
    download.assert_called_once_with(resolved["source"]["url"])
    assert resolved["frontend"]["sha256"] == "e" * 64

geodata_contracts = module.load_geodata_contracts(root)
assert [item["id"] for item in geodata_contracts] == ["geoip", "geosite"]
assert [item["repository"] for item in geodata_contracts] == [
    "Loyalsoldier/geoip",
    "Loyalsoldier/v2ray-rules-dat",
]
for implementation in (
    root / "scripts/source_lock.py",
    root / "scripts/apply_source_lock_artifacts.py",
):
    source = implementation.read_text(encoding="utf-8")
    for duplicated_contract_value in (
        "Loyalsoldier/",
        "GEOIP_VER",
        "GEOSITE_VER",
        "GEOIP_TAG",
        "GEOSITE_TAG",
    ):
        assert duplicated_contract_value not in source, (
            f"{implementation.name} duplicates geodata contract value "
            f"{duplicated_contract_value}"
        )
with tempfile.TemporaryDirectory() as directory:
    temporary_root = pathlib.Path(directory)
    contract_path = temporary_root / "profiles/common/geodata-sources.json"
    contract_path.parent.mkdir(parents=True)
    invalid_contract = {
        "schema": 1,
        "components": [dict(geodata_contracts[0]), dict(geodata_contracts[0])],
    }
    contract_path.write_text(json.dumps(invalid_contract), encoding="utf-8")
    try:
        module.load_geodata_contracts(temporary_root)
    except module.ResolutionError as exc:
        assert "duplicate geodata" in str(exc)
    else:
        raise AssertionError("duplicate geodata contract entry was accepted")

overlay_contracts = module.load_source_overlay_contracts(root)
raw_overlay_contracts = json.loads(
    (root / "profiles/common/source-overlays.json").read_text(encoding="utf-8")
)["repositories"]
assert [item["id"] for item in overlay_contracts] == [
    item["id"] for item in raw_overlay_contracts
]
assert [item["mappings"] for item in overlay_contracts] == [
    item["mappings"] for item in raw_overlay_contracts
]
for supported_target in (
    "package/example/component",
    "package/network/services/component",
    "feeds/example/category/component",
):
    assert (
        module.require_overlay_path(
            supported_target, "fixture target", target=True
        )
        == supported_target
    )
supported_file_target = "scripts/openwrt-sbom/metadata.pm"
assert module.require_overlay_path(
    supported_file_target,
    "fixture file target",
    target=True,
    target_kind="file",
) == supported_file_target
for unsafe_path in (
    "package/libs/./gmp",
    "package//libs/gmp",
    "package/libs/gmp/",
):
    try:
        module.require_overlay_path(unsafe_path, "fixture target", target=True)
    except module.ResolutionError as exc:
        assert "unsafe fixture target" in str(exc)
    else:
        raise AssertionError(f"non-canonical overlay path was accepted: {unsafe_path}")
for unsupported_target in ("package/libs", "feeds/packages/net", "tools/example"):
    try:
        module.require_overlay_path(
            unsupported_target, "fixture target", target=True
        )
    except module.ResolutionError as exc:
        assert "unsupported source overlay target" in str(exc)
    else:
        raise AssertionError(
            f"unsupported overlay root was accepted: {unsupported_target}"
        )
for unsupported_file_target in (
    "scripts/metadata.pm",
    "scripts/openwrt-sbom/nested/metadata.pm",
    "package/libs/metadata.pm",
):
    try:
        module.require_overlay_path(
            unsupported_file_target,
            "fixture file target",
            target=True,
            target_kind="file",
        )
    except module.ResolutionError as exc:
        assert "unsupported source overlay target" in str(exc)
    else:
        raise AssertionError(
            f"unsupported overlay file target was accepted: {unsupported_file_target}"
        )
with tempfile.TemporaryDirectory() as directory:
    temporary_root = pathlib.Path(directory)
    contract_path = temporary_root / "profiles/common/source-overlays.json"
    contract_path.parent.mkdir(parents=True)
    invalid_contract = json.loads(
        (root / "profiles/common/source-overlays.json").read_text(encoding="utf-8")
    )
    duplicate_target = dict(invalid_contract["repositories"][0]["mappings"][0])
    duplicate_target["source"] = "package/libs/duplicate-fixture"
    invalid_contract["repositories"][0]["mappings"].append(duplicate_target)
    contract_path.write_text(json.dumps(invalid_contract), encoding="utf-8")
    try:
        module.load_source_overlay_contracts(temporary_root)
    except module.ResolutionError as exc:
        assert "overlaps another mapping" in str(exc)
    else:
        raise AssertionError("duplicate source overlay target was accepted")

with tempfile.TemporaryDirectory() as directory:
    temporary_root = pathlib.Path(directory)
    contract_path = temporary_root / "profiles/common/source-overlays.json"
    contract_path.parent.mkdir(parents=True)
    invalid_contract = json.loads(
        (root / "profiles/common/source-overlays.json").read_text(encoding="utf-8")
    )
    invalid_contract["repositories"][0]["mappings"][0]["kind"] = "guess"
    contract_path.write_text(json.dumps(invalid_contract), encoding="utf-8")
    try:
        module.load_source_overlay_contracts(temporary_root)
    except module.ResolutionError as exc:
        assert "invalid kind" in str(exc)
    else:
        raise AssertionError("unknown source overlay kind was accepted")

with tempfile.TemporaryDirectory() as directory:
    digest_root = pathlib.Path(directory)
    for profile in ("common", "r4s", "x86-n5105-pve"):
        profile_root = digest_root / "profiles" / profile
        profile_root.mkdir(parents=True)
        (profile_root / "config.seed").write_text(profile, encoding="utf-8")
    common_semantics = digest_root / "profiles/common/semantics.json"
    common_semantics.write_text('{"schema":1}\n', encoding="utf-8")
    custom_feeds = digest_root / "feeds.custom.conf"
    custom_feeds.write_text(
        "src-git packages https://github.com/openwrt/packages.git;master\n",
        encoding="utf-8",
    )

    r4s_before = module.profile_digest(digest_root, "r4s")
    x86_before = module.profile_digest(digest_root, "x86-n5105-pve")
    common_semantics.write_text('{"schema":3}\n', encoding="utf-8")
    r4s_after_contract = module.profile_digest(digest_root, "r4s")
    assert r4s_after_contract != r4s_before
    assert module.profile_digest(digest_root, "x86-n5105-pve") != x86_before

    x86_after_contract = module.profile_digest(digest_root, "x86-n5105-pve")
    (digest_root / "profiles/r4s/config.seed").write_text(
        "r4s-changed", encoding="utf-8"
    )
    assert module.profile_digest(digest_root, "r4s") != r4s_after_contract
    assert module.profile_digest(digest_root, "x86-n5105-pve") == x86_after_contract

    r4s_before_feeds = module.profile_digest(digest_root, "r4s")
    x86_before_feeds = module.profile_digest(digest_root, "x86-n5105-pve")
    custom_feeds.write_text(
        "src-git packages https://github.com/openwrt/packages.git;main\n",
        encoding="utf-8",
    )
    assert module.profile_digest(digest_root, "r4s") != r4s_before_feeds
    assert module.profile_digest(digest_root, "x86-n5105-pve") != x86_before_feeds

custom_specs = module.parse_feeds(
    (root / "feeds.custom.conf").read_text(encoding="utf-8"),
    "feeds.custom.conf",
)
default_specs = module.parse_feeds(
    "\n".join(
        (
            "src-git packages https://github.com/coolsnowwolf/packages",
            "src-git luci https://github.com/coolsnowwolf/luci",
        )
    ),
    "fixture defaults",
)
merged_specs = module.merge_feed_specs(custom_specs, default_specs)
assert [(origin, spec["name"]) for origin, _, spec in merged_specs].count(
    ("custom", "packages")
) == 1
assert ("default", "packages") not in [
    (origin, spec["name"]) for origin, _, spec in merged_specs
]
assert ("default", "luci") in [
    (origin, spec["name"]) for origin, _, spec in merged_specs
]

index = (fixtures / "haproxy-index.html").read_text(encoding="utf-8")
assert module.haproxy_lts_branches(index)[0] == "3.4"
releases = json.loads((fixtures / "haproxy-releases.json").read_text(encoding="utf-8"))
assert module.select_haproxy_release(releases["releases"], None) == "3.4.2"
assert module.select_haproxy_release(releases["releases"], "3.4.1") == "3.4.1"
try:
    module.select_haproxy_release(releases["releases"], "3.4.9")
except module.ResolutionError:
    pass
else:
    raise AssertionError("unknown HAProxy override was accepted")

stable = json.loads((fixtures / "github-release-stable.json").read_text(encoding="utf-8"))
prerelease = json.loads((fixtures / "github-release-prerelease.json").read_text(encoding="utf-8"))
original_api_json = module.api_json
module.api_json = lambda _url: stable
assert module.github_release("example/project", None)["tag_name"] == "v1.2.3"
module.api_json = lambda _url: prerelease
try:
    module.github_release("example/project", None)
except module.ResolutionError:
    pass
else:
    raise AssertionError("prerelease was accepted")
module.api_json = original_api_json

for bad in ("skip", "latest", "a" * 63):
    try:
        module.require_sha256(bad, "fixture")
    except module.ResolutionError:
        pass
    else:
        raise AssertionError(f"invalid SHA256 was accepted: {bad}")

port_commit = "9" * 40
origin_path = "6.12/0002-bbr3.patch"
raw_url = module.repository_raw_url(
    "https://github.com/CachyOS/kernel-patches.git", port_commit, origin_path
)


def fixture_feeds():
    result = {}
    for order, feed in enumerate(custom_specs):
        result[feed["name"]] = {
            "type": feed["type"],
            "url": feed["url"],
            "requested_ref": feed["requested_ref"],
            "resolved_ref": (
                f"refs/heads/{feed['requested_ref']}"
                if feed["requested_ref"] != "HEAD"
                else "refs/heads/master"
            ),
            "commit": f"{order + 1:x}" * 40,
            "origin": "custom",
            "order": order,
        }
    return result


base = {
    "schema": 5,
    "resolved_at": "2026-01-01T00:00:00Z",
    "repository_commit": "1" * 40,
    "openwrt": {"commit": "2" * 40},
    "feeds": fixture_feeds(),
    "source_overlays": current_source_overlays(root),
    "upstream_artifacts": {
        "haproxy": {
            "policy": "latest-lts",
            "branch": "3.4",
            "version": "3.4.2",
            "url": "https://www.haproxy.org/download/3.4/src/haproxy-3.4.2.tar.gz",
            "sha256": "d" * 64,
        },
        "adguardhome": {
            "policy": "latest-stable",
            "version": "0.107.78",
            "tag": "v0.107.78",
            "tag_commit": "e" * 40,
            "source": {
                "url": "https://codeload.github.com/AdguardTeam/AdGuardHome/tar.gz/refs/tags/v0.107.78?",
                "sha256": "e" * 64,
            },
            "frontend": {
                "url": "https://github.com/AdguardTeam/AdGuardHome/releases/download/v0.107.78/AdGuardHome_frontend.tar.gz",
                "sha256": "f" * 64,
            },
        },
        "geoip": {
            "policy": "latest-stable",
            "tag": "202601010001",
            "url": "https://github.com/Loyalsoldier/geoip/releases/download/202601010001/geoip.dat",
            "sha256": "1" * 64,
        },
        "geosite": {
            "policy": "latest-stable",
            "tag": "202601010002",
            "url": "https://github.com/Loyalsoldier/v2ray-rules-dat/releases/download/202601010002/geosite.dat",
            "sha256": "3" * 64,
        },
    },
    "profiles": {
        "r4s": {
            "kernel_target": "rockchip",
            "kernel_channel": "stable",
            "kernel_series": "6.12",
            "kernel_version": "6.12.100",
            "kernel_source_sha256": "5" * 64,
            "target_check_regex": "^CONFIG_TARGET_rockchip=y$",
            "image_pattern": "*sysupgrade.img.gz",
        }
    },
    "kernel_features": {
        "bbr3": {
            "algorithm": {
                "requested_ref": "v3",
                "commit": "a" * 40,
                "module_version": 3,
                "runtime_name": "bbr",
            },
            "profile_kernel_series": {"r4s": "6.12"},
            "ports": {
                "6.12": {
                    "provider": "cachyos-single",
                    "origin_url": "https://github.com/CachyOS/kernel-patches.git",
                    "origin_ref": "master",
                    "origin_commit": port_commit,
                    "install_directory": "hack-6.12",
                    "version": "6.12.100",
                    "source_sha256": "5" * 64,
                    "patches": [
                        {
                            "order": 1,
                            "origin_path": origin_path,
                            "raw_url": raw_url,
                            "sha256": "b" * 64,
                            "artifact_path": "bbr3/6.12/0001-bbrv3.patch",
                            "install_name": "995-bbrv3.patch",
                        }
                    ],
                }
            },
        }
    },
    "profile_digests": {"r4s": "sha256:" + "6" * 64},
    "patch_digest": "sha256:" + "7" * 64,
}
module.validate_lock(base)
legacy = json.loads(json.dumps(base))
legacy["schema"] = 4
try:
    module.validate_lock(legacy)
except module.ResolutionError as exc:
    assert "schema must be 5" in str(exc)
else:
    raise AssertionError("legacy source-lock schema 4 was accepted")
wrong_packages_feed = json.loads(json.dumps(base))
wrong_packages_feed["feeds"]["packages"]["url"] = (
    "https://github.com/coolsnowwolf/packages"
)
try:
    module.validate_lock(wrong_packages_feed)
except module.ResolutionError as exc:
    assert "custom feed packages url differs" in str(exc)
else:
    raise AssertionError("incoming lock changed the canonical packages feed")

missing_custom_feed = json.loads(json.dumps(base))
del missing_custom_feed["feeds"]["sbwml"]
try:
    module.validate_lock(missing_custom_feed)
except module.ResolutionError as exc:
    assert "misses custom feeds" in str(exc)
else:
    raise AssertionError("incoming lock omitted a declared custom feed")

rollback = json.loads(json.dumps(base))
for artifact in rollback["upstream_artifacts"].values():
    artifact["policy"] = "exact-override"
module.validate_lock(rollback)
wrong_geo_owner = json.loads(json.dumps(base))
wrong_geo_owner["upstream_artifacts"]["geoip"]["url"] = (
    "https://github.com/example/geoip/releases/download/202601010001/geoip.dat"
)
try:
    module.validate_lock(wrong_geo_owner)
except module.ResolutionError as exc:
    assert "Loyalsoldier" in str(exc)
else:
    raise AssertionError("a non-Loyalsoldier GeoIP source was accepted")
changed_time = dict(base, resolved_at="2026-01-02T00:00:00Z")
assert module.lock_digest(base) == module.lock_digest(changed_time)
changed_source = json.loads(json.dumps(base))
changed_source["openwrt"]["commit"] = "8" * 40
assert module.lock_digest(base) != module.lock_digest(changed_source)
assert module.update_impact(base, changed_time) == {
    "classification": "routine",
    "reasons": [],
}
assert module.update_impact(base, changed_source)["classification"] == "routine"

routine_update = json.loads(json.dumps(base))
routine_update["feeds"]["packages"]["commit"] = "8" * 40
routine_update["profiles"]["r4s"].update(
    kernel_version="6.12.101", kernel_source_sha256="8" * 64
)
routine_update["kernel_features"]["bbr3"]["ports"]["6.12"].update(
    origin_commit="8" * 40,
    version="6.12.101",
    source_sha256="8" * 64,
)
routine_update["kernel_features"]["bbr3"]["ports"]["6.12"]["patches"][0][
    "raw_url"
] = module.repository_raw_url(
    "https://github.com/CachyOS/kernel-patches.git", "8" * 40, origin_path
)
routine_update["upstream_artifacts"]["haproxy"].update(
    version="3.4.3",
    url="https://www.haproxy.org/download/3.4/src/haproxy-3.4.3.tar.gz",
)
routine_update["upstream_artifacts"]["geoip"].update(
    tag="202601020001",
    url="https://github.com/Loyalsoldier/geoip/releases/download/202601020001/geoip.dat",
)
module.validate_lock(routine_update)
assert module.update_impact(base, routine_update) == {
    "classification": "routine",
    "reasons": [],
}

# Persisted monitor projections must use the same canonical domain representation
# as the existing impact comparison, independent of routine source churn.
import contextlib
import io
with tempfile.TemporaryDirectory() as directory:
    projections = []
    for lock in (base, routine_update):
        path = pathlib.Path(directory) / "lock.json"
        path.write_text(json.dumps(lock), encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert module.main(["source_lock.py", "update-projection", str(path)]) == 0
        projections.append(output.getvalue())
        assert json.loads(output.getvalue()) == module.update_compatibility_projection(lock)
    assert projections[0] == projections[1]

kernel_transition = json.loads(json.dumps(base))
kernel_transition["profiles"]["r4s"]["kernel_channel"] = "testing"
module.validate_lock(kernel_transition)
assert module.update_impact(base, kernel_transition) == {
    "classification": "significant",
    "reasons": ["profile-kernel-compatibility"],
}

artifact_transition = json.loads(json.dumps(base))
artifact_transition["upstream_artifacts"]["haproxy"].update(
    branch="3.6",
    version="3.6.0",
    url="https://www.haproxy.org/download/3.6/src/haproxy-3.6.0.tar.gz",
)
assert module.update_impact(base, artifact_transition) == {
    "classification": "significant",
    "reasons": ["artifact-compatibility-line"],
}

algorithm_transition = json.loads(json.dumps(base))
algorithm_transition["kernel_features"]["bbr3"]["algorithm"]["commit"] = "8" * 40
assert module.update_impact(base, algorithm_transition) == {
    "classification": "significant",
    "reasons": ["bbr3-compatibility"],
}

port_transition = json.loads(json.dumps(base))
port_transition["kernel_features"]["bbr3"]["ports"]["6.12"]["patches"][0][
    "install_name"
] = "996-bbrv3.patch"
assert module.update_impact(base, port_transition) == {
    "classification": "significant",
    "reasons": ["bbr3-compatibility"],
}

module.validate_action_refs(sorted((root / ".github/workflows").glob("*.yml")))
with tempfile.TemporaryDirectory() as directory:
    workflow = pathlib.Path(directory) / "invalid.yml"
    workflow.write_text(
        "steps:\n  - uses: actions/checkout@v7\n",
        encoding="utf-8",
    )
    try:
        module.validate_action_refs([workflow])
    except module.ResolutionError as exc:
        assert "must track main" in str(exc)
    else:
        raise AssertionError("mutable action ref was accepted")

    workflow.write_text(
        "steps:\n  - uses: example/unsafe@main\n",
        encoding="utf-8",
    )
    try:
        module.validate_action_refs([workflow])
    except module.ResolutionError as exc:
        assert "only official actions/*" in str(exc)
    else:
        raise AssertionError("third-party action was accepted")

policy = {
    "schema": 1,
    "algorithm": {
        "url": "https://github.com/google/bbr.git",
        "ref": "v3",
        "module_version": 3,
        "runtime_name": "bbr",
    },
    "providers": [
        {
            "name": "fixture-single",
            "url": "https://github.com/example/ports.git",
            "ref": "main",
            "mode": "single",
            "path_template": "{series}/bbr3.patch",
            "artifact_name_template": "0001-bbrv3.patch",
            "install_directory_template": "hack-{series}",
            "install_name_template": "995-bbrv3.patch",
        }
    ],
}
patch_payload = (
    b"diff --git a/net/ipv4/tcp_bbr.c b/net/ipv4/tcp_bbr.c\n"
    b"--- a/net/ipv4/tcp_bbr.c\n"
    b"+++ b/net/ipv4/tcp_bbr.c\n"
    b"@@ -1 +1 @@\n-old\n+new\n"
)
quilt_patch_payload = (
    b"--- a/include/net/tcp.h\n"
    b"+++ b/include/net/tcp.h\n"
    b"@@ -1 +1 @@\n-old\n+new\n"
)
original_resolve_git_ref = module.resolve_git_ref
original_repository_tree_files = module.repository_tree_files
original_download_bytes = module.download_bytes
with mock.patch.object(module, "api_json", return_value={
    "truncated": False, "tree": [{"type": "blob", "path": None}]
}):
    try:
        module.repository_tree_files("https://github.com/example/ports.git", "c" * 40)
    except module.ResolutionError as exc:
        assert "invalid Git tree" in str(exc)
    else:
        raise AssertionError("malformed Git tree was accepted as an empty provider")
assert module.repository_raw_url("https://gitlab.com/xanmod/linux-patches.git", "a"*40, "x/y.patch") == (
    "https://gitlab.com/api/v4/projects/xanmod%2Flinux-patches/repository/files/x%2Fy.patch/raw?ref="+"a"*40
)
with mock.patch.object(module, "run", side_effect=["", "", "100644 blob deadbeef\ta/b.patch\x00160000 commit deadbeef\tsubmodule\x00"]):
    assert module.repository_tree_files("https://gitlab.com/xanmod/linux-patches.git", "a"*40) == {"a/b.patch"}
unproven_native = json.loads(json.dumps(base))
bbr = unproven_native["kernel_features"]["bbr3"]
bbr["algorithm"] = None
original_port = bbr["ports"]["6.12"]
bbr["ports"]["6.12"] = {
    "provider": "in-tree", "version": original_port["version"],
    "source_sha256": original_port["source_sha256"],
    "checked_providers": [{"name": None, "url": None, "ref": None, "commit": "c" * 40, "path": None}],
}
try:
    module.validate_lock(unproven_native)
except module.ResolutionError as exc:
    assert "provider absence evidence" in str(exc)
else:
    raise AssertionError("unproven absence was accepted as native BBR")
# Even a structurally valid historical in-tree lock must not enter today's build.
absence = unproven_native["kernel_features"]["bbr3"]["ports"]["6.12"]
absence["checked_providers"] = [
    module.bbr_provider_lookup(provider, "6.12") | {"commit": "c" * 40}
    for provider in module.load_bbr_policy(root)["providers"]
]
with tempfile.TemporaryDirectory() as tmp:
    try:
        module.materialize_bbr_patches(unproven_native, pathlib.Path(tmp))
    except module.ResolutionError as exc:
        assert "production build requires a BBRv3 port" in str(exc), str(exc)
    else:
        raise AssertionError("production build accepted legacy BBR")
try:
    module.resolve_git_ref = lambda url, ref: {
        "url": url,
        "requested_ref": ref,
        "resolved_ref": "refs/heads/main",
        "commit": "c" * 40,
    }
    module.repository_tree_files = lambda _url, _commit: {"6.12/bbr3.patch"}
    module.download_bytes = lambda _url: patch_payload
    resolved_port = module.resolve_bbr_port(policy, "6.12")
    assert resolved_port["provider"] == "fixture-single"
    assert resolved_port["patches"][0]["sha256"] == hashlib.sha256(patch_payload).hexdigest()
finally:
    module.resolve_git_ref = original_resolve_git_ref
    module.repository_tree_files = original_repository_tree_files
    module.download_bytes = original_download_bytes

multi_policy = json.loads(json.dumps(policy))
multi_policy["providers"] = [
    multi_policy["providers"][0],
    {
        "name": "fixture-series",
        "url": "https://github.com/example/series.git",
        "ref": "main",
        "mode": "directory",
        "path_template": "patch/kernel-{series}/bbr3",
        "file_pattern": r"010-bbr3-.*\.patch",
        "install_directory_template": "backport-{series}",
    },
]
try:
    module.resolve_git_ref = lambda url, ref: {
        "url": url,
        "requested_ref": ref,
        "resolved_ref": "refs/heads/main",
        "commit": "d" * 40,
    }
    module.repository_tree_files = lambda url, _commit: (
        set()
        if url.endswith("ports.git")
        else {
            "patch/kernel-6.18/bbr3/010-bbr3-0001-first.patch",
            "patch/kernel-6.18/bbr3/010-bbr3-0002-second.patch",
        }
    )
    module.download_bytes = lambda _url: quilt_patch_payload
    resolved_multi = module.resolve_bbr_port(multi_policy, "6.18")
    assert resolved_multi["provider"] == "fixture-series"
    assert resolved_multi["install_directory"] == "backport-6.18"
    assert [item["order"] for item in resolved_multi["patches"]] == [1, 2]
    assert [item["install_name"] for item in resolved_multi["patches"]] == [
        "010-bbr3-0001-first.patch",
        "010-bbr3-0002-second.patch",
    ]
    with mock.patch.object(module, "download_bytes", side_effect=AssertionError("no port to download")):
        native = module.resolve_bbr_port(multi_policy, "7.3")
    assert native["provider"] == "in-tree"
    assert len(native["checked_providers"]) == len(multi_policy["providers"])
    assert all(item["commit"] == "d" * 40 for item in native["checked_providers"])
    with mock.patch.object(module, "repository_tree_files", side_effect=module.ResolutionError("tree lookup failed")):
        try:
            module.resolve_bbr_port(multi_policy, "7.3")
        except module.ResolutionError as exc:
            assert str(exc) == "tree lookup failed"
        else:
            raise AssertionError("failed provider lookup was mistaken for a missing port")
finally:
    module.resolve_git_ref = original_resolve_git_ref
    module.repository_tree_files = original_repository_tree_files
    module.download_bytes = original_download_bytes

materialized_lock = json.loads(json.dumps(base))
materialized_patch = materialized_lock["kernel_features"]["bbr3"]["ports"]["6.12"]["patches"][0]
materialized_patch["sha256"] = hashlib.sha256(patch_payload).hexdigest()
try:
    module.download_bytes = lambda _url: patch_payload
    with tempfile.TemporaryDirectory() as directory:
        output = pathlib.Path(directory)
        assert module.materialize_bbr_patches(materialized_lock, output) == 1
        assert (output / materialized_patch["artifact_path"]).read_bytes() == patch_payload
finally:
    module.download_bytes = original_download_bytes

# Context rebasing must preserve upstream provenance and reject either hash drifting.
import runpy
context_fixture = runpy.run_path(str(root / "tests/test-bbr3-patch.py"))
original_context = context_fixture["disconnect"]
adapted_context = context_fixture["expected_disconnect"]
with mock.patch.object(module, "resolve_git_ref", return_value={
    "commit": "c" * 40, "resolved_ref": "refs/heads/main",
}), mock.patch.object(module, "repository_tree_files", return_value={"6.12/bbr3.patch"}), \
     mock.patch.object(module, "download_bytes", return_value=original_context):
    rebased = module.resolve_bbr_port(policy, "6.12")["patches"][0]
assert rebased["origin_sha256"] == hashlib.sha256(original_context).hexdigest()
assert rebased["sha256"] == hashlib.sha256(adapted_context).hexdigest()
materialized_patch.update(rebased)
materialized_patch["raw_url"] = module.repository_raw_url(
    materialized_lock["kernel_features"]["bbr3"]["ports"]["6.12"]["origin_url"],
    materialized_lock["kernel_features"]["bbr3"]["ports"]["6.12"]["origin_commit"],
    rebased["origin_path"],
)
with tempfile.TemporaryDirectory() as directory, \
     mock.patch.object(module, "download_bytes", return_value=original_context):
    output = pathlib.Path(directory)
    assert module.materialize_bbr_patches(materialized_lock, output) == 1
    assert (output / rebased["artifact_path"]).read_bytes() == adapted_context
    for field in ("origin_sha256", "sha256"):
        saved = materialized_patch[field]
        materialized_patch[field] = "0" * 64
        try:
            module.materialize_bbr_patches(materialized_lock, output)
        except module.ResolutionError as exc:
            assert "hash mismatch" in str(exc), str(exc)
        else:
            raise AssertionError(f"accepted wrong {field}")
        materialized_patch[field] = saved
    # A lock that froze upstream bytes requests no derivation, even for this hunk.
    materialized_patch.pop("origin_sha256")
    materialized_patch["sha256"] = hashlib.sha256(original_context).hexdigest()
    assert module.materialize_bbr_patches(materialized_lock, output) == 1
    assert (output / rebased["artifact_path"]).read_bytes() == original_context

print("Source-lock resolver fixture tests passed.")
PY
