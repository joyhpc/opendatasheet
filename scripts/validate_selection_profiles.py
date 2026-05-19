#!/usr/bin/env python3
"""Validate selection profiles as a facts-only downstream data product."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE_DIR = REPO_ROOT / "data" / "selection_profile"
DEFAULT_EXPORT_DIR = REPO_ROOT / "data" / "sch_review_export"

PROFILE_SCHEMA = "selection-profile/1.0"
INDEX_SCHEMA = "selection-index/1.0"
POLICY_KEYS = {
    "rank",
    "ranking",
    "score",
    "recommendation",
    "recommended",
    "price",
    "pricing",
    "inventory",
    "stock",
}


class ValidationError(Exception):
    pass


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fp:
        return json.load(fp)


def load_profiles(profile_dir: Path) -> tuple[dict[str, dict], dict]:
    if not profile_dir.exists():
        raise ValidationError(f"profile directory does not exist: {profile_dir}")

    profiles: dict[str, dict] = {}
    index_path = profile_dir / "_index.json"
    if not index_path.exists():
        raise ValidationError(f"missing selection index: {index_path}")
    index = _load_json(index_path)

    for path in sorted(profile_dir.glob("*.json")):
        if path.name.startswith("_"):
            continue
        data = _load_json(path)
        mpn = data.get("mpn")
        if not isinstance(mpn, str) or not mpn:
            raise ValidationError(f"{path.name}: missing mpn")
        profiles[mpn] = data

    return profiles, index


def _walk_keys(value, path: str = ""):
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            yield child_path, str(key)
            yield from _walk_keys(child, child_path)
    elif isinstance(value, list):
        for idx, child in enumerate(value):
            yield from _walk_keys(child, f"{path}[{idx}]")


def _assert_no_policy_keys(name: str, payload: dict) -> None:
    for key_path, key in _walk_keys(payload):
        if key.lower() in POLICY_KEYS:
            raise ValidationError(f"{name}: policy key '{key}' appears at {key_path}")


def _validate_profile_shape(mpn: str, profile: dict, export_dir: Path) -> None:
    if profile.get("_schema") != PROFILE_SCHEMA:
        raise ValidationError(f"{mpn}: expected _schema {PROFILE_SCHEMA}")

    for field in ("category", "key_specs", "operating_conditions", "packages", "features", "source_contract"):
        if field not in profile:
            raise ValidationError(f"{mpn}: missing required field {field}")

    if not isinstance(profile.get("packages"), list):
        raise ValidationError(f"{mpn}: packages must be a list")
    if not isinstance(profile.get("features"), list):
        raise ValidationError(f"{mpn}: features must be a list")
    if profile["features"] != sorted(set(profile["features"])):
        raise ValidationError(f"{mpn}: features must be sorted and unique")

    comparable = profile.get("comparable_specs")
    if not isinstance(comparable, dict):
        raise ValidationError(f"{mpn}: comparable_specs must be an object")
    for key, value in comparable.items():
        if not isinstance(value, (int, float)):
            raise ValidationError(f"{mpn}: comparable_specs.{key} must be numeric")

    contract = profile.get("source_contract") or {}
    if contract.get("source_type") != "normal_ic":
        raise ValidationError(f"{mpn}: selection profiles must only cover normal_ic exports")
    if contract.get("public_export_first") is not True:
        raise ValidationError(f"{mpn}: source_contract.public_export_first must be true")

    source_file = contract.get("source_file") or profile.get("source_file")
    if not source_file:
        raise ValidationError(f"{mpn}: missing source file")
    source_path = export_dir / source_file
    if not source_path.exists():
        raise ValidationError(f"{mpn}: source export does not exist: {source_file}")
    source = _load_json(source_path)
    if source.get("_type") != "normal_ic":
        raise ValidationError(f"{mpn}: source export is not normal_ic: {source_file}")
    if source.get("mpn") != mpn:
        raise ValidationError(f"{mpn}: source export MPN mismatch in {source_file}")

    _assert_no_policy_keys(mpn, profile)


def _validate_index_shape(profiles: dict[str, dict], index: dict) -> None:
    if index.get("_schema") != INDEX_SCHEMA:
        raise ValidationError(f"index: expected _schema {INDEX_SCHEMA}")
    if index.get("device_count") != len(profiles):
        raise ValidationError("index: device_count does not match profile count")
    if index.get("total_devices") != len(profiles):
        raise ValidationError("index: total_devices does not match profile count")

    indexed_mpns = {entry.get("mpn") for entry in index.get("devices", [])}
    if indexed_mpns != set(profiles):
        missing = sorted(set(profiles) - indexed_mpns)
        extra = sorted(indexed_mpns - set(profiles))
        raise ValidationError(f"index: device membership mismatch, missing={missing}, extra={extra}")

    boundary = index.get("selection_boundary") or {}
    if boundary.get("scope") != "facts_only_selection_view":
        raise ValidationError("index: missing facts-only selection boundary")

    _assert_no_policy_keys("index", index)


def _matches(
    profiles: dict[str, dict],
    predicate: Callable[[dict], bool],
) -> set[str]:
    return {mpn for mpn, profile in profiles.items() if predicate(profile)}


def _facts(profile: dict) -> dict:
    return profile.get("comparable_specs") or {}


def _features(profile: dict) -> set[str]:
    return set(profile.get("features") or [])


def _run_use_case(name: str, matches: set[str], expected: set[str], minimum: int, errors: list[str]) -> None:
    if len(matches) < minimum:
        errors.append(f"{name}: expected at least {minimum} match(es), got {len(matches)}")
    missing = sorted(expected - matches)
    if missing:
        errors.append(f"{name}: expected device(s) missing: {', '.join(missing)}")


def validate_use_cases(profiles: dict[str, dict]) -> list[str]:
    """Exercise representative external-tool queries against checked-in facts."""
    errors: list[str] = []

    _run_use_case(
        "12V-plus high-current buck shortlist",
        _matches(
            profiles,
            lambda p: p.get("category") == "Buck"
            and (_facts(p).get("vin_operating_max_v") or 0) >= 12
            and (_facts(p).get("iout_max_a") or 0) >= 5,
        ),
        {"TPS56C215"},
        1,
        errors,
    )

    _run_use_case(
        "5V rail compact buck shortlist",
        _matches(
            profiles,
            lambda p: p.get("category") == "Buck"
            and (_facts(p).get("vin_operating_max_v") or 999) <= 5.5
            and (_facts(p).get("iout_max_a") or 0) >= 1,
        ),
        {"A4003C"},
        1,
        errors,
    )

    _run_use_case(
        "low-IQ LDO shortlist",
        _matches(
            profiles,
            lambda p: p.get("category") == "LDO"
            and (_facts(p).get("iq_typ_ua") is not None)
            and _facts(p)["iq_typ_ua"] <= 3,
        ),
        {"TPS7A24"},
        1,
        errors,
    )

    _run_use_case(
        "automotive deserializer to CSI-2 bridge",
        _matches(
            profiles,
            lambda p: {
                "function:automotive_video_serdes",
                "role:deserializer",
                "video_output:mipi_csi-2",
                "phy:d-phy",
            }.issubset(_features(p)),
        ),
        {"CXD4984ER-W", "MAX96718A"},
        2,
        errors,
    )

    _run_use_case(
        "four-link automotive video aggregator",
        _matches(
            profiles,
            lambda p: "role:aggregator" in _features(p)
            and (_facts(p).get("serial_video_link_count") or 0) >= 4,
        ),
        {"MAX96712", "DS90UB9702-Q1"},
        2,
        errors,
    )

    _run_use_case(
        "MCU with USB and CAN capability",
        _matches(
            profiles,
            lambda p: {"protocol:usb 2.0", "protocol:can"}.issubset(_features(p))
            and (_facts(p).get("pin_count") or 0) >= 100,
        ),
        {"STM32F103xC"},
        1,
        errors,
    )

    _run_use_case(
        "small logic buffer package shortlist",
        _matches(
            profiles,
            lambda p: p.get("category") == "Logic"
            and (_facts(p).get("pin_count") or 999) <= 6
            and (_facts(p).get("package_count") or 0) >= 1,
        ),
        {"74LVC2G34"},
        1,
        errors,
    )

    _run_use_case(
        "thermally characterized high-current buck",
        _matches(
            profiles,
            lambda p: p.get("category") == "Buck"
            and (_facts(p).get("iout_max_a") or 0) >= 10
            and (_facts(p).get("theta_ja_c_per_w") or 999) <= 30,
        ),
        {"TPS56C215"},
        1,
        errors,
    )

    return errors


def validate_directory(profile_dir: Path, export_dir: Path) -> dict:
    profiles, index = load_profiles(profile_dir)
    for mpn, profile in profiles.items():
        _validate_profile_shape(mpn, profile, export_dir)
    _validate_index_shape(profiles, index)

    use_case_errors = validate_use_cases(profiles)
    if use_case_errors:
        raise ValidationError("\n".join(use_case_errors))

    return {
        "profiles": len(profiles),
        "index_devices": index["device_count"],
        "use_cases": 8,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-dir", type=Path, default=DEFAULT_PROFILE_DIR)
    parser.add_argument("--export-dir", type=Path, default=DEFAULT_EXPORT_DIR)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        summary = validate_directory(args.profile_dir, args.export_dir)
    except ValidationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        "Selection profile validation passed: "
        f"{summary['profiles']} profiles, {summary['use_cases']} use cases"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
