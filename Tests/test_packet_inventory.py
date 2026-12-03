import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from tools.packet_inventory import MANIFEST, packet_inventory


def test_support_example_matches_bundled_sample():
    root = Path(__file__).resolve().parents[1]
    support = (root / "SUPPORT.md").read_text(encoding="utf-8")
    example = support.split("```json\n", 1)[1].split("```", 1)[0]
    archive = root / "docs/assets/downloads/gainz-synthetic-audit-packet-sample.zip"
    assert packet_inventory(archive) == json.loads(example)


def test_cli_missing_packet_does_not_echo_path(tmp_path):
    script = Path(__file__).resolve().parents[1] / "tools" / "packet_inventory.py"
    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path / "private-client.zip")],
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Check that it exists and is readable" in result.stderr
    assert "private-client" not in result.stderr


def test_cli_returns_only_counts_and_no_private_paths(tmp_path):
    script = Path(__file__).resolve().parents[1] / "tools" / "packet_inventory.py"
    archive = tmp_path / "packet.zip"
    with ZipFile(archive, "w") as z:
        z.writestr(MANIFEST, "status,source_path\nREFERENCE_ONLY,private/client-return.pdf\n")
    result = subprocess.run(
        [sys.executable, str(script), str(archive)], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "manifest_counts": {"generated": 0, "copied": 0, "reference_only": 1, "missing": 0},
    }
    assert result.stderr == ""


def test_folder_and_zip_match_without_following_paths(tmp_path):
    manifest = tmp_path / MANIFEST
    manifest.parent.mkdir()
    manifest.write_text("status,source_path\nREFERENCE_ONLY,absent.pdf\nCOPIED,private.csv\n")
    archive = tmp_path / "sample.zip"
    with ZipFile(archive, "w") as z:
        z.write(manifest, MANIFEST)
    expected = {"schema_version": 1, "manifest_counts": {
        "generated": 0, "copied": 1, "reference_only": 1, "missing": 0}}
    assert packet_inventory(tmp_path) == packet_inventory(archive) == expected


@pytest.mark.parametrize("manifest", ["source_path\nx", "status\nNEW_STATE", "status,role\nCOPIED"])
def test_unrecognized_schema_fails(tmp_path, manifest):
    path = tmp_path / MANIFEST
    path.parent.mkdir()
    path.write_text(manifest)
    with pytest.raises(ValueError):
        packet_inventory(tmp_path)
