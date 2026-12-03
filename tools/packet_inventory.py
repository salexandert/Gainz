"""Read a Gainz packet's evidence inventory without opening any evidence files."""

import argparse
import csv
import io
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile


MANIFEST = "03_manifests/evidence_manifest.csv"
MAX_BYTES = 8 * 1024 * 1024


def packet_inventory(packet):
    """Return v1 manifest row counts from an exported folder or root-layout ZIP."""
    path = Path(packet)
    if path.is_dir():
        with (path / MANIFEST).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    else:
        with ZipFile(path) as archive:
            matches = [entry for entry in archive.infolist() if entry.filename == MANIFEST]
            if len(matches) != 1:
                raise ValueError("Expected exactly one root-level evidence manifest.")
            with archive.open(matches[0]) as stream:
                raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Evidence manifest exceeds the supported size.")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if (reader.fieldnames or []).count("status") != 1:
        raise ValueError("Expected a single status column.")
    counts = dict.fromkeys(("generated", "copied", "reference_only", "missing"), 0)
    for row in reader:
        status = (row["status"] or "").lower()
        if status == "reference":
            status = "reference_only"
        if status not in counts or None in row or None in row.values():
            raise ValueError(f"Unsupported or incomplete manifest row near line {reader.line_num}.")
        counts[status] += 1
    return {"schema_version": 1, "manifest_counts": counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", help="Exported packet folder or sample ZIP")
    try:
        print(json.dumps(packet_inventory(parser.parse_args().packet), indent=2))
    except OSError:
        parser.exit(1, "Cannot open packet or manifest. Check that it exists and is readable.\n")
    except (ValueError, RuntimeError, BadZipFile, csv.Error):
        parser.exit(1, "Cannot read packet inventory: invalid or unsupported packet manifest.\n")
