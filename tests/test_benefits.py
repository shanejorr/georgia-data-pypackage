"""Contract checks use synthetic cases and the reviewed public schema only."""

import inspect
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pandas as pd
import pytest

import georgiacivicdata as gcd
from georgiacivicdata import _benefits
from helpers import FIXTURES, error_response, json_response, url

CASES = json.loads((FIXTURES / "benefits.json").read_bytes())
CATALOG = json.loads(Path(gcd.__file__).with_name("benefits.json").read_bytes())


def result(amount=27, status="estimated", **fields):
    return {
        "status": status,
        "amount_period": "monthly",
        "reason": None,
        "ruleset_id": "reviewed",
        "source_ids": '["source#child"]' if amount is not None else "[]",
        "estimated_benefit_usd": amount,
        **fields,
    }


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["benefit"])
def test_all_wrappers_send_exact_generic_body(api, case):
    program = case["benefit"]
    wrapper = getattr(gcd, case["wrapper"])
    props = _benefits._schemas()[program].get("properties", _benefits._COMMON)
    params = inspect.signature(wrapper).parameters
    assert set(params) == {"data", "backend", *props}
    assert all(p.kind == inspect.Parameter.KEYWORD_ONLY for p in params.values())
    route = api.post(url("benefits", program, "estimate")).mock(
        return_value=json_response(
            [
                result(
                    case["amount"],
                    "estimated" if case["amount"] is not None else "unavailable_rules",
                )
            ]
        )
    )
    facts = case["facts"]
    with gcd.option_context(cache=True):
        typed = wrapper(**facts)
        generic = gcd.estimate_benefit(program, **facts)
    assert route.call_count == 2
    for call in route.calls:
        assert not call.request.url.query
        assert json.loads(call.request.content) == {"rows": [facts]}
    assert typed.equals(generic)
    assert typed.columns[-1] == "estimated_benefit_usd"
    assert typed.estimated_benefit_usd.dtype == "float64"
    if case["amount"] is None:
        assert pd.isna(typed.estimated_benefit_usd[0])
    else:
        assert typed.estimated_benefit_usd[0] == case["amount"]


def test_catalog_inputs_and_coverage(api):
    api.get(url("benefits")).mock(return_value=json_response(CATALOG))
    assert gcd.benefits().has_input_schema.tolist() == [True] * 9
    fields = gcd.benefit_inputs("ga_caps").set_index("field")
    assert fields.loc["children[].age_band", "required"]
    assert "school" in fields.loc["children[].age_band", "choices"]
    assert (
        "child"
        in gcd.benefit_inputs("wic_produce").set_index("field").loc["issued_package", "choices"]
    )
    housing = gcd.benefit_inputs("hcv_tenant_based").set_index("field")
    assert "heat_pump" in housing.loc["utility_services", "choices"]
    assert "children[].authorized_weekly_rate" in fields.index
    assert "previous_component_payment" in gcd.benefit_inputs("ga_liheap_cooling").field.tolist()
    with pytest.raises(gcd.GCDNotFoundError):
        gcd.benefit_inputs("missing")
    route = api.get(url("benefits", "hcv_tenant_based", "coverage")).mock(
        return_value=json_response(
            {
                "status": "needs_input",
                "as_of": "2027-01-01",
                "valid_until": None,
                "engine_revision": "staging-commit",
                "schedule_sha256": None,
                "withdrawn": None,
            }
        )
    )
    lookup = gcd.benefit_coverage(
        "hcv_tenant_based", date(2027, 1, 1), unit_zip="30038", confirmed_dca_schedule=False
    )
    assert lookup.status[0] == "needs_input"
    assert lookup.as_of[0] == pd.Timestamp("2027-01-01")
    assert pd.isna(lookup.valid_until[0])
    assert lookup.engine_revision[0] == "staging-commit"
    assert str(lookup.withdrawn.dtype) == "boolean"
    assert dict(route.calls[0].request.url.params) == {
        "unit_zip": "30038",
        "as_of": "2027-01-01",
        "confirmed_dca_schedule": "false",
    }


def test_assessment_trace_nulls_and_scalar_facts(api):
    route = api.post(url("benefits", "snap", "assess")).mock(
        return_value=json_response(
            {
                "status": "needs_input",
                "questions": [{"field": "tanf_received"}],
                "estimated_benefit_usd": None,
                "trace": {"decision": "needs_input"},
            }
        )
    )
    details = gcd.assess_benefit(
        "snap",
        include_trace=True,
        as_of=date(2027, 1, 1),
        earned_income=Decimal("85.10"),
        ssi_received=0,
        elderly_or_disabled=False,
        tanf_received="declined",
        countable_resources=pd.NA,
    )
    assert details["trace"]["decision"] == "needs_input"
    assert details["estimated_benefit_usd"] is None
    assert json.loads(route.calls[0].request.content) == {
        "include_trace": True,
        "as_of": "2027-01-01",
        "earned_income": "85.10",
        "ssi_received": 0,
        "elderly_or_disabled": False,
        "tanf_received": "declined",
        "countable_resources": None,
    }


def test_chunking_row_errors_and_nested_columns(api):
    def reply(request):
        rows = json.loads(request.content)["rows"]
        values = []
        for row in rows:
            assert row["state"] == "GA"
            assert row["as_of"] == "2027-01-01"
            assert row["parents"] is None
            i = int(row["case_id"])
            assert len(row["children"]) == (2 if i == 1000 else 1)
            fields = {
                "case_id": row["case_id"],
                "engine_revision": "staging-commit",
                "schedule_sha256": "example-digest",
                "withdrawn": False,
                "policy_references": '["https://example.org/policy"]' if i == 0 else "[]",
            }
            if i == 1000:
                fields["children_2_age_band"] = "school"
            values.append(
                result(None if i == 9 else 0, "invalid_input" if i == 9 else "estimated", **fields)
            )
        return json_response(values)

    route = api.post(url("benefits", "ga_caps", "estimate")).mock(side_effect=reply)
    ids = [f"{i:05d}" for i in range(1001)]
    df = pd.DataFrame(
        {
            "case_id": ids,
            "as_of": pd.Timestamp("2027-01-01"),
            "parents": float("nan"),
            "children": [[{"age_band": "school"}]] * 1000
            + [[{"age_band": "infant"}, {"age_band": "school"}]],
        }
    )
    out = gcd.estimate_caps(data=df, state="GA")
    assert [len(json.loads(c.request.content)["rows"]) for c in route.calls] == [1000, 1]
    assert out.case_id.tolist() == ids
    assert out.columns[-1] == "estimated_benefit_usd"
    assert out.children_2_age_band[1000] == "school"
    assert out.source_ids[0] == ["source#child"]
    assert out.policy_references[0] == ["https://example.org/policy"]
    assert out.policy_references[1000] == []
    assert not out.withdrawn[0]
    assert out.estimated_benefit_usd[0] == 0
    assert pd.isna(out.estimated_benefit_usd[9])


def test_csv_export_negotiates_spreadsheet_safe_format(api):
    csv = "case_id,estimated_benefit_usd\r\n'-demo,27\r\n"
    route = api.post(url("benefits", "wic_produce", "estimate")).mock(
        return_value=httpx.Response(
            200,
            text=csv,
            headers={
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": 'attachment; filename="benefits-spreadsheet.csv"',
            },
        )
    )
    facts = {"case_id": "-demo", "ruleset_id": "reviewed"}
    assert gcd.estimate_benefit_csv("wic_produce", spreadsheet_safe=True, **facts) == csv
    request = route.calls.last.request
    assert request.headers["Accept"] == "text/csv"
    assert dict(request.url.params) == {"spreadsheet_safe": "true"}
    assert json.loads(request.content) == {"rows": [facts]}

    route.mock(return_value=httpx.Response(200, text=csv, headers={"Content-Type": "text/csv"}))
    assert gcd.estimate_benefit_csv("wic_produce", **facts) == csv
    assert not route.calls.last.request.url.query
    with pytest.raises(gcd.GCDError, match="Unexpected calculator response"):
        gcd.estimate_benefit_csv("wic_produce", spreadsheet_safe=True, **facts)
    with pytest.raises(ValueError, match="at most 1,000"):
        gcd.estimate_benefit_csv("wic_produce", data=pd.DataFrame(index=range(1001)))
    assert route.call_count == 3


def test_polars_input_output(api):
    pl = pytest.importorskip("polars")
    route = api.post(url("benefits", "hcv_tenant_based", "estimate")).mock(
        return_value=json_response(
            [result(100, unit_zip="00123", owner_payment_usd=80, utility_reimbursement_usd=20)]
        )
    )
    out = gcd.estimate_hcv(data=pl.DataFrame({"unit_zip": ["00123"]}), backend="polars")
    assert out["unit_zip"].to_list() == ["00123"]
    assert out["source_ids"].to_list() == [["source#child"]]
    assert out.schema["owner_payment_usd"] == pl.Float64
    assert route.call_count == 1


def test_generic_forward_compatibility(api):
    catalog = [
        {"benefit_id": "future", "fact_schema": {"properties": {"new_key": {"type": "string"}}}}
    ]
    api.get(url("benefits")).mock(return_value=json_response(catalog))
    api.post(url("benefits", "future", "estimate")).mock(return_value=json_response([result()]))
    assert gcd.estimate_benefit("future", new_key="confirmed").status[0] == "estimated"


@pytest.mark.parametrize(
    "args",
    [
        {"data": pd.DataFrame()},
        {"data": [{"age": 5}]},
        {"data": pd.DataFrame({"name": ["private"]})},
        {"state": "GA", "data": pd.DataFrame({"state": ["GA"]})},
        {"state": "XX"},
        {"as_of": "2027-02-30"},
        {"issued_package": "private"},
        {"case_id": 1},
        {"data": pd.DataFrame([[1, 2]], columns=["state", "state"])},
        {"state": ["GA"]},
    ],
)
def test_bad_arguments_do_not_leave_client(api, args):
    with pytest.raises((TypeError, ValueError)) as err:
        gcd.estimate_wic(**args)
    assert "private" not in str(err.value)
    assert not api.calls


def test_input_guards(api):
    with pytest.raises(ValueError, match="nested"):
        gcd.estimate_caps(children=[{"age_band": "infant", "name": "private"}])
    with pytest.raises(ValueError, match="benefit_id"):
        gcd.assess_benefit("../snap")
    with pytest.raises(TypeError):
        gcd.assess_benefit("snap", include_trace=1)
    with pytest.raises(TypeError):
        gcd.benefit_coverage("snap", "2027-01-01", unit_zip=12345)
    with pytest.raises(TypeError):
        gcd.benefit_coverage("snap", "2027-01-01", confirmed_dca_schedule="yes")
    assert not api.calls


@pytest.mark.parametrize(
    "reply",
    [
        json_response([]),
        json_response([result(case_id="different")]),
        json_response([result(source_ids="broken")]),
        json_response([result(source_ids={})]),
        httpx.Response(200, text="private"),
        error_response(422, "BAD", "private"),
        httpx.Response(307, headers={"Location": "https://example.org"}),
    ],
)
def test_unexpected_responses_and_errors_are_private(api, reply):
    api.post(url("benefits", "snap", "estimate")).mock(return_value=reply)
    with pytest.raises(gcd.GCDError) as err:
        gcd.estimate_snap(case_id="private")
    assert "private" not in str(err.value)
    assert "private" not in str(err.value.details)
    assert len(api.calls) == 1
