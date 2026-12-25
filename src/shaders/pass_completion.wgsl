// Completion counters of the passes of a forward step (#530). This file has no entry point;
// the hosts prepend it to every pass that counts and to the audit that checks.
//
// The counters follow the seven fatal words of the run status (`ResidentTransportStatus`).
// In each workgroup, one invocation adds one after its own work. Nothing clears a counter, so
// the audit compares it with the workgroups of the whole run. A pass that did not run, or ran
// with fewer workgroups, leaves the sum too small in this step and in every later one.
const PARTICLE_QUERY: u32 = 0u;
const FIRST_SAMPLE: u32 = 1u;
const PREDICTOR: u32 = 2u;
const SECOND_SAMPLE: u32 = 3u;
const CORRECTOR: u32 = 4u;
const GUARD: u32 = 5u;
const PARTIAL_SUMS: u32 = 6u;
const COMBINED_SUMS: u32 = 7u;
const COUNTED_PASSES: u32 = 8u;

fn completion_word(capacity: u32, counted: u32) -> u32 {
    return 6u * (capacity + 1u) + 1u + counted;
}
