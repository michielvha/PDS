include "support";

def assessment_value:
    . as $value | ["pass", "fail", "not_applicable", "not_checked", "error", "manual"] | index($value) != null;

def capability:
    . as $value | ["automated", "manual", "externally_managed", "not_applicable"] | index($value) != null;

def provider_outcome:
    . as $value | ["satisfied", "unsatisfied", "incomplete", "unsupported"] | index($value) != null;

def evidence_reference:
    . == null or (type == "string" and test("^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$") and (split("/") | all(.[]; . != "." and . != "..")));

def observed_rule:
    fields(["id", "assessment", "remediation", "expected", "observed", "evidence"]; [])
    and (.id | identifier) and (.assessment | assessment_value) and (.remediation | capability)
    and (.expected | scalar) and (.observed | scalar) and (.evidence | evidence_reference);

def native_provider:
    fields(["id", "version", "profile", "content_digest", "outcome", "coverage"]; [])
    and (.id | identifier) and (.version | nonempty) and (.profile | nonempty)
    and (.content_digest | digest) and (.outcome | provider_outcome)
    and (.coverage as $value | ["complete", "partial", "unavailable"] | index($value) != null)
    and (if .coverage == "complete" then .outcome == "satisfied" or .outcome == "unsatisfied" else .outcome != "satisfied" end);
