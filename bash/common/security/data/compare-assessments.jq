# Compare only assessments with the same host, principal, policy, content,
# selected rules and provider coverage. Boundary changes remain separate.
include "support";
include "assessment-common";

def valid_scope:
    fields(["kind", "principal", "privilege"]; [])
    and (.privilege == "elevated" or .privilege == "unprivileged")
    and (if .kind == "machine" then .principal == null
         elif .kind == "user" then (.principal | fields(["kind", "id", "record"]; [])
                  and (.kind == "uid" or .kind == "sid") and (.id | nonempty) and (.record | nonempty))
         else false end);

def policy_reference:
    fields(["id", "revision", "digest"]; []) and (.id | identifier) and (.revision | nonempty) and (.digest | digest);

def report_waiver($policy; $rule):
    . == null or (fields(["provider", "rule_id", "profile", "reason", "owner", "review_by"]; [])
        and (.provider == $rule.provider) and (.rule_id == $rule.id) and (.profile == $policy.id)
        and (.reason | nonempty) and (.owner | nonempty) and (.review_by | valid_date) and $rule.selected);

def report_check($policy):
    fields(["provider", "id", "assessment", "remediation", "selected", "required", "excluded", "waiver", "expected", "observed", "evidence"]; [])
    and (.provider | identifier) and (del(.provider, .selected, .required, .excluded, .waiver) | observed_rule)
    and (.selected | type == "boolean") and (.required | type == "boolean") and (.excluded | type == "boolean")
    and (.excluded == (.selected | not)) and ((.required and (.selected | not)) | not)
    and (. as $rule | .waiver | report_waiver($policy; $rule));

def rule_key: [.provider, .id];

def timestamp:
    type == "string" and test("^\\d{4}-\\d{2}-\\d{2}T([01]\\d|2[0-3]):[0-5]\\d:[0-5]\\d(\\.\\d+)?(Z|[+-]([01]\\d|2[0-3]):[0-5]\\d)$")
    and (split("T")[0] | valid_date);

def valid_report:
    fields(["schema_version", "run_id", "started_at", "finished_at", "pds_revision", "host", "scope", "policy", "providers", "artifacts", "checks", "policy_outcome"]; [])
    and .schema_version == 1 and (.run_id | identifier) and (.started_at | timestamp) and (.finished_at | timestamp) and (.pds_revision | nonempty)
    and (.host | valid_host) and (.scope | valid_scope) and (.policy | policy_reference) and (.policy_outcome | provider_outcome)
    and (if .scope.kind == "user" then .scope.principal.kind == (if .host.family == "windows" then "sid" else "uid" end) else true end)
    and (.providers | type == "array" and length > 0) and all(.providers[]; native_provider)
    and ((.providers | map(.id) | unique | length) == (.providers | length))
    and (.artifacts | type == "array") and all(.artifacts[]; fields(["path", "sha256"]; []) and (.path != null and (.path | evidence_reference)) and (.sha256 | digest))
    and ((.artifacts | map(.path) | unique | length) == (.artifacts | length))
    and (.checks | type == "array") and (.policy as $policy | all(.checks[]; report_check($policy)))
    and ((.checks | map(rule_key) | unique | length) == (.checks | length))
    and (.providers as $providers | all(.checks[]; .provider as $id | any($providers[]; .id == $id)))
    and (.artifacts as $artifacts | all(.checks[]; .evidence as $path | $path == null or any($artifacts[]; .path == $path)));

def provider_boundary: .providers | map(del(.outcome)) | sort_by(.id);
def rule_keys: .checks | map(rule_key) | sort;
def index_rules: .checks | map({key:(rule_key | join("/")), value:.}) | from_entries;
def known_selection: {selected, required, excluded, expected};
def unknown_outcome: . == "not_checked" or . == "error" or . == "manual";

def delta($before; $after):
    {provider:$before.provider, id:$before.id, before:$before.assessment, after:$after.assessment,
     observed_changed:($before.observed != $after.observed), remediation_changed:($before.remediation != $after.remediation),
     change:(if $after.assessment == "fail" and $before.assessment != "fail" then "new_failure"
             elif $before.assessment == "fail" and $after.assessment == "pass" then "resolved_finding"
             elif ($after.assessment | unknown_outcome) and $before.assessment != $after.assessment then "new_unknown"
             elif $before.assessment != $after.assessment then "changed_assessment"
             elif $before.observed != $after.observed or $before.remediation != $after.remediation then "changed_observation"
             else "unchanged" end)};

def compare($before; $after):
    if ($before | valid_report | not) or ($after | valid_report | not) then error("Malformed PDS assessment") else
        ($before | rule_keys) as $old_keys | ($after | rule_keys) as $new_keys
        | ($before | index_rules) as $old | ($after | index_rules) as $new
        | [ $old_keys[] | select(. as $key | any($new_keys[]; . == $key)) ] as $shared
        | [ $shared[] | . as $key | ($key | join("/")) as $index
            | select(($old[$index] | known_selection) != ($new[$index] | known_selection))
            | {provider:$key[0], id:$key[1]} ] as $selection_changes
        | [ $shared[] | . as $key | ($key | join("/")) as $index
            | select($old[$index].waiver != $new[$index].waiver)
            | {provider:$key[0], id:$key[1], before:($old[$index].waiver != null), after:($new[$index].waiver != null)} ] as $exception_changes
        | [ if $before.host != $after.host then "host_identity" else empty end,
            if $before.scope != $after.scope then "assessment_scope" else empty end,
            if $before.policy != $after.policy then "policy_identity" else empty end,
            if ($before | provider_boundary) != ($after | provider_boundary) then "provider_identity_or_coverage" else empty end,
            if $old_keys != $new_keys then "rule_inventory" else empty end,
            if ($selection_changes | length) > 0 then "policy_selection" else empty end ] as $boundaries
        | {before_run:$before.run_id, after_run:$after.run_id, before_policy_outcome:$before.policy_outcome, after_policy_outcome:$after.policy_outcome,
           comparison:(if ($boundaries | length) == 0 then "comparable" else "boundary" end), boundary_reasons:$boundaries,
           added_rules:($new_keys - $old_keys | map({provider:.[0], id:.[1]})), removed_rules:($old_keys - $new_keys | map({provider:.[0], id:.[1]})),
           selection_changes:$selection_changes, exception_changes:$exception_changes,
           changes:(if ($boundaries | length) == 0 then [$shared[] | join("/") as $index | delta($old[$index]; $new[$index])] else [] end)}
    end;

if has("validate") then .validate | valid_report else compare(.before; .after) end
