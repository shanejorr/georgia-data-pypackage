# Changelog

## In development

* Added Georgia benefit estimates for seven programs: the WIC produce
  credit, SNAP, federal SSI, tenant-based housing vouchers, Georgia TANF,
  the grandparent supplement and CAPS child care scholarships. Typed
  shortcuts (`estimate_wic()` and the others) and the generic
  `estimate_benefit()` accept one case or a pandas or Polars table, split
  requests at 1,000 rows and preserve order. `assess_benefit()` returns
  the next question for a partial case. `benefits()`, `benefit_inputs()`,
  `benefit_coverage()` and `benefit_releases()` find programs, their
  inputs, their coverage and their dated rule releases.
  `estimate_benefit_csv()` returns the API's raw or spreadsheet-safe CSV.
  Results are estimates, not eligibility decisions. See the Georgia
  benefits article for worked examples.
* Each benefit's estimates have fixed columns, in a fixed order and with
  fixed types, whatever the household size, missing facts or outcome, and
  an empty table returns them too. Submitted facts are not repeated.
  Assessments have fixed keys. The Python and R packages share the list of
  columns.
* Results carry the API's `reason_code` and `reason_params` beside the
  `reason` text, and `lang="es"` returns the text in Spanish.

## georgiacivicdata 0.1.0

First version: the Python counterpart of the R package georgiacivicdata.

### Features

- Find data: `datasets()` lists the catalog and `search()` ranks datasets
  from plain words, in English or Spanish.
- Understand a dataset: `describe()` (with a readable printed summary),
  `columns()` and `contract()`. `columns()` lists the joined name columns
  `rows()` returns by default (`labels=True`), each after its code with
  `role` `"label"`.
- Get data: `rows()` returns typed data frames with place names beside
  codes, every category the filters don't exclude, the API's advisories as
  `GCDAdvisory` warnings, and metadata read by `meta()`; large results
  download in full as CSV. `values()` lists the category combinations a
  filter covers.
- pandas or Polars: every table function takes `backend=`, and
  `set_option("backend", "polars")` changes the default for the session.
- Lookup tables: `dimension()` returns districts, schools, counties,
  tracts, block groups and demographic groups.
- Places by name: `district`, `school` and `county` arguments match names
  exactly (ignoring case, accents and a trailing "County", and including
  former names) and stop with candidates when a name is ambiguous.
- Geography: `school_zones()`, `district_boundaries()`,
  `school_zone_status()` and `school_zone_coverage()`, as geopandas
  `GeoDataFrame`s or plain data frames.
- `locate()` finds the county, tract, block group, school district and
  zoned schools for points, or for addresses geocoded locally with the U.S.
  Census batch geocoder (addresses never reach the Georgia Civic Data API).
- Utilities: `meta()`, `citation()`, `cache_clear()` and the options
  functions, with an opt-in disk cache of row downloads that revalidates
  with the server's `ETag`.
