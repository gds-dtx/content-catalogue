"""Check the catalogue before a change merges.

The JSON Schemas check each file's shape. This also checks what a schema
cannot: that each entry's id matches its file name, that its type, groups,
scope, tags and professions come from vocabularies.yml, that only
tool-layout entries carry a version and links, that every id
the catalogue refers to exists, that no id is one the site reserves, that
only entries with a page set a layout, and that each hosted source's
directory has a guidance.yml listing the pages its layout numbers.

Exits 1 and lists every problem it finds. Warnings, such as a requirement
page with no summary, are listed but do not fail the check.
"""

import json
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
VOCABULARY_NAMES = ("groups", "types", "scope", "professions", "tags")
LAYOUTS = ("requirements", "policy", "guide", "steps", "tool", "generic", "media")
# Addresses the site uses itself: /all/ lists every entry.
RESERVED_IDS = ("all",)
# The guidance.yml key that lists a layout's pages, in numbered order.
SEQUENCE_KEYS = {"requirements": "requirements", "steps": "steps"}


def load_yaml(path: Path, errors: list[str]):
    try:
        with path.open(encoding="utf-8") as file:
            return yaml.safe_load(file)
    except (OSError, yaml.YAMLError) as exc:
        errors.append(f"{path.relative_to(ROOT)}: cannot read: {exc}")
        return None


def validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads((ROOT / "schema" / name).read_text(encoding="utf-8")))


def schema_errors(check: Draft202012Validator, data, name: str) -> list[str]:
    found = sorted(check.iter_errors(data), key=lambda e: [str(p) for p in e.absolute_path])
    return [
        f"{name}: {'/'.join(str(p) for p in error.absolute_path) or '(top level)'}: {error.message}"
        for error in found
    ]


def check_vocabularies(vocabularies, errors: list[str]) -> tuple[dict[str, set[str]], dict[str, str]]:
    """The known values of each vocabulary, and each type's layout."""
    layouts: dict[str, str] = {}
    if not isinstance(vocabularies, dict):
        errors.append("vocabularies: expected a mapping of groups, types, scope, professions and tags")
        return {name: set() for name in VOCABULARY_NAMES}, layouts
    known = {}
    for name in VOCABULARY_NAMES:
        values = vocabularies.get(name)
        if not isinstance(values, dict) or not values:
            errors.append(f"vocabularies: '{name}' must list at least one value")
            known[name] = set()
            continue
        for key, value in values.items():
            if not isinstance(value, dict) or not value.get("label"):
                errors.append(f"vocabularies: {name}.{key} needs a label")
            if name == "types" and isinstance(value, dict):
                if value.get("layout") not in LAYOUTS:
                    errors.append(
                        f"vocabularies: types.{key} needs a layout of {', '.join(LAYOUTS)}"
                    )
                layouts[key] = value.get("layout")
        known[name] = set(values)
    return known, layouts


def front_matter(path: Path) -> dict:
    """A Markdown page's front matter, or an empty mapping if it has none."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        data = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def check_hosted(name: str, directory: Path, layout: str, errors: list[str], warnings: list[str]) -> None:
    """That a hosted requirements or steps entry lists its pages, and they exist."""
    key = SEQUENCE_KEYS.get(layout)
    if key is None:
        return
    manifest_path = directory / "guidance.yml"
    manifest = load_yaml(manifest_path, errors)
    if not isinstance(manifest, dict):
        return
    manifest_name = str(manifest_path.relative_to(ROOT))
    pages = manifest.get(key)
    if not isinstance(pages, list) or not pages or not all(isinstance(p, str) for p in pages):
        errors.append(f"{name}: the {layout} layout needs '{key}' in {manifest_name}: a list of its pages, in order")
        return
    content = directory / str(manifest.get("content_dir") or ".")
    for page in pages:
        path = content / page
        if not path.is_file():
            errors.append(f"{manifest_name}: {key} page {page} does not exist")
        elif layout == "requirements" and not str(front_matter(path).get("summary") or "").strip():
            warnings.append(f"{path.relative_to(ROOT)}: no summary in its front matter, so none on the front page's list")


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    catalogue = load_yaml(ROOT / "catalogue.yml", errors)
    if catalogue is None:
        return report(errors)
    errors += schema_errors(validator("catalogue.schema.json"), catalogue, "catalogue.yml")
    if errors:
        return report(errors)

    known, layouts = check_vocabularies(load_yaml(ROOT / catalogue["vocabularies"], errors), errors)

    entry_check = validator("entry.schema.json")
    # Every entry file's id is its file name, so a reference to it resolves
    # even when the file itself has problems: one broken entry is reported
    # once, not again by every entry that relates to it.
    entry_ids = set()
    entries = {}
    for path in sorted((ROOT / catalogue["entries"]).glob("*.yml")):
        name = str(path.relative_to(ROOT))
        entry_ids.add(path.stem)
        entry = load_yaml(path, errors)
        if entry is None:
            continue
        problems = schema_errors(entry_check, entry, name)
        errors += problems
        if problems:
            continue
        if entry["id"] != path.stem:
            errors.append(f"{name}: id '{entry['id']}' must match the file name '{path.stem}'")
        if entry["id"] in RESERVED_IDS:
            errors.append(f"{name}: id '{entry['id']}' is an address the site uses itself")
        entries[path.stem] = (name, entry)

    if not entry_ids:
        errors.append(f"{catalogue['entries']}: no entries found")

    for entry_id, (name, entry) in entries.items():
        if entry["type"] not in known["types"]:
            errors.append(f"{name}: type '{entry['type']}' is not in vocabularies.yml")
        if layouts.get(entry["type"]) != "tool":
            for field in ("version", "links"):
                if field in entry:
                    errors.append(f"{name}: {field} is only for tool-layout types (resource, product)")
        if entry["scope"] not in known["scope"]:
            errors.append(f"{name}: scope '{entry['scope']}' is not in vocabularies.yml")
        # Groups and professions may be left out: an entry in no group is not
        # listed in any section, and one with no professions is not shown
        # under any profession's filter.
        for field in ("groups", "tags", "professions"):
            for value in entry.get(field, []):
                if value not in known[field]:
                    errors.append(f"{name}: {field} value '{value}' is not in vocabularies.yml")
        for related in entry.get("related", []):
            if related == entry_id:
                errors.append(f"{name}: an entry cannot be related to itself")
            elif related not in entry_ids:
                errors.append(f"{name}: related entry '{related}' does not exist")
        source = entry["source"]
        if "layout" in entry and source["type"] == "external":
            errors.append(f"{name}: an external entry has no page, so cannot set a layout")
        if source["type"] == "hosted":
            directory = ROOT / source["path"]
            if not (directory / "guidance.yml").is_file():
                errors.append(f"{name}: {source['path']}/guidance.yml does not exist")
            else:
                layout = entry.get("layout") or layouts.get(entry["type"])
                check_hosted(name, directory, layout, errors, warnings)
        seen = {source["path"]}
        for part in source.get("parts", []):
            if part["path"] in seen:
                errors.append(f"{name}: source part {part['path']} is listed twice, or is the source's own path")
            seen.add(part["path"])

    return report(errors, warnings, count=len(entry_ids))


def report(errors: list[str], warnings: list[str] | None = None, count: int = 0) -> int:
    if warnings:
        print(f"{len(warnings)} warning(s):", file=sys.stderr)
        for warning in warnings:
            print(f"  {warning}", file=sys.stderr)
    if errors:
        print(f"{len(errors)} problem(s):", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)
        return 1
    print(f"Catalogue is valid: {count} entries.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
