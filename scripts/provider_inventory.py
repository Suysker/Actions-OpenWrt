#!/usr/bin/env python3
"""Inspect the native feed index and installation links for contracted providers."""

import pathlib
import re
import sys


def rows(contract):
    return [line.split("\t") for line in contract.read_text().splitlines()
            if line and not line.startswith("#")]


def index(path):
    source = None
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("Source-Makefile: "):
            source = line.split(":", 1)[1].strip()
        elif source and line.startswith("Package: "):
            yield source, line.split(":", 1)[1].strip()


def relative_feed(path):
    return re.fullmatch(r"feeds/[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)+/Makefile", path)


def conflicts(root, contract):
    by_package = {package: (component, expected) for component, package, expected, _ in contract}
    by_source = {}
    for component, package, expected, _ in contract:
        by_source.setdefault(pathlib.PurePosixPath(expected).parent.name, set()).add(expected)
    protected = {expected for _, _, expected, _ in contract}
    found = set()

    def candidate(source, package):
        if not relative_feed(source) or ".." in pathlib.PurePosixPath(source).parts:
            raise ValueError(f"unsafe feed recipe from index: {source}")
        component, expected = by_package[package]
        if source == expected or not (root / source).is_file():
            return
        if source in protected:
            raise ValueError(f"contracted providers overlap for {package}: {source} and {expected}")
        found.add((component, str(pathlib.PurePosixPath(source).parent)))

    source_packages = {}
    for feed_index in sorted((root / "feeds").glob("*.index")):
        for source, package in index(feed_index):
            source_packages.setdefault(source, set()).add(package)
            if package in by_package:
                candidate(source, package)
    # The native installer independently looks up source directory names.
    # Refuse collisions even when a source no longer exposes the package the
    # contract names: silently deleting a distinct package would be unsafe.
    for source, packages in source_packages.items():
        source_name = pathlib.PurePosixPath(source).parent.name
        if source_name in by_source and source not in protected and (root / source).is_file():
            if not any(package in by_package for package in packages):
                raise ValueError(f"unresolved source-name collision for {source_name}: {source}")

    # A broken recipe may not have yielded a package-index record at all.
    # Include literal declarations for matching source basenames, before
    # re-indexing, without assuming a particular feed name.
    for recipe in (root / "feeds").glob("*/**/Makefile"):
        if recipe.parent.name not in by_source or recipe.relative_to(root).parts[1].endswith(".tmp"):
            continue
        source = recipe.relative_to(root).as_posix()
        if source in protected:
            continue
        text = recipe.read_text(errors="replace")
        for package in by_package:
            pattern = re.escape(package)
            if re.search(rf"(?m)^(?:PKG_NAME\s*:?=\s*{pattern}\s*$|define Package/{pattern}(?:\s|/|$))", text):
                candidate(source, package)

    for component, relative in sorted(found):
        print(component, relative, sep="\t")


def installed(root, contract):
    expected_by_package = {package: expected for _, package, expected, _ in contract}
    expected_by_source = {pathlib.PurePosixPath(expected).parent.name: expected
                          for expected in expected_by_package.values()}
    for link in (root / "package/feeds").glob("*/*"):
        expected = expected_by_source.get(link.name)
        if expected:
            if (link / "Makefile").resolve() != (root / expected).resolve():
                raise ValueError(f"installed provider mismatch: {link.relative_to(root)} -> {link.resolve()}; expected {expected}")
            print("installed", link.relative_to(root), expected, sep="\t")
    metadata = root / "tmp/.packageinfo"
    if metadata.is_file():
        matched = set()
        for source, package in index(metadata):
            expected = expected_by_package.get(package)
            if expected:
                if (root / source).resolve() != (root / expected).resolve():
                    raise ValueError(f"installed package mismatch: {package} -> {source}; expected {expected}")
                matched.add(package)
                print("metadata", package, source, expected, sep="\t")
        config = root / ".config"
        if config.is_file():
            for line in config.read_text().splitlines():
                match = re.fullmatch(r"CONFIG_PACKAGE_(.+)=[ym]", line)
                if match and match[1] in expected_by_package and match[1] not in matched:
                    raise ValueError(f"selected package has no verified provider metadata: {match[1]}")


def main():
    mode, root, contract = sys.argv[1:]
    try:
        {"conflicts": conflicts, "installed": installed}[mode](pathlib.Path(root), rows(pathlib.Path(contract)))
    except (OSError, ValueError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
