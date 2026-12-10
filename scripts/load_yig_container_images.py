#!/usr/bin/env python3
"""Load staged YIG images into Docker, verifying layers and reserving disk space."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]


def blob(root, digest):
    algorithm, key = digest.split(":")
    if algorithm != "sha256":
        raise ValueError(f"unsupported digest: {digest}")
    return root / "blobs" / algorithm / key


def verified_bytes(path, digest):
    data = path.read_bytes()
    if "sha256:" + hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"digest mismatch: {path}")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "traces/yig-oci-images")
    parser.add_argument("--report", type=Path, default=ROOT / "traces/yig-image-loading.json")
    parser.add_argument("--reserve-gib", type=float, default=3)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.reserve_gib < 0 or (args.limit is not None and args.limit < 1):
        parser.error("reserve must be nonnegative and limit positive")
    docker = ["sudo", "-n", "docker"]
    images = json.loads((args.source / "index.json").read_text())["manifests"]
    report = json.loads(args.report.read_text()) if args.report.is_file() else {}
    known = set()
    local = subprocess.check_output([*docker, "image", "ls", "--quiet", "--no-trunc"], text=True).split()
    if local:
        for image in json.loads(subprocess.check_output([*docker, "image", "inspect", *set(local)], text=True)):
            known.update(image.get("RootFS", {}).get("Layers", []))
    loaded = 0
    for descriptor in images:
        reference = descriptor["annotations"]["org.opencontainers.image.ref.name"]
        manifest = json.loads(verified_bytes(blob(args.source, descriptor["digest"]), descriptor["digest"]))
        config_digest = manifest["config"]["digest"]
        config = verified_bytes(blob(args.source, config_digest), config_digest)
        present = subprocess.run([*docker, "image", "inspect", "--format", "{{.Id}}", reference],
                                 text=True, capture_output=True)
        if present.returncode == 0 and present.stdout.strip() == config_digest:
            report[reference] = {"status": "loaded", "image_id": config_digest}
            continue
        diff_ids = json.loads(config)["rootfs"]["diff_ids"]
        if len(diff_ids) != len(manifest["layers"]):
            raise ValueError(f"invalid diff ID count: {reference}")
        print(f"Checking uncompressed layer sizes for {reference}", flush=True)
        layers = []
        for layer, expected in zip(manifest["layers"], diff_ids):
            path = blob(args.source, layer["digest"])
            compressed = "gzip" in layer["mediaType"]
            digest, length = hashlib.sha256(), 0
            opener = gzip.open if compressed else open
            with opener(path, "rb") as stream:
                while True:
                    data = stream.read(8 * 1024**2)
                    if not data:
                        break
                    digest.update(data)
                    length += len(data)
            if "sha256:" + digest.hexdigest() != expected:
                raise ValueError(f"uncompressed layer digest mismatch: {path}")
            layers.append((path, opener, length, expected))
        # Reserve room for both layer extraction and import's temporary copy.
        needed = 2 * sum(length for _, _, length, diff_id in layers if diff_id not in known)
        available = shutil.disk_usage("/var/lib/docker").free
        if available < needed + args.reserve_gib * 1024**3:
            report[reference] = {"status": "insufficient-disk", "free_bytes": available,
                                 "required_bytes_with_import_headroom": needed,
                                 "reserve_bytes": int(args.reserve_gib * 1024**3)}
            args.report.write_text(json.dumps(report, indent=2) + "\n")
            print(f"Stopped before loading {reference}: insufficient disk headroom", flush=True)
            return 2
        print(f"Loading {reference}", flush=True)
        proc = subprocess.Popen([*docker, "load"], stdin=subprocess.PIPE)
        try:
            with tarfile.open(fileobj=proc.stdin, mode="w|") as archive:
                def add(name, data):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                config_name = config_digest.split(":")[1] + ".json"
                add(config_name, config)
                names = []
                for path, opener, length, diff_id in layers:
                    name = diff_id.split(":")[1] + "/layer.tar"
                    names.append(name)
                    info = tarfile.TarInfo(name)
                    info.size = length
                    with opener(path, "rb") as stream:
                        archive.addfile(info, stream)
                add("manifest.json", json.dumps([{"Config": config_name, "RepoTags": [reference.removeprefix("docker.io/")],
                                                 "Layers": names}]).encode())
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError(f"docker load failed: {reference}")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
        actual = subprocess.check_output([*docker, "image", "inspect", "--format", "{{.Id}}",
                                          reference], text=True).strip()
        if actual != config_digest:
            raise ValueError(f"loaded image ID mismatch: {reference}")
        known.update(diff_ids)
        report[reference] = {"status": "loaded", "image_id": actual, "manifest_digest": descriptor["digest"]}
        args.report.write_text(json.dumps(report, indent=2) + "\n")
        loaded += 1
        if args.limit is not None and loaded >= args.limit:
            break
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{sum(row['status'] == 'loaded' for row in report.values())} images loaded", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
