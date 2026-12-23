# FLEXPART 11.2 admission of flex_extract GRIB2 CP via ecCodes 2.24.2 (#346)

Decision: **`REJECT`** (maintainer decision, 2026-12-21).
Artifact: [`grib2-cp-units-admission-11.2-v1.json`](../../fixtures/accumulation/grib2-cp-units-admission-11.2-v1.json).
Lock: `cargo test --test grib2_cp_units`.

Evidence level: a decision on the existing original-reader evidence of #334.
There was no new oracle run, no data retrieval and no GPU execution. Nothing
here claims parity.

## Decision

The class `fe712-grib2-eccodes-2.24.2` is flex_extract 7.1.2 `FORMAT=GRIB2`
output converted by ecCodes 2.24.2. It is rejected fail-closed for every
FLEXPART 11.2-bound run and every 11.2 paired comparison.

The basis is the v2 decision
[`grib2-cp-units-v2.json`](../../fixtures/accumulation/grib2-cp-units-v2.json),
bound by SHA-256, with [its evidence](../../fixtures/accumulation/grib2-cp-units-evidence-v2.json).
The unmodified 11.2 reader (`d511c8cf8877a7fd1e57c48308706d0930687a62`)
stores CP unscaled (`windfields_mod.f90:2163-2173`). It matches CP through
`grib2_to_grib1_param` (`4302-4401`, CP match at `4336-4343`) and passes the
value to `wetdepo` as mm/h (`wetdepo_mod.f90:246, 611`). The evidence has 18
CP rows. On all 12 nonzero rows the stored value is 1000 × the prepared mm/h.
The 6 zero rows stay zero. LSP and GRIB1 equal the prepared mm/h.

The alternative `ADMIT_WITH_DOCUMENTED_DEVIATION` was not adopted. It would
keep the #211 producer-inverse `/1000`. That reproduces the prepared physical
rate, but not the normative reader. An 11.2 comparison of this class would
then measure a deliberate deviation instead of the reference.

## Handoff to #32 (`handoff_32_11_2`)

- **Accepted for 11.2-bound CP:** only `fe712-grib1`. The identity string is
  unchanged from v2.
- **Rejected:** `fe712-grib2-eccodes-2.24.2`, with the code
  `grib2_cp_class_rejected_for_flexpart_11_2`. This code replaces the v2
  `grib2_cp_class_blocked_for_flexpart_11_2`. All other v2 rejection codes
  are kept in order.
- **Permitted conversions:** none. Neither the #211 `/1000` nor a conversion
  derived from labels, tables or the FLEXPART source may make a GRIB2 CP
  class admissible for 11.2.
- **Unresolved classes:** the ecCodes 2.50.0 variant, ≥ 2.31, 2.25–2.30,
  non-flex_extract GRIB2 and RRINT=1/numpf=3. They keep the v2 verdict
  `UNRESOLVED` and the admission `REJECT`. #357 owns them. A class becomes
  admissible only through a later versioned decision backed by genuine
  execution.
- **11.1:** the v1 decision and its `handoff_32` stay valid for 11.1-bound
  evidence only. The v1 bytes are unchanged and pinned.

## Routing for #326 (`handoff_326`)

The routing is `EXCLUDE`. Every GRIB2 CP class except `fe712-grib1` is
excluded from every 11.2 paired comparison, and no conversion is permitted. A
comparison that would need such input is not run. It is reported as excluded
by #346, never as passed. The lock audits
[`plan-344.json`](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/regression-326/plan-344.json). The plan names no GRIB2 CP
class or artifact today, so no existing comparison changes.

## Lock and negative controls

`tests/grib2_cp_units.rs` pins the artifact digest. It validates the bindings,
anchors, outcome, re-derived evidence counts and both handoffs. It checks that
each of the following mutations fails closed:

- a wrong v2 or v1 digest;
- an 11.1 pin presented as 11.2;
- a stale 11.1 CP anchor;
- the outcome `ADMIT_WITH_DOCUMENTED_DEVIATION`;
- a different class;
- a wrong row count;
- evidence rows rescaled to mm/h;
- GRIB2 accepted, or GRIB1 dropped;
- a permitted `/1000`;
- the blocked code instead of the rejection code;
- an unresolved class removed;
- `CONVERT` routing;
- the class missing from the #326 exclusions;
- a #326 plan that names the class.

## Non-scope

This decision makes no decoder implementation (#32) and no production or GPU
arithmetic change. It changes no reference environment and no tolerance. It
adds no provider class and makes no upstream change. It does not modify the
v1 and v2 decisions or their evidence.
