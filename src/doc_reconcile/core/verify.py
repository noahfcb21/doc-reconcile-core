import calendar
import re
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel

CheckStatus = Literal["PASS", "FAIL", "NEEDS_REVIEW"]
UnitDomain = Literal["commercial", "scientific", "engineering"]

_TWO_PLACES = Decimal("0.01")

_COMMERCIAL_UNITS: dict[str, tuple[str, Decimal]] = {
    "ea": ("COUNT", Decimal(1)),
    "each": ("COUNT", Decimal(1)),
    "pc": ("COUNT", Decimal(1)),
    "pcs": ("COUNT", Decimal(1)),
    "piece": ("COUNT", Decimal(1)),
    "pieces": ("COUNT", Decimal(1)),
    "unit": ("COUNT", Decimal(1)),
    "units": ("COUNT", Decimal(1)),
    "pr": ("COUNT", Decimal(2)),
    "pair": ("COUNT", Decimal(2)),
    "dz": ("COUNT", Decimal(12)),
    "doz": ("COUNT", Decimal(12)),
    "dozen": ("COUNT", Decimal(12)),
    "c": ("COUNT", Decimal(100)),
    "m": ("COUNT", Decimal(1000)),
    "in": ("LENGTH", Decimal(1) / Decimal(12)),
    "inch": ("LENGTH", Decimal(1) / Decimal(12)),
    "inches": ("LENGTH", Decimal(1) / Decimal(12)),
    "ft": ("LENGTH", Decimal(1)),
    "foot": ("LENGTH", Decimal(1)),
    "feet": ("LENGTH", Decimal(1)),
    "lf": ("LENGTH", Decimal(1)),
    "yd": ("LENGTH", Decimal(3)),
    "yard": ("LENGTH", Decimal(3)),
    "yards": ("LENGTH", Decimal(3)),
    "cft": ("LENGTH", Decimal(100)),
    "mft": ("LENGTH", Decimal(1000)),
}

_SCIENTIFIC_UNITS: dict[str, tuple[str, Decimal]] = {
    "%": ("RATIO", Decimal(1)),
    "pct": ("RATIO", Decimal(1)),
    "percent": ("RATIO", Decimal(1)),
    "ppm": ("RATIO", Decimal("0.0001")),
    "ppb": ("RATIO", Decimal("0.0000001")),
    "mg/ml": ("MASS_CONC", Decimal(1)),
    "g/l": ("MASS_CONC", Decimal(1)),
    "ug/ml": ("MASS_CONC", Decimal("0.001")),
    "µg/ml": ("MASS_CONC", Decimal("0.001")),
    "mcg/ml": ("MASS_CONC", Decimal("0.001")),
    "mg/l": ("MASS_CONC", Decimal("0.001")),
    "ng/ml": ("MASS_CONC", Decimal("0.000001")),
    "eu/ml": ("ENDOTOXIN", Decimal(1)),
    "meu/ml": ("ENDOTOXIN", Decimal("0.001")),
    "eu/l": ("ENDOTOXIN", Decimal("0.001")),
    "m": ("MOLARITY", Decimal(1)),
    "mol/l": ("MOLARITY", Decimal(1)),
    "mm": ("MOLARITY", Decimal("0.001")),
    "mmol/l": ("MOLARITY", Decimal("0.001")),
    "um": ("MOLARITY", Decimal("0.000001")),
    "µm": ("MOLARITY", Decimal("0.000001")),
    "umol/l": ("MOLARITY", Decimal("0.000001")),
    "nm": ("MOLARITY", Decimal("0.000000001")),
    "nmol/l": ("MOLARITY", Decimal("0.000000001")),
    "mosm/kg": ("OSMOLALITY", Decimal(1)),
    "mosmol/kg": ("OSMOLALITY", Decimal(1)),
    "osmol/kg": ("OSMOLALITY", Decimal(1000)),
    "ph": ("DIM", Decimal(1)),
    "": ("DIM", Decimal(1)),
}

_RANGE_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:to|-|\u2013)\s*([+-]?\d+(?:\.\d+)?)\s*([A-Za-z%µ/]*)\s*$",
    re.IGNORECASE,
)
_PM_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:\+/-|±)\s*([+-]?\d+(?:\.\d+)?)\s*([A-Za-z%µ/]*)\s*$",
    re.IGNORECASE,
)
_COMP_RE = re.compile(
    r"^\s*(>=|<=|>|<|NLT|NMT)\s*([+-]?\d+(?:\.\d+)?)\s*([A-Za-z%µ/]*)\s*$",
    re.IGNORECASE,
)
_MEAS_RE = re.compile(
    r"^\s*(<=|>=|<|>)?\s*([+-]?\d+(?:\.\d+)?)\s*([A-Za-z%µ/]*)\s*$",
    re.IGNORECASE,
)
_FAIL_QUALITATIVE = {"detected", "positive", "fail", "failed", "present", "oos"}
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d-%B-%Y",
    "%d %B %Y",
)


_MONTH_YEAR_FORMATS = ("%Y-%m", "%Y/%m", "%m/%Y", "%b-%Y", "%b %Y", "%B %Y")
_PRICE_SUFFIX_RE = re.compile(r"^\s*(.+?)\s*(?:/\s*)?(EA|C|M|E)\s*$", re.IGNORECASE)
_RELATIVE_DAYS_RE = re.compile(
    r"^\s*(?:(?:quote|quotation|proposal)\s+)?(?:(?:valid|good)\s+(?:for\s+)?)?"
    r"(\d{1,3})\s*(?:calendar\s+)?days?"
    r"(?:\s+(?:from|after)\s+(?:the\s+)?(?:date\s+of\s+)?"
    r"(?:quote|proposal|issue|bid|estimate|above|this)?\s*(?:date)?)?\s*\.?\s*$",
    re.IGNORECASE,
)
_PRICE_UNIT_DIVISORS: dict[str, tuple[str, Decimal]] = {
    "e": ("E", Decimal(1)),
    "ea": ("E", Decimal(1)),
    "each": ("E", Decimal(1)),
    "c": ("C", Decimal(100)),
    "per 100": ("C", Decimal(100)),
    "m": ("M", Decimal(1000)),
    "per 1000": ("M", Decimal(1000)),
    "per 1,000": ("M", Decimal(1000)),
}


def _normalize_spec_chars(raw: str) -> str:
    return (
        raw.replace("\uf0b3", ">=")
        .replace("\uf0a3", "<=")
        .replace("\uf0b1", "+/-")
        .replace("\uf06d", "\u00b5")
        .replace("\uf0b7", "")
        .replace("\u2264", "<=")
        .replace("\u2265", ">=")
        .replace("\u03bc", "\u00b5")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .strip()
    )


class VerificationCheck(BaseModel):
    check_name: str
    status: CheckStatus
    expected: str | None = None
    actual: str | None = None
    delta: str | None = None
    reason: str | None = None
    citation_page: int | None = None
    citation_snippet: str | None = None


def parse_decimal(raw: Decimal | float | str | None) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    if isinstance(raw, (int, float)):
        try:
            val = Decimal(str(raw))
        except InvalidOperation:
            return None
        return val if val.is_finite() else None

    cleaned = raw.strip()
    if not cleaned:
        return None
    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        negative = True
        cleaned = cleaned[1:-1].strip()
    cleaned = cleaned.replace("$", "").replace(",", "").strip()
    try:
        val = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not val.is_finite():
        return None
    return -abs(val) if negative else val


_ENGINEERING_UNITS: dict[str, tuple[str, Decimal]] = {
    # Length / Thickness (base: mm)
    "mm": ("LENGTH", Decimal(1)),
    "cm": ("LENGTH", Decimal(10)),
    "m": ("LENGTH", Decimal(1000)),
    "in": ("LENGTH", Decimal("25.4")),
    "in.": ("LENGTH", Decimal("25.4")),
    '"': ("LENGTH", Decimal("25.4")),
    "inch": ("LENGTH", Decimal("25.4")),
    "inches": ("LENGTH", Decimal("25.4")),
    "ft": ("LENGTH", Decimal("304.8")),
    "ft.": ("LENGTH", Decimal("304.8")),
    "'": ("LENGTH", Decimal("304.8")),
    "foot": ("LENGTH", Decimal("304.8")),
    "feet": ("LENGTH", Decimal("304.8")),
    "lf": ("LENGTH", Decimal("304.8")),
    "yd": ("LENGTH", Decimal("914.4")),
    "yard": ("LENGTH", Decimal("914.4")),
    "yards": ("LENGTH", Decimal("914.4")),
    "mil": ("LENGTH", Decimal("0.0254")),
    "mils": ("LENGTH", Decimal("0.0254")),
    "um": ("LENGTH", Decimal("0.001")),
    "µm": ("LENGTH", Decimal("0.001")),
    # Area (base: m2)
    "m2": ("AREA", Decimal(1)),
    "sqm": ("AREA", Decimal(1)),
    "sq m": ("AREA", Decimal(1)),
    "sq. m": ("AREA", Decimal(1)),
    "ft2": ("AREA", Decimal("0.09290304")),
    "sf": ("AREA", Decimal("0.09290304")),
    "sqft": ("AREA", Decimal("0.09290304")),
    "sq ft": ("AREA", Decimal("0.09290304")),
    "sq. ft": ("AREA", Decimal("0.09290304")),
    "in2": ("AREA", Decimal("0.00064516")),
    "sq in": ("AREA", Decimal("0.00064516")),
    "sq. in": ("AREA", Decimal("0.00064516")),
    "yd2": ("AREA", Decimal("0.83612736")),
    "sy": ("AREA", Decimal("0.83612736")),
    "sq yd": ("AREA", Decimal("0.83612736")),
    "cm2": ("AREA", Decimal("0.0001")),
    "mm2": ("AREA", Decimal("0.000001")),
    # Mass / Weight (base: kg)
    "kg": ("MASS", Decimal(1)),
    "g": ("MASS", Decimal("0.001")),
    "lb": ("MASS", Decimal("0.45359237")),
    "lbs": ("MASS", Decimal("0.45359237")),
    "oz": ("MASS", Decimal("0.028349523125")),
    "kip": ("MASS", Decimal("453.59237")),
    "kips": ("MASS", Decimal("453.59237")),
    # Pressure / Strength / Static Pressure (base: Pa)
    "pa": ("PRESSURE", Decimal(1)),
    "kpa": ("PRESSURE", Decimal(1000)),
    "mpa": ("PRESSURE", Decimal(1000000)),
    "psi": ("PRESSURE", Decimal("6894.757293168")),
    "ksi": ("PRESSURE", Decimal("6894757.293168")),
    "psf": ("PRESSURE", Decimal("47.88025898")),
    "lb/ft2": ("PRESSURE", Decimal("47.88025898")),
    "lbs/ft2": ("PRESSURE", Decimal("47.88025898")),
    "in wg": ("PRESSURE", Decimal("249.08891")),
    "in. wg": ("PRESSURE", Decimal("249.08891")),
    "in.wg": ("PRESSURE", Decimal("249.08891")),
    "inwc": ("PRESSURE", Decimal("249.08891")),
    "in wc": ("PRESSURE", Decimal("249.08891")),
    "in. wc": ("PRESSURE", Decimal("249.08891")),
    "iwg": ("PRESSURE", Decimal("249.08891")),
    "bar": ("PRESSURE", Decimal(100000)),
    # Volumetric Flow - HVAC & Plumbing (base: L/s)
    "l/s": ("FLOW", Decimal(1)),
    "lps": ("FLOW", Decimal(1)),
    "l/min": ("FLOW", Decimal(1) / Decimal(60)),
    "lpm": ("FLOW", Decimal(1) / Decimal(60)),
    "gpm": ("FLOW", Decimal("0.0630901964")),
    "gal/min": ("FLOW", Decimal("0.0630901964")),
    "cfm": ("FLOW", Decimal("0.4719474432")),
    "ft3/min": ("FLOW", Decimal("0.4719474432")),
    "m3/h": ("FLOW", Decimal(1000) / Decimal(3600)),
    "cmh": ("FLOW", Decimal(1000) / Decimal(3600)),
    # Power / Thermal Capacity (base: W)
    "w": ("POWER", Decimal(1)),
    "watt": ("POWER", Decimal(1)),
    "watts": ("POWER", Decimal(1)),
    "kw": ("POWER", Decimal(1000)),
    "mw": ("POWER", Decimal(1000000)),
    "btu/h": ("POWER", Decimal("0.29307107")),
    "btu/hr": ("POWER", Decimal("0.29307107")),
    "btuh": ("POWER", Decimal("0.29307107")),
    "mbh": ("POWER", Decimal("293.07107")),
    "kbtu/h": ("POWER", Decimal("293.07107")),
    "kbtuh": ("POWER", Decimal("293.07107")),
    "hp": ("POWER", Decimal("745.699872")),
    "rt": ("POWER", Decimal("3516.852842")),
    # Electrical / Lighting
    "v": ("VOLTAGE", Decimal(1)),
    "vac": ("VOLTAGE", Decimal(1)),
    "vdc": ("VOLTAGE", Decimal(1)),
    "volt": ("VOLTAGE", Decimal(1)),
    "volts": ("VOLTAGE", Decimal(1)),
    "kv": ("VOLTAGE", Decimal(1000)),
    "a": ("CURRENT", Decimal(1)),
    "amp": ("CURRENT", Decimal(1)),
    "amps": ("CURRENT", Decimal(1)),
    "ka": ("CURRENT", Decimal(1000)),
    "ma": ("CURRENT", Decimal("0.001")),
    "hz": ("FREQ", Decimal(1)),
    "lm": ("LUMENS", Decimal(1)),
    "lumen": ("LUMENS", Decimal(1)),
    "lumens": ("LUMENS", Decimal(1)),
    "k": ("CCT", Decimal(1)),
    "kelvin": ("CCT", Decimal(1)),
    "lm/w": ("EFFICACY", Decimal(1)),
    "lpw": ("EFFICACY", Decimal(1)),
    "cri": ("CRI", Decimal(1)),
    # Acoustic / Envelope / Finishes
    "db": ("SOUND", Decimal(1)),
    "dba": ("SOUND", Decimal(1)),
    "db(a)": ("SOUND", Decimal(1)),
    "stc": ("STC", Decimal(1)),
    "nrc": ("NRC", Decimal(1)),
    "iic": ("IIC", Decimal(1)),
    "dcof": ("DCOF", Decimal(1)),
    "pei": ("PEI", Decimal(1)),
    "mohs": ("MOHS", Decimal(1)),
    "g/l": ("VOC", Decimal(1)),
    "seer": ("SEER", Decimal(1)),
    "seer2": ("SEER", Decimal(1)),
    "eer": ("EER", Decimal(1)),
    "eer2": ("EER", Decimal(1)),
    "ieer": ("IEER", Decimal(1)),
    "cop": ("COP", Decimal(1)),
    "r-value": ("R_VALUE", Decimal(1)),
    "u-factor": ("U_FACTOR", Decimal(1)),
    "shgc": ("SHGC", Decimal(1)),
    # Duration / Fire Rating / Warranty
    "min": ("TIME_MIN", Decimal(1)),
    "mins": ("TIME_MIN", Decimal(1)),
    "minute": ("TIME_MIN", Decimal(1)),
    "minutes": ("TIME_MIN", Decimal(1)),
    "hr": ("TIME_MIN", Decimal(60)),
    "hrs": ("TIME_MIN", Decimal(60)),
    "hour": ("TIME_MIN", Decimal(60)),
    "hours": ("TIME_MIN", Decimal(60)),
    "yr": ("WARRANTY_YR", Decimal(1)),
    "yrs": ("WARRANTY_YR", Decimal(1)),
    "year": ("WARRANTY_YR", Decimal(1)),
    "years": ("WARRANTY_YR", Decimal(1)),
    # Ratio & Dimensionless
    "%": ("RATIO", Decimal(1)),
    "pct": ("RATIO", Decimal(1)),
    "percent": ("RATIO", Decimal(1)),
    "": ("DIM", Decimal(1)),
}


def convert_unit(
    value: Decimal,
    from_unit: str,
    to_unit: str,
    domain: UnitDomain,
) -> Decimal | None:
    src = " ".join(from_unit.strip().lower().split())
    dst = " ".join(to_unit.strip().lower().split())
    if src == dst:
        return value

    if domain == "commercial":
        table = _COMMERCIAL_UNITS
    elif domain == "scientific":
        table = _SCIENTIFIC_UNITS
    else:
        table = _ENGINEERING_UNITS

    src_entry = table.get(src)
    dst_entry = table.get(dst)
    if src_entry is None or dst_entry is None or src_entry[0] != dst_entry[0]:
        return None
    return (value * src_entry[1]) / dst_entry[1]


def _normalize_price_unit(raw: str | None) -> tuple[str, Decimal] | None:
    if not raw:
        return None
    cleaned = " ".join(raw.strip().lstrip("/").lower().split())
    return _PRICE_UNIT_DIVISORS.get(cleaned)


def parse_commercial_price(
    raw: Decimal | float | str | None,
    price_unit: str | None = None,
) -> tuple[Decimal | None, Decimal, str | None]:
    explicit = _normalize_price_unit(price_unit)
    suffix_unit: tuple[str, Decimal] | None = None
    num = parse_decimal(raw)
    if num is None and isinstance(raw, str) and (m := _PRICE_SUFFIX_RE.match(raw)):
        cand = parse_decimal(m.group(1))
        parsed_unit = _normalize_price_unit(m.group(2))
        if cand is not None and parsed_unit is not None:
            num = cand
            suffix_unit = parsed_unit
    if num is None:
        return None, Decimal(1), None
    if explicit and suffix_unit and explicit[0] != suffix_unit[0]:
        return None, Decimal(1), None
    chosen = suffix_unit or explicit
    if chosen is None:
        return num, Decimal(1), None
    return num, chosen[1], chosen[0]


def check_line_item_math(
    item_label: str,
    qty: Decimal | float | str | None,
    unit_price: Decimal | float | str | None,
    stated_total: Decimal | float | str | None,
    tolerance: Decimal = _TWO_PLACES,
    uom: str | None = None,
    price_unit: str | None = None,
) -> VerificationCheck:
    q = parse_decimal(qty)
    p, price_div, resolved_pu = parse_commercial_price(unit_price, price_unit=price_unit)
    s = parse_decimal(stated_total)
    if q is None or p is None or s is None:
        return VerificationCheck(
            check_name=f"line_math:{item_label}",
            status="NEEDS_REVIEW",
            actual=str(stated_total),
            reason="MISSING_OR_INVALID_NUMERIC",
        )

    uom_up = (uom or "").strip().upper()
    stated_q = s.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)

    # Apply per-C / per-M divisor only when pricing basis is explicit and distinct from qty UOM
    if resolved_pu in ("C", "M") and uom_up != resolved_pu:
        expected = ((q * p) / price_div).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
        delta = (stated_q - expected).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
        if abs(delta) <= tolerance:
            return VerificationCheck(
                check_name=f"line_math:{item_label}",
                status="PASS",
                expected=f"{expected:.2f}",
                actual=f"{stated_q:.2f}",
                delta=f"{delta:.2f}",
            )
        return VerificationCheck(
            check_name=f"line_math:{item_label}",
            status="FAIL",
            expected=f"{expected:.2f}",
            actual=f"{stated_q:.2f}",
            delta=f"{delta:.2f}",
            reason="LINE_MATH_MISMATCH",
        )

    expected = (q * p).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    delta = (stated_q - expected).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    if abs(delta) <= tolerance:
        return VerificationCheck(
            check_name=f"line_math:{item_label}",
            status="PASS",
            expected=f"{expected:.2f}",
            actual=f"{stated_q:.2f}",
            delta=f"{delta:.2f}",
        )

    # If UOM is C/M without a distinct price_unit, route exact per-C/M matches to NEEDS_REVIEW
    if uom_up in ("C", "M"):
        alt_div = Decimal(100) if uom_up == "C" else Decimal(1000)
        alt_expected = ((q * p) / alt_div).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
        alt_delta = (stated_q - alt_expected).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
        if abs(alt_delta) <= tolerance:
            return VerificationCheck(
                check_name=f"line_math:{item_label}",
                status="NEEDS_REVIEW",
                expected=f"{expected:.2f} (or {alt_expected:.2f} per-{uom_up})",
                actual=f"{stated_q:.2f}",
                delta=f"{alt_delta:.2f}",
                reason="AMBIGUOUS_PER_C_OR_M_PRICING",
            )

    return VerificationCheck(
        check_name=f"line_math:{item_label}",
        status="FAIL",
        expected=f"{expected:.2f}",
        actual=f"{stated_q:.2f}",
        delta=f"{delta:.2f}",
        reason="LINE_MATH_MISMATCH",
    )


def check_quote_totals(
    line_totals: list[Decimal | int | float | str | None],
    stated_subtotal: Decimal | float | str | None,
    stated_tax: Decimal | float | str | None,
    stated_total: Decimal | float | str | None,
    tolerance: Decimal = Decimal("0.02"),
) -> list[VerificationCheck]:
    checks: list[VerificationCheck] = []
    parsed_lines = [parse_decimal(x) for x in line_totals]

    if any(x is None for x in parsed_lines):
        checks.append(
            VerificationCheck(
                check_name="quote_subtotal",
                status="NEEDS_REVIEW",
                reason="INCOMPLETE_LINE_TOTALS",
            )
        )
        computed_sub: Decimal | None = None
    else:
        computed_sub = sum(
            (x for x in parsed_lines if x is not None), Decimal("0.00")
        ).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
        sub_val = parse_decimal(stated_subtotal)
        if sub_val is None:
            checks.append(
                VerificationCheck(
                    check_name="quote_subtotal",
                    status="NEEDS_REVIEW",
                    expected=f"{computed_sub:.2f}",
                    reason="MISSING_STATED_SUBTOTAL",
                )
            )
        else:
            delta = (sub_val - computed_sub).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
            checks.append(
                VerificationCheck(
                    check_name="quote_subtotal",
                    status="PASS" if abs(delta) <= tolerance else "FAIL",
                    expected=f"{computed_sub:.2f}",
                    actual=f"{sub_val:.2f}",
                    delta=f"{delta:.2f}",
                    reason=None if abs(delta) <= tolerance else "SUBTOTAL_MISMATCH",
                )
            )

    sub_for_grand = parse_decimal(stated_subtotal)
    if sub_for_grand is None:
        sub_for_grand = computed_sub
    tax_val = parse_decimal(stated_tax) or Decimal("0.00")
    grand_val = parse_decimal(stated_total)

    if sub_for_grand is None or grand_val is None:
        checks.append(
            VerificationCheck(
                check_name="quote_grand_total",
                status="NEEDS_REVIEW",
                reason="MISSING_TOTAL_COMPONENTS",
            )
        )
    else:
        expected_grand = (sub_for_grand + tax_val).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )
        delta = (grand_val - expected_grand).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
        checks.append(
            VerificationCheck(
                check_name="quote_grand_total",
                status="PASS" if abs(delta) <= tolerance else "FAIL",
                expected=f"{expected_grand:.2f}",
                actual=f"{grand_val:.2f}",
                delta=f"{delta:.2f}",
                reason=None if abs(delta) <= tolerance else "GRAND_TOTAL_MISMATCH",
            )
        )

    return checks


def _normalize_text(text: str) -> str:
    cleaned = _normalize_spec_chars(text).replace("\u2022", "")
    return " ".join(cleaned.split()).lower()


def _align_measured_unit(
    meas_val: Decimal,
    meas_unit: str,
    spec_unit: str,
    domain: UnitDomain,
    shared_unit: str | None = None,
) -> tuple[Decimal | None, str | None]:
    shared = _normalize_spec_chars(shared_unit) if shared_unit else ""
    if shared:
        if not spec_unit and not meas_unit:
            spec_unit = shared
            meas_unit = shared
        elif (
            not spec_unit
            and meas_unit
            and convert_unit(Decimal(1), meas_unit, shared, domain=domain) is not None
        ):
            spec_unit = shared
    if not spec_unit and not meas_unit:
        return meas_val, None
    if spec_unit and not meas_unit:
        return None, "MEASURED_UNIT_MISSING"
    if not spec_unit and meas_unit:
        return None, "SPEC_UNIT_MISSING"
    converted = convert_unit(meas_val, meas_unit, spec_unit, domain=domain)
    if converted is None:
        return None, "UNIT_MISMATCH"
    return converted, None


def check_numeric_spec(
    parameter: str,
    spec_raw: str | None,
    measured_raw: str | None,
    domain: UnitDomain = "scientific",
    shared_unit: str | None = None,
) -> VerificationCheck:
    name = f"spec:{parameter}"
    if not spec_raw or not measured_raw:
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            expected=spec_raw,
            actual=measured_raw,
            reason="MISSING_SPEC_OR_MEASURED",
        )

    spec_str = _normalize_spec_chars(spec_raw)
    meas_str = _normalize_spec_chars(measured_raw)

    range_m = _RANGE_RE.match(spec_str)
    pm_m = _PM_RE.match(spec_str)
    comp_m = _COMP_RE.match(spec_str)

    if not (range_m or pm_m or comp_m):
        spec_norm = _normalize_text(spec_str)
        meas_norm = _normalize_text(meas_str)
        if spec_norm == meas_norm:
            return VerificationCheck(
                check_name=name, status="PASS", expected=spec_str, actual=meas_str
            )
        if meas_norm in _FAIL_QUALITATIVE:
            return VerificationCheck(
                check_name=name,
                status="FAIL",
                expected=spec_str,
                actual=meas_str,
                reason="QUALITATIVE_OOS",
            )
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            expected=spec_str,
            actual=meas_str,
            reason="UNPARSED_OR_AMBIGUOUS_QUALITATIVE",
        )

    meas_m = _MEAS_RE.match(meas_str)
    if meas_m is None:
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            expected=spec_str,
            actual=meas_str,
            reason="UNPARSEABLE_MEASURED_VALUE",
        )

    meas_op = meas_m.group(1) or ""
    meas_val = parse_decimal(meas_m.group(2))
    meas_unit = meas_m.group(3) or ""
    if meas_val is None:
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            expected=spec_str,
            actual=meas_str,
            reason="UNPARSEABLE_MEASURED_VALUE",
        )

    if range_m:
        low = Decimal(range_m.group(1))
        high = Decimal(range_m.group(2))
        spec_unit = range_m.group(3) or ""
        val, err = _align_measured_unit(
            meas_val, meas_unit, spec_unit, domain, shared_unit=shared_unit
        )
        if err or val is None:
            return VerificationCheck(
                check_name=name,
                status="NEEDS_REVIEW",
                expected=spec_str,
                actual=meas_str,
                reason=err,
            )
        if meas_op:
            if low == Decimal(0) and high > Decimal(0) and meas_op in ("<", "<=") and val <= high:
                return VerificationCheck(
                    check_name=name,
                    status="PASS",
                    expected=spec_str,
                    actual=meas_str,
                )
            return VerificationCheck(
                check_name=name,
                status="NEEDS_REVIEW",
                expected=spec_str,
                actual=meas_str,
                reason="CENSORED_VALUE_IN_RANGE_SPEC",
            )
        ok = low <= val <= high
        return VerificationCheck(
            check_name=name,
            status="PASS" if ok else "FAIL",
            expected=spec_str,
            actual=meas_str,
            reason=None if ok else "OUT_OF_SPEC_RANGE",
        )

    if pm_m:
        center = Decimal(pm_m.group(1))
        tol = abs(Decimal(pm_m.group(2)))
        spec_unit = pm_m.group(3) or ""
        if meas_op:
            return VerificationCheck(
                check_name=name,
                status="NEEDS_REVIEW",
                expected=spec_str,
                actual=meas_str,
                reason="CENSORED_VALUE_IN_RANGE_SPEC",
            )
        val, err = _align_measured_unit(
            meas_val, meas_unit, spec_unit, domain, shared_unit=shared_unit
        )
        if err or val is None:
            return VerificationCheck(
                check_name=name,
                status="NEEDS_REVIEW",
                expected=spec_str,
                actual=meas_str,
                reason=err,
            )
        ok = (center - tol) <= val <= (center + tol)
        return VerificationCheck(
            check_name=name,
            status="PASS" if ok else "FAIL",
            expected=spec_str,
            actual=meas_str,
            reason=None if ok else "OUT_OF_SPEC_TOLERANCE",
        )

    assert comp_m is not None
    op = comp_m.group(1).upper()
    bound = Decimal(comp_m.group(2))
    spec_unit = comp_m.group(3) or ""
    val, err = _align_measured_unit(
            meas_val, meas_unit, spec_unit, domain, shared_unit=shared_unit
        )
    if err or val is None:
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            expected=spec_str,
            actual=meas_str,
            reason=err,
        )

    if meas_op in ("<", "<="):
        upper_ok = (op in ("<=", "NMT") and val <= bound) or (
            op == "<"
            and ((meas_op == "<" and val <= bound) or (meas_op == "<=" and val < bound))
        )
        if upper_ok:
            return VerificationCheck(
                check_name=name, status="PASS", expected=spec_str, actual=meas_str
            )
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            expected=spec_str,
            actual=meas_str,
            reason="CENSORED_VALUE_AMBIGUOUS",
        )

    if meas_op in (">", ">="):
        lower_ok = (op in (">=", "NLT") and val >= bound) or (
            op == ">"
            and ((meas_op == ">" and val >= bound) or (meas_op == ">=" and val > bound))
        )
        if lower_ok:
            return VerificationCheck(
                check_name=name, status="PASS", expected=spec_str, actual=meas_str
            )
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            expected=spec_str,
            actual=meas_str,
            reason="CENSORED_VALUE_AMBIGUOUS",
        )

    if op in (">=", "NLT"):
        ok = val >= bound
    elif op == ">":
        ok = val > bound
    elif op in ("<=", "NMT"):
        ok = val <= bound
    else:
        ok = val < bound

    return VerificationCheck(
        check_name=name,
        status="PASS" if ok else "FAIL",
        expected=spec_str,
        actual=meas_str,
        reason=None if ok else "OUT_OF_SPEC_BOUND",
    )


def parse_iso_date(raw: str | None) -> date | None:
    if not raw:
        return None
    cleaned = " ".join(raw.split())
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    for fmt in _MONTH_YEAR_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            last_day = calendar.monthrange(dt.year, dt.month)[1]
            return date(dt.year, dt.month, last_day)
        except ValueError:
            continue
    return None


def resolve_expiration_date(
    expiration_date_raw: str | None,
    base_date_raw: str | None = None,
) -> date | None:
    parsed = parse_iso_date(expiration_date_raw)
    if parsed is not None:
        return parsed
    if not expiration_date_raw or not base_date_raw:
        return None
    low = expiration_date_raw.lower()
    if "business" in low or "working" in low:
        return None
    m = _RELATIVE_DAYS_RE.match(expiration_date_raw)
    if m is None:
        return None
    base = parse_iso_date(base_date_raw)
    if base is None:
        return None
    return base + timedelta(days=int(m.group(1)))


def check_not_expired(
    expiration_date_raw: str | None,
    reference_date: date | None = None,
    base_date_raw: str | None = None,
) -> VerificationCheck:
    exp = resolve_expiration_date(expiration_date_raw, base_date_raw=base_date_raw)
    if exp is None:
        return VerificationCheck(
            check_name="expiration_date",
            status="NEEDS_REVIEW",
            actual=expiration_date_raw,
            reason="MISSING_OR_INVALID_DATE",
        )
    ref = reference_date or datetime.now(UTC).astimezone().date()
    if exp < ref:
        return VerificationCheck(
            check_name="expiration_date",
            status="FAIL",
            expected=f">= {ref.isoformat()}",
            actual=exp.isoformat(),
            reason="EXPIRED",
        )
    return VerificationCheck(
        check_name="expiration_date",
        status="PASS",
        expected=f">= {ref.isoformat()}",
        actual=exp.isoformat(),
    )


def verify_citation_in_text(snippet: str | None, page_text: str | None) -> bool:
    if not snippet or not page_text:
        return False
    norm_snippet = _normalize_text(snippet)
    if len(norm_snippet) < 3:
        return False
    norm_page = _normalize_text(page_text)
    if norm_snippet in norm_page:
        return True
    flat_snippet = " ".join(norm_snippet.replace("\\|", " ").replace("|", " ").split())
    if len(flat_snippet) < 3:
        return False
    flat_page = " ".join(norm_page.replace("\\|", " ").replace("|", " ").split())
    return flat_snippet in flat_page

_PAREN_NEG_RE = re.compile(
    r"(?<![A-Za-z0-9.])\(\s*(?:"
    r"(?:(?:USD|EUR|GBP|CAD)\s*[$€£]?|[$€£])\s*"
    r"(?P<num_c>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"|(?P<num_d>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d+|\.\d+)"
    r")(?P<exp>[eE][+-]?\d+)?\s*\)(?![0-9.])"
)
_SIGNED_NEG_RE = re.compile(
    r"(?:^|(?<=[\s|:(]))(?:(?:USD|EUR|GBP|CAD)\s*)?(?:-[$€£]|[$€£]-|-)"
    r"(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?P<exp>[eE][+-]?\d+)?(?![0-9.])"
)
_UNSIGNED_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9.,])(?<![A-Za-z]-)(?:(?:USD|EUR|GBP|CAD)\s*)?[$€£]?\s*"
    r"(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?P<exp>[eE][+-]?\d+)?(?![0-9.])"
)


def _parse_token_decimal(
    num_str: str, exp_str: str | None, *, negative: bool = False
) -> Decimal | None:
    try:
        val = Decimal(num_str.replace(",", "") + (exp_str or ""))
    except InvalidOperation:
        return None
    if negative:
        val = -val
    return Decimal(0) if val == 0 else val


def extract_numeric_tokens(text: str | None) -> set[Decimal]:
    if not text:
        return set()
    tokens: set[Decimal] = set()
    occupied: list[tuple[int, int]] = []

    for m in _PAREN_NEG_RE.finditer(text):
        num_str = m.group("num_c") or m.group("num_d")
        val = _parse_token_decimal(num_str, m.group("exp"), negative=True)
        if val is not None:
            tokens.add(val)
            occupied.append((m.start(), m.end()))

    for m in _SIGNED_NEG_RE.finditer(text):
        if any(s <= m.start() < e for s, e in occupied):
            continue
        val = _parse_token_decimal(m.group("num"), m.group("exp"), negative=True)
        if val is not None:
            tokens.add(val)
            occupied.append((m.start(), m.end()))

    for m in _UNSIGNED_NUM_RE.finditer(text):
        if any(s <= m.start() < e for s, e in occupied):
            continue
        val = _parse_token_decimal(m.group("num"), m.group("exp"), negative=False)
        if val is not None:
            tokens.add(val)

    return tokens


def verify_numeric_in_text(
    raw_value: str | None,
    page_text: str | None,
    *,
    page_tokens: set[Decimal] | None = None,
) -> bool:
    if raw_value is None:
        return True
    val_tokens = extract_numeric_tokens(str(raw_value))
    if not val_tokens:
        return True
    resolved_page_tokens = (
        page_tokens if page_tokens is not None else extract_numeric_tokens(page_text)
    )
    if not resolved_page_tokens:
        return False
    return val_tokens.issubset(resolved_page_tokens)


_EXPLICIT_PRICE_UNIT_HEADER_RE = re.compile(
    r"(?:\b(?:price\s*u(?:nit)?|net\s+price\s*u|pricing\s+basis|"
    r"per\s+(?:c|m|100|1,?000))\b|/\s*[cm]\b)",
    re.IGNORECASE,
)
_PRICE_SUFFIX_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9.,])(?:(?:USD|EUR|GBP|CAD)\s*)?[$€£]?\s*"
    r"(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"\s*/?\s*(?P<pu>[CMcm])\b"
)


def has_grounded_price_unit(
    unit_price_raw: str | None,
    price_unit: str | None,
    page_text: str | None,
    *,
    segment_text: str | None = None,
) -> bool:
    if not price_unit:
        return True
    pu = price_unit.strip().upper().lstrip("/")
    if pu not in ("C", "M"):
        return True

    search_header_text = segment_text or page_text or ""
    if search_header_text and _EXPLICIT_PRICE_UNIT_HEADER_RE.search(search_header_text):
        return True

    if page_text is None:
        return bool(
            unit_price_raw
            and re.search(rf"(?:{pu}|/{pu})\s*$", unit_price_raw.strip(), re.IGNORECASE)
        )

    target_dec, _, _ = parse_commercial_price(unit_price_raw)
    if target_dec is not None:
        for m in _PRICE_SUFFIX_TOKEN_RE.finditer(page_text):
            if m.group("pu").upper() == pu and parse_decimal(m.group("num")) == target_dec:
                return True
    return False


def aggregate_status(checks: list[VerificationCheck]) -> CheckStatus:
    if any(c.status == "FAIL" for c in checks):
        return "FAIL"
    if any(c.status == "NEEDS_REVIEW" for c in checks):
        return "NEEDS_REVIEW"
    return "PASS"


_ENG_NUM_ATOM = r"(?:[+-]?\d+(?:-|\s+)\d+/\d+|[+-]?\d+/\d+|[+-]?\d+(?:,\d{3})*(?:\.\d+)?)"
_ENG_UNIT_ATOM = r"""[A-Za-z%µ/"'.()0-9\-\s]*?"""

_ENG_RANGE_RE = re.compile(
    rf"""^\s*({_ENG_NUM_ATOM})\s*(?:([A-Za-z%µ/"'.]+)\s*)?(?:to|-)\s*({_ENG_NUM_ATOM})\s*({_ENG_UNIT_ATOM})\s*$""",
    re.IGNORECASE,
)
_ENG_PM_RE = re.compile(
    rf"^\s*({_ENG_NUM_ATOM})\s*(?:\+/-|±)\s*({_ENG_NUM_ATOM})\s*({_ENG_UNIT_ATOM})\s*$",
    re.IGNORECASE,
)
_ENG_COMP_RE = re.compile(
    rf"^\s*(>=|<=|>|<|NLT|NMT|MIN\.?|MINIMUM|AT\s+LEAST|MAX\.?|MAXIMUM|NOT\s+TO\s+EXCEED)\s*({_ENG_NUM_ATOM})\s*({_ENG_UNIT_ATOM})\s*$",
    re.IGNORECASE,
)
_ENG_SUFFIX_COMP_RE = re.compile(
    rf"^\s*({_ENG_NUM_ATOM})\s*({_ENG_UNIT_ATOM})\s*\b(MIN\.?|MINIMUM|MAX\.?|MAXIMUM)\s*$",
    re.IGNORECASE,
)
_ENG_MEAS_RE = re.compile(
    rf"^\s*(<=|>=|<|>)?\s*({_ENG_NUM_ATOM})\s*({_ENG_UNIT_ATOM})\s*$",
    re.IGNORECASE,
)
_ENG_DIM_PART_RE = re.compile(
    rf"""^\s*({_ENG_NUM_ATOM})\s*([A-Za-z"'.]*)\s*$""",
    re.IGNORECASE,
)
_STANDARD_CODE_RE = re.compile(
    r"\b("
    r"(?:ASTM|ANSI|ASHRAE|NFPA|ASME|AWWA|AMCA|SMACNA|ISO|IEC|NEMA|IEEE|UL|FM|NSF|ACI|AISC|AWS|TCNA|AWI)"
    r"[\s\-]?[A-Z]?\d{1,5}(?:[.\-]\d{1,4})?"
    r"|IP\d{2}"
    r"|ADA(?:\s+COMPLIANT)?"
    r")\b",
    re.IGNORECASE,
)
_ROMAN_RATING_RE = re.compile(
    r"^\s*(PEI|CLASS|GRADE|TYPE)?\s*(?:CLASS|GRADE|RATING)?\s*([IVX]{1,4}|\d)\s*$",
    re.IGNORECASE,
)
_ROMAN_MAP = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
_NON_COMPLIANT_WORDS = {
    "n/a",
    "none",
    "not rated",
    "unrated",
    "does not comply",
    "non-compliant",
    "not compliant",
    "fail",
    "failed",
    "excluded",
}


def parse_engineering_number(raw: str | None) -> Decimal | None:
    """Parse decimals, comma-separated numbers, and imperial fractions (e.g. 3/4, 1-1/2)."""
    if not raw:
        return None
    cleaned = raw.strip().replace(",", "")
    if not cleaned:
        return None
    if m := re.match(r"^([+-]?\d+)[\s\-]+(\d+)/(\d+)$", cleaned):
        whole = Decimal(m.group(1))
        num = Decimal(m.group(2))
        den = Decimal(m.group(3))
        if den == 0:
            return None
        frac = num / den
        return (whole - frac) if whole < 0 else (whole + frac)
    if m := re.match(r"^([+-]?\d+)/(\d+)$", cleaned):
        den = Decimal(m.group(2))
        if den == 0:
            return None
        return Decimal(m.group(1)) / den
    return parse_decimal(cleaned)


def _norm_eng_unit(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = " ".join(raw.strip().lower().split())
    if cleaned in _ENGINEERING_UNITS:
        return cleaned
    trimmed = cleaned.rstrip(".")
    if trimmed in _ENGINEERING_UNITS:
        return trimmed
    parts = cleaned.split()
    if len(parts) >= 2:
        first_two = f"{parts[0]} {parts[1]}"
        if first_two in _ENGINEERING_UNITS:
            return first_two
        if parts[0].rstrip(".") in _ENGINEERING_UNITS:
            return parts[0].rstrip(".")
    return cleaned


def _parse_eng_dimensions(raw: str) -> tuple[list[Decimal], str] | None:
    cleaned = _normalize_spec_chars(raw)
    if not re.search(r"\s*[x×]\s*", cleaned, re.IGNORECASE):
        return None
    parts = re.split(r"\s*[x×]\s*", cleaned, flags=re.IGNORECASE)
    if len(parts) not in (2, 3):
        return None
    vals: list[Decimal] = []
    units: list[str] = []
    for part in parts:
        m = _ENG_DIM_PART_RE.match(part)
        if not m:
            return None
        num = parse_engineering_number(m.group(1))
        if num is None or num <= 0:
            return None
        vals.append(num)
        units.append(_norm_eng_unit(m.group(2)))

    fallback_unit = next((u for u in reversed(units) if u), "")
    resolved_units = [u or fallback_unit for u in units]
    mm_vals: list[Decimal] = []
    for v, u in zip(vals, resolved_units, strict=True):
        if not u:
            mm_vals.append(v)
        else:
            conv = convert_unit(v, u, "mm", domain="engineering")
            if conv is None:
                return None
            mm_vals.append(conv)
    return sorted(mm_vals), fallback_unit


def extract_standard_codes(raw: str | None) -> set[str]:
    if not raw:
        return set()
    codes: set[str] = set()
    for m in _STANDARD_CODE_RE.finditer(raw):
        norm = re.sub(r"[\s\-]+", "", m.group(1).upper())
        if norm.startswith("ADA"):
            norm = "ADA"
        codes.add(norm)
    return codes


def _extract_roman_or_int_rating(raw: str) -> tuple[str, int] | None:
    m = _ROMAN_RATING_RE.match(raw.strip())
    if not m:
        return None
    prefix = (m.group(1) or "").upper()
    tok = m.group(2).upper()
    if tok in _ROMAN_MAP:
        return prefix, _ROMAN_MAP[tok]
    if tok.isdigit():
        return prefix, int(tok)
    return None


def _align_eng_unit(
    meas_val: Decimal,
    meas_unit: str,
    spec_unit: str,
    shared_unit: str | None,
) -> tuple[Decimal | None, str | None]:
    mu = _norm_eng_unit(meas_unit)
    su = _norm_eng_unit(spec_unit)
    sh = _norm_eng_unit(shared_unit)
    if not mu and sh:
        mu = sh
    if not su and sh:
        su = sh
    if not su or not mu or mu == su:
        return meas_val, None
    converted = convert_unit(meas_val, mu, su, domain="engineering")
    if converted is None:
        return None, "UNIT_MISMATCH"
    return converted, None


def check_engineering_spec(
    parameter: str,
    spec_raw: str | None,
    submitted_raw: str | None,
    shared_unit: str | None = None,
) -> VerificationCheck:
    """Trade-agnostic deterministic verifier for construction/engineering submittals."""
    name = f"submittal_spec:{parameter}"
    if not spec_raw or not spec_raw.strip():
        return VerificationCheck(
            check_name=name,
            status="NEEDS_REVIEW",
            actual=submitted_raw,
            reason="MISSING_SPEC_VALUE",
        )
    if not submitted_raw or not submitted_raw.strip():
        return VerificationCheck(
            check_name=name,
            status="FAIL",
            expected=spec_raw,
            actual=submitted_raw,
            reason="MISSING_SUBMITTED_VALUE",
        )

    spec_norm = _normalize_spec_chars(spec_raw)
    sub_norm = _normalize_spec_chars(submitted_raw)

    # 1. Explicit non-compliance keywords
    if sub_norm.lower() in _NON_COMPLIANT_WORDS and spec_norm.lower() not in _NON_COMPLIANT_WORDS:
        return VerificationCheck(
            check_name=name,
            status="FAIL",
            expected=spec_raw,
            actual=submitted_raw,
            reason="SUBMITTED_NON_COMPLIANT",
        )

    # 2. Required code / standard matching (ASTM, ANSI, ASHRAE, UL, NFPA, NSF, NEMA, IP, ADA)
    req_codes = extract_standard_codes(spec_norm)
    if req_codes:
        sub_codes = extract_standard_codes(sub_norm)
        missing_codes = sorted(req_codes - sub_codes)
        if not missing_codes:
            return VerificationCheck(
                check_name=name,
                status="PASS",
                expected=spec_raw,
                actual=submitted_raw,
            )
        return VerificationCheck(
            check_name=name,
            status="FAIL",
            expected=spec_raw,
            actual=submitted_raw,
            reason=f"MISSING_REQUIRED_STANDARD:{','.join(missing_codes)}",
        )

    # 3. 2D / 3D nominal dimensions (e.g. '12" x 24"' vs '300 mm x 600 mm')
    spec_dims = _parse_eng_dimensions(spec_norm)
    sub_dims = _parse_eng_dimensions(sub_norm)
    if spec_dims is not None and sub_dims is not None:
        s_vals, s_u = spec_dims
        m_vals, m_u = sub_dims
        if len(s_vals) != len(m_vals):
            return VerificationCheck(
                check_name=name,
                status="FAIL",
                expected=spec_raw,
                actual=submitted_raw,
                reason="DIMENSION_COUNT_MISMATCH",
            )
        if bool(s_u) != bool(m_u):
            return VerificationCheck(
                check_name=name,
                status="NEEDS_REVIEW",
                expected=spec_raw,
                actual=submitted_raw,
                reason="DIMENSION_UNIT_MISSING",
            )
        rel_tol = Decimal("0.02") if s_u != m_u else Decimal("0.005")
        diffs = [abs(sv - mv) / sv for sv, mv in zip(s_vals, m_vals, strict=True)]
        if all(d <= rel_tol for d in diffs):
            return VerificationCheck(
                check_name=name,
                status="PASS",
                expected=spec_raw,
                actual=submitted_raw,
            )
        return VerificationCheck(
            check_name=name,
            status="FAIL",
            expected=spec_raw,
            actual=submitted_raw,
            reason="DIMENSION_MISMATCH",
        )

    # 4. PEI / Class / Grade rating comparison (supports Roman numerals like PEI IV)
    spec_rating = _extract_roman_or_int_rating(spec_norm)
    sub_rating = _extract_roman_or_int_rating(sub_norm)
    if spec_rating is not None and sub_rating is not None and (spec_rating[0] or sub_rating[0]):
        if spec_rating[0] and sub_rating[0] and spec_rating[0] != sub_rating[0]:
            return VerificationCheck(
                check_name=name,
                status="NEEDS_REVIEW",
                expected=spec_raw,
                actual=submitted_raw,
                reason="RATING_SCALE_MISMATCH",
            )
        if sub_rating[1] >= spec_rating[1]:
            return VerificationCheck(
                check_name=name,
                status="PASS",
                expected=spec_raw,
                actual=submitted_raw,
            )
        return VerificationCheck(
            check_name=name,
            status="FAIL",
            expected=spec_raw,
            actual=submitted_raw,
            reason="BELOW_MINIMUM_RATING",
        )

    # 5. Parse submitted scalar measurement for numeric spec comparisons
    m_meas = _ENG_MEAS_RE.match(sub_norm)
    if m_meas is not None:
        meas_op = (m_meas.group(1) or "").strip()
        meas_val = parse_engineering_number(m_meas.group(2))
        meas_unit = _norm_eng_unit(m_meas.group(3))
    else:
        meas_op, meas_val, meas_unit = "", None, ""

    # 5a. Tolerance spec: "20 +/- 1 mm"
    if (m := _ENG_PM_RE.match(spec_norm)) and meas_val is not None and not meas_op:
        center = parse_engineering_number(m.group(1))
        tol = parse_engineering_number(m.group(2))
        spec_u = _norm_eng_unit(m.group(3))
        if center is not None and tol is not None:
            aligned, err = _align_eng_unit(meas_val, meas_unit, spec_u, shared_unit)
            if err or aligned is None:
                return VerificationCheck(
                    check_name=name,
                    status="NEEDS_REVIEW",
                    expected=spec_raw,
                    actual=submitted_raw,
                    reason=err or "UNIT_MISMATCH",
                )
            low, high = center - abs(tol), center + abs(tol)
            if low <= aligned <= high:
                return VerificationCheck(
                    check_name=name, status="PASS", expected=spec_raw, actual=submitted_raw
                )
            return VerificationCheck(
                check_name=name,
                status="FAIL",
                expected=spec_raw,
                actual=submitted_raw,
                reason="OUT_OF_TOLERANCE",
            )

    # 5b. Range spec: "3500 - 4000 K" or "18 to 22 mm"
    if (m := _ENG_RANGE_RE.match(spec_norm)) and meas_val is not None and not meas_op:
        low = parse_engineering_number(m.group(1))
        high = parse_engineering_number(m.group(3))
        spec_u = _norm_eng_unit(m.group(4) or m.group(2))
        if low is not None and high is not None and low <= high:
            aligned, err = _align_eng_unit(meas_val, meas_unit, spec_u, shared_unit)
            if err or aligned is None:
                return VerificationCheck(
                    check_name=name,
                    status="NEEDS_REVIEW",
                    expected=spec_raw,
                    actual=submitted_raw,
                    reason=err or "UNIT_MISMATCH",
                )
            if low <= aligned <= high:
                return VerificationCheck(
                    check_name=name, status="PASS", expected=spec_raw, actual=submitted_raw
                )
            return VerificationCheck(
                check_name=name,
                status="FAIL",
                expected=spec_raw,
                actual=submitted_raw,
                reason="OUT_OF_SPEC_RANGE",
            )

    # 5c. Comparator spec: ">= 0.42 DCOF", "Min 4,000 psi", "Max 0.5%", "0.42 DCOF min"
    comp_match = _ENG_COMP_RE.match(spec_norm)
    suffix_match = None if comp_match else _ENG_SUFFIX_COMP_RE.match(spec_norm)
    if (comp_match or suffix_match) and meas_val is not None:
        if comp_match:
            raw_op = comp_match.group(1).upper().strip()
            bound = parse_engineering_number(comp_match.group(2))
            spec_u = _norm_eng_unit(comp_match.group(3))
        else:
            assert suffix_match is not None
            raw_op = suffix_match.group(3).upper().strip()
            bound = parse_engineering_number(suffix_match.group(1))
            spec_u = _norm_eng_unit(suffix_match.group(2))

        op_map = {
            "NLT": ">=",
            "MIN": ">=",
            "MIN.": ">=",
            "MINIMUM": ">=",
            "AT LEAST": ">=",
            "NMT": "<=",
            "MAX": "<=",
            "MAX.": "<=",
            "MAXIMUM": "<=",
            "NOT TO EXCEED": "<=",
        }
        op = op_map.get(" ".join(raw_op.split()), raw_op)
        if bound is not None:
            aligned, err = _align_eng_unit(meas_val, meas_unit, spec_u, shared_unit)
            if err or aligned is None:
                return VerificationCheck(
                    check_name=name,
                    status="NEEDS_REVIEW",
                    expected=spec_raw,
                    actual=submitted_raw,
                    reason=err or "UNIT_MISMATCH",
                )
            ok = (
                (aligned >= bound)
                if op == ">="
                else (aligned > bound)
                if op == ">"
                else (aligned <= bound)
                if op == "<="
                else (aligned < bound)
            )
            if ok and (
                not meas_op
                or (meas_op in ("<", "<=") and op in ("<", "<="))
                or (meas_op in (">", ">=") and op in (">", ">="))
            ):
                return VerificationCheck(
                    check_name=name, status="PASS", expected=spec_raw, actual=submitted_raw
                )
            return VerificationCheck(
                check_name=name,
                status="FAIL",
                expected=spec_raw,
                actual=submitted_raw,
                reason="OUT_OF_SPEC_BOUND",
            )

    # 5d. Exact scalar spec (e.g. "3/4 in" vs "19.05 mm" or "277 V" vs "120 V")
    m_spec_exact = _ENG_MEAS_RE.match(spec_norm)
    if m_spec_exact and not m_spec_exact.group(1) and meas_val is not None and not meas_op:
        spec_val = parse_engineering_number(m_spec_exact.group(2))
        spec_u = _norm_eng_unit(m_spec_exact.group(3))
        if spec_val is not None and (spec_u in _ENGINEERING_UNITS) and (meas_unit in _ENGINEERING_UNITS):
            aligned, err = _align_eng_unit(meas_val, meas_unit, spec_u, shared_unit)
            if err or aligned is None:
                return VerificationCheck(
                    check_name=name,
                    status="NEEDS_REVIEW",
                    expected=spec_raw,
                    actual=submitted_raw,
                    reason=err or "UNIT_MISMATCH",
                )
            rel_tol = Decimal("0.01") if spec_u != meas_unit else Decimal("0.001")
            denom = max(abs(spec_val), Decimal(1))
            if abs(aligned - spec_val) / denom <= rel_tol:
                return VerificationCheck(
                    check_name=name, status="PASS", expected=spec_raw, actual=submitted_raw
                )
            return VerificationCheck(
                check_name=name,
                status="FAIL",
                expected=spec_raw,
                actual=submitted_raw,
                reason="NUMERIC_SPEC_MISMATCH",
            )

    # 6. Qualitative / finish / material text comparison (zero silent approvals on mismatch)
    if _normalize_text(spec_norm) == _normalize_text(sub_norm):
        return VerificationCheck(
            check_name=name,
            status="PASS",
            expected=spec_raw,
            actual=submitted_raw,
        )
    return VerificationCheck(
        check_name=name,
        status="NEEDS_REVIEW",
        expected=spec_raw,
        actual=submitted_raw,
        reason="QUALITATIVE_MISMATCH",
    )
