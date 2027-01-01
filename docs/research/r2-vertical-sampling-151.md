# Additional original vertical samples for the R2 PBL cases

The [v3 evidence](../../fixtures/corpus/original-resolved-151-v3/) closes the original sampling gap for both retained seed-0 candidate exports from [PR #841](candidate-export-520.md). The stable vertical check stays open because both retained candidate exports also lack the two required readbacks. All three cases remain `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

## Coverage

Both programs store the same 38 AGL levels in each case. Their uppermost levels are 24,727.20 m (stable), 24,836.71 m (neutral) and 25,021.60 m (unstable). The cases release at 50 m AGL and run for 3,600 s in twelve 300 s outer steps. The original mixing heights are 484.1166076660156, 1476.442138671875 and 2054.849853515625 m, respectively.

The gate uses the larger particle maximum of the two runs. It requires the ground, the release height, the stored levels up through that maximum, the maximum itself and the binary32 midpoints between consecutive knots. Both exports must contain samples at those exact heights. The registered wind and density rules compare sampled values with their stored-level interpolants and apply operation-based rounding bounds. They provide no substitution for an absent sample. The original observer calls `interpol_pbl` and `interpol_pbl_short` from the pinned `interpol_mod.f90:658–834,909–924`.

| Case | New seed-0 samples [m AGL] | New samples through the original mixing height [m AGL] | Total v2 → v3 |
| --- | --- | --- | --- |
| Stable | 474.3436279296875, 483.89630126953125 (WARP), 483.8963317871094 (MX150) | 474.45379638671875, 484.1166076660156 | 24 → 29 |
| Neutral | None | 1460.86376953125, 1476.442138671875 | 48 → 50 |
| Unstable | None | 1966.362548828125, 2054.849853515625 | 55 → 57 |

The two stable maxima are adjacent binary32 heights and share a rounded midpoint. The additional mixing-height samples cover the fixed knots and midpoints through the original PBL top. Each of the nine new heights adds 15 observations per sampled trace at the five existing positions and three existing times. The same six runs per case exercise the existing pristine, probe, repeat and restart controls. The observation cost is small relative to repeating those runs.

A future particle maximum between stored levels can require two fresh observations on either side of the comparison, at the exact maximum and its terminal midpoint. This applies even when the maximum lies below the highest v3 sample. A change to the stored levels can also change the required knots. The finite set provides coverage at those specific heights. Above the mixing height in the original, `adv_above_pbl` uses `interpol_wind` and does not read the PBL density pair. This package stops at the original mixing height.

## Retained candidate comparison

Each cell gives the verdict before and after the extension. The result is the same on both adapters and all twelve steps. “Rounding” means equivalent within the registered rounding rules.

| #52 field | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| `meteorology.oracle_transformation` | Equivalent → equivalent | Equivalent → equivalent | Equivalent → equivalent |
| `meteorology.candidate_transformation` | Rounding → rounding | Rounding → rounding | Rounding → rounding |
| `domain_grid` | Equivalent → equivalent | Equivalent → equivalent | Equivalent → equivalent |
| `vertical_coordinate` | Undemonstrated → undemonstrated | Rounding → rounding | Rounding → rounding |
| `representation_differences` | Undemonstrated → undemonstrated | Undemonstrated → undemonstrated | Undemonstrated → undemonstrated |

Stable originally reported two of 21 required heights missing from the original because the gate checks that side first. With v3 it reports two of 21 missing from the candidate, at 474.3436279296875 m and the adapter-specific maximum above. Both neutral and unstable have complete coverage for their respective 39 and 43 required heights. A vertical pass for stable needs qualified candidate samples at its required heights. [A procedure](trajectory-heights-151.md) obtains them for any run. Overall equivalence still depends on the release state (#650) and canonical-route obligations (#520).

The [comparison](../../fixtures/corpus/original-resolved-151-v3/comparison.json) gives the per-field details and missing heights for each adapter. The run receipt binds the pinned FLEXPART 11.2 source (`d511c8cf8877a7fd1e57c48308706d0930687a62`), `resolute-eccodes-2.34.1`, the unchanged metre-build observer, and the same archived meteorology and cases. The new traces reproduce the v2 trace hashes after removal of only the nine additional heights across the three cases. The v2 exported sample words, pristine concentrations and particle state digests also reproduce.

## Reproduce

Offline, from the PR checkout:

```bash
python scripts/corpus/original_resolved_heights.py --registration fixtures/corpus/original-resolved-151-v3 check
python scripts/corpus/r2_vertical_sampling.py
python scripts/corpus/test_original_resolved_heights.py
python scripts/corpus/test_original_resolved_inputs.py
python scripts/corpus/test_candidate_export.py
python scripts/corpus/test_field_evidence.py
python scripts/corpus/test_density_pair.py
python scripts/corpus/test_surface_wind_rule.py
python scripts/corpus/test_input_equivalence.py
python scripts/check_original_fixtures.py
python scripts/test_check_original_fixtures.py
python scripts/check_agent_navigation.py
python scripts/ci_contract.py
python scripts/reference_inventory.py
```

To reproduce the raw original run, start from a clean checkout of registration commit `21e32ff6`. The shared data root must contain the three archived R2 runs named in the registration, their existing oracle build and weather cache, and the pinned image must be available to Docker. Use the same host's [measurement lock](../benchmarks.md#hardware-campaign-coordination) and a fresh output directory. In Bash:

```bash
reg=fixtures/corpus/original-resolved-151-v3
raw="$PWD/target/151-r2-vertical-replay"
lock="$FLEXPART_DATA_ROOT/Target/gpu-measurement.lock"
(
  set -e
  mkdir "$lock"
  trap 'rm -f -- "$lock/owner.json"; rmdir -- "$lock"' EXIT
  printf '{"host":"%s","pid":%s,"task":"#151 R2 replay","revision":"%s"}\n' \
    "$(hostname)" "$BASHPID" "$(git rev-parse HEAD)" > "$lock/owner.json"
  python scripts/corpus/original_resolved_heights.py --registration "$reg" heights
  python scripts/corpus/original_resolved_heights.py --registration "$reg" observe \
    --data-root "$FLEXPART_DATA_ROOT" --output "$raw"
)
```

From the PR checkout, use the same raw-run path to regenerate the tracked evidence:

```bash
python scripts/corpus/original_resolved_heights.py --registration "$reg" report "$raw"
python scripts/corpus/r2_vertical_sampling.py --record-observation "$raw"
git diff --exit-code -- "$reg"
```
