//! #625 package A: device density and gradient against the 11.2 originals.
#[path = "support/density_gradient.rs"]
mod original;

use flexpart_gpu::meteorology::vertical::reconstruct_vertical_geometry;

/// The gradient rule assumes that both sides use the same heights. This is a host check of #30.
#[test]
fn test_column_heights_equal_the_original_words() {
    for name in original::CASES {
        let case = original::load(name);
        let geometry = [0, 1].map(|m| reconstruct_vertical_geometry(&case.snapshots[m]).unwrap());
        for (&(memory, column, level), node) in &case.nodes {
            let height = if level == 0 {
                0.0
            } else {
                let view = geometry[memory].runtime_view().unwrap();
                view.level_heights_agl_m(case.levels - 1 - level).unwrap()[column]
            };
            assert_eq!(
                height.to_bits(),
                node[1].to_bits(),
                "{name} analysis {memory} column {column} level {level}"
            );
        }
    }
}
