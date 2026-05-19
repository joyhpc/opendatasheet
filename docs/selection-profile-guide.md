# Selection Profile Guide

> How to generate, validate, and consume `data/selection_profile/` outputs.

## Purpose

Selection profiles are facts-only comparison views derived from
`data/sch_review_export/`.

OpenDatasheet owns:
- source-backed device facts
- normalized numeric comparison fields
- filter tags and capability summaries
- source links back to the public export

External tools own:
- ranking
- recommendation wording
- price, stock, and lifecycle policy
- project-specific weights and tradeoffs

This keeps OpenDatasheet as a database and contract layer, while product
experiences can call the database and make their own decisions.

## Generate profiles

```bash
python3 scripts/export_selection_profile.py
python3 scripts/export_selection_profile.py --summary
python3 scripts/export_selection_profile.py --output-dir /tmp/selection_profile
python3 scripts/export_selection_profile.py --export-dir data/sch_review_export
```

The script writes:
- one profile JSON per normal IC
- `_index.json` for comparative browsing
- no FPGA profiles; FPGA package discovery remains in `_fpga_catalog.json`
- no ranking, score, recommendation, pricing, or inventory fields

## Validate the loop

```bash
python3 scripts/validate_selection_profiles.py
pytest test_selection_profile_contract.py
```

The validator checks:
- every profile joins back to a `device-knowledge/2.0` normal IC export
- `_index.json` membership matches the profile files
- `comparable_specs` values are numeric
- feature tags are sorted and unique
- policy/application fields such as score, rank, recommendation, price, and
  inventory are absent
- representative external-tool use cases keep working

## Consumer Fields

Use these first:
- `comparable_specs`: normalized numeric fields such as `vin_operating_max_v`,
  `iout_max_a`, `iq_typ_ua`, `theta_ja_c_per_w`, and capability counts
- `features`: deterministic filter tags such as `role:deserializer`,
  `video_output:mipi_csi-2`, `protocol:usb 2.0`, or `capability:usb_interface`
- `capability_summary`: compact structured capability facts
- `source_contract`: public export file and schema/type provenance
- `selection_boundary`: reminder that this is a facts-only data product

Legacy-friendly fields such as `key_specs`, `operating_conditions`, `packages`,
`pin_count`, `thermal`, and `_index.json` category lists remain available.

## Validated Use Cases

The validation script exercises these consumer-style queries:
- 12V-plus high-current buck shortlist
- 5V rail compact buck shortlist
- low-IQ LDO shortlist
- automotive deserializer to CSI-2 bridge
- four-link automotive video aggregator
- MCU with USB and CAN capability
- small logic buffer package shortlist
- thermally characterized high-current buck

These are not recommendations. They are contract tests proving that an external
selector can filter and compare facts without relying on app-specific policy.

## Bad Use Cases

Do not use selection profiles when you need:
- per-pin reasoning
- bank-aware FPGA checks
- detailed DRC hints
- full constraint provenance
- final component recommendation

For those, use the full `data/sch_review_export/` record or the relevant FPGA
catalog/export.

## Safe Workflow After Export Changes

```bash
python3 scripts/export_for_sch_review.py
python3 scripts/export_selection_profile.py --summary
python3 scripts/validate_selection_profiles.py
```

If selection profiles look wrong, debug the underlying public export first.
