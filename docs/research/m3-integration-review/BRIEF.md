# Brief for all four reviewers of the frozen M3 integration candidate

You are a fresh, independent, READ-ONLY reviewer. You did not write this code. Repository Grodahn/flexpart-gpu (`gh` always with `-R Grodahn/flexpart-gpu`, read commands only).

**Candidate:** read `candidate.json` in this folder. Review checkout: `D:/dev/worktree/flexpart-gpu/m3-review` (detached at the candidate; confirm `git rev-parse HEAD` first). Change set: `git diff <merge_base> <head>`; it contains M3 plus the merge of main. The part that main already has (`git diff <merge_base> <main_base>`) is accepted there; look at it only for interactions with M3.

**Not allowed:** edits, commits, pushes, comments, cargo builds or tests, any GPU use, Docker. Allowed: reading, git, grep, `gh` read commands, small Python scripts (scratch files only in the folder named in your prompt). Do not read other reviewers' reports.

**Read first:** `AGENTS.md`, `docs/GPU_CONTRACT.md`, `docs/research/m3-integration-status.md`, issue #807 (tracker: scope, open packages, gates), then the documents of the packages you inspect.

**Original:** FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, sources in `D:/dev/FLEXPART-GPU/Target/oracle-cache/sources/flexpart-11.2/src` (check HEAD). Check claims against the Fortran itself, not against citations.

**What is decided:** can this branch be merged into `main` as the current development state of M3? It is no scientific acceptance of M3. Work that #807 lists as OPEN, PARTIAL, BLOCKED or DEFERRED is not a defect, but a silent wrong result, a silent fallback, or a claim beyond the evidence is one.

Already known, do not report again unless you find something new about it: #625 E, #630 (several passes, step choice), #642, #643, #650 production release state, #739 (normal numbers not limited to 3 sigma, and the hosted research job that stays red), #757 (horizontal turbulence along the axes), #151 input equivalence, legacy timestep callers (#520), runner duplicate (#758), backward driver on the legacy bracket, missing multi-cohort turbulence, pending MX150 runs of #746, one hardware adapter only, the #810 performance failure, R822-1 (the #625 D test writes its own evidence format without `hanna_params.wgsl` in the hashes).

**Severity**
- BLOCKER: scientific error, lost work or mass, unsafe GPU execution, silent fallback, invalid evidence, broken acceptance gate, or regression of an accepted capability.
- HIGH: concrete material production defect or missing required protection that must be fixed before the merge.
- MEDIUM: bounded defect or maintainability problem that does not invalidate current claims.
- LOW: minor improvement, documentation, cleanup.
Severity follows the admitted scope and the evidence, not the theoretical importance of the subsystem.

**Each finding:** unique ID with your prefix; severity; exact file and line range; affected production path; concrete defect or risk; evidence and reasoning that others can reproduce; FLEXPART routine or repository contract; consequence; smallest justified correction; required regression evidence; owning issue if one exists. Verify each finding in the code and try to refute it before you report it. No speculation, no style remarks, no unmeasured performance claims.

**End of report:** table of the areas you reviewed with depth (read completely / sampled / not read), limits, files you could not inspect, and your verdict: which findings must be fixed before the merge. Your last message is the deliverable and is kept unchanged in the record.
