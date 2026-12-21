"""Generate and confine the native release-matched mSCP check script."""

import hashlib
import json
import os
import pwd
import re
import subprocess
from pathlib import Path

from artifacts import TrustedDirectory, stage_verified_tree, verify_source_tree
from dependencies import load_release_manifest
from mscp_bundle import MAX_TREE_BYTES, read_bundle


def replace_exact(script, original, replacement, expected):
    if script.count(original) != expected:
        raise ValueError("Generated mSCP script differs from the qualified isolation pattern")
    return script.replace(original, replacement)


def scan_section(script):
    if script.count("run_scan(){") != 1 or script.count("run_fix(){") != 1:
        raise ValueError("Generated mSCP check and remediation function boundaries changed")
    return script.split("run_scan(){", 1)[1].split("run_fix(){", 1)[0]


def check_rule_ids(script):
    ids = re.findall(r"^\s*#####----- Rule: ([A-Za-z0-9_.-]+) -----#####\s*$", scan_section(script), re.MULTILINE)
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("Invalid or ambiguous generated mSCP check inventory")
    return ids


def tahoe_generator_driver(original):
    """Prevent the release generator's implicit documentation gem installation."""
    text = original.decode("utf-8")
    start = '\n    asciidoctor_path = is_asciidoctor_installed()\n'
    end = '\n    # finally revert back to the prior directory\n'
    if text.count(start) != 1 or text.count(end) != 1:
        raise ValueError("The Tahoe generator documentation boundary changed")
    before, remainder = text.split(start, 1)
    docs, after = remainder.split(end, 1)
    if '"/usr/bin/bundle"' not in docs or 'generate_script(' not in before or 'default_audit_plist(' not in before:
        raise ValueError("The Tahoe generator documentation stage is ambiguous")
    return (before + "\n    # PDS qualifies native script generation without optional documentation builds.\n" + end + after).encode()


def isolate_script(raw, source_id, baseline, directory, username, uid):
    """Change only the verified native audit destinations and invocation boundary."""
    script = raw.decode("utf-8")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", baseline) or not re.fullmatch(r"/[A-Za-z0-9._/-]+", str(directory)):
        raise ValueError("Unsupported mSCP baseline or private run path")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", username) or type(uid) is not int or uid < 0:
        raise ValueError("Invalid explicit mSCP target principal")
    if source_id not in ("mscp-26", "mscp-27") or not script.startswith("#!/bin/zsh"):
        raise ValueError("Unexpected generated mSCP release or interpreter")
    tahoe = source_id == "mscp-26"
    rule_count = len(check_rule_ids(script))
    name = f"org.{baseline}.audit.plist"
    script = replace_exact(script, f"/Library/Preferences/{name}", str(directory / name), 4 if tahoe else 3)
    log_name = f"{baseline}_baseline.log"
    log_prefix = "" if tahoe else "${CURR_HOSTNAME}_"
    script = replace_exact(script, f"/Library/Logs/{log_prefix}{log_name}", str(directory / log_name), 2 if tahoe else 1)
    if not tahoe:
        script = replace_exact(script, f"/Library/Logs/${{CURR_HOSTNAME}}_{baseline}_baseline.csv", str(directory / f"{baseline}_baseline.csv"), 1)
    script = replace_exact(script, 'find /Library/Preferences -name "org.*.audit.plist"', f'find {directory} -name "org.*.audit.plist"', 1)
    login_user = "CURRENT_USER=$(/usr/bin/defaults read /Library/Preferences/com.apple.loginwindow lastUserName)" if tahoe else "CURRENT_USER=$( /usr/bin/defaults read /Library/Preferences/com.apple.loginwindow lastUserName )"
    script = replace_exact(script, login_user, f'CURRENT_USER="{username}"', 1)
    script = replace_exact(script, "CURR_USER_UID=$(/usr/bin/id -u $CURRENT_USER)", f'CURR_USER_UID="{uid}"', 1)
    # Native check expressions observe currently effective policy. The upstream
    # scan refreshes managed preferences first, which is an external state change.
    script = replace_exact(script, "/usr/bin/mcxrefresh -u $CURR_USER_UID", ": # PDS check-only mode does not refresh managed preferences", 2)
    # Native check details (including exemption reasons) belong in the private
    # native audit log and must not also be copied into the shared system log.
    script, log_count = re.subn(r'^([ \t]*)/usr/bin/logger "mSCP: [^\n]*$', r'\1: # PDS records native evidence in the private audit log', script, flags=re.MULTILINE)
    if log_count != rule_count * (3 if tahoe else 1) or "/usr/bin/logger" in scan_section(script):
        raise ValueError("Generated mSCP system logging pattern changed")
    debug_start = "###################  DEBUG MODE - hold shift when running the script  ###################"
    debug_end = "###################  COMMANDS START BELOW THIS LINE  ###################"
    if script.count(debug_start) != 1 or script.count(debug_end) != 1:
        raise ValueError("Generated mSCP script differs from the qualified debug boundary")
    before, remainder = script.split(debug_start, 1)
    debug, after = remainder.split(debug_end, 1)
    if "set -o xtrace -o verbose" not in debug or "shiftKeyDown=" not in debug:
        raise ValueError("Generated mSCP debug stage is ambiguous")
    script = before + debug_end + after
    # Keep the upstream scan function and its dependencies. Exclude the
    # remediation function and option dispatcher from the executable copy.
    script = script.split("run_fix(){", 1)[0] + "\ncheck=1\nrun_scan\n"
    guard = '\n[[ $# -eq 1 && "$1" == "--check" ]] || { print -u2 "Only the check-only operation is permitted"; exit 2; }\n'
    shebang, separator, body = script.partition("\n")
    if not separator:
        raise ValueError("Invalid generated mSCP script")
    return (shebang + guard + body).encode()


def generate(source_directory, source_id, interpreter, destination, username, inventory):
    manifest = load_release_manifest()
    bundle = read_bundle(manifest, source_id, source_directory)
    source = manifest.repositories[source_id]
    baseline_pin = next(record for record in source["files"] if "/baselines/" in "/" + record["path"])
    if inventory["source_id"] != source_id or inventory["baseline_sha256"] != baseline_pin["sha256"]:
        raise ValueError("Generated mSCP source differs from the verified baseline inventory")
    baseline_path = Path(baseline_pin["path"])
    baseline = baseline_path.stem
    try:
        target = pwd.getpwnam(username)
    except KeyError as error:
        raise ValueError("The mSCP target principal does not exist") from error
    if target.pw_name != username or (os.geteuid() != 0 and target.pw_uid != os.geteuid()):
        raise ValueError("The mSCP target principal is ambiguous or inaccessible")
    with TrustedDirectory(destination, private=True) as parent:
        with parent.create_run("generated") as run, stage_verified_tree(bundle, run.path, "source", max_file_bytes=MAX_TREE_BYTES) as tree:
            generator_file = ("scripts", "generate_guidance.py")
            generator_input = bundle["files"][generator_file][0]
            driver = generator_input
            if source_id == "mscp-26":
                driver = tahoe_generator_driver(generator_input)
                with TrustedDirectory(tree.path / "scripts", private=True) as scripts:
                    scripts.write_new(".pds-generate_guidance.py", driver)
                arguments = [str(tree.path / "scripts/.pds-generate_guidance.py"), "-s", str(tree.path / baseline_path)]
                work_directory = tree.path
                build_directory = tree.path / "build" / baseline
                generated_paths = (("scripts", ".pds-generate_guidance.py"), ("build", baseline))
            else:
                # This upstream entry point resolves bundled input via __file__,
                # while custom and build paths remain relative to its working directory.
                arguments = [str(tree.path / "scripts/generate_guidance.py"), str(tree.path / baseline_path), "-s", "--no-docs"]
                work_directory = run.path
                build_directory = run.path / "build" / baseline
                generated_paths = ()
            environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "HOME": str(run.path), "TMPDIR": str(run.path)}
            result = subprocess.run([interpreter, "-I", "-B", *arguments], cwd=work_directory, env=environment,
                                    capture_output=True, timeout=360, check=False, umask=0o077)
            run.write_new("generator.stdout", result.stdout)
            run.write_new("generator.stderr", result.stderr)
            if result.returncode:
                raise ValueError(f"Pinned mSCP generator failed (exit {result.returncode}): {result.stderr.decode(errors='replace').strip()[-500:]}")
            verify_source_tree(bundle, tree.path, max_file_bytes=MAX_TREE_BYTES, generated_paths=generated_paths)
            with TrustedDirectory(build_directory, private=True) as build, run.create_run("audit") as audit:
                original = build.read(f"{baseline}_compliance.sh", max_bytes=MAX_TREE_BYTES)
                generated_ids = check_rule_ids(original.decode("utf-8"))
                if set(generated_ids) - set(inventory["rules"]):
                    raise ValueError("Generated mSCP script contains a rule outside the verified baseline inventory")
                isolated = isolate_script(original, source_id, baseline, audit.path, username, target.pw_uid)
                run.write_new("upstream-compliance.sh", original)
                run.write_new("isolated-check.sh", isolated, executable=True)
                syntax = subprocess.run(["/bin/zsh", "-n", str(run.path / "isolated-check.sh")], cwd=run.path, env=environment,
                                        capture_output=True, timeout=30, check=False)
                if syntax.returncode:
                    raise ValueError("Generated PDS check-only script failed native Zsh syntax validation")
                result = {"source_id": source_id, "baseline_sha256": baseline_pin["sha256"],
                          "generator_input_sha256": hashlib.sha256(generator_input).hexdigest(), "generator_driver_sha256": hashlib.sha256(driver).hexdigest(),
                          "upstream_sha256": hashlib.sha256(original).hexdigest(), "isolated_sha256": hashlib.sha256(isolated).hexdigest(),
                          "baseline_rule_count": len(inventory["rules"]), "generated_check_count": len(generated_ids),
                          "audit_plist": str(audit.path / f"org.{baseline}.audit.plist"), "audit_log": str(audit.path / f"{baseline}_baseline.log")}
                run.write_new("generator-identity.json", json.dumps(result, indent=2).encode())
                run.write_new("generated-inventory.json", json.dumps({"checks": generated_ids, "not_generated": sorted(set(inventory["rules"]) - set(generated_ids))}, indent=2).encode())
                return result
