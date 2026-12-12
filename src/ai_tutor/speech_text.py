#!/usr/bin/env python3
"""Text preparation for natural-sounding speech (pure Python, no dependencies).

`prepare_for_speech(text)` turns chat-style text into something a TTS engine reads the way a
person would say it: numbers, years, times, money, percentages, ordinals, units and common
abbreviations become words; URLs / emails / symbols are not read out; emojis are removed.

It runs AFTER `spoken_summary()` (below), which already strips markdown / code / tables, so it
only deals with what is left. `looks_non_english()` is a cheap guard for the English-only voice.
"""
from __future__ import annotations

import re
import unicodedata

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
         "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = [(10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (10 ** 3, "thousand")]
_ORD_IRREG = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
              "nine": "ninth", "twelve": "twelfth"}


def int_to_words(n: int) -> str:
    """12 -> 'twelve', 2345 -> 'two thousand three hundred forty five' (American, no 'and')."""
    if n < 0:
        return "minus " + int_to_words(-n)
    if n >= 10 ** 15:
        return " ".join(_ONES[int(d)] for d in str(n))  # absurdly large: digit by digit
    if n < 20:
        return _ONES[n]
    if n < 100:
        t, o = divmod(n, 10)
        return _TENS[t] + (f" {_ONES[o]}" if o else "")
    if n < 1000:
        h, r = divmod(n, 100)
        return f"{_ONES[h]} hundred" + (f" {int_to_words(r)}" if r else "")
    for size, name in _SCALES:
        if n >= size:
            q, r = divmod(n, size)
            return f"{int_to_words(q)} {name}" + (f" {int_to_words(r)}" if r else "")
    return str(n)  # pragma: no cover


def ordinal_words(n: int) -> str:
    w = int_to_words(n)
    head, _, last = w.rpartition(" ")
    last = last or head
    if last in _ORD_IRREG:
        o = _ORD_IRREG[last]
    elif last.endswith("y"):
        o = last[:-1] + "ieth"
    else:
        o = last + "th"
    return f"{head} {o}".strip() if head and last != head else o


def digits_to_words(s: str) -> str:
    return " ".join(_ONES[int(c)] for c in s if c.isdigit())


def year_to_words(y: int) -> str:
    if 2000 <= y <= 2009:
        return "two thousand" + (f" {_ONES[y - 2000]}" if y > 2000 else "")
    hi, lo = divmod(y, 100)
    if lo == 0:
        return f"{int_to_words(hi)} hundred"
    if lo < 10:
        return f"{int_to_words(hi)} oh {_ONES[lo]}"
    return f"{int_to_words(hi)} {int_to_words(lo)}"


# --------------------------------------------------------------------------- emoji / symbols

_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF"
    "\U0000FE00-\U0000FE0F\U0000200D\U000020E3\U00002190-\U000021FF\U00002300-\U000023FF"
    "\U000025A0-\U000025FF\U00002000-\U0000200C\U000E0020-\U000E007F]"
)

_QUOTE_MAP = {
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "″": '"',
}

# --------------------------------------------------------------------------- patterns

_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_URL = re.compile(r"\b(?:https?://|www\.)\S*[^\s.,;:!?)\]]", re.I)
_DOMAIN = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:com|org|net|io|pl|co|uk|dev|app|ai|eu|de|info))\b(?:/\S*)?", re.I)

_ABBR = [
    (re.compile(r"\bMr\.", re.I), "Mister"), (re.compile(r"\bMrs\.", re.I), "Missus"),
    (re.compile(r"\bMs\.", re.I), "Miss"), (re.compile(r"\bDr\.", re.I), "Doctor"),
    (re.compile(r"\bProf\.", re.I), "Professor"), (re.compile(r"\bvs\.?(?=\s)", re.I), "versus"),
    (re.compile(r"\be\.g\.,?", re.I), "for example,"), (re.compile(r"\bi\.e\.,?", re.I), "that is,"),
    (re.compile(r"\betc\.(?=\s+[A-Z]|\s*$)"), "et cetera."), (re.compile(r"\betc\.", re.I), "et cetera"), (re.compile(r"\bapprox\.", re.I), "approximately"),
    (re.compile(r"\bw/o\b", re.I), "without"), (re.compile(r"\bw/(?=\s)", re.I), "with"),
    (re.compile(r"\bASAP\b"), "A S A P"), (re.compile(r"\bFYI\b"), "F Y I"),
]
_ACRONYMS = ["AI", "UK", "USA", "US", "EU", "TV", "PC", "CEO", "FAQ", "URL", "PDF", "API", "CPU", "GPU",
             "SMS", "ESL", "USB", "HR", "DIY", "VIP", "UFO"]
_ACRONYM_RE = re.compile(r"\b(" + "|".join(_ACRONYMS) + r")\b")

_UNITS = {
    "km": ("kilometer", "kilometers"), "kg": ("kilogram", "kilograms"), "cm": ("centimeter", "centimeters"),
    "mm": ("millimeter", "millimeters"), "ml": ("milliliter", "milliliters"), "mg": ("milligram", "milligrams"),
    "gb": ("gigabyte", "gigabytes"), "mb": ("megabyte", "megabytes"), "kb": ("kilobyte", "kilobytes"),
    "tb": ("terabyte", "terabytes"), "khz": ("kilohertz", "kilohertz"), "mhz": ("megahertz", "megahertz"),
    "ghz": ("gigahertz", "gigahertz"), "hz": ("hertz", "hertz"), "mph": ("mile per hour", "miles per hour"),
    "kph": ("kilometer per hour", "kilometers per hour"), "°c": ("degree Celsius", "degrees Celsius"),
    "°f": ("degree Fahrenheit", "degrees Fahrenheit"), "°": ("degree", "degrees"),
    "hrs": ("hour", "hours"), "hr": ("hour", "hours"), "min": ("minute", "minutes"), "mins": ("minute", "minutes"),
    "sec": ("second", "seconds"), "secs": ("second", "seconds"),
}
_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT_RE = re.compile(r"(?<![\w.])(" + _NUM + r")(?:\s?[-\u2013]\s?(" + _NUM + r"))?\s?(°[CFcf]|°|km|kg|cm|mm|ml|mg|GB|MB|KB|TB|kHz|MHz|GHz|Hz|mph|kph|hrs|hr|mins|min|secs|sec)\b",
                      re.I)
_CURRENCY = re.compile(r"([$£€])\s?(" + _NUM + r")(?:\s?(k|m|bn|thousand|million|billion))?\b", re.I)
_PLN = re.compile(r"(?<![\w.])(" + _NUM + r")\s?(zł|PLN)\b", re.I)
_PERCENT = re.compile(r"(?<![\w.])(" + _NUM + r")\s?%")
_ORDINAL = re.compile(r"\b(\d+)(st|nd|rd|th)\b", re.I)
_TIME = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?!\d)(?:\s?(a\.?m\.?|p\.?m\.?)(?=\W|$))?", re.I)
_AMPM = re.compile(r"\b(\d{1,2})\s?(a\.?m\.?|p\.?m\.?)(?=\W|$)", re.I)
_RANGE = re.compile(r"(?<![\w.])(\d+)\s?[-\u2013]\s?(\d+)(?!\w|\.\d)")
_PHONE = re.compile(r"(?<![\w.])\+?\d{2,4}(?:[\s-]\d{2,4}){2,}(?![\w.]*\d)")
_DECIMAL_CHAIN = re.compile(r"(?<![\w.])\d+(?:\.\d+)+(?![\w.]*\d)")
_THOUSANDS = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?")
_INT = re.compile(r"(?<![\w.])\d+(?![\w])")
_MONTHS = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_YEAR = re.compile(
    r"(?i)\b(?P<pre>in|since|from|until|till|by|before|after|during|around|of|year|born|early|late|mid|and|between|" + _MONTHS + r")\s+(?P<y>(?:1[1-9]|20)\d\d)(?!\d|,\d|\.\d|\s?%|s\b)")
_YEAR_VERB = re.compile(r"(?i)\b(?P<y>(?:1[5-9]|20)\d\d)(?=\s+(?:was|is|will|were|has|had)\b)")
_DATE = re.compile(r"(?i)\b(" + _MONTHS + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:1[1-9]|20)\d\d)\b")
_DECADE = re.compile(r"\b(1[5-9]|20)(\d)0s\b")


def _decade(m: re.Match) -> str:
    """1990s -> 'nineteen nineties', 2000s -> 'two thousands'."""
    n = int(m.group(1) + m.group(2) + "0")
    if n == 2000:
        return "two thousands"
    tens = int_to_words(int(m.group(2)) * 10)
    tens = tens[:-1] + "ies" if tens.endswith("y") else tens + "s"
    return f"{int_to_words(int(m.group(1)))} {tens}" if m.group(2) != "0" else f"{int_to_words(int(m.group(1)))} hundreds"


def _decimal_chain(m: re.Match) -> str:
    parts = m.group(0).split(".")
    if len(parts) == 2:  # 3.14 -> three point one four
        return f"{int_to_words(int(parts[0]))} point {digits_to_words(parts[1])}"
    # 1.2.3 (a version number): every part is read as a number
    return " point ".join(digits_to_words(p) if (len(p) > 1 and p.startswith("0")) else int_to_words(int(p)) for p in parts)


def _sentence_dot(m: re.Match) -> str:
    """'p.m.' swallowed its closing dot: give it back when it also ends the sentence."""
    if m.group(0).endswith("."):
        rest = m.string[m.end():]
        if not rest.strip() or re.match(r"\s+[A-Z]", rest):
            return "."
    return ""


def _unit(m: re.Match) -> str:
    a, b, u = m.group(1), m.group(2), m.group(3)
    if b:
        return f"{_num_words(a)} to {_num_words(b)} {_plural_unit(b, u)}"
    return f"{_num_words(a)} {_plural_unit(a, u)}"


def _phone(m: re.Match) -> str:
    raw = m.group(0)
    groups = re.findall(r"\d+", raw)
    if sum(len(g) for g in groups) < 9 or all(len(g) == 4 for g in groups):
        return raw  # not a phone number (e.g. a list of years)
    return digits_to_words(raw)


def _range(m: re.Match) -> str:
    a, b = m.group(1), m.group(2)
    if len(a) == 4 and len(b) == 4 and 1100 <= int(a) <= 2099 and 1100 <= int(b) <= 2099:
        return f"{year_to_words(int(a))} to {year_to_words(int(b))}"
    return f"{int_to_words(int(a))} to {int_to_words(int(b))}"


def _plural_unit(num_str: str, unit: str) -> str:
    key = unit.lower()
    sing, plur = _UNITS.get(key, (unit, unit))
    one = num_str.replace(",", "") in ("1", "1.0")
    return sing if one else plur


def _num_words(num_str: str) -> str:
    s = num_str.replace(",", "")
    if "." in s:
        whole, frac = s.split(".", 1)
        return f"{int_to_words(int(whole or 0))} point {digits_to_words(frac)}"
    return int_to_words(int(s)) if len(s) < 16 else digits_to_words(s)


def _money(m: re.Match) -> str:
    sym, num, scale = m.group(1), m.group(2).replace(",", ""), (m.group(3) or "").lower()
    names = {"$": ("dollar", "dollars", "cent", "cents"), "£": ("pound", "pounds", "penny", "pence"),
             "€": ("euro", "euros", "cent", "cents")}[sym]
    scale_words = {"k": "thousand", "m": "million", "bn": "billion"}.get(scale, scale)
    if "." in num and not scale_words:
        whole, frac = num.split(".", 1)
        frac = (frac + "0")[:2]
        w, c = int(whole or 0), int(frac)
        out = f"{int_to_words(w)} {names[0] if w == 1 else names[1]}"
        if c:
            out += f" {int_to_words(c)}"
        return out
    words = _num_words(num)
    if scale_words:
        return f"{words} {scale_words} {names[1]}"
    return f"{words} {names[0] if num in ('1',) else names[1]}"


def _time(m: re.Match) -> str:
    h, mi, ap = int(m.group(1)), m.group(2), (m.group(3) or "")
    ap_words = ""
    if ap:
        ap_words = " a m" if ap.lower().startswith("a") else " p m"
    hour = h
    if ap and h > 12:
        ap_words = ""
    if ap:
        hour = h % 12 or 12
    hw = int_to_words(hour)
    if mi == "00":
        out = f"{hw} o'clock{ap_words}" if not ap else f"{hw}{ap_words}"
    elif mi[0] == "0":
        out = f"{hw} oh {_ONES[int(mi)]}{ap_words}"
    else:
        out = f"{hw} {int_to_words(int(mi))}{ap_words}"
    return out + _sentence_dot(m)


def _ampm(m: re.Match) -> str:
    return f"{int_to_words(int(m.group(1)))} {'a m' if m.group(2).lower().startswith('a') else 'p m'}" + _sentence_dot(m)


def normalize_numbers(t: str) -> str:
    t = _CURRENCY.sub(_money, t)
    t = _PLN.sub(lambda m: f"{_num_words(m.group(1))} zloty", t)
    t = _PERCENT.sub(lambda m: f"{_num_words(m.group(1))} percent", t)
    t = _TIME.sub(_time, t)
    t = _AMPM.sub(_ampm, t)
    t = _UNIT_RE.sub(_unit, t)
    t = _DATE.sub(lambda m: f"{m.group(1)} {ordinal_words(int(m.group(2)))}, {year_to_words(int(m.group(3)))}", t)
    t = _ORDINAL.sub(lambda m: ordinal_words(int(m.group(1))), t)
    t = _DECADE.sub(_decade, t)
    t = _RANGE.sub(_range, t)
    t = _YEAR.sub(lambda m: f"{m.group('pre')} {year_to_words(int(m.group('y')))}", t)
    t = _YEAR_VERB.sub(lambda m: year_to_words(int(m.group("y"))), t)
    t = _PHONE.sub(_phone, t)
    t = _DECIMAL_CHAIN.sub(_decimal_chain, t)
    t = _THOUSANDS.sub(lambda m: _num_words(m.group(0)), t)
    t = _INT.sub(lambda m: digits_to_words(m.group(0)) if (len(m.group(0)) > 1 and m.group(0).startswith("0"))
                 else _num_words(m.group(0)), t)
    return t


def prepare_for_speech(text: str) -> str:
    """Chat text -> text a TTS voice reads naturally. Never raises; returns '' for empty input."""
    t = unicodedata.normalize("NFKC", text or "")
    t = "".join(_QUOTE_MAP.get(c, c) for c in t)
    t = _EMOJI.sub("", t)
    t = t.replace(" ", " ").replace("…", "...")
    t = _EMAIL.sub("an email address", t)
    t = _URL.sub("a link", t)
    t = _DOMAIN.sub(lambda m: m.group(1).replace(".", " dot "), t)
    for pat, rep in _ABBR:
        t = pat.sub(rep, t)
    # symbols that are words
    t = re.sub(r"\s*(?:->|=>|→)\s*", " to ", t)
    t = re.sub(r"\b24/7\b", "twenty four seven", t)
    t = t.replace("&", " and ")
    t = re.sub(r"(?<=\w)\s?\+\s?(?=\w)", " plus ", t)
    t = re.sub(r"\s=\s", " equals ", t)
    t = re.sub(r"(?<=\d)\s?<\s?(?=\d)", " is less than ", t)
    t = re.sub(r"(?<=\d)\s?>\s?(?=\d)", " is greater than ", t)
    t = re.sub(r"~\s?(?=\d)", "about ", t)
    t = re.sub(r"#\s?(?=\d)", "number ", t)
    t = re.sub(r"#(?=[A-Za-z])", "", t)
    t = re.sub(r"(?<=\w)@(?=\w)", " at ", t)
    t = re.sub(r"(?<=[A-Za-z])/(?=[A-Za-z])", " or ", t)
    # numbers (before dashes so "5-10" is a range, not a pause)
    t = normalize_numbers(t)
    t = _ACRONYM_RE.sub(lambda m: " ".join(m.group(1)), t)
    # quotes around a quoted phrase are not spoken: "I went" / 'I went' -> I went
    t = re.sub(r'"([^"\n]{1,120})"', r"\1", t)
    t = re.sub(r"(?<![\w])'([^'\n]{1,120}?)'(?![\w])", r"\1", t)
    t = t.replace('"', "")
    # dashes and brackets become pauses
    t = re.sub(r"\s+[-–—]+\s+|\s*[–—]\s*", ", ", t)
    t = re.sub(r"\s*[()\[\]{}]\s*", ", ", t)
    t = re.sub(r"\.{2,}", ",", t)
    t = re.sub(r"[*_^|\\<>`~#]+", " ", t)
    t = re.sub(r"(?<!\w)-(?!\w)", " ", t)
    t = t.replace("°", " degrees")
    # tidy punctuation
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r",(\s*,)+", ",", t)
    t = re.sub(r"([,;:])\s*([.!?])", r"\2", t)
    t = re.sub(r"([!?])\s*[,;:]+", r"\1", t)
    t = re.sub(r"([!?])[!?.]+", r"\1", t)
    t = re.sub(r"\.{2,}", ".", t)
    t = re.sub(r"^[\s,;:]+", "", t)
    t = re.sub(r"[\s,;:]+$", ".", t) if re.search(r"[,;:]\s*$", t) else t
    t = re.sub(r"\s+", " ", t).strip()
    return t


# --------------------------------------------------------------------------- markdown -> speakable text

_MD_CODE_BLOCK = re.compile(r"```.*?(```|\Z)", re.S)
_MD_INLINE_CODE = re.compile(r"`([^`\n]*)`")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_MD_URL = re.compile(r"https?://\S+")
_MD_PATH = re.compile(r"(?<!\w)(?:~|\.{0,2})/(?:[\w.@+-]+/)*[\w.@+-]+")
_MD_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_MD_RULE = re.compile(r"^\s*(?:[-*_]{3,}|\|?[\s:|-]{3,}\|?)\s*$")
_MD_EMOJI = re.compile("[\U0001F000-\U0001FFFF\u2600-\u27bf\ufe0f]")
_POLISH = re.compile("[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]")
SPOKEN_LIMIT = 600  # default chars of a reply that get read aloud


def looks_non_english(text: str) -> bool:
    """Cheap guard: the English voice would garble Polish text (checks for Polish diacritics)."""
    letters = sum(c.isalpha() for c in text) or 1
    return len(_POLISH.findall(text)) / letters > 0.01


def spoken_summary(text: str, limit: int = SPOKEN_LIMIT) -> str:
    """Reply text -> something pleasant to hear: no markdown/code/urls, <= `limit`
    chars, cut at a sentence boundary."""
    t = text or ""
    t = _MD_CODE_BLOCK.sub(" ", t)
    lines = []
    for ln in t.splitlines():
        if _MD_TABLE_ROW.match(ln) or _MD_RULE.match(ln):
            continue
        ln = re.sub(r"^\s{0,3}#{1,6}\s*", "", ln)           # headings
        ln = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", ln)  # bullets / numbering
        ln = re.sub(r"^\s*>\s?", "", ln)                    # quotes
        lines.append(ln.strip())
    t = "\n".join(lines)
    t = _MD_LINK.sub(r"\1", t)
    t = _MD_URL.sub("a link", t)
    t = _MD_PATH.sub("a file path", t)
    t = _MD_INLINE_CODE.sub(r"\1", t)
    t = t.replace("**", "").replace("__", "").replace("*", "").replace("`", "")
    t = _MD_EMOJI.sub("", t)
    # paragraph / line breaks -> sentence pauses
    t = re.sub(r"\s*\n\s*", ". ", t)
    t = re.sub(r"\.(\s*\.)+", ".", t)
    t = re.sub(r"([:;,])\s*\.", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    if not t:
        return ""
    if t[-1] not in ".!?":
        t += "."
    if len(t) <= limit:
        return t
    cut = t[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", cut)]
    if ends and ends[-1] >= limit * 0.4:
        cut = cut[: ends[-1]]
    else:
        cut = cut[: cut.rfind(" ") if " " in cut else limit].rstrip(",;: ") + "."
    return cut.strip() + " The full answer is in the text message."
