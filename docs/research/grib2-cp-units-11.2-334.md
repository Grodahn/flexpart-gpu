# FLEXPART 11.2 precipitation references and GRIB2 CP units (#334, 321-C)

Evidence level: original-source analysis plus execution of unmodified FLEXPART
11.2 routines linked from the qualified #318 objects, and re-execution of
pinned flex_extract 7.1.2. **No GPU execution, no candidate comparison and no
parity claim.** The 11.1 artifacts of #202, #207, #211 and #119 stay
byte-identical; `check_met_c_11_2.py` pins their blob ids.

| Reference | Pin |
| --- | --- |
| FLEXPART 11.2 ([manifest](../../reference/flexpart-11.2.json)) | `d511c8cf8877a7fd1e57c48308706d0930687a62` |
| FLEXPART 11.1 ([manifest](../../reference/flexpart-11.1.json)), historical | `c70586c2b7f5258850705325881c61f557ea9bd8` |
| flex_extract 7.1.2 ([manifest](../../reference/flex-extract.json)) | `e0005c99ac81d12faa45a8ff799debbd592b0dc0` |
| ecCodes in the producer and reader images | 2.24.2 (variant producer: 2.50.0) |

## Summary

1. **GRIB2 CP units.** 11.2 removed the GRIB2 CP divisor. The unmodified 11.2
   reader stores flex_extract 7.1.2 GRIB2 CP converted by ecCodes 2.24.2 at
   1000 × the prepared mm/h on all 12 nonzero rows (zero rows stay zero), for
   example 200.000061 instead of 0.2000000477 mm/h. GRIB1 and LSP are
   bit-identical to 11.1. The ecCodes 2.50.0 variant still stops the reader.
   The #211 `/1000` still recovers the physical rate, but it no longer matches
   the normative reader. The 11.2 verdict for `fe712-grib2-eccodes-2.24.2` is
   `INCORRECT_AS_PREPARED` and its #32 admission is `BLOCKED` on #346. Only
   `fe712-grib1` is admitted for 11.2.
2. **numpf=1 time semantics.** These are unchanged. The six #202 and fourteen #119 cases
   give byte-identical raw outputs under 11.2. Member selection, the `dt/3`
   factor-3 arithmetic, time indices and weights are textually unchanged. The
   11.2 index clamps and the `find_time_vars` equal-memory-time guard are not
   exercised.
3. **Independent references.** MET-DARAIN-207, MET-GRIBPACK-216 and the
   flex_extract 7.1.2 producer evidence remain valid. The producers
   re-executed byte-identically: the traces differ only by mount paths in the
   logs, and relocating those paths reproduces the v1 `trace_sha256`. Their
   FLEXPART consumer semantics are confirmed unchanged.
4. **Implementation corrections.** None now: no production code decodes
   GRIB2 CP. The #32 contract changes, and #346 owns the admission.
5. **Handoff.** #326 rebinds the planned consumers to the v2 artifacts and runs
   the GPU regression. For #306 the 11.2 arithmetic is unchanged, so the
   adapter-dependent attribution stays open and needs only the v2 rebind.

## Artifacts

| Family | Artifact | Result |
| --- | --- | --- |
| `MET-PRECIP-MAP-202-V2` | [confirmation](../../fixtures/accumulation/precipitation-member-mapping-11.2-confirmation.json), [evidence](../../fixtures/accumulation/precipitation-member-mapping-evidence-v2.json), [probe](../../fixtures/accumulation/precipitation-member-mapping-v2/) | `CONFIRMED_UNCHANGED`; the v1 verdict `INCOMPATIBLE` stays in force |
| `MET-PRECIP-TIME-119-V2` | [precipitation-temporal-v2](../../fixtures/interpolation/precipitation-temporal-v2.json), [probe](../../fixtures/interpolation/precipitation-temporal-v2/) | Rows identical to v1; `changed_cases` empty (in `recipe.json`) |
| `MET-CP-211-V2` | [decision](../../fixtures/accumulation/grib2-cp-units-v2.json), [evidence](../../fixtures/accumulation/grib2-cp-units-evidence-v2.json), [probe](../../fixtures/accumulation/grib2-cp-units-v2/) | See the class table below |

Each probe directory holds raw outputs, logs, the recipe and a #53
`run_manifest.json` (attribution `PARTIAL`: an oracle run without a
candidate).

## 11.2 anchors

- `interpol_rain`: `interpol_mod.f90:1214-1587`. Time differences are at
  1307-1314, the numpf=1 branch at 1315-1322, the numpf=3 branch at 1323-1345,
  the bilinear step at 1350-1359 and the blend at 1554-1555. These are the 11.1
  lines shifted by +5.
- The caller: `getfields_mod.f90:150-156, 159-160, 167-203`, unchanged.
- The reader:
  - units are at `windfields_mod.f90:157-158`;
  - the stepRange is read at 1947-1950 and the GRIB2 keys at 1962-1986;
  - values are read at 1997, LSP is stored at 2152-2162 and CP at 2163-2173,
    unscaled;
  - `mark_precip_field` is at 4213-4252, `check_precip_fields` at 4254-4300 and
    `grib2_to_grib1_param` at 4302-4401, with the LSP/CP/SD match at 4336-4343.
- Consumers: `wetdepo_mod.f90:246, 278, 327, 611`, byte-identical to 11.1 and
  interpreting the rates as mm/h.

## GRIB2 CP classes for 11.2

| Class | 11.1 verdict | 11.2 verdict | 11.2 admission |
| --- | --- | --- | --- |
| `fe712-grib1` | CORRECT_AS_PREPARED | CORRECT_AS_PREPARED | ACCEPT |
| `fe712-grib2-eccodes-2.24.2` | CORRECT_AS_PREPARED | INCORRECT_AS_PREPARED | BLOCKED (#346) |
| `fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2` | UNRESOLVED | UNRESOLVED | REJECT (reader stop: `check_precip_fields`) |
| `fe712-grib2-eccodes-ge-2.31-reader-eccodes-ge-2.31` | UNRESOLVED | UNRESOLVED | REJECT (not executed) |
| `fe712-grib2-eccodes-2.25-to-2.30` | UNRESOLVED | UNRESOLVED | REJECT (not executed) |
| `non-flex-extract-grib2` | UNRESOLVED | UNRESOLVED | REJECT |
| `fe712-grib2-rrint1-numpf3` | UNRESOLVED | UNRESOLVED | REJECT (#212) |

`freeze_met_c_11_2.py` derives the verdicts from the decoded reader rows, and
`check_met_c_11_2.py` re-derives them. 11.2 also reads SD through `paramId` 141.
That support field is outside this scope.

## RRINT=1 / numpf=3 (#212)

#212 stays BLOCKED. Its re-scope to 11.2 rests on these anchors:

- the numpf=3 `interpol_rain` branch (`interpol_mod.f90:1323-1345`) is textually
  unchanged;
- 11.2 adds `mark_precip_field`, which stops when stepRange > numpf-1, and
  `check_precip_fields`, which needs all three substeps for numpf=3;
- 11.2 sets `lprecint = (numpf > 1)` at `windfields_mod.f90:678`.

The time-shift hypothesis therefore carries over unchanged.

## Reproduction

```bash
build_status=target/oracle-11.2/build-status-334.json   # oracle_release_build.py prepare (REUSED)
bash scripts/precipitation/regenerate_met_c_11_2.sh "$build_status" target/oracle-11.2/met-c-run-N <flex_extract checkout at the pin>
python scripts/precipitation/freeze_met_c_11_2.py target/oracle-11.2/met-c-run-N   # refuses existing fixtures
python scripts/precipitation/check_met_c_11_2.py && python scripts/precipitation/test_met_c_11_2.py
cargo test --test grib2_cp_units --test precipitation_member_mapping
```

In the modern environment the same recipe runs
[without a Jammy image](../environment-impact-360/README.md#recipes-without-a-jammy-image-415).

The negative controls in `test_met_c_11_2.py` cover:

- a wrong revision or a relabelled 11.1 replay;
- verdicts not derived from the evidence, an admitted incorrect class, or rescaled CP rows;
- swapped member planes, slots or darain identities;
- a stale raw output or stale evidence;
- changed producer bytes or a changed historical artifact.
