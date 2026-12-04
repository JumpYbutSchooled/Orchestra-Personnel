"""Standard orchestral instrumentation codes, e.g.

    2 2 2 2 - 4 3 3 1 - timp+2, piano, strings 10 8 6 6 5

Read left to right: flute oboe clarinet bassoon - horn trumpet trombone tuba - then
timpani (+ extra percussionists), harp, keyboards and so on, and strings as
1st violin, 2nd violin, viola, cello, bass. Also understood:

    3[1.2.pic] 2 2 3[1.2.cbn] — 4 3 2[1.btbn] 1 — tmp+3 — hp — str
    2222 - 4231 - 4 perc, cel - str 10.8.6.6.5

Brackets only say who doubles what, so they don't change the counts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# canonical name -> spellings (lowercase) that mean it in a code or on the player list
ALIASES: dict[str, tuple[str, ...]] = {
    "Flute": ("flute", "flutes", "fl", "fl."),
    "Piccolo": ("piccolo", "picc", "pic"),
    "Oboe": ("oboe", "oboes", "ob", "ob."),
    "English Horn": ("english horn", "cor anglais", "eh", "e.h."),
    "Clarinet": ("clarinet", "clarinets", "cl", "cl.", "clar"),
    "Bass Clarinet": ("bass clarinet", "bcl", "b.cl."),
    "Bassoon": ("bassoon", "bassoons", "bsn", "bn", "fg"),
    "Contrabassoon": ("contrabassoon", "cbn", "cbsn"),
    "Saxophone": ("saxophone", "sax", "alto sax", "tenor sax"),
    "Horn": ("horn", "horns", "french horn", "hn", "hr"),
    "Trumpet": ("trumpet", "trumpets", "tpt", "tp", "tr"),
    "Trombone": ("trombone", "trombones", "tbn", "trb", "tbne"),
    "Bass Trombone": ("bass trombone", "btbn", "b.tbn."),
    "Tuba": ("tuba", "tba", "tb"),
    "Timpani": ("timpani", "timp", "tmp", "timps"),
    "Percussion": ("percussion", "perc", "perc."),
    "Harp": ("harp", "harps", "hp", "hrp"),
    "Piano": ("piano", "pno", "pf", "pn"),
    "Celesta": ("celesta", "cel", "cel."),
    "Keyboard": ("keyboard", "keyboards", "kbd", "keys", "synth"),
    "Organ": ("organ", "org"),
    "Violin 1": ("violin 1", "violin i", "1st violin", "first violin", "vln 1", "vn1", "violins 1"),
    "Violin 2": ("violin 2", "violin ii", "2nd violin", "second violin", "vln 2", "vn2", "violins 2"),
    "Viola": ("viola", "violas", "vla", "va"),
    "Cello": ("cello", "cellos", "violoncello", "vc", "vlc"),
    "Bass": ("bass", "basses", "double bass", "contrabass", "string bass", "cb", "db"),
}
_LOOKUP = {a: name for name, spellings in ALIASES.items() for a in (name.lower(), *spellings)}

WINDS = ("Flute", "Oboe", "Clarinet", "Bassoon")
BRASS = ("Horn", "Trumpet", "Trombone", "Tuba")
STRINGS = ("Violin 1", "Violin 2", "Viola", "Cello", "Bass")
ORDER = list(ALIASES)                                    # score order


@dataclass
class Parsed:
    counts: dict[str, int] = field(default_factory=dict)   # canonical (or as written) -> players
    strings_unsized: bool = False                           # "str" with no numbers
    warnings: list[str] = field(default_factory=list)

    def add(self, name: str, n: int) -> None:
        self.counts[name] = self.counts.get(name, 0) + n


def canonical(name: str) -> str | None:
    k = " ".join((name or "").lower().split())
    return _LOOKUP.get(k) or _LOOKUP.get(k.rstrip("s")) or _LOOKUP.get(k.rstrip("."))


def _numbers(text: str) -> list[int] | None:
    """'2 2 2 2', '2.2.2.2', '2/2/2/2' or '2222' -> [2, 2, 2, 2]; None if not all numbers."""
    t = text.strip().strip("()")
    if not t:
        return None
    parts = [p for p in re.split(r"[\s./,-]+", t) if p]
    if all(p.isdigit() for p in parts):
        if len(parts) == 1 and len(parts[0]) in (4, 5):        # compact "2222"
            return [int(ch) for ch in parts[0]]
        return [int(p) for p in parts]
    return None


def _item(text: str, out: Parsed) -> None:
    t = text.strip().strip("()").strip()
    if not t:
        return
    low = t.lower()
    # timp+2 / tmp + 3 / timpani+perc
    m = re.fullmatch(r"(?:(\d+)\s*)?(timpani|timps|timp|tmp)\s*(?:\+\s*(\d+)?\s*(?:perc\w*\.?)?)?", low)
    if m:
        out.add("Timpani", int(m.group(1) or 1))
        if "+" in low:
            out.add("Percussion", int(m.group(3) or 1))
        return
    # strings, optionally sized: str / strings 10 8 6 6 5 / str (10.8.6.6.5)
    m = re.fullmatch(r"(?:strings?|strs|str)\.?\s*([\d\s./,()-]*)", low)
    if m:
        nums = _numbers(m.group(1)) if m.group(1).strip() else None
        if nums and len(nums) == 5:
            for name, n in zip(STRINGS, nums):
                out.add(name, n)
        elif nums:
            out.warnings.append(f"Strings need five numbers (1st violin, 2nd violin, viola, cello, bass): {t}")
            out.strings_unsized = True
        else:
            out.strings_unsized = True
        return
    # "4 perc", "2 hp", "harp", "perc 3", "piano"
    m = re.fullmatch(r"(\d+)?\s*([a-z][a-z .']*?)\.?\s*(\d+)?", low)
    if m:
        name = canonical(m.group(2))
        n = int(m.group(1) or m.group(3) or 1)
        if name:
            out.add(name, n)
            return
    words = " ".join(w.capitalize() for w in re.sub(r"^\d+\s*|\s*\d+$", "", t).split())
    if words:
        lead = re.match(r"\d+", t) or re.search(r"\d+$", t)
        out.add(words, int(lead.group()) if lead else 1)
        out.warnings.append(f"Not a standard abbreviation, added as written: {words}")


def parse(code: str) -> Parsed:
    out = Parsed()
    text = (code or "").strip()
    if not text:
        return out
    text = re.sub(r"\[[^\]]*\]", "", text)                 # doubling details
    text = text.replace("—", " - ").replace("–", " - ")
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    sections = [s.strip() for s in re.split(r"\s+-\s+|\s*;\s*", text) if s.strip()]
    # compact form without spaces: "2222-4231-timp+2"
    if sections:
        m = re.fullmatch(r"([\d.]+)-([\d.]+)(?:-(.+))?", sections[0])
        if m and _numbers(m.group(1)) and _numbers(m.group(2)):
            sections[0:1] = [m.group(1), m.group(2)] + ([m.group(3)] if m.group(3) else [])
    groups = []
    while sections and len(groups) < 2:
        nums = _numbers(sections[0])
        if nums is None:
            break
        sections.pop(0)
        if len(groups) == 0 and len(nums) == 8:
            groups += [nums[:4], nums[4:]]
        else:
            groups.append(nums)
    for names, nums in zip((WINDS, BRASS), groups):
        if len(nums) != 4:
            out.warnings.append(f"Expected 4 numbers ({', '.join(n.lower() for n in names)}), got {len(nums)}.")
        for name, n in zip(names, nums):
            out.add(name, n)
    for sec in sections:
        for piece in re.split(r"\s*,\s*|(?<!\d)-|-(?!\d)", sec):
            if piece:
                _item(piece, out)
    return out


def merge(codes: list[str]) -> Parsed:
    """The most of each instrument any one piece needs (that's how many to hire)."""
    out = Parsed()
    for code in codes:
        p = parse(code)
        for name, n in p.counts.items():
            out.counts[name] = max(out.counts.get(name, 0), n)
        out.strings_unsized |= p.strings_unsized and not any(s in p.counts for s in STRINGS)
        out.warnings += [w for w in p.warnings if w not in out.warnings]
    if any(s in out.counts for s in STRINGS):
        out.strings_unsized = False
    return out


def _sort_key(name: str):
    return (ORDER.index(name) if name in ORDER else len(ORDER), name)


def to_slots(parsed: Parsed, player_instruments: list[str]) -> list[tuple[str, int]]:
    """Turn parsed counts into (instrument, count) using the names on the player list.

    'Horn' becomes 'French Horn' if that's what the list says. If the list has a single
    'Violin' list rather than 1st and 2nd, both violin sections draw from it.
    """
    by_canon: dict[str, str] = {}
    for name in player_instruments:
        c = canonical(name)
        if c and c not in by_canon:
            by_canon[c] = name
    has_plain_violin = any(" ".join(n.lower().split()) in ("violin", "violins") for n in player_instruments)
    plain_violin = next((n for n in player_instruments if " ".join(n.lower().split()) in ("violin", "violins")),
                        "Violin")
    slots: dict[str, int] = {}
    for name, n in sorted(parsed.counts.items(), key=lambda kv: _sort_key(kv[0])):
        if n <= 0:
            continue
        if name in ("Violin 1", "Violin 2") and name not in by_canon and has_plain_violin:
            target = plain_violin
        else:
            target = by_canon.get(name, name)
        slots[target] = slots.get(target, 0) + n
    return list(slots.items())


def count_for(code: str, instrument: str) -> int | None:
    """How many players of this instrument a piece's code calls for (None: can't tell)."""
    if not (code or "").strip():
        return None
    p = parse(code)
    key = " ".join((instrument or "").lower().split())
    if key in ("violin", "violins"):
        if p.strings_unsized and not any(s in p.counts for s in ("Violin 1", "Violin 2")):
            return None
        return p.counts.get("Violin 1", 0) + p.counts.get("Violin 2", 0)
    c = canonical(instrument)
    if c is None:
        return p.counts.get(" ".join(w.capitalize() for w in key.split())) if key else None
    if c in STRINGS and p.strings_unsized and c not in p.counts:
        return None
    return p.counts.get(c, 0)
