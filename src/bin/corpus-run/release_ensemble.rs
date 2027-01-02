//! Release ensembles of the program that wrote a realization, as evidence for its initial velocities (#744).
//!
//! The rule of #650 needs 65,536 releases in each of 15 cells. This module lets the production release stage
//! make them in the process of an observed run, on its adapter: once with the registered random state and once
//! with that of the realization. It writes sums and class counts in the form of the original `output.txt`,
//! and no verdict. `scripts/corpus/scored_release.py` judges them.
//!
//! The released particles of the case have the first logical IDs of the second ensemble. They have to be the
//! same draw, or the run ends without a receipt. `draws.txt` holds the velocities of this comparison, so that
//! the gate can repeat it: those of the case, whose hash its resolved inputs name, and the first cell of the
//! second ensemble, whose sums are rows of this ensemble.
//! Rule: `fixtures/corpus/release-records-744-v1/registration.json`.

use super::text_sha256;
use anyhow::{ensure, Context, Result};
use flexpart_gpu::{
    content_digest::sha256_hex,
    gpu::{
        capture_release_ensemble, GpuContext, ReleaseDraw, ReleaseEnsembleCell,
        ReleaseEnsembleMemory, ReleaseRandomState,
    },
    particles::Particle,
    simulation::cohort_plan::{CohortPlan, MemoryEstimate},
};
use serde_json::{json, Value};
use std::{
    fmt::Write as _,
    fs,
    path::{Path, PathBuf},
};

const SCHEMA: &str = "flexpart-gpu.corpus-release-ensembles.v1";
const REGISTRATION: &str = "fixtures/corpus/release-records-744-v1/registration.json";
/// Rule, cells, class edges and scales of the original (#650).
const RULE: &str = "fixtures/turbulence/release-ensemble-650-v1/registration.json";
const INPUT: &str = "fixtures/turbulence/release-ensemble-650-v1/input.txt";
const ORIGINAL: &str = "fixtures/turbulence/release-ensemble-650-v1/output.txt";
/// Classes of one component: 33 edges.
const CLASSES: usize = 34;
/// Registered bound of one draw on two profiles. It identifies an address and is no accuracy claim.
const SAME_DRAW_RELATIVE: f64 = 1e-6;

/// The registered cells, and the folder that an observed run gets beside its own.
pub(super) struct ReleaseEnsembles {
    folder: PathBuf,
    registration_sha256: String,
    registered: ReleaseRandomState,
    releases_per_cell: u32,
    cells: Vec<ReleaseEnsembleCell>,
    edges: Vec<f64>,
    /// Rows `G` of the original, and sigma of u, v and w/sigma_w from them.
    scales: Vec<(String, [f64; 3])>,
}

fn binary32(word: &str) -> Result<f32> {
    Ok(f32::from_bits(u32::from_str_radix(word, 16)?))
}

fn binary32_row(line: &str) -> Result<Vec<f32>> {
    line.split_whitespace().map(binary32).collect()
}

/// Sums and class counts of one cell, as the driver of the original adds them.
struct Sums {
    count: u64,
    largest: [f64; 3],
    first: [f64; 3],
    second: [f64; 3],
    pair: [f64; 3],
    squares: [f64; 3],
    neighbour: [f64; 3],
    classes: [[u64; CLASSES]; 3],
    before: Option<[f64; 3]>,
}

impl Sums {
    const fn new() -> Self {
        Self {
            count: 0,
            largest: [0.0; 3],
            first: [0.0; 3],
            second: [0.0; 3],
            pair: [0.0; 3],
            squares: [0.0; 3],
            neighbour: [0.0; 3],
            classes: [[0; CLASSES]; 3],
            before: None,
        }
    }

    fn add(&mut self, number: [f64; 3], edges: &[f64]) {
        let pairs = [
            number[0] * number[1],
            number[0] * number[2],
            number[1] * number[2],
        ];
        self.count += 1;
        for k in 0..3 {
            self.largest[k] = self.largest[k].max(number[k].abs());
            self.first[k] += number[k];
            self.second[k] += number[k] * number[k];
            self.pair[k] += pairs[k];
            self.squares[k] += pairs[k] * pairs[k];
            self.neighbour[k] += self.before.map_or(0.0, |before| before[k] * number[k]);
            self.classes[k][edges.partition_point(|edge| *edge <= number[k])] += 1;
        }
        self.before = Some(number);
    }

    /// Rows `E` and `EB` of the cell.
    fn write(&self, cell: usize, text: &mut String) -> std::fmt::Result {
        write!(text, "E {cell} {}", self.count)?;
        for value in self.largest {
            #[allow(clippy::cast_possible_truncation)] // the form of the original
            write!(text, " {:08X}", (value as f32).to_bits())?;
        }
        let sums = [
            self.first,
            self.second,
            self.pair,
            self.squares,
            self.neighbour,
        ];
        for value in sums.as_flattened() {
            write!(text, " {:016X}", value.to_bits())?;
        }
        writeln!(text)?;
        for (component, classes) in self.classes.iter().enumerate() {
            write!(text, "EB {cell} {}", component + 1)?;
            for count in classes {
                write!(text, " {count}")?;
            }
            writeln!(text)?;
        }
        Ok(())
    }
}

/// Entry of the receipt for the random numbers of one ensemble.
fn stream(random: ReleaseRandomState) -> Value {
    json!({"key": random.key, "base_counter": random.base_counter,
        "vertical_substeps": random.vertical_substeps})
}

/// Velocities of the compared particles: rows `C` of the case and `D` of the first cell, in the order of the IDs.
fn draws_text(released: &[Particle], ensemble: &[ReleaseDraw]) -> Result<String> {
    let case = released
        .iter()
        .map(|p| ('C', [p.turb_u, p.turb_v, p.turb_w]));
    let cell = ensemble.iter().map(|draw| ('D', draw.turbulent_velocity));
    let mut text = String::new();
    for (kind, velocity) in case.chain(cell) {
        let [u, v, w] = velocity.map(f32::to_bits);
        writeln!(text, "{kind} {u:08X} {v:08X} {w:08X}")?;
    }
    Ok(text)
}

/// Admit the capture beside the resources of a run, which still exist then.
///
/// Budget, reserve and largest binding are those of the plan of the run. The plan itself does not change.
///
/// # Errors
/// Both together need more than the budget without its reserve, or a buffer is too large for a binding.
fn admit(run: &MemoryEstimate, binding_bytes: u64, need: ReleaseEnsembleMemory) -> Result<Value> {
    let configured = run.configured_bytes.context("the run has no GPU budget")?;
    let available = configured.saturating_sub(run.reserve_bytes);
    let required = run.batch_peak_bytes.saturating_add(need.peak_bytes);
    ensure!(
        required <= available,
        "the release ensembles need {} bytes beside the {} bytes of the run, and the budget has {available}",
        need.peak_bytes,
        run.batch_peak_bytes
    );
    ensure!(
        need.largest_buffer_bytes <= binding_bytes,
        "the release ensembles need a buffer of {} bytes, and the largest binding is {binding_bytes}",
        need.largest_buffer_bytes
    );
    Ok(
        json!({"capture_peak_bytes": need.peak_bytes, "run_peak_bytes": run.batch_peak_bytes,
        "available_bytes": available}),
    )
}

/// How the released particles of the case agree with the ensemble at the same logical IDs.
///
/// # Errors
/// They are not the same draw.
fn same_draw(released: &[Particle], ensemble: &[ReleaseDraw]) -> Result<Value> {
    ensure!(!released.is_empty(), "the case released no particle");
    let mut pairs = Vec::with_capacity(released.len());
    for (position, particle) in released.iter().enumerate() {
        let id = particle
            .logical_identity()
            .context("a released particle has no logical ID")?
            .index();
        ensure!(
            usize::try_from(id) == Ok(position),
            "release {position} has the logical ID {id}"
        );
        let draw = ensemble
            .get(position)
            .context("the case releases more particles than a cell of the ensemble")?;
        pairs.push((
            [particle.turb_u, particle.turb_v, particle.turb_w],
            draw.turbulent_velocity,
        ));
    }
    ensure!(
        pairs
            .iter()
            .all(|(case, other)| case[2].to_bits() == other[2].to_bits()),
        "w/sigma_w of the case is another draw than that of the ensemble"
    );
    let mut factors = [0.0; 2];
    let mut largest = 0.0_f64;
    for k in 0..2 {
        let values = || {
            pairs
                .iter()
                .map(|(case, other)| (f64::from(case[k]), f64::from(other[k])))
        };
        let norm: f64 = values().map(|(_, other)| other * other).sum();
        factors[k] = values().map(|(case, other)| case * other).sum::<f64>() / norm;
        for (case, other) in values() {
            let expected = factors[k] * other;
            let gap = (case - expected).abs();
            // Written so that a number that is not finite is refused too.
            ensure!(
                factors[k] > 0.0 && gap <= SAME_DRAW_RELATIVE * expected.abs(),
                "component {k} of the case is another draw than that of the ensemble: {case}, expected {expected}"
            );
            if gap > 0.0 {
                largest = largest.max(gap / expected.abs());
            }
        }
    }
    Ok(json!({"particles": pairs.len(), "sigma_ratio_u_v": factors,
        "largest_relative_gap": largest}))
}

impl ReleaseEnsembles {
    /// Read the registered cells for the new `folder`, before the run.
    pub(super) fn prepare(folder: &Path) -> Result<Self> {
        ensure!(
            !folder.exists(),
            "{} exists; the release ensembles need a new folder",
            folder.display()
        );
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let read =
            |name: &str| fs::read_to_string(root.join(name)).with_context(|| name.to_string());
        let rule: Value = serde_json::from_str(&read(RULE)?).context(RULE)?;
        let identity = &rule["candidate_rules"]["identity"];
        let registered = ReleaseRandomState {
            key: serde_json::from_value(identity["key"].clone())?,
            base_counter: serde_json::from_value(identity["base_counter"].clone())?,
            vertical_substeps: serde_json::from_value(identity["vertical_substeps"].clone())?,
        };
        let input = read(INPUT)?;
        let mut lines = input.lines();
        let counts = lines.next().context(INPUT)?;
        let counts: Vec<u32> = counts
            .split_whitespace()
            .map(str::parse)
            .collect::<Result<_, _>>()?;
        let [cell_count, releases_per_cell, ..] = counts[..] else {
            anyhow::bail!("{INPUT} has another head")
        };
        let edges = binary32_row(lines.next().context(INPUT)?)?;
        ensure!(edges.len() + 1 == CLASSES, "{INPUT} has other classes");
        let cells = lines
            .take(cell_count as usize)
            .map(|line| {
                let [u, w, length, height, z] = binary32_row(line)?[..] else {
                    anyhow::bail!("{INPUT} has another form of a cell")
                };
                Ok(ReleaseEnsembleCell {
                    friction_velocity_m_s: u,
                    convective_velocity_scale_m_s: w,
                    obukhov_length_m: length,
                    mixing_height_m: height,
                    release_height_agl_m: z,
                })
            })
            .collect::<Result<Vec<_>>>()?;
        let scales = read(ORIGINAL)?
            .lines()
            .filter(|line| line.starts_with("G "))
            .map(|line| {
                let words: Vec<_> = line.split_whitespace().skip(2).collect();
                ensure!(words.len() == 9, "{ORIGINAL} has another form of a cell");
                let sigma = [binary32(words[5])?, binary32(words[6])?].map(f64::from);
                Ok((line.to_string(), [sigma[0], sigma[1], 1.0]))
            })
            .collect::<Result<Vec<_>>>()?;
        ensure!(
            cells.len() == cell_count as usize && scales.len() == cells.len(),
            "the registered cells are not complete"
        );
        Ok(Self {
            folder: folder.to_path_buf(),
            registration_sha256: text_sha256(&read(REGISTRATION)?),
            registered,
            releases_per_cell,
            cells,
            edges: edges.into_iter().map(f64::from).collect(),
            scales,
        })
    }

    /// Resource check of both ensembles, which are made one after the other. Entry of the receipt.
    ///
    /// # Errors
    /// The budget of the run has no room for them.
    pub(super) fn admit(&self, plan: &CohortPlan) -> Result<Value> {
        let need = ReleaseEnsembleMemory::of(self.releases_per_cell);
        admit(&plan.gpu, plan.buffer_caps.storage_binding_bytes, need)
    }

    /// Text of one ensemble, and the draws of its first cell.
    fn capture(
        &self,
        ctx: &GpuContext,
        random: ReleaseRandomState,
    ) -> Result<(String, Vec<ReleaseDraw>)> {
        let (mut text, mut first_cell) = (String::new(), Vec::new());
        let mut products = [[0.0_f64; 3]; 3];
        for (row, _) in &self.scales {
            writeln!(text, "{row}")?;
        }
        let mut written = Ok(());
        capture_release_ensemble(
            ctx,
            random,
            &self.cells,
            self.releases_per_cell,
            |cell, draws| {
                let mut sums = Sums::new();
                for draw in draws {
                    let sigma = self.scales[cell].1;
                    let number: [f64; 3] =
                        std::array::from_fn(|k| f64::from(draw.turbulent_velocity[k]) / sigma[k]);
                    sums.add(number, &self.edges);
                    for (row, later) in products.iter_mut().zip(draw.first_step_numbers) {
                        for (product, value) in row.iter_mut().zip(number) {
                            *product += value * f64::from(later);
                        }
                    }
                }
                if written.is_ok() {
                    written = sums.write(cell + 1, &mut text);
                }
                if cell == 0 {
                    first_cell = draws.to_vec();
                }
            },
        )?;
        written?;
        write!(text, "F")?;
        for value in products.as_flattened() {
            write!(text, " {:016X}", value.to_bits())?;
        }
        writeln!(text)?;
        Ok((text, first_cell))
    }

    /// Make both ensembles and write them, the receipt last.
    ///
    /// `identity` holds the entries that the receipt shares with that of the run, and `released` the
    /// particles that this run released, before their first step.
    pub(super) fn write(
        &self,
        ctx: &GpuContext,
        scored: ReleaseRandomState,
        released: &[Particle],
        identity: &Value,
    ) -> Result<()> {
        let (scored_text, first_cell) = self.capture(ctx, scored)?;
        // The first realization has the registered state, so its ensemble serves for both.
        let registered_text = if scored == self.registered {
            scored_text.clone()
        } else {
            self.capture(ctx, self.registered)?.0
        };
        let same_draw = same_draw(released, &first_cell)?;
        let draws = draws_text(released, &first_cell)?;
        fs::create_dir_all(&self.folder)?;
        let mut receipt = identity.clone();
        receipt["schema"] = json!(SCHEMA);
        receipt["registration_sha256"] = json!(self.registration_sha256);
        receipt["cells"] = json!(self.cells.len());
        receipt["releases_per_cell"] = json!(self.releases_per_cell);
        receipt["same_draw"] = same_draw;
        fs::write(self.folder.join("draws.txt"), &draws).context("draws.txt")?;
        receipt["draws"] = json!({"file": "draws.txt", "sha256": sha256_hex(draws.as_bytes())});
        for (name, random, text) in [
            ("registered", self.registered, registered_text),
            ("scored", scored, scored_text),
        ] {
            let file = format!("{name}.txt");
            fs::write(self.folder.join(&file), &text).with_context(|| file.clone())?;
            receipt["ensembles"][name] = json!({"file": file, "sha256": sha256_hex(text.as_bytes()),
                "stream": stream(random)});
        }
        fs::write(
            self.folder.join("receipt.json"),
            serde_json::to_vec_pretty(&receipt)?,
        )
        .context("receipt.json")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use flexpart_gpu::{particle_identity::LogicalParticleId, particles::ParticleInit};

    fn released(velocities: &[[f32; 3]]) -> Vec<Particle> {
        let init = ParticleInit {
            cell_x: 0,
            cell_y: 0,
            pos_x: 0.0,
            pos_y: 0.0,
            pos_z: 50.0,
            time: 0,
            mass: [1.0, 0.0, 0.0, 0.0],
            release_point: 0,
            class: 0,
        };
        (0..)
            .zip(velocities)
            .map(|(id, [u, v, w])| {
                let id = LogicalParticleId::new(id).expect("ID");
                Particle {
                    turb_u: *u,
                    turb_v: *v,
                    turb_w: *w,
                    ..Particle::new_with_logical_id(&init, id)
                }
            })
            .collect()
    }

    fn draws(velocities: &[[f32; 3]]) -> Vec<ReleaseDraw> {
        let draw = |velocity: &[f32; 3]| ReleaseDraw {
            turbulent_velocity: *velocity,
            first_step_numbers: [0.0; 3],
        };
        velocities.iter().map(draw).collect()
    }

    #[test]
    fn test_only_the_same_draw_is_accepted() {
        let numbers = [[0.5_f32, -1.25, 0.75], [1.5, 0.1, -3.0], [-0.3, 3.0, 0.2]];
        let scaled = |u: f32, v: f32| numbers.map(|n| [n[0] * u, n[1] * v, n[2]]);
        let ensemble = draws(&scaled(0.6, 0.45));
        let case = scaled(0.31, 0.27);
        let found = same_draw(&released(&case), &ensemble).expect("the same draw");
        assert_eq!(found["particles"], 3);
        let ratio = found["sigma_ratio_u_v"][0].as_f64().expect("ratio");
        assert!((ratio - 0.31 / 0.6).abs() < 1e-6);

        let change = |particle: usize, component: usize, value: f32| {
            let mut other = case;
            other[particle][component] = value;
            other
        };
        let mut exchanged = case;
        exchanged.swap(0, 1);
        for (reason, other) in [
            ("another u", change(1, 0, case[1][0] * 1.000_01)),
            ("another v", change(2, 1, case[2][1] * 0.999_99)),
            (
                "one bit of w",
                change(0, 2, f32::from_bits(case[0][2].to_bits() + 1)),
            ),
            ("not finite", change(0, 0, f32::NAN)),
            ("at rest", [[0.0; 3]; 3]),
            ("opposite sign", case.map(|[u, v, w]| [-u, v, w])),
            ("other particles", exchanged),
        ] {
            assert!(same_draw(&released(&other), &ensemble).is_err(), "{reason}");
        }
        assert!(same_draw(&released(&case), &ensemble[..2]).is_err());
        assert!(same_draw(&[], &ensemble).is_err());
        let mut other_id = released(&case);
        other_id.remove(0);
        assert!(same_draw(&other_id, &ensemble).is_err());
    }

    /// The capture gets what the budget of the run leaves, and nothing of the reserve.
    #[test]
    fn test_budget_without_room_for_the_capture_is_refused() {
        let need = ReleaseEnsembleMemory::of(65_536);
        let run = MemoryEstimate {
            configured_bytes: Some(need.peak_bytes + 1_000 + 50),
            reserve_bytes: 50,
            shared_bytes: 0,
            cohort_resident_bytes: 0,
            cohort_peak_bytes: 0,
            cohort_fixed_bytes: 0,
            bytes_per_particle: 0,
            batch_peak_bytes: 1_000,
        };
        let largest = need.largest_buffer_bytes;
        let admitted = admit(&run, largest, need).expect("exactly enough");
        assert_eq!(admitted["available_bytes"], need.peak_bytes + 1_000);
        let change = |configured_bytes, batch_peak_bytes| MemoryEstimate {
            configured_bytes,
            batch_peak_bytes,
            ..run
        };
        let refused = |run: &MemoryEstimate, binding, reason: &str| {
            let error = admit(run, binding, need).expect_err(reason).to_string();
            assert!(error.contains(reason), "{error}");
        };
        let budget = run.configured_bytes;
        refused(&change(budget, 1_001), largest, "the budget has");
        refused(
            &change(budget.map(|b| b - 1), 1_000),
            largest,
            "the budget has",
        );
        refused(&change(Some(10), 0), largest, "the budget has 0");
        refused(&change(None, 0), largest, "no GPU budget");
        refused(&run, largest - 1, "the largest binding");
    }

    #[test]
    fn test_draws_name_the_bits_of_both_sides() {
        let text = draws_text(
            &released(&[[1.0, -0.5, 3.0]]),
            &draws(&[[2.0, 0.0, 3.0], [0.25, 1.0, -3.0]]),
        )
        .expect("text");
        assert_eq!(
            text,
            "C 3F800000 BF000000 40400000\nD 40000000 00000000 40400000\nD 3E800000 3F800000 C0400000\n"
        );
    }

    /// The registered files give 15 cells, and the sums have the form of the original.
    #[test]
    fn test_registered_cells_and_form_of_the_sums() {
        let folder = Path::new("target/no-such-release-ensemble");
        let prepared = ReleaseEnsembles::prepare(folder).expect("registered files");
        assert_eq!(
            (prepared.cells.len(), prepared.releases_per_cell),
            (15, 65_536)
        );
        assert_eq!(prepared.registered.key, [3_737_180_555, 305_419_896]);
        assert_eq!(prepared.registered.vertical_substeps, 4);
        assert!(prepared.edges.windows(2).all(|pair| pair[0] < pair[1]));
        assert!(ReleaseEnsembles::prepare(Path::new("src")).is_err());

        let mut sums = Sums::new();
        sums.add([-3.0, 0.0, 3.0], &prepared.edges);
        sums.add([0.5, -1.0, 2.0], &prepared.edges);
        // A number on an edge belongs to the upper class, as in the driver of the original.
        sums.add([prepared.edges[0], 0.0, 0.0], &prepared.edges);
        assert_eq!(sums.classes[0][0..2], [1, 1]);
        assert_eq!(sums.classes[2][CLASSES - 1], 1);
        assert_eq!(sums.first[1], -1.0);
        assert_eq!(sums.pair, [-0.5, -8.0, -2.0]);
        assert_eq!(sums.squares, [0.25, 82.0, 4.0]);
        assert_eq!(sums.neighbour[2], 6.0);
        let mut text = String::new();
        sums.write(7, &mut text).expect("text");
        let rows: Vec<Vec<&str>> = text
            .lines()
            .map(|line| line.split_whitespace().collect())
            .collect();
        assert_eq!(rows.len(), 4);
        assert_eq!(
            (rows[0][..3].to_vec(), rows[0].len()),
            (vec!["E", "7", "3"], 21)
        );
        assert_eq!(rows[0][3], "40400000");
        assert!(rows[1..].iter().all(|row| row.len() == 3 + CLASSES));
    }
}
