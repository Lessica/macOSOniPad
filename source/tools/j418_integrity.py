"""Fail closed on differences in the two built-in J418 baseband drivers. Raw filesets only."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import plistlib

from j418_budget import BB, boards, config, kp

REFERENCE_SHA256 = "b51e4b0099eae6fcbdd0ad68303449f90815ea47a23a42a8d821750fb17ac281"
SEGMENTS = ("__TEXT", "__TEXT_EXEC", "__DATA", "__DATA_CONST")
KEYS = ("CFBundleExecutable", "CFBundleVersion", "IOKitPersonalities", "OSBundleLibraries")


def region(kernel, segment):
    start, length = segment.fileoff, segment.filesize
    if start < 0 or length <= 0 or start + length > len(kernel.buf):
        raise ValueError("Bad segment bounds")
    return memoryview(kernel.buf)[start:start + length]


def snapshot(kernel):
    xml = bytes(region(kernel, kernel.segments_by_name["__PRELINK_INFO"])).rstrip(b"\0")
    entries = plistlib.loads(xml)["_PrelinkInfoDictionary"]
    result = {}
    for bid in sorted(BB):
        records = [item for item in entries if item.get("CFBundleIdentifier") == bid]
        driver = kernel.entries.get(bid)
        evidence = {"fileset_entry": driver is not None, "prelink_records": len(records)}
        if len(records) == 1:
            for key in KEYS:
                if key in records[0]:
                    evidence[key] = records[0][key]
        if driver is not None:
            evidence["location"] = (driver.vmaddr, driver.fileoff)
            for name in SEGMENTS:
                if name in driver.segments:
                    seg = driver.segments[name]
                    evidence[name] = (seg, hashlib.sha256(region(kernel, seg)).hexdigest())
        result[bid] = evidence
    return result


def compare(reference, candidate):
    failures = {}
    for bid in sorted(BB):
        expected = reference[bid]
        if not expected.get("fileset_entry") or expected.get("prelink_records") != 1 or not all(
                expected.get(key) for key in (*KEYS, *SEGMENTS, "location")):
            raise ValueError("Incomplete reference driver")
        observed = candidate.get(bid, {})
        changed = sorted(key for key, value in expected.items() if observed.get(key) != value)
        if changed:
            failures[bid] = changed
    return failures


def stock():
    paths = boards.resolve_paths(boards.get_board("j418"), config.get_scratch_dir(), "macos27.3.1")
    kernel = kp.FilesetKernel.from_file(paths["kernel"])
    if hashlib.sha256(kernel.buf).hexdigest() != REFERENCE_SHA256:
        raise ValueError("Stock 24C101 kernel does not match the measured reference")
    return kernel


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path, help="Uncompressed MH_FILESET kernel")
    args = parser.parse_args()
    expected = snapshot(stock())
    candidate = kp.FilesetKernel.from_file(args.candidate)
    changes = compare(expected, snapshot(candidate))
    print(json.dumps({"candidate_sha256": hashlib.sha256(candidate.buf).hexdigest(),
                      "identical_to_stock": hashlib.sha256(candidate.buf).hexdigest() == REFERENCE_SHA256,
                      "baseband_differences": changes}, indent=2))
    return int(bool(changes))


if __name__ == "__main__":
    raise SystemExit(main())
