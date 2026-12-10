---
jupytext:
  text_representation:
    extension: .md
    format_name: myst
kernelspec:
  display_name: Python 3
  language: python
  name: python3
---

# Estimate Georgia benefits

These synthetic examples use a review build of the Georgia Civic Data API.
They require a deployment that includes the benefits routes. Estimates are
conditional on the administering agency's eligibility, enrollment and funding
decisions. The examples use January 1, 2027 in Georgia.

## Start with the program and date

A researcher has a spreadsheet of WIC participants. Each row describes
one issued package. The question is how much produce credit to expect for
that package. Start by checking the program, date and inputs.

```{code-cell} ipython3
import georgiacivicdata as gcd
import pandas as pd

gcd.benefits()[["benefit_id", "unit", "amount_period"]].head()
```

```{code-cell} ipython3
day = "2027-01-01"
coverage = gcd.benefit_coverage("wic_produce", day)
coverage[["status", "valid_from", "valid_until"]].head()
```

The coverage end date is exclusive. A schedule can cover only certain
situations. Read `scope` for local restrictions. Coverage arguments are
public URL parameters. For vouchers, check the administering authority and
proposed unit ZIP, then the county if ambiguous. For CAPS, check the provider
county. Send household facts only through an estimate or assessment.

`gcd.benefit_inputs()` shows current field names, types and choices. A
required field in a nested object applies when that object is supplied.
Other questions depend on earlier answers.

```{code-cell} ipython3
inputs = gcd.benefit_inputs("wic_produce")
inputs.loc[inputs.field == "substitution", "choices"].iloc[0]
```

## Ask one question at a time

When the exchange is unknown, leave it out. The assessment returns the
next question without assuming a zero payment.

```{code-cell} ipython3
facts = {"as_of": day, "state": "GA", "issued_package": "child"}
first = gcd.assess_benefit("wic_produce", **facts)
print(first["status"], first["questions"][0]["question"])
```

The participant confirms they kept the juice. Reuse the same date and
release, add the answer, and request the calculation. Assessments are
stateless. For corrections, replace the changed fact and resubmit the case.
Check coverage again when the date or authority changes.

```{code-cell} ipython3
facts.update(ruleset_id=first["ruleset_id"], substitution="none")
answer = gcd.assess_benefit("wic_produce", include_trace=True, **facts)
print(answer["status"], answer["estimated_benefit_usd"])
print(answer["trace"]["calculation"])
```

The $27 is the child's full monthly produce credit. Keep the release and
`source_ids` for a reproducible explanation. Source IDs identify a document
version and passage or table cell. A trace also contains private inputs.

## Compare many cases

Use the program shortcut for autocomplete. For a loop over program IDs,
use `gcd.estimate_benefit()`. Both forms accept the same facts.

```{code-cell} ipython3
cases = pd.DataFrame({
    "case_id": ["001", "002"],
    "issued_package": ["child", "pregnant"],
})
shared = dict(as_of=day, state="GA", substitution="none")
result = gcd.estimate_wic(data=cases, **shared)
generic = gcd.estimate_benefit("wic_produce", data=cases, **shared)
assert result.equals(generic)
result[["case_id", "status", "amount_period", "estimated_benefit_usd"]].head()
```

Use one benefit per call. Each row can have its own date, release and
facts. Named arguments alongside `data` apply to all rows. A field cannot
appear in both. The package splits requests at 1,000 rows and preserves
input order. Use opaque string IDs and keep ZIP codes as text.
Use pandas or Polars for the input. Choose `backend="polars"` for Polars output with the optional Polars dependency installed.

## Supply nested facts

A grandparent applies for an ongoing monthly supplement for one child.
The child lives with the grandparent, has no parent in the home and is
approved for TANF this month. Keep those facts together in one record.

```{code-cell} ipython3
child = {
    "lives_with_grandparent": True,
    "parent_in_home": False,
    "tanf_receiving_or_approved_for_month": True,
}
grg = gcd.estimate_grg(
    as_of=day, state="GA", grandparent_caretaker=True,
    ongoing_month=True, caregiver_age=60, foster_care_or_per_diem=False,
    children=[child], budget_size=2, monthly_income_excluding_tanf=1000,
)
grg[["status", "estimated_benefit_usd"]].head()
```

For a batch, each `children` cell contains a list of that case's records.
For example, `cases["children"] = [[child], [child, child]]` gives the two cases one and two children.
The service flattens submitted fields in estimate results using one-based
numbers such as `children_1_parent_in_home`. Send the original nested
facts again when reassessing.

## Choose the correct unit

| API benefit ID | Shortcut | Amount |
|---|---|---|
| `wic_produce` | `gcd.estimate_wic()` | Monthly WIC produce credit for one participant |
| `snap` | `gcd.estimate_snap()` | Monthly SNAP allotment for a food unit |
| `ssi_federal` | `gcd.estimate_ssi()` | Monthly federal SSI for an individual or couple |
| `ga_tanf` | `gcd.estimate_tanf()` | Monthly Georgia TANF grant |
| `hcv_tenant_based` | `gcd.estimate_hcv()` | Monthly voucher assistance including utility reimbursement |
| `ga_grg_monthly` | `gcd.estimate_grg()` | Monthly grandparent supplement |
| `ga_caps` | `gcd.estimate_caps()` | Weekly child care scholarship |
| `ga_liheap_heating` | `gcd.estimate_liheap_heating()` | Seasonal heating payment, pending a verified schedule |
| `ga_liheap_cooling` | `gcd.estimate_liheap_cooling()` | Seasonal cooling payment, pending a verified schedule |

SNAP uses the household's actual TANF and SSI receipts. A separate
estimate for another benefit cannot establish what the household received.
For vouchers, the total already includes the owner payment and any utility
reimbursement. Keep monthly, weekly and seasonal amounts separate.

## Interpret every row

| Status | How to use it |
|---|---|
| `estimated` | Use the amount for the reported period, including a calculated zero. |
| `ineligible` | Read the reason for the zero under these facts. |
| `needs_input` | Use the assessment function to get the next question. |
| `invalid_input` | Correct the case before estimating again. |
| `unavailable_rules` | Report the coverage gap and keep the amount missing. |

A missing estimate differs from an ordinary dataset's suppressed count.
Never fill missing estimates with zero. Count unresolved cases separately
when summarizing results. An HTTP or transport error raises a package error
for the call. Do not infer an eligibility result from that error.

## Voucher worksheets

For a tenant-based voucher, ask which agency administers the unit after any
transfer. Use `GA-DCA`, `GA-HADC` or `GA-AH`. When the agency supplied a
monthly allowance, pass `documented_utility_allowance` and omit worksheet
inputs. Otherwise use only the confirmed building and tenant-paid rows.
Never assume that a blank charge is zero.

This synthetic Atlanta Housing example assumes the agency already approved
the tenancy, confirmed the payment standard and total tenant payment, and
confirmed the ordinary subsidy formula applies. The two-bedroom multifamily
sheet gives $25 for electric heat and $60 for other electricity. The
allowance is $85 and monthly assistance is $1,125.

```{code-cell} ipython3
voucher = dict(
    as_of="2027-01-01", state="GA", administering_pha="GA-AH",
    standard_type="ordinary_current", confirmed_ah_terms=True,
    documented_payment_standard=1700, documented_ttp=360, contract_rent=1400,
    unit_bedrooms=2, utility_building_type="multifamily",
    confirmed_utility_schedule=True, utility_services=["heat_electric", "other_electric"],
)
housing = gcd.estimate_hcv(**voucher).iloc[0]
housing[["payment_standard_usd", "utility_allowance_usd", "estimated_benefit_usd"]]
```

The returned `payment_standard_usd` and `utility_allowance_usd` explain
the calculation. Do not add them to `estimated_benefit_usd`. Atlanta has
no current automatic tract lookup. For DeKalb, an unchanged continuing
lease needs the prior standard and confirmation of continuity. A scheduled
increase also requires the first qualifying event. DCA needs the confirmed
region, bedroom column and rounding method for itemized utilities. Use an
assessment to find the next missing input.

## Protect the household

Select only the columns needed for the program. Avoid names, street
addresses, government identifiers and free text. Estimates and assessments
send facts to the API by POST. The package bypasses its caches. Returned
tables echo facts, and assessments can include the entire submitted case.
Keep private results out of logs, shared notebooks and support requests.
