# Pure profile and policy validation. This module never executes host commands.

def identifier:
    type == "string" and length > 0 and length <= 160 and test("^[A-Za-z0-9][A-Za-z0-9_.:@-]*$");

def nonempty:
    type == "string" and test("\\S");

def digest:
    type == "string" and test("^[a-f0-9]{64}$");

def scalar:
    type as $type | ["string", "number", "boolean", "null"] | index($type) != null;

def fields($required; $optional):
    if type != "object" then false
    else keys as $keys
        | (($required - $keys) | length) == 0
        and (($keys - ($required + $optional)) | length) == 0
    end;

def one_document($documents):
    if ($documents | length) == 1 then $documents[0] else error("Expected one JSON document") end;

def valid_target:
    fields(["family", "release", "architecture", "role"]; ["distribution", "edition"])
    and (.release | nonempty)
    and (.architecture as $arch | ["amd64", "x64", "arm64"] | index($arch) != null)
    and (.role as $role | ["workstation", "server", "container", "kubernetes", "virtualization", "vpn"] | index($role) != null)
    and (if .family == "linux" then (.distribution | nonempty)
         elif .family == "windows" then (.edition | nonempty)
         else .family == "macos" end);

def valid_host:
    (.id | identifier) and (del(.id) | valid_target);

def matching_targets($matrix; $host):
    $matrix.targets | map(select(
        .family == $host.family
        and (.distribution // null) == ($host.distribution // null)
        and ((.release | index($host.release)) != null)
        and ((.architecture | index($host.architecture)) != null)
        and (if has("edition") then (.edition | index($host.edition)) != null else true end)
    ));

def profiles($matrix; $host):
    if ($host | valid_host | not) then error("Invalid host identity") else
        matching_targets($matrix; $host) as $matches
        | if ($matches | length) != 1 then error("Unsupported or ambiguous host combination") else
            $matches[0] as $target
            | [ $target.roles[] as $role | {
                id: ([$host.family, ($host.distribution // $host.edition // empty), $host.release, $host.architecture, $role] | map(gsub(" "; "-")) | join("-")),
                family: $host.family,
                distribution: ($host.distribution // null),
                edition: ($host.edition // null),
                release: $host.release,
                architecture: $host.architecture,
                role: $role,
                providers: $target.providers,
                qualification: "required"
            } ]
        end
    end;

def valid_provider:
    fields(["id", "profile", "version", "digest"]; [])
    and (.id | identifier) and (.profile | nonempty) and (.version | nonempty) and (.digest | digest);

def valid_rule:
    fields(["provider", "id", "required", "selected", "expected"]; [])
    and (.provider | identifier) and (.id | identifier)
    and (.required | type == "boolean") and (.selected | type == "boolean")
    and ((.required and (.selected | not)) | not)
    and (.expected | scalar);

def valid_date:
    if type != "string" or (test("^\\d{4}-\\d{2}-\\d{2}$") | not) then false
    else . as $date | try (strptime("%Y-%m-%d") | mktime | strftime("%Y-%m-%d") == $date) catch false end;

def valid_exception($policy; $today):
    fields(["provider", "rule_id", "profile", "reason", "owner", "review_by"]; [])
    and (.provider | identifier) and (.rule_id | identifier)
    and (.profile == $policy.id) and (.reason | nonempty) and (.owner | nonempty)
    and (.review_by | valid_date) and (.review_by >= $today)
    and (. as $exception | any($policy.rules[]; .provider == $exception.provider and .id == $exception.rule_id and .selected));

def catalogue_rule($rule; $catalogue; $host):
    if $rule.provider != "pds" then true else
        [ $catalogue.controls[] | select(.id == $rule.id and .platform == $host.family) ] as $controls
        | if ($controls | length) != 1 then false
          elif $rule.id == "windows.logon-inactivity" then ($rule.expected | type == "number" and . == floor and . > 0 and . <= 900)
          else $rule.expected == $controls[0].expected end
    end;

# Source locks and this matrix are read from the trusted installed package.
# Runtime qualification and rule inventory checks are separate from source selection.
def source_pin($sources; $id):
    ([ $sources.assets[], $sources.repositories[], $sources.references[]? | select(.id == $id) ]) as $matches
    | if ($matches | length) == 1 and ($sources.unqualified | has($id) | not) then $matches[0] else null end;

def matching_file($source; $path; $sha256):
    [ $source.files[]? | select(.path == $path and .sha256 == $sha256) ] | length == 1;

def expected_provider($provider; $host; $catalogue; $catalogue_digest; $sources):
    if $provider.id == "pds" then
        {id:"pds", profile:$host.role, version:($catalogue.schema_version | tostring), digest:$catalogue_digest}
    else
        ($provider.content_by_release[$host.release] // null) as $content
        | ($content.source_id // $provider.source_id // null) as $source_id
        | if $source_id == null then null else
            source_pin($sources; $source_id) as $source
            | if $source == null then null
              elif $content == null then
                {id:$provider.id, profile:$provider.profile, version:$source.release, digest:$source.sha256}
              elif $content.availability != "candidate" or $content.source_release != $source.release then null
              elif $provider.id == "mscp" and (matching_file($source; $content.path; $content.sha256) | not) then null
              elif $provider.id == "microsoft-sct" and ($source.source != "microsoft-sct-reference" or $content.sha256 != $source.sha256) then null
              elif $provider.id == "hardeningkitty" and (all($content.lists[]; matching_file($source; .path; .sha256)) | not) then null
              else
                {id:$provider.id, profile:($content.profile_by_role[$host.role].id // $provider.profile), version:$source.release, digest:$content.sha256}
              end
          end
    end;

def resolve_policy($matrix; $catalogue; $catalogue_digest; $sources; $host; $policy; $exception_document; $today):
    profiles($matrix; $host) as $profiles
    | if ($today | valid_date | not) then error("Invalid assessment date")
      elif ($policy | fields(["schema_version", "id", "revision", "target", "providers", "rules"]; []) | not) then error("Invalid policy structure")
      elif $policy.schema_version != 1 or ($policy.id | identifier | not) or ($policy.revision | nonempty | not) then error("Unsupported policy identity or revision")
      elif ($policy.target | valid_target | not) or $policy.target != ($host | del(.id)) then error("Policy does not match the selected host and role")
      elif ($profiles | any(.role == $host.role) | not) then error("Unsupported role on host")
      elif ($policy.providers | type) != "array" or ($policy.providers | length) == 0 or ($policy.providers | all(.[]; valid_provider) | not) then error("Invalid policy providers")
      elif ($policy.providers | map(.id) | unique | length) != ($policy.providers | length) then error("Duplicate provider")
      elif $catalogue.schema_version != 1 or $sources.schema_version != 1 or ($catalogue_digest | digest | not) then error("Unsupported trusted source manifest")
      elif ($profiles[] | select(.role == $host.role) | .providers | map(expected_provider(.; $host; $catalogue; $catalogue_digest; $sources))) as $allowed
        | any($policy.providers[]; . as $provider | ($allowed | index($provider)) == null) then error("Provider source, version, digest or profile does not match the trusted target")
      elif ($policy.rules | type) != "array" or ($policy.rules | length) == 0 or ($policy.rules | all(.[]; valid_rule) | not) then error("Invalid policy rules")
      elif ($policy.rules | map([.provider, .id]) | unique | length) != ($policy.rules | length) then error("Duplicate rule identifier")
      elif ($policy.rules | all(.[]; .provider as $provider | any($policy.providers[]; .id == $provider)) | not) then error("Rule uses unknown provider")
      elif ($policy.rules | all(.[]; catalogue_rule(.; $catalogue; $host)) | not) then error("Unsupported PDS control or value")
      elif ($exception_document | fields(["schema_version", "exceptions"]; []) | not) or $exception_document.schema_version != 1 then error("Invalid exception document")
      elif ($exception_document.exceptions | type) != "array" or ($exception_document.exceptions | all(.[]; valid_exception($policy; $today)) | not) then error("Invalid, expired or unknown exception")
      elif ($exception_document.exceptions | map([.provider, .rule_id]) | unique | length) != ($exception_document.exceptions | length) then error("Duplicate exception")
      else {policy: $policy, exceptions: $exception_document.exceptions} end;
