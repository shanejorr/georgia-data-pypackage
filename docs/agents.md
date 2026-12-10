# For LLM agents

This site is built to be read by language-model agents as well as people.

## Markdown pages

Every HTML page has a Markdown twin at the same address with `.md` in place
of `.html`:

| Page | Markdown |
|---|---|
| `https://georgiacivicdata.org/py/index.html` | `https://georgiacivicdata.org/py/index.md` |
| `https://georgiacivicdata.org/py/articles/analysis.html` | `https://georgiacivicdata.org/py/articles/analysis.md` |
| `https://georgiacivicdata.org/py/generated/georgiacivicdata.rows.html` | `https://georgiacivicdata.org/py/generated/georgiacivicdata.rows.md` |

Each HTML page also names its twin in its `<head>`:

```html
<link rel="alternate" type="text/markdown" href="analysis.md">
```

The Markdown pages hold the same text, code and outputs as the HTML pages,
with tables as plain text.

## llms.txt

- [`llms.txt`](https://georgiacivicdata.org/py/llms.txt) lists every page's
  Markdown address with a one-line description, following
  <https://llmstxt.org>.
- [`llms-full.txt`](https://georgiacivicdata.org/py/llms-full.txt) holds
  every page in one file.

## Georgia benefit estimates

The calculator requires the benefits API routes. Use the
[worked guide](articles/benefits.ipynb) for synthetic examples
and the mapping between each shortcut and its API benefit ID.

1. Discover IDs using `gcd.benefits()`. Check `gcd.benefit_coverage("snap", "2027-01-01")`
   with the requested Georgia date and applicable public geography.
   A matching schedule alone cannot establish a person's eligibility.
2. Inspect `gcd.benefit_inputs("snap")`. Paths such as `children[].age_band`
   describe nested records. Do not send literal dotted column names.
   Use coverage status to check schedule availability. Both LIHEAP
   components publish schemas for plan guidance with no estimated award.
3. Ask only the applicable questions using `gcd.assess_benefit()`.
   Distinguish omitted, `"unknown"`, `"declined"`, zero and `False`.
   Never invent an answer to complete the calculation. Report a declined
   field as unresolved and stop asking for it.
4. Resubmit confirmed facts and the returned `ruleset_id` for a follow-up.
   Keep the release pinned for an explanation. Recheck scope if the date
   or administering authority changes. Use `include_trace=True`
   only when needed. Record `schedule_sha256` and `engine_revision` to
   identify the tables and running formula. Cite the applied `source_ids`,
   relevant `policy_references`, program, date and period.
5. Use `gcd.estimate_benefit("snap", data=cases)` for an ordered batch
   or `gcd.estimate_snap(data=cases)` for the typed shortcut. Pass only
   relevant columns. A unique text `case_id` lets you join results back.
   Keep identifier columns out of public outputs.
   Use `gcd.estimate_benefit_csv()` with `spreadsheet_safe=True` for a
   spreadsheet export of up to 1,000 cases.
6. Read `status` before the amount. `estimated` can include zero.
   `ineligible` carries a reason and zero. `needs_input`, `invalid_input`
   and `unavailable_rules` leave the amount missing. An API error is a
   service or request problem. Never infer a denial from one.

For vouchers, use the administering agency after portability. Never infer
confirmation from a ZIP, an address, or an old payment table. Supply one
documented allowance or confirmed worksheet rows. Use only the service
codes in the schema. Obtain Atlanta Housing's actual standard and tenant
payment. Ask about an unchanged DeKalb contract before applying a lower
standard. For DCA, ask which rounding method and fees the agency confirmed.
Only `estimated_benefit_usd` is the total subsidy.

```python
x = gcd.assess_benefit("wic_produce", state="GA", as_of="2027-01-01", issued_package="child")
if x["status"] == "needs_input":
    question = x["questions"][0]
    print(question["question"])
```

Household facts are transmitted by POST. Keep them and any echoed inputs
out of logs, caches, shared notebooks and prompts to other services.
Quote only verified evidence. Describe the output as an estimate subject
to agency decisions. The final award comes from the administering agency.

## Writing code with the package

- Import it as `import georgiacivicdata as gcd`. There is no API key.
- Find a dataset with `gcd.search("plain words")` or `gcd.datasets()`, read
  it with `gcd.describe(name)` and `gcd.columns(name)`, then get rows with
  `gcd.rows(name, **filters)`.
- Filters are keyword arguments named after the API's parameters; the
  `filters` table of `gcd.describe(name)` lists every one with its values.
- A missing metric usually means the value was suppressed for privacy, not
  zero. Never add the `all` total to its subgroups, and pool rates from their
  counts instead of averaging them.
- The API itself is documented at <https://georgiacivicdata.org/docs>, and
  Georgia Civic Data also runs an MCP server for agents; see the main site.
