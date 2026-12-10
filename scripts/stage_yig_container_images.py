#!/usr/bin/env python3
"""Download trace-referenced Docker Hub images into a deduplicated OCI layout."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import time
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
ACCEPT = ", ".join(("application/vnd.oci.image.index.v1+json",
                   "application/vnd.docker.distribution.manifest.list.v2+json",
                   "application/vnd.oci.image.manifest.v1+json",
                   "application/vnd.docker.distribution.manifest.v2+json"))


def fetch(url, headers):
    for attempt in range(8):
        try:
            with urlopen(Request(url, headers=headers), timeout=60) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 7:
                raise
            print(f"Registry returned {exc.code}; retrying in 60 seconds", flush=True)
            time.sleep(60)


def store_blob(output, digest, url, headers, size):
    algorithm, key = digest.split(":")
    if algorithm != "sha256":
        raise ValueError(f"unsupported digest {digest}")
    target = output / "blobs/sha256" / key
    if target.is_file() and target.stat().st_size == size:
        return
    if shutil.disk_usage(output).free < size + 1024**3:
        raise ValueError("less than one GiB of free staging capacity after this blob")
    temporary = target.with_suffix(".part")
    for attempt in range(3):
        try:
            hasher = hashlib.sha256()
            with urlopen(Request(url, headers=headers), timeout=120) as response, temporary.open("wb") as stream:
                while True:
                    block = response.read(4 * 1024**2)
                    if not block:
                        break
                    stream.write(block)
                    hasher.update(block)
            if hasher.hexdigest() != key or temporary.stat().st_size != size:
                raise ValueError("download failed digest or size verification")
            temporary.replace(target)
            return
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--traces", type=Path, default=ROOT / "traces/yig")
    parser.add_argument("--output", type=Path, default=ROOT / "traces/yig-oci-images")
    parser.add_argument("--limit", type=int, help="stage only the first N distinct images")
    args = parser.parse_args()
    images = sorted({json.loads(path.read_text())["info"]["config"]["environment"]["image"]
                     for path in args.traces.rglob("*.traj.json")})
    if not images or (args.limit is not None and args.limit < 1):
        parser.error("requires trajectories and a positive limit")
    (args.output / "blobs/sha256").mkdir(parents=True, exist_ok=True)
    (args.output / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}\n')
    index_file = args.output / "index.json"
    index = json.loads(index_file.read_text()) if index_file.is_file() else {"schemaVersion": 2, "manifests": []}
    completed = {row["annotations"]["org.opencontainers.image.ref.name"] for row in index["manifests"]}
    for reference in images[:args.limit]:
        if reference in completed:
            continue
        short = reference.removeprefix("docker.io/")
        repository, tag = short.rsplit(":", 1)
        query = urlencode({"service": "registry.docker.io", "scope": f"repository:{repository}:pull"})
        token = json.loads(fetch("https://auth.docker.io/token?" + query, {}))["token"]
        headers = {"Authorization": "Bearer " + token, "Accept": ACCEPT}
        base = f"https://registry-1.docker.io/v2/{repository}"
        body = fetch(base + "/manifests/" + tag, headers)
        manifest = json.loads(body)
        if "manifests" in manifest:
            platform = next(row for row in manifest["manifests"] if
                            row.get("platform", {}).get("architecture") == "amd64" and
                            row["platform"].get("os") == "linux")
            body = fetch(base + "/manifests/" + platform["digest"], headers)
            if "sha256:" + hashlib.sha256(body).hexdigest() != platform["digest"]:
                raise ValueError("manifest digest mismatch")
            manifest = json.loads(body)
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        print(f"Staging {reference}", flush=True)
        for blob in [manifest["config"], *manifest["layers"]]:
            store_blob(args.output, blob["digest"], base + "/blobs/" + blob["digest"], headers, blob["size"])
        (args.output / "blobs/sha256" / digest.split(":")[1]).write_bytes(body)
        descriptor = {"mediaType": manifest["mediaType"], "digest": digest, "size": len(body),
                      "annotations": {"org.opencontainers.image.ref.name": reference}}
        index["manifests"] = [row for row in index["manifests"]
                              if row.get("annotations", {}).get("org.opencontainers.image.ref.name") != reference]
        index["manifests"].append(descriptor)
        pending = index_file.with_suffix(".tmp")
        pending.write_text(json.dumps(index, indent=2) + "\n")
        pending.replace(index_file)
        print(f"Staged {reference} {digest}", flush=True)
    print(f"{len(index['manifests'])} complete images in {args.output}", flush=True)


if __name__ == "__main__":
    main()
