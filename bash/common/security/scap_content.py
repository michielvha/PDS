"""Verify a pinned SCAP data stream before staging its source inventory."""

import hashlib
import io
import tarfile
import xml.etree.ElementTree as ET

from artifacts import TrustedDirectory
from dependencies import MAX_ASSET_BYTES, SAFE_ID


MAX_DATASTREAM_BYTES = 64 * 1024 * 1024
XCCDF = "{http://checklists.nist.gov/xccdf/1.2}"


def inspect_datastream(data, content):
    """List the benchmark rules and profile directives from verified bytes.

    Selection directives preserve the source profile's exact representation.
    Effective selection and applicability require the qualified native engine.
    """
    digest = hashlib.sha256(data).hexdigest()
    if digest != content["sha256"]:
        raise ValueError("SCAP data stream does not match the pinned SHA-256")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError("Invalid SCAP data stream XML") from error
    benchmarks = [benchmark for benchmark in root.iter(XCCDF + "Benchmark") if benchmark.get("id") == content["benchmark_id"]]
    if len(benchmarks) != 1:
        raise ValueError("Expected exactly one pinned XCCDF benchmark")
    benchmark = benchmarks[0]
    rule_ids = [rule.get("id") for rule in benchmark.iter(XCCDF + "Rule")]
    if (len(rule_ids) != content["inventory_count"] or not all(rule_ids)
            or len(rule_ids) != len(set(rule_ids))):
        raise ValueError("SCAP benchmark inventory differs from the pinned rule count or contains invalid IDs")
    profile_id = content["native_profile"]["id"]
    profiles = [profile for profile in benchmark.findall(XCCDF + "Profile") if profile.get("id") == profile_id]
    if len(profiles) != 1:
        raise ValueError("Expected exactly one pinned XCCDF profile")
    profile = profiles[0]
    selections = []
    seen = set()
    for selection in profile.findall(XCCDF + "select"):
        rule_id = selection.get("idref")
        selected = selection.get("selected")
        if not rule_id or rule_id in seen or selected not in ("true", "false", "1", "0"):
            raise ValueError("Invalid or conflicting XCCDF profile selection directive")
        seen.add(rule_id)
        selections.append({"id": rule_id, "selected": selected in ("true", "1")})
    return {
        "sha256": digest,
        "benchmark_id": content["benchmark_id"],
        "profile_id": profile_id,
        "extends": profile.get("extends"),
        "rules": rule_ids,
        "selections": selections,
    }


def stage_datastream(archive_pin, content, archive_directory, destination):
    """Stage one exact archive member, consuming no other archive paths."""
    member_name = content["archive_member"]
    if archive_pin.id != content["source_id"] or not all(SAFE_ID.fullmatch(part) for part in member_name.split("/")):
        raise ValueError("Invalid data stream source or archive member name")
    with TrustedDirectory(archive_directory) as directory:
        archive_data = archive_pin.verify(directory.read(archive_pin.asset_name, max_bytes=MAX_ASSET_BYTES))
    data = None
    with tarfile.open(fileobj=io.BytesIO(archive_data), mode="r|gz") as archive:
        for member in archive:
            if member.name != member_name:
                continue
            if data is not None or not member.isfile() or not 0 < member.size <= MAX_DATASTREAM_BYTES:
                raise ValueError("Expected exactly one regular pinned SCAP data stream member")
            with archive.extractfile(member) as stream:
                data = stream.read(MAX_DATASTREAM_BYTES + 1)
            if len(data) != member.size:
                raise ValueError("Incomplete SCAP data stream archive member")
    if data is None:
        raise ValueError("Pinned SCAP data stream archive member is missing")
    result = inspect_datastream(data, content)
    name = member_name.rsplit("/", 1)[-1]
    with TrustedDirectory(destination, private=True) as directory:
        directory.write_new(name, data)
    result["artifact"] = name
    return result
