# Stochastic corpus original references (#335)

The producer corpus and full replay for the retired PBL cases are pinned by [#684](corpus-pbl-retirement.md).

Issue #335 uses the pristine 11.2 source and the unchanged [#323 instrument](oracle-stochastic-identity-11.2.md)
at d511c8cf8877a7fd1e57c48308706d0930687a62. The native seed strategy is
unavailable. The validation instrument controls only the initial RNG state
under the qualified single-thread profile and identities 1 through 80.

## Admission

The historical case JSON and normalized Fortran options are bound by
the [case admission registry](corpus-stochastic-admissions-11.2-v1.json), or
by the original #323 contract for WIND-UNI-002. Successor manifests switch
the original execution profile and explicit oracle seed strategy. Release,
forcing, species, physics, outputs, Philox namespace and evaluation
definitions retain their historical values.

The pinned source reference in #323 identifies the complete RNG call
surface. For these cases, RELEASES describes one instantaneous point
release with zero spatial extent and one uncertainty class. COMMAND
sets IPIN=0, MDOMAINFILL=0, CBLFLAG=0, LCONVECTION=0, LTURBULENCE=1,
LDIRECT=1 and LSYNCTIME=300. No restart state, stochastic release
position, CBL draw or convection draw is introduced. The #323 seed
assignments and Gaussian precompute in FLEXPART.f90:154-234 and
random_mod.f90:9-50 remain applicable. initialise_mod.f90:231-270,
707-874 and advance_mod.f90:160 use the same release and nrand
selection. turbulence_mod.f90:67-150,206-259 consumes the precomputed
Gaussian table. No additional RNG call is introduced by the historical
deposition options (drydepo_mod.f90 and wetdepo_mod.f90).

| Case | Physical configuration admitted and resolved original semantics |
| --- | --- |
| WIND-UNI-002 | #323-qualified neutral uniform 5/-3 m/s, 1500 m BLH, 1000 particles. Inert species |
| WIND-SHEAR-003 | 2 m/s with 0.004 per m level-proxy shear, 40 W/m2 SSHF; 1500 m BLH. Fresh turbulence path |
| PBL-STABLE-004 | -20 W/m2 SSHF, 500 m BLH. Stable turbulence path |
| PBL-NEUTRAL-005 | 0 W/m2 SSHF, 1500 m BLH, 500 particles. Neutral turbulence path |
| PBL-UNSTABLE-006 | 150 W/m2 SSHF, 2000 m BLH. Historical unstable turbulence with CBLFLAG=0 |
| DRY-007 | Original constant dry velocity PDRYVEL=2 cm/s (readoptions_mod.f90:2368-2370 converts to 0.02 m/s and line 2402 enables dry deposition for positive dryvel). No wet scavenging. Zero precipitation. |
| WET-008 | Original spherical aerosol, PDIA=50e-6 m, density 1000 kg/m3, Crain/Csnow=1, CCN=0.9 and IN=0.1. readoptions_mod.f90:2877-2952 uses shape axes only for ishape>=1, so the historical axes are inert at PSHAPE=0. Lines 3031-3069 resolve wet parameters and active aerosol dry deposition. The candidate wet-only species representation remains unequivalent. |

For the last two cases the original resolved namelists, logs, native
concentrations and deposition outputs are retained. The WET-008
legacy oracle activates settling and dry deposition as well as wet
removal, consistent with the historical species contract. The original
reference can be regenerated with these exact bytes. Its paired
candidate physics claim remains blocked.

The existing #52 audit explicitly reports
INPUT_EQUIVALENCE_NOT_DEMONSTRATED for the historical candidate/oracle
meteorology representations. WET-008 also has the species physics
difference. The original-only audit checks the successor and exact
historical source inputs while retaining those unresolved fields.

## ETEX release: rejected (#362)

The unchanged #323 instrument is **REJECTED** for ETEX-MINI-013. The
[admission record](corpus-stochastic-admission-etex-11.2-v1.json) lists every random
draw in the pinned source and says whether this configuration reaches it, whether it
changes the result and whether it follows the identity.

One draw fails. `releaseparticles` draws the release height with `ran1` and a local
seed that is always -7 (`initialise_mod.f90:110` and `:270`). The ETEX release extends
from 5 m to 15 m, so this draw sets the release heights. The instrument offsets only the
`ran3` seeds. All identities therefore share one release height sample, and only the
turbulence differs between them. The draws for x, y and the uncertainty class use the
same fixed seed but have no effect: the release is a point in the horizontal, and there
is only one class.

The campaign ran the original with the corrected #392 configuration (340 kg, 10,000
particles) and the checked-in ERA5 weather, each run in a fresh directory:

| Criterion | Runs | Result |
| --- | --- | --- |
| Pristine repeats are identical | 5 | passed |
| Instrument without an identity equals pristine | 1 | passed |
| Equal identities repeat | identity 3, five runs | passed |
| Identities give distinct output | default and 1-10 | passed |
| Invalid spellings stop before the first draw | 10 | passed |
| Every effective random draw follows the identity | `LTURBULENCE=0`: pristine, default and 1-10 | **failed**: all 12 outputs are identical |

The last series is a control. Without turbulence, the release position is the only
remaining random input. The final heights also keep the order of the fixed `ran1` draws
within each release step.

The original resolved the release window to 0-42,300 s (16:00 to 03:45 UTC) in 48 steps
of 900 s. The first and the last step release half of the regular amount.

"Identical" means equal native values; only the NetCDF `history` attribute is excluded,
as in #323. The [report](../fixtures/corpus/proofs/etex-seed-qualification-v1/report.json)
binds the archive with the #53 receipts, logs, resolved options, native output and decoded
summaries. The particle files are not in the archive. The receipts hold their hashes, and
their exact values are bound by the NetCDF inventory.

This decision stays valid for the #323 instrument. Version 2 of the instrument (next
section) also controls the release draws. This result does not affect the point releases
above and makes no statement about statistical independence.

```bash
python scripts/etex/seed_qualification.py verify
python scripts/etex/seed_qualification.py require-admitted   # fails: REJECTED
```

## ETEX release: admitted with version 2 (#444)

Version 2 of the instrument is **ADMITTED** for ETEX-MINI-013. It also offsets the `ran1`
seed of the release positions
([contract and patch](oracle-stochastic-identity-11.2.md#version-2-release-seed-444)).
The [admission record](corpus-stochastic-admission-etex-11.2-v2.json) binds the exact
options, weather, instrument, identities and every random draw of the pinned source. The
seed was the only uncontrolled draw that changed the result.

The campaign has 54 successful original runs, each in a fresh directory, and 10 rejected
ones ([report](../fixtures/corpus/proofs/etex-seed-qualification-v2/report.json)). ETEX uses the corrected #392 configuration (340 kg, 10,000 particles) and the
checked-in ERA5 weather.

| Criterion | ETEX-MINI-013 | WIND-UNI-002 |
| --- | --- | --- |
| Pristine repeats are identical (5 runs) | passed | passed |
| Instrument without an identity equals pristine | passed | passed |
| Identity 3 repeats (5 runs) | passed | passed |
| Default and identities 1-10 give distinct output | passed | passed |
| Identity 3 of version 1 and version 2 are identical | not applicable | passed |
| Invalid spellings stop before the first draw (10 runs) | passed | not run |

The last comparison shows that the patch leaves the other draws alone: a point release has
no random position, so both versions must give the same realization.

A second ETEX series sets `LTURBULENCE=0`, so that the release position is the only random
input. The default equals pristine, and the identities 1-10 now differ. In each run the
final heights keep the order of the `ran1` draws of the seed -(7+S) within every release
step, and of none of the other ten seeds. The old instrument still gives the pristine
result there, so this control would reject it again.

What the admission says, and what it does not say:

- **Repeatability:** equal identities give equal native values. Only the NetCDF `history`
  attribute is excluded, as in #323.
- **Distinct realizations:** the executed identities 1-10 and the default differ. The seed
  mapping covers 1-80; the identities 11-80 were not executed.
- **Statistical independence:** not demonstrated. The same holds for an adequate ensemble
  size.

#363 generated the original reference
[ETEX-MINI-013-FP112](corpus-reference-11.2.md#etex-mini-013-fp112-363) with version 2.
Every seeded ETEX original must pass this gate first:

```bash
python scripts/etex/seed_qualification.py verify --instrument-version 2
python scripts/etex/seed_qualification.py require-admitted --instrument-version 2 --identity 1
```

Without `--instrument-version 2` the gate checks the rejected version 1 and fails.

The campaign needs Docker and the active original build:

```bash
python scripts/oracle_ci_images.py fortran --status-output target/etex/build.json
python scripts/etex/seed_qualification.py run --instrument-version 2 --jobs 8 \
    --build-status target/etex/build.json --work target/etex/seed-qualification \
    --output target/etex/seed-qualification-proof
```

## Original execution and #326 handoff

The [reference handoff](corpus-reference-11.2-v1.json) links the seven
versioned successors and the per-realization [campaign report](../fixtures/corpus/proofs/corpus-stochastic-11.2-v1/report.json).
For every case, the finite campaign includes one pristine control,
one seedable default control, identities 1-10 and five total
seed-1 processes, each in a fresh directory. Compare the default to
pristine and same-identity repetitions logically using #323's
NetCDF history-only exclusion. Distinct concentration-file hash sets
demonstrate distinct observed realizations for six cases. PBL-NEUTRAL-005
has six distinct concentration hash sets across default and ten identities.
For colliding groups (1/3/9/10, 5/7 and 6/8), pairwise native NetCDF logical
contents are distinct under the same exact history exclusion. The full
logical output therefore distinguishes all eleven realizations. Seed count and numeric
identity do not establish statistical independence or justify pairing
with Philox.

The campaign lists each exact shared directory relative to
FLEXPART_DATA_ROOT, archived #53 receipt hash, native file inventory and
decoded summary hash. It binds the common #318 pristine build and
separate #323 instrument build receipts. The shared run contains
the original resolved options, raw outputs, decoder result, runtime
profile, stochastic seed receipt and full execution log. Native
outputs and shared weather are mandatory for integrity verification.
The original execution role has VERIFIED attribution. A paired
manifest remains PARTIAL because candidate execution is absent.

#326 receives these original-only references, the unresolved
input-equivalence fields, and the common execution profile and
stochastic strategy. Existing metric/threshold contracts are unchanged.
The paired gate must obtain its own required candidate/device and input
equivalence evidence. No scientific verdict is established here.

## Reproduction

From the repository root with FLEXPART_DATA_ROOT configured:

~~~bash
python scripts/corpus/audit_corpus_inputs.py --reference-successor WIND-UNI-002-FP112
bash scripts/run-corpus.sh oracle WIND-UNI-002
bash scripts/run-corpus.sh oracle WIND-UNI-002-FP112 --seedable-mode default
bash scripts/run-corpus.sh oracle WIND-UNI-002-FP112 --seedable-mode identity 1
bash scripts/run-corpus.sh oracle WIND-UNI-002-FP112 --seedable-mode reject 81
python scripts/check_corpus_stochastic_11_2.py
python scripts/test_check_corpus_stochastic_11_2.py
python scripts/reference_inventory.py
~~~

Use the case-specific predecessor for pristine controls and the
registered successor for the remaining controls. The verifier
uses the common shared cache, checks native and decoded bytes and
retained #53 receipts, and verifies the finite case/identity set.
An absent profile, admission, identity, raw/decoded artifact, wrong
reference or reused output directory cannot qualify.

The original instrument rejected identity 81 before the initial-state
marker. A successor invocation missing the explicit seed mode failed
without a successful manifest. The captured negative controls are in
[controls](../fixtures/corpus/proofs/corpus-stochastic-11.2-v1/controls/).
