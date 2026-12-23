"""Tie both LuCI packages to an upstream revision containing GHSA-788h-w5m4-j5xv."""
import re
from pathlib import Path

from source_lock import api_json

FIX = "93b05e0b65d91c23c5aa8fdde378df1f174ec71d"
REQUIRED = {"uhttpd", "uhttpd-mod-ubus"}


def prove_source(makefile: Path) -> dict:
    text = makefile.read_text()
    def field(key, pattern):
        matches = re.findall(rf"^{key}:=({pattern})[ \t]*$", text, re.M)
        if len(matches) != 1:
            raise ValueError(f"missing or ambiguous uhttpd {key}")
        return matches[0]
    rev = field("PKG_SOURCE_VERSION", "[0-9a-f]{40}")
    date = field("PKG_SOURCE_DATE", r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
    release = field("PKG_RELEASE", r"[0-9]+")
    # Don't trust a newer date alone. Normal known-good builds make no request.
    if rev != FIX:
        if date < "2026-11-05":
            raise ValueError("uhttpd predates the upstream security fix")
        comparison = api_json(f"https://api.github.com/repos/openwrt/uhttpd/compare/{FIX}...{rev}?per_page=1")
        if comparison.get("status") != "ahead" or comparison.get("merge_base_commit", {}).get("sha") != FIX:
            raise ValueError("uhttpd source does not descend from the security fix")
    return {"source": rev, "date": date, "release": release, "verified_ancestor": FIX}


def verify_packages(manifest: str, proof: dict) -> None:
    if not isinstance(proof, dict) or proof.get("verified_ancestor") != FIX:
        raise ValueError("missing uhttpd source verification")
    rev, date, release = (proof.get(k, "") for k in ("source", "date", "release"))
    if not re.fullmatch("[0-9a-f]{40}", rev) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not re.fullmatch(r"\d+", release):
        raise ValueError("invalid uhttpd package identity")
    seen = set()
    for line in manifest.splitlines():
        fields = line.split()
        if not fields or (fields[0] != "uhttpd" and not fields[0].startswith("uhttpd-mod-")):
            continue
        name = fields[0]
        if name in seen or len(fields) != 3 or fields[1] != "-":
            raise ValueError(f"ambiguous uhttpd manifest entry: {name}")
        # LEDE opkg manifest: YYYY-MM-DD-<git abbreviation>-<package release>.
        match = re.fullmatch(re.escape(date) + r"-([0-9a-f]{8,40})-" + re.escape(release), fields[2])
        if not match or not rev.startswith(match[1]):
            raise ValueError(f"{name}: {fields[2]} does not match verified uhttpd source {rev[:8]}")
        seen.add(name)
    if REQUIRED - seen:
        raise ValueError(f"missing uhttpd packages: {', '.join(sorted(REQUIRED - seen))}")
