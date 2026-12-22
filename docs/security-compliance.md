# Local security compliance

PDS brings native Linux, Windows and macOS assessments into a common local workflow. It selects a policy matching the operating system and workload, preserves each provider's original findings, records exceptions, and prepares reviewable plans for individually qualified controls. An operator can compare evidence before and after a change, or restore a PDS-owned transaction.

The local profile inventory describes the intended target and its providers. A profile marked `qualification: required` still requires evidence for that target. Check the provider qualification, scope and coverage in the report before relying on its policy result.

## Choose a profile

The installed Linux CLI, sourceable Bash function and macOS checkout entry point expose the same commands.

```bash
# Linux, installed package
pds security profiles --json

# Linux, checkout
source bash/common/security/profiles.sh
pds_security profiles --json

# macOS, checkout
./darwin/security.sh profiles --json
```

On Windows, import the PDS module on the host being assessed.

```powershell
Import-Module ./pwsh/module/PDS.psm1
Get-PdsSecurityProfile
```

Choose the listed profile for the host's actual release, architecture, edition and role. A custom policy can instead select compatible providers and rules through the [policy schema](../bash/common/security/data/policy.schema.json). The policy binds the engine identities and source digests as well as the intended results. Setup and audit accept either the profile ID or the policy path.

| Platform | Assessment sources |
| --- | --- |
| Linux | PDS native controls, Lynis advisory inventory, distribution-matched OpenSCAP and ComplianceAsCode data streams where qualified |
| Windows | PDS native controls, signed HardeningKitty findings and official Microsoft Security Compliance Toolkit reference policies |
| macOS | PDS native controls, Lynis advisory inventory and release-matched macOS Security Compliance Project checks for an explicitly selected qualified user |

Each provider has its own assessed rule inventory and coverage. A native tool or profile mismatch, unavailable user scope, or unqualified managed state must remain visible in the report. Built-in policies preserve excluded rule identities. An independently observed stricter setting may satisfy the PDS rule while still differing from a publisher's exact reference value. The container, Kubernetes, virtualization and VPN role overlays retain the original forwarding-related benchmark checks as selected advisories. This preserves the workload requirement and the publisher result. Other network findings remain subject to the selected policy and explicit exceptions.

## Prepare and assess

Run setup explicitly when preparing a host. An administrator may need to supply elevated privileges for the exact dependencies and protected machine scope. Setup accepts an optional local `--offline` directory or `-OfflineDirectory` with the exact source assets. Explicit RPM setup can register the independently verified distribution publisher key with the native package manager when its installation keyring lacks that key. Package signature checking remains enabled. The audit itself uses the prepared tools and records missing or unqualified coverage.

The Linux example uses a profile returned by discovery, an operator-selected private output directory, and a stable caller-owned host identifier. Use the same values for later assessments.

```bash
pds security setup --profile "$profile" --json
pds security audit --profile "$profile" --output "$reports" --host-id "$host_id" --json
```

For macOS, use `./darwin/security.sh` with the same arguments. For mSCP user-scoped evidence, supply the explicitly selected native user with `--target-user "$account"`. A machine assessment can retain user-specific findings as unavailable. Elevated scope does not imply that the operator is the desired subject.

For Windows, the corresponding operations are:

```powershell
Install-PdsSecurityTools -Profile $profile
$before = Invoke-PdsSecurityAudit -Profile $profile -OutputDirectory $reports -HostId $hostId
$before
```

Use `-TargetUser` with an explicitly selected native user or SID for user scope. The target needs a qualified loaded profile. Windows also has a headless checkout interface:

```powershell
pwsh -File pwsh/scripts/security.ps1 audit --profile $profile --output $reports --host-id $hostId --json
```

The output artifact is a path relative to the selected report directory. Preserve the report and its private evidence together. The report's qualified rule IDs, raw native result references, source identity, scope, coverage, policy and digest manifest allow later independent verification.

## Review evidence and exceptions

Assessment outcomes are `pass`, `fail`, `not_applicable`, `not_checked`, `error` and `manual`. Remediation capability is a separate field. A failed control may require manual work or be externally managed. Check the exact native scope, selection and coverage as well as the tailored policy outcome.

An exception is an operator-owned record of the selected rule, profile, reason, owner and review date. Pass a schema-valid [exceptions file](../bash/common/security/data/exceptions.schema.json) to the audit with `--exceptions` or `-ExceptionsPath`. The original native result remains visible and the report records the exception's effect on the tailored policy. Expired and incompatible exceptions require review. Changed policy or exception bytes require fresh assessment and planning.

## Review, approve and verify changes

Use an elevated machine-scope assessment to prepare a plan on the same host. Review the saved plan bytes, expected state, manual findings and the reported SHA-256 digest. Every selected automatic action must have qualified native observation, ownership, application, verification and restoration. Management-sensitive and externally managed findings require independent recovery and policy-ownership evidence before automatic eligibility.

```bash
pds security plan --report "$before_report" --output "$plan_file" --json
# Supply the exact digest from the plan result after reviewing the saved plan.
pds security apply --plan "$plan_file" --approve "$approved_digest" --json
```

For PowerShell, inspect the saved plan and use `-WhatIf` when reviewing the application.

```powershell
$plan = New-PdsSecurityPlan -Report $beforeReport -OutputPath $planFile
Invoke-PdsSecurityPlan -Plan $planFile -ApprovedDigest $approvedDigest -WhatIf
$transaction = Invoke-PdsSecurityPlan -Plan $planFile -ApprovedDigest $approvedDigest
```

The apply command verifies the approval, current host binding, policy inputs and relevant prior state. Keep the returned transaction ID. An unchanged retry can return the same transaction. An unexpected state change requires investigation and a fresh audit before another plan can be reviewed.

Repeat the assessment with the same selected policy, scope and host ID. Compare the saved reports to distinguish new, resolved, unchanged and unknown findings.

```bash
pds security diff --before "$before_report" --after "$after_report" --json
```

```powershell
Compare-PdsSecurityReport -Before $beforeReport -After $afterReport
```

When restoration is required, use the transaction ID returned by apply, on the same host and with the required machine scope. The coordinator restores only changes owned by that transaction and verifies native readback. A conflicting later change requires manual resolution.

```bash
pds security rollback --transaction "$transaction_id" --json
```

```powershell
Undo-PdsSecurityPlan -Transaction $transactionId
```

Reassess after restoration and preserve the transaction outcome and evidence alongside the original and changed reports.

## CI and image builds

Prepare dependencies during the explicit setup step, keep the selected policy revision fixed, and audit inside the intended target environment. A distribution container can prove userland tool identity and parsing; kernel, reboot, workload, managed policy and recovery testing require representative disposable native environments.

The checkout includes [Unix image assessment](../examples/security-compliance/assess-image.sh) and [PowerShell image assessment](../examples/security-compliance/assess-image.ps1) examples. Each accepts the operator's selected policy or profile, private report directory, stable host ID and optional offline directory. The examples additionally require observed coverage of each selected required rule. They preserve the assessment result and its native exit outcome for failed policies.

The CLI emits a versioned JSON result with `status`, `exit_code`, `artifact` and operation-specific data. PowerShell module commands return objects without exiting the caller; the headless PowerShell script returns the same exit semantics as the Unix command.

| Exit code | Meaning |
| --- | --- |
| 0 | Operation succeeded; for audit, the tailored policy is satisfied |
| 1 | Audit completed with unsatisfied policy |
| 2 | Invalid input or unsupported target |
| 3 | Engine or integrity failure |
| 4 | Busy, interrupted, recovery-required or conflicting host state |

Gate the image build on the selected policy outcome and required coverage, and retain the generated artifacts in protected storage. Publish redacted results only when your workflow explicitly permits that disclosure. Setup, assessment and optional operator-approved remediation are separable commands, so build tooling can retain evidence and require review at the appropriate stage.

Sources and upstream documentation:

- [Original Ultimate Hardening discussion](https://www.reddit.com/r/linuxadmin/comments/1y7aowb/ultimatesyshardening_280_two_hardening_profiles/)
- [OpenSCAP](https://www.open-scap.org/) and [ComplianceAsCode content](https://github.com/ComplianceAsCode/content)
- [Lynis](https://cisofy.com/lynis/)
- [Microsoft Security Compliance Toolkit](https://www.microsoft.com/en-us/download/details.aspx?id=55319) and [HardeningKitty](https://github.com/scipag/HardeningKitty)
- [macOS Security Compliance Project](https://github.com/usnistgov/macos_security)
