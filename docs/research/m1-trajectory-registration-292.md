# Independent ERA5 trajectory precision registration — preparation (#292)

**DRAFT / BLOCKED — not an executable preregistration.** No new paired
trajectory was executed or inspected. This slice is based on main
`c434d7a8971d8a221e10a20d5176f9495d56a7ef`, the merged [#204 precision decision][precision] and
[#291 resolved audit][audit]. The [machine-readable draft][draft] is an
inventory of proposed cases and unresolved values, not a #51 manifest,
new acceptance schema, or executable scientific gate. Do not feed it to
a trajectory runner. #277 and #288 remain immutable.

## 1. Minimal prospective experiment

Reuse only the already admitted 21:00, 00:00 and 03:00 UTC complete reader
envelopes of 23–24 October 1994 (hashes in the draft; full lineage in
[#277 preflight][preflight]). Verify the actual external bytes and
pressure/interface-motion/surface/flux lineage again at admission.
The six native snapshots mentioned in #263 do not imply six admitted
complete reader envelopes. No 24/48-hour case or new data acquisition is
part of this slice. All proposed cases start within the 21/00 pair and end
strictly before 03:00; the terminal sample must have a valid bracket.
Old-pair endpoint and strict-right current at midnight are distinct.
The shared target must be independently initialized on both paths from
the same initial 21 UTC member, not supplied from a candidate result.

Use four independent point locations, with binary-exact geographic
coordinates chosen before any paired outcome, and keep the already
demonstrated passive 16 × 1 kg release, one species, deterministic
forward mode and 900 s sync. These are separate runs, not a multi-release
claim. Identical particles within each release test lane/ledger consistency,
not independent atmospheric realizations. Keep 1800 s native checkpoints
and observe every internal predictor/corrector.

| Proposed ID suffix | Longitude, latitude | AGL | UTC start | Duration / steps | Purpose |
| --- | --- | ---: | --- | --- | --- |
| A | -1.375, 47.625 | 10 m | 23 Oct 22:00 | 1 h / 4 | Independent near-ground PBL case |
| B | 2.125, 48.375 | 500 m | 23 Oct 21:30 | 4 h / 16 | Longer run, midnight rotation |
| C | 4.875, 46.875 | 3000 m | 23 Oct 23:30 | 2 h / 8 | Mid-level geometry and metric |
| D | 6.125, 49.625 | 8500 m | 23 Oct 22:00 | 3 h / 12 | Higher AGL, accumulated rounding |

Locations, heights and time windows are proposed, not verified to have
contrasting winds, terrain, gradients, valid fate or admissible PBL routes.
Do not claim these properties from coordinates. No case is admitted yet.
Before sealing: screen immutable source/prepared fields, not paired
trajectory outcomes. For each candidate record wind magnitude range, signed
W range, terrain spread, bounded spatial gradients and PBL route eligibility
on its declared support. Retain the screening method and all candidate
results, including rejected locations. Select a small subset covering
contrasting winds/gradients and at least one provable internal-cell
transition. If these four fail coverage, explicitly version replacements
before any paired run, using the same field-only selection policy.
Classify weak/strong from disjoint lower/upper quartiles of the screened
field-only candidate statistics (record exact population and tie rule);
if the classes overlap or lack sufficient support, do not claim contrast.

An optional matched D600 changes only sync to 600 s (18 steps); first
verify the original full-sync/operator route, candidate support and
checkpoint alignment. No altered step semantics or fallback.
Crossing/noncrossing controls need independent admission of the exact
action and predicate. A continuous internal cell carry is not a physical
exit. The known ground reflection versus clamp difference is not an
admitted fate case. Existing #198 ordinary upper placement evidence does
not automatically admit it on the new real-data path. A separate bounded
control using the admitted exact regional exit or upper action, if proven
by its owner, must include noncrossing comparison and exact fate, ledger
and status expectations; otherwise report that coverage BLOCKED rather
than invent coordinates, forcing, or a new boundary rule.

## 2. Support and independent inputs

Use #293/#294's support and transformation method, not their future
conclusion for the frozen #277 points. New cases require their own closed
support: both paths' complete reachable predictor/corrector tubes, all
interpolation corners, native centers/interfaces, vertical remap and W-slope
neighbors, terrain and ancillary inputs, and all member pairs. Determine
this before the paired trajectory using conservative field-only maximum
displacements, a tighter independently proven tube, or the full admitted
regional grid and vertical support if cheaper. Start with a conservative
envelope; any shrinkage needs proof that the possible states and stencil
dependencies remain inside it. A tube derived only from observed paired
trajectories is circular. Missing coverage or an unproved event band
blocks admission. No forced zero W or source substitution.

Use the canonical #51 case schema, #52 field IDs/aggregation, #53 hash
helpers, and #291's resolved audit methodology. The current #291 audit
is explicitly frozen-case-specific: extend/hand off its evidence mapping
through a separate bounded owner if needed, not a bypass or a synthetic
equivalence report. Require verified source/member identities, actual
grid/vertical/transform/release/operator semantics and INPUT_EQUIVALENT
for each prospective case. Distinguish pre-execution configuration and
independent forcing proofs from verification of consumed inputs after
execution. A later receipt can bind actual inputs but must not change
registered scientific limits. #108 owns generic cross-workflow binding.

## 3. Precision budget construction

The fixed-scale Scenario 8 limits in #204 cannot be copied to stage-local
latitude X. Use normalized grid X/Y and AGL Z in a fixed local physical
metric (diagonal scaling by the reference cell widths at a declared
latitude and 1 m/m); all derivative constants below refer to that norm.
Report physical differences at the original latitude separately. Let
h > 0 be the fixed sync, w0 and w1 the common ideal current and endpoint
wind fields (m/s), and M(q) the regional grid-to-fixed-metric velocity
mapping with X proportional to sec(latitude(q_y)), constant Y and
identity Z. Use actual repository constants and units, not an approximate
geodesy library as the numerical oracle. In the admitted no-action region
the real-arithmetic ideal maps are

    P(q) = q + h M(q) w0(q)
    F(q) = P(q) + (h/2) M(P(q)) [w1(P(q)) - w0(q)].

This describes stage-local X, and the equivalent ideal Y/Z mean-wind
form; bound their different implemented operation orders independently.
Before execution obtain finite bounds in the same fixed metric:
Mmax = sup ||M||, LM = Lipschitz bound of M, W0 = sup ||w0||,
L0,L1 = spatial Lipschitz bounds for the two stage fields, and
D = bound on ||w1(p)-w0(q)|| for all admitted q,p (sum of absolute
wind maxima is a conservative fallback). In particular the derivative
of sec(phi) is sec(phi) tan(phi), times the coordinate-to-radian
conversion; include both the predictor and corrector latitude factors.
For common ideal interior maps:

    LP = 1 + h (Mmax L0 + LM W0)
    A  = 1 + (h/2) (Mmax L1 + LM D)
    C  = (h/2) Mmax L0
    K  = A LP + C

This follows by subtracting the predictor maps, then the corrector maps
with separate perturbations in p and q. With total certified paired
predictor defect bP and corrector-only defect bC relative to those ideal
maps (including candidate AND oracle numerical defects),

    E_pred <= LP E_n + bP
    E_(n+1) <= A E_pred + C E_n + bC
              = K E_n + A bP + bC.

Do not count the propagated predictor defect twice. E0 comes from the
independently normalized release encoding, including Fortran release
casts. Bounds must cover the full admitted tube, not only a frozen
point. For componentwise gates use certified per-axis interval budgets
or conservative norm-to-component bounds with explicit scaling. Derive
signed stage-local residual checks from the actual operation graph as
supplementary attribution, not from observed wind differences used to
select acceptance limits.

Populate bP,bC using a recorded interval/error ledger for each
implementation:
- source and prepared-field differences, including geometry and W-slope
  effects, bounded independently of trajectories;
- same-point wind sampler arithmetic and PBL/ordinary branch mapping;
- sampler-coordinate quantization multiplied by certified local field
  gradients; continuity or both stencils at cell/level faces;
- multiplication, subtraction, addition, cast, division, cosine
  approximation, contraction and split carry bounds for admitted operand
  ranges; use enclosing binary32 spacings as in #204, not a generic
  relative error near zero;
- fixed metric conversion, and the actual stage Y-dependent X scale,
  including input-coordinate and polynomial error.

For multilinear fields, derivative bounds can be obtained from maxima
of adjacent-node differences divided by the actual cell/level spacing,
with interpolation weights nonnegative and summing to one. Use both
members' maxima and account for noncommuting operation orders separately;
this argument is for the common ideal linear field, not evidence that
the implementation or prepared fields are equivalent. A PBL branch,
discontinuous boundary action, unsupported extrapolation or nonfinite
arithmetic outside the proved envelope cannot use this interior bound.
Do not assume the standard fixed-metric Heun coefficient for X.
If branch changes do not share the proved ideal field, block or obtain
a separate finite mapping. For admitted fate cases use the owning exact
predicate/action contract and derive any post-placement bound separately.

No numerical bP,bC,L0,L1,LM,W0,D or cumulative limit is asserted here:
the required new-case prepared-field and geometry evidence is missing.
Compute finite budgets for every step and phase, round conservative
bounds upward, freeze the inputs and code/review evidence before scoring.
Do not extrapolate #288's four observed steps or fit limits to its
observed residuals. Do not treat the eight isolated #281 queries as
a regional gradient or sampler bound.

## 4. Scientific relevance and scoring (proposal for review)

A numerical parity budget should be much smaller than the spatial
features represented by the discrete forcing, rather than a fraction
of the absolute longitude or AGL coordinate. As a *proposed*, independently
chosen design ceiling, use one thousandth of the minimum physical
horizontal cell width over the admitted tube, and one thousandth of
the minimum vertical target layer spacing used over that tube. Derive
case-specific metre and native-grid limits before sealing; these
dimensionless fractions are not approved thresholds, not a claim about
ERA5 observational accuracy, and not based on #288's residual.
The reviewer must justify the ceilings for the actual M1 transport-only
use and may choose stricter feature/event scales. A broad numerical
bound exceeding a relevance ceiling is insufficient evidence; require
an independent tighter proof or a supported narrower case.

Apply the smaller of the certified numerical budget and the approved
scientific ceiling at each predictor, corrected step and checkpoint.
Require all lanes, stages and cases, not a mean error pass. Preserve
signed east/north/vertical and native grid residuals; report horizontal
norm and vertical absolute max separately, and diagnostic mean/RMS,
signed bias and 3D norm. No relative position error near zero. Report
small vertical increment loss and signed drift, not only terminal error.
An output projection check uses the pinned writer's binary32 conversion
order, separate from internal f64-versus-split trajectory scoring.
Require identical admitted discrete fate, ordered stages and meteorological
brackets, and exact lane joins. Missing or unsupported inputs/bounds
BLOCKED; verified disagreement with a predeclared gate FAIL; malformed
identities/artifacts integrity failure. No skipped required case can pass.

Mass conservation per species and total uses the existing #38/#263
relative <= 1e-4 and scaled absolute small-transfer controls, explicit
exits and terminal inventory; no new mass tolerance or renormalization.
Same-build same-adapter repeat compares scientific fields excluding only
documented process-local IDs/wall time; record real hardware and software
WGSL separately. At least one genuine hardware GPU run required; software
WGSL supplements portability, not hardware evidence.

## 5. Handoff and seal checklist

Use the #280 clean pinned non-ETA, GCC 11.4, NetCDF, single-thread
original build/profile and its observation-only debugger/normal native
output cross-check. Record the exact new options, RELEASES/SPECIES,
AVAILABLE, compiler/build/input hashes, trace hooks and output decoder.
Reuse normal #270 forward driver / #273 deterministic mode / #286
StageLocalLatitude, ordinary run_timestep, resident release, wind queries,
guard/commit and ledger. The frozen #288 replay and #291 offline audit
are recipes, not general new-case executors. A separate execution issue
owns the narrow parameterization needed once the contract is sealed.

For each prospective case, freeze canonical #51 manifests, exact member
hashes and transformations, initial encoding, support and source receipts,
independent field/geometry/derivative bounds, per-stage arithmetic budget,
cumulative limits, approved relevance limits, exact fate rules, and the
scope/exclusions before paired execution. Include required raw/decoded
current/predictor/endpoint/corrector stages, wind bits, lane joins, query
coordinates and status, stage/member times, fate flags, per-step/terminal
ledger, native snapshots, comparison, #53 manifests, candidate executable
and shader identities, original clean-source/executable identity, adapter
and driver, and repeat receipts. Validate unique case/release IDs,
expected stage counts, exact bracket and timestep alignment, all finite
bounds, exact fate expectations and fail-closed missing prerequisites.
Negative controls must include duplicate case/lane, changed member/hash,
missing support/stage, nonfinite/absent budget, wrong units/datum,
unsupported crossing, mismatch and missing adapter. The later executor
must verify the reviewed immutable registration commit/digest and refuse
modified limits, including a report from a different case or run.

**Remaining blocking work:** #293/#294 must provide geometry and forcing
proofs; even after they close, extend their coverage to these new cases.
#292 still needs field screening, case-specific #52 preflight/independent
equivalence evidence, alternative sync/fate admission, actual finite
budgets and approved ceilings, and a reviewer-approved sealed manifest.
If a scientific or implementation prerequisite is needed, open a bounded
follow-up rather than altering the original acceptance contract. Do not
open the paired execution task as ready until the seal is complete.
#263, #277, #288 and #289 retain their existing scope.

Preparation verification: structural checks in the authoring session on
the proposed JSON (unique IDs, coverage and time-step/checkpoint alignment,
interior start positions, blocked/null state; five mutation checks) passed.
These are not a persisted executable acceptance test. No raw ERA5 files,
oracle build, GPU run or independent field bounds were available in this
session. No production code, existing fixture or threshold was modified.

[precision]: transport-precision-204.md
[audit]: m1-resolved-input-equivalence-291.md
[preflight]: ../../fixtures/etex/m1-oracle-preflight-v1.json
[draft]: m1-trajectory-registration-292-draft.json
