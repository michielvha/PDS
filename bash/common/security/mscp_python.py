"""Prepare verified native Python dependencies for the release-matched mSCP generator."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

from artifacts import TrustedDirectory, verify_source_tree
from dependencies import load_release_manifest
from mscp_bundle import MAX_TREE_BYTES, read_bundle
from mscp_generator import generate
from mscp_interpreter import PYTHON_VERSION
from profile_discovery import discover_profiles


MAX_WHEEL_BYTES = 128 * 1024 * 1024
DATA = Path(__file__).absolute().parent / "data"
PIN = re.compile(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9.+!-]+)")
HASH = re.compile(r"--hash=sha256:([a-f0-9]{64})")
RULE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}")


def canonical_package(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_wheel_lock(data):
    pins = {}
    for line in data.decode("ascii").splitlines():
        if not line or line.startswith("#"):
            continue
        requirement, *hashes = line.split()
        match = PIN.fullmatch(requirement)
        if match is None or not hashes or not all(HASH.fullmatch(item) for item in hashes):
            raise ValueError("Invalid mSCP dependency version or wheel checksum pin")
        name, version = match.groups()
        canonical = canonical_package(name)
        if canonical in pins:
            raise ValueError("Duplicate mSCP dependency pin")
        pins[canonical] = {"version": version, "hashes": {HASH.fullmatch(item).group(1) for item in hashes}}
    if not pins:
        raise ValueError("Empty mSCP dependency lock")
    return pins


def verify_wheels(directory, pins, destination=None):
    seen = set()
    for filename in os.listdir(directory.fd):
        parts = filename.split("-")
        if len(parts) < 5 or not filename.endswith(".whl"):
            raise ValueError("Unexpected artifact in the mSCP Python wheel directory")
        name, version = canonical_package(parts[0]), parts[1]
        pin = pins.get(name)
        if pin is None or version != pin["version"] or name in seen:
            raise ValueError("Unexpected or duplicate mSCP wheel version")
        content = directory.read(filename, max_bytes=MAX_WHEEL_BYTES)
        if hashlib.sha256(content).hexdigest() not in pin["hashes"]:
            raise ValueError("mSCP wheel differs from the independently pinned SHA-256")
        seen.add(name)
        if destination is not None:
            destination.write_new(filename, content)
    if seen != pins.keys():
        raise ValueError("Missing mSCP dependency wheel")
    directory.verify()


def python_command(executable, arguments, directory, *, input_data=None):
    environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "HOME": str(directory),
                   "TMPDIR": str(directory), "PIP_CONFIG_FILE": "/dev/null", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([executable, "-I", "-B", *arguments], env=environment, cwd=directory,
                            capture_output=True, input=input_data, timeout=360, check=False, umask=0o077)
    if result.returncode:
        raise ValueError(f"Pinned mSCP Python operation failed (exit {result.returncode}): {result.stderr.decode(errors='replace').strip()[-500:]}")
    return result.stdout


def prepare_dependencies(directory, source_id, *, offline=None):
    if platform.system() != "Darwin" or platform.python_version() != PYTHON_VERSION or platform.machine() not in ("arm64", "x86_64"):
        raise ValueError("Unsupported native mSCP Python interpreter")
    if source_id not in ("mscp-26", "mscp-27") or (source_id == "mscp-27" and platform.machine() != "arm64"):
        raise ValueError("Unsupported mSCP source and architecture combination")
    requirements_name = f"{source_id}-requirements.txt"
    with TrustedDirectory(DATA) as data:
        requirements = data.read(requirements_name)
    pins = parse_wheel_lock(requirements)
    with TrustedDirectory(directory, private=True) as root:
        root.write_new(requirements_name, requirements)
        with root.create_run("wheelhouse") as wheels:
            pip_options = ["--require-hashes", "--only-binary=:all:", "--no-deps", "--no-cache-dir", "-r", str(root.path / requirements_name)]
            if offline is not None:
                with TrustedDirectory(offline) as source:
                    verify_wheels(source, pins, destination=wheels)
            else:
                python_command(sys.executable, ["-m", "pip", "--isolated", "download", "--index-url", "https://pypi.org/simple",
                                                "--dest", str(wheels.path), *pip_options], root.path)
            verify_wheels(wheels, pins)
            environment = root.path / "venv"
            python_command(sys.executable, ["-m", "venv", "--copies", str(environment)], root.path)
            interpreter = str(environment / "bin/python3")
            python_command(interpreter, ["-m", "pip", "--isolated", "install", "--no-index", "--find-links", str(wheels.path),
                                         *pip_options], root.path)
            python_command(interpreter, ["-m", "pip", "--isolated", "check"], root.path)
            installed = json.loads(python_command(interpreter, ["-c", "import importlib.metadata as m,json,sys; "
                                                                "print(json.dumps({n:m.version(n) for n in sys.argv[1:]}))", *pins], root.path))
            if installed != {name: pin["version"] for name, pin in pins.items()}:
                raise ValueError("Installed mSCP dependency versions differ from the wheel lock")
            root.verify()
            return interpreter, installed


def baseline_inventory(source_directory, source_id, interpreter, destination):
    manifest = load_release_manifest()
    source_bundle = read_bundle(manifest, source_id, source_directory)
    tree = Path(source_directory).absolute() / source_id
    verify_source_tree(source_bundle, tree, max_file_bytes=MAX_TREE_BYTES)
    release = platform.mac_ver()[0].split(".")[0]
    if source_id != f"mscp-{release}":
        raise ValueError("mSCP source release does not match the native macOS host")
    host = {"id": "mscp-qualification", "family": "macos", "release": release, "role": "workstation",
            "architecture": "arm64" if platform.machine() == "arm64" else "x64"}
    providers = discover_profiles(host)[0]["providers"]
    content = next(provider["native_content"] for provider in providers if provider["id"] == "mscp")
    file_pin = manifest.require_repository_file(source_id, content["path"])
    if file_pin.sha256 != content["sha256"] or file_pin.release != content["source_release"]:
        raise ValueError("mSCP baseline differs from the trusted host profile")
    baseline = source_bundle["files"][tuple(content["path"].split("/"))][0]
    file_pin.verify(baseline)
    raw = python_command(interpreter, ["-c", "import json,sys,yaml; print(json.dumps(yaml.safe_load(sys.stdin.buffer)['profile']))"],
                         destination, input_data=baseline)
    groups = json.loads(raw)
    if not isinstance(groups, list) or any(not isinstance(group, dict) or not isinstance(group.get("rules"), list)
                                           or not all(isinstance(rule, str) and RULE_ID.fullmatch(rule) for rule in group["rules"]) for group in groups):
        raise ValueError("Unexpected mSCP baseline rule format")
    rules = [rule for group in groups for rule in group["rules"]]
    if len(rules) != content["inventory_count"] or len(rules) != len(set(rules)):
        raise ValueError("mSCP baseline differs from the pinned rule inventory")
    return {"source_id": source_id, "baseline_sha256": file_pin.sha256, "rules": rules}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_id", choices=("mscp-26", "mscp-27"))
    parser.add_argument("source_directory")
    parser.add_argument("destination")
    parser.add_argument("--offline")
    parser.add_argument("--generate-for-user")
    options = parser.parse_args()
    try:
        interpreter, installed = prepare_dependencies(options.destination, options.source_id, offline=options.offline)
        with TrustedDirectory(options.destination, private=True) as directory:
            inventory = baseline_inventory(options.source_directory, options.source_id, interpreter, directory.path)
            directory.write_new("inventory.json", json.dumps(inventory, indent=2).encode())
        print(json.dumps({"python": PYTHON_VERSION, "dependency_count": len(installed), "baseline_sha256": inventory["baseline_sha256"],
                          "rule_count": len(inventory["rules"])}, indent=2))
        if options.generate_for_user:
            generated = generate(options.source_directory, options.source_id, interpreter, options.destination, options.generate_for_user, inventory)
            print(json.dumps({key: value for key, value in generated.items() if not key.startswith("audit_")}, indent=2))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"PDS security mSCP Python: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
