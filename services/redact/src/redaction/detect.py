"""Personal data in a line of text: what looks like it, and where, as character ranges of that text.

What counts as personal data is not here. It is in rules.toml, and in the file REDACT_RULES_FILE names, which adds to
it. This module is the engine: it reads those rules once, at import, and builds a finder from each. Phone numbers are
found by libphonenumber (the `phonenumbers` package) and a card number's check is python-stdnum's.
"""
from __future__ import annotations

import os
import re
import tomllib
import unicodedata
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import phonenumbers
from stdnum import luhn as stdnum_luhn

RULES_FILE = Path(__file__).with_name("rules.toml")
EXTRA_RULES_ENV = "REDACT_RULES_FILE"

Span = tuple[int, int]
Table = dict[str, Any]  # a table of a TOML file


class RuleError(ValueError):
    """A rules file that cannot be used. It says which file and which rule, never the text of a document."""


@dataclass(frozen=True)
class Hit:
    kind: str
    start: int  # character index into the line's text, end exclusive
    end: int


@dataclass(frozen=True)
class Check:
    """A test a found value has to pass: `fn(value, **options)`, with the options a rule may give."""
    fn: Callable[..., bool]
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rule:
    kind: str
    spans: Callable[[str], Iterator[Span]]  # the stretches of a normalised line that this rule finds
    words: str | None = None  # a labelled rule: its labels, as one regular expression
    label: re.Pattern[str] | None = None  # a line that is only the label
    value: re.Pattern[str] | None = None  # and a line that is only the value


@dataclass(frozen=True)
class Ruleset:
    rules: tuple[Rule, ...]
    checks: dict[str, Check]
    entities: tuple[str, ...]  # what a caller can ask for, in the order the rules are tried
    any_label: re.Pattern[str]  # every label and every other field name: a line of this is a heading

    def find(self, text: str, entities: Collection[str] | None = None) -> list[Hit]:
        """Every stretch of `text` that looks like one of the asked kinds of personal data, as character ranges of `text`."""
        wanted = self.entities if entities is None else entities
        norm, origin = normalise(text)
        hits: dict[Span, Hit] = {}  # two rules on the same stretch are one hit
        for rule in self.rules:
            if rule.kind not in wanted:
                continue
            for start, end in rule.spans(norm):
                span = (origin[start], origin[end - 1] + 1)
                hits.setdefault(span, Hit(rule.kind, *span))
        return sorted(hits.values(), key=lambda h: h.start)

    def label_kinds(self, text: str, entities: Collection[str] | None = None) -> list[str]:
        """The kinds this line is the label of, when it is a label and nothing else: 姓名： or 護照號碼."""
        wanted = self.entities if entities is None else entities
        norm, _ = normalise(text)
        kinds = (r.kind for r in self.rules if r.label is not None and r.kind in wanted and r.label.fullmatch(norm))
        return list(dict.fromkeys(kinds))

    def is_label(self, text: str) -> bool:
        """Whether this line is a label of any kind, so that it is not taken for the value of another."""
        norm, _ = normalise(text)
        return bool(self.any_label.fullmatch(norm))

    def value_span(self, kind: str, text: str) -> Span | None:
        """The character range of `text`, when the whole line is a value of this kind: 王小明 for a name."""
        norm, origin = normalise(text)
        for rule in self.rules:
            if rule.kind == kind and rule.value is not None and (match := rule.value.fullmatch(norm)):
                return origin[match.start(1)], origin[match.end(1) - 1] + 1
        return None


def normalise(text: str) -> tuple[str, list[int]]:
    """NFKC one character at a time, so a full-width ＡＢＣ matches and every normalised character still knows
    which character of the original it came from."""
    out: list[str] = []
    origin: list[int] = []
    for i, char in enumerate(text):
        for n in unicodedata.normalize("NFKC", char):
            out.append(n)
            origin.append(i)
    return "".join(out), origin


# ---- reading the rules ----

def _need(table: Mapping[str, Any], key: str, kind: type[Any], where: str) -> Any:
    """The value of `key`, which must be there and of this type. Whatever a TOML file holds is `Any` until it has
    been through here."""
    if key not in table:
        raise RuleError(f"{where}: `{key}` is missing")
    value = table[key]
    if not isinstance(value, kind):
        raise RuleError(f"{where}: `{key}` must be {kind.__name__}")
    return value


def _only(table: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise RuleError(f"{where}: unknown key {', '.join(unknown)}; available: {', '.join(sorted(allowed))}")


def _strings(table: Table, key: str, where: str, *, one: bool = False) -> list[str]:
    values: list[Any] = _need(table, key, list, where)
    if not values or not all(isinstance(v, str) and v for v in values):
        raise RuleError(f"{where}: `{key}` must be a list of strings, and not empty")
    strings = [str(v) for v in values]
    if one and not all(len(v) == 1 for v in strings):
        raise RuleError(f"{where}: every item of `{key}` must be one character")
    return strings


def _regex(pattern: str, where: str, flags: int = 0) -> re.Pattern[str]:
    try:
        return re.compile(pattern, flags)
    except re.error as error:
        raise RuleError(f"{where}: not a regular expression ({error})") from None


def _alt(words: list[str]) -> str:
    return "(?:" + "|".join(re.escape(w) for w in words) + ")"


def _luhn(value: str) -> bool:
    return stdnum_luhn.is_valid(re.sub(r"\D", "", value))


def _weighted_check(table: Table, where: str) -> Check:
    """A letter and digits, the sum of their weighted values a multiple of `modulus`: a Taiwan national ID."""
    _only(table, {"letters", "first_value", "letter_weights", "weights", "modulus"}, where)
    letters = _need(table, "letters", str, where)
    first = _need(table, "first_value", int, where)
    letter_weights = _need(table, "letter_weights", list, where)
    weights = _need(table, "weights", list, where)
    modulus = _need(table, "modulus", int, where)
    if not letters or len(set(letters)) != len(letters):
        raise RuleError(f"{where}: `letters` must be letters that are all different")
    if len(letter_weights) != 2 or not all(isinstance(w, int) for w in letter_weights):
        raise RuleError(f"{where}: `letter_weights` is two whole numbers, for the tens and the units of a letter")
    if not weights or not all(isinstance(w, int) for w in weights) or modulus < 2:
        raise RuleError(f"{where}: `weights` must be whole numbers and `modulus` at least 2")
    if first < 0 or first + len(letters) > 100:
        raise RuleError(f"{where}: `first_value` and `letters` must give values from 0 to 99")
    values = {letter: first + i for i, letter in enumerate(letters)}
    tens_weight, units_weight = letter_weights

    def check(value: str, second: str = "12") -> bool:
        value = value.upper()
        if len(value) != 1 + len(weights) or value[0] not in values or value[1] not in second:
            return False
        if not value[1:].isascii() or not value[1:].isdigit():
            return False
        tens, units = divmod(values[value[0]], 10)
        total = tens * tens_weight + units * units_weight + sum(int(d) * w for d, w in zip(value[1:], weights))
        return total % modulus == 0

    return Check(check, ("second",))


def _pattern_rule(table: Table, where: str, checks: dict[str, Check]) -> Rule:
    named = table.get("check")
    if named is not None and named not in checks:
        raise RuleError(f"{where}: unknown check {named!r}; available: {', '.join(sorted(checks))}")
    check = checks[named] if named is not None else None
    _only(table, {"kind", "detector", "pattern", "check", *(check.options if check else ())}, where)
    pattern = _regex(_need(table, "pattern", str, where), where)
    if pattern.groups > 1:
        raise RuleError(f"{where}: `pattern` has {pattern.groups} groups; use at most one, the part to erase")
    options = {key: table[key] for key in (check.options if check else ()) if key in table}

    def spans(norm: str) -> Iterator[Span]:
        for match in pattern.finditer(norm):
            start, end = match.span(1) if pattern.groups else match.span()
            if check is None or check.fn(norm[start:end], **options):
                yield start, end

    return Rule(table["kind"], spans)


def _phone_rule(table: Table, where: str) -> Rule:
    _only(table, {"kind", "detector", "region", "leniency"}, where)
    region = _need(table, "region", str, where)
    if region not in phonenumbers.SUPPORTED_REGIONS:
        raise RuleError(f"{where}: unknown region {region!r}; it is a two-letter code such as TW")
    name = _need(table, "leniency", str, where)
    levels = sorted(n for n in vars(phonenumbers.Leniency) if n.isupper())
    if name not in levels:
        raise RuleError(f"{where}: unknown leniency {name!r}; available: {', '.join(levels)}")
    leniency = getattr(phonenumbers.Leniency, name)

    def spans(norm: str) -> Iterator[Span]:
        for match in phonenumbers.PhoneNumberMatcher(norm, region, leniency=leniency):
            yield match.start, match.end

    return Rule(table["kind"], spans)


def _labelled_rule(table: Table, where: str, separators: str) -> Rule:
    _only(table, {"kind", "detector", "labels", "value"}, where)
    labels = "|".join(f"(?:{label})" for label in _strings(table, "labels", where))
    value = _need(table, "value", str, where)
    gap = rf"[\s{re.escape(separators)}]*"
    found = _regex(rf"(?:{labels}){gap}({value})", where)
    label = _regex(rf"\s*(?:{labels})\s*[{re.escape(separators)}]?\s*", where)
    only = _regex(rf"\s*({value})\s*", where)

    def spans(norm: str) -> Iterator[Span]:
        for match in found.finditer(norm):
            yield match.span(1)

    return Rule(table["kind"], spans, labels, label, only)


def _address_rule(table: Table, where: str) -> Rule:
    words = {"han", "numerals", "neighbourhood", "section", "lane", "alley", "number", "floor", "room", "floor_latin",
             "number_joiners", "floor_joiner"}
    lists = {"cities", "city_suffixes", "district_suffixes", "village_suffixes", "roads"}
    _only(table, {"kind", "detector", "variants", "not_before_road"} | words | lists, where)
    text = {key: _need(table, key, str, where) for key in words}
    cities = _strings(table, "cities", where)
    swap: dict[str, str] = {}
    pairs: list[Any] = _need(table, "variants", list, where)
    for pair in pairs:
        members: list[Any] = cast("list[Any]", pair) if isinstance(pair, list) else []
        if not members or not all(isinstance(c, str) and len(c) == 1 for c in members):
            raise RuleError(f"{where}: `variants` is a list of lists of one-character strings")
        group = "[" + "".join(re.escape(str(c)) for c in members) + "]"
        swap |= {str(c): group for c in members}
    cities = ["".join(swap.get(c, re.escape(c)) for c in name) for name in cities]
    city = "(?:" + "|".join(cities) + ")" + _alt(_strings(table, "city_suffixes", where))
    district = _alt(_strings(table, "district_suffixes", where))
    village = _alt(_strings(table, "village_suffixes", where))
    road = _alt(_strings(table, "roads", where))
    not_before = "".join(re.escape(c) for c in _strings(table, "not_before_road", where, one=True))
    han, num = f"[{text['han']}]", f"(?:\\d+|[{text['numerals']}]+)"
    hood = re.escape(text["neighbourhood"])
    joined = f"(?:[{re.escape(text['number_joiners'])}]{num})?"
    pattern = _regex(
        rf"(?:{city})?(?:{han}{{1,3}}?{district})?(?:{han}{{1,3}}{village}(?:\d{{1,3}}{hood})?)?"
        rf"{han}{{1,4}}?(?<![{not_before}]){road}"
        rf"(?:{num}{re.escape(text['section'])})?(?:{num}{re.escape(text['lane'])})?"
        rf"(?:{num}{re.escape(text['alley'])})?{num}{joined}{re.escape(text['number'])}"
        rf"(?:{num}{re.escape(text['floor'])}(?:{re.escape(text['floor_joiner'])}{num})?|\d+[{re.escape(text['floor_latin'])}])?"
        rf"(?:{num}{re.escape(text['room'])})?", where)

    def spans(norm: str) -> Iterator[Span]:
        for match in pattern.finditer(norm):
            yield match.span()

    return Rule(table["kind"], spans)


def _read(path: Path) -> Table:
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as error:
        raise RuleError(f"{path}: cannot be read ({error.strerror or error})") from None
    except tomllib.TOMLDecodeError as error:
        raise RuleError(f"{path}: not valid TOML ({error})") from None
    _only(data, {"fields", "checksum", "rule"}, str(path))
    return data


def load(extra: str | os.PathLike[str] | None = None) -> Ruleset:
    """The rules of rules.toml, and after them those of the file `extra`, when there is one."""
    sources = [(RULES_FILE, _read(RULES_FILE))] + ([(Path(extra), _read(Path(extra)))] if extra else [])
    checks: dict[str, Check] = {"luhn": Check(_luhn)}
    names: list[str] = []
    separators = ""
    for path, data in sources:
        where = f"{path.name} [fields]"
        fields = data.get("fields", {})
        _only(fields, {"separators", "names"} if path == RULES_FILE else {"names"}, where)
        names += _strings(fields, "names", where) if "names" in fields else []
        if path == RULES_FILE:
            separators = _need(fields, "separators", str, where)
            if not separators:
                raise RuleError(f"{where}: `separators` is empty")
        for name, table in data.get("checksum", {}).items():
            if name in checks:
                raise RuleError(f"{path.name} [checksum.{name}]: there is a check of this name already")
            checks[name] = _weighted_check(table, f"{path.name} [checksum.{name}]")
    rules: list[Rule] = []
    for path, data in sources:
        for number, table in enumerate(data.get("rule", []), start=1):
            where = f"{path.name} rule {number}"
            kind = _need(table, "kind", str, where)
            if not re.fullmatch(r"[a-z][a-z0-9_]*", kind):
                raise RuleError(f"{where}: `kind` is lower-case letters, digits and _, starting with a letter")
            where = f"{where} ({kind})"
            detector = _need(table, "detector", str, where)
            if detector == "pattern":
                rules.append(_pattern_rule(table, where, checks))
            elif detector == "phonenumbers":
                rules.append(_phone_rule(table, where))
            elif detector == "labelled":
                rules.append(_labelled_rule(table, where, separators))
            elif detector == "address":
                rules.append(_address_rule(table, where))
            else:
                raise RuleError(f"{where}: unknown detector {detector!r}; available: pattern, phonenumbers, "
                                f"labelled, address")
    heading = "|".join(f"(?:{word})" for word in [*(r.words for r in rules if r.words), *names])
    any_label = _regex(rf"\s*(?:{heading})\s*[{re.escape(separators)}]?\s*", str(RULES_FILE), re.IGNORECASE)
    return Ruleset(tuple(rules), checks, tuple(dict.fromkeys(r.kind for r in rules)), any_label)


RULES = load(os.environ.get(EXTRA_RULES_ENV) or None)

# what a caller can ask for, in the order the rules are tried
ENTITIES = RULES.entities


def find(text: str, entities: Collection[str] = ENTITIES) -> list[Hit]:
    return RULES.find(text, entities)


def label_kinds(text: str, entities: Collection[str] = ENTITIES) -> list[str]:
    return RULES.label_kinds(text, entities)


def is_label(text: str) -> bool:
    return RULES.is_label(text)


def value_span(kind: str, text: str) -> Span | None:
    return RULES.value_span(kind, text)


def valid_tw_id(value: str, second: str = "12") -> bool:
    """A123456789: the check of a national ID in rules.toml; for a resident certificate of the new kind, second="89"."""
    return RULES.checks["tw_id"].fn(value, second=second)


def luhn(digits: str) -> bool:
    return RULES.checks["luhn"].fn(digits)
