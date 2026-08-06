"""Fetch and vendor a trimmed copy of the Immich OpenAPI spec for contract tests.

Not run in CI. Use this to refresh tests/contract/immich-openapi-<tag>.json when the
project's target Immich version changes. See .claude/phases/decisions.md (D6) for why
the trim keeps `servers`/`info` alongside `paths`/`components.schemas`, and strips
descriptive prose.

Usage:
    python3 scripts/fetch_openapi_spec.py v3.1.0
"""

import json
import sys
import urllib.request
from pathlib import Path

SPEC_URL_TEMPLATE = "https://raw.githubusercontent.com/immich-app/immich/{tag}/open-api/immich-openapi-specs.json"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "tests" / "contract"

# Keys removed wherever they appear as documentation keywords (siblings of
# "type"/"$ref" describing a schema or parameter) — irrelevant to matching HTTP
# calls against the schema.
_PROSE_KEYS = {"description", "example", "examples", "summary"}


def _strip_prose(node: object, in_properties: bool = False) -> object:
    """Recursively drop documentation-only keys from a JSON-decoded spec node.

    The same names in _PROSE_KEYS can also appear as legitimate schema *property
    names* inside a "properties" mapping (e.g. AlbumResponseDto.properties.description
    is a real field, not documentation) — those must be kept, since the contract
    test validates request body keys against this property list. in_properties
    tracks whether `node` is the immediate value of a "properties" key.
    """
    if isinstance(node, dict):
        result = {}
        for key, value in node.items():
            if not in_properties and key in _PROSE_KEYS:
                continue
            result[key] = _strip_prose(value, in_properties=(key == "properties"))
        return result
    if isinstance(node, list):
        return [_strip_prose(item) for item in node]
    return node


def build_trimmed_spec(full_spec: dict) -> dict:
    trimmed = {
        "info": full_spec["info"],
        "servers": full_spec["servers"],
        "paths": full_spec["paths"],
        "components": {"schemas": full_spec.get("components", {}).get("schemas", {})},
    }
    return _strip_prose(trimmed)


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python3 scripts/fetch_openapi_spec.py <tag, e.g. v3.1.0>", file=sys.stderr)
        return 2
    tag = sys.argv[1]
    version = tag.lstrip("v")

    url = SPEC_URL_TEMPLATE.format(tag=tag)
    with urllib.request.urlopen(url) as response:  # noqa: S310 - trusted, hardcoded host
        full_spec = json.load(response)

    if full_spec.get("info", {}).get("version") != version:
        print(
            f"error: fetched spec info.version={full_spec.get('info', {}).get('version')!r} "
            f"does not match requested tag {tag!r}",
            file=sys.stderr,
        )
        return 1

    trimmed = build_trimmed_spec(full_spec)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"immich-openapi-{tag}.json"
    out_path.write_text(json.dumps(trimmed, indent=2, sort_keys=True) + "\n")
    print(f"wrote {out_path} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
