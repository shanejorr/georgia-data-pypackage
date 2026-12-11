"""Discovery, private assessments and ordered batches for Georgia benefit programs."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, overload

import pandas as pd

from ._api import Response, build_url, get_json, perform
from ._errors import GCDError, GCDNotFoundError
from ._frames import Frame, import_polars, records_to_table, to_frame
from ._options import resolve_backend
from ._schema import apply_schema_types

if TYPE_CHECKING:
    import polars as pl

_BATCH = 1000
_LANGS = ("en", "es")
_PROVENANCE = {"engine_revision": "string", "schedule_sha256": "string", "withdrawn": "boolean"}
_REFERENCES = ("policy_references", "source_ids")
_COMMON = ("as_of", "state", "case_id", "ruleset_id")
# Each benefit's output columns are fixed: the same names, order and types for
# any input. tests/fixtures/benefit-columns.json lists them, and the R package
# commits an identical copy. Submitted facts are not echoed, because the API
# flattens nested facts into a varying number of columns (children_1_...).
_HEAD = ("case_id", "status", "reason_code", "reason", "reason_params", "questions")
_MIDDLE = (
    "ruleset_id",
    "amount_period",
    "engine_revision",
    "schedule_sha256",
    "withdrawn",
    *_REFERENCES,
)
# Result columns a program reports before estimated_benefit_usd.
_RESULT_COLUMNS = {
    "hcv_tenant_based": (
        "payment_standard_usd",
        "utility_allowance_usd",
        "owner_payment_usd",
        "utility_reimbursement_usd",
    ),
}
_QUESTION_COLUMNS = (
    "field",
    "unit",
    "type",
    "choices",
    "code",
    "question",
    "why",
    "answer_state",
)
_RELEASE_TYPES = {
    "benefit_id": "string",
    "ruleset_id": "string",
    "valid_from": "date",
    "valid_until": "date",
    "valid_through": "date",
    "released_at": "datetime",
    "withdrawn": "boolean",
    "schedule_sha256": "string",
    "selected_today": "boolean",
}


def _amounts(program: str) -> tuple[str, ...]:
    return (*_RESULT_COLUMNS.get(program, ()), "estimated_benefit_usd")


def _estimate_columns(program: str) -> tuple[str, ...]:
    """The fixed columns of a program's estimates, in order."""
    return (*_HEAD, *_MIDDLE, *_amounts(program))


def _assessment_keys(program: str) -> tuple[str, ...]:
    """The fixed keys of a program's assessment, in order."""
    return (*_estimate_columns(program), "calculation", "submitted_inputs", "trace")


def _estimate_types(program: str) -> dict[str, str]:
    types = dict.fromkeys(_estimate_columns(program), "string")
    types.update(_PROVENANCE)
    types.update(dict.fromkeys(_amounts(program), "number"))
    for key in _REFERENCES:
        del types[key]
    return types


def _lang(lang: Any) -> str:
    if lang not in _LANGS:
        raise ValueError('Use lang="en" or lang="es".')
    return str(lang)


def _id(benefit: str) -> str:
    if not isinstance(benefit, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", benefit):
        raise ValueError("Use a benefit_id from benefits().")
    return benefit


def _backend(backend: str | None) -> str:
    choice = resolve_backend(backend)
    if choice == "polars":
        import_polars()
    return choice


def _invalid_response() -> GCDError:
    return GCDError("Unexpected calculator response.", code="INVALID_RESPONSE")


def _post(
    program: str,
    operation: str,
    body: dict[str, Any],
    *,
    spreadsheet_safe: bool | None = None,
    lang: str | None = None,
) -> Response:
    # /estimate takes lang in its query string; /assess takes it in the body.
    query = {"lang": [lang]} if lang else {}
    if spreadsheet_safe:
        query["spreadsheet_safe"] = ["true"]
    url = build_url(["benefits", program, operation], query or None)
    accept = "text/csv" if spreadsheet_safe is not None else None
    # Suppress arbitrary API error bodies, which could contain submitted values.
    response = perform("POST", url, json_body=body, accept=accept, service="benefits", cache=False)
    if response.status != 200:
        raise _invalid_response()
    return response


def _post_json(
    program: str, operation: str, body: dict[str, Any], *, lang: str | None = None
) -> Any:
    response = _post(program, operation, body, lang=lang)
    try:
        return response.json()
    except ValueError:
        raise _invalid_response() from None


def _catalog() -> list[dict[str, Any]]:
    items = get_json("benefits")
    if not isinstance(items, list) or not all(
        isinstance(i, dict) and "benefit_id" in i and "fact_schema" in i for i in items
    ):
        raise _invalid_response()
    return items


def _live_schema(program: str) -> dict[str, Any]:
    for item in _catalog():
        if item["benefit_id"] == program:
            return dict(item["fact_schema"] or {})
    raise GCDNotFoundError("Unknown benefit. See benefits().", code="UNKNOWN_BENEFIT")


@lru_cache(maxsize=1)
def _schemas() -> dict[str, Any]:
    # Only public, installed metadata is cached. No responses or case data.
    data = json.loads(Path(__file__).with_name("benefits.json").read_bytes())
    return {item["benefit_id"]: item["fact_schema"] or {} for item in data}


def _parts(node: dict[str, Any], schema: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        schema["$defs"][p["$ref"].split("/")[-1]] if "$ref" in p else p
        for p in node.get("anyOf", [node])
        if p.get("type") != "null"
    ]


def _inputs(schema: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []

    def visit(obj: dict[str, Any], prefix: str) -> None:
        for name, prop in obj.get("properties", {}).items():
            parts = _parts(prop, schema)
            kinds = [p.get("format", p.get("type", "any")) for p in parts]
            choices = [str(v) for p in parts for v in p.get("enum", [])]
            choices.extend(str(p["const"]) for p in parts if "const" in p)
            for part in parts:
                if "items" in part:
                    for child in _parts(part["items"], schema):
                        choices.extend(str(value) for value in child.get("enum", []))
            rows.append(
                {
                    "field": prefix + name,
                    "type": " | ".join(dict.fromkeys(kinds)),
                    "required": name in obj.get("required", []),
                    "choices": choices,
                    "description": prop.get("description") or prop.get("title"),
                }
            )
            for part in parts:
                if "items" in part:
                    for child in _parts(part["items"], schema):
                        visit(child, prefix + name + "[].")
                elif "properties" in part:
                    visit(part, prefix + name + ".")

    visit(schema, "")
    return rows


@overload
def benefits(*, backend: Literal["pandas"]) -> pd.DataFrame: ...
@overload
def benefits(*, backend: Literal["polars"]) -> pl.DataFrame: ...
@overload
def benefits(*, backend: str | None = ...) -> Frame: ...
def benefits(*, backend: str | None = None) -> Frame:
    """List Georgia benefits, coverage descriptions and input schema availability.

    Parameters
    ----------
    backend : str, optional
        Choose pandas or polars, or use the package setting.

    Returns
    -------
    DataFrame
        One row per benefit with benefit_id, amount_period, unit, payee, coverage
        and has_input_schema. Check dated availability with benefit_coverage
        and list the approved rule releases with benefit_releases.

    Examples
    --------
    >>> benefits().head()  # doctest: +SKIP
    """
    backend = _backend(backend)
    rows = [{**row, "has_input_schema": row["fact_schema"] is not None} for row in _catalog()]
    fields = ["benefit_id", "amount_period", "unit", "payee", "coverage", "has_input_schema"]
    return to_frame(records_to_table(rows, fields=fields), backend)


@overload
def benefit_inputs(benefit: str, *, backend: Literal["pandas"]) -> pd.DataFrame: ...
@overload
def benefit_inputs(benefit: str, *, backend: Literal["polars"]) -> pl.DataFrame: ...
@overload
def benefit_inputs(benefit: str, *, backend: str | None = ...) -> Frame: ...
def benefit_inputs(benefit: str, *, backend: str | None = None) -> Frame:
    """Read the current calculator input dictionary, including nested fields.

    Parameters
    ----------
    benefit : str
        Exact benefit_id from benefits().
    backend : str, optional
        Choose pandas or polars, or use the package setting.

    Returns
    -------
    DataFrame
        Field paths, type, required flag within the containing object, choices
        and description. An empty table means no published schema. Use
        assess_benefit for conditional requirements. [] marks a list of records.

    Examples
    --------
    >>> benefit_inputs("ga_caps").head()  # doctest: +SKIP
    """
    backend = _backend(backend)
    rows = _inputs(_live_schema(_id(benefit)))
    fields = ["field", "type", "required", "choices", "description"]
    table = records_to_table(rows, fields=fields, list_cols=["choices"])
    return to_frame(apply_schema_types(table, {"required": "boolean"}), backend)


@overload
def benefit_coverage(
    benefit: str,
    as_of: date | str,
    *,
    ruleset_id: str | None = ...,
    administering_pha: str | None = ...,
    unit_zip: str | None = ...,
    unit_county: str | None = ...,
    provider_county: str | None = ...,
    confirmed_hadc_jurisdiction: bool | None = ...,
    confirmed_dca_schedule: bool | None = ...,
    backend: Literal["pandas"],
) -> pd.DataFrame: ...
@overload
def benefit_coverage(
    benefit: str,
    as_of: date | str,
    *,
    ruleset_id: str | None = ...,
    administering_pha: str | None = ...,
    unit_zip: str | None = ...,
    unit_county: str | None = ...,
    provider_county: str | None = ...,
    confirmed_hadc_jurisdiction: bool | None = ...,
    confirmed_dca_schedule: bool | None = ...,
    backend: Literal["polars"],
) -> pl.DataFrame: ...
@overload
def benefit_coverage(
    benefit: str,
    as_of: date | str,
    *,
    ruleset_id: str | None = ...,
    administering_pha: str | None = ...,
    unit_zip: str | None = ...,
    unit_county: str | None = ...,
    provider_county: str | None = ...,
    confirmed_hadc_jurisdiction: bool | None = ...,
    confirmed_dca_schedule: bool | None = ...,
    backend: str | None = ...,
) -> Frame: ...
def benefit_coverage(
    benefit: str,
    as_of: date | str,
    *,
    ruleset_id: str | None = None,
    administering_pha: str | None = None,
    unit_zip: str | None = None,
    unit_county: str | None = None,
    provider_county: str | None = None,
    confirmed_hadc_jurisdiction: bool | None = None,
    confirmed_dca_schedule: bool | None = None,
    backend: str | None = None,
) -> Frame:
    """Check a public schedule before collecting household facts.

    Parameters
    ----------
    benefit : str
        Exact benefit_id from benefits().
    as_of : date or str
        Georgia date in YYYY-MM-DD format.
    ruleset_id : str, optional
        Pin a compatible release.
    administering_pha, unit_zip, unit_county : str, optional
        Voucher authority, five-digit ZIP as text and county of the proposed unit.
    provider_county : str, optional
        CAPS provider county.
    confirmed_hadc_jurisdiction, confirmed_dca_schedule : bool, optional
        Agency confirmation for the location or schedule. Leave out if unknown.
    backend : str, optional
        Choose pandas or polars, or use the package setting.

    Returns
    -------
    DataFrame
        One row with status, scope, ruleset_id and dates (as_of, valid_from,
        valid_until). The valid_until date is exclusive. Release details
        include engine_revision, schedule_sha256 and withdrawn when reported.
        These public lookup arguments travel in a URL. Never include personal details.

    Examples
    --------
    >>> benefit_coverage("snap", "2027-01-01").head()  # doctest: +SKIP
    """
    backend = _backend(backend)
    _id(benefit)
    options = {
        "as_of": _date(as_of),
        "ruleset_id": ruleset_id,
        "administering_pha": administering_pha,
        "unit_zip": unit_zip,
        "unit_county": unit_county,
        "provider_county": provider_county,
        "confirmed_hadc_jurisdiction": confirmed_hadc_jurisdiction,
        "confirmed_dca_schedule": confirmed_dca_schedule,
    }
    query = {}
    for key, value in options.items():
        if value is None:
            continue
        if key.startswith("confirmed_"):
            if not isinstance(value, bool):
                raise TypeError("Use a boolean for agency confirmation.")
            query[key] = [str(value).lower()]
        elif isinstance(value, str):
            query[key] = [value]
        else:
            raise TypeError("Use text for lookup identifiers.")
    result = get_json(["benefits", benefit, "coverage"], query)
    if not isinstance(result, dict) or "status" not in result:
        raise _invalid_response()
    types = dict.fromkeys(["as_of", "valid_from", "valid_until"], "date")
    types.update(_PROVENANCE)
    return to_frame(apply_schema_types(records_to_table([result]), types), backend)


@overload
def benefit_releases(benefit: str | None = ..., *, backend: Literal["pandas"]) -> pd.DataFrame: ...
@overload
def benefit_releases(benefit: str | None = ..., *, backend: Literal["polars"]) -> pl.DataFrame: ...
@overload
def benefit_releases(benefit: str | None = ..., *, backend: str | None = ...) -> Frame: ...
def benefit_releases(benefit: str | None = None, *, backend: str | None = None) -> Frame:
    """List the approved rule releases of every benefit, or of one.

    Parameters
    ----------
    benefit : str, optional
        Exact benefit_id from benefits(). Leave out for every benefit.
    backend : str, optional
        Choose pandas or polars, or use the package setting.

    Returns
    -------
    DataFrame
        One row per release, newest first within each benefit, benefits in
        catalog order: benefit_id, ruleset_id, valid_from, valid_until
        (exclusive), valid_through (the last date covered), released_at
        (UTC), withdrawn, schedule_sha256 and selected_today. selected_today
        marks the release an unpinned request dated today, in Georgia, uses.
        A withdrawn release is never selected, but its ruleset_id can still be
        pinned to replay an earlier estimate. The columns are the same for
        every call.

    See Also
    --------
    benefit_coverage, benefits, assess_benefit

    Examples
    --------
    >>> benefit_releases("hcv_tenant_based")  # doctest: +SKIP
    """
    backend = _backend(backend)
    query = None if benefit is None else {"benefit_id": [_id(benefit)]}
    result = get_json(["benefits", "releases"], query)
    items = result.get("releases") if isinstance(result, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise _invalid_response()
    table = records_to_table(items, fields=list(_RELEASE_TYPES))
    return to_frame(apply_schema_types(table, _RELEASE_TYPES), backend)


def _date(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    raise ValueError("Use a calendar date in YYYY-MM-DD format.")


def _value(value: Any) -> Any:
    """Normalize pandas nulls, dates, decimal amounts and nested records."""
    if isinstance(value, Mapping):
        return {k: _value(v) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_value(v) for v in value]
    if hasattr(value, "tolist"):
        return _value(value.tolist())
    if value is None or pd.isna(value):
        return None
    if isinstance(value, date):
        return _date(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Use finite amounts.")
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Use finite amounts.")
    if not isinstance(value, (str, bool, int, float)):
        raise TypeError("Use JSON-compatible household facts.")
    return value


def _check_value(value: Any, node: dict[str, Any], schema: dict[str, Any], strict: bool) -> Any:
    if value is None or value in ("unknown", "declined"):
        return value
    parts = _parts(node, schema)
    if isinstance(value, dict):
        props = next((p["properties"] for p in parts if "properties" in p), None)
        if props is None or not value.keys() <= props.keys():
            raise ValueError("Unexpected nested fields. Check benefit_inputs().")
        return {k: _check_value(v, props[k], schema, strict) for k, v in value.items()}
    if isinstance(value, list):
        child = next((p["items"] for p in parts if "items" in p), None)
        if child is None:
            raise TypeError("Use data= for multiple cases. This fact is not an array.")
        return [_check_value(v, child, schema, strict) for v in value]
    kinds = {p["type"] for p in parts}
    if "integer" in kinds and isinstance(value, float) and value.is_integer():
        value = int(value)
    if strict:
        expected = {"string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,)}
        if not any(type(value) in expected.get(k, ()) for k in kinds):
            raise TypeError("Incorrect benefit input type. Check benefit_inputs().")
        if any(p.get("format") == "date" for p in parts):
            _date(value)
        choices = [v for p in parts for v in p.get("enum", [])]
        choices.extend(p["const"] for p in parts if "const" in p)
        if choices and value not in choices:
            raise ValueError("Invalid benefit choice. Check benefit_inputs().")
    return value


def _schema(program: str, keys: set[str], typed: bool) -> dict[str, Any]:
    schema = _schemas().get(program)
    if not typed and (schema is None or keys - set(schema.get("properties", _COMMON))):
        schema = _live_schema(program)
    if not schema:
        schema = {"properties": {k: {"type": "string"} for k in _COMMON}}
    if keys - set(schema["properties"]):
        raise ValueError("Unexpected benefit inputs. Select only columns in benefit_inputs().")
    return schema


def _facts(record: Mapping[str, Any], schema: dict[str, Any], strict: bool) -> dict[str, Any]:
    return {
        k: _check_value(_value(record[k]), node, schema, strict)
        for k, node in schema["properties"].items()
        if k in record
    }


def assess_benefit(
    benefit: str,
    *,
    include_trace: bool = False,
    lang: str = "en",
    backend: str | None = None,
    **facts: Any,
) -> dict[str, Any]:
    """Assess one partial or complete household and return the next applicable question.

    Parameters
    ----------
    benefit : str
        Exact benefit_id from benefits().
    include_trace : bool, optional
        Request a private trace of inputs, amounts and applied sources.
    lang : {"en", "es"}, optional
        Language of the reason, the questions and the calculation lines.
        Codes, field names, choices and amounts do not change.
    backend : str, optional
        Choose pandas or polars for the questions table, or use the package setting.
    **facts : keyword arguments
        Structured, confirmed facts, including as_of, state and an optional ruleset_id.
        Supply zero and False explicitly. Omit missing facts.

    Returns
    -------
    dict
        The same keys, in the same order, for every assessment of a benefit:
        the benefit's estimate columns (case_id, status, reason_code, reason,
        reason_params, questions, ruleset_id, amount_period, engine_revision,
        schedule_sha256, withdrawn, policy_references, source_ids, any
        program amounts and estimated_benefit_usd), then calculation,
        submitted_inputs and trace. reason_params is a dict and questions a
        data frame with one row per question (field, unit, type, choices,
        code, question, why, answer_state), empty when none is needed.
        Missing values are None, lists are empty, and trace is None unless
        requested. Branch on reason_code, not on the reason text. Pass
        confirmed facts and the returned ruleset_id on the next call. Keep
        responses private.

    See Also
    --------
    estimate_benefit, benefit_coverage, benefit_inputs

    Examples
    --------
    >>> assess_benefit("wic_produce", state="GA", as_of="2027-01-01")  # doctest: +SKIP
    >>> assess_benefit("wic_produce", state="GA", as_of="2027-01-01",
    ...                issued_package="child", lang="es")  # doctest: +SKIP
    """
    _id(benefit)
    if not isinstance(include_trace, bool):
        raise TypeError("include_trace must be a boolean.")
    lang = _lang(lang)
    backend = _backend(backend)
    schema = _schema(benefit, set(facts), False)
    body = _facts(facts, schema, False)
    body["include_trace"] = include_trace
    body["lang"] = lang
    result = _post_json(benefit, "assess", body)
    if not isinstance(result, dict) or "status" not in result:
        raise _invalid_response()
    return _assessment(benefit, result, backend)


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise _invalid_response()


def _strings(value: Any) -> list[str]:
    """A list of strings, from a list or the JSON text of one."""
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise _invalid_response() from None
    if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
        raise _invalid_response()
    return value


def _amount(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid_response()
    return float(value)


def _flag(value: Any) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise _invalid_response()


def _record(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _invalid_response()
    return value


def _questions(value: Any, backend: str) -> Frame:
    if value is None:
        value = []
    if not isinstance(value, list) or not all(isinstance(q, dict) for q in value):
        raise _invalid_response()
    records = []
    for item in value:
        record: dict[str, Any] = {
            key: _text(item.get(key)) for key in _QUESTION_COLUMNS if key != "choices"
        }
        choices = item.get("choices") or []
        if not isinstance(choices, list):
            raise _invalid_response()
        record["choices"] = [str(c) for c in choices]
        records.append(record)
    table = records_to_table(records, fields=_QUESTION_COLUMNS, list_cols=["choices"])
    types = dict.fromkeys(_QUESTION_COLUMNS, "string")
    del types["choices"]
    return to_frame(apply_schema_types(table, types), backend)


def _assessment(program: str, raw: dict[str, Any], backend: str) -> dict[str, Any]:
    submitted = _record(raw.get("submitted_inputs"))
    case_id = submitted.get("case_id")
    trace = raw.get("trace")
    if trace is not None and not isinstance(trace, dict):
        raise _invalid_response()
    out: dict[str, Any] = {"case_id": case_id if isinstance(case_id, str) else None}
    for key in ("status", "reason_code", "reason"):
        out[key] = _text(raw.get(key))
    out["reason_params"] = _record(raw.get("reason_params"))
    out["questions"] = _questions(raw.get("questions"), backend)
    for key in ("ruleset_id", "amount_period", "engine_revision", "schedule_sha256"):
        out[key] = _text(raw.get(key))
    out["withdrawn"] = _flag(raw.get("withdrawn"))
    for key in _REFERENCES:
        out[key] = _strings(raw.get(key))
    for key in _amounts(program):
        out[key] = _amount(raw.get(key))
    out["calculation"] = _strings(raw.get("calculation"))
    out["submitted_inputs"] = submitted
    out["trace"] = trace
    return out


def _row(raw: dict[str, Any], columns: Sequence[str]) -> dict[str, Any]:
    """One estimate row with exactly the program's columns."""
    row: dict[str, Any] = {}
    for key in columns:
        value = raw.get(key)
        if key in _REFERENCES:
            row[key] = _strings(value)
        elif key == "withdrawn":
            row[key] = _flag(value)
        elif key.endswith("_usd"):
            row[key] = _amount(value)
        else:
            # reason_params and questions stay the API's JSON text: their shape varies.
            row[key] = _text(value)
    return row


def _result(program: str, records: list[dict[str, Any]], backend: str) -> Frame:
    columns = _estimate_columns(program)
    rows = [_row(record, columns) for record in records]
    table = records_to_table(rows, fields=columns, list_cols=_REFERENCES)
    return to_frame(apply_schema_types(table, _estimate_types(program)), backend)


def _case_batches(
    program: str,
    data: Frame | None,
    facts: dict[str, Any],
    *,
    typed: bool,
    single_batch: bool = False,
) -> Iterator[list[dict[str, Any]]]:
    _id(program)
    facts = {k: v for k, v in facts.items() if v is not None}
    if data is None:
        columns: list[str] = []
        count = 1
    elif isinstance(data, pd.DataFrame) or (
        type(data).__module__.startswith("polars.") and isinstance(data, import_polars().DataFrame)
    ):
        columns = list(data.columns)
        count = len(data)
        if not count and single_batch:
            raise ValueError("Supply at least one case.")
        if len(set(columns)) != len(columns) or not all(isinstance(k, str) for k in columns):
            raise ValueError("Use unique string column names.")
        if set(columns).intersection(facts):
            raise ValueError("A fact cannot appear in both data and named arguments.")
    else:
        raise TypeError("data must be a pandas or Polars DataFrame.")
    if single_batch and count > _BATCH:
        raise ValueError(f"CSV export accepts at most {_BATCH:,} cases per call.")
    schema = _schema(program, set(columns).union(facts), typed)
    shared = _facts(facts, schema, typed)
    for start in range(0, count, _BATCH):
        if data is None or not columns:
            cases = [shared] * min(_BATCH, count - start)
        else:
            if isinstance(data, pd.DataFrame):
                chunk = data.iloc[start : start + _BATCH].to_dict(orient="records")
            else:
                chunk = data.slice(start, _BATCH).to_dicts()
            cases = [shared | _facts(row, schema, False) for row in chunk]
        yield cases


def _estimate(
    program: str,
    data: Frame | None,
    backend: str | None,
    facts: dict[str, Any],
    *,
    typed: bool,
    lang: str = "en",
) -> Frame:
    backend = _backend(backend)
    lang = _lang(lang)
    records: list[dict[str, Any]] = []
    for cases in _case_batches(program, data, facts, typed=typed):
        result = _post_json(program, "estimate", {"rows": cases}, lang=lang)
        if (
            not isinstance(result, list)
            or len(result) != len(cases)
            or not all(
                isinstance(r, dict) and "estimated_benefit_usd" in r and "status" in r
                for r in result
            )
        ):
            raise _invalid_response()
        if any(req.get("case_id") != res.get("case_id") for req, res in zip(cases, result)):
            raise _invalid_response()
        records.extend(result)
    return _result(program, records, backend)


@overload
def estimate_benefit(
    benefit: str,
    *,
    data: Frame | None = ...,
    lang: str = ...,
    backend: Literal["pandas"],
    **facts: Any,
) -> pd.DataFrame: ...
@overload
def estimate_benefit(
    benefit: str,
    *,
    data: Frame | None = ...,
    lang: str = ...,
    backend: Literal["polars"],
    **facts: Any,
) -> pl.DataFrame: ...
@overload
def estimate_benefit(
    benefit: str,
    *,
    data: Frame | None = ...,
    lang: str = ...,
    backend: str | None = ...,
    **facts: Any,
) -> Frame: ...
def estimate_benefit(
    benefit: str,
    *,
    data: Frame | None = None,
    lang: str = "en",
    backend: str | None = None,
    **facts: Any,
) -> Frame:
    """Estimate one Georgia benefit for one or many cases.

    Parameters
    ----------
    benefit : str
        Exact benefit_id returned by benefits(), for example "wic_produce".
    data : pandas or Polars DataFrame, optional
        One case per row. Use only API columns, including list columns for
        nested facts. Give case_id and ZIP codes as text. At most 1,000 cases
        travel per POST. Cases are never cached. A table with no rows returns
        an empty result without a request.
    lang : {"en", "es"}, optional
        Language of the reason and question text. Codes and amounts do not change.
    backend : str, optional
        Choose pandas or polars, or use the package setting.
    **facts : keyword arguments
        Without data, one case. With data, these facts apply to every row and
        cannot duplicate columns. See benefit_inputs for names and choices.

    Returns
    -------
    DataFrame
        One row per input, in order, with the same columns and types for
        every call for a benefit: case_id, status, reason_code, reason,
        reason_params, questions, ruleset_id, amount_period, engine_revision,
        schedule_sha256, withdrawn, policy_references, source_ids, any
        program amounts and estimated_benefit_usd. Submitted facts are not
        repeated: join the result to your cases by row order or case_id.
        reason_params and questions are the API's JSON text. source_ids and
        policy_references are lists. Branch on reason_code, not on the reason
        text. Only estimated and ineligible are resolved. A missing amount for
        needs_input, invalid_input or unavailable_rules must stay missing.
        Voucher results add payment_standard_usd, utility_allowance_usd,
        owner_payment_usd and utility_reimbursement_usd.

    See Also
    --------
    assess_benefit, benefit_coverage, benefit_inputs, benefit_releases, benefits,
    estimate_benefit_csv

    Examples
    --------
    >>> estimate_benefit("wic_produce", as_of="2027-01-01", state="GA",
    ...                  issued_package="child", substitution="none")  # doctest: +SKIP
    """
    return _estimate(benefit, data, backend, facts, typed=False, lang=lang)


def estimate_benefit_csv(
    benefit: str,
    *,
    data: Frame | None = None,
    spreadsheet_safe: bool = False,
    lang: str = "en",
    **facts: Any,
) -> str:
    """Return the API's CSV export for up to 1,000 cases of one benefit.

    Parameters
    ----------
    benefit : str
        Exact benefit_id from benefits().
    data : pandas or Polars DataFrame, optional
        One to 1,000 cases, with the same columns as estimate_benefit.
    spreadsheet_safe : bool, optional
        Set True for a spreadsheet. The API prefixes potentially formula-like
        text cells and headers with an apostrophe. False returns raw CSV.
    lang : {"en", "es"}, optional
        Language of the reason and question text.
    **facts : keyword arguments
        One case or facts shared by all rows. Include ruleset_id here or in data
        to pin a dated schedule.

    Returns
    -------
    str
        The API's CSV text in input order. Unlike estimate_benefit, it repeats
        the submitted facts, with nested facts in numbered columns such as
        children_1_age_band, so its columns depend on the cases. Missing
        amounts are blank. reason_params, questions, source_ids and
        policy_references are JSON text. The export contains submitted facts.
        Keep it private.

    See Also
    --------
    estimate_benefit, assess_benefit

    Examples
    --------
    >>> csv_text = estimate_benefit_csv(  # doctest: +SKIP
    ...     "wic_produce", as_of="2027-01-01", state="GA",
    ...     issued_package="child", substitution="none", spreadsheet_safe=True,
    ... )
    """
    if not isinstance(spreadsheet_safe, bool):
        raise TypeError("Use a boolean for spreadsheet_safe.")
    lang = _lang(lang)
    cases = next(_case_batches(benefit, data, facts, typed=False, single_batch=True))
    response = _post(
        benefit, "estimate", {"rows": cases}, spreadsheet_safe=spreadsheet_safe, lang=lang
    )
    if response.headers.get("content-type", "").split(";")[0] != "text/csv":
        raise _invalid_response()
    if spreadsheet_safe and response.headers.get("content-disposition") != (
        'attachment; filename="benefits-spreadsheet.csv"'
    ):
        raise _invalid_response()
    try:
        return response.text
    except UnicodeDecodeError:
        raise _invalid_response() from None
