#!/usr/bin/env python3
"""Embed preprocessed OpenCL source as valid adjacent C string literals."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: embed_kernel.py INPUT.cl OUTPUT.h")
    source, output = sys.argv[1], Path(sys.argv[2])
    kernel = subprocess.run(
        ["clang", "-E", "-P", "-x", "c", source],
        check=True, capture_output=True, text=True,
    ).stdout
    lines = ["const char *ocl_code =\n"]
    lines.extend(f"    {json.dumps(line)}\n" for line in kernel.splitlines(keepends=True))
    lines.append(";\n")
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=output.parent, delete=False
    ) as temporary:
        temporary.write("".join(lines))
        temporary_name = temporary.name
    os.replace(temporary_name, output)


if __name__ == "__main__":
    main()
