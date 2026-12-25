// Exact sums of non-negative binary32 masses in kilograms (#505). This file has no entry
// point; ledger.rs prepends it to the three passes of the forward mass audit.
//
// Why not binary32: the closure test allows 1e-4 of one transfer. In a stock of 10,000 kg
// neighbouring binary32 values are 1e-3 kg apart, so even a perfectly rounded stock cannot
// show that one particle of 0.1 kg left. Error-free binary32 additions are no way out,
// because WGSL lets a compiler reassociate them. Integer addition is exact in every order.
//
// Format: a sum is the integer sum(digit[i] * 2^(24 i)) in units of 2^-149 kg, the smallest
// binary32 value. Every finite binary32 mass is an integer in this unit.
// - Scale and range: 13 digits hold 312 bits. 2^32 masses below 2^128 kg need 309 bits.
// - Overflow: a stored digit is below 2^24. A mass adds less than 2^24 to a digit, and so
//   does a stored sum. So MAX_TERMS = 256 terms and one carry stay below 2^32.
const DIGITS: u32 = 13u;
const DIGIT_BITS: u32 = 24u;
const DIGIT_MASK: u32 = 0xffffffu;
const MAX_TERMS: u32 = 256u;
const SPECIES: u32 = 4u;
// Order of the quantities that the reduction observes in the particle population after a step.
// ARRIVED is the mass that the release of the step left in its slots. The booked release is not
// observed: the release producer supplies it (forward_mass_ledger.wgsl).
const ARRIVED: u32 = 0u;
const HORIZONTAL_EXIT: u32 = 1u;
const AIRBORNE: u32 = 2u;
const SUMS: u32 = 12u;
const SUM_DIGITS: u32 = 156u;
const NO_FAULT: u32 = 0xffffffffu;

// Sums of one part of the population, and its lowest fault as slot * 4 + species.
struct PartialSums { fault: u32, digits: array<u32, 156> };

fn first_digit(quantity: u32, species: u32) -> u32 {
    return (quantity * SPECIES + species) * DIGITS;
}
