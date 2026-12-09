# -*- coding: utf-8 -*-
"""End-to-end tests on synthetic containers (no game files needed)."""
from __future__ import annotations

import atexit
import json
import shutil
import struct
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "xbox2larp.py"
TMP_ROOT = ROOT / ".tmp"
TMP_ROOT.mkdir(exist_ok=True)

TITLE_ID = "7952987A"
SCID = "00000000-0000-0000-0000-00007952987a"
PROVIDER = "0009000000000001"


def workspace_tmp() -> Path:
    path = TMP_ROOT / f"case-{uuid.uuid4().hex[:10]}"
    path.mkdir(parents=True)
    atexit.register(lambda: shutil.rmtree(path, ignore_errors=True))
    return path


def fnv1a64(text: str) -> int:
    h = 0xCBF29CE484222325
    for byte in text.encode():
        h = ((h ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def cdir(name: str) -> str:
    return f"{name}~{fnv1a64(name):016x}"


def make_blobs(name: str, title: str, size: int, variant: str) -> tuple[bytes, bytes]:
    stamp = 1763700000
    data = bytearray(size)
    data[0:4] = b"ASAV"
    struct.pack_into("<I", data, 4, 2)
    a, b = (3, 1) if variant == "profile" else (1, 3)
    struct.pack_into("<II", data, 8, a, b)
    struct.pack_into("<I", data, 0x14, 368)
    struct.pack_into("<I", data, 0x20, stamp)
    encoded = title.encode("utf-16-le")
    data[0x28:0x28 + len(encoded)] = encoded

    header = bytearray(296)
    struct.pack_into("<II", header, 0, 6, size)
    struct.pack_into("<I", header, 0x10, stamp)
    struct.pack_into("<I", header, 0x20, size)
    name_enc = name.encode("utf-16-le")
    header[0x24:0x24 + len(name_enc)] = name_enc
    return bytes(data), bytes(header)


def build_download(base: Path) -> Path:
    entries = [
        ("0000-Player", "Player", "Player", 2012, "profile"),
        ("0001-SARC0000", "SARC0000", "渔过天晴", 4096, "chunk"),
        ("0002-SARC0015", "SARC0015", "(自动保存) 再会赫德", 2048, "chunk"),
        ("0003-SettingsProfileSettings", "SettingsProfileSettings",
         "Profile Settings", 733, "profile"),
    ]
    blobs = []
    for folder, name, title, size, variant in entries:
        data, header = make_blobs(name, title, size, variant)
        target = base / "editable" / folder
        target.mkdir(parents=True)
        (target / "0000-Save Game Data").write_bytes(data)
        (target / "0001-Save Game Header").write_bytes(header)
        blobs.append({"fileName": f"{name},savedgame", "displayName": name,
                      "size": size + 296})
    (base / "container-index.json").write_text(
        json.dumps([{"payload": {"blobs": blobs}}], ensure_ascii=False), encoding="utf-8")
    (base / "workspace.json").write_text(json.dumps({
        "target": {"title_id": "2035456122", "scid": SCID},
    }), encoding="utf-8")
    return base


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CLI), *args],
                          capture_output=True, text=True, encoding="utf-8")


class RoundTrip(unittest.TestCase):
    def test_convert_verify_install(self) -> None:
        tmp = workspace_tmp()
        download = build_download(tmp / "download")
        out = tmp / "out"

        result = run("convert", str(download), "--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)

        scid_dir = out / TITLE_ID / "saves" / PROVIDER / SCID
        player = scid_dir / cdir("Player") / "v1"
        self.assertTrue((player / "0").is_file())
        self.assertTrue((player / "1").is_file())
        self.assertEqual((player / "0").stat().st_size, 2012)
        self.assertTrue((scid_dir / cdir("SARC0015") / "v1").is_dir())

        result = run("verify", str(out), "--src", str(download))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0 problem(s)", result.stdout)

        report = json.loads((out / "import-report.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["containers"]), 4)

        # install must bump an existing v3 to v4 and back the old version up
        data_root = tmp / "data"
        dest = data_root / TITLE_ID / "saves" / PROVIDER / SCID
        old = dest / cdir("Player") / "v3"
        old.mkdir(parents=True)
        for blob in ("0", "1", "manifest"):
            (old / blob).write_bytes(b"old")

        common = ("install", str(out), "--data-root", str(data_root),
                  "--title-id", TITLE_ID, "--scid", SCID,
                  "--backup-root", str(tmp / "backups"))

        result = run(*common)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nothing written", result.stdout)

        result = run(*common, "--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((dest / cdir("Player") / "v4" / "0").is_file())
        self.assertTrue(list((tmp / "backups").glob("xbox-import-*/Player~*")))

    def test_exclude_and_manual_version(self) -> None:
        tmp = workspace_tmp()
        download = build_download(tmp / "download")
        out = tmp / "out"
        result = run("convert", str(download), "--out", str(out),
                     "--version", "7", "--exclude", "SettingsProfileSettings")
        self.assertEqual(result.returncode, 0, result.stderr)
        scid_dir = out / TITLE_ID / "saves" / PROVIDER / SCID
        self.assertFalse((scid_dir / cdir("SettingsProfileSettings")).exists())
        self.assertTrue((scid_dir / cdir("Player") / "v7").is_dir())

    def test_selftest(self) -> None:
        self.assertEqual(run("selftest").returncode, 0)


if __name__ == "__main__":
    unittest.main()
