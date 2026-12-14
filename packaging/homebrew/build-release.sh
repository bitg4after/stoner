#!/bin/sh
# Build the Homebrew release asset from the committed source at REF.
set -eu

if [ "$#" -ne 2 ]; then
    echo "Usage: $0 REF OUTPUT_DIRECTORY" >&2
    exit 2
fi

output=$(cd "$2" && pwd)
cd "$(dirname "$0")/../.."
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
mkdir -p "$temp/source" "$temp/bundle/share/scripts"
git archive --format=tar "$1" > "$temp/source.tar"
tar -xf "$temp/source.tar" -C "$temp/source"
cd "$temp/source"

version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
case "$1" in
    v*) [ "$1" = "v$version" ] || { echo "Tag $1 does not match version $version" >&2; exit 1; } ;;
esac
uv build --wheel --out-dir "$temp/bundle" .
test -f "$temp/bundle/stoner-$version-py3-none-any.whl"
cp -R LICENSE README.md README.ko.md CHANGELOG.md CHANGELOG.ko.md pyproject.toml docs skills tutorial tutorial.sh "$temp/bundle/share/"
cp scripts/demo_data.py "$temp/bundle/share/scripts/"
cp -R native scanner "$temp/bundle/"
mkdir -p "$temp/bundle/src/stoner"
cp -R src/stoner/shared "$temp/bundle/src/stoner/"
asset="$output/stoner-$version-homebrew.tar.gz"
tar -czf "$asset" -C "$temp/bundle" .
shasum -a 256 "$asset"
