"""Freeze DWD Open Data step listings of ICON-EU cycles for the #244 schedule check.

Why: the #244 boundary classes depend on which forecast leads DWD publishes.
The retrieval request names the leads that were fetched; only a listing shows
which leads exist. This research tool records, per cycle and field, the listed
lead hours with the listing URL, retrieval time and SHA-256 of the raw listing
bytes. It is research tooling and is not imported by production code.

Usage:
    python -I scripts/provider/icon_eu_listing_244.py --out FILE \
        --cycle 2026121506 --cycle 2026121509 ASHFL_S ASOB_S AUMFL_S AVMFL_S
"""

import argparse
import datetime
import hashlib
import json
import re
import sys
import urllib.request

V1_BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p"
STEP_LINK = re.compile(r'href="PT(\d{3})H00M\.grib2"')
SCHEMA = "flexpart-gpu.icon-eu-step-listings"


class ListingError(Exception):
    """A listing is missing or cannot be parsed into lead hours."""


def listing_url(field, cycle):
    """Return the v1 step directory of one field and cycle (YYYYMMDDHH)."""
    stamp = f"{cycle[0:4]}-{cycle[4:6]}-{cycle[6:8]}T{cycle[8:10]}%3A00"
    return f"{V1_BASE}/{field}/r/{stamp}/s/"


def parse_steps(body):
    """Return the sorted, unique lead hours linked in one listing."""
    steps = sorted({int(match) for match in STEP_LINK.findall(body.decode("utf-8"))})
    if not steps:
        raise ListingError("listing links no PT<HHH>H00M.grib2 file")
    return steps


def capture(field, cycle):
    """Fetch one listing and return its provenance record."""
    url = listing_url(field, cycle)
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (fixed https host)
        body = response.read()
    return {
        "field": field,
        "cycle": cycle,
        "url": url,
        "retrieved_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "listing_sha256": hashlib.sha256(body).hexdigest(),
        "steps_h": parse_steps(body),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--cycle", action="append", required=True)
    parser.add_argument("fields", nargs="+")
    args = parser.parse_args(argv)
    records = [capture(field, cycle) for cycle in args.cycle for field in args.fields]
    with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
        json.dump({"schema": SCHEMA, "version": 1, "listings": records}, handle, indent=2)
        handle.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
