"""Wilaya / commune lookup for address consistency checks.

Free-text wilaya and commune fields arrive in Arabic, French or English, with
or without accents, codes or prefixes ("16", "16 - Alger", "Wilaya d'Alger",
"الجزائر", "Algiers"). Names are compared by the same Arabic/Latin consonant
skeletons used for customer names, so "Bab Ezzouar" and "باب الزوار" meet.

Lookups are deliberately conservative: anything not recognised returns
None / an empty set, and callers must treat "unknown" as "no evidence".
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from app.core.dz_input import ascii_digits
from app.core.name_matching import _parse, name_skeletons

_DATA = Path(__file__).resolve().parent.parent / "data" / "algeria_communes.json"

# Wilayas created from part of an older wilaya (49-58 in 2019, 59-69 in
# 2025-2026). Buyers (and stores) still write the parent wilaya, so a commune
# of the new wilaya under its parent's name is consistent. For 59-69 the
# commune list is still filed under the parent, so the pair is treated as one
# area in both directions.
NEW_WILAYA_PARENT: dict[str, str] = {
    "49": "01", "50": "01", "51": "07", "52": "08", "53": "11",
    "54": "11", "55": "30", "56": "33", "57": "39", "58": "47",
    "59": "03", "60": "05", "61": "07", "62": "12", "63": "13", "64": "14",
    "65": "17", "66": "17", "67": "26", "68": "28", "69": "32",
}
MAX_WILAYA_CODE = 69
# Postal-code prefixes read as a wilaya number. Wilayas 59-69 have no prefix
# of their own.
MAX_POSTAL_PREFIX = 58

_WILAYA_ALIASES: dict[str, tuple[str, ...]] = {
    "16": ("Algiers", "Alger Centre", "Dzayer"),
    "31": ("Wahran",),
    "06": ("Bougie", "Bejaia"),
    "25": ("Qacentina", "Ksentina"),
    "34": ("BBA",),
    "22": ("Sidi Bel Abbes", "SBA"),
    "23": ("Bone",),
}

_PREFIXES = re.compile(
    r"^\s*(wilaya|wilayah|province|commune|daira|de|d'|du|of|ولاية|بلدية|دائرة)\b[\s'’-]*",
    re.IGNORECASE,
)


# Consonant skeletons shorter than this ("sl", "fl") are shared by too many
# unrelated places to count as recognising a commune.
MIN_SKELETON_EVIDENCE = 4


def _strip_prefixes(text: str) -> str:
    value = text or ""
    for _ in range(3):
        stripped = _PREFIXES.sub("", value)
        if stripped == value:
            break
        value = stripped
    return value


def _key(text: str) -> str:
    return "".join(name_skeletons(_strip_prefixes(text)))


def _spelling_key(text: str) -> str:
    """Same-script spelling (vowels kept): "babezuar", "بابزوار"."""
    return "".join(t.loose for t in _parse(_strip_prefixes(text)))


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, set[str]], dict[str, set[str]], set[str], dict[str, set[str]]]:
    data = json.loads(_DATA.read_text(encoding="utf-8"))
    wilaya_by_key: dict[str, set[str]] = {}
    for code, names in data["wilayas"].items():
        for name in (*names, *_WILAYA_ALIASES.get(code, ())):
            key = _key(name)
            if key:
                wilaya_by_key.setdefault(key, set()).add(code)
    commune_by_key: dict[str, set[str]] = {}
    commune_by_spelling: dict[str, set[str]] = {}
    for code, ascii_name, arabic_name in data["communes"]:
        for name in (ascii_name, arabic_name):
            key = _key(name)
            if len(key) >= MIN_SKELETON_EVIDENCE:
                commune_by_key.setdefault(key, set()).add(code)
            spelling = _spelling_key(name)
            if spelling:
                commune_by_spelling.setdefault(spelling, set()).add(code)
    return wilaya_by_key, commune_by_key, set(data["wilayas"]), commune_by_spelling


# Words that may surround a wilaya number: "Wilaya 31", "ولاية ٣١", "DZ-31",
# "Province 31", "W31".
_NUMBER_WORDS = re.compile(
    r"\b(?:wilaya|wilayah|province|state|region|dz|w|ولاية|الولاية|رقم|n°|no|num)\b\.?",
    re.IGNORECASE,
)
_POSTAL = re.compile(r"^\s*(\d{2})\d{3}\s*$")


def _number_form(text: str) -> tuple[str | None, bool]:
    """(code, number_only) for the numeric part of a wilaya field.

    number_only is True when the field is *just* a code in any wrapping
    ("31", "DZ-31", "Wilaya 31", "ولاية ٣١", "W31"), so it can be replaced by
    the name for display."""
    value = ascii_digits(text or "")
    postal = _POSTAL.match(value)
    if postal:
        code = postal.group(1)
        return (code if 1 <= int(code) <= MAX_POSTAL_PREFIX else None), False
    numbers = re.findall(r"(?<!\d)(\d{1,2})(?!\d)", value)
    if len(numbers) != 1:
        return None, False
    number = int(numbers[0])
    code = f"{number:02d}" if 1 <= number <= MAX_WILAYA_CODE else None
    rest = _NUMBER_WORDS.sub(" ", re.sub(r"(?<!\d)\d{1,2}(?!\d)", " ", value))
    number_only = not re.sub(r"[\s\-_:/.,()#°]+", "", rest)
    return code, number_only


def wilaya_name(code: str) -> str | None:
    """Official Latin name ("Oran") for a wilaya code."""
    _, _, codes, _ = _index()
    if code not in codes:
        return None
    return _names()[code][0]


@lru_cache(maxsize=1)
def _names() -> dict[str, list[str]]:
    return json.loads(_DATA.read_text(encoding="utf-8"))["wilayas"]


def canonical_wilaya_text(text: str) -> str:
    """Replace a field that is only a code ("31", "DZ-31", "Wilaya 31",
    "ولاية ٣١") by the wilaya name so merchants read "Oran"; text that
    contains a name is kept exactly as typed."""
    code, number_only = _number_form(text)
    if code is None or not number_only:
        return text
    return wilaya_name(code) or text


def _name_code(text: str) -> str | None:
    wilaya_by_key, _, _, _ = _index()
    without_numbers = re.sub(r"\d+", " ", ascii_digits(text))
    candidates = wilaya_by_key.get(_key(without_numbers), set())
    return next(iter(candidates)) if len(candidates) == 1 else None


def resolve_wilaya(text: str | None) -> str | None:
    """Wilaya code ("01".."69") for a free-text wilaya, or None if unclear.

    Reads codes in any wrapping, postal codes ("31000"), Arabic-Indic
    digits, and names in Arabic/French/English. When the field carries both
    a number and a name that disagree ("31 - Alger") it is ambiguous: None.
    """
    if not text or not text.strip():
        return None
    code, number_only = _number_form(text)
    if code is not None and number_only:
        return code
    name = _name_code(text)
    if code is not None and name is not None:
        return code if _related(code, name) else None
    return name or code


def commune_wilayas(text: str | None) -> set[str]:
    """Wilaya codes that have a commune with this name (empty if unknown)."""
    if not text or not text.strip():
        return set()
    _, commune_by_key, _, commune_by_spelling = _index()
    # Exact spelling first; across scripts only a distinctive skeleton counts.
    exact = commune_by_spelling.get(_spelling_key(text))
    if exact:
        return set(exact)
    key = _key(text)
    if len(key) < MIN_SKELETON_EVIDENCE:
        return set()
    return set(commune_by_key.get(key, set()))


def _related(a: str, b: str) -> bool:
    return a == b or NEW_WILAYA_PARENT.get(a) == b or NEW_WILAYA_PARENT.get(b) == a


def location_mismatch(wilaya: str | None, commune: str | None) -> dict | None:
    """Evidence when a recognised commune belongs to no recognised wilaya
    matching the order's wilaya; None when consistent or unknown."""
    wilaya_code = resolve_wilaya(wilaya)
    if wilaya_code is None:
        return None
    commune_codes = commune_wilayas(commune)
    if not commune_codes:
        return None
    if any(_related(wilaya_code, code) for code in commune_codes):
        return None
    return {"wilaya_code": wilaya_code, "commune_wilaya_codes": sorted(commune_codes)}


# The far south: days of transit and a return that costs the merchant more
# than most baskets. 01 Adrar, 11 Tamanrasset, 33 Illizi, 37 Tindouf,
# 49 Timimoun, 50 Bordj Badji Mokhtar, 52 Beni Abbes, 53 In Salah,
# 54 In Guezzam, 56 Djanet.
REMOTE_WILAYAS: frozenset[str] = frozenset({"01", "11", "33", "37", "49", "50", "52", "53", "54", "56"})


def remote_wilaya(text: str | None) -> str | None:
    """Wilaya code when the delivery wilaya is in the far south, else None."""
    code = resolve_wilaya(text)
    return code if code in REMOTE_WILAYAS else None


# ---------------------------------------------------------------------------
# Address verification
# ---------------------------------------------------------------------------

def _edit_distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, cut off once it must exceed ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


@lru_cache(maxsize=1)
def _commune_spellings() -> dict[str, list[tuple[str, str]]]:
    """wilaya code -> [(spelling key, display name)] for both scripts."""
    data = json.loads(_DATA.read_text(encoding="utf-8"))
    by_wilaya: dict[str, list[tuple[str, str]]] = {}
    for code, ascii_name, arabic_name in data["communes"]:
        for name in (ascii_name, arabic_name):
            spelling = _spelling_key(name)
            if spelling:
                by_wilaya.setdefault(code, []).append((spelling, ascii_name))
    return by_wilaya


def _area(code: str) -> set[str]:
    """The wilaya plus the wilayas it was split from / that were split from it."""
    return {code} | {c for c in _commune_spellings() if _related(code, c)} | (
        {NEW_WILAYA_PARENT[code]} if code in NEW_WILAYA_PARENT else set()
    ) | {child for child, parent in NEW_WILAYA_PARENT.items() if parent == code}


def _closest_commune(text: str, codes) -> tuple[str, str, str] | None:
    """(wilaya code, commune name, "approximate" | "contained") for the best
    near-match of a typed commune among the communes of ``codes``.

    Approximate: one typo for short names, two for names of 8+ letters
    ("Bab Ezouar", "باب الزوّار"). Contained: the field holds a commune name
    plus other words ("Bab Ezzouar cite 5 juillet"), or the reverse.
    """
    typed = _spelling_key(text)
    if len(typed) < 4:
        return None
    best: tuple[int, str, str, str] | None = None
    spellings = _commune_spellings()
    for code in sorted(codes):
        for spelling, name in spellings.get(code, ()):
            if typed.isascii() != spelling.isascii():
                continue  # compare within one script
            limit = 2 if min(len(typed), len(spelling)) >= 8 else 1
            distance = _edit_distance(typed, spelling, limit)
            if distance <= limit:
                candidate = (distance, code, name, "approximate")
            elif len(spelling) >= 5 and (spelling in typed or (len(typed) >= 5 and typed in spelling)):
                candidate = (limit + 1, code, name, "contained")
            else:
                continue
            if best is None or candidate[0] < best[0]:
                best = candidate
    return (best[1], best[2], best[3]) if best is not None else None


def verify_location(wilaya: str | None, commune: str | None) -> dict:
    """How much of a delivery location can be confirmed against the official
    list of wilayas and communes.

    ``level``:
      - "full": the wilaya is recognised and the commune is one of its communes
      - "partial": the wilaya is recognised but the commune is not confirmed in it
      - "none": the wilaya itself is not recognised

    ``commune_match``: "exact" | "approximate" | "contained" (a known commune of
    this wilaya), "other_wilaya" (a known commune, but of another wilaya),
    "unknown" (no commune of that name anywhere) or "missing".
    The street line is not checked: there is no national street register.
    """
    code = resolve_wilaya(wilaya)
    result: dict = {
        "level": "none",
        "wilaya_code": code,
        "wilaya": wilaya_name(code) if code else None,
        "commune": None,
        "commune_match": "missing" if not (commune or "").strip() else "unknown",
    }
    if not (commune or "").strip():
        if code:
            result["level"] = "partial"
        return result

    all_codes = set(_commune_spellings())
    exact = commune_wilayas(commune)
    if code is None:
        # The commune can still be recognised on its own.
        near = None if exact else _closest_commune(commune, all_codes)
        if exact or near:
            result["commune_match"] = "other_wilaya"
            result["commune_wilaya_codes"] = sorted(exact) if exact else [near[0]]
            if near:
                result["commune"] = near[1]
        return result

    result["level"] = "partial"
    area = _area(code)
    if exact & area:
        result.update(level="full", commune_match="exact", commune=_official_name(commune, exact & area))
        return result
    near = _closest_commune(commune, area)
    if near is not None:
        result.update(level="full", commune_match=near[2], commune=near[1])
        return result
    if exact:
        result.update(commune_match="other_wilaya", commune_wilaya_codes=sorted(exact))
        return result
    elsewhere = _closest_commune(commune, all_codes - area)
    if elsewhere is not None:
        result.update(commune_match="other_wilaya", commune=elsewhere[1], commune_wilaya_codes=[elsewhere[0]])
    return result


def _official_name(text: str, codes: set[str]) -> str | None:
    typed, key = _spelling_key(text), _key(text)
    for code in sorted(codes):
        for spelling, name in _commune_spellings().get(code, ()):
            if spelling == typed or _key(name) == key:
                return name
    return None


def all_communes() -> dict[str, dict]:
    """Every wilaya with its communes: {code: {"name", "name_ar", "communes": [{"name", "name_ar"}]}}.
    Wilayas 59-69 carry the communes of their parent wilaya (see NEW_WILAYA_PARENT)."""
    data = json.loads(_DATA.read_text(encoding="utf-8"))
    by_code: dict[str, list[dict]] = {}
    for code, ascii_name, arabic_name in data["communes"]:
        by_code.setdefault(code, []).append({"name": ascii_name, "name_ar": arabic_name})
    return {
        code: {
            "name": names[0], "name_ar": names[1],
            "communes": by_code.get(code) or by_code.get(NEW_WILAYA_PARENT.get(code, ""), []),
        }
        for code, names in sorted(data["wilayas"].items())
    }
