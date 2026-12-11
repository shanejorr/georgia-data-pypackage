"""Generate benefit-specific client functions from the public GET /benefits snapshot."""

from __future__ import annotations

import argparse
import json
import pprint
import subprocess
import textwrap
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Program amounts reported before estimated_benefit_usd (see _RESULT_COLUMNS).
RESULT_COLUMNS = {
    "hcv_tenant_based": (
        "payment_standard_usd",
        "utility_allowance_usd",
        "owner_payment_usd",
        "utility_reimbursement_usd",
    ),
}
PROGRAMS = {
    "wic_produce": ("wic", "WIC produce credit"),
    "snap": ("snap", "SNAP allotment"),
    "ssi_federal": ("ssi", "federal SSI payment"),
    "hcv_tenant_based": ("hcv", "tenant-based housing voucher assistance"),
    "ga_tanf": ("tanf", "Georgia TANF cash grant"),
    "ga_grg_monthly": ("grg", "Georgia grandparent supplement"),
    "ga_caps": ("caps", "Georgia CAPS child care scholarship"),
}
HELP = {
    "as_of": "Georgia benefit date, either a date or YYYY-MM-DD, starting 2026-12-10.",
    "case_id": "Optional opaque string for matching results to cases. Avoid personal identifiers.",
    "state": "State code. Use GA for Georgia.",
    "ruleset_id": "Optional release ID returned by coverage or an earlier assessment.",
    "issued_package": "Category on the certified participant's issued food package.",
    "issuance_period": "Period covered by the issuance. The API assumes a full month if omitted.",
    "substitution": "Food exchanged for produce credit. Use none only when confirmed.",
    "second_payment_month": "For a second payment month supply the preceding month's budget.",
    "administering_pha": "Authority after portability, such as GA-DCA or GA-HADC.",
    "confirmed_hadc_jurisdiction": "Has HADC confirmed that it serves the proposed unit?",
    "confirmed_dca_schedule": "Has DCA confirmed the December 2026 lookup applies to this tenancy?",
    "unit_zip": "Proposed unit's five-digit ZIP as text.",
    "unit_county": "Georgia county of the proposed unit. Required for ambiguous ZIP codes.",
    "voucher_bedrooms": "Bedroom count authorized by the voucher.",
    "unit_bedrooms": "Bedroom count in the proposed unit.",
    "standard_type": "Payment standard that the administering authority applies.",
    "lease_stage": "Stage of this tenancy.",
    "contract_rent": "Monthly contract rent in dollars.",
    "documented_utility_allowance": "Monthly utility allowance in dollars verified by the agency.",
    "monthly_income": "Monthly income before adjustments, in dollars.",
    "monthly_adjusted_income": "Monthly adjusted income in dollars.",
    "applicable_minimum_rent": "Minimum rent in dollars after any hardship exemption.",
    "designated_welfare_rent": "Monthly designated welfare rent after reductions, including zero.",
    "documented_ttp": "Monthly total tenant payment in dollars. Omit to supply its components.",
    "budget_size": "Number of people in the DFCS grandparent income budget.",
    "monthly_income_excluding_tanf": "Countable monthly family income in dollars excluding TANF.",
    "grandparent_caretaker": "Is the applicant caring for a grandchild?",
    "caregiver_age": "Age of the grandparent in years.",
    "dfcs_grg_disability": "Does DFCS recognize the caregiver's qualifying disability?",
    "qualifying_spouse_in_au": "Does a resident spouse meet the program's qualification rules?",
    "foster_care_or_per_diem": "Does the caregiver participate in foster care or receive per diem?",
    "children": "One record for each child, including residence, parent presence and TANF status.",
    "ongoing_month": "Is this an ongoing TANF payment month?",
}


def schema_for(item):
    # A program without a published fact schema takes only the common envelope.
    return item["fact_schema"] or {
        "properties": {
            field: {"type": "string", **({"format": "date"} if field == "as_of" else {})}
            for field in ("as_of", "state", "case_id", "ruleset_id")
        }
    }


def variants(node, schema):
    for item in node.get("anyOf", [node]):
        if "$ref" in item:
            item = schema["$defs"][item["$ref"].split("/")[-1]]
        if item["type"] != "null":
            yield item


def description(name, node, schema):
    text = node.get("description") or HELP[name]
    text = text.replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    options = []
    for part in variants(node, schema):
        options.extend(part.get("enum", []))
        detail = part.get("items", part)
        if "items" in part:
            options.extend(detail.get("enum", []))
        for obj in variants(detail, schema):
            if "properties" in obj:
                text += " Record fields include " + ", ".join(obj["properties"]) + "."
    if options:
        text += " Choices include " + ", ".join(map(str, options)) + "."
    return " ".join(text.split())


def fields(schema):
    keys = ["as_of", "state", "case_id", "ruleset_id"]
    return {k: schema["properties"][k] for k in dict.fromkeys([*keys, *schema["properties"]])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Detect stale generated files.")
    parser.add_argument("--catalog", help="Compare a saved GET /benefits JSON file or URL.")
    args = parser.parse_args()
    items = json.loads(SNAPSHOT.read_bytes())
    if args.catalog:
        if args.catalog.startswith(("http://", "https://")):
            with urllib.request.urlopen(args.catalog, timeout=30) as response:
                latest = json.load(response)
        else:
            latest = json.loads(Path(args.catalog).read_bytes())
        actual = {i["benefit_id"]: i["fact_schema"] for i in latest}
        expected = {i["benefit_id"]: i["fact_schema"] for i in items}
        if actual != expected:
            raise SystemExit(
                "Calculator inputs changed. Review the new catalog before regenerating."
            )
    if set(PROGRAMS) != {i["benefit_id"] for i in items}:
        raise SystemExit("Review the program names and add the missing wrapper mapping.")
    source = render(items)
    if args.check:
        if source != TARGET.read_text(encoding="ascii"):
            raise SystemExit("Run tools/generate_benefits.py and commit the generated file.")
    else:
        TARGET.write_text(source, encoding="ascii")


PKG = ROOT / "src/georgiacivicdata"
SNAPSHOT = PKG / "benefits.json"
TARGET = PKG / "_benefit_estimates.py"


def annotation(node, schema):
    if "$ref" in node:
        name = node["$ref"].split("/")[-1]
        ref = schema["$defs"][name]
        return name if "properties" in ref else annotation(ref, schema)
    if "anyOf" in node:
        parts = [p for p in node["anyOf"] if p.get("type") != "null"]
        if any(p.get("type") == "number" for p in parts):
            return "float | Decimal | str"
        return " | ".join(dict.fromkeys(annotation(p, schema) for p in parts))
    if "enum" in node or "const" in node:
        return "Literal[" + ", ".join(map(repr, node.get("enum", [node.get("const")]))) + "]"
    if node.get("format") == "date":
        return "date | str"
    if node["type"] == "array":
        return "Sequence[" + annotation(node["items"], schema) + "]"
    return {"boolean": "bool", "integer": "int", "string": "str", "number": "float"}[node["type"]]


def example(short, facts):
    lines = [f"    >>> result = estimate_{short}(  # doctest: +SKIP"]
    for key, value in facts.items():
        literal = pprint.pformat(value, sort_dicts=False, width=70 - len(key))
        continuation = "\n    ... " + " " * (len(key) + 5)
        lines.append(f"    ...     {key}=" + literal.replace("\n", continuation) + ",")
    return [
        *lines,
        "    ... )",
        '    >>> result[["status", "estimated_benefit_usd"]].head()  # doctest: +SKIP',
    ]


def render(items):
    cases = json.loads((ROOT / "tests/fixtures/benefits.json").read_bytes())
    examples = {case["benefit"]: case["facts"] for case in cases}
    code = [
        '''"""Benefit estimates generated by tools/generate_benefits.py. Edit the generator."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, TypedDict, overload

import pandas as pd

from ._benefits import _estimate
from ._frames import Frame

if TYPE_CHECKING:
    import polars as pl
'''
    ]
    for item in items:
        schema = schema_for(item)
        for name, obj in schema.get("$defs", {}).items():
            if "properties" not in obj:
                continue
            required = obj.get("required", [])
            optional = [key for key in obj["properties"] if key not in required]
            if required:
                base = f"_{name}Required" if optional else name
                code.append(f"class {base}(TypedDict):")
                for k in required:
                    code.append(f"    {k}: {annotation(obj['properties'][k], schema)}")
            if optional:
                base = f"_{name}Required" if required else "TypedDict"
                code.append(f"class {name}({base}, total=False):")
                for k in optional:
                    code.append(f"    {k}: {annotation(obj['properties'][k], schema)} | None")
    for item in items:
        program = item["benefit_id"]
        short, title = PROGRAMS[program]
        schema = schema_for(item)
        props = fields(schema)
        for backend, result in [
            ('Literal["pandas"]', "pd.DataFrame"),
            ('Literal["polars"]', "pl.DataFrame"),
            ("str | None = ...", "Frame"),
            (None, "Frame"),
        ]:
            default = "..." if backend else "None"
            args = [f"data: Frame | None = {default}"]
            args += [f"{k}: {annotation(v, schema)} | None = {default}" for k, v in props.items()]
            args.append('lang: Literal["en", "es"] = ' + ("..." if backend else '"en"'))
            args.append("backend: " + (backend or "str | None = None"))
            signature = f"def estimate_{short}(*, " + ", ".join(args) + f") -> {result}:"
            if backend:
                code.extend(["@overload", signature + " ..."])
                continue
            code.extend([signature, f'    """Estimate the {item["amount_period"]} {title}.', ""])
            code += [
                "    Parameters",
                "    ----------",
                "    data : pandas or Polars DataFrame, optional",
                "        One row per case. Shared facts cannot duplicate columns.",
            ]
            for k, v in props.items():
                kind = annotation(v, schema).replace(" | ", " or ")
                if "Literal" in kind:
                    kind = "str"
                code.append(f"    {k} : {kind}, optional")
                code.append(
                    textwrap.indent(textwrap.fill(description(k, v, schema), 88), "        ")
                )
            names = [
                "case_id",
                "status",
                "reason_code",
                "reason",
                "reason_params",
                "questions",
                "ruleset_id",
                "amount_period",
                "engine_revision",
                "schedule_sha256",
                "withdrawn",
                "policy_references",
                "source_ids",
                *RESULT_COLUMNS.get(program, ()),
            ]
            columns = (
                "One row per case, in order, with the same columns and types on every call: "
                + ", ".join(names)
                + " and estimated_benefit_usd."
            )
            code.extend(
                [
                    '    lang : {"en", "es"}, optional',
                    "        Language of the reason and question text. Codes stay the same.",
                    "    backend : str, optional",
                    "        Choose pandas or polars, or use the package setting.",
                    "",
                    "    Returns",
                    "    -------",
                    "    DataFrame",
                    textwrap.indent(textwrap.fill(columns, 80), "        "),
                    "        Submitted facts are not repeated. A missing amount is unresolved:",
                    "        use assess_benefit for the next question. See estimate_benefit.",
                    "",
                    "    See Also",
                    "    --------",
                    "    estimate_benefit, assess_benefit, benefit_inputs",
                    "",
                    "    Examples",
                    "    --------",
                    *example(short, examples[program]),
                    '    """',
                    "    facts = {" + ", ".join(f"{k!r}: {k}" for k in props) + "}",
                    f"    return _estimate({program!r}, data, backend, facts, "
                    "typed=True, lang=lang)",
                ]
            )
    return subprocess.run(
        ["ruff", "format", "--stdin-filename", str(TARGET), "-"],
        input="\n".join(code) + "\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout


if __name__ == "__main__":
    main()
