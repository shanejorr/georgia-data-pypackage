"""Exercise the package with synthetic cases on a local calculator API."""

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import polars as pl

import georgiacivicdata as gcd
from georgiacivicdata import _api


def check():
    cases = json.loads(Path("tests/fixtures/benefits.json").read_bytes())
    catalog = gcd.benefits()
    for case in cases:
        program = case["benefit"]
        assert program in catalog.benefit_id.tolist()
        facts = case["facts"]
        typed = getattr(gcd, case["wrapper"])(**facts)
        generic = gcd.estimate_benefit(program, **facts)
        assert typed.equals(generic)
        single = gcd.assess_benefit(program, **facts)
        row = typed.iloc[0]
        assert row.status == single["status"]
        if case["amount"] is None:
            assert row.status == "unavailable_rules"
            assert pd.isna(row.estimated_benefit_usd)
        else:
            assert row.status == "estimated"
            assert row.estimated_benefit_usd == single["estimated_benefit_usd"] == case["amount"]
            assert row.source_ids == single["source_ids"]
        print(program, row.status)
    assert "children[].age_band" in gcd.benefit_inputs("ga_caps").field.tolist()
    assert gcd.benefit_coverage("snap", "2027-01-01").status.iloc[0] == "available"
    partial = gcd.assess_benefit(
        "wic_produce", state="GA", as_of="2027-01-01", issued_package="child"
    )
    assert partial["questions"][0]["field"] == "substitution"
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
    parser.add_argument("port", type=int)
    port = parser.parse_args().port
    origin = f"http://127.0.0.1:{port}/api/v1"
    # Temporarily substitute the origin for every module importing build_url.
    with patch.object(_api.build_url, "__defaults__", (None, origin)):
        check()
