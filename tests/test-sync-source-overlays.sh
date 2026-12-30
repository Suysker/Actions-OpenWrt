#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

# Use a private policy copy when synthesizing matched recipe fingerprints.
# Same repository URL can deliberately have multiple independent locked refs.
fixture_repo="$tmpdir/policy-repo"
mkdir -p "$fixture_repo"
cp -a "$repo_root/scripts" "$repo_root/profiles" "$repo_root/patchsets" "$repo_root/feeds.custom.conf" "$fixture_repo/"
contract="$fixture_repo/profiles/common/source-overlays.json"
origins="$tmpdir/origins"
openwrt="$tmpdir/openwrt"
mkdir -p "$origins" "$openwrt"

PYTHONPATH="$repo_root/scripts" python3 - "$contract" "$origins" "$openwrt" <<'PY'
import json
import pathlib
import sys
from sync_recipe_source import recipe_parts, sha256, source_digest

contract = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
origins = pathlib.Path(sys.argv[2])
openwrt = pathlib.Path(sys.argv[3])
for repository in contract["repositories"]:
    identifier = repository["id"]
    origin = origins / identifier
    for mapping in repository["mappings"]:
        source = origin / mapping["source"]
        target = openwrt / mapping["target"]
        marker = f'{identifier}:{mapping["source"]}->{mapping["target"]}\n'
        if mapping["kind"] == "tree":
            source.mkdir(parents=True, exist_ok=True)
            target.mkdir(parents=True, exist_ok=True)
            (source / "overlay-fixture.txt").write_text(marker, encoding="utf-8")
            (target / "old-fixture.txt").write_text(
                "must-be-removed\n", encoding="utf-8"
            )
        elif mapping["kind"] == "recipe-source":
            (source / "patches").mkdir(parents=True, exist_ok=True)
            (target / "patches").mkdir(parents=True, exist_ok=True)
            canonical = f"PKG_NAME:=fixture\nPKG_VERSION:=2.0\nPKG_RELEASE:=2\nPKG_HASH:={'b'*64}\nUPSTREAM_ONLY:=yes\n"
            local = f"PKG_NAME:=fixture\nPKG_VERSION:=1.0\nPKG_RELEASE:=1\nPKG_HASH:={'a'*64}\nLOCAL_INTEGRATION:=keep\n"
            (source / "Makefile").write_text(canonical)
            (target / "Makefile").write_text(local)
            (source / "patches/100-official.patch").write_text("fixed\n")
            (target / "patches/100-official.patch").write_text("old\n")
            (target / "patches/200-nonproduct.patch").write_text("unused\n")
            (target / "integration.txt").write_text(marker)
            mapping["recipe_contract"] = {"local_sha256": recipe_parts(local)[2], "upstream_sha256": recipe_parts(canonical)[2], "local_source_sha256": source_digest(recipe_parts(local)[1])}
            mapping["patch_policy"] = {"100-official.patch": {"sha256": sha256(b"old\n"), "action": "replace"}, "200-nonproduct.patch": {"sha256": sha256(b"unused\n"), "action": "drop"}}
        elif mapping["kind"] == "file":
            source.parent.mkdir(parents=True, exist_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(marker, encoding="utf-8")
            source.chmod(0o755)
            target.write_text("must-be-replaced\n", encoding="utf-8")
            target.chmod(0o600)
        else:
            raise AssertionError(f'unsupported fixture kind: {mapping["kind"]}')
    unrelated = origin / "fixture-unrelated" / identifier
    unrelated.mkdir(parents=True, exist_ok=True)
    (unrelated / "must-not-copy.txt").write_text("unrelated\n", encoding="utf-8")
pathlib.Path(sys.argv[1]).write_text(json.dumps(contract))
PY

mapfile -t overlay_ids < <(
  python3 - "$contract" <<'PY'
import json
import pathlib
import sys

contract = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
for repository in contract["repositories"]:
    print(repository["id"])
PY
)

commits="$tmpdir/commits.tsv"
: > "$commits"
for identifier in "${overlay_ids[@]}"; do
  origin="$origins/$identifier"
  git -C "$origin" init -q
  git -C "$origin" config user.name fixture
  git -C "$origin" config user.email fixture@example.invalid
  git -C "$origin" add .
  git -C "$origin" commit -qm fixture
  printf '%s\t%s\n' "$identifier" "$(git -C "$origin" rev-parse HEAD)" \
    >> "$commits"
done
git -C "$openwrt" init -q

lock="$tmpdir/source-lock.json"
PYTHONPATH="$repo_root/tests:$repo_root/scripts" python3 - "$contract" "$commits" "$lock" \
  "$repo_root/tests/fixtures/artifact-applicator/source-lock.json" "$repo_root" <<'PY'
import json
import pathlib
import sys

contract = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
commits = dict(
    line.split("\t", 1)
    for line in pathlib.Path(sys.argv[2]).read_text(encoding="utf-8").splitlines()
)
lock = json.loads(pathlib.Path(sys.argv[4]).read_text(encoding="utf-8"))
from source_lock_fixtures import inject_current_contracts
inject_current_contracts(lock, pathlib.Path(sys.argv[5]))
lock["source_overlays"] = {}
for repository in contract["repositories"]:
    identifier = repository["id"]
    lock["source_overlays"][identifier] = {
        "url": repository["url"],
        "requested_ref": repository["ref"],
        "resolved_ref": f'refs/heads/{repository["ref"]}',
        "commit": commits[identifier],
        "mappings": repository["mappings"],
    }
    if any(mapping["kind"] == "recipe-source" for mapping in repository["mappings"]):
        lock["source_overlays"][identifier]["security_content_sha256"] = "a" * 64
pathlib.Path(sys.argv[3]).write_text(
    json.dumps(lock, indent=2) + "\n", encoding="utf-8"
)
PY

git_config="$tmpdir/gitconfig"
declare -A fixture_origin_by_url=()
while IFS=$'\t' read -r identifier url; do
  if [ -n "${fixture_origin_by_url[$url]:-}" ]; then
    shared="${fixture_origin_by_url[$url]}"
    sha="$(git -C "$origins/$identifier" rev-parse HEAD)"
    git -C "$shared" fetch -q "$origins/$identifier" "$sha"
    git -C "$shared" update-ref "refs/heads/fixture-$identifier" "$sha"
  else
    fixture_origin_by_url["$url"]="$origins/$identifier"
    git config --file "$git_config" url."$origins/$identifier".insteadOf "$url"
  fi
done < <(
  python3 - "$contract" <<'PY'
import json
import pathlib
import sys

contract = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
for repository in contract["repositories"]:
    print(f'{repository["id"]}\t{repository["url"]}')
PY
)

GIT_CONFIG_GLOBAL="$git_config" GIT_CONFIG_NOSYSTEM=1 \
  bash "$fixture_repo/scripts/sync-source-overlays.sh" \
  apply-lock "$lock" "$openwrt"

python3 - "$contract" "$openwrt" <<'PY'
import json
import pathlib
import stat
import sys

contract = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
openwrt = pathlib.Path(sys.argv[2])
for repository in contract["repositories"]:
    identifier = repository["id"]
    for mapping in repository["mappings"]:
        target = openwrt / mapping["target"]
        expected = f'{identifier}:{mapping["source"]}->{mapping["target"]}\n'
        if mapping["kind"] == "recipe-source":
            assert (target / "integration.txt").read_text() == expected
            recipe = (target / "Makefile").read_text()
            assert "PKG_VERSION:=2.0" in recipe and "PKG_RELEASE:=2" in recipe
            assert "LOCAL_INTEGRATION:=keep" in recipe and "UPSTREAM_ONLY" not in recipe
            assert (target / "patches/100-official.patch").read_text() == "fixed\n"
            assert not (target / "patches/200-nonproduct.patch").exists()
            continue
        observed = target / "overlay-fixture.txt" if mapping["kind"] == "tree" else target
        actual = observed.read_text(encoding="utf-8")
        if actual != expected:
            raise AssertionError(f"incorrect overlay marker for {mapping['target']}")
        if mapping["kind"] == "tree" and (target / "old-fixture.txt").exists():
            raise AssertionError(f"old overlay target survived: {mapping['target']}")
        if mapping["kind"] == "file" and stat.S_IMODE(target.stat().st_mode) != 0o755:
            raise AssertionError(f"file mode was not preserved: {mapping['target']}")
    if (openwrt / "fixture-unrelated" / identifier).exists():
        raise AssertionError(f"unrelated source was copied: {identifier}")
PY

python3 - "$lock" "$tmpdir/unsafe-lock.json" <<'PY'
import json
import sys

lock = json.load(open(sys.argv[1], encoding="utf-8"))
identifier = next(iter(lock["source_overlays"]))
lock["source_overlays"][identifier]["mappings"][0]["target"] = "../../outside"
with open(sys.argv[2], "w", encoding="utf-8") as output:
    json.dump(lock, output)
PY
unsafe_identifier="$(
  python3 - "$lock" <<'PY'
import json
import sys

lock = json.load(open(sys.argv[1], encoding="utf-8"))
print(next(iter(lock["source_overlays"])))
PY
)"
if GIT_CONFIG_GLOBAL="$git_config" GIT_CONFIG_NOSYSTEM=1 \
  bash "$fixture_repo/scripts/sync-source-overlays.sh" apply-lock \
  "$tmpdir/unsafe-lock.json" "$openwrt" > "$tmpdir/unsafe.out" 2>&1; then
  echo "source overlay sync accepted a lock that differs from its contract" >&2
  exit 1
fi
grep -Fq "source overlay $unsafe_identifier mappings differ" "$tmpdir/unsafe.out"
[ ! -e "$tmpdir/outside" ]

echo "Source overlay synchronization tests passed."
