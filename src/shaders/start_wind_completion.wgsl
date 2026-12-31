// Completion counter of the start-wind sample of the turbulence (#757).
//
// The host prepends this file to `shared_height_wind_sample.wgsl` in place of `pass_completion.wgsl`.
// The counters of the run belong to the two samples of the transport, and the mass audit expects
// their exact number. This sample therefore counts in its own status buffer, after its three regions.
const FIRST_SAMPLE: u32 = 0u;
// There is no second stage here.
const SECOND_SAMPLE: u32 = 0u;

fn completion_word(capacity: u32, counted: u32) -> u32 {
    return 3u * (capacity + 1u) + counted;
}
