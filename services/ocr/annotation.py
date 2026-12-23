"""Mistral's `document_annotation_format`: the caller's JSON Schema in, one JSON object out.

There a language model writes that object. Here every value is a field that was read on a page (document.v1 `fields`),
found by its label: the name of the property, its `title` or its `description`. A property without such a field is
null, also where the schema wants a string. Whatever a person should look at is named in `warnings`.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from fastapi import HTTPException

OPTION = "document_annotation_format"
MAX_PROPERTIES, MAX_DEPTH, MAX_LABEL = 200, 5, 200  # labels are compared with every field
_KINDS = ("string", "number", "integer", "object")
_AMOUNT = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _refuse(why: str) -> HTTPException:
    return HTTPException(400, f"{OPTION}: {why}")


def _bare(text: object) -> str:
    """What two spellings of one label share."""
    return re.sub(r"[\s:*/()]", "", unicodedata.normalize("NFKC", str(text))).casefold()


class Annotation:
    """The part of a JSON Schema that is used here, checked before a page is read."""

    def __init__(self, given: Mapping[str, Any]):
        wrapped = given.get("json_schema")
        schema = wrapped.get("schema") if isinstance(wrapped, Mapping) else None
        if given.get("type") != "json_schema" or not isinstance(schema, Mapping):
            raise _refuse('{"type": "json_schema", "json_schema": {"name": ..., "schema": {...}}} is required')
        self.root = schema
        self.count = 0
        self.tree = self._node(schema, "", 0)
        if self.tree["kind"] != "object":
            raise _refuse("the schema has to describe an object")

    def _node(self, given: Any, path: str, depth: int) -> dict[str, Any]:
        """A schema -> {kind, labels, enum, properties, rest}; what cannot be filled from fields is refused."""
        self.count += 1
        if self.count > MAX_PROPERTIES or depth > MAX_DEPTH:
            raise _refuse(f"up to {MAX_PROPERTIES} properties, nested up to {MAX_DEPTH} deep")
        schema = given
        labels = [schema.get(name) for name in ("title", "description")] if isinstance(schema, Mapping) else []
        for _ in range(MAX_DEPTH):  # what the SDK helpers write for an optional or a nested value
            if not isinstance(schema, Mapping):
                break
            options = schema.get("anyOf") or schema.get("oneOf")
            if isinstance(options, list):
                options = [option for option in options if option != {"type": "null"}]
                schema = options[0] if len(options) == 1 else None
            elif isinstance(schema.get("$ref"), str):
                schema = self._definition(schema["$ref"])
            else:
                break
        where = path or "the schema"
        if not isinstance(schema, Mapping):
            raise _refuse(f"{where}: one type is required")
        kinds = schema.get("type", "object" if "properties" in schema else "string")
        kinds = [kind for kind in (kinds if isinstance(kinds, list) else [kinds]) if kind != "null"]
        if len(kinds) != 1 or kinds[0] not in _KINDS:
            raise _refuse(f"{where}: type has to be one of {', '.join(_KINDS)}; lists and checkboxes are not read as fields")
        node: dict[str, Any] = {"kind": kinds[0], "enum": schema.get("enum"),
                                "labels": [label[:MAX_LABEL] for label in labels if isinstance(label, str)]}
        if node["enum"] is not None and not isinstance(node["enum"], list):
            raise _refuse(f"{where}: enum has to be a list")
        if node["kind"] == "object":
            properties, rest = schema.get("properties", {}), schema.get("additionalProperties")
            if not isinstance(properties, Mapping):
                raise _refuse(f"{where}: properties has to be an object")
            node["properties"] = {name: self._node(part, f"{path}.{name}".lstrip("."), depth + 1)
                                  for name, part in properties.items()}
            # an object that names nothing asks for whatever there is
            if rest is None:
                rest = not properties
            node["rest"] = None if rest is False else self._node({} if rest is True else rest, f"{where} (others)",
                                                                 depth + 1)
            if node["rest"] and node["rest"]["kind"] == "object":
                raise _refuse(f"{where}: additionalProperties cannot be objects")
        return node

    def _definition(self, reference: str) -> Any:
        found: Any = self.root
        for part in reference.removeprefix("#/").split("/"):
            found = found.get(part) if isinstance(found, Mapping) else None
        return found

    def fill(self, pages: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """-> (the object, warnings)"""
        fields = [{**field, "page": page["page"], "label": _bare(field["key"])} for page in pages
                  for field in page["fields"]]
        filling = _Filling(fields, pages[0]["page"], _names(self.tree))
        return filling.object(self.tree, ""), filling.warnings


def _names(node: Mapping[str, Any]) -> set[str]:
    """Every label that is asked for."""
    found: set[str] = set()
    for name, part in node.get("properties", {}).items():
        found |= {_bare(name), *map(_bare, part["labels"])} | _names(part)
    return found


# from the surest to the loosest way in which a label asked for can be the one on the page
def _equal(asked: str, read: str) -> bool:
    return asked == read


def _contained(asked: str, read: str) -> bool:
    return min(len(asked), len(read)) >= 2 and (asked in read or read in asked)


def _alike(asked: str, read: str) -> bool:
    """One character misread in four."""
    matcher = difflib.SequenceMatcher(None, asked, read)
    return min(len(asked), len(read)) >= 3 and matcher.real_quick_ratio() >= 0.75 and matcher.ratio() >= 0.75


WAYS: tuple[Callable[[str, str], bool], ...] = (_equal, _contained, _alike)


class _Filling:
    def __init__(self, fields: Sequence[dict[str, Any]], page: int, asked: set[str]):
        # in a table with its labels on top, the label of the next column stands where a value would
        self.fields = [field for field in fields if field["label"] and _bare(field["value"]) not in asked]
        self.page = page
        self.used: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []

    def warn(self, code: str, path: str, field: Mapping[str, Any] | None = None, **more: Any) -> None:
        self.warnings.append({"page": field["page"] if field else self.page, "code": f"annotation_{code}",
                              "field": path, **more})

    def object(self, node: Mapping[str, Any], path: str) -> dict[str, Any]:
        out = {}
        for name, part in node["properties"].items():
            at = f"{path}.{name}".lstrip(".")
            out[name] = self.object(part, at) if part["kind"] == "object" else self.value(name, part, at)
        if node["rest"]:
            for field in [field for field in self.fields if field not in self.used]:
                if field["key"] not in out:
                    out[field["key"]] = self.convert(field, node["rest"], field["key"])
                elif field["value"]:
                    self.warn("repeated", field["key"], field)
        return out

    def value(self, name: str, node: Mapping[str, Any], path: str) -> Any:
        labels = [label for label in map(_bare, (name, *node["labels"])) if label]
        for way in WAYS:
            for label in labels:
                hits = [field for field in self.fields if way(label, field["label"])]
                written = [field for field in hits if field["value"]] or hits[:1]
                if len({field["value"] for field in written}) > 1:
                    self.warn("ambiguous", path, written[0], labels=sorted({field["key"] for field in written}))
                    return None
                if written:
                    self.used += hits
                    if way is not _equal:
                        self.warn("label", path, written[0], labels=[written[0]["key"]])
                    return self.convert(written[0], node, path)
        self.warn("missing", path)
        return None

    def convert(self, field: Mapping[str, Any], node: Mapping[str, Any], path: str) -> Any:
        """The text of a field as the type asked for; None, and a warning, where it is not one."""
        text: str = field["value"]
        value: Any = text
        if node["kind"] != "string":
            value = _number(text, node["kind"] == "integer")
        if node["enum"] is not None:
            value = next((option for option in node["enum"] if option is not None and _bare(option) == _bare(value)), None)
        if value is None and text:
            self.warn("type", path, field)
        elif field["review"]:
            self.warn("review", path, field)
        return value


def _number(text: str, whole: bool) -> int | float | None:
    """The one number in a text such as "230 公斤"; None when there are several, as in a date."""
    plain = unicodedata.normalize("NFKC", text).strip()
    found = _AMOUNT.findall(plain)
    if len(found) != 1 or len(found[0]) > 15:  # past 15 digits a JSON number loses some
        return None
    amount = float(found[0].replace(",", "")) * (-1 if plain.startswith("-") else 1)
    if amount.is_integer():
        return int(amount)
    return None if whole else amount
