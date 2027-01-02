//! First steps after a release above the mixing height, in both production drivers (#650). Required
//! adapter.
//!
//! The rows are those of `release-above-650-v1`. Its registration has the comparisons, the bounds and the
//! wrong rules, from before the first device value. Every particle starts with the state that
//! `init_particle` of the original left, and the steps take the numbers of the original. The release
//! kernel has its own tests in `release_turbulence_tests.rs`.
//!
//! **One registered comparison is not met:** the horizontal displacement of a step in the layer. The
//! original moves the particle with the pair that the step has made, the candidate with the pair from
//! before it, as in every step in the layer. The registered rule stays and its result is NOT MET. The
//! device record and the report of the fixture say so, and nobody has accepted it or taken it over yet.
//! The test also compares such a displacement with the pair before the step. That describes the candidate
//! and is no agreement with the original. When the order changes, the test fails.
//!
//! The backward driver has no production release with turbulence (#113), so its rows show the transport
//! of such a state only.

use super::*;

const INPUT: &str = include_str!("../../../fixtures/turbulence/release-above-650-v1/input.txt");

/// One case: two heights with six lanes each.
struct Case {
    name: &'static str,
    setting: Setting,
    tropopause_m: f32,
    weather: Vec<Weather>,
    /// Numbers of a height and a call.
    numbers: Vec<Vec<StepNumbers>>,
    /// Height of each lane, counted from zero.
    lanes: Vec<usize>,
}

impl Case {
    /// State of the original after a call, or after the release for call zero:
    /// `I|A case lane call z x y u v w sigw h icbt idt`.
    fn original(&self, lane: usize, call: usize) -> Original {
        let kind = if call == 0 { 'I' } else { 'A' };
        let prefix = format!("{kind} {} {} {call} ", self.name, lane + 1);
        let mut lines = RELEASE_ABOVE_ROWS
            .lines()
            .filter(|line| line.starts_with(&prefix));
        let words: Vec<&'static str> = lines.next().unwrap().split_whitespace().collect();
        assert!(lines.next().is_none() && words.len() == 14, "{prefix}");
        Original {
            place: Place {
                position: [number(words[5]), number(words[6]), number(words[4])],
                state: original_state(&words[7..10], words[12]),
            },
            next_sigw_m_s: number(words[10]),
        }
    }

    fn starts(&self, call: usize) -> Vec<Place> {
        let lanes = 0..self.lanes.len();
        lanes.map(|lane| self.original(lane, call).place).collect()
    }
}

fn read_cases() -> Vec<Case> {
    let mut input = Input(INPUT.split_whitespace().collect::<Vec<_>>().into_iter());
    let (cases, tape): (usize, usize) = (input.next(), input.next());
    let cases: Vec<_> = (0..cases).map(|_| read_case(&mut input, tape)).collect();
    assert!(cases.len() == 6 && input.0.next().is_none());
    cases
}

fn read_case(input: &mut Input, tape: usize) -> Case {
    let name = input.word();
    let (direction, interval_s) = (input.next(), input.next());
    let [calls, heights, lanes]: [usize; 3] = [input.next(), input.next(), input.next()];
    let tropopause_m = input.next();
    let setting = Setting {
        direction,
        interval_s,
        wind_m_s: [input.next(), input.next()],
        layer: [input.next(), input.next(), input.next()],
    };
    let weather = (0..calls)
        .map(|_| Weather {
            mixing_height_m: input.next(),
            wind_m_s: [input.next(); 2],
        })
        .collect();
    let mut row = || -> StepNumbers {
        let row: Vec<f32> = (0..tape).map(|_| input.next()).collect();
        row[..7].try_into().unwrap()
    };
    let numbers = (0..heights)
        .map(|_| (0..calls).map(|_| row()).collect())
        .collect();
    let lanes = (0..lanes)
        .map(|_| {
            let height: usize = input.next();
            let _start_m: f32 = input.next();
            let _release_numbers: [f32; 3] = [input.next(), input.next(), input.next()];
            height - 1
        })
        .collect();
    Case {
        name,
        setting,
        tropopause_m,
        weather,
        numbers,
        lanes,
    }
}

/// One run with the case as a whole from each of `released`, and then every interval from the state of the
/// original.
fn run_case(case: &Case, released: &[Vec<Place>], wrong: Wrong) -> Trajectories {
    let calls = case.weather.len();
    let steps: Vec<_> = (0..=released.len())
        .flat_map(|block| (0..calls).map(move |call| (block, call)))
        .map(|(block, call)| Step {
            weather: case.weather[call],
            tropopause: Some([[(case.tropopause_m, COMPLETE); COLUMNS]; 2]),
            starts: match released.get(block) {
                Some(released) => (call == 0).then(|| released.clone()),
                None => Some(case.starts(call)),
            },
            offset_s: (call == 0).then_some(0),
        })
        .collect();
    let numbers: Vec<_> = (0..calls)
        .flat_map(|call| case.lanes.iter().map(move |height| (*height, call)))
        .map(|(height, call)| case.numbers[height][call])
        .collect();
    run(&case.setting, &steps, &numbers, wrong).unwrap()
}

/// `windalign` of the original for the wind of the run.
fn turned(setting: &Setting, [along, across]: [f64; 2]) -> [f64; 2] {
    let [east, north] = setting.wind_m_s.map(f64::from);
    let speed = east.hypot(north);
    [
        (east * along - north * across) / speed,
        (north * along + east * across) / speed,
    ]
}

/// Steps of one comparison: how many are accepted or not, above the layer and in it, and the values.
#[derive(Default)]
struct Steps {
    above: [usize; 2],
    in_layer: [usize; 2],
    /// Steps in the layer whose horizontal displacement is that of the original.
    displaced_as_original: usize,
    /// Horizontal displacement of the steps in the layer as a velocity.
    displaced: [Vec<f64>; 2],
    /// Steps that only the height at their end rejects.
    only_end: usize,
    /// Height at the end above the start of the original, so that the bound of the displacement applies.
    end: [Vec<f64>; 2],
    /// Velocities along the ground, above the layer only.
    horizontal: [Vec<f64>; 2],
    vertical: [Vec<f64>; 2],
    state: [Vec<f64>; 2],
}

impl Steps {
    fn accepted(&self) -> [usize; 2] {
        [self.above[0], self.in_layer[0]]
    }

    fn rejected(&self) -> usize {
        self.above[1] + self.in_layer[1]
    }

    /// Registered rules `first_steps`, for all lanes and calls of a case, with the exception that the head
    /// of this file names.
    fn compare(&mut self, case: &Case, steps: &[[Vec<Particle>; 2]]) {
        assert_eq!(steps.len(), case.weather.len());
        for ((call, weather), ends) in case.weather.iter().enumerate().zip(steps) {
            for lane in 0..case.lanes.len() {
                let [from, to] = [call, call + 1].map(|call| case.original(lane, call));
                let [start, end] = ends.each_ref().map(|all| Place::of(&all[lane]));
                let original = movement(&from.place, &to.place, &case.setting);
                let candidate = movement(&start, &end, &case.setting);
                let state = |state: State| {
                    let [along, across, upwards] = state.velocity.map(f64::from);
                    [along, across, upwards * to.next_sigw_m_s]
                };
                let states = [state(to.place.state), state(end.state)];
                let is_above = from.place.is_above(weather.mixing_height_m);
                let is_accepted = if is_above {
                    is_step_accepted(candidate, original, [start.state, end.state])
                } else {
                    let is_close = |expected: [f64; 2]| {
                        (0..2).all(|k| is_equal(candidate[k], expected[k], HORIZONTAL_RULE))
                    };
                    let [along, across, _] = start.state.velocity.map(f64::from);
                    let pair = turned(&case.setting, [along, across]);
                    let [east, north] = case.setting.wind_m_s.map(f64::from);
                    self.displaced_as_original += usize::from(is_close([original[0], original[1]]));
                    is_close([east + pair[0], north + pair[1]])
                        && deviation(candidate[2], original[2]) <= 1.0
                        && end.state.sign == to.place.state.sign
                        && (0..3).all(|k| is_equal(states[1][k], states[0][k], HORIZONTAL_RULE))
                };
                let rise = [to.place, end].map(|place| place.position[2] - from.place.position[2]);
                let is_at_end = deviation(rise[1], rise[0]) <= 1.0;
                self.only_end += usize::from(is_accepted && !is_at_end);
                let is_accepted = is_accepted && is_at_end;
                let counts = if is_above {
                    &mut self.above
                } else {
                    &mut self.in_layer
                };
                counts[usize::from(!is_accepted)] += 1;
                for (index, movement) in [original, candidate].into_iter().enumerate() {
                    let along_ground = if is_above {
                        &mut self.horizontal
                    } else {
                        &mut self.displaced
                    };
                    along_ground[index].extend(&movement[..2]);
                    self.end[index].push(rise[index]);
                    self.vertical[index].push(movement[2]);
                    self.state[index].extend(states[index]);
                }
            }
        }
    }
}

/// The starts with a pair that the release turned to the axes of the grid: a wrong rule of the registration.
fn in_grid_axes(case: &Case) -> Vec<Place> {
    let mut starts = case.starts(0);
    for start in &mut starts {
        let [along, across, _] = start.state.velocity.map(f64::from);
        let pair = turned(&case.setting, [along, across]);
        start.state.velocity[..2].copy_from_slice(&pair.map(|value| value as f32));
    }
    starts
}

/// The same steps with every particle 1 m higher at the start and at the end: the same displacements at a
/// wrong height.
fn shifted(steps: &[[Vec<Particle>; 2]]) -> Vec<[Vec<Particle>; 2]> {
    let mut steps = steps.to_vec();
    for particle in steps.iter_mut().flatten().flatten() {
        particle.pos_z += 1.0;
    }
    steps
}

/// The registered comparison that the candidate does not meet, with both values of every step.
fn write_not_met(name: &str, steps: &Steps, adapter: &GpuAdapterEvidence) {
    let quantity = format!("{name}-horizontal-in-layer");
    let values = steps.displaced.clone();
    let evidence = rows_evidence("650", &quantity, INPUT, adapter, values, HORIZONTAL_RULE);
    evidence.validate().unwrap();
    assert!(evidence.require_paired_pass().is_err());
    let record = serde_json::json!({
        "status": "NOT_MET",
        "owner": "open",
        "rule": "registration.json, candidate_rules/first_steps: horizontal displacement in the layer as a velocity",
        "steps": steps.displaced[0].len() / 2,
        "accepted": steps.displaced_as_original,
        "original_m_s": steps.displaced[0],
        "candidate_m_s": steps.displaced[1],
        "evidence": evidence,
    });
    println!("ABOVE-LAYER-650-NOT-MET: {record}");
}

/// Every case as a whole from the release of the original, and every interval of it from the state that
/// the original had. The pair in grid axes runs along in each case, because a driver costs more than steps.
#[test]
fn test_release_above_the_layer_first_steps_match_original() {
    let mut whole = Steps::default();
    let mut intervals = Steps::default();
    let mut wrong_frame = Steps::default();
    let mut wrong_height = Steps::default();
    let mut adapter = None;
    for case in &read_cases() {
        let found = run_case(
            case,
            &[case.starts(0), in_grid_axes(case)],
            Wrong::default(),
        );
        wrong_height.compare(case, &shifted(&found.steps[..case.weather.len()]));
        let mut blocks = found.steps.chunks(case.weather.len());
        for steps in [&mut whole, &mut wrong_frame, &mut intervals] {
            steps.compare(case, blocks.next().unwrap());
        }
        println!(
            "RELEASE-ABOVE-650 {}: {:?} and {:?} steps above and in the layer accepted, {} and {} \
             rejected so far, kernels {}",
            case.name,
            whole.accepted(),
            intervals.accepted(),
            whole.rejected(),
            intervals.rejected(),
            found.kernels
        );
        adapter = Some(found.adapter);
    }
    assert_eq!([whole.rejected(), intervals.rejected()], [0; 2]);
    assert_eq!([whole.accepted(), intervals.accepted()], [[108, 144]; 2]);
    let displaced = [whole.displaced_as_original, intervals.displaced_as_original];
    println!(
        "RELEASE-ABOVE-650 NOT MET: {displaced:?} of 144 steps in the layer have the horizontal \
         displacement of the original"
    );
    assert_eq!(displaced, [0; 2]);
    let (rejected, only_end) = (wrong_height.rejected(), wrong_height.only_end);
    println!(
        "RELEASE-ABOVE-650 wrong height with the same displacement: {rejected} steps rejected, \
         {only_end} by the height at the end alone"
    );
    assert_eq!([rejected, only_end], [252; 2]);
    let [above, in_layer] = [wrong_frame.above[1], wrong_frame.in_layer[1]];
    println!(
        "RELEASE-ABOVE-650 wrong rule pair in grid axes: {above} and {in_layer} steps rejected"
    );
    // Above the layer nothing reads the pair. Each first step in it with a pair that is not zero differs.
    assert!(above == 0 && in_layer >= 60);

    let adapter = adapter.unwrap();
    for (name, steps) in [("whole", whole), ("interval", intervals)] {
        let write = |quantity: &str, values, policy| {
            let quantity = format!("{name}-{quantity}");
            write_rows("650", &quantity, INPUT, &adapter, values, policy);
        };
        write_not_met(name, &steps, &adapter);
        write("horizontal", steps.horizontal, HORIZONTAL_RULE);
        let policy = [DISPLACEMENT_M, DISPLACEMENT_RELATIVE];
        write("end-height", steps.end, policy);
        write("displacement", steps.vertical, policy);
        write("state", steps.state, HORIZONTAL_RULE);
    }
}

/// The wrong rule of the registration that needs the transport: the released pair moves the particle
/// above the layer.
#[test]
fn test_release_above_the_layer_rejects_a_pair_that_moves_the_particle() {
    let case = &read_cases()[0];
    let moved = Wrong {
        gate: Some((
            "particles[lane].turb_u = velocity.x;",
            "particles[lane].turb_u = velocity.x + winds[lane];",
        )),
        ..Wrong::default()
    };
    let found = run_case(case, &[case.starts(0)], moved);
    let mut steps = Steps::default();
    steps.compare(case, &found.steps[..case.weather.len()]);
    let [accepted, rejected] = steps.above;
    println!(
        "RELEASE-ABOVE-650 wrong rule released pair moves the particle: {rejected} steps rejected"
    );
    // All but the two lanes with a first number of zero, in both steps above the layer.
    assert_eq!([accepted, rejected], [4, 20]);
}
