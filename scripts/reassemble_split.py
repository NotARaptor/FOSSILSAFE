#!/usr/bin/env python3
"""Standalone CLI to reassemble split LTFS files from a signed catalog without the appliance DB."""
import argparse
import json
import os
import sys

from backend.tape.chunk_splitter import reassemble_split_file


def main() -> int:
    parser = argparse.ArgumentParser(description="Reassemble split FossilSafe LTFS files from catalog JSON.")
    parser.add_argument("--catalog", required=True, help="Path to signed catalog JSON file")
    parser.add_argument("--mount", action="append", required=True, help="Mounted LTFS directory containing part files (repeatable)")
    parser.add_argument("--dest", required=True, help="Destination directory for reassembled files")
    args = parser.parse_args()

    with open(args.catalog, "r", encoding="utf-8") as fh:
        catalog = json.load(fh)

    split_entries = catalog.get("split_files") or []
    if not split_entries:
        print("No split_files entries found in catalog.")
        return 0

    for entry in split_entries:
        resolved_parts = []
        for part in entry.get("parts") or []:
            part_rel = part["part_path"]
            found = None
            for mnt in args.mount:
                candidate = os.path.join(mnt, part_rel)
                if os.path.isfile(candidate):
                    found = candidate
                    break
            if not found:
                print(f"ERROR: Missing part {part_rel}", file=sys.stderr)
                return 1
            resolved_parts.append({**part, "file_path": found})
        out_path = os.path.join(args.dest, entry["path"])
        digest = reassemble_split_file(resolved_parts, out_path, expected_whole_sha256=entry.get("sha256"))
        print(f"Reassembled {entry['path']} -> {out_path} (sha256={digest})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
