"""Verify a pinned SCAP data stream before staging its source inventory."""

import hashlib
import io
import tarfile
import xml.etree.ElementTree as ET

from artifacts import TrustedDirectory
from dependencies import MAX_ASSET_BYTES, SAFE_ID


MAX_DATASTREAM_BYTES = 64 * 1024 * 1024
XCCDF = "{http://checklists.nist.gov/xccdf/1.2}"


def native_boolean(value):
    if value not in ("true", "false", "1", "0"):
        raise ValueError("Invalid XCCDF selection attribute")
    return value in ("true", "1")


def selected_rule_ids(benchmark, profile):
    """Resolve explicit profile selectors and ancestor selection in pinned XML."""
    nodes = {}
    clusters = {}

    def collect(parent, ancestors):
        for item in parent:
            if item.tag not in (XCCDF + "Group", XCCDF + "Rule"):
                continue
            identifier = item.get("id")
            if not identifier or identifier in nodes:
                raise ValueError("Invalid XCCDF group or rule identity")
            nodes[identifier] = (item, tuple(ancestors))
            cluster = item.get("cluster-id")
            if cluster:
                clusters.setdefault(cluster, []).append(identifier)
            if item.tag == XCCDF + "Group":
                collect(item, (*ancestors, identifier))

    collect(benchmark, ())
    profiles = {item.get("id"): item for item in benchmark.findall(XCCDF + "Profile")}
    chain = []
    seen = set()
    current = profile
    while current is not None:
        identifier = current.get("id")
        if not identifier or identifier in seen:
            raise ValueError("Ambiguous XCCDF profile inheritance")
        seen.add(identifier)
        chain.append(current)
        parent = current.get("extends")
        if parent and parent not in profiles:
            raise ValueError("Missing parent XCCDF profile")
        current = profiles[parent] if parent else None
    selected = {identifier: native_boolean(item.get("selected", "true")) for identifier, (item, _) in nodes.items()}
    for current in reversed(chain):
        local = set()
        for directive in current.findall(XCCDF + "select"):
            reference = directive.get("idref")
            if not reference or reference in local or (reference in nodes and reference in clusters):
                raise ValueError("Ambiguous XCCDF selection directive")
            local.add(reference)
            targets = [reference] if reference in nodes else clusters.get(reference)
            if not targets:
                raise ValueError("XCCDF selection directive has no verified group or rule target")
            value = native_boolean(directive.get("selected"))
            for target in targets:
                selected[target] = value
    active = []
    for identifier, (item, ancestors) in nodes.items():
        if item.tag != XCCDF + "Rule" or native_boolean(item.get("abstract", "false")):
            continue
        if selected[identifier] and all(selected[parent] for parent in ancestors):
            active.append(identifier)
    return active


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
    if content.get("required_platform") and content["required_platform"] not in {item.get("idref") for item in benchmark.findall(XCCDF + "platform")}:
        raise ValueError("The publisher benchmark lacks its pinned target platform")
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
    try:
        selected_rules = selected_rule_ids(benchmark, profile)
    except ValueError:
        selected_rules = None
    return {
        "sha256": digest,
        "benchmark_id": content["benchmark_id"],
        "profile_id": profile_id,
        "extends": profile.get("extends"),
        "rules": rule_ids,
        "selections": selections,
        "selected_rules": selected_rules,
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
