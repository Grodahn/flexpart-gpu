# FLEXPART 11.2 stochastic identity qualification (#323)

Reference: pristine v11.2 at d511c8cf8877a7fd1e57c48308706d0930687a62.
The [11.2 pin](../reference/flexpart-11.2.json) and #318 shared cache define
the single-thread profile, image, compiler, flags and library identities.

## Source decision

The source crosswalk was re-derived from the verified clean 11.2 checkout.
The relevant routines retain the following initialization and consumption
structure.

| Source in the pinned 11.2 tree | State or call |
| --- | --- |
| src/random_mod.f90:9–50 | Allocates per-thread, zero-based Fortran default-integer arrays iseed1, iseed2, ran1 shuffle state, ran3 table/flag/indices and gasdev cache. Seeds are -7-i and -88-i; initialization flags and Gaussian caches start at zero. |
| src/FLEXPART.f90:154–234 | Initializing routine sets idummy=-320, allocates RNG arrays and fills rannumb using gasdev1 on thread 0. No wall-clock, release or particle identity enters these seeds. |
| src/random_mod.f90:61–90 | Park–Miller ran1 and Bays–Durham shuffle for release-position and class draws. |
| src/random_mod.f90:92–135 | Box–Muller gasdev over ran3 with a per-thread Gaussian cache; gasdev1 supplies two values during the precompute. |
| src/random_mod.f90:138–182 | ran3 subtractive generator with mbig=1000000000, mseed=161803398 and 55 table slots. A negative idum or unset flag reinitializes the thread's table and sets idum=1; each draw advances the two table indices and updates the selected slot. iseed1 and iseed2 are seed variables over the same per-thread table, not simultaneously independent engine instances. |
| src/initialise_mod.f90:231–270, 508–621, 1096–1184, 1403–1870; src/initdomain_mod.f90:756–888 | Hard-coded ran1 idummies for release and domain initialization. The prescribed release is a single point with zero spatial extent and one uncertainty class. Domain fill is off. |
| src/initialise_mod.f90:707, 779–789, 847–874; src/advance_mod.f90:160 | Select nrand through ran3(iseed1, thread) and consume precomputed Gaussian values for initialization, transport and turbulence. |
| src/turbulence_mod.f90:67–150, 206–259 | Gaussian table consumers for horizontal, vertical and mesoscale turbulent velocities. |
| src/cbl_mod.f90:282, 315, 323, 401–407 | Skewed CBL table draws and direct ran3/gasdev through the passed seed state. CBLFLAG=0 in the experiment. |
| src/conv_mod.f90:857 | ran3(iseed2(ithread-1), ithread-1) for redistribution. LCONVECTION=0 in the experiment. |
| src/netcdf_output_mod.f90:2423–2516, 2563–2931 | Restart/domain-input pathways use fixed ran1 idummies for uncertainty classes. Restart files do not persist the RNG table, indices and caches. IPIN=0 is required here. |
| src/timemanager_mod.f90:754 | Deallocates RNG state. |

The full source search for seed/state variables, RNG routine calls and interfaces
found no random_seed/random_init/random_number intrinsic, command argument,
environment-variable seed lookup or seed field in readoptions_mod.f90's
COMMAND namelist. The release-specific inputs do not specify an RNG seed.
OpenMP assignment affects which per-thread state is consumed; the frozen
eight-setting profile restricts execution to thread 0. Varying scheduling or
thread count does not identify a requested realization.

The native decision is therefore **unavailable**. The pristine executable is
the normative original. Its externally requested seed identity is unavailable.
The source exposes the hard-coded internal initialization above.

## Seedable validation instrument

The versioned [11.2 identity contract](../reference/oracle-stochastic-identity-11.2-v1.json)
and [11.2 patch](../reference/flexpart-11.2-seedable.patch) qualify a separate
instrument for the fresh, point-release WIND-UNI-002 path. The exact case
manifest and normalized Fortran fixture file hashes are checked against the
contract before the instrument can be built or used. Offset S maps
the three initial values to -(7+S), -(88+S), -(320+S) for thread zero.
Absent environment variable means default S=0. Empty values are rejected.

The new finite domain is 1 through 80, including the prescribed ten
identities. The deliberately bounded domain keeps the three seed ranges
disjoint including default (magnitudes 7–87, 88–168, 320–400), avoids
the signed-MOD and modulus-period ambiguity of an arbitrarily large offset,
and stays far inside the initialized integer table's domain. It differs
from the historical 11.1 allowed range. Reusing the #50 exact integer
ran3 initialization replica with the newly inspected 11.2 algorithm proves
243 pairwise distinct warmed-up tables over this finite domain. This is
a basis for distinct initial states, not proof of disjoint trajectories,
statistical independence or an adequate ensemble size. The precompute and
index seed both reset the same thread-0 table at their first use. The
ran1 seed is unchanged and the point release has no stochastic displacement.
A release with a vertical or horizontal extent does not meet this condition;
[#362 rejects the instrument for the ETEX release](corpus-stochastic-11.2.md#etex-release-rejected-362).
[Version 2](#version-2-release-seed-444) controls that draw.

The patch was reconstructed from the pinned 11.2 source and reviewed line
by line. Only the parser, two existing seed assignments, the idummy
initialization adjustment and an initial-state stdout marker are changed.
The marker observes the three applied values before the first Gaussian draw.
RNG functions, distributions, call order, release and transport equations,
OpenMP settings and candidate Philox are unchanged.

The pristine cache stays read-only. The seedable builder archives the exact
pinned source into container scratch, verifies the patch applies, hashes
all source files before/after, copies the qualified cache's object/module
set and recompiles the two modified translation units with their original
recorded compiler commands. It generates FLEXPART_build.f90 with the
original make target and links using the exact pristine link command.
The separate cache namespace binds the parent build SHA-256, reference,
patch, contract, compiler commands and builder identity. The build reuses
all object/module hashes except FLEXPART.o, random_mod.o and random_mod.mod.
Linked library hashes match. The instrument executable differs from the
pristine executable and the pristine checkout stays clean. Each required
run observes and verifies the applied state, and hashes its own raw/decoded
output, runtime, logs and build identity.

## Version 2: release seed (#444)

Version 2 has its own [contract](../reference/oracle-stochastic-identity-11.2-v2.json) and
[patch](../reference/flexpart-11.2-seedable-v2.patch). The patch is the unchanged version 1
patch plus one change in `initialise_mod.f90`: the first call of `releaseparticles`
subtracts S from its saved local seed -7 and prints the applied value. The seed is set
before the first draw. No draw is added, removed or moved, and the distributions, the
release and all other `ran1` users (domain filling, restart) stay as they are.

| State | Generator | Version 1 | Version 2 |
| --- | --- | --- | --- |
| `iseed1` | `ran3` | -(7+S) | -(7+S) |
| `iseed2` | `ran3` | -(88+S) | -(88+S) |
| `rannumb` table | `ran3` | -(320+S) | -(320+S) |
| `releaseparticles` | `ran1` | -7 | -(7+S) |

`ran1` and `ran3` are different generators with separate tables, so the equal numbers in
the first and the last row do not couple them. The mapping is injective for S = 0-80. In
addition, the 81 `ran1` streams share no generator state within 40,000 draws, which is the
number that ETEX-MINI-013 uses (`release_state_proof`). This is a statement about distinct
streams, not about statistical independence.

A run must print `VALIDATION_RNG_RELEASE_STATE` exactly once with the expected seed.
Output of version 1 therefore cannot pass as version 2. Version 1 stays the default of all
functions; its contract, patch, receipts and admissions are unchanged and stay valid for
the point releases. Version 2 is admitted for
[ETEX-MINI-013](corpus-stochastic-11.2.md#etex-release-admitted-with-version-2-444).

## Experiment results

The final [report](../fixtures/corpus/proofs/flexpart-11.2-stochastic-v1/report.json)
contains 25 successful original-executable receipts, raw artifact inventories,
decoded numeric difference details and ten rejection receipts. The
[native NetCDF inventory](../fixtures/corpus/proofs/flexpart-11.2-stochastic-v1/native-netcdf.json)
independently records native dimensions, attribute bytes and exact variable
data hashes using the image's NetCDF C library. Full raw/decoded outputs,
logs and source/build receipts are retained under the shared
FLEXPART_DATA_ROOT/Target/corpus/oracle-releases/ directory at the paths
listed in the report.

| Experiment | Observation |
| --- | --- |
| ADV-ANA-001 pristine, 5 | Concentration grids, binary headers and all other non-NetCDF native files byte-identical; decoded values identical. |
| WIND-UNI-002 pristine, 5 | Same result, with turbulence enabled and no exposed seed control. |
| Seedable default vs pristine WIND-UNI-002 | Same logical output values and binary concentration files. |
| Seedable requested identity 3, 5 | Same logical output values and binary concentration files. |
| Seedable identities 1–10 | All ten concentration-grid hash sets are distinct from each other and default; observed internal seeds match the mapping. |
| Invalid requests | 0, 81, abc, 01, leading/trailing whitespace, empty string, -1, +1 and 1000000001 all stop the original process with exit 1 before the state marker. |

Repeated runs differ bytewise in partoutput_20240101000000_init.nc and
totals.nc. The logical NetCDF contents are identical except for the global
history attribute which embeds time, user and container hostname
(src/netcdf_output_mod.f90:183–192; src/totals_mod.f90:83,136).
Decoded JSON consequently differs in the corresponding raw_sha256 fields.
The audit records exactly these differences and compares the remainder of
the decoded values and the complete NetCDF logical metadata and variable
hashes. It applies no numerical tolerance or scientific threshold.

## Reproduction and handoff

The same shared root as #318 is required. Each invocation creates a distinct
run directory and records it in the transcript. The commands below reproduce
the finite qualification experiment from a new worktree.

~~~bash
mkdir -p target/issue-323
run() {
    local label="$1"
    shift
    bash scripts/run-corpus.sh oracle "$@" > "target/issue-323/$label.log" 2>&1
}
set -e
for case in ADV-ANA-001 WIND-UNI-002; do
    for rep in 1 2 3 4 5; do
        run "$case-$rep" "$case"
    done
done
run seed-default WIND-UNI-002 --seedable-mode default
for seed in 1 2 3 4 5 6 7 8 9 10; do
    run "seed-$seed-1" WIND-UNI-002 --seedable-mode identity "$seed"
done
for rep in 2 3 4 5; do
    run "seed-3-$rep" WIND-UNI-002 --seedable-mode identity 3
done
i=0
for invalid in 0 81 abc 01 " 1" "1 " "" -1 +1 1000000001; do
    i=$((i+1))
    run "reject-$i" WIND-UNI-002 --seedable-mode reject "$invalid"
done
python scripts/audit_oracle_stochastic_11_2.py --logs target/issue-323 \
    --output target/issue-323/report.json
~~~

The explicit rejection mode is a qualification negative control and writes
a rejection receipt, never a successful run manifest. Normal requested-identity
mode rejects invalid or missing IDs on the host and requires the original
process's matching state marker.

- **#324 / #335:** use the unchanged 11.2 pristine path for default original
  references. For stochastic cases adopt the new profile and strategy in
  the successor case identities and preserve original case JSON and inputs.
  WIND-UNI-002 is ready for the seedable execution path. For other synthetic wind/PBL/deposition cases, validate their
  point-release, fresh-run and physics options against this instrument
  envelope and admit them explicitly before requesting seeded execution.
  Their actual reference runs and evidence remain #324/#335 work. A requested
  seed for any unadmitted case fails. REPEAT-009 remains the candidate-only
  Philox repeatability case; the two original baselines in this report
  replace the historical 11.1 observation for discussion of 11.2.
- **#57:** consume contract strategy flexpart-11.2-validation-seed-offset v1,
  the explicit default/identity mode and integer IDs 1–80. Call the qualified
  case runner with that mode and require distinct non-overwriting run
  directories, a constant verified build/profile, raw/decoded hashes and
  each matching stochastic_identity.json. The receipt binds the applied
  state, requested seed spelling, patch, contract and instrument build hashes
  in both the execution and oracle summary. The qualified pristine executable
  is separate. The audit's run_receipt and instrument cache verification
  functions provide the per-run checks. Manifest-driven ensemble orchestration,
  completeness and indexing are in [oracle ensembles](oracle-ensembles.md).
  Additional case eligibility is downstream.
- **#58:** use verified per-realization receipts and exact case inputs,
  not numeric seed equality across RNG namespaces. Repetitions of a given
  identity and the five pristine stochastic repetitions measure repeatability;
  they do not increase the number of distinct requested realizations.
  Aggregate unpaired candidate and original RNG namespaces unless a separate
  statistical design justifies pairing. Statistical adequacy and uncertainty
  remain unqualified by this experiment.

Evidence level is original execution and initialization identity. No statistical
independence claim, distributional threshold, or scientific candidate parity
verdict is established.
