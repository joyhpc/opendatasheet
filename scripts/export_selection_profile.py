#!/usr/bin/env python3
"""Export Selection Profiles from public device-knowledge JSON.

Generates per-device facts-only selection profile cards and a comparative
index for downstream component selection and comparison workflows.

Reads public sch-review/device-knowledge exports and produces:
  - One selection card per normal IC: {mpn}.json
  - One comparative index: _index.json

The output is intentionally a database-derived view. It exposes normalized
facts, facets, capability tags, and source links; it does not rank or recommend
parts. Product-specific selection tools should consume these profiles and apply
their own scoring, pricing, lifecycle, and project-context policies.

Usage:
    python3 scripts/export_selection_profile.py                     # process all
    python3 scripts/export_selection_profile.py path/to/file.json   # single file
"""

import json
import re
import sys
import argparse
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_EXPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "sch_review_export"
DEFAULT_EXTRACTED_DIR = Path(__file__).resolve().parent.parent / "data" / "extracted"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data" / "selection_profile"

SCHEMA_VERSION = "selection-profile/1.0"
INDEX_SCHEMA_VERSION = "selection-index/1.0"
FACTS_ONLY_BOUNDARY = {
    "scope": "facts_only_selection_view",
    "consumer_role": "external_selection_or_comparison_tool",
    "non_goals": [
        "ranking",
        "recommendation",
        "pricing",
        "inventory",
        "lifecycle_policy",
        "project_specific_weighting",
    ],
}


# ─── Format Detection & Accessors ──────────────────────────────────


def detect_input_format(data: dict) -> str:
    """Detect whether input is flat (v1) or domains-based (v2).
    Returns 'flat' or 'domains'.
    """
    if "domains" in data and isinstance(data["domains"], dict):
        return "domains"
    return "flat"


def get_extraction(data: dict) -> dict:
    """Get electrical extraction from either format."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("electrical", {})
    return data.get("extraction", {})


def get_pin_data(data: dict) -> dict:
    """Get pin extraction from either format."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("pin", {})
    return data.get("pin_extraction", {})


def get_pin_index(data: dict) -> dict:
    """Get pin index from either format."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        pin = data["domains"].get("pin", {})
        return pin.get("pin_index", pin)
    return data.get("pin_index", {})


def get_thermal_data(data: dict) -> dict:
    """Get thermal data from either format."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("thermal", {})
    return {}


def get_design_context(data: dict) -> dict:
    """Get design context from either format."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("design_context", {})
    return data.get("design_extraction", {})


def get_register_data(data: dict) -> dict:
    """Get register data (only available in domains format)."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("register", {})
    return {}


def get_timing_data(data: dict) -> dict:
    """Get timing data from either format."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("timing", {})
    return data.get("timing", {})


def get_power_sequence_data(data: dict) -> dict:
    """Get power sequence data (only available in domains format)."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("power_sequence", {})
    return {}


def get_parametric_data(data: dict) -> dict:
    """Get parametric data (only available in domains format)."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        return data["domains"].get("parametric", {})
    return {}


def get_capability_blocks(data: dict) -> dict:
    """Get top-level capability blocks exported for consumer discovery."""
    blocks = data.get("capability_blocks", {})
    return blocks if isinstance(blocks, dict) else {}


def get_constraint_blocks(data: dict) -> dict:
    """Get top-level constraint blocks used for review-required facets."""
    blocks = data.get("constraint_blocks", {})
    return blocks if isinstance(blocks, dict) else {}


def get_component(data: dict) -> dict:
    """Get component metadata from either format."""
    fmt = detect_input_format(data)
    if fmt == "domains":
        elec = data["domains"].get("electrical", {})
        comp = elec.get("component", {})
        if not comp:
            # Fallback: component may be at top level in some v2 extractions
            comp = data.get("component", {})
        if not comp and data.get("mpn"):
            comp = {
                "mpn": data.get("mpn"),
                "manufacturer": data.get("manufacturer"),
                "category": data.get("category"),
                "description": data.get("description"),
            }
        return comp
    ext = data.get("extraction", {})
    comp = ext.get("component", {}) if isinstance(ext, dict) else {}
    if not comp and data.get("mpn"):
        comp = {
            "mpn": data.get("mpn"),
            "manufacturer": data.get("manufacturer"),
            "category": data.get("category"),
            "description": data.get("description"),
        }
    return comp


# ─── Spec Extraction Helpers ────────────────────────────────────────


# Pattern tuples: (spec_key, symbol_patterns, parameter_patterns, unit_hints, exclude_patterns)
SPEC_PATTERNS = [
    (
        "input_voltage",
        [r"^V[_\(]?IN", r"^VCC$", r"^VDD$", r"^VSUP"],
        [r"input.*volt.*range", r"input.*operat", r"supply.*volt.*range",
         r"^input\s+volt"],
        ("V",),
        [r"dropout", r"VIN\s*-\s*V", r"VIN-VO"],
    ),
    (
        "output_voltage",
        [r"^V[_\(]?OUT"],
        [r"output\s+volt.*range", r"output\s+volt.*adjust",
         r"^output\s+volt"],
        ("V",),
        [],
    ),
    (
        "output_current",
        [r"^I[_\(]?OUT", r"^I[_\(]?LOAD", r"^I[_\(]?LIM", r"^I[_\(]?OCL"],
        [r"output\s+current", r"load\s+current", r"current\s+limit",
         r"source\s+current\s+limit"],
        ("A", "mA"),
        [r"\bLDO\b.*current\s+limit", r"current\s+limit.*\bLDO\b"],
    ),
    (
        "quiescent_current",
        [r"^I[_\(]?Q\b", r"^I[_\(]?GND\b", r"^I[_\(]?SUPPLY"],
        [r"quiescent\s+curr", r"supply\s+curr.*operat",
         r"VDD\s+supply\s+curr"],
        ("uA", "\u00b5A", "\u03bcA", "mA"),
        [],
    ),
    (
        "switching_frequency",
        [r"^f[_\(]?SW", r"^F[_\(]?OSC", r"^f[_\(]?CLK"],
        [r"switch.*freq", r"oscillat.*freq", r"PWM.*freq"],
        ("kHz", "MHz", "Hz"),
        [],
    ),
    (
        "dropout_voltage",
        [r"^V[_\(]?DO\b", r"^VIN\-VO", r"^V[_\(]?DROP"],
        [r"dropout\s+volt", r"drop.?out"],
        ("V", "mV"),
        [],
    ),
    (
        "reference_voltage",
        [r"^V[_\(]?REF", r"^V[_\(]?FB\b", r"^VFEEDBACK"],
        [r"reference\s+volt", r"feedback.*volt.*regul",
         r"feedback.*volt"],
        ("V", "mV"),
        [],
    ),
    (
        "enable_threshold",
        [r"^V.*EN", r"^VTH.*EN", r"^VIH.*EN", r"^VIL.*EN"],
        [r"enable.*thresh", r"enable.*volt.*ris", r"enable.*high"],
        ("V",),
        [],
    ),
    (
        "uvlo_threshold",
        [r"^V[_\(]?UVLO"],
        [r"UVLO\s+thresh", r"under.?volt.*lock"],
        ("V",),
        [],
    ),
    (
        "thermal_shutdown",
        [r"^T[_\(]?SD", r"^TSDN"],
        [r"thermal\s+shut", r"over.?temp.*shut"],
        ("\u00b0C", "C"),
        [],
    ),
]

# Patterns for temperature range extraction from absolute maximum ratings
TEMP_AMR_PATTERNS = [
    (
        "operating",
        [r"^T[_\(]?A$", r"^T[_\(]?OP", r"^T[_\(]?AMB"],
        [r"operat.*temp", r"ambient.*temp.*operat", r"ambient.*temp.*range"],
    ),
    (
        "junction",
        [r"^T[_\(]?J", r"^TJmax"],
        [r"junction\s+temp", r"maximum\s+junction"],
    ),
    (
        "storage",
        [r"^T[_\(]?S", r"^T[_\(]?STG"],
        [r"storage\s+temp"],
    ),
]


def _safe_numeric(value) -> float | int | None:
    """Convert a value to a number, returning None on failure."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _match_symbol(key: str | None, patterns: list[str]) -> bool:
    """Check if a dict key matches any symbol regex patterns."""
    if not key:
        return False
    base_key = key.split("_")[0] if "_" in key else key
    for pat in patterns:
        if re.match(pat, base_key, re.IGNORECASE):
            return True
        if re.match(pat, key, re.IGNORECASE):
            return True
    return False


def _match_param(param_desc: str, patterns: list[str]) -> bool:
    """Check if a parameter description matches any patterns."""
    if not param_desc:
        return False
    for pat in patterns:
        if re.search(pat, param_desc, re.IGNORECASE):
            return True
    return False


def _unit_ok(unit: str | None, allowed: tuple[str, ...]) -> bool:
    """Check whether the unit is compatible with the expected spec."""
    if not allowed:
        return True
    if not unit:
        return True
    normalized = _canonical_unit(unit).replace("\u00b0", "")
    for a in allowed:
        a_norm = _canonical_unit(a).replace("\u00b0", "")
        if normalized.lower() == a_norm.lower():
            return True
    return False


def _sanitize(s: str) -> str:
    """Sanitize a string for use as a filename or dict key."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", s)


def _format_range(lo, hi, unit: str = "V") -> str | None:
    """Format a min-max range as a string like '3.0-5.5V'."""
    if lo is not None and hi is not None:
        return f"{lo}-{hi}{unit}"
    if hi is not None:
        return f"<={hi}{unit}"
    if lo is not None:
        return f">={lo}{unit}"
    return None


def _format_value_unit(value, unit: str = "") -> str | None:
    """Format a single value with its unit."""
    if value is None:
        return None
    return f"{value}{unit}"


def _canonical_unit(unit: str | None) -> str:
    """Normalize common unit spellings and legacy mojibake for comparisons."""
    if not unit:
        return ""
    normalized = str(unit).strip()
    normalized = (
        normalized
        .replace("\u00b5", "u")
        .replace("\u03bc", "u")
        .replace("碌", "u")
        .replace("掳", "\u00b0")
        .replace("\u2103", "\u00b0C")
    )
    normalized = re.sub(r"\s+", "", normalized)
    lower = normalized.lower()
    aliases = {
        "a": "A",
        "ma": "mA",
        "ua": "uA",
        "na": "nA",
        "v": "V",
        "mv": "mV",
        "hz": "Hz",
        "khz": "kHz",
        "mhz": "MHz",
        "ghz": "GHz",
        "c": "C",
        "\u00b0c": "C",
        "c/w": "C/W",
        "\u00b0c/w": "C/W",
        "w": "W",
        "mw": "mW",
    }
    return aliases.get(lower, normalized)


UNIT_FACTORS = {
    ("A", "A"): 1.0,
    ("mA", "A"): 0.001,
    ("uA", "A"): 0.000001,
    ("nA", "A"): 0.000000001,
    ("A", "uA"): 1_000_000.0,
    ("mA", "uA"): 1_000.0,
    ("uA", "uA"): 1.0,
    ("nA", "uA"): 0.001,
    ("V", "V"): 1.0,
    ("mV", "V"): 0.001,
    ("V", "mV"): 1_000.0,
    ("mV", "mV"): 1.0,
    ("Hz", "Hz"): 1.0,
    ("kHz", "Hz"): 1_000.0,
    ("MHz", "Hz"): 1_000_000.0,
    ("GHz", "Hz"): 1_000_000_000.0,
    ("Hz", "MHz"): 0.000001,
    ("kHz", "MHz"): 0.001,
    ("MHz", "MHz"): 1.0,
    ("GHz", "MHz"): 1_000.0,
    ("C", "C"): 1.0,
    ("C/W", "C/W"): 1.0,
    ("W", "W"): 1.0,
    ("mW", "W"): 0.001,
}


def _normalize_value(value, unit: str | None, target_unit: str) -> float | int | None:
    """Convert numeric value to target_unit when a known conversion exists."""
    numeric = _safe_numeric(value)
    if numeric is None:
        return None
    source = _canonical_unit(unit)
    target = _canonical_unit(target_unit)
    if not source or source == target:
        return numeric
    factor = UNIT_FACTORS.get((source, target))
    if factor is None:
        return None
    converted = numeric * factor
    return int(converted) if float(converted).is_integer() else converted


def _spec_number(spec: dict | None, key: str, target_unit: str) -> float | int | None:
    if not isinstance(spec, dict):
        return None
    return _normalize_value(spec.get(key), spec.get("unit"), target_unit)


def _spec_preferred_number(
    spec: dict | None,
    target_unit: str,
    order: tuple[str, ...] = ("max", "typ", "min"),
) -> float | int | None:
    if not isinstance(spec, dict):
        return None
    for key in order:
        value = _spec_number(spec, key, target_unit)
        if value is not None:
            return value
    return None


def _feature_value(value) -> str:
    """Normalize feature values without losing recognizable protocol names."""
    text = str(value).strip().lower()
    text = re.sub(r"\bmipi\s+csi", "mipi_csi", text)
    text = re.sub(r"\s+", " ", text)
    return text


def _tag_token(value) -> str:
    text = str(value).strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_")


def _add_feature(features: set[str], prefix: str, value) -> None:
    if value is None:
        return
    normalized = _feature_value(value)
    if normalized:
        features.add(f"{prefix}:{normalized}")


# ─── Key Spec Extraction from Raw Electrical Data ───────────────────


def _extract_key_specs_from_raw(elec_chars: list, abs_max: list) -> list[dict]:
    """Extract key specs from raw electrical_characteristics and
    absolute_maximum_ratings lists (v1 flat format).

    Returns a list of spec dicts with name, value, min, typ, max, unit.
    """
    specs = []
    found_keys = set()

    for pattern_tuple in SPEC_PATTERNS:
        spec_key = pattern_tuple[0]
        sym_pats = pattern_tuple[1]
        param_pats = pattern_tuple[2]
        unit_hint = pattern_tuple[3]
        exclude_pats = pattern_tuple[4] if len(pattern_tuple) > 4 else []

        if spec_key in found_keys:
            continue

        best_entry = None
        best_score = -1

        for item in elec_chars:
            if not isinstance(item, dict):
                continue
            sym = item.get("symbol", "")
            param_name = item.get("parameter", "")
            unit = item.get("unit", "")

            # Check exclusion
            if exclude_pats:
                haystack = f"{sym} {param_name}"
                if any(re.search(ep, haystack, re.IGNORECASE) for ep in exclude_pats):
                    continue

            sym_match = _match_symbol(sym, sym_pats) if sym_pats else False
            param_match = _match_param(param_name, param_pats) if param_pats else False

            if not sym_match and not param_match:
                continue
            if not _unit_ok(unit, unit_hint):
                continue

            score = 0
            for vk in ("min", "typ", "max"):
                if _safe_numeric(item.get(vk)) is not None:
                    score += 1
            if sym_match:
                score += 3
            if param_match:
                score += 2

            if score > best_score:
                best_score = score
                best_entry = item

        if best_entry is not None:
            spec = {"name": spec_key}
            for vk in ("min", "typ", "max"):
                v = _safe_numeric(best_entry.get(vk))
                if v is not None:
                    spec[vk] = v
            if best_entry.get("unit"):
                spec["unit"] = best_entry["unit"]
            if best_entry.get("parameter"):
                spec["parameter"] = best_entry["parameter"]
            if spec.get("min") is not None or spec.get("typ") is not None or spec.get("max") is not None:
                specs.append(spec)
                found_keys.add(spec_key)

    return specs


def _extract_key_specs_from_params(params: dict) -> list[dict]:
    """Extract key specs from electrical_parameters dict (keyed by symbol).

    Returns a list of spec dicts with name, value, min, typ, max, unit.
    """
    specs = []
    found_keys = set()

    for pattern_tuple in SPEC_PATTERNS:
        spec_key = pattern_tuple[0]
        sym_pats = pattern_tuple[1]
        param_pats = pattern_tuple[2]
        unit_hint = pattern_tuple[3]
        exclude_pats = pattern_tuple[4] if len(pattern_tuple) > 4 else []

        if spec_key in found_keys:
            continue

        best_entry = None
        best_score = -1

        for key, entry in params.items():
            if not isinstance(entry, dict):
                continue
            param_name = entry.get("parameter", "")
            unit = entry.get("unit", "")

            if exclude_pats:
                haystack = f"{key} {param_name}"
                if any(re.search(ep, haystack, re.IGNORECASE) for ep in exclude_pats):
                    continue

            sym_match = _match_symbol(key, sym_pats) if sym_pats else False
            param_match = _match_param(param_name, param_pats) if param_pats else False

            if not sym_match and not param_match:
                continue
            if not _unit_ok(unit, unit_hint):
                continue

            score = 0
            for vk in ("min", "typ", "max"):
                if _safe_numeric(entry.get(vk)) is not None:
                    score += 1
            if sym_match:
                score += 3
            if param_match:
                score += 2
            if "_" not in key:
                score += 1

            if score > best_score:
                best_score = score
                best_entry = entry

        if best_entry is not None:
            spec = {"name": spec_key}
            for vk in ("min", "typ", "max"):
                v = _safe_numeric(best_entry.get(vk))
                if v is not None:
                    spec[vk] = v
            if best_entry.get("unit"):
                spec["unit"] = best_entry["unit"]
            if best_entry.get("parameter"):
                spec["parameter"] = best_entry["parameter"]
            if spec.get("min") is not None or spec.get("typ") is not None or spec.get("max") is not None:
                specs.append(spec)
                found_keys.add(spec_key)

    return specs


def _specs_to_map(specs: list[dict]) -> dict:
    """Convert internal spec list into the checked-in selection-profile shape."""
    result = {}
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        name = spec.get("name")
        if not name:
            continue
        record = {key: value for key, value in spec.items() if key != "name"}
        if record:
            result[name] = record
    return result


def _iter_param_dict_items(params: dict) -> list[dict]:
    if not isinstance(params, dict):
        return []
    return [
        {**entry, "symbol": key}
        for key, entry in params.items()
        if isinstance(entry, dict)
    ]


def _extract_abs_max_specs(abs_max: dict | list) -> dict:
    """Extract selection specs that are naturally sourced from abs-max ratings."""
    items = abs_max if isinstance(abs_max, list) else _iter_param_dict_items(abs_max)
    specs = {}

    for item in items:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol", "")
        parameter = item.get("parameter", "")
        unit = item.get("unit", "")
        max_v = _safe_numeric(item.get("max"))
        min_v = _safe_numeric(item.get("min"))

        if max_v is None and min_v is None:
            continue

        if (
            _unit_ok(unit, ("V",))
            and (
                _match_symbol(symbol, [r"^V[_\(]?IN", r"^VCC$", r"^VDD$", r"^VSUP"])
                or _match_param(parameter, [r"input.*volt", r"supply.*volt"])
            )
        ):
            record = {}
            if min_v is not None:
                record["min"] = min_v
            if max_v is not None:
                record["max"] = max_v
            record["unit"] = unit or "V"
            specs.setdefault("input_voltage_abs_max", record)

        if (
            _unit_ok(unit, ("A", "mA"))
            and (
                _match_symbol(symbol, [r"^I[_\(]?OUT", r"^I[_\(]?LOAD"])
                or _match_param(parameter, [r"output\s+current", r"load\s+current"])
            )
        ):
            record = {}
            if min_v is not None:
                record["min"] = min_v
            if max_v is not None:
                record["max"] = max_v
            record["unit"] = unit or "A"
            specs.setdefault("output_current", record)

    return specs


# ─── Operating Conditions Extraction ────────────────────────────────


def _extract_operating_conditions(elec_chars, abs_max_ratings) -> dict:
    """Extract operating conditions (temperature range, voltage range, etc.)
    from raw lists or dicts of electrical characteristics and abs max ratings.
    """
    operating = {}

    # Handle both list (v1) and dict (v2) formats for abs max
    abs_items = []
    if isinstance(abs_max_ratings, list):
        abs_items = abs_max_ratings
    elif isinstance(abs_max_ratings, dict):
        abs_items = [
            {**v, "symbol": k} for k, v in abs_max_ratings.items()
            if isinstance(v, dict)
        ]

    elec_items = []
    if isinstance(elec_chars, list):
        elec_items = elec_chars
    elif isinstance(elec_chars, dict):
        elec_items = [
            {**v, "symbol": k} for k, v in elec_chars.items()
            if isinstance(v, dict)
        ]

    # Temperature range from absolute maximum ratings
    for temp_type, sym_pats, param_pats in TEMP_AMR_PATTERNS:
        for item in abs_items:
            if not isinstance(item, dict):
                continue
            sym = item.get("symbol", "")
            param_name = item.get("parameter", "")
            if _match_symbol(sym, sym_pats) or _match_param(param_name, param_pats):
                t_min = _safe_numeric(item.get("min"))
                t_max = _safe_numeric(item.get("max"))
                if temp_type == "operating":
                    if t_min is not None:
                        operating.setdefault("temp_min", t_min)
                    if t_max is not None:
                        operating.setdefault("temp_max", t_max)
                elif temp_type == "junction" and t_max is not None:
                    operating.setdefault("tj_max", t_max)
                break

    # VIN operating range
    for item in elec_items:
        if not isinstance(item, dict):
            continue
        sym = item.get("symbol", "")
        param_name = item.get("parameter", "")
        if _match_symbol(sym, [r"^V[_\(]?IN", r"^VCC$", r"^VDD$"]) or \
           _match_param(param_name, [r"input.*volt.*range", r"supply.*volt.*range"]):
            # Skip dropout entries
            haystack = f"{sym} {param_name}"
            if re.search(r"dropout|VIN\s*-\s*V", haystack, re.IGNORECASE):
                continue
            vin_min = _safe_numeric(item.get("min"))
            vin_max = _safe_numeric(item.get("max"))
            if vin_min is not None or vin_max is not None:
                operating.setdefault("vin_min", vin_min)
                operating.setdefault("vin_max", vin_max)
                break

    return operating


# ─── Thermal Summary ────────────────────────────────────────────────


def _classify_thermal_key(item: dict) -> str | None:
    """Classify a thermal parameter into a normalized key."""
    symbol = (item.get("symbol") or "").upper().replace(" ", "")
    parameter = (item.get("parameter") or "").lower()
    conditions = (item.get("conditions") or "").lower()
    haystack = f"{symbol} {parameter} {conditions}"

    if "power dissipation capacitance" in parameter:
        return None
    if "power dissipation" in parameter or re.match(r"^P[Dd]$", symbol):
        return "power_dissipation"
    if re.search(r"(PSI|\u03a8)\s*JT", symbol) or "junction-to-top" in parameter:
        return "psi_jt"
    if re.search(r"(PSI|\u03a8)\s*JB", symbol) or "junction-to-board characterization" in parameter:
        return "psi_jb"
    if re.search(r"(R|\u03b8|\u0398).*JC", symbol) or "junction-to-case" in parameter:
        if "bottom" in haystack or "bot" in symbol:
            return "theta_jc_bottom"
        if "top" in haystack:
            return "theta_jc_top"
        return "theta_jc"
    if re.search(r"(R|\u03b8|\u0398).*JB", symbol) or "junction-to-board" in parameter:
        return "theta_jb"
    if re.search(r"(R|\u03b8|\u0398).*JA", symbol) or "junction-to-ambient" in parameter:
        return "theta_ja"
    if "thermal resistance" in parameter:
        return "theta_ja"
    return None


def _build_thermal_summary(raw_elec, raw_abs, thermal_domain: dict) -> dict:
    """Build a thermal summary from raw electrical/abs-max lists and
    thermal domain data.
    """
    thermal = {}

    # Extract from raw lists (v1 format)
    for source_items in (raw_elec or [], raw_abs or []):
        items = source_items if isinstance(source_items, list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            key = _classify_thermal_key(item)
            if key and key not in thermal:
                record = {}
                for vk in ("min", "typ", "max"):
                    v = _safe_numeric(item.get(vk))
                    if v is not None:
                        record[vk] = v
                if not record:
                    v = _safe_numeric(item.get("value"))
                    if v is not None:
                        record["typ"] = v
                if item.get("unit"):
                    record["unit"] = item["unit"]
                if record:
                    thermal[key] = record

    # Merge in thermal domain data (v2 format)
    if isinstance(thermal_domain, dict):
        for key, entry in thermal_domain.items():
            if not isinstance(entry, dict):
                continue
            if key in thermal:
                continue
            record = {}
            for vk in ("min", "typ", "max"):
                v = _safe_numeric(entry.get(vk))
                if v is not None:
                    record[vk] = v
            if not record:
                v = _safe_numeric(entry.get("value"))
                if v is not None:
                    record["typ"] = v
            if entry.get("unit"):
                record["unit"] = entry["unit"]
            if record:
                thermal[key] = record

    return thermal


# ─── Register Summary ───────────────────────────────────────────────


def _build_register_summary(register_data: dict) -> dict:
    """Extract register summary: bus_type and register_count."""
    if not register_data:
        return {}

    summary = register_data.get("register_map_summary", {})
    registers = register_data.get("registers", [])

    result = {}
    bus_type = summary.get("bus_type")
    if bus_type:
        result["bus_type"] = bus_type

    register_count = summary.get("total_registers")
    if register_count is None and isinstance(registers, list):
        register_count = len(registers)
    if register_count is not None and register_count > 0:
        result["register_count"] = register_count

    addr_range = summary.get("address_range")
    if addr_range:
        result["address_range"] = addr_range

    return result


# ─── Package & Pin Count Extraction ─────────────────────────────────


def _extract_packages_and_pin_count(pin_index: dict, design_ctx: dict) -> tuple[list[str], int]:
    """Extract package names and pin count from pin index and design context."""
    packages = []
    pin_count = 0

    # From pin_index (v1 and v2)
    pkgs = pin_index.get("packages", {})
    if isinstance(pkgs, dict):
        for pkg_name, pkg_info in pkgs.items():
            packages.append(pkg_name)
            if isinstance(pkg_info, dict):
                pc = pkg_info.get("pin_count")
                if isinstance(pc, int) and pc > pin_count:
                    pin_count = pc

                # If pin_count not present, check for nested "pins" dict (v2)
                if not isinstance(pc, int) or pc == 0:
                    pins = pkg_info.get("pins", {})
                    if isinstance(pins, dict) and len(pins) > pin_count:
                        pin_count = len(pins)

                # v1 flat format: pkg_info IS the pins dict directly
                # (keyed by pin number like "1", "2", "3")
                if not isinstance(pc, int) and "pins" not in pkg_info:
                    # Check if the values look like pin entries (have "name" key)
                    pin_entries = [
                        v for v in pkg_info.values()
                        if isinstance(v, dict) and "name" in v
                    ]
                    if pin_entries and len(pin_entries) > pin_count:
                        pin_count = len(pin_entries)

    # Supplement from design_context if no packages found
    if not packages and isinstance(design_ctx, dict):
        # design_context may have package info in supply_recommendations or topology
        pass  # No standard location; leave empty

    return sorted(set(packages)), pin_count


def _with_operating_aliases(operating_conditions: dict) -> dict:
    """Add stable range aliases while preserving the source-derived fields."""
    if not isinstance(operating_conditions, dict):
        return {}
    operating = dict(operating_conditions)

    if "vin_range" not in operating:
        vin_min = operating.get("vin_min")
        vin_max = operating.get("vin_max")
        if vin_min is not None and vin_max is not None:
            operating["vin_range"] = [vin_min, vin_max]

    if "temp_range" not in operating:
        temp_min = operating.get("temp_min")
        temp_max = operating.get("temp_max")
        if temp_min is not None and temp_max is not None:
            operating["temp_range"] = [temp_min, temp_max]
            operating.setdefault("temp_unit", "C")

    return operating


def _features_from_capabilities(capability_blocks: dict, constraint_blocks: dict) -> list[str]:
    """Convert capability/constraint blocks into deterministic filter tags."""
    features: set[str] = set()

    for block_name, block in sorted(capability_blocks.items()):
        if not isinstance(block, dict):
            continue
        block_token = _tag_token(block_name)
        if block_token:
            features.add(f"capability:{block_token}")

        block_class = block.get("class")
        if block_class:
            _add_feature(features, "capability_class", block_class)

        protocols = block.get("protocols")
        if isinstance(protocols, list):
            for protocol in protocols:
                _add_feature(features, "protocol", protocol)

    serial_bridge = capability_blocks.get("serial_video_bridge")
    if isinstance(serial_bridge, dict) and serial_bridge.get("present", True):
        features.add("function:automotive_video_serdes")
        _add_feature(features, "role", serial_bridge.get("device_role"))
        _add_feature(features, "system_path", serial_bridge.get("system_path"))

        for link_family in serial_bridge.get("link_families") or []:
            _add_feature(features, "link_family", link_family)

        for section_name in ("video_input", "video_output"):
            section = serial_bridge.get(section_name)
            if not isinstance(section, dict):
                continue
            _add_feature(features, section_name, section.get("protocol"))
            for phy in section.get("phy_types") or []:
                _add_feature(features, "phy", phy)

        control_plane = serial_bridge.get("control_plane")
        if isinstance(control_plane, dict):
            for protocol in control_plane.get("protocols") or []:
                _add_feature(features, "control", protocol)

    mipi_phy = capability_blocks.get("mipi_phy")
    if isinstance(mipi_phy, dict) and mipi_phy.get("present", True):
        features.add("function:mipi_phy")
        for phy in mipi_phy.get("phy_types") or []:
            _add_feature(features, "phy", phy)
        for direction in mipi_phy.get("directions") or []:
            _add_feature(features, "mipi_direction", direction)
        _add_feature(features, "transport", mipi_phy.get("transport"))

    for block_name, block in sorted(constraint_blocks.items()):
        if isinstance(block, dict) and block.get("review_required"):
            token = _tag_token(block_name)
            if token:
                features.add(f"review_required:{token}")

    return sorted(features)


def _collect_phy_types(*sections: dict | None) -> list[str]:
    values: set[str] = set()
    for section in sections:
        if not isinstance(section, dict):
            continue
        for phy in section.get("phy_types") or []:
            if phy:
                values.add(str(phy))
    return sorted(values)


def _build_capability_summary(capability_blocks: dict, constraint_blocks: dict) -> dict:
    """Build a compact capability view for comparison tools."""
    summary: dict = {
        "blocks": sorted(capability_blocks),
        "review_required": sorted(
            name for name, block in constraint_blocks.items()
            if isinstance(block, dict) and block.get("review_required")
        ),
    }

    serial_bridge = capability_blocks.get("serial_video_bridge")
    if isinstance(serial_bridge, dict) and serial_bridge.get("present", True):
        video_input = serial_bridge.get("video_input") or {}
        video_output = serial_bridge.get("video_output") or {}
        serial_links = serial_bridge.get("serial_links") or {}
        bridge_summary = {
            "device_role": serial_bridge.get("device_role"),
            "application_domain": serial_bridge.get("application_domain"),
            "system_path": serial_bridge.get("system_path"),
            "link_families": serial_bridge.get("link_families") or [],
            "link_direction": serial_bridge.get("link_direction"),
            "serial_link_count": serial_links.get("port_count"),
            "video_input_protocol": video_input.get("protocol"),
            "video_output_protocol": video_output.get("protocol"),
            "video_input_port_count": video_input.get("port_count"),
            "video_output_port_count": video_output.get("port_count"),
            "phy_types": _collect_phy_types(video_input, video_output),
        }
        summary["serial_video_bridge"] = {
            key: value for key, value in bridge_summary.items()
            if value not in (None, [], {})
        }

    mipi_phy = capability_blocks.get("mipi_phy")
    if isinstance(mipi_phy, dict) and mipi_phy.get("present", True):
        mipi_summary = {
            "phy_types": mipi_phy.get("phy_types") or [],
            "directions": mipi_phy.get("directions") or [],
            "transport": mipi_phy.get("transport"),
        }
        summary["mipi_phy"] = {
            key: value for key, value in mipi_summary.items()
            if value not in (None, [], {})
        }

    interfaces = {}
    for block_name, block in sorted(capability_blocks.items()):
        if not isinstance(block, dict):
            continue
        protocols = block.get("protocols")
        if not protocols:
            continue
        interfaces[block_name] = {
            "class": block.get("class"),
            "protocols": protocols,
        }
    if interfaces:
        summary["interfaces"] = interfaces

    return {key: value for key, value in summary.items() if value not in (None, [], {})}


def _range_from_operating(operating_conditions: dict, key: str) -> tuple[float | int | None, float | int | None]:
    if not isinstance(operating_conditions, dict):
        return None, None
    range_value = operating_conditions.get(f"{key}_range")
    if isinstance(range_value, list) and len(range_value) >= 2:
        return _safe_numeric(range_value[0]), _safe_numeric(range_value[1])
    return (
        _safe_numeric(operating_conditions.get(f"{key}_min")),
        _safe_numeric(operating_conditions.get(f"{key}_max")),
    )


def _build_comparable_specs(
    key_specs: dict,
    operating_conditions: dict,
    thermal_summary: dict,
    packages: list[str],
    pin_count: int,
    capability_summary: dict,
) -> dict:
    """Build normalized numeric fields for external filtering and comparison."""
    facts: dict[str, float | int] = {}

    if pin_count:
        facts["pin_count"] = pin_count
    facts["package_count"] = len(packages)

    vin_min, vin_max = _range_from_operating(operating_conditions, "vin")
    if vin_min is None:
        vin_min = _spec_number(key_specs.get("input_voltage"), "min", "V")
    if vin_max is None:
        vin_max = _spec_number(key_specs.get("input_voltage"), "max", "V")
    if vin_min is not None:
        facts["vin_operating_min_v"] = vin_min
    if vin_max is not None:
        facts["vin_operating_max_v"] = vin_max

    vin_abs_max = _spec_number(key_specs.get("input_voltage_abs_max"), "max", "V")
    if vin_abs_max is not None:
        facts["vin_abs_max_v"] = vin_abs_max

    iout_max = _safe_numeric(operating_conditions.get("iout_max"))
    if iout_max is None:
        iout_max = _spec_preferred_number(key_specs.get("output_current"), "A", ("max", "typ"))
    elif isinstance(key_specs.get("output_current"), dict):
        output_unit = key_specs["output_current"].get("unit")
        normalized_iout = _normalize_value(iout_max, output_unit, "A")
        if normalized_iout is not None:
            iout_max = normalized_iout
    if iout_max is not None and iout_max > 0:
        facts["iout_max_a"] = iout_max

    iq_typ = _spec_preferred_number(key_specs.get("quiescent_current"), "uA", ("typ", "max", "min"))
    if iq_typ is not None:
        facts["iq_typ_ua"] = iq_typ

    fsw_typ = _spec_preferred_number(key_specs.get("switching_frequency"), "Hz", ("typ", "max", "min"))
    if fsw_typ is not None:
        facts["switching_frequency_hz"] = fsw_typ

    vref_typ = _spec_preferred_number(key_specs.get("reference_voltage"), "V", ("typ", "max", "min"))
    if vref_typ is not None:
        facts["reference_voltage_v"] = vref_typ

    dropout_typ = _spec_preferred_number(key_specs.get("dropout_voltage"), "mV", ("typ", "max", "min"))
    if dropout_typ is not None:
        facts["dropout_voltage_mv"] = dropout_typ

    temp_min, temp_max = _range_from_operating(operating_conditions, "temp")
    if temp_min is not None:
        facts["temp_min_c"] = temp_min
    if temp_max is not None:
        facts["temp_max_c"] = temp_max
    tj_max = _safe_numeric(operating_conditions.get("tj_max"))
    if tj_max is not None:
        facts["tj_max_c"] = tj_max

    theta_ja = _spec_preferred_number(thermal_summary.get("theta_ja"), "C/W", ("typ", "max", "min"))
    if theta_ja is not None:
        facts["theta_ja_c_per_w"] = theta_ja

    serial_video = capability_summary.get("serial_video_bridge")
    if isinstance(serial_video, dict):
        for source_key, fact_key in (
            ("serial_link_count", "serial_video_link_count"),
            ("video_input_port_count", "video_input_port_count"),
            ("video_output_port_count", "video_output_port_count"),
        ):
            value = _safe_numeric(serial_video.get(source_key))
            if value is not None:
                facts[fact_key] = value

    return facts


# ─── Selection Profile Card ────────────────────────────────────────


def build_selection_card(data: dict, source_file: str = "") -> dict | None:
    """Build a selection profile card from public export JSON data.

    Handles both v1 (flat) and v2 (domains-based) input formats.
    Returns None if the device lacks a valid MPN.
    """
    fmt = detect_input_format(data)
    comp = get_component(data)

    mpn = comp.get("mpn")
    if not mpn:
        return None

    manufacturer = comp.get("manufacturer")
    category = comp.get("category", "Unknown")

    # --- Extract key specs ---
    parametric = get_parametric_data(data)
    key_specs = {}
    operating_conditions = {}

    if parametric:
        # Use parametric domain data if available (from Worker-9)
        raw_key_specs = parametric.get("key_specs", {})
        key_specs = (
            raw_key_specs
            if isinstance(raw_key_specs, dict)
            else _specs_to_map(raw_key_specs)
        )
        operating_conditions = parametric.get("operating_conditions", {})
    else:
        # Fall back to extracting from raw electrical data
        ext = get_extraction(data)

        if fmt == "flat":
            raw_elec = ext.get("electrical_characteristics", [])
            raw_abs = ext.get("absolute_maximum_ratings", [])
            key_specs = _specs_to_map(_extract_key_specs_from_raw(raw_elec, raw_abs))
            key_specs.update({k: v for k, v in _extract_abs_max_specs(raw_abs).items() if k not in key_specs})
            operating_conditions = _extract_operating_conditions(raw_elec, raw_abs)
        else:
            # v2 domains format: electrical domain has dict-keyed params
            elec_params = ext.get("electrical_parameters", {})
            abs_max = ext.get("absolute_maximum_ratings", {})
            key_specs = _specs_to_map(_extract_key_specs_from_params(elec_params))
            key_specs.update({k: v for k, v in _extract_abs_max_specs(abs_max).items() if k not in key_specs})
            operating_conditions = _extract_operating_conditions(elec_params, abs_max)

    output_current = key_specs.get("output_current") if isinstance(key_specs, dict) else None
    if isinstance(output_current, dict):
        iout_max = output_current.get("max")
        if iout_max is None:
            iout_max = output_current.get("typ")
        if iout_max is not None:
            operating_conditions.setdefault("iout_max", iout_max)
    operating_conditions = _with_operating_aliases(operating_conditions)

    # --- Pin count and packages ---
    pin_index = get_pin_index(data)
    design_ctx = get_design_context(data)
    packages, pin_count = _extract_packages_and_pin_count(pin_index, design_ctx)

    # --- Thermal summary ---
    ext = get_extraction(data)
    thermal_domain = get_thermal_data(data)
    if fmt == "flat":
        raw_elec = ext.get("electrical_characteristics", [])
        raw_abs = ext.get("absolute_maximum_ratings", [])
    else:
        raw_elec = []
        raw_abs = []
    thermal_summary = _build_thermal_summary(raw_elec, raw_abs, thermal_domain)

    # --- Register summary ---
    register_data = get_register_data(data)
    register_summary = _build_register_summary(register_data)
    feature_set: set[str] = set()
    if register_data:
        feature_set.add("register_interface")

    capability_blocks = get_capability_blocks(data)
    constraint_blocks = get_constraint_blocks(data)
    feature_set.update(_features_from_capabilities(capability_blocks, constraint_blocks))
    capability_summary = _build_capability_summary(capability_blocks, constraint_blocks)
    features = sorted(feature_set)

    comparable_specs = _build_comparable_specs(
        key_specs,
        operating_conditions,
        thermal_summary,
        packages,
        pin_count,
        capability_summary,
    )

    # --- Timing and power sequence presence ---
    timing_data = get_timing_data(data)
    has_timing_data = bool(timing_data) and bool(
        timing_data.get("timing_parameters") or
        timing_data.get("timing_summary")
    )

    power_seq_data = get_power_sequence_data(data)
    has_power_sequence = bool(power_seq_data) and bool(
        power_seq_data.get("power_stages") or
        power_seq_data.get("power_rails") or
        power_seq_data.get("power_sequence_summary")
    )

    source_name = source_file or data.get("pdf_name", "")
    card = {
        "_schema": SCHEMA_VERSION,
        "mpn": mpn,
        "manufacturer": manufacturer,
        "category": category,
        "description": comp.get("description"),
        "key_specs": key_specs,
        "operating_conditions": operating_conditions,
        "pin_count": pin_count,
        "packages": packages,
        "thermal": thermal_summary,
        "thermal_summary": thermal_summary,
        "register_summary": register_summary,
        "features": features,
        "capability_summary": capability_summary,
        "comparable_specs": comparable_specs,
        "has_timing_data": has_timing_data,
        "has_power_sequence": has_power_sequence,
        "source_contract": {
            "source": "data/sch_review_export",
            "source_file": source_name,
            "source_schema": data.get("_schema"),
            "source_type": data.get("_type") or ("domains" if fmt == "domains" else "flat"),
            "public_export_first": True,
        },
        "selection_boundary": FACTS_ONLY_BOUNDARY,
        "extraction_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "source_file": source_name,
    }

    return card


# ─── Comparative Index ──────────────────────────────────────────────


def build_selection_index(cards: list[dict]) -> dict:
    """Build the comparative selection index from all cards."""
    devices = []
    categories: dict[str, list[str]] = {}
    category_facets: set[str] = set()
    manufacturer_facets: set[str] = set()
    feature_facets: set[str] = set()
    package_facets: set[str] = set()

    for card in cards:
        mpn = card["mpn"]
        category = card.get("category", "Unknown")
        manufacturer = card.get("manufacturer")
        comparable = card.get("comparable_specs") or {}
        packages = card.get("packages") or []
        features = card.get("features") or []

        categories.setdefault(category, []).append(mpn)
        category_facets.add(category)
        if manufacturer:
            manufacturer_facets.add(manufacturer)
        feature_facets.update(feature for feature in features if isinstance(feature, str))
        package_facets.update(package for package in packages if isinstance(package, str))

        # Extract vin_range string
        vin_range = None
        oc = card.get("operating_conditions", {})
        vin_min = comparable.get("vin_operating_min_v")
        vin_max = comparable.get("vin_operating_max_v")
        if vin_min is None:
            vin_min = oc.get("vin_min")
        if vin_max is None:
            vin_max = oc.get("vin_max")
        if vin_min is not None or vin_max is not None:
            vin_range = _format_range(vin_min, vin_max, "V")
        else:
            # Try to find from key_specs
            key_specs = card.get("key_specs", {})
            if isinstance(key_specs, dict):
                spec = key_specs.get("input_voltage")
                if isinstance(spec, dict):
                    vin_range = _format_range(
                        spec.get("min"), spec.get("max"),
                        spec.get("unit", "V")
                    )
            else:
                for spec in key_specs:
                    if isinstance(spec, dict) and spec.get("name") == "input_voltage":
                        vin_range = _format_range(
                            spec.get("min"), spec.get("max"),
                            spec.get("unit", "V")
                        )
                        break

        # Extract iout_max numeric and string variants.
        iout_max = comparable.get("iout_max_a")
        iout_max_label = None
        iout_val = iout_max if iout_max is not None else oc.get("iout_max")
        if iout_val is not None:
            iout_max_label = _format_value_unit(iout_val, "A")
        else:
            key_specs = card.get("key_specs", {})
            if isinstance(key_specs, dict):
                spec = key_specs.get("output_current")
                if isinstance(spec, dict):
                    val = spec.get("max") or spec.get("typ")
                    if val is not None:
                        iout_max_label = _format_value_unit(val, spec.get("unit", "A"))
                        iout_max = _normalize_value(val, spec.get("unit"), "A")
            else:
                for spec in key_specs:
                    if isinstance(spec, dict) and spec.get("name") == "output_current":
                        val = spec.get("max") or spec.get("typ")
                        if val is not None:
                            iout_max_label = _format_value_unit(val, spec.get("unit", "A"))
                            iout_max = _normalize_value(val, spec.get("unit"), "A")
                        break

        key_spec_count = len(card.get("key_specs", {}))
        safe_name = _sanitize(mpn)

        devices.append({
            "mpn": mpn,
            "manufacturer": manufacturer,
            "category": category,
            "vin_min": vin_min,
            "vin_max": vin_max,
            "vin_range": vin_range,
            "iout_max": iout_max,
            "iout_max_label": iout_max_label,
            "iq_typ": comparable.get("iq_typ_ua"),
            "pin_count": comparable.get("pin_count"),
            "package_count": comparable.get("package_count", len(packages)),
            "packages": packages,
            "features": features,
            "comparable_specs": comparable,
            "key_spec_count": key_spec_count,
            "profile_file": f"{safe_name}.json",
            "source_file": card.get("source_file"),
        })

    # Sort by category then MPN
    devices.sort(key=lambda d: (d.get("category", ""), d.get("mpn", "")))
    for names in categories.values():
        names.sort()

    return {
        "_schema": INDEX_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "selection_boundary": FACTS_ONLY_BOUNDARY,
        "source_contract": {
            "source": "data/selection_profile/*.json",
            "profile_schema": SCHEMA_VERSION,
            "source_schema": "device-knowledge/2.0",
            "source_type": "normal_ic",
            "public_export_first": True,
        },
        "device_count": len(cards),
        "total_devices": len(cards),
        "categories": dict(sorted(categories.items())),
        "filter_facets": {
            "categories": sorted(category_facets),
            "manufacturers": sorted(manufacturer_facets),
            "features": sorted(feature_facets),
            "packages": sorted(package_facets),
        },
        "devices": devices,
    }


# ─── File Processing ────────────────────────────────────────────────


def process_file(path: Path) -> dict | None:
    """Process a single public export JSON file into a selection card."""
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"  ERROR reading {path.name}: {exc}")
        return None

    # Selection profiles are for normal IC comparison, not FPGA pinout bundles.
    if data.get("is_fpga") or data.get("_type") == "fpga":
        return None

    card = build_selection_card(data, source_file=path.name)
    return card


# ─── Main ───────────────────────────────────────────────────────────


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input",
        nargs="?",
        type=Path,
        help="Optional single JSON file or input directory.",
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        default=DEFAULT_EXPORT_DIR,
        help="Directory of sch-review/device-knowledge export JSON files.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for generated selection profile files.",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print only the final summary instead of one line per exported profile.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    single_file = None
    input_dir = args.export_dir
    output_dir = args.output_dir

    if args.input is not None:
        arg = args.input
        if arg.is_file():
            single_file = arg
        elif arg.is_dir():
            input_dir = arg
        else:
            print(f"Error: {arg} is not a file or directory", file=sys.stderr)
            sys.exit(1)

    # Backward-compatible fallback for older checkouts without sch_review_export.
    if single_file is None and not input_dir.exists():
        if DEFAULT_EXTRACTED_DIR.exists():
            input_dir = DEFAULT_EXTRACTED_DIR
        else:
            alt_dir = DEFAULT_EXTRACTED_DIR.parent / "extracted_v2"
            if alt_dir.exists():
                input_dir = alt_dir

    output_dir.mkdir(parents=True, exist_ok=True)

    cards: list[dict] = []
    errors = 0
    skipped = 0
    written_files: set[str] = set()

    if single_file:
        # Process single file
        input_files = [single_file]
    else:
        input_files = sorted(input_dir.glob("*.json"))

    if not input_files:
        print(f"No JSON files found in {input_dir}", file=sys.stderr)
        sys.exit(1)

    print(f"=== Selection Profile Export ===")
    print(f"Input: {single_file or input_dir}")
    print(f"Output: {output_dir}")
    print()

    for path in input_files:
        if path.name.startswith("_"):
            continue

        card = process_file(path)
        if card is None:
            skipped += 1
            continue

        mpn = card["mpn"]
        safe_name = _sanitize(mpn)
        out_path = output_dir / f"{safe_name}.json"

        try:
            with open(out_path, "w", encoding="utf-8") as fp:
                json.dump(card, fp, indent=2, ensure_ascii=False)
                fp.write("\n")
        except OSError as exc:
            print(f"  ERROR writing {out_path.name}: {exc}")
            errors += 1
            continue

        if not args.summary:
            n_specs = len(card.get("key_specs", []))
            n_pkgs = len(card.get("packages", []))
            n_features = len(card.get("features", []))
            print(
                f"  {mpn:25s} {card['category']:12s} "
                f"{n_specs} specs, {n_pkgs} pkgs, {n_features} tags -> {out_path.name}"
            )
        cards.append(card)
        written_files.add(out_path.name)

    # Build and write comparative index
    index = build_selection_index(cards)
    index_path = output_dir / "_index.json"
    try:
        with open(index_path, "w", encoding="utf-8") as fp:
            json.dump(index, fp, indent=2, ensure_ascii=False)
            fp.write("\n")
        written_files.add(index_path.name)
    except OSError as exc:
        print(f"  ERROR writing index: {exc}")
        errors += 1

    if single_file is None:
        for path in sorted(output_dir.glob("*.json")):
            if path.name not in written_files:
                path.unlink()

    # Summary
    print()
    print(f"{'=' * 60}")
    print(f"Exported: {len(cards)}, Skipped: {skipped}, Errors: {errors}")
    print(f"Selection profiles: {output_dir}")
    print(f"Index: {index_path} ({index['device_count']} devices)")


if __name__ == "__main__":
    main()
