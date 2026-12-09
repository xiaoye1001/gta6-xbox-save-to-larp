#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xbox2larp - move a Grand Theft Auto VI save between an Xbox cloud save and
the PC compatibility layer (larp / VIctory family).

The Xbox cloud save (as downloaded by Save Garage) and the PC layer's save
folder hold the same blobs; only the packaging differs:

    Save Garage                     larp / VIctory
    ------------------------------  ------------------------------------------
    <c>/0000-Save Game Data    -->  <saves>/<provider>/<scid>/<Name>~<hash>/v<N>/0
    <c>/0001-Save Game Header  -->  <saves>/<provider>/<scid>/<Name>~<hash>/v<N>/1
                                    <saves>/<provider>/<scid>/<Name>~<hash>/v<N>/manifest

<Name>  container name, exact case ("Player", "SARC0000", ...)
<hash>  64-bit FNV-1a of the UTF-8 name, 16 lowercase hex digits
v<N>    commit counter: the runtime opens the highest v<N> whose blob 0
        starts with "ASAV", so an imported version must outrank the old ones
manifest  four length-prefixed UTF-8 strings:
          container name, display name, blob 0 name, blob 1 name

Commands
    info     list the containers in a Save Garage download
    convert  write the layer's save layout
    verify   check a converted tree against its source, byte for byte
    install  back up and install a converted tree into the layer's folder

Examples
    python xbox2larp.py info    "<download>"
    python xbox2larp.py convert "<download>" --out staging
    python xbox2larp.py verify  staging --src "<download>"
    python xbox2larp.py install staging --data-root "D:/GTA6/LauncherVI"
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

FNV_OFFSET = 0xCBF29CE484222325
FNV_PRIME = 0x100000001B3
MASK64 = (1 << 64) - 1

HEADER_SIZE = 296
DATA_BLOB = "Save Game Data"
HEADER_BLOB = "Save Game Header"
PROVIDER = "0009000000000001"


# --------------------------------------------------------------------------- #
# container format helpers
# --------------------------------------------------------------------------- #
def fnv1a64(data: bytes) -> int:
    h = FNV_OFFSET
    for byte in data:
        h = ((h ^ byte) * FNV_PRIME) & MASK64
    return h


def container_dir_name(name: str) -> str:
    return f"{name}~{fnv1a64(name.encode('utf-8')):016x}"


def read_utf16(buf: bytes, offset: int, chars: int = 130) -> str:
    text = buf[offset:offset + chars * 2].decode("utf-16-le", "replace")
    return text.split("\x00", 1)[0]


def make_manifest(container: str, display: str) -> bytes:
    out = bytearray()
    for text in (container, display, DATA_BLOB, HEADER_BLOB):
        raw = text.encode("utf-8")
        out += struct.pack("<I", len(raw)) + raw
    return bytes(out)


def parse_manifest(raw: bytes) -> list[str]:
    out, i = [], 0
    while i < len(raw):
        if i + 4 > len(raw):
            raise ValueError("truncated manifest")
        (size,) = struct.unpack("<I", raw[i:i + 4])
        i += 4
        if i + size > len(raw):
            raise ValueError("manifest string runs past the end")
        out.append(raw[i:i + size].decode("utf-8"))
        i += size
    return out


@dataclass
class Container:
    name: str
    display: str
    data: bytes
    header: bytes
    title: str = ""
    stamp: int = 0
    variant: str = ""

    @property
    def dir_name(self) -> str:
        return container_dir_name(self.name)

    @property
    def when(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.stamp, dt.timezone.utc).astimezone()

    @classmethod
    def load(cls, name: str, display: str, data: bytes, header: bytes) -> "Container":
        if len(data) < 0x30 or data[:4] != b"ASAV":
            raise ValueError(f"{name}: Save Game Data is not an ASAV payload")
        if len(header) != HEADER_SIZE:
            raise ValueError(f"{name}: Save Game Header is {len(header)} bytes, expected 296")
        fmt, field8, field12 = struct.unpack("<3I", data[4:0x10])
        (stamp,) = struct.unpack("<I", data[0x20:0x24])
        h_ver, h_size = struct.unpack("<2I", header[0:8])
        (h_stamp,) = struct.unpack("<I", header[0x10:0x14])
        if fmt != 2:
            raise ValueError(f"{name}: unexpected ASAV version {fmt}")
        if h_size != len(data):
            raise ValueError(
                f"{name}: header declares {h_size} bytes, payload is {len(data)}")
        if h_stamp != stamp:
            raise ValueError(f"{name}: header and payload timestamps differ")
        return cls(name=name, display=display, data=data, header=header,
                   title=read_utf16(data, 0x28), stamp=stamp,
                   variant=f"{field8}/{field12}")


# --------------------------------------------------------------------------- #
# Save Garage download
# --------------------------------------------------------------------------- #
@dataclass
class CloudSave:
    root: Path
    containers: list[Container] = field(default_factory=list)
    title_id: str = ""
    scid: str = ""

    @classmethod
    def open(cls, root: Path) -> "CloudSave":
        editable = root / "editable"
        if not editable.is_dir():
            raise SystemExit(f"{root}: no 'editable' folder - is this a Save Garage download?")
        save = cls(root=root)
        save._read_workspace()
        displays = save._read_displays()
        for entry in sorted(editable.iterdir()):
            if not entry.is_dir():
                continue
            data_path = entry / "0000-Save Game Data"
            header_path = entry / "0001-Save Game Header"
            if not data_path.is_file() or not header_path.is_file():
                print(f"  ! {entry.name}: blob files missing, skipped", file=sys.stderr)
                continue
            name = entry.name.split("-", 1)[1] if "-" in entry.name else entry.name
            try:
                save.containers.append(Container.load(
                    name, displays.get(name, name),
                    data_path.read_bytes(), header_path.read_bytes()))
            except ValueError as exc:
                print(f"  ! {exc}", file=sys.stderr)
        if not save.containers:
            raise SystemExit("no readable containers found")
        return save

    def _read_workspace(self) -> None:
        path = self.root / "workspace.json"
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        target = data.get("target", {})
        try:
            self.title_id = f"{int(target.get('title_id', 0)):08X}"
        except (TypeError, ValueError):
            pass
        self.scid = target.get("scid") or ""

    def _read_displays(self) -> dict[str, str]:
        path = self.root / "container-index.json"
        result: dict[str, str] = {}
        if not path.is_file():
            return result
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return result
        for item in entries:
            payload = item.get("payload", item)
            for blob in payload.get("blobs", []):
                name = blob.get("fileName", "").split(",", 1)[0]
                if name:
                    result[name] = blob.get("displayName") or name
        return result


# --------------------------------------------------------------------------- #
# layer save tree
# --------------------------------------------------------------------------- #
def versions_of(path: Path) -> list[int]:
    if not path.is_dir():
        return []
    out = []
    for entry in path.iterdir():
        if entry.is_dir() and entry.name[:1] == "v" and entry.name[1:].isdigit():
            out.append(int(entry.name[1:]))
    return sorted(out)


def newest_version(path: Path) -> int | None:
    """Highest v<N> that looks committed (blob 0 is ASAV, manifest present)."""
    best = None
    for n in versions_of(path):
        vdir = path / f"v{n}"
        if not (vdir / "manifest").is_file() or not (vdir / "0").is_file():
            continue
        with (vdir / "0").open("rb") as handle:
            if handle.read(4) != b"ASAV":
                continue
        best = n
    return best


def save_root(data_root: Path, title_id: str, scid: str, provider: str = PROVIDER) -> Path:
    return data_root / title_id / "saves" / provider / scid


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def cmd_info(args: argparse.Namespace) -> int:
    save = CloudSave.open(Path(args.source))
    print(f"title : {save.title_id or '?'}   scid: {save.scid or '?'}")
    print(f"{'container':26} {'variant':7} {'bytes':>9}  {'saved at':16}  title")
    for c in save.containers:
        print(f"{c.name:26} {c.variant:7} {len(c.data):>9}  "
              f"{c.when:%Y-%m-%d %H:%M}  {c.title}")
    print(f"\n{len(save.containers)} containers; target folders:")
    for c in save.containers:
        print(f"  {c.dir_name}")
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    save = CloudSave.open(Path(args.source))
    title_id = args.title_id or save.title_id or "7952987A"
    scid = args.scid or save.scid or "00000000-0000-0000-0000-00007952987a"
    out = Path(args.out)
    target_scid = save_root(out, title_id, scid, args.provider)
    continue_from = Path(args.version_from) if args.version_from else None
    report = []

    for c in save.containers:
        if c.name in args.exclude:
            print(f"  - {c.name}: excluded")
            continue
        cdir = target_scid / c.dir_name
        if args.version is not None:
            version = args.version
        elif continue_from:
            version = (max(versions_of(continue_from / c.dir_name)) + 1
                       if versions_of(continue_from / c.dir_name) else 1)
        else:
            version = (max(versions_of(cdir)) + 1) if versions_of(cdir) else 1
        vdir = cdir / f"v{version}"
        manifest = make_manifest(c.name, c.display)
        report.append({
            "container": c.name,
            "directory": c.dir_name,
            "display": c.display,
            "title": c.title,
            "saved_at": c.when.isoformat(),
            "version": version,
            "blobs": {
                "0": {"name": DATA_BLOB, "size": len(c.data),
                      "sha256": hashlib.sha256(c.data).hexdigest()},
                "1": {"name": HEADER_BLOB, "size": len(c.header),
                      "sha256": hashlib.sha256(c.header).hexdigest()},
                "manifest": {"size": len(manifest),
                             "sha256": hashlib.sha256(manifest).hexdigest()},
            },
        })
        if args.dry_run:
            print(f"  ~ {c.dir_name}/v{version}")
            continue
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "0").write_bytes(c.data)
        (vdir / "1").write_bytes(c.header)
        (vdir / "manifest").write_bytes(manifest)
        print(f"  + {c.name:26} -> {c.dir_name}/v{version}")

    if args.dry_run:
        print(f"\ndry run: {len(report)} containers, nothing written")
        return 0
    out.mkdir(parents=True, exist_ok=True)
    payload = {"source": str(save.root), "target": str(target_scid),
               "title_id": title_id, "provider": args.provider, "scid": scid,
               "containers": report}
    (out / "import-report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{len(report)} containers -> {target_scid}")
    return 0


def holds_containers(path: Path) -> bool:
    return path.is_dir() and any(c.is_dir() and "~" in c.name for c in path.iterdir())


def container_dirs(root: Path) -> list[Path]:
    """Every directory that directly holds <container>~<hash> folders."""
    return sorted({c.parent for c in root.rglob("*~*") if c.is_dir()})


def cmd_verify(args: argparse.Namespace) -> int:
    save = CloudSave.open(Path(args.source)) if args.source else None
    by_name = {c.name: c for c in save.containers} if save else {}
    root = Path(args.tree)
    problems, checked = [], 0
    for base in container_dirs(root):
        print(f"\n{base}")
        for cdir in sorted(p for p in base.iterdir() if p.is_dir() and "~" in p.name):
            name = cdir.name.split("~", 1)[0]
            if cdir.name != container_dir_name(name):
                problems.append(f"{cdir.name}: directory hash does not match FNV-1a")
            version = newest_version(cdir)
            if version is None:
                problems.append(f"{cdir.name}: no committed version")
                continue
            vdir = cdir / f"v{version}"
            data = (vdir / "0").read_bytes()
            header = (vdir / "1").read_bytes()
            manifest = parse_manifest((vdir / "manifest").read_bytes())
            if len(manifest) != 4 or manifest[0] != name or \
                    manifest[2] != DATA_BLOB or manifest[3] != HEADER_BLOB:
                problems.append(f"{cdir.name}: bad manifest {manifest}")
            if len(header) != HEADER_SIZE or data[:4] != b"ASAV":
                problems.append(f"{cdir.name}: wrong blob shape")
            source = by_name.get(name)
            if source and (data != source.data or header != source.header):
                problems.append(f"{cdir.name}: bytes differ from the source")
            checked += 1
            print(f"  {cdir.name:36} v{version:<4} {len(data):>8} B  {read_utf16(data, 0x28)}")
    print(f"\n{checked} containers checked, {len(problems)} problem(s)")
    for problem in problems:
        print(f"  ! {problem}")
    return 1 if problems else 0


def cmd_install(args: argparse.Namespace) -> int:
    tree = Path(args.tree)
    candidates = container_dirs(tree)
    if not candidates:
        raise SystemExit(f"{tree}: no folder holding <container>~<hash> directories")
    source_scid = next((p for p in candidates if p.name == args.scid), candidates[0])
    dest_scid = save_root(Path(args.data_root), args.title_id, args.scid, args.provider)
    if not dest_scid.is_dir():
        raise SystemExit(f"{dest_scid}: layer save folder not found "
                         f"(pass --data-root / --title-id / --scid)")

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = Path(args.backup_root or (dest_scid.parent.parent.parent / "save-backups")) / \
        f"xbox-import-{stamp}"

    plan = []
    for cdir in sorted(p for p in source_scid.iterdir() if p.is_dir() and "~" in p.name):
        name = cdir.name.split("~", 1)[0]
        if name in args.exclude:
            print(f"  - {name}: excluded")
            continue
        version = newest_version(cdir)
        if version is None:
            continue
        dest = dest_scid / cdir.name
        existing = versions_of(dest)
        plan.append((cdir / f"v{version}", dest, (max(existing) + 1) if existing else 1,
                     max(existing) if existing else None))

    print(f"source : {source_scid}")
    print(f"target : {dest_scid}")
    print(f"backup : {backup}")
    for _, dest, next_v, old in plan:
        print(f"  {dest.name:36} existing={'v%d' % old if old else 'none':6} -> v{next_v}")

    if not args.apply:
        print("\ndry run: nothing written (pass --apply to install)")
        return 0

    backup.mkdir(parents=True, exist_ok=True)
    for source_v, dest, next_v, _ in plan:
        if dest.is_dir():
            shutil.copytree(dest, backup / dest.name, dirs_exist_ok=True)
        out_v = dest / f"v{next_v}"
        out_v.mkdir(parents=True, exist_ok=True)
        for blob in ("0", "1", "manifest"):
            (out_v / blob).write_bytes((source_v / blob).read_bytes())
            if sha256(out_v / blob) != sha256(source_v / blob):
                raise SystemExit(f"verify failed: {out_v / blob}")
        print(f"  installed {dest.name} -> v{next_v}")
    print(f"\n{len(plan)} containers installed; backup in {backup}")
    return 0


def cmd_selftest(_: argparse.Namespace) -> int:
    vectors = {
        "Player": "333dc56ddffd8ea0",
        "SARC0000": "f3a9b4e1a0576c96",
        "SARC0001": "f3a9b5e1a0576e49",
        "SARC0002": "f3a9b2e1a0576930",
        "SARC0015": "f3ad35e1a05a7da0",
        "SettingsProfileSettings": "0b4e25fca06268d0",
    }
    bad = 0
    for name, expect in vectors.items():
        got = f"{fnv1a64(name.encode()):016x}"
        ok = got == expect
        bad += 0 if ok else 1
        print(f"  {'ok  ' if ok else 'FAIL'} {name:26} {got}")
    manifest = make_manifest("Player", "Player")
    ok = parse_manifest(manifest) == ["Player", "Player", DATA_BLOB, HEADER_BLOB]
    print(f"  {'ok  ' if ok else 'FAIL'} manifest round trip ({len(manifest)} bytes)")
    return 1 if bad or not ok else 0


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="xbox2larp",
        description="Convert GTA VI saves between Xbox cloud saves and the "
                    "larp / VIctory PC compatibility layer.")
    sub = ap.add_subparsers(dest="command", required=True)

    info = sub.add_parser("info", help="list the containers in a Save Garage download")
    info.add_argument("source")
    info.set_defaults(func=cmd_info)

    conv = sub.add_parser("convert", help="write the layer's save layout")
    conv.add_argument("source")
    conv.add_argument("--out", required=True, help="staging folder")
    conv.add_argument("--title-id", help="8 hex digits (default: read from workspace.json)")
    conv.add_argument("--scid", help="service config id (default: read from workspace.json)")
    conv.add_argument("--provider", default=PROVIDER)
    conv.add_argument("--version", type=int, help="force one v<N> for every container")
    conv.add_argument("--version-from", help="existing <scid> folder; continue its counters")
    conv.add_argument("--exclude", action="append", default=[],
                      help="container to skip (repeatable), e.g. SettingsProfileSettings")
    conv.add_argument("--dry-run", action="store_true")
    conv.set_defaults(func=cmd_convert)

    ver = sub.add_parser("verify", help="check a converted tree, byte for byte")
    ver.add_argument("tree")
    ver.add_argument("--src", dest="source", help="Save Garage download to compare against")
    ver.set_defaults(func=cmd_verify)

    inst = sub.add_parser("install", help="back up and install into the layer's folder")
    inst.add_argument("tree")
    inst.add_argument("--data-root", required=True,
                      help='folder holding <TITLEID>\\saves (e.g. "D:/GTA6/LauncherVI")')
    inst.add_argument("--title-id", required=True)
    inst.add_argument("--scid", required=True)
    inst.add_argument("--provider", default=PROVIDER)
    inst.add_argument("--backup-root")
    inst.add_argument("--exclude", action="append", default=[])
    inst.add_argument("--apply", action="store_true")
    inst.set_defaults(func=cmd_install)

    st = sub.add_parser("selftest", help="run the built-in format checks")
    st.set_defaults(func=cmd_selftest)
    return ap


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
