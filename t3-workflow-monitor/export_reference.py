#!/usr/bin/env python3
"""Export a validated pack to one offline HTML file, without configuration writes.

W4's CLI export command reuses assemble.export_reference. This narrow command is
also the reproducible generator for the repository's Firstpick reference file.
"""

import argparse
from pathlib import Path

from assemble import export_reference
from catalog import Catalog, load_pack


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--workflow", required=True, help="workflow ID in this pack")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    pack = load_pack(args.pack).pack
    catalog = Catalog([pack], active_versions={pack["id"]: pack["version"]})
    size = export_reference(catalog, f'{pack["id"]}@{pack["version"]}/{args.workflow}', args.output)
    print(f"Wrote {size} bytes to {args.output}")


if __name__ == "__main__":
    main()
