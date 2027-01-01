# Hindsight tail correction (#825, part A)

The [initial registration](execution-grouping-825-registration.md) specified
ascending actual work as the padded-work minimum. A final partial group makes
that claim incorrect. For example, with width two and workloads 4, 8 and 20,
ascending order costs `2 * (8 + 20) = 56`. Descending order costs
`2 * (20 + 4) = 48`. With work sorted from largest to smallest, at most
`k * width` lanes can occupy the first `k` groups in any arrangement. The
`(k * width + 1)`th largest lane therefore gives a lower bound on the next
largest group maximum. Descending order attains these bounds simultaneously.

Use descending actual work with ascending ID ties as the hindsight lower
bound on padded slots and upper bound on the useful lane fraction. Keep
ascending actual work as a separately labeled hindsight comparator. Score
both at every interval. This amendment follows the first pass of the
registered analyzer and precedes calculation of the corrected bound. All
predictor orders, input populations, cadences and metrics keep their
registered definitions.
