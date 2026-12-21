# Reconcile independently assessed source inventories with an already resolved
# policy. The native provider outcome and the observed rule result stay intact.
include "support";
include "assessment-common";

def observed_provider:
    fields(["id", "version", "source_version", "profile", "content_digest", "outcome", "coverage", "checks"]; [])
    and (.source_version | nonempty) and (del(.source_version, .checks) | native_provider)
    and (.checks | type == "array") and all(.checks[]; observed_rule)
    and ((.checks | map(.id) | unique | length) == (.checks | length));

def source_matches($provider; $reference):
    $provider.id == $reference.id and $provider.source_version == $reference.version
    and $provider.profile == $reference.profile and $provider.content_digest == $reference.digest;

def policy_check($check; $provider; $choice; $exceptions):
    if $choice != null and $choice.expected != null and $choice.expected != $check.expected then
        error("The observed rule expectation differs from the resolved policy")
    else
        ($choice.selected // false) as $selected
        | $check + {provider:$provider, selected:$selected, required:($choice.required // false), excluded:($selected | not),
            waiver: (if $selected then
                ([$exceptions[] | select(.provider == $provider and .rule_id == $check.id)][0] // null)
                else null end)}
    end;

def required_satisfied:
    .assessment == "pass" or .assessment == "not_applicable" or (.assessment == "fail" and .waiver != null);

def reconcile($resolved; $providers):
    $resolved.policy as $policy
    | if ($providers | type) != "array" or ($providers | all(.[]; observed_provider) | not) then
        error("Invalid provider assessment or duplicate source rule")
      elif ($providers | map(.id) | sort) != ($policy.providers | map(.id) | sort) then
        error("Assessment does not cover the exact resolved providers")
      elif any($providers[]; . as $provider | any($policy.providers[]; source_matches($provider; .)) | not) then
        error("Assessment source differs from the resolved provider identity")
      elif any($policy.rules[]; . as $rule | any($providers[]; .id == $rule.provider and any(.checks[]; .id == $rule.id)) | not) then
        error("Resolved policy names a rule outside the verified source inventory")
      else
        [ $providers[] as $provider | $provider.checks[] as $check
          | ([$policy.rules[] | select(.provider == $provider.id and .id == $check.id)][0] // null) as $choice
          | policy_check($check; $provider.id; $choice; $resolved.exceptions) ] as $checks
        | ($checks | map(select(.required))) as $required
        | {providers:($providers | map(del(.checks, .source_version))), checks:$checks,
           policy_outcome:(if ($required | length) == 0 then "incomplete"
             elif any($required[]; .assessment == "error" or (. as $check | any($providers[]; .id == $check.provider and .coverage == "unavailable"))) then "incomplete"
             elif all($required[]; required_satisfied) then "satisfied"
             else "unsatisfied" end)}
      end;

reconcile(.resolved; .providers)
