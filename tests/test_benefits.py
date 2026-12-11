"""Contract checks use synthetic cases and the reviewed public schema only."""

import hashlib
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
COLUMNS_FILE = FIXTURES / "benefit-columns.json"
COLUMNS = json.loads(COLUMNS_FILE.read_bytes())
PROGRAMS = [item["benefit_id"] for item in CATALOG]
# The R package commits an identical benefit-columns.json and checks the same
# digest. Change the file and this constant in both packages together.
COLUMNS_MD5 = "23b784ff3f0c467d92a2cdfc7909c3fc"


def names(spec):
    return [name for name, _ in spec]


def check_frame(frame, spec):
    """The frame has exactly the spec's columns, in order, with its types."""
    assert list(frame.columns) == names(spec)
    if isinstance(frame, pd.DataFrame):
        for name, kind in spec:
            dtype = frame[name].dtype
            if kind in ("string", "json"):
                assert isinstance(dtype, pd.StringDtype), name
            elif kind == "boolean":
                assert str(dtype) == "boolean", name
            elif kind == "number":
                assert dtype == "float64", name
            elif kind == "date":
                assert pd.api.types.is_datetime64_dtype(dtype), name
            elif kind == "datetime":
                assert str(getattr(dtype, "tz", None)) == "UTC", name
            elif kind == "list<string>":
                assert dtype is pd.Series([], dtype=object).dtype, name
                assert all(isinstance(v, list) for v in frame[name]), name
                assert all(isinstance(s, str) for v in frame[name] for s in v), name
            else:
                raise AssertionError(kind)
        return
    pl = pytest.importorskip("polars")
    expected = {
        "string": pl.String,
        "json": pl.String,
        "boolean": pl.Boolean,
        "number": pl.Float64,
        "date": pl.Date,
        "list<string>": pl.List(pl.String),
    }
    for name, kind in spec:
        if kind == "datetime":
            assert frame.schema[name] == pl.Datetime(time_unit="us", time_zone="UTC"), name
        else:
            assert frame.schema[name] == expected[kind], name


def check_assessment(result, program, backend="pandas"):
    spec = COLUMNS["assessment"][program]
    assert list(result) == names(spec)
    for name, kind in spec:
        value = result[name]
        if kind == "string":
            assert value is None or isinstance(value, str), name
        elif kind == "boolean":
            assert value is None or isinstance(value, bool), name
        elif kind == "number":
            assert value is None or type(value) is float, name
        elif kind == "list<string>":
            assert isinstance(value, list), name
            assert all(isinstance(s, str) for s in value), name
        elif kind == "record":
            assert isinstance(value, dict) or (name == "trace" and value is None), name
        elif kind == "table":
            if backend == "polars":
                assert type(value).__module__.startswith("polars"), name
            check_frame(value, COLUMNS["questions"])
        else:
            raise AssertionError(kind)


def flatten(row, prefix=""):
    """The API's flattening of submitted facts: children_1_age_band, ..."""
    for key, value in row.items():
        name = prefix + key
        if isinstance(value, list):
            for index, item in enumerate(value, 1):
                yield from flatten({str(index): item}, name + "_")
        elif isinstance(value, dict):
            yield from flatten(value, name + "_")
        else:
            yield name, value


QUESTION = {
    "field": "substitution",
    "unit": "certified participant",
    "type": "choice",
    "choices": ["none", "full_juice"],
    "code": "substitution",
    "question": "Which food, if any, was exchanged?",
    "why": "An issued substitution changes the credit.",
    "answer_state": "missing",
}
OUTCOMES = {
    "estimated": {"reason_code": "estimated", "reason": None, "reason_params": {}},
    "ineligible": {
        "reason_code": "income_over_limit",
        "reason": "Income is over the program limit.",
        "reason_params": {"rule": "gross", "amount_usd": 4000, "limit_usd": 3000},
    },
    "needs_input": {
        "reason_code": "missing_fact",
        "reason": QUESTION["question"],
        "reason_params": {"field": "substitution", "question": "substitution"},
        "questions": [QUESTION],
    },
    "invalid_input": {
        "reason_code": "invalid_field",
        "reason": "Invalid field: state.",
        "reason_params": {"field": "state"},
    },
    "unavailable_rules": {
        "reason_code": "agency_review_required",
        "reason": "The administering agency must decide this case.",
        "reason_params": {"rule": "review"},
    },
}


def outcome(program, status, structured=False):
    """One result as the API reports it; flat rows carry JSON text."""
    spec = OUTCOMES[status]
    resolved = status in ("estimated", "ineligible")
    amount = (27 if status == "estimated" else 0) if resolved else None
    extras = names(COLUMNS["estimate"][program])[13:-1]
    result = {
        "status": status,
        "reason_code": spec["reason_code"],
        "reason": spec["reason"],
        "reason_params": spec["reason_params"],
        "questions": spec.get("questions", []),
        "ruleset_id": None if status == "invalid_input" else "reviewed",
        "amount_period": "weekly" if program == "ga_caps" else "monthly",
        "engine_revision": "staging-commit",
        "schedule_sha256": None if status == "invalid_input" else "digest",
        "withdrawn": None if status == "invalid_input" else False,
        "policy_references": ["https://example.org/policy"] if resolved else [],
        "source_ids": ["source#child"] if resolved else [],
        **dict.fromkeys(extras, 100 if resolved else None),
        "estimated_benefit_usd": amount,
    }
    if not structured:
        for key in ("reason_params", "questions", "policy_references", "source_ids"):
            result[key] = json.dumps(result[key])
    return result


def fake_estimates(program, statuses):
    """Mimic the API's flat rows: flattened facts padded to the widest row,
    a renamed submitted ruleset_id, then the results."""

    def reply(request):
        rows = json.loads(request.content)["rows"]
        echoes, columns = [], {}
        for index, row in enumerate(rows):
            status = statuses[index % len(statuses)]
            if status == "invalid_input":
                case = row.get("case_id")
                echo = {"case_id": case} if isinstance(case, str) else {}
            else:
                echo = dict(flatten(row))
            if "ruleset_id" in echo:
                echo["submitted_ruleset_id"] = echo.pop("ruleset_id")
            columns.update(dict.fromkeys(echo))
            echoes.append((echo, outcome(program, status)))
        return json_response(
            [{**{key: echo.get(key) for key in columns}, **result} for echo, result in echoes]
        )

    return reply


def varied_cases(case):
    """Cases with one to three household records and optional facts left out."""
    facts = case["facts"]
    rows = []
    for index in range(4):
        row = {"case_id": f"{index:03d}"}
        for key, value in facts.items():
            if isinstance(value, list):
                row[key] = (value or [0]) * (index + 1)
            elif index == 2 and key not in ("as_of", "state"):
                row[key] = None
            else:
                row[key] = value
        rows.append(row)
    return pd.DataFrame(rows)


def test_column_fixture_is_shared_and_complete():
    text = COLUMNS_FILE.read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.md5(text).hexdigest() == COLUMNS_MD5
    assert list(COLUMNS["estimate"]) == PROGRAMS == list(COLUMNS["assessment"])
    for program in PROGRAMS:
        assert names(COLUMNS["estimate"][program]) == list(_benefits._estimate_columns(program))
        assert names(COLUMNS["assessment"][program]) == list(_benefits._assessment_keys(program))
    assert names(COLUMNS["questions"]) == list(_benefits._QUESTION_COLUMNS)
    assert names(COLUMNS["releases"]) == list(_benefits._RELEASE_TYPES)


@pytest.mark.parametrize("backend", ["pandas", "polars"])
@pytest.mark.parametrize("case", CASES, ids=lambda c: c["benefit"])
def test_estimate_columns_are_fixed_for_any_input(api, case, backend):
    if backend == "polars":
        pytest.importorskip("polars")
    program = case["benefit"]
    spec = COLUMNS["estimate"][program]
    wrapper = getattr(gcd, case["wrapper"])
    route = api.post(url("benefits", program, "estimate"))
    outputs = []
    for statuses in (["estimated"], ["unavailable_rules"], ["invalid_input"]):
        route.mock(side_effect=fake_estimates(program, statuses))
        outputs.append(wrapper(**case["facts"], backend=backend))
        outputs.append(wrapper(**case["facts"], ruleset_id="pinned", backend=backend))
    route.mock(side_effect=fake_estimates(program, list(OUTCOMES)))
    cases = varied_cases(case)
    batch = gcd.estimate_benefit(program, data=cases, backend=backend)
    outputs.append(batch)
    outputs.append(wrapper(data=cases.iloc[[1]], backend=backend))
    empty = wrapper(data=cases.iloc[:0], backend=backend)
    assert len(empty) == 0
    outputs.append(empty)
    for output in outputs:
        check_frame(output, spec)
    assert batch["case_id"].to_list() == cases["case_id"].to_list()
    assert batch["status"].to_list() == ["estimated", "ineligible", "needs_input", "invalid_input"]
    assert batch["reason_code"].to_list() == [
        "estimated",
        "income_over_limit",
        "missing_fact",
        "invalid_field",
    ]
    amounts = batch["estimated_benefit_usd"].to_list()
    assert amounts[:2] == [27, 0]
    assert all(pd.isna(x) for x in amounts[2:])
    assert json.loads(batch["questions"].to_list()[2])[0]["field"] == "substitution"
    assert json.loads(batch["reason_params"].to_list()[1])["limit_usd"] == 3000
    assert batch["source_ids"].to_list()[0] == ["source#child"]
    assert route.call_count == 8


@pytest.mark.parametrize("program", PROGRAMS)
def test_assessment_keys_are_fixed_for_any_outcome(api, program):
    route = api.post(url("benefits", program, "assess"))
    for status in OUTCOMES:
        for trace in (False, True):
            body = outcome(program, status, structured=True)
            body["submitted_inputs"] = (
                {"case_id": "001"} if status == "invalid_input" else {"state": "GA"}
            )
            if status == "estimated":
                body["calculation"] = ["The credit was $27."]
            if status == "invalid_input":
                del body["policy_references"]
            if trace:
                body["trace"] = {"decision": status}
            route.mock(return_value=json_response(body))
            for backend in ("pandas", "polars"):
                if backend == "polars":
                    pytest.importorskip("polars")
                result = gcd.assess_benefit(program, state="GA", backend=backend)
                check_assessment(result, program, backend)
                assert (result["trace"] is not None) is trace
                assert len(result["questions"]) == (status == "needs_input")
    assert result["case_id"] is None


def test_assessment_parses_questions_and_reason(api):
    body = outcome("wic_produce", "needs_input", structured=True)
    body["submitted_inputs"] = {"case_id": "c1", "state": "GA"}
    route = api.post(url("benefits", "wic_produce", "assess")).mock(
        return_value=json_response(body)
    )
    result = gcd.assess_benefit("wic_produce", case_id="c1", state="GA", lang="es")
    assert json.loads(route.calls[0].request.content) == {
        "case_id": "c1",
        "state": "GA",
        "include_trace": False,
        "lang": "es",
    }
    assert result["case_id"] == "c1"
    assert result["reason_code"] == "missing_fact"
    assert result["reason_params"] == {"field": "substitution", "question": "substitution"}
    question = result["questions"].iloc[0]
    assert question["field"] == "substitution"
    assert question["choices"] == ["none", "full_juice"]
    assert result["estimated_benefit_usd"] is None
    assert result["calculation"] == []


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["benefit"])
def test_all_wrappers_send_exact_generic_body(api, case):
    program = case["benefit"]
    wrapper = getattr(gcd, case["wrapper"])
    props = _benefits._schemas()[program].get("properties", _benefits._COMMON)
    params = inspect.signature(wrapper).parameters
    assert set(params) == {"data", "lang", "backend", *props}
    assert params["lang"].default == "en"
    assert all(p.kind == inspect.Parameter.KEYWORD_ONLY for p in params.values())
    status = "estimated" if case["amount"] is not None else "unavailable_rules"
    result = outcome(program, status)
    result["estimated_benefit_usd"] = case["amount"]
    route = api.post(url("benefits", program, "estimate")).mock(
        return_value=json_response([{**case["facts"], **result}])
    )
    facts = case["facts"]
    with gcd.option_context(cache=True):
        typed = wrapper(**facts)
        generic = gcd.estimate_benefit(program, **facts)
        spanish = wrapper(**facts, lang="es")
    assert route.call_count == 3
    for call, lang in zip(route.calls, ["en", "en", "es"]):
        assert dict(call.request.url.params) == {"lang": lang}
        assert json.loads(call.request.content) == {"rows": [facts]}
    assert typed.equals(generic)
    assert typed.equals(spanish)
    assert typed.columns[-1] == "estimated_benefit_usd"
    assert typed.estimated_benefit_usd.dtype == "float64"
    assert typed.estimated_benefit_usd[0] == case["amount"]


def test_catalog_inputs_and_coverage(api):
    api.get(url("benefits")).mock(return_value=json_response(CATALOG))
    catalog = gcd.benefits()
    assert catalog.benefit_id.tolist() == PROGRAMS
    assert len(PROGRAMS) == 7
    assert catalog.has_input_schema.tolist() == [True] * 7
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
    with pytest.raises(gcd.GCDNotFoundError):
        gcd.benefit_inputs("ga_liheap_heating")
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


RELEASES = {
    "as_of": "2026-12-11",
    "releases": [
        {
            "benefit_id": "hcv_tenant_based",
            "ruleset_id": "ga-hcv-jan27",
            "valid_from": "2027-01-01",
            "valid_until": "2028-01-01",
            "valid_through": "2027-12-31",
            "released_at": "2026-12-10 20:14:05.346358+00:00",
            "withdrawn": False,
            "schedule_sha256": "digest-jan",
            "selected_today": False,
        },
        {
            "benefit_id": "hcv_tenant_based",
            "ruleset_id": "ga-hcv-dec26",
            "valid_from": "2026-12-10",
            "valid_until": "2027-01-01",
            "valid_through": "2026-12-31",
            "released_at": "2026-12-10 20:13:52.825284+00:00",
            "withdrawn": False,
            "schedule_sha256": "digest-dec",
            "selected_today": True,
        },
    ],
}


@pytest.mark.parametrize("backend", ["pandas", "polars"])
def test_releases_have_fixed_columns(api, backend):
    if backend == "polars":
        pytest.importorskip("polars")
    route = api.get(url("benefits", "releases")).mock(return_value=json_response(RELEASES))
    out = gcd.benefit_releases("hcv_tenant_based", backend=backend)
    check_frame(out, COLUMNS["releases"])
    assert out["ruleset_id"].to_list() == ["ga-hcv-jan27", "ga-hcv-dec26"]
    assert out["selected_today"].to_list() == [False, True]
    assert dict(route.calls[0].request.url.params) == {"benefit_id": "hcv_tenant_based"}
    route.mock(return_value=json_response({"as_of": "2026-12-11", "releases": []}))
    empty = gcd.benefit_releases(backend=backend)
    check_frame(empty, COLUMNS["releases"])
    assert len(empty) == 0
    assert not route.calls.last.request.url.query
    if backend == "pandas":
        assert out["valid_through"][1] == pd.Timestamp("2026-12-31")
        assert out["released_at"][0].year == 2026


def test_releases_reject_bad_ids_and_responses(api):
    with pytest.raises(ValueError, match="benefit_id"):
        gcd.benefit_releases("../snap")
    route = api.get(url("benefits", "releases")).mock(return_value=json_response([]))
    with pytest.raises(gcd.GCDError, match="Unexpected calculator response"):
        gcd.benefit_releases()
    assert route.call_count == 1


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
    assert details["questions"]["field"].tolist() == ["tanf_received"]
    check_assessment(details, "snap")
    assert json.loads(route.calls[0].request.content) == {
        "include_trace": True,
        "lang": "en",
        "as_of": "2027-01-01",
        "earned_income": "85.10",
        "ssi_received": 0,
        "elderly_or_disabled": False,
        "tanf_received": "declined",
        "countable_resources": None,
    }


def test_chunking_order_and_nested_columns(api):
    def reply(request):
        rows = json.loads(request.content)["rows"]
        values = []
        for row in rows:
            assert row["state"] == "GA"
            assert row["as_of"] == "2027-01-01"
            assert row["parents"] is None
            i = int(row["case_id"])
            assert len(row["children"]) == (2 if i == 1000 else 1)
            status = "invalid_input" if i == 9 else "estimated"
            result = outcome("ga_caps", status)
            result["estimated_benefit_usd"] = None if i == 9 else 0
            if i != 0:
                result["policy_references"] = "[]"
            echo = {"case_id": row["case_id"]}
            if i == 1000:
                echo["children_2_age_band"] = "school"
            values.append({**echo, **result})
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
    check_frame(out, COLUMNS["estimate"]["ga_caps"])
    assert "children_2_age_band" not in out.columns
    assert out.case_id.tolist() == ids
    assert out.source_ids[0] == ["source#child"]
    assert out.policy_references[0] == ["https://example.org/policy"]
    assert out.policy_references[1000] == []
    assert not out.withdrawn[0]
    assert out.estimated_benefit_usd[0] == 0
    assert pd.isna(out.estimated_benefit_usd[9])


def test_empty_data_returns_fixed_columns_without_a_request(api):
    out = gcd.estimate_wic(data=pd.DataFrame({"issued_package": []}), state="GA")
    check_frame(out, COLUMNS["estimate"]["wic_produce"])
    with pytest.raises(ValueError, match="Unexpected benefit inputs"):
        gcd.estimate_wic(data=pd.DataFrame({"name": []}))
    with pytest.raises(ValueError, match="at least one case"):
        gcd.estimate_benefit_csv("wic_produce", data=pd.DataFrame({"case_id": []}))
    assert not api.calls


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
    assert dict(request.url.params) == {"lang": "en", "spreadsheet_safe": "true"}
    assert json.loads(request.content) == {"rows": [facts]}

    route.mock(return_value=httpx.Response(200, text=csv, headers={"Content-Type": "text/csv"}))
    assert gcd.estimate_benefit_csv("wic_produce", lang="es", **facts) == csv
    assert dict(route.calls.last.request.url.params) == {"lang": "es"}
    with pytest.raises(gcd.GCDError, match="Unexpected calculator response"):
        gcd.estimate_benefit_csv("wic_produce", spreadsheet_safe=True, **facts)
    with pytest.raises(ValueError, match="at most 1,000"):
        gcd.estimate_benefit_csv("wic_produce", data=pd.DataFrame(index=range(1001)))
    assert route.call_count == 3


def test_polars_input_output(api):
    pl = pytest.importorskip("polars")
    result = outcome("hcv_tenant_based", "estimated")
    route = api.post(url("benefits", "hcv_tenant_based", "estimate")).mock(
        return_value=json_response([{"unit_zip": "00123", **result}])
    )
    out = gcd.estimate_hcv(data=pl.DataFrame({"unit_zip": ["00123"]}), backend="polars")
    check_frame(out, COLUMNS["estimate"]["hcv_tenant_based"])
    assert "unit_zip" not in out.columns
    assert out["source_ids"].to_list() == [["source#child"]]
    assert out["owner_payment_usd"].to_list() == [100.0]
    assert route.call_count == 1


def test_generic_forward_compatibility(api):
    catalog = [
        {"benefit_id": "future", "fact_schema": {"properties": {"new_key": {"type": "string"}}}}
    ]
    api.get(url("benefits")).mock(return_value=json_response(catalog))
    result = {"new_key": "confirmed", **outcome("hcv_tenant_based", "estimated")}
    api.post(url("benefits", "future", "estimate")).mock(return_value=json_response([result]))
    out = gcd.estimate_benefit("future", new_key="confirmed")
    assert out.status[0] == "estimated"
    # A program this version does not know gets the shared columns only.
    check_frame(out, COLUMNS["estimate"]["wic_produce"])


@pytest.mark.parametrize(
    "args",
    [
        {"data": [{"age": 5}]},
        {"data": pd.DataFrame({"name": ["private"]})},
        {"state": "GA", "data": pd.DataFrame({"state": ["GA"]})},
        {"state": "XX"},
        {"as_of": "2027-02-30"},
        {"issued_package": "private"},
        {"case_id": 1},
        {"data": pd.DataFrame([[1, 2]], columns=["state", "state"])},
        {"state": ["GA"]},
        {"lang": "fr"},
        {"lang": None},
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
    with pytest.raises(ValueError, match="lang"):
        gcd.assess_benefit("snap", lang="EN")
    with pytest.raises(ValueError, match="lang"):
        gcd.estimate_benefit_csv("snap", lang="de")
    with pytest.raises(TypeError):
        gcd.benefit_coverage("snap", "2027-01-01", unit_zip=12345)
    with pytest.raises(TypeError):
        gcd.benefit_coverage("snap", "2027-01-01", confirmed_dca_schedule="yes")
    assert not api.calls


@pytest.mark.parametrize(
    "reply",
    [
        json_response([]),
        json_response([outcome("snap", "estimated") | {"case_id": "different"}]),
        json_response([outcome("snap", "estimated") | {"source_ids": "broken"}]),
        json_response([outcome("snap", "estimated") | {"source_ids": {}}]),
        json_response([outcome("snap", "estimated") | {"reason_params": {"rule": "x"}}]),
        json_response([outcome("snap", "estimated") | {"estimated_benefit_usd": "27"}]),
        json_response([outcome("snap", "estimated") | {"withdrawn": "no"}]),
        json_response([outcome("snap", "estimated") | {"status": ["estimated"]}]),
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


@pytest.mark.parametrize(
    "body",
    [
        {"status": "estimated", "estimated_benefit_usd": "27"},
        {"status": "estimated", "withdrawn": "no"},
        {"status": "estimated", "questions": "[]"},
        {"status": "estimated", "trace": []},
        {"status": "estimated", "submitted_inputs": ["private"]},
        {"status": 1},
    ],
)
def test_unexpected_assessments_are_rejected(api, body):
    api.post(url("benefits", "wic_produce", "assess")).mock(return_value=json_response(body))
    with pytest.raises(gcd.GCDError, match="Unexpected calculator response"):
        gcd.assess_benefit("wic_produce", state="GA")
