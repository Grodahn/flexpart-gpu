"""Independent look at the release ensembles that ``corpus-run --release-ensembles`` wrote (#744). Needs numpy. No gate uses it.

    check_release_ensembles_744.py numbers FOLDER...    FOLDER is that of one realization, with receipt.json
    check_release_ensembles_744.py sizes                what the rule of #650 would find at the size of a case

``numbers`` calculates every number of both ensembles again, with the Philox of the #650 evaluator and the key of the receipt.
The sums and class counts have to be those of these numbers, and not those of the next key. So the ensemble is the
one that the receipt names, and every particle used its own logical ID.
"""

import argparse
import copy
from pathlib import Path

import numpy as np

import evaluate_release_device_650 as device
import release_ensemble as ensemble

# The registered bound of a single number in device-registration-addendum-1.json. It identifies an address.
BOUND = 1e-5
CASE_SIZES = (500, 1000, 5000, 10000)


def expected(stream, cells, releases):
    """Sums of each cell, and the products with the first local step, from the addresses of ``src/physics/rng.rs``."""
    ids = np.arange(cells * releases)
    base = stream["base_counter"]
    release = device.numbers(stream["key"], [a + b for a, b in zip(base, device.RELEASE_DOMAIN)], 1, ids)
    later = device.numbers(stream["key"], base, (2 + stream["vertical_substeps"] + 3) // 4, ids)
    return [device.summarize(part) for part in np.split(release, cells)], release.T @ later


def differences(path, stream, cells, releases):
    """Largest difference of a sum for each release, and number of releases in another class."""
    data = ensemble.read_original(path)
    records, products = expected(stream, cells, releases)
    gap, moved = float(abs(np.reshape(data["F"], (3, 3), order="F") - products).max()) / (cells * releases), 0
    for found, record in zip(data["E"].values(), records, strict=True):
        for name in ("first", "second", "pair", "squares", "neighbour"):
            gap = max(gap, float(abs(np.subtract(found[name], record[name])).max()) / releases)
        moved += int(abs(np.subtract(found["bins"], record["bins"])).sum()) // 2
    return gap, moved


def check_numbers(folder):
    receipt = ensemble.load(folder / "receipt.json")
    for name, entry in receipt["ensembles"].items():
        size = (receipt["cells"], receipt["releases_per_cell"])
        gap, moved = differences(folder / entry["file"], entry["stream"], *size)
        # A product of several numbers below 3 differs by some times the bound of one number.
        ensemble.require(gap <= 100 * BOUND and moved <= BOUND * 100 * size[0] * size[1],
                         f"{folder}: the {name} ensemble has other numbers than its stream: {gap}, {moved}")
        other = copy.deepcopy(entry["stream"])
        other["key"][0] = (other["key"][0] + 1) % 2**32
        wrong_gap, wrong_moved = differences(folder / entry["file"], other, *size)
        ensemble.require(wrong_gap > 100 * BOUND and wrong_moved > BOUND * 100 * size[0] * size[1],
                         f"{folder}: the {name} ensemble also fits the next key")
        print(f"{folder}, {name}, key {entry['stream']['key']}: largest difference of a mean {gap:.2g}, {moved} releases in another class "
              f"(next key: {wrong_gap:.2g}, {wrong_moved})")


def sizes():
    """Differences that one test of the rule finds with probability 0.99, by number of releases."""
    registration, found = ensemble.load(ensemble.FIXTURE / "registration.json"), {}
    for count in (*CASE_SIZES, registration["ensemble"]["particles_per_cell"]):
        changed = copy.deepcopy(registration)
        changed["ensemble"]["particles_per_cell"] = count
        found[count] = ensemble.detectable(changed)["one_cell"]
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("numbers").add_argument("folders", nargs="+", type=Path)
    commands.add_parser("sizes")
    options = parser.parse_args()
    if options.command == "sizes":
        for count, values in sizes().items():
            print(f"{count:6} releases: mean {values['mean_in_sigma']:.3f} sigma, sigma {100 * values['sigma_relative']:.1f} %, "
                  f"correlation {values['correlation']:.3f}")
    else:
        for folder in options.folders:
            check_numbers(folder)


if __name__ == "__main__":
    main()
