import json
from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from export_selection_profile import build_selection_card, build_selection_index
from validate_selection_profiles import validate_directory


def test_selection_profile_card_exposes_facts_only_contract_and_capability_tags():
    device = {
        "_schema": "device-knowledge/2.0",
        "_type": "normal_ic",
        "mpn": "BRIDGE123",
        "manufacturer": "TestSemi",
        "category": "Automotive Video SerDes",
        "description": "Test deserializer",
        "domains": {
            "pin": {"packages": {"QFN-48": {"pin_count": 48, "pins": {}}}},
            "electrical": {
                "absolute_maximum_ratings": {
                    "VIN": {"parameter": "Input voltage", "max": 5.5, "unit": "V"}
                },
                "electrical_parameters": {
                    "VIN": {"parameter": "Input voltage range", "min": 1.8, "max": 3.3, "unit": "V"}
                },
            },
        },
        "capability_blocks": {
            "serial_video_bridge": {
                "class": "serial_video_bridge",
                "present": True,
                "device_role": "deserializer",
                "system_path": "camera_module_to_domain_controller",
                "link_families": ["GMSL2"],
                "serial_links": {"port_count": 2},
                "video_output": {
                    "protocol": "MIPI CSI-2",
                    "port_count": 2,
                    "phy_types": ["D-PHY", "C-PHY"],
                },
            }
        },
        "constraint_blocks": {
            "serial_video_bridge": {"review_required": True}
        },
    }

    card = build_selection_card(device, source_file="BRIDGE123.json")

    assert card["source_contract"]["public_export_first"] is True
    assert card["selection_boundary"]["scope"] == "facts_only_selection_view"
    assert "function:automotive_video_serdes" in card["features"]
    assert "role:deserializer" in card["features"]
    assert "video_output:mipi_csi-2" in card["features"]
    assert card["comparable_specs"]["vin_operating_max_v"] == 3.3
    assert card["comparable_specs"]["serial_video_link_count"] == 2
    assert "score" not in card
    assert "recommendation" not in card


def test_selection_index_keeps_legacy_facets_and_numeric_comparables():
    card = build_selection_card(
        {
            "_schema": "device-knowledge/2.0",
            "_type": "normal_ic",
            "mpn": "BUCK123",
            "manufacturer": "TestSemi",
            "category": "Buck",
            "domains": {
                "pin": {"packages": {"QFN-20": {"pin_count": 20, "pins": {}}}},
                "electrical": {
                    "absolute_maximum_ratings": {
                        "VIN": {"parameter": "Input voltage", "max": 18, "unit": "V"}
                    },
                    "electrical_parameters": {
                        "VIN": {"parameter": "Input voltage range", "min": 4.5, "max": 16, "unit": "V"},
                        "IOUT": {"parameter": "Output current", "max": 6, "unit": "A"},
                    },
                },
            },
        },
        source_file="BUCK123.json",
    )

    index = build_selection_index([card])
    device = index["devices"][0]

    assert index["categories"] == {"Buck": ["BUCK123"]}
    assert index["filter_facets"]["manufacturers"] == ["TestSemi"]
    assert device["vin_max"] == 16
    assert device["iout_max"] == 6
    assert device["comparable_specs"]["iout_max_a"] == 6
    assert index["selection_boundary"]["scope"] == "facts_only_selection_view"


def test_checked_in_selection_profiles_close_external_tool_use_cases():
    summary = validate_directory(
        REPO_ROOT / "data" / "selection_profile",
        REPO_ROOT / "data" / "sch_review_export",
    )

    assert summary["profiles"] == summary["index_devices"]
    assert summary["use_cases"] == 8


def test_all_selection_profiles_join_to_normal_ic_public_exports():
    profile_dir = REPO_ROOT / "data" / "selection_profile"
    export_dir = REPO_ROOT / "data" / "sch_review_export"

    for path in profile_dir.glob("*.json"):
        if path.name.startswith("_"):
            continue
        profile = json.loads(path.read_text(encoding="utf-8"))
        source = profile["source_contract"]["source_file"]
        exported = json.loads((export_dir / source).read_text(encoding="utf-8"))
        assert exported["_schema"] == "device-knowledge/2.0"
        assert exported["_type"] == "normal_ic"
        assert exported["mpn"] == profile["mpn"]
