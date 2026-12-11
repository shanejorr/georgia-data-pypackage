"""Exercise the package with synthetic cases on localhost or staging."""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import polars as pl

import georgiacivicdata as gcd
from georgiacivicdata import _api, _benefits


def check():
    cases = json.loads(Path("tests/fixtures/benefits.json").read_bytes())
    spec = json.loads(Path("tests/fixtures/benefit-columns.json").read_bytes())
    catalog = gcd.benefits()
    programs = catalog.benefit_id.tolist()
    assert programs == list(spec["estimate"]), "Update benefit-columns.json in both packages."
    for case in cases:
        program = case["benefit"]
        assert program in programs
        columns = [name for name, _ in spec["estimate"][program]]
        keys = [name for name, _ in spec["assessment"][program]]
        facts = case["facts"]
        typed = getattr(gcd, case["wrapper"])(**facts)
        generic = gcd.estimate_benefit(program, **facts)
        assert typed.equals(generic)
        assert list(typed.columns) == columns
        # The API's own result columns, after the echoed facts, match the fixture.
        (raw,) = _benefits._post_json(program, "estimate", {"rows": [facts]}, lang="en")
        assert list(raw)[list(raw).index("status") :] == columns[1:], program
        single = gcd.assess_benefit(program, **facts)
        assert list(single) == keys
        row = typed.iloc[0]
        assert row.status == single["status"] == "estimated"
        assert row.reason_code == single["reason_code"] == "estimated"
        assert row.estimated_benefit_usd == single["estimated_benefit_usd"] == case["amount"]
        assert row.source_ids == single["source_ids"]
        print(program, row.status, row.estimated_benefit_usd)
    voucher = {
        "as_of": "2027-01-01",
        "state": "GA",
        "administering_pha": "GA-AH",
        "standard_type": "ordinary_current",
        "confirmed_ah_terms": True,
        "documented_payment_standard": 1700,
        "documented_ttp": 360,
        "contract_rent": 1400,
        "unit_bedrooms": 2,
        "utility_building_type": "multifamily",
        "confirmed_utility_schedule": True,
        "utility_services": ["heat_electric", "other_electric"],
    }
    housing = gcd.estimate_hcv(**voucher).iloc[0]
    assert housing.payment_standard_usd == 1700
    assert housing.utility_allowance_usd == 85
    assert housing.estimated_benefit_usd == 1125
    voucher["utility_services"] = ["heat_electric"]
    assert gcd.estimate_hcv(**voucher, backend="polars")["utility_allowance_usd"][0] == 25
    ssi = next(case["facts"] for case in cases if case["benefit"] == "ssi_federal").copy()
    dates = pd.DataFrame({"as_of": [ssi.pop("as_of"), "2027-01-01"]})
    for backend in ("pandas", "polars"):
        rollover = gcd.estimate_ssi(data=dates, backend=backend, **ssi)
        assert list(rollover["estimated_benefit_usd"]) == [994, 1029]
    assert "children[].age_band" in gcd.benefit_inputs("ga_caps").field.tolist()
    assert gcd.benefit_coverage("snap", "2027-01-01").status.iloc[0] == "available"
    releases = gcd.benefit_releases()
    assert list(releases.columns) == [name for name, _ in spec["releases"]]
    assert set(releases.benefit_id) == set(programs)
    assert releases.groupby("benefit_id").selected_today.sum().max() == 1
    hcv = gcd.benefit_releases("hcv_tenant_based", backend="polars")
    assert hcv["benefit_id"].to_list() == ["hcv_tenant_based"] * len(hcv)
    print(f"{len(releases)} releases, {len(hcv)} for vouchers.")
    partial = gcd.assess_benefit(
        "wic_produce", state="GA", as_of="2027-01-01", issued_package="child"
    )
    spanish = gcd.assess_benefit(
        "wic_produce", state="GA", as_of="2027-01-01", issued_package="child", lang="es"
    )
    assert partial["questions"]["field"].tolist() == ["substitution"]
    assert partial["reason_code"] == spanish["reason_code"] == "missing_fact"
    assert partial["reason"] != spanish["reason"]
    assert list(spanish["questions"].columns) == [name for name, _ in spec["questions"]]
    # Household size, missing facts, errors and unavailable rules keep the columns.
    caps = next(case["facts"] for case in cases if case["benefit"] == "ga_caps")
    child = caps["children"][1]
    bad = {**child, "age_band": "not_a_band"}
    varied = pd.DataFrame(
        {
            "as_of": [caps["as_of"]] * 2 + ["2028-06-01"] + [caps["as_of"]] * 2,
            "children": [[child], [child, child, child], [child], [child], [bad]],
            "state": ["GA", "GA", "GA", "FL", "GA"],
        }
    )
    others = {k: v for k, v in caps.items() if k not in ("as_of", "children", "state")}
    for lang in ("en", "es"):
        mixed = gcd.estimate_caps(data=varied, lang=lang, **others)
        assert list(mixed.columns) == [name for name, _ in spec["estimate"]["ga_caps"]]
        assert mixed["reason_code"].tolist() == [
            "estimated",
            "estimated",
            "no_release_for_date",
            "state_not_covered",
            "invalid_field",
        ]
    ids = [f"{i:05d}" for i in range(1, 1002)]
    for backend, frame in [("pandas", pd.DataFrame), ("polars", pl.DataFrame)]:
        mixed = gcd.estimate_wic(
            data=frame({"issued_package": ["child", None, "invalid"]}),
            state="GA",
            as_of="2027-01-01",
            substitution="none",
            backend=backend,
        )
        assert list(mixed["status"]) == ["estimated", "needs_input", "invalid_input"]
        assert list(mixed["reason_code"]) == ["estimated", "missing_fact", "invalid_field"]
        assert all(pd.isna(x) for x in list(mixed["estimated_benefit_usd"])[1:])
        many = gcd.estimate_wic(
            data=frame({"case_id": ids}),
            state="GA",
            as_of="2027-01-01",
            issued_package="child",
            ruleset_id=partial["ruleset_id"],
            substitution="none",
            backend=backend,
        )
        assert list(many["case_id"]) == ids
        assert all(many["estimated_benefit_usd"] == 27)
        print(backend, "verified 1,001 ordered rows and a pinned follow-up.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, nargs="?", help="Local API port")
    parser.add_argument("--staging", action="store_true", help="Run against Railway staging")
    args = parser.parse_args()
    if args.staging and args.port is None:
        origin = "https://georgia-civic-data-staging.up.railway.app/api/v1"
    elif not args.staging and args.port and 1 <= args.port <= 65535:
        origin = f"http://127.0.0.1:{args.port}/api/v1"
    else:
        parser.error("Supply either a local port or --staging.")
    subprocess.run(
        [
            sys.executable,
            "tools/generate_benefits.py",
            "--check",
            "--catalog",
            origin + "/benefits",
        ],
        check=True,
    )
    # Temporarily substitute the origin for every module importing build_url.
    with patch.object(_api.build_url, "__defaults__", (None, origin)):
        check()
