#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fixture="$repo_root/tests/fixtures/artifact-applicator"
tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

cp -a "$fixture/openwrt" "$tmpdir/openwrt"
cp "$fixture/source-lock.json" "$tmpdir/source-lock.json"
python3 "$repo_root/tests/source_lock_fixtures.py" \
  "$tmpdir/source-lock.json" "$repo_root"
# Synthesize the canonical recipes accepted by the normal provider contract.
PYTHONPATH="$repo_root/scripts" python3 - "$repo_root" "$tmpdir/openwrt" "$tmpdir/source-lock.json" <<'PYFIX'
import json, sys
from pathlib import Path
import source_lock, apply_source_lock_artifacts as apply
root, openwrt, lock = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
artifacts = json.loads(lock.read_text())["upstream_artifacts"]
providers = apply.provider_contract(root)
for name, policy in source_lock.load_source_upstreams(root).items():
    if policy["mode"] != "direct": continue
    path = openwrt / providers[name]["makefile"]
    path.parent.mkdir(parents=True, exist_ok=True)
    old = artifacts[name]["version"].rsplit(".", 1)[0] + ".0"
    path.write_text(f"PKG_VERSION:={old}\nPKG_SOURCE_URL:=https://codeload.github.com/{policy['repository']}/tar.gz/{policy['tag_prefix']}$(PKG_VERSION)?\nPKG_HASH:={'0'*64}\ndefine Package/{providers[name]['package']}\nendef\n")
PYFIX
bash "$repo_root/scripts/apply-source-lock-artifacts.sh" \
  "$tmpdir/openwrt" "$tmpdir/source-lock.json" "$tmpdir/report.json"

grep -Fxq 'PKG_VERSION:=3.4.2' "$tmpdir/openwrt/feeds/packages/net/haproxy/Makefile"
grep -Fxq 'PKG_HASH:=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' \
  "$tmpdir/openwrt/feeds/packages/net/haproxy/Makefile"
grep -Fxq 'PKG_VERSION:=0.107.78' "$tmpdir/openwrt/feeds/kenzo/adguardhome/Makefile"
grep -Fxq 'FRONTEND_HASH:=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc' \
  "$tmpdir/openwrt/feeds/kenzo/adguardhome/Makefile"
grep -Fxq 'GEOIP_VER:=202601010001' "$tmpdir/openwrt/feeds/xiaorouji/v2ray-geodata/Makefile"
grep -Fxq 'GEOSITE_VER:=202601010002' "$tmpdir/openwrt/feeds/xiaorouji/v2ray-geodata/Makefile"
grep -Fxq '  URL:=https://github.com/Loyalsoldier/geoip/releases/download/202601010001/' \
  "$tmpdir/openwrt/feeds/xiaorouji/v2ray-geodata/Makefile"
grep -Fxq '  HASH:=dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd' \
  "$tmpdir/openwrt/feeds/xiaorouji/v2ray-geodata/Makefile"
grep -Fxq '  URL:=https://github.com/Loyalsoldier/v2ray-rules-dat/releases/download/202601010002/' \
  "$tmpdir/openwrt/feeds/xiaorouji/v2ray-geodata/Makefile"
grep -Fxq '  HASH:=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee' \
  "$tmpdir/openwrt/feeds/xiaorouji/v2ray-geodata/Makefile"
if grep -Eq 'HASH:=skip|releases/latest/download' \
  "$tmpdir/openwrt/feeds/xiaorouji/v2ray-geodata/Makefile"; then
  echo "geodata applicator left mutable or unchecked metadata" >&2
  exit 1
fi
python3 - "$tmpdir/report.json" <<'PY'
import json
import sys
report = json.load(open(sys.argv[1], encoding="utf-8"))
assert report["schema"] == 1
assert report["source_lock_digest"].startswith("sha256:")
assert set(report["components"]) == {"haproxy", "adguardhome", "v2ray-geodata", "xray-core", "smartdns", "mosdns", "ddns-go"}
for name in ("xray-core", "smartdns", "mosdns", "ddns-go"):
    assert len(report["components"][name]["changes"]) == 3
PY

# Multiple matching metadata fields must fail instead of editing ambiguously.
cp -a "$fixture/openwrt" "$tmpdir/ambiguous"
printf '\nPKG_HASH:=9999999999999999999999999999999999999999999999999999999999999999\n' \
  >> "$tmpdir/ambiguous/feeds/packages/net/haproxy/Makefile"
if bash "$repo_root/scripts/apply-source-lock-artifacts.sh" \
  "$tmpdir/ambiguous" "$tmpdir/source-lock.json" "$tmpdir/ambiguous-report.json" \
  >"$tmpdir/ambiguous.out" 2>&1; then
  echo "artifact applicator accepted ambiguous package metadata" >&2
  exit 1
fi
grep -q 'expected one field' "$tmpdir/ambiguous.out"

# Invalid hashes are never treated as a request to skip verification.
python3 - "$tmpdir/source-lock.json" "$tmpdir/invalid-lock.json" <<'PY'
import json
import sys
lock = json.load(open(sys.argv[1], encoding="utf-8"))
lock["upstream_artifacts"]["haproxy"]["sha256"] = "skip"
json.dump(lock, open(sys.argv[2], "w", encoding="utf-8"))
PY
cp -a "$fixture/openwrt" "$tmpdir/invalid-hash"
if bash "$repo_root/scripts/apply-source-lock-artifacts.sh" \
  "$tmpdir/invalid-hash" "$tmpdir/invalid-lock.json" "$tmpdir/invalid-report.json" \
  >"$tmpdir/invalid.out" 2>&1; then
  echo "artifact applicator accepted PKG_HASH:=skip semantics" >&2
  exit 1
fi
grep -Eq 'not a SHA256 digest|not an exact SHA256' "$tmpdir/invalid.out"

# A known competing provider must be removed before metadata application.
cp -a "$fixture/openwrt" "$tmpdir/conflict"
mkdir -p "$tmpdir/conflict/feeds/packages/net/adguardhome"
touch "$tmpdir/conflict/feeds/packages/net/adguardhome/Makefile"
if bash "$repo_root/scripts/apply-source-lock-artifacts.sh" \
  "$tmpdir/conflict" "$tmpdir/source-lock.json" "$tmpdir/conflict-report.json" \
  >"$tmpdir/conflict.out" 2>&1; then
  echo "artifact applicator accepted conflicting providers" >&2
  exit 1
fi
grep -q 'conflicting adguardhome provider' "$tmpdir/conflict.out"

echo "Locked artifact applicator tests passed."
