#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
temporary="$(mktemp -d)"
trap 'rm -rf "$temporary"' EXIT

openwrt="$temporary/openwrt"
lock_dir="$temporary/lock"
target="$openwrt/bin/targets/fixture/device"
mkdir -p \
  "$target" \
  "$openwrt/build_dir/kernel-one" \
  "$openwrt/build_dir/kernel-two" \
  "$openwrt/staging_dir/toolchain-fixture/bin" \
  "$lock_dir/bbr3/6.12"

mkdir -p "$openwrt/package/network/services/uhttpd"
cat > "$openwrt/package/network/services/uhttpd/Makefile" <<'EOF'
PKG_RELEASE:=2
PKG_SOURCE_DATE:=2026-11-05
PKG_SOURCE_VERSION:=93b05e0b65d91c23c5aa8fdde378df1f174ec71d
EOF
# A future, differently named snapshot must actually contain the fixed commit.
PYTHONPATH="$repo_root/scripts" python3 - "$openwrt/package/network/services/uhttpd/Makefile" <<'RECIPE'
import pathlib, sys
from unittest.mock import patch
import uhttpd_security as u
ref = pathlib.Path(sys.argv[1])
source = ref.read_text()
next_revision = "1" * 40
ref.write_text(source.replace(u.FIX, next_revision).replace("2026-11-05", "2026-12-01"))
try:
    with patch.object(u, "api_json", return_value={"status": "ahead", "merge_base_commit": {"sha": u.FIX}}) as compare:
        proof = u.prove_source(ref)
        assert proof["source"] == next_revision and compare.call_count == 1
    for result in ({"status": "diverged", "merge_base_commit": {"sha": u.FIX}},
                   {"status": "ahead", "merge_base_commit": {"sha": "0" * 40}}):
        with patch.object(u, "api_json", return_value=result):
            try: u.prove_source(ref)
            except ValueError: pass
            else: raise AssertionError("unproven uhttpd ancestry accepted")
finally:
    ref.write_text(source)
with patch.object(u, "api_json", side_effect=AssertionError("unnecessary network call")):
    assert u.prove_source(ref)["source"] == u.FIX
RECIPE
cat > "$target/fixture.manifest" <<'EOF'
fixture-package 1
uhttpd - 2026-11-05-93b05e0b-2
uhttpd-mod-ubus - 2026-11-05-93b05e0b-2
EOF
mkdir -p "$openwrt/tmp" "$openwrt/package/utils/fixture"
cat > "$openwrt/package/utils/fixture/Makefile" <<'EOF'
PKG_NAME:=fixture
PKG_VERSION:=1
PKG_SOURCE:=fixture-$(PKG_VERSION).tar.gz
PKG_SOURCE_URL:=https://example.invalid/fixture/
EOF
cat > "$openwrt/tmp/.packageinfo" <<'EOF'
Source-Makefile: package/utils/fixture/Makefile
Package: fixture-package
Version: 1
Source: fixture-1.tar.gz
Source-Makefile: package/network/services/uhttpd/Makefile
Package: uhttpd
Version: 2026-11-05-93b05e0b-2
Package: uhttpd-mod-ubus
Version: 2026-11-05-93b05e0b-2
EOF
cat > "$openwrt/.config" <<'EOF'
CONFIG_TARGET_OPTIMIZATION="-O2"
# CONFIG_TESTING_KERNEL is not set
CONFIG_KEEP=y
CONFIG_PACKAGE_fixture-package=y
EOF
printf 'fixture patch\n' > "$lock_dir/bbr3/6.12/0001-bbrv3.patch"
cp "$repo_root/tests/fixtures/artifact-applicator/source-lock.json" \
  "$lock_dir/source-lock.json"
python3 "$repo_root/tests/source_lock_fixtures.py" \
  "$lock_dir/source-lock.json" "$repo_root"
python3 - "$lock_dir/source-lock.json" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
lock = json.loads(path.read_text(encoding="utf-8"))
lock["profiles"] = {
    "fixture": {
        "kernel_target": "fixture",
        "kernel_channel": "stable",
        "kernel_series": "6.12",
        "kernel_version": "6.12.100",
        "kernel_source_sha256": "3" * 64,
        "target_check_regex": "^CONFIG_TARGET_fixture=y$",
        "image_pattern": "fixture-sysupgrade.img.gz",
    }
}
lock["profile_digests"] = {"fixture": "sha256:" + "6" * 64}
lock["kernel_features"]["bbr3"]["profile_kernel_series"] = {
    "fixture": "6.12"
}
path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
PY

lock_digest="$(python3 "$repo_root/scripts/source_lock.py" \
  digest "$lock_dir/source-lock.json")"
printf '{"schema":1,"source_lock_digest":"%s","components":{}}\n' \
  "$lock_digest" > "$temporary/artifact-report.txt"
cat > "$temporary/patch-report.txt" <<EOF
patch-report-v3
source_lock_digest=$lock_digest
kernel_channel=stable
kernel_series=6.12
kernel_version=6.12.100
kernel_source_sha256=$(printf '3%.0s' {1..64})
bbr_provider=fixture-single
assertion_BBR_VERSION=3
assertion_runtime_name=bbr
assertion_module_version_metadata=retained
EOF
cat > "$temporary/runner-report.txt" <<'EOF'
runner-report-v1
generated_at=2026-01-01T00:00:00Z
build_jobs=2
EOF

cat > "$temporary/module.c" <<'C'
static const char version[]
  __attribute__((section(".modinfo"), used)) = "version=3";
static const char vermagic[]
  __attribute__((section(".modinfo"), used)) =
  "vermagic=6.12.100 SMP mod_unload";
C
cc -c "$temporary/module.c" -o "$openwrt/build_dir/kernel-one/tcp_bbr.ko"
cp "$openwrt/build_dir/kernel-one/tcp_bbr.ko" \
  "$openwrt/build_dir/kernel-two/tcp_bbr.ko"
cp "$openwrt/build_dir/kernel-one/tcp_bbr.ko" \
  "$openwrt/build_dir/kernel-one/sch_fq.ko"

toolchain="$openwrt/staging_dir/toolchain-fixture/bin/x86_64-openwrt-linux-gcc"
cat > "$toolchain" <<'SH'
#!/usr/bin/env bash
case "${1:-}" in
  -dumpfullversion) printf '15.2.0\n' ;;
  --version) printf 'fixture OpenWrt GCC 15.2.0\n' ;;
  *) exit 2 ;;
esac
SH
chmod +x "$toolchain"

cat > "$target/fixture-config.buildinfo" <<'EOF'
CONFIG_TARGET_OPTIMIZATION="-O2"
EOF
printf 'fixture version\n' > "$target/fixture-version.buildinfo"
printf 'fixture feeds\n' > "$target/fixture-feeds.buildinfo"
printf '{"profiles":{}}\n' > "$target/profiles.json"
printf '{"bomFormat":"CycloneDX","specVersion":"1.4","version":1,"components":[{"name":"fixture-package","version":"1"},{"name":"uhttpd","version":"2026-11-05-93b05e0b-2"},{"name":"uhttpd-mod-ubus","version":"2026-11-05-93b05e0b-2"}]}\n' \
  > "$target/fixture.bom.cdx.json"
python3 - "$target/fixture-sysupgrade.img.gz" <<'PY'
import gzip
import os
import pathlib
import sys

pathlib.Path(sys.argv[1]).write_bytes(gzip.compress(os.urandom(2 * 1024 * 1024), mtime=0))
PY
printf "unused kernel\n" > "$target/kernel.bin"
printf "unused rootfs\n" > "$target/fixture-rootfs.img.gz"
(
  cd "$target"
  find . -maxdepth 1 -type f ! -name sha256sums -printf '%P\0' |
    sort -z | xargs -0 sha256sum > sha256sums
)

output="$temporary/output"
bash "$repo_root/scripts/collect-build-provenance.sh" \
  fixture "$openwrt" "$lock_dir/source-lock.json" \
  "$temporary/artifact-report.txt" "$temporary/patch-report.txt" \
  "$temporary/runner-report.txt" "$output"

[ ! -e "$output/module-report.txt" ]
[ ! -e "$output/toolchain-report.txt" ]
[ ! -e "$output/artifact-override-report.json" ]
[ ! -e "$output/patch-report.txt" ]
[ ! -e "$output/runner-report.txt" ]
[ ! -e "$output/sha256sums" ]
[ -s "$output/openwrt-sha256sums" ]
[ ! -e "$output/kernel.bin" ]
[ ! -e "$output/fixture-rootfs.img.gz" ]
! grep -Eq 'kernel.bin|rootfs.img.gz' "$output/openwrt-sha256sums"
(
  cd "$output"
  sha256sum -c SHA256SUMS
)
python3 - "$output/build-provenance.json" <<'PY'
import json
import pathlib
import sys

report = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
assert report["schema"] == 2
assert report["profile"] == "fixture"
assert report["kernel"] == {
    "channel": "stable",
    "series": "6.12",
    "version": "6.12.100",
    "source_sha256": "3" * 64,
}
assert len(report["kernel_modules"]["tcp_bbr"]) == 2
assert {entry["version"] for entry in report["kernel_modules"]["tcp_bbr"]} == {"3"}
assert {entry["vermagic"] for entry in report["kernel_modules"]["tcp_bbr"]} == {
    "6.12.100 SMP mod_unload"
}
assert len(report["kernel_modules"]["sch_fq"]) == 1
assert report["toolchain"]["gcc_version"] == "15.2.0"
assert report["toolchain"]["external_prebuilt"] is False
inventory = report["build_inputs"]["installed_sources"]
assert set(inventory["packages"]) == {"fixture-package", "uhttpd", "uhttpd-mod-ubus"}
assert len(inventory["sources"]) == 2
assert inventory["packages"]["fixture-package"]["source_archive"] == "fixture-1.tar.gz"
assert inventory["packages"]["uhttpd"]["source"] == inventory["packages"]["uhttpd-mod-ubus"]["source"]
assert all(item["sbom"]["status"] == "matched" for item in inventory["packages"].values())
assert report["build_inputs"]["patches"]["format"] == "patch-report-v3"
assert report["build_inputs"]["runner"]["format"] == "runner-report-v1"
PY

profiles="$temporary/profiles"
mkdir -p "$profiles/common/files" "$profiles/fixture/files"
cat > "$profiles/common/config.seed" <<'EOF'
CONFIG_TARGET_OPTIMIZATION="-O2"
CONFIG_TESTING_KERNEL=y
EOF
cat > "$profiles/common/required-packages.txt" <<'EOF'
package:fixture-package
config:CONFIG_KEEP
EOF
printf 'exact:forbidden-package\n' > "$profiles/common/forbidden-packages.txt"
: > "$profiles/common/profile.env"
: > "$profiles/fixture/config.seed"
: > "$profiles/fixture/required-packages.txt"
: > "$profiles/fixture/forbidden-packages.txt"
printf 'PROFILE_NAME=fixture\n' > "$profiles/fixture/profile.env"

PROFILE_ROOT_OVERRIDE="$profiles" \
  bash "$repo_root/scripts/verify-firmware-artifacts.sh" \
  fixture "$output" "$lock_dir/source-lock.json"

# Recalculate checksums to prove old/mixed/absent packages fail the security
# gate specifically (rather than being rejected by the generic file hash gate).
cp "$output/fixture.manifest" "$temporary/good.manifest"
cp "$output/SHA256SUMS" "$temporary/good.sums"
cp "$output/openwrt-sha256sums" "$temporary/good.upstream.sums"
for bad in old mixed missing duplicate; do
  case "$bad" in
    old) sed 's/2026-11-05-93b05e0b-2/2025-10-03-ebb92e6b-1/g' ;;
    mixed) sed '/^uhttpd-mod-ubus /s/93b05e0b/ebb92e6b/' ;;
    missing) grep -v '^uhttpd-mod-ubus ' ;;
    duplicate) sed '/^uhttpd /p' ;;
  esac < "$temporary/good.manifest" > "$output/fixture.manifest"
  (cd "$output"; grep -v '  fixture.manifest$' "$temporary/good.upstream.sums"; sha256sum fixture.manifest) > "$output/openwrt-sha256sums"
  (cd "$output"; grep -Ev '  (fixture.manifest|openwrt-sha256sums)$' "$temporary/good.sums"; sha256sum fixture.manifest openwrt-sha256sums) > "$output/SHA256SUMS"
  if PROFILE_ROOT_OVERRIDE="$profiles" bash "$repo_root/scripts/verify-firmware-artifacts.sh" fixture "$output" "$lock_dir/source-lock.json" > "$temporary/gate.log" 2>&1; then
    echo "uhttpd gate incorrectly accepted $bad" >&2; exit 1
  fi
  grep -q 'ValueError: .*uhttpd' "$temporary/gate.log"
done
cp "$temporary/good.manifest" "$output/fixture.manifest"
cp "$temporary/good.sums" "$output/SHA256SUMS"
cp "$temporary/good.upstream.sums" "$output/openwrt-sha256sums"

release="$temporary/release"
PROFILE_ROOT_OVERRIDE="$profiles" \
  bash "$repo_root/scripts/assemble-release.sh" \
  "$lock_dir/source-lock.json" "$release" 2026.08.02-r1 "fixture=$output"
[ -s "$release/openwrt-fixture-2026.08.02-r1-sysupgrade.img.gz" ]
[ -s "$release/openwrt-fixture-2026.08.02-r1-metadata.tar.gz" ]
! tar -tzf "$release/openwrt-fixture-2026.08.02-r1-metadata.tar.gz" | grep -E 'sysupgrade.img.gz|rootfs.img.gz|kernel.bin'
[ "$(find "$release" -maxdepth 1 -type f | wc -l)" -eq 5 ]
PROFILE_ROOT_OVERRIDE="$profiles" \
  python3 - "$repo_root" "$release" <<'PY'
import collections
import json
import pathlib
import sys
from unittest import mock

sys.path.insert(0, str(pathlib.Path(sys.argv[1]) / "scripts"))
import release_assets
import installed_sources

release = pathlib.Path(sys.argv[2]).resolve()
# The daily audit reads only verified metadata, not the firmware image.
old, inventories, status = installed_sources.load_released_inventories(release)
assert status == "complete"
assert set(inventories) == {"fixture"}
assert len(inventories["fixture"]["packages"]) == 3

reads = collections.Counter()
original_sha256 = release_assets.sha256

def tracked_sha256(path):
    reads[path.resolve()] += 1
    return original_sha256(path)

with mock.patch.object(release_assets, "sha256", side_effect=tracked_sha256):
    assert release_assets.verify(["release_assets.py", "verify", str(release)]) == 0
for path in release.iterdir():
    if path.name != "SHA256SUMS":
        assert reads[path.resolve()] == 1, f"repeated top-level hash calculation: {path.name}"

index_path = release / "release-index.json"
original_index = index_path.read_bytes()
index = json.loads(original_index)
image_record = index["profiles"]["fixture"]["primary_image"]
image = release / image_record["asset_name"]

# File corruption must still be rejected by the authoritative top-level table.
with image.open("r+b") as handle:
    first = handle.read(1)
    handle.seek(0)
    handle.write(bytes([first[0] ^ 1]))
try:
    release_assets.verify(["release_assets.py", "verify", str(release)])
except release_assets.ReleaseError as exc:
    assert "release asset hash mismatch" in str(exc)
else:
    raise AssertionError("corrupt image was accepted")
with image.open("r+b") as handle:
    handle.write(first)

# A valid top-level checksum does not excuse an inconsistent index.
image_record["sha256"] = "0" * 64
index_path.write_text(json.dumps(index), encoding="utf-8")
release_assets.write_sums(release)
try:
    release_assets.verify(["release_assets.py", "verify", str(release)])
except release_assets.ReleaseError as exc:
    assert "indexed asset is missing or changed" in str(exc)
else:
    raise AssertionError("inconsistent index was accepted")
index_path.write_bytes(original_index)
release_assets.write_sums(release)
PY

cat > "$temporary/inconsistent.c" <<'C'
static const char version[]
  __attribute__((section(".modinfo"), used)) = "version=3";
static const char vermagic[]
  __attribute__((section(".modinfo"), used)) =
  "vermagic=6.12.100 SMP mod_unload fixture-different";
C
cc -c "$temporary/inconsistent.c" \
  -o "$openwrt/build_dir/kernel-two/tcp_bbr.ko"
if bash "$repo_root/scripts/collect-build-provenance.sh" \
  fixture "$openwrt" "$lock_dir/source-lock.json" \
  "$temporary/artifact-report.txt" "$temporary/patch-report.txt" \
  "$temporary/runner-report.txt" "$temporary/rejected" \
  > "$temporary/rejected.log" 2>&1; then
  echo "Provenance collector accepted inconsistent module candidates" >&2
  exit 1
fi
grep -Fq 'modules report inconsistent vermagic' "$temporary/rejected.log"

# In-tree BBR may legitimately have no version field. The same release gate
# must still validate the actual ELF, matching kernel, and BBR identity.
native_lock="$lock_dir/native.json"
PYTHONPATH="$repo_root/scripts" python3 - "$lock_dir/source-lock.json" "$native_lock" "$repo_root" <<'PY'
import json
import pathlib
import sys
from unittest import mock
import source_lock

source, output, repo = map(pathlib.Path, sys.argv[1:])
lock = json.loads(source.read_text())
bbr = lock["kernel_features"]["bbr3"]
bbr["algorithm"] = None
with mock.patch.object(source_lock, "resolve_git_ref", return_value={"commit": "c" * 40}), \
     mock.patch.object(source_lock, "repository_tree_files", return_value=set()):
    native = source_lock.resolve_bbr_port(source_lock.load_bbr_policy(repo), "6.12")
bbr["ports"]["6.12"] = native | {"version": "6.12.100", "source_sha256": "3" * 64}
output.write_text(json.dumps(lock))
PY
native_digest="$(python3 "$repo_root/scripts/source_lock.py" digest "$native_lock")"
printf '{"schema":1,"source_lock_digest":"%s","components":{}}\n' \
  "$native_digest" > "$temporary/native-artifact.json"
cat > "$temporary/native-patches.txt" <<EOF
patch-report-v3
source_lock_digest=$native_digest
kernel_channel=stable
kernel_series=6.12
kernel_version=6.12.100
kernel_source_sha256=$(printf '3%.0s' {1..64})
bbr_provider=in-tree
assertion_runtime_name=bbr
EOF
sed '/static const char version\[\]/{N;d;}' "$temporary/module.c" > "$temporary/native.c"
cc -c "$temporary/native.c" -o "$openwrt/build_dir/kernel-one/tcp_bbr.ko"
cp "$openwrt/build_dir/kernel-one/tcp_bbr.ko" "$openwrt/build_dir/kernel-two/tcp_bbr.ko"
bash "$repo_root/scripts/collect-build-provenance.sh" \
  fixture "$openwrt" "$native_lock" "$temporary/native-artifact.json" \
  "$temporary/native-patches.txt" "$temporary/runner-report.txt" "$temporary/native"
PROFILE_ROOT_OVERRIDE="$profiles" bash "$repo_root/scripts/verify-firmware-artifacts.sh" \
  fixture "$temporary/native" "$native_lock"
python3 - "$temporary/native/build-provenance.json" <<'PY'
import json
import pathlib
import sys

report = json.loads(pathlib.Path(sys.argv[1]).read_text())
assert all("version" not in entry for entry in report["kernel_modules"]["tcp_bbr"])
PY

echo "Build provenance collection tests passed."
