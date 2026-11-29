"""Broker Portal v20 — utils: pure helpers (no Flask, no DB, no portal imports)."""
import json
import os
import re
from datetime import datetime, timezone

CANON = {
    "non": "non",
    "developer name": "developer",
    "project name": "project",
    "location": "location",
    "price by meter": "price_m2",
    "price": "total_price",
    "sapce": "space",
    "space": "space",
    "payment plan": "payment_plan",
    "unit type": "unit_type",
    "dlivery date": "delivery",
    "delivery date": "delivery",
    "finshing": "finishing",
    "finishing": "finishing",
    "maintenance": "maintenance",
    "porject location": "project_location",
    "project location": "project_location",
    "compeny loction": "company_location",
    "company location": "company_location",
}


def utc_now_naive():
    """Deprecated utc_now_naive() replacement: UTC-naive, matching the app's
    storage convention (timestamps stored as naive UTC ISO strings)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def coerce_now_utc(now_utc):
    """Coerce a `now` argument to a naive UTC datetime.

    Accepts None (real wall-clock now), a datetime (aware ones are
    converted to UTC), or an ISO string (a trailing 'Z' is stripped).
    Shared by portal.notifications and portal.reminders so the parsing
    rules live in exactly one place.
    """
    if now_utc is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    if isinstance(now_utc, datetime):
        dt = now_utc
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    dt = datetime.fromisoformat(str(now_utc).replace("Z", ""))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def utc_now_sql():
    """UTC now as 'YYYY-MM-DD HH:MM:SS' (SQLite datetime() text format)."""
    return utc_now_naive().strftime("%Y-%m-%d %H:%M:%S")


def clean(v):
    if v is None:
        return ""
    return str(v).strip()


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_valid_email(email):
    """Format-only email check: local@domain.tld. No deliverability check."""
    return bool(_EMAIL_RE.match(clean(email)))


def allowed_team_email_domains():
    """Domains team accounts (admin/broker) may use, from the
    ALLOWED_EMAIL_DOMAINS env var (comma-separated, default gmail.com), so a
    buying company can allow its own domain. Read on every call, never at
    import time. This rule never applies to client emails."""
    raw = os.environ.get("ALLOWED_EMAIL_DOMAINS") or "gmail.com"
    return [d.strip().lower() for d in raw.split(",") if d.strip()]


def is_allowed_team_email(email):
    """True when the address is well-formed and its domain is allowed for
    team accounts."""
    if not is_valid_email(email):
        return False
    domain = clean(email).lower().rsplit("@", 1)[-1]
    return domain in allowed_team_email_domains()


def normalize_phone(raw):
    """Return (digits_for_wa_me, error). digits are international without '+'.
    Only unambiguous input is accepted: Egyptian local numbers starting with 0
    (01xxxxxxxxx), or numbers with an explicit country code (+ or 00 prefix).
    Anything else is rejected instead of guessing a country."""
    text = clean(raw)
    if not text:
        return "", "Phone number is required."
    if re.search(r"[^\d\s\-().+]", text):
        return "", "Phone number can only contain digits, spaces, - ( ) and a leading +."
    if "+" in text.lstrip("+") or text.count("+") > 1:
        return "", "The + sign is only allowed at the start of the number."
    digits = re.sub(r"\D", "", text)
    if text.startswith("+"):
        intl = digits
    elif digits.startswith("00"):
        intl = digits[2:]
    elif digits.startswith("0"):
        local = digits[1:]
        is_mobile = len(local) == 10 and local[0] == "1" and local[1] in "0125"
        is_landline = len(local) in (8, 9) and local[0] in "23456789"
        if not (is_mobile or is_landline):
            return "", "Egyptian numbers should look like 01xxxxxxxxx. For another country, start with + and the country code."
        intl = "20" + local
    elif digits.startswith("20") and len(digits) == 12 and digits[2] == "1":
        intl = digits
    else:
        return "", "Country is unclear. Start with 0 for an Egyptian number (01xxxxxxxxx), or with + and the country code."
    if intl.startswith("0") or not (8 <= len(intl) <= 15):
        return "", "Phone number length is not valid. Check the country code and digits."
    if intl.startswith("20") and not (10 <= len(intl) <= 12):
        return "", "Egyptian phone number length is not valid."
    return intl, ""


def norm_header(v):
    s = clean(v).lower()
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def parse_number_token(token):
    s = clean(token).lower().replace(",", "").replace(" ", "")
    s = s.replace("egp", "").replace("₤", "")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*([km])?", s)
    if not m:
        return None
    n = float(m.group(1))
    suffix = m.group(2)
    if suffix == "m":
        n *= 1_000_000
    elif suffix == "k":
        n *= 1_000
    return n


def split_numeric_range(value, kind):
    """Parse a numeric value/range without confusing metre `m` with million `M`."""
    raw = clean(value)
    if not raw:
        return None, None, None

    low = raw.lower().strip()
    if low in {"sold", "sold out", "no info", "tba", "n/a", "na", "not available", "call for price", "hold", "by request", "-"}:
        return None, None, f'Value "{raw}" could not be parsed as a number'

    if kind == "space":
        # Main-area + garden/terrace/roof: use the first area only.
        if re.search(r"\+\s*\d+(?:\.\d+)?\s*(?:m2|m²|sqm|m)?\s*(garden|terrace|roof)", low, re.I):
            first = re.match(r"\s*(\d+(?:\.\d+)?)\s*(?:m2|m²|sqm|m)?", low, re.I)
            if first:
                n = float(first.group(1))
                return n, n, None

        # M/K in a size field means million/thousand, not metres. Keep as a
        # warning rather than silently turning 11.9M into 11.9 sqm.
        if re.search(r"\d+(?:\.\d+)?\s*[KM]\b", raw):
            return None, None, f'Value "{raw}" could not be parsed as a number'

        # Remove thousands separators in size values such as 1,200 sqm.
        low = re.sub(r"(?<=\d),(?=\d)", "", low)

        # Find numbers and optional metre units. This handles:
        # 65m-450m, 65 m - 450 m, 30m, 349-353m, 50m 105m.
        matches = list(re.finditer(
            r"(?<![A-Za-z0-9])([0-9]+(?:\.[0-9]+)?)\s*(m²|m2|sqm|m)?",
            low,
            re.I,
        ))
        nums = []
        malformed_suffix = False
        for m in matches:
            number = float(m.group(1))
            unit = (m.group(2) or "").lower()
            after = low[m.end():]
            # Ignore numeric words such as 2bed; it is not a size token.
            if not unit and re.match(r"\s*bed\b", after, re.I):
                continue
            # If a number is immediately followed by any Unicode letter and
            # there is no recognised size unit, the source is malformed.
            if not unit and re.match(r"[^\W\d_]", after, re.UNICODE):
                malformed_suffix = True
                continue
            nums.append(number)

        if malformed_suffix:
            return None, None, f'Value "{raw}" could not be parsed as a number'

        if not nums:
            return None, None, f'Value "{raw}" could not be parsed as a number'
        return min(nums), max(nums), None

    # Prices: strip currency labels, then remove thousands separators before
    # extracting numbers. A hyphen is always a range separator; prices are
    # never stored as negative. Only commas are stripped here: a space
    # between two comma-grouped numbers ("21,600,000 390,000,000") is a
    # range separator, so stripping it would concatenate the two totals
    # into one absurd value (2.16e16).
    normalized = re.sub(r"egp|\$|\u20ac|\u00a3|usd", "", low, flags=re.I)
    normalized = re.sub(r"(?<=\d),(?=\d)", "", normalized)

    # Strict tokenization: a token is a number optionally followed by a unit
    # (k/m), and must be delimited by a separator or end-of-string. This
    # rejects malformed suffixes such as "12m2", "5MX", "abc5Mdef".
    # Whitespace is consumed only when a unit letter follows it ("48.5 M"):
    # a bare space between two unitless numbers is the range separator, so
    # the token regex must not swallow it (otherwise the separator guard
    # below rejects the following digit and the range becomes a warning).
    token_re = re.compile(r"(\d+(?:\.\d+)?)(?:\s*([kKmM]))?")
    matches = list(token_re.finditer(normalized))
    parsed = []  # list of (number, unit or None)
    pos = 0
    for m in matches:
        gap = normalized[pos:m.start()]
        if gap.strip("-\u2013\u2014, \t") != "":
            return None, None, f'Value "{raw}" could not be parsed as a number'
        unit = m.group(2).lower() if m.group(2) else None
        end = m.end()
        if end < len(normalized):
            nxt = normalized[end]
            if nxt not in " -\u2013\u2014,\t":
                return None, None, f'Value "{raw}" could not be parsed as a number'
        try:
            num = float(m.group(1))
        except ValueError:
            return None, None, f'Value "{raw}" could not be parsed as a number'
        if num < 0:
            return None, None, f'Value "{raw}" could not be parsed as a number'
        parsed.append((num, unit))
        pos = end
    if normalized[pos:].strip("-\u2013\u2014, \t") != "":
        return None, None, f'Value "{raw}" could not be parsed as a number'
    if not parsed:
        return None, None, f'Value "{raw}" could not be parsed as a number'

    # Unit resolution (deterministic):
    #   1. Explicit unit on a number always wins.
    #   2. A unit propagates only to numbers with NO explicit unit.
    #   3. A shared trailing unit applies to all unitless numbers.
    #   4. If both numbers have explicit (possibly different) units, no
    #      propagation occurs; each unit is preserved independently.
    units_present = {u for (_, u) in parsed if u is not None}
    if len(units_present) == 1:
        shared = next(iter(units_present))
        parsed = [(n, shared if u is None else u) for (n, u) in parsed]

    nums = []
    for num, unit in parsed:
        if unit == "k":
            num *= 1_000
        elif unit == "m":
            num *= 1_000_000
        nums.append(num)
    if not nums:
        return None, None, f'Value "{raw}" could not be parsed as a number'
    return min(nums), max(nums), None


def format_money(n):
    if n is None:
        return ""
    if abs(n - round(n)) < 1e-9:
        return f"{int(round(n)):,}"
    return f"{n:,.2f}".rstrip("0").rstrip(".")


def format_money_compact(n):
    if n is None:
        return ""
    n=float(n)
    if abs(n) >= 1_000_000:
        v=n/1_000_000
        text=f"{v:.1f}".rstrip("0").rstrip(".")
        return f"{text}M"
    if abs(n) >= 1_000:
        v=n/1_000
        text=f"{v:.1f}".rstrip("0").rstrip(".")
        return f"{text}K"
    return format_money(n)


def display_compact_range(a, b, suffix=""):
    if a is None and b is None:
        return ""
    if a is not None and b is not None and abs(a-b) < 1e-9:
        return format_money_compact(a) + suffix
    return f"{format_money_compact(a)} – {format_money_compact(b)}{suffix}"


def display_range(a, b, suffix=""):
    if a is None and b is None:
        return ""
    if a is not None and b is not None and abs(a-b) < 1e-9:
        return format_money(a) + suffix
    return f"{format_money(a)} – {format_money(b)}{suffix}"


def canonical_mapping(headers):
    mapping = {}
    for idx, h in enumerate(headers):
        nh = norm_header(h)
        if nh in CANON:
            mapping[CANON[nh]] = idx
    return mapping



# Controlled matching areas. Sheikh Zayed and New Zayed are intentionally separate.
# Do not collapse them into one "Zayed" bucket.
LOCATION_ALIASES = {
    "new zayed city":"New Zayed", "new zayed":"New Zayed", "new zayed city, egypt":"New Zayed",
    "shaikh zayed":"Sheikh Zayed", "sheikh zayed":"Sheikh Zayed", "zayed":"Sheikh Zayed",
    "new october":"New October", "new october city":"New October",
    "6 october":"October", "6th october":"October", "october":"October",
    "new cairo":"New Cairo", "new cairo city":"New Cairo",
    "new capital":"New Capital", "new capital city":"New Capital",
    "new heliopolis":"New Heliopolis", "al shorouk":"Al Shorouk", "shorouk":"Al Shorouk",
    "ain sokhna":"Ain Sokhna", "north coast":"North Coast", "north coast.":"North Coast",
    "hadayek october":"Hadayek October", "waslet dahshour":"Waslet Dahshour",
    "alexandria":"Alexandria", "alx":"Alexandria", "heliopolis":"Heliopolis",
    "katameya":"Katameya", "maddi":"Maadi", "maadi":"Maadi", "mehw ar":"Mehwar", "mehwar":"Mehwar",
    "sheraton":"Sheraton",
}


def normalize_text(value):
    s = re.sub(r"\s+", " ", clean(value).lower()).strip()
    return s


def normalize_location(value):
    s = normalize_text(value)
    if not s or s == "no info": return "" if not s else "No Info"
    return LOCATION_ALIASES.get(s, " ".join(w.capitalize() for w in s.split()))


def normalize_name(value):
    s = normalize_text(value)
    if not s: return ""
    return " ".join(w.capitalize() for w in s.split())


def normalize_unit(value):
    s = normalize_text(value)
    # RES is the source workbook's broad residential category. Keep it distinct
    # from Apartment rather than silently treating every residential unit as a flat.
    aliases = {
        "res":"Residential", "residential":"Residential",
        "flat":"Apartment", "apartments":"Apartment", "apt":"Apartment",
        "challet":"Chalet", "chalets":"Chalet", "villas":"Villa",
        "townhouses":"Townhouse", "twin houses":"Twin House"
    }
    return aliases.get(s, " ".join(w.capitalize() for w in s.split()))


COMMERCIAL_UNIT_KEYWORDS = {"comm", "com", "commercial", "admin", "ad", "med", "medical", "ph", "retail", "ret", "office", "shop", "clinic", "warehouse", "showroom", "business"}


def _g(item, key):
    try:
        v = item.get(key)
    except AttributeError:
        v = None
    if v is None:
        try:
            v = item[key]
        except Exception:
            v = None
    return v


def listing_uid(item, is_db=False):
    """Stable logical identity for a listing (internal only)."""
    original = {}
    raw_original = _g(item, "original")
    if isinstance(raw_original, dict):
        original = raw_original
    else:
        try:
            original = json.loads(_g(item, "original_json") or "{}")
        except Exception:
            original = {}
    stable = None
    for header, value in (original or {}).items():
        h = norm_header(header)
        if h in {"project id", "unit id", "listing id", "reference id", "unit code", "listing code", "reference", "ref", "code"} and clean(value):
            stable = (h, normalize_text(value))
            break
    if stable:
        return f"stable:{stable[0]}:{stable[1]}"
    return "identity:" + "|".join([
        normalize_name(_g(item, "developer")),
        normalize_name(_g(item, "project")),
        normalize_location(_g(item, "location")),
        normalize_unit(_g(item, "unit_type")),
        str(_g(item, "space_min")),
        str(_g(item, "space_max")),
        normalize_text(_g(item, "project_location")),
        normalize_text(_g(item, "company_location")),
    ])


CANONICAL_UNIT_TYPES = (
    "Apartment", "Chalet", "Villa", "Townhouse", "Twin House",
    "Studio", "Hotel Apartment", "Commercial", "Residential",
)


def canonical_unit_type(value):
    s = normalize_text(value or "")
    low = s.lower()
    if not low:
        return ""
    if low in {"no info", "hold", "sold out", "sold", "tba", "n/a", "na", "not available", "-", "by request"}:
        return ""
    if low in ("res", "residential"):
        return "Residential"
    if low in ("apartment", "flat", "apt", "apartments"):
        return "Apartment"
    if low in ("chalet", "chalets", "challet"):
        return "Chalet"
    if low in ("villa", "villas"):
        return "Villa"
    if low in ("townhouse", "townhouses"):
        return "Townhouse"
    if low in ("twin house", "twin houses"):
        return "Twin House"
    if low in ("studio",):
        return "Studio"
    if "hotel" in low or "hotle" in low:
        return "Hotel Apartment"
    toks = set(low.replace("-", " ").split())
    if toks & COMMERCIAL_UNIT_KEYWORDS:
        return "Commercial"
    if "res" in toks:
        return "Residential"
    return ""


def classify_listing_category(unit_type):
    """Derive Residential/Commercial from a unit type. Returns '' when unknown/unreviewed."""
    c = canonical_unit_type(unit_type)
    if c in ("Residential", "Apartment", "Chalet", "Villa", "Townhouse", "Twin House", "Studio", "Hotel Apartment"):
        return "Residential"
    if c == "Commercial":
        return "Commercial"
    return ""


def parse_budget_text(value):
    """Parse client budget text, including M/K and words like million."""
    raw = clean(value)
    if not raw:
        return None, None
    low = raw.lower().replace(",", "")
    # Normalize common written multipliers before the generic parser.
    low = re.sub(r"(million|mn|mio|مليون)\b", "m", low, flags=re.I)
    low = re.sub(r"(thousand|kilo|ألف)\b", "k", low, flags=re.I)
    a,b,_ = split_numeric_range(low, "price")
    return a,b


def parse_space_text(value):
    a,b,_ = split_numeric_range(value, "space")
    return a,b


def parse_additional_fields(value):
    """Parse one additional inventory field per line: Field name: value."""
    raw = clean(value)
    result = {}
    for line_no, line in enumerate(raw.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        if ":" not in line:
            raise ValueError(f"Additional field line {line_no} must use Field name: value.")
        key, val = line.split(":", 1)
        key, val = key.strip(), val.strip()
        if not key:
            raise ValueError(f"Additional field line {line_no} needs a field name.")
        if norm_header(key) in set(CANON) | {"source", "total price", "price/m²", "space", "delivery", "finishing"}:
            raise ValueError(f'"{key}" is already a standard field. Add it in its regular input instead.')
        result[key] = val
    return result



# --- v18 Phase 2: client import, duplicates/merge, language, AI assist ---

def normalize_phone_key(raw):
    """Duplicate-detection key for a phone: digits only, intl prefixes stripped.

    0020... / +20... / 20... (12 digits, Egyptian mobile) -> 01xxxxxxxxx;
    01xxxxxxxxx stays as-is; anything else -> digits as typed.
    """
    digits = re.sub(r"\D", "", clean(raw))
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("20") and len(digits) == 12 and digits[2] == "1":
        digits = "0" + digits[2:]
    return digits
