//! Host-only value-domain audit of a prepared dataset for the #614 investigation.
//!
//! Evidence tool, not a production entry point. Copy it to `examples/era5_domain_audit.rs` to run it.
//! The verdict on every analysis comes from the production path itself:
//!
//! 1. `PreparedDatasetSource::read` verifies the file hash, decodes and validates (`admission`).
//! 2. `IdentifiedSnapshot::new` and `reconstruct_vertical_geometry_with_workers` are the other two
//!    calls of `prepare_on_host` (`src/simulation/weather/lookahead.rs`) (`host_preparation`).
//!
//! `read` stops at the first bad field. The inventory therefore reads each record again, one message
//! at a time, with the binary32 conversion of the decoder. That second read proves itself:
//!
//! * admitted analysis: every value must have the bits of the production snapshot and motion;
//! * rejected analysis: the values replace those of an admitted snapshot, which must be rejected with
//!   the production error. Only the listed cells are then set to zero, and `Snapshot::validate` must
//!   accept the result. So the list holds every violation of the canonical contract. The host
//!   preparation of that copy is a counterfactual and is labelled as such.
//!
//! Usage: `era5_domain_audit <dataset.json> <shard> <shards> <output.jsonl>`
use anyhow::{bail, ensure, Context, Result};
use eccodes::{CodesFile, FallibleIterator, KeyRead, ProductKind};
use flexpart_gpu::meteorology::vertical::{
    reconstruct_vertical_geometry_with_workers, GeometryWorkers, NativeVerticalMotion,
};
use flexpart_gpu::meteorology::{FieldId, IdentifiedSnapshot, Requirements, Snapshot};
use flexpart_gpu::simulation::weather::{PreparedDatasetSource, WeatherInput, WeatherSource};
use serde_json::{json, Map, Value};
use std::{collections::BTreeMap, io::Write, path::PathBuf};

const GRAVITY_M_S2: f64 = 9.81;
/// ecCodes returns this for a missing point unless the caller chooses another value.
const MISSING_SENTINEL: f64 = 9999.0;

/// Domain that `validate_domain` in `src/meteorology/field.rs` applies to a parameter.
#[derive(Clone, Copy, PartialEq)]
enum Domain {
    Any,
    UnitInterval,
    Positive,
    /// Not a canonical field here. The original reader sets negative values to zero.
    ClippedByOriginal,
}

impl Domain {
    fn text(self) -> &'static str {
        match self {
            Self::Any => "finite",
            Self::UnitInterval => "[0, 1]",
            Self::Positive => "> 0",
            Self::ClippedByOriginal => "finite; negative values become zero in the original reader",
        }
    }
    fn rejects(self, value: f32) -> bool {
        match self {
            Self::Any => false,
            Self::UnitInterval => !(0.0..=1.0).contains(&value),
            Self::Positive => value <= 0.0,
            Self::ClippedByOriginal => value < 0.0,
        }
    }
}

fn parameter(id: i64) -> Result<(&'static str, Option<FieldId>, Domain)> {
    use Domain::{Any, ClippedByOriginal, Positive, UnitInterval};
    Ok(match id {
        134 => ("surface_pressure", Some(FieldId::SurfacePressure), Positive),
        129 => ("orography", Some(FieldId::Orography), Any),
        167 => ("temperature_2m", Some(FieldId::Temperature2m), Positive),
        168 => ("dewpoint_2m", Some(FieldId::Dewpoint2m), Positive),
        165 => ("wind_u_10m", Some(FieldId::WindU10m), Any),
        166 => ("wind_v_10m", Some(FieldId::WindV10m), Any),
        130 => ("temperature", Some(FieldId::Temperature), Positive),
        133 => ("specific_humidity", Some(FieldId::SpecificHumidity), UnitInterval),
        131 => ("wind_u", Some(FieldId::WindU), Any),
        132 => ("wind_v", Some(FieldId::WindV), Any),
        77 => ("interface_motion", None, Any),
        142 => ("large_scale_precipitation", None, ClippedByOriginal),
        143 => ("convective_precipitation", None, ClippedByOriginal),
        146 => ("sensible_heat_flux", Some(FieldId::SensibleHeatFlux), Any),
        176 => ("surface_solar_radiation", Some(FieldId::SurfaceSolarRadiation), ClippedByOriginal),
        180 => ("surface_stress_eastward", Some(FieldId::SurfaceStressEastward), Any),
        181 => ("surface_stress_northward", Some(FieldId::SurfaceStressNorthward), Any),
        other => bail!("parameter {other} is not in the file class"),
    })
}

struct Seen {
    records: usize,
    values: usize,
    non_finite: usize,
    sentinel: usize,
    outside: usize,
    /// Value, model level, longitude, latitude.
    minimum: (f32, i64, f64, f64),
    maximum: (f32, i64, f64, f64),
}

/// The canonical fields and the motion of one analysis, filled record by record.
struct Volumes(BTreeMap<i64, Vec<f32>>);

fn main() -> Result<()> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let [manifest, shard, shards, output] = arguments.as_slice() else {
        bail!("usage: era5_domain_audit <dataset.json> <shard> <shards> <output.jsonl>");
    };
    let (shard, shards): (usize, usize) = (shard.parse()?, shards.parse()?);
    let mut source = PreparedDatasetSource::open(&PathBuf::from(manifest))?;
    let identity = source.identity().context("manifest identity")?.clone();
    let count = source.timeline().epochs().len();
    let mut out = std::fs::File::create_new(output)?;
    let mut template: Option<WeatherInput> = None;
    // Index 0 is admitted in both datasets, so a rejected first member of a shard has a template.
    if shard != 0 {
        template = Some(source.read(0).map_err(|error| anyhow::anyhow!("template: {error}"))?);
    }
    for index in (shard..count).step_by(shards) {
        let declared = source.analyses()[index].clone();
        let epoch = declared.declaration.valid_time_epoch_seconds;
        let production = source.read(index);
        let (error, input) = match production {
            Ok(input) => (None, Some(input)),
            Err(error) => (Some(error.to_string()), None),
        };
        let scan = scan(&declared.path, source.grid(), input.as_ref(), input.is_none())?;
        let (preparation, input) = match input {
            Some(input) => (prepare(input.snapshot.clone(), &input.interface_motion, "production input", &[]), Some(input)),
            None => {
                let template = template.as_ref().context("no admitted analysis before this one")?;
                (counterfactual(template, scan.volumes, epoch, &scan.canonical_cells, error.as_deref())?, None)
            }
        };
        let fluxes = source.provenance().get(&epoch).and_then(|p| p.surface_fluxes.clone());
        let line = json!({
            "dataset": identity.id, "dataset_sha256": identity.dataset_sha256,
            "index": index, "valid_time_epoch_seconds": epoch,
            "file": declared.path.file_name().map(|_| declared.path.iter().rev().take(3).collect::<Vec<_>>())
                .map(|parts| parts.iter().rev().map(|p| p.to_string_lossy()).collect::<Vec<_>>().join("/")),
            "file_sha256": declared.declaration.sha256,
            "admission": match &error { None => json!({"admitted": true}), Some(e) => json!({"admitted": false, "error": e}) },
            "host_preparation": preparation,
            "surface_fluxes": fluxes,
            "records": scan.records, "fields": scan.fields, "violations": scan.violations,
        });
        writeln!(out, "{line}")?;
        out.flush()?;
        if let Some(input) = input {
            template = Some(input);
        }
    }
    // Written only after the last analysis, so a stopped shard cannot look complete.
    writeln!(out, "{}", json!({"shard": shard, "shards": shards, "analyses_of_dataset": count, "complete": true,
        // SAFETY: the function takes no arguments and returns the library version by value.
        "eccodes_api_version": unsafe { eccodes_sys::codes_get_api_version() }}))?;
    Ok(())
}

struct Scan {
    records: usize,
    fields: Map<String, Value>,
    violations: Vec<Value>,
    /// Parameter and position in its volume of each cell that the canonical contract rejects.
    canonical_cells: Vec<(i64, usize)>,
    volumes: Volumes,
}

#[allow(clippy::cast_possible_truncation, clippy::cast_precision_loss)]
fn scan(
    path: &std::path::Path,
    grid: &flexpart_gpu::meteorology::HorizontalGrid,
    input: Option<&WeatherInput>,
    keep: bool,
) -> Result<Scan> {
    let mut file = CodesFile::new_from_memory(std::fs::read(path)?, ProductKind::GRIB)?;
    let mut messages = file.ref_message_iter();
    let (mut records, mut seen) = (0, BTreeMap::<i64, Seen>::new());
    let mut violations = Vec::new();
    let mut canonical_cells = Vec::new();
    let mut volumes = Volumes(BTreeMap::new());
    let cells = grid.nx * grid.ny;
    while let Some(message) = messages.next()? {
        records += 1;
        let id: i64 = message.read_key_unchecked("paramId")?;
        let level: i64 = message.read_key_unchecked("level")?;
        let (name, field, domain) = parameter(id)?;
        let slot = if matches!(id, 77 | 130..=133) { usize::try_from(level - 1)? } else { 0 };
        let raw: Vec<f64> = message.read_key("values")?;
        ensure!(raw.len() == cells, "{name}: {} values", raw.len());
        let divisor = if id == 129 { GRAVITY_M_S2 } else { 1.0 };
        let entry = seen.entry(id).or_insert(Seen {
            records: 0, values: 0, non_finite: 0, sentinel: 0, outside: 0,
            minimum: (f32::INFINITY, 0, 0.0, 0.0), maximum: (f32::NEG_INFINITY, 0, 0.0, 0.0),
        });
        entry.records += 1;
        // Source rows run from north to south, canonical rows from south to north.
        let mut values = vec![0.0_f32; cells];
        for (position, sample) in raw.iter().enumerate() {
            let (row, x) = (position / grid.nx, position % grid.nx);
            let y = grid.ny - 1 - row;
            let value = (sample / divisor) as f32;
            values[y * grid.nx + x] = value;
            let (longitude, latitude) =
                (grid.xlon0_deg + x as f64 * grid.dx_deg, grid.ylat0_deg + y as f64 * grid.dy_deg);
            entry.values += 1;
            entry.sentinel += usize::from(*sample == MISSING_SENTINEL);
            if value < entry.minimum.0 { entry.minimum = (value, level, longitude, latitude); }
            if value > entry.maximum.0 { entry.maximum = (value, level, longitude, latitude); }
            let non_finite = !value.is_finite();
            entry.non_finite += usize::from(non_finite);
            if non_finite || domain.rejects(value) {
                entry.outside += 1;
                let canonical = domain != Domain::ClippedByOriginal;
                if canonical { canonical_cells.push((id, slot * cells + y * grid.nx + x)); }
                // Clipped parameters have many small negative cells. Counts and extrema suffice.
                if canonical {
                    let long = |key: &str| KeyRead::<i64>::read_key_unchecked(&message, key).ok();
                    violations.push(json!({
                        "field": name, "parameter": id, "model_level": level, "x": x, "y": y,
                        "longitude_deg": longitude, "latitude_deg": latitude,
                        "value_binary32": value, "value_binary32_bits": format!("{:08x}", value.to_bits()),
                        "value_decoded_binary64": sample, "expected_domain": domain.text(),
                        "message": records,
                        "packing": {
                            "edition": long("edition"), "bits_per_value": long("bitsPerValue"),
                            "binary_scale_factor": long("binaryScaleFactor"),
                            "decimal_scale_factor": long("decimalScaleFactor"),
                            "reference_value": KeyRead::<f64>::read_key_unchecked(&message, "referenceValue").ok(),
                            "packing_type": KeyRead::<String>::read_key_unchecked(&message, "packingType").ok(),
                        },
                    }));
                }
            }
        }
        if let Some(input) = input {
            compare(input, id, field, slot, cells, &values)?;
        }
        if keep {
            let volume = volumes.0.entry(id).or_default();
            ensure!(volume.len() == slot * cells, "{name}: levels are not in order");
            volume.extend(values);
        }
    }
    let point = |(value, level, longitude, latitude): (f32, i64, f64, f64)| {
        json!({"value": value, "model_level": level, "longitude_deg": longitude, "latitude_deg": latitude})
    };
    let mut fields = Map::new();
    for (id, seen) in seen {
        let (name, _, domain) = parameter(id)?;
        fields.insert(name.into(), json!({
            "parameter": id, "records": seen.records, "values": seen.values, "non_finite": seen.non_finite,
            "missing_value_sentinels": seen.sentinel, "expected_domain": domain.text(),
            "outside_domain": seen.outside, "minimum": point(seen.minimum), "maximum": point(seen.maximum),
        }));
    }
    Ok(Scan { records, fields, violations, canonical_cells, volumes })
}

/// The second read must have the bits of the production decode, apart from the two flux rules.
fn compare(input: &WeatherInput, id: i64, field: Option<FieldId>, slot: usize, cells: usize, values: &[f32]) -> Result<()> {
    let expected = match (id, field) {
        // The top interface comes first in the motion.
        (77, _) => &input.interface_motion.values[(slot + 1) * cells..][..cells],
        (_, Some(field)) => {
            let field = input.snapshot.fields.iter().find(|f| f.id == field).context("field of the snapshot")?;
            &field.values[slot * cells..][..cells]
        }
        _ => return Ok(()),
    };
    let equal = values.iter().zip(expected).all(|(value, expected)| {
        let value = match id {
            146 => 0.0 - *value,
            176 if *value < 0.0 => 0.0,
            _ => *value,
        };
        value.to_bits() == expected.to_bits()
    });
    ensure!(equal, "parameter {id}, slot {slot}: the scan differs from the production decode");
    Ok(())
}

/// The part of `prepare_on_host` after the read.
/// `columns` are positions in a level whose heights go into the report, for the comparison with
/// the original (`oracle.f90`).
fn prepare(snapshot: Snapshot, motion: &NativeVerticalMotion, input: &str, columns: &[usize]) -> Value {
    let levels = snapshot.vertical_coordinate.level_values.len();
    let nx = snapshot.horizontal_grid.nx;
    let workers = GeometryWorkers::new(2).expect("two workers");
    let result = IdentifiedSnapshot::new(snapshot)
        .and_then(|snapshot| reconstruct_vertical_geometry_with_workers(&snapshot, motion, workers));
    match result {
        Ok(result) => {
            let view = result.runtime_view().expect("accepted geometry");
            let bits = |column: usize| -> Vec<String> {
                (0..levels)
                    .map(|z| format!("{:08x}", view.level_heights_agl_m(z).expect("level")[column].to_bits()))
                    .collect()
            };
            let columns: Vec<_> = columns
                .iter()
                .map(|&c| json!({"x": c % nx, "y": c / nx, "height_agl_m_bits_top_to_bottom": bits(c)}))
                .collect();
            json!({"input": input, "accepted": true, "columns": columns})
        }
        Err(error) => json!({"input": input, "accepted": false, "error": error.to_string()}),
    }
}

fn counterfactual(template: &WeatherInput, volumes: Volumes, epoch: i64, cells: &[(i64, usize)], error: Option<&str>) -> Result<Value> {
    ensure!(!cells.is_empty(), "rejected without a listed violation: {error:?}");
    // The production provenance of a rejected file does not exist, so count these cells here.
    let zero_stress_cells = volumes.0.get(&180).zip(volumes.0.get(&181)).map(|(east, north)| {
        east.iter().zip(north).filter(|(e, n)| **e == 0.0 && **n == 0.0).count()
    });
    let mut snapshot = template.snapshot.clone();
    let mut motion = template.interface_motion.clone();
    for (id, mut values) in volumes.0 {
        let (_, field, _) = parameter(id)?;
        match (id, field) {
            (77, _) => {
                let top = motion.values.len() - values.len();
                motion.values[top..].copy_from_slice(&values);
            }
            (_, Some(target)) => {
                let field = snapshot.fields.iter_mut().find(|f| f.id == target).context("template field")?;
                match id {
                    146 => values.iter_mut().for_each(|v| *v = 0.0 - *v),
                    176 => values.iter_mut().for_each(|v| *v = v.max(0.0)),
                    _ => {}
                }
                ensure!(field.values.len() == values.len(), "volume size");
                field.values = values;
                field.time.valid_time_epoch_seconds = epoch;
            }
            _ => {}
        }
    }
    let requirements = Requirements::real_data_native_levels();
    let Err(rejection) = snapshot.validate(&requirements) else {
        bail!("the canonical contract accepts an analysis that the production path rejects");
    };
    ensure!(error.is_some_and(|e| e.ends_with(&rejection.to_string())), "{error:?} is not {rejection}");
    // Each listed cell alone must be enough for the rejection.
    let target = |id| parameter(id).ok().and_then(|(_, field, _)| field);
    let mut original = Vec::new();
    for (id, position) in cells {
        let field = snapshot.fields.iter_mut().find(|f| Some(f.id) == target(*id)).context("violated field")?;
        original.push(std::mem::replace(&mut field.values[*position], 0.0));
    }
    snapshot.validate(&requirements).context("a violation is missing from the list")?;
    for ((id, position), value) in cells.iter().zip(&original).take(3) {
        let set = |snapshot: &mut Snapshot, value| {
            let field = snapshot.fields.iter_mut().find(|f| Some(f.id) == target(*id)).expect("violated field");
            field.values[*position] = value;
        };
        set(&mut snapshot, *value);
        ensure!(snapshot.validate(&requirements).is_err(), "a listed cell is no violation");
        set(&mut snapshot, 0.0);
    }
    let level_cells = snapshot.horizontal_grid.nx * snapshot.horizontal_grid.ny;
    let columns: std::collections::BTreeSet<_> = cells.iter().map(|(_, position)| position % level_cells).collect();
    let columns: Vec<_> = columns.into_iter().take(16).collect();
    let mut report = prepare(snapshot, &motion, "COUNTERFACTUAL: listed cells set to zero in memory", &columns);
    report["zero_stress_cells"] = json!(zero_stress_cells);
    Ok(report)
}
