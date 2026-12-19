---
status: draft
status_description: "Linux, Windows and macOS scope and individually reversible remediation confirmed; independent spec review pending."
issue: https://github.com/michielvha/PDS/issues/74
goal: "Administrators can use PDS to assess, harden and continuously verify their hosts against explicit, versioned security policies while preserving access and workload functionality."
covers:
  - bash/common/security/
  - bash/common/admin/
  - bash/common/utils/
  - bash/debian/admin/
  - bash/debian/deploy/
  - bash/fedora/
  - bash/arch/
  - bash/source_all.sh
  - pwsh/module/
  - pwsh/tests/
  - pwsh/docs/
  - darwin/
  - packaging/
  - tests/
  - scripts/vm-set.ps1
  - examples/
  - readme.md
  - bash/readme.md
  - docs/security-compliance.md
  - changelog.md
  - .github/workflows/
---

# Plan: Cross-platform security compliance and hardening

PDS provides one local workflow for selecting a security policy, collecting assessment evidence, previewing and applying changes, verifying their effect and detecting drift. Linux, Windows and macOS receive native interfaces with matching semantics.

## Context

### Owner summary

An administrator should be able to run the same workflow on a Linux workstation or server, a Windows workstation or server, and a macOS workstation. PDS identifies the applicable baseline, explains the findings and exceptions, shows what it can safely change, and produces evidence of the resulting state. The administrator retains control of which policy to apply and when to activate changes. An image builder can use the same local interface without a separate scanning service or a permanent agent. Automated remediation is supported only for individual controls with proven apply, verify and rollback behavior on the relevant hosts.

### Background

Administrators who configure several machines need to repeat the choice of tools, operating system profiles, exclusions, reports, changes and post-change checks for every host and every subsequent configuration change. Missing a check can leave a security control unverified. Applying a generic server hardening profile can also interrupt a workstation, container network or remote administration session. The frequency is per build, policy change and reassessment. There is no measured incident rate for PDS. The simplest alternative is a guide listing commands for the tools on each platform and asking the administrator to retain and interpret the outputs. A PDS workflow adds automation only where it can take over repeatable policy selection, evidence retention, drift comparison and controlled remediation consistently. It makes the native benchmark output available for independent evaluation.

The current default branch at `3adcd3650284f38d3f1c2932f5e2e6d99d33d052` already includes `restricted_ssh_security_profile` (`bash/common/admin/ssh_security.sh:3-25`), `update_system_cron_entry` (`bash/debian/admin/automatic_updates.sh:5-17`) and `install_cert` (`bash/common/security/install_cert.sh:5-16`). The packaging guide documents SSH validation and explicit activation, nightly package updates and the Builders integration hook (`packaging/README.md:284-309`). The workstation bootstrap deliberately enables passwordless sudo (`bash/debian/deploy/bootstrap.sh:62-63`), so blindly applying a restrictive server policy could conflict with a selected developer setup. A search of the tracked Bash, PowerShell, packaging and documentation tree for `openscap`, `lynis`, `CIS benchmark`, `security audit`, `compliance` and `hardening` found no host compliance workflow. The current CLI lists installation and bootstrap commands (`packaging/bin/pds:24-32`). PowerShell discovers and exports public functions by file name (`pwsh/module/PDS.psm1:7-30`). macOS currently has Homebrew and workstation functions (`darwin/readme.md:5-35`).

The original inspiration is a Linux administration thread about Ultimate Hardening 2.8.0. Its release introduced a distinction between restrictive and shared-server policy, retained forwarding on routing hosts and added checks for temporary filesystems and audit loss. Its published README describes backup, preview, structured audit output and rollback. The author also limits its compliance claim to a subset of benchmark-aligned checks. A later release fixes a state-reporting issue and describes cases where an earlier permission change lacked an original-mode record. This reinforces the need to verify actual rollback and represent incomplete evidence accurately. The exact Reddit URL did not load during research. The release itself and the author's parallel discussion were accessible.

## Scope

- Local assessment, policy selection and tailoring, plan creation, explicit remediation, verification, rollback, repeat assessment and drift comparison are one feature. The criteria below all need proof before completion.
- Required Linux, Windows and macOS releases, architectures and roles are listed in the support matrix in Design. Every row requires real-host proof and matched tool/content identifiers. Each target has assessment and individually reversible remediation coverage.
- Profiles include administrator-selected workstation, general server and container/virtualization/VPN roles. Benchmark profiles are independently selected by OS, edition, version and supported content. A workload profile describes PDS policy and tailoring, while an external benchmark describes the specific third-party assessment standard and revision.
- The control catalogue covers identity and privilege policy, network exposure and remote administration, patch configuration, logging and audit, effective system policy, filesystem permissions, boot/configuration protections and native platform security controls where applicable. Audit coverage comes from supported external policies. PDS supplies tested remediation for a declared control set, and reports manual or managed controls with the evidence needed to resolve them.
- Support checkout-based shell functions on Linux and macOS, the existing packaged Linux CLI, a macOS executable supplied with the checkout, and the PowerShell module. Expose a stable headless interface for caller-managed CI or image builds. Include one documented example for each supported entry point.
- PDS owns reusable policy and execution semantics. Consumers own host-specific configuration, exception approvals and machine selection. No Proxmox dependency, centralized SaaS, remote deployment agent, secret collection, enterprise domain policy authoring, cloud account configuration or vulnerability exploitation is in scope. Imported benchmark content remains subject to its licensing and distribution restrictions, and audit results are scoped to each assessed policy.

## Design

### Value over the standalone tools

| Problem for an administrator | PDS behavior | Observable benefit |
| --- | --- | --- |
| Tool and benchmark choices differ by OS | Discover host capabilities, select a compatible policy and show the exact engine and content revision | An incompatible profile cannot silently run or pass |
| Tools report findings differently | Preserve original evidence and normalize each result, status and provenance into one report schema | A shared CI or image process can consume Linux, Windows and macOS reports |
| Hosts need different settings | Apply an explicit role overlay and reasoned exceptions without altering the meaning of the underlying assessment | A container node can retain needed routing while the report still shows the benchmark deviation |
| Safe changes require review and recovery | Produce an exact local plan, apply only reviewed supported changes, record before/after state and provide rollback | An administrator can repeat work and recover without reconstructing shell or PowerShell history |
| Configuration drifts after a successful run | Compare a later assessment against the same baseline and show new, resolved, unchanged and unknown findings | The operator can distinguish host drift from a changed rule set |

### Candidate engines and selection

Select tools based on their verified platform coverage, policy and license provenance, machine-readable outputs, unattended behavior, privilege needs, ability to target a known control, and authentic evidence from disposable hosts. Record the chosen engine and version by capability in an in-repo support manifest. The same interface may have more than one assessment engine, but one engine owns each remediation action and the result identifies it. Do not mix scores from different benchmarks or claim equivalent controls solely because their titles match.

| Candidate | Intended place in PDS | Qualification requirement |
| --- | --- | --- |
| OpenSCAP and ComplianceAsCode | Primary structured Linux benchmark assessment where compatible content exists; inspect generated remediation only for supported controls | Verify distribution and release-specific data stream, profile metadata, tailoring, raw XCCDF/ARF and exit semantics on real hosts |
| Lynis | Independent Linux/Unix posture audit and coverage for hosts without qualified SCAP content | Verify stable finding IDs and report parser, unprivileged vs elevated coverage and drift handling |
| Ultimate Hardening | Candidate supplementary Linux audit and reference for preview, backup and workload awareness | Pin a reviewed release; verify its read-only assessment output and per-control applicability. Use individually verified PDS change actions for remediation |
| Ansible Lockdown and DevSec Hardening | Reference existing rules and recommended settings on supported distributions | Review per-version applicability and licensing before reusing a rule; record sources and excluded bulk enforcement mechanisms |
| Microsoft Security Compliance Toolkit (Policy Analyzer, GPO2PolicyRules, LGPO) | Microsoft-published Windows baseline source and local Group Policy management | Verify matching OS release, data acquisition and licensing, automated effective-state assessment, local policy backup and restoration |
| HardeningKitty (scipag stable release) | Windows structured audit and reference for individual supported controls | Verify release signature, list licensing/version, machine and user scope, locale behavior, accurate reporting of missing values and partial backup limits |
| Native PowerShell and Microsoft DSC | Read effective system state and apply selected native controls where a supported external engine cannot provide reliable semantics | Verify actual setting, ownership, change preview, idempotency and restoration on the target Windows edition |
| macOS Security Compliance Project and Lynis | Version-matched macOS assessment and Unix posture checks | Qualify `tahoe_rev3` for macOS 26, `release_27.1` for macOS 27, and the generated per-rule read-only observations, including MDM ownership and raw evidence |

ComplianceAsCode publishes release-specific Debian, Ubuntu and Fedora content. Several Fedora profiles are explicitly listed as drafts; availability or naming alone cannot establish official coverage. Microsoft documents that the Security Compliance Toolkit includes workstation and server baselines, Policy Analyzer for comparisons and LGPO for exporting and applying local policy. HardeningKitty documents a limited backup and restoration contract. mSCP publishes version-specific baselines and generates Zsh assessment scripts, which write an audit plist and log in addition to reporting results. PDS must capture these artifacts safely and distinguish them from host policy changes. Apple documents that device-management profiles can force preferences. PDS treats those settings as externally managed and uses supported OS read APIs to check them.

### Required delivery support matrix

The following matrix defines the target scope for completion. Use a disposable native VM or physical test machine for every row, with the exact installed OS build, engine release, rule-set version and digest recorded. Qualify engine versions and content in the checked-in support manifest during the work, using the listed providers and sources. A candidate that cannot satisfy the declared row requires an alternative provider that can, or an owner-approved normative revision before the feature can complete.

| Target | Required role coverage | Primary independent assessment |
| --- | --- | --- |
| Debian 12 and 13, Ubuntu 22.04 and 24.04 LTS (amd64) | workstation and server; Debian or Ubuntu also exercise container and Kubernetes roles | OpenSCAP and version-matched ComplianceAsCode CIS Level 1 server/workstation profile; Lynis supplementary |
| Fedora 43 (amd64) | workstation, server, container and virtualization/VPN role | OpenSCAP with Fedora CUSP or applicable explicitly identified draft content, plus Lynis |
| Arch Linux (amd64, recorded installation snapshot) | developer workstation and server | Lynis and explicit PDS baseline; no CIS certification claim |
| Rocky Linux 9 and Oracle Linux 9 (amd64, Oracle Linux also arm64) | server | OpenSCAP with distribution-matched content where available, plus Lynis and PDS baseline |
| Windows 11 Pro 25H2 (x64) | workstation, unmanaged and managed policy conflicts | Microsoft security baseline and machine/user assessment using qualified HardeningKitty or native PowerShell reads |
| Windows Server 2022 and 2025 Standard Desktop Experience (x64) | standalone and domain member server | Edition/version-matched Microsoft security baseline and independent machine assessment |
| macOS Tahoe 26 (arm64 and x64) and macOS Golden Gate 27 (arm64) | standalone and managed workstation policy conflicts | mSCP Tahoe `tahoe_rev3` and Golden Gate `release_27.1` respectively, applicable CIS Level 1 or version-specific project baseline; Lynis supplementary |

Public GitHub-hosted `macos-26`, `macos-26-intel`, `windows-2022` and `windows-2025` runners are available for OS-backed checks that can be observed there. A runner lacking a real interactive user, managed profile, domain, VM recovery or workload scenario does not prove that case. Use a disposable lab host or authorized resettable Apple machine for the remaining rows and management scenarios. No preserved Oracle VM or production workstation is a test target. If the required native environment is unavailable, the associated criterion stays unverified.

### Minimum individually reversible remediation catalogue

The owner selected individual controls with verified reversibility on all three platforms. PDS owns a typed action and independent effective-state check for every advertised automated control, including its scope, baseline reference and exact restoration behavior. Bulk upstream apply/fix modes never execute as a PDS transaction. PDS may reuse an existing native or PDS helper that satisfies the individual action contract.

| Platform | Required automated controls and proof |
| --- | --- |
| Linux | Kernel address-space randomization, protected hardlinks and symlinks, and restricted SSH authentication when the host has OpenSSH and verified alternate access. Each has a native effective-value check and exact prior persistent/runtime state restoration. Routing-dependent policy settings remain role-aware. |
| Windows | Local interactive logon inactivity limit, Windows Firewall profile enabled state for the selected local profile, and process-creation audit policy where supported. Apply and verify each individually, including prior absent registry values and local audit policy states. Domain or MDM ownership and uncertain remote connectivity force a manual result. |
| macOS | Application firewall enabled state, firewall stealth mode where the firewall is enabled, and network time enabled state. Independently check effective values and restore the exact prior values on each release. An MDM-managed preference or uncertain ownership remains manual. Preserve authorized remote access and network configuration. |

The catalogue is a minimum delivered set, not a substitute for the wider matched baseline assessment. Rules outside the proven automated catalogue remain assessed and can be manually remediated and reassessed. Each advertised action must meet the same end-to-end criterion. Profiles never use an action that contradicts a required workload capability or an administrator's approved exception.

### Policy and compatibility

The policy manifest holds a schema version, stable policy ID, revision, target OS family and release or edition, role, applicable baseline provider and content version/digest, selected rule IDs, typed parameter overrides, and exceptions. An exception names the source rule, reason, reviewer/owner identifier, review or expiration date and target profile. Exceptions are separate from audit findings. An expired or invalid exception cannot satisfy a policy gate. No free-form shell or PowerShell is accepted in a policy file.

Bundled profiles are explicit and versioned. User policies stay in files controlled by the consumer and are passed to each command. A profile's controls are bound to a provider, its native identifiers, capability (assess, manual remediation, automated remediation or externally managed) and risk requirements. The manifest declares OS applicability and per-control verification. If the role and detected host disagree, the command refuses to apply until the caller resolves the conflict. Unknown OS, wrong edition, unavailable engine or absent content produces a diagnostic and an incomplete or unsupported result, never a successful benchmark assessment. Fedora draft content and generic Arch audit are identified accurately. Windows domain-joined and MDM-managed policies require managed-state detection when it is available. The feature treats uncertain ownership as a manual review outcome.

Role-sensitive behavior protects developer compilers, Docker/Kubernetes/virtualization forwarding and firewall ownership, VPN routing, and intentional shared-user arrangements. Workload exceptions do not turn an external benchmark failure into a pass. NIST SP 800-63B-4 addresses password lifecycle for authentication verifiers; a profile that uses that guidance must identify its precise applicability and source rather than advertise NIST-wide compliance.

### User interface and automation

Follow existing naming conventions and add a `security` command group to the Linux `pds` CLI and public functions in the PowerShell module. Bash functions under `bash/common/security/` expose the same workflow for PDS consumers using a checkout or installed library. A `darwin/security.sh` entry point uses the common Unix workflow and macOS-specific adapter. It runs with the documented Bash version, independent of the user's interactive shell. The generated mSCP assessment runs under Zsh as required by its documentation. The command contracts are below.

| Operation | Linux CLI and macOS CLI (`./darwin/security.sh` in place of `pds security`) | PowerShell |
| --- | --- | --- |
| Discover supported policy and engine capabilities | `pds security profiles` | `Get-PdsSecurityProfile` |
| Explicitly install or locate pinned supported dependencies | `pds security setup --profile <id>` | `Install-PdsSecurityTools -Profile <id>` |
| Collect current evidence | `pds security audit --profile <id> --output <directory>` | `Invoke-PdsSecurityAudit -Profile <id> -OutputDirectory <directory>` |
| Plan remediation from a fresh report and policy | `pds security plan --report <path> --output <path>` | `New-PdsSecurityPlan -Report <path> -OutputPath <path>` |
| Apply exact reviewed plan | `pds security apply --plan <path> --approve <digest>` | `Invoke-PdsSecurityPlan -Plan <path> -ApprovedDigest <digest>` |
| Restore transaction changes | `pds security rollback --transaction <id>` | `Undo-PdsSecurityPlan -Transaction <id>` |
| Compare saved assessments | `pds security diff --before <report> --after <report>` | `Compare-PdsSecurityReport -Before <path> -After <path>` |

All operations support headless execution and machine-readable output. Human diagnostics use the error stream so they cannot corrupt JSON. PowerShell outputs structured objects and has parameter validation and help. State-changing Windows commands support `ShouldProcess`/`WhatIf`, with the exact approval and transaction requirements still enforced. Running the library import, default bootstrap or profile list does not install or activate hardening. The `setup` operation is an explicit installation action with its own progress/error reporting. Auditing can use pre-provisioned offline content and performs no implicit installs or updates. Any native engine that writes assessment-specific audit files must declare those locations and preserve pre-existing data. The macOS adapter captures the generated audit plist and log with restrictive permissions and records their native provenance. An audit must not activate a fix mode or overwrite existing host policy preferences.

Automation consumes a documented versioned report schema and exit meanings. A completed audit returns nonzero for required failed or incomplete unwaived controls, and a distinct code for invalid requests, unsupported policy, tool failure or interrupted operations. Report publication to an external system is a consumer action. The provided image build example installs a chosen backend, runs the local audit, creates an artifact, and gates using the policy outcome and coverage. Builders can call the sourceable functions already provided by PDS; PDS does not introduce dependency on Builders.

### Reports, evidence and drift

An assessment keeps a schema version, run ID and timestamps, PDS revision, OS identity and role, privilege and tool versions, policy revision/content digest, native profile IDs, per-provider scope and coverage, stable qualified rule IDs, observed result, expected setting when suitable for export, native evidence reference and remediation capability. It preserves native reports and a digest manifest in the chosen output directory. Reports never include passwords, private keys or raw credential material. Restricted diagnostic output is kept locally with appropriately restrictive ownership and permissions; portable exports contain redacted evidence and the redaction is identified. Machine names are optional in exported reports, with a caller-provided stable host identifier for comparisons. Backups and report records are distinct stores.

Each selected rule has an outcome such as `pass`, `fail`, `not_applicable`, `not_checked`, `error` or `manual`. A justified waiver is recorded alongside the actual result. Reports account for every selected rule; unexpected missing or duplicate results, parser failures and ambiguous values are incomplete. A raw tool hardening index remains supplemental alongside exact assessment counts. The gate requires every required applicable rule to pass or have a valid exception, with incomplete or manual required findings requiring explicit resolution. No arithmetic across independent standards is a compliance percentage.

Drift compares stable provider and rule identifiers for the same host, policy revision, native content digest, privilege coverage and assessment scope. It reports new failures, resolved findings, new unknowns, changed exceptions and unchanged results. A different content revision or coverage is flagged as a comparison boundary with a separate rule-set change summary, never mislabeled as detected host drift. The user can save an assessment on a recurring schedule through their existing OS scheduler or automation. PDS provides a callable command; it does not install a recurring job during setup.

### Remediation and transaction boundaries

Assessment and plan generation only collect information and write caller-selected artifacts. A plan binds the host and policy revision, engine versions and content digests to the observed preconditions for each selected action, the desired value, specific affected resources, change owner, predicted side effects, required privileges, recovery method and independent verification. A cryptographic digest identifies the plan content. The digest is an approval binding, not a signature or authorization mechanism. The command displays the plan and verifies the digest, trusted plan origin/file ownership and current host/configuration preconditions again before the first write. A changed target, policy, content, setting or tool requires a new plan. PDS accepts only its own typed action descriptions, validates them, and never executes arbitrary imported remediation text as privileged code.

Make backups before mutation for all included reversible actions, including absent values, prior permissions and ownership, and Windows local policy state where supported. The transaction store resides under a private administrative state location appropriate to the OS, with unique transaction IDs, atomic state transitions, a host binding and a journal of per-action before/after values and verification results. Its state is `prepared`, `applying`, `verified`, `failed`, `rolled_back` or `recovery_required`. Only one mutation transaction or rollback runs on a host at once. A second attempt returns a busy result. A failed/interrupted transaction retains evidence, stops subsequent changes and restores already-applied actions when restoration is proven safe. A later retry first reconciles incomplete journal entries and actual state, with ambiguous state requiring administrator resolution. A failed rollback remains visible with affected-resource and manual recovery operations. A rollback restores only the transaction's owned changes after comparing current state to the recorded applied state. External modifications are conflicts; no overwrite by default. A second rollback is idempotent and a repeat of an already compliant plan produces no redundant writes.

Use the existing SSH and update helpers when their contracts fit. Add or refactor only what is needed for reviewable behavior and end-to-end verification. Preserve their existing callers and intentional side effects. For SSH, validate effective configuration and preserve an independently proven remote administration path before activation. Windows Local Group Policy is lower precedence than AD Group Policy. On macOS, device-management profiles can enforce system and user preferences even when a local value appears writable. For managed devices, audit effective settings and identify where local remediation would be overridden, or where policy ownership cannot be determined. Do not change domain/MDM-managed policy or modify installed management profiles. PDS must also preserve firewall ownership, container routing, VPN connectivity, domain access and management services. On workstations, verify the expected developer tools and user session continue to operate after applicable changes.

Actions involving boot configuration, encryption/key material, domain policy, system-wide package replacement or full service/network reconfiguration may have external dependencies or irreversible effects. Show them as manual or separately managed if they cannot meet the recovery and post-check requirements. Never claim transactional recovery for an upstream tool that only backs up some settings. The acceptance criteria require tested remediation across the supported host matrix, with manual status explicitly visible for rules beyond the tested mutation set. A host should be left with the chosen policy after successful remediation, verified by real checks rather than a helper exit code.

### Installation, data and upgrades

PDS remains a standalone function library, with platform-native components under `bash/`, `pwsh/` and `darwin/`. Shared report and policy schemas are packaged as data with the Linux CLI, PowerShell module and macOS checkout entry point and versioned with the source. Loading definitions has no side effects. Each adapter declares tested supported versions and content identifiers, provenance and integrity verification. The macOS `setup` operation qualifies a supported Homebrew Bash plus the native tools and generated mSCP assessment content using the required release tag, OS baseline and recorded checksum. Use OS packages or versioned upstream artifacts with authenticity checks and documented license requirements. Acquiring dependencies is explicit. No arbitrary latest downloads or implicit tool updates during scanning or remediation. Support caller-supplied verified offline artifacts.

Keep reports and backups across app updates. A later PDS version can read compatible schemas or request a documented migration that preserves original data. Unknown schema versions are refused without data loss. Changing policy/tool content creates a distinct assessment revision. An in-progress transaction from an earlier compatible version can be reconciled or recovered without a fresh install. An unsupported transaction version requires the documented original-version recovery path. Existing PDS installations continue to run their old public helpers and bootstrap behavior. Uninstalling PDS does not remove machine security configuration or recovery records.

## Acceptance Criteria

- [ ] AC-01: Each supported OS and role can discover the matching available policy, engine, privilege requirements and coverage. Incompatible, unavailable and unsupported combinations fail explicitly without machine configuration changes.
- [ ] AC-02: Operators can install or select verified assessment tools and matching versioned content, including an offline provisioned toolset. Importing PDS and ordinary bootstrap retain their existing behavior and perform no compliance-related side effects.
- [ ] AC-03: Linux, Windows and macOS operators can run policy-based audits through their normal PDS entry points with unprivileged and elevated behavior correctly distinguished, preserving native evidence and accurately reporting each assessed, failed, unassessed and manual control.
- [ ] AC-04: Administrators can use versioned policies and reasoned exceptions that tailor a workload without misrepresenting native benchmark results. Invalid, stale or expired policy inputs cannot cause a successful policy gate.
- [ ] AC-05: Repeated assessments produce schema-valid, independently traceable evidence and a drift comparison that distinguishes actual host changes, coverage changes and rule-set revisions. Machine-readable policy outcomes are consistent across supported platforms.
- [ ] AC-06: An operator can review an exact remediation plan with affected resources, side effects, privileges, recovery and verification details. Generating it changes no host configuration and selecting an invalid, changed or stale plan cannot apply changes.
- [ ] AC-07: On each supported OS and role, explicit approved application brings the applicable individually automated controls in the minimum remediation catalogue to their desired effective state, preserves existing caller/workload functionality, and produces a subsequent independent assessment proving the result. Reapplying converged controls has no redundant effects.
- [ ] AC-08: Supported remediation changes can be rolled back to their actual pre-change state, including absent settings, with verification. An overlapping request, interrupted or partially failed action, failed restoration or external modification leaves recoverable records and never silently overwrites unrelated state.
- [ ] AC-09: Linux, Windows and macOS workstations, servers, container/Kubernetes and virtualized/VPN hosts retain their required functional access and connectivity during and after remediation. Local Windows and macOS management respects domain and MDM-controlled policy and uncertain ownership.
- [ ] AC-10: Reports, plans and administrative backups survive repeated executions and supported software upgrades without credential leakage, unsafe writes, stale-data reuse or silent evidence loss.
- [ ] AC-11: A scripted local image/CI consumer can install the dependencies, run a chosen assessment, use coverage-aware outcomes to accept or reject an image, retain evidence and rerun after remediation. The public user guides describe the tested support matrix and manual control boundaries.
- [ ] AC-12: The selected support matrix is demonstrated end to end through real disposable operating-system runs and independent review, including audit, plan, apply, verification, drift, rollback, concurrency, upgrade and failure paths. Existing PDS package, shell and PowerShell checks continue to pass.

## Test Plan

| Criterion | Proof |
| --- | --- |
| AC-01, AC-02 | Backend qualification and `tests/security/test_support.py`/PowerShell Pester equivalents test explicit unsupported distro/release, selected role conflict, missing dependencies, mismatched content, offline install with declared verified artifacts, and import/install/bootstrap before-and-after host configuration snapshots. Verify the actual tool version and compatible native profile IDs on each VM. |
| AC-03, AC-04 | `tests/security/test_reports.py` and `pwsh/tests/SecurityCompliance.Tests.ps1` exercise fixture outputs for native Linux, Windows and macOS engines, empty/partial/malformed output, restricted permissions, all status kinds, invalid or expired exceptions and native failure retained under a waiver. Run each qualified native engine independently on the same VM before comparing its actual assessment with the PDS report. For macOS, generate from the pinned mSCP baseline, check the selected rules, retain the native plist/log and verify any previously present audit records or policy preferences remain intact. |
| AC-05, AC-10 | Validate JSON against the published schema and raw artifact digests. Repeat on the same VM, change a known test setting through the OS, rescan, and check one expected drift entry. Replace the test policy/content revision and elevate a restricted scan to verify distinct comparison outcomes. Check export redaction, private file permissions, atomic interrupted writes, and read/restore compatibility across two supported PDS package states. |
| AC-06, AC-07 | Linux and macOS shell integration tests and Windows PowerShell integration checks capture actual system state for every applicable minimum-catalogue control, generate a plan, compare state before/after plan, alter an applicable precondition and verify apply refuses. Regenerate and approve, inspect each effective selected setting with an independent native tool or OS read, rerun the audit and verify the resulting findings. Run apply again and verify it makes no further writes. |
| AC-08, AC-10 | Real VM transactions include originally absent and existing settings. Inject a failed or interrupted action after a prior successful change, start a concurrent transaction, and resume with the recorded journal. Verify exact restored configuration/policy evidence, rollback idempotence, a deliberately failed rollback remains recoverable and a concurrent external edit is preserved. Tests use disposable state and retain failure artifacts. |
| AC-09 | Use disposable Linux developer and server hosts, a container/Kubernetes node and a VPN/virtualization network fixture. Maintain an independent management connection, verify a fresh login, container service/cluster connectivity and representative developer tasks before/after application and after rollback. Use a disposable Windows workstation and servers, including a member-server lab with a conflicting managed policy, and verify effective policy, a new remote administration connection, local interactive use and unchanged external policy. On macOS, use disposable or resettable Apple-native hosts, verify Homebrew/developer commands, a fresh local and authorized remote management session and relevant network traffic, and use an enrolled test Mac or effective managed-configuration-profile fixture on a real Mac to verify an externally controlled setting remains unchanged. Test unsupported ownership/role detection and an externally managed setting. |
| AC-11 | Install PDS through its documented Debian package path and run the complete example with a fixture deliberately failing one required control, one with missing coverage and one satisfying policy. Verify the consumer rejects the failing/incomplete evidence, retains native and normalized artifacts and accepts the corrected image. Repeat checkout-based Linux, macOS and module-based Windows automation using the same evidence contract. |
| AC-12 | Record exact PDS commit, engine version, OS build, role, content, command, observed exit codes, effective setting evidence and transaction outcome for each required matrix row. Run ShellCheck, package installation tests, existing Linux tests, module import, PSScriptAnalyzer, Pester, macOS native shell checks and the real native VM checks identified by `scripts/vm-set.ps1`. Run the full applicable CI checks; report any unresolved proof as unverified. |

## Tasks

None yet; written once the document is planned.

## Open Questions

None. The owner selected Linux, Windows and macOS and individually verified, reversible remediation on 2026-12-19. Both decisions are incorporated in Design and the criteria.

## Review Log

| Date | Review | Kind | Commit | Model | Isolation | Outcome |
| --- | --- | --- | --- | --- | --- | --- |

## Sources

- [Original Linux administration discussion](https://www.reddit.com/r/linuxadmin/comments/1y7aowb/ultimatesyshardening_280_two_hardening_profiles/). Feature inspiration; exact discussion unavailable during research.
- [Parallel sysadmin discussion](https://www.reddit.com/r/sysadmin/comments/1y6kcgz/ultimatesyshardening_280_two_hardening_profiles/). The author describes complementary use with established compliance tooling and the scope of the free checks.
- [Ultimate Hardening v2.8.0 release](https://github.com/Kal1010101/ultimate-sys-hardening/releases/tag/v2.8.0) and [tagged README](https://github.com/Kal1010101/ultimate-sys-hardening/blob/v2.8.0/README.md). Role-sensitive behavior, profile separation, audit formats, preview and rollback claims.
- [Ultimate Hardening v2.9.3 release](https://github.com/Kal1010101/ultimate-sys-hardening/releases/tag/v2.9.3). The current release at the time of research describes prior original-permission records missing for some hosts and a correction to state display.
- [OpenSCAP security policies](https://www.open-scap.org/security-policies/) and [SCAP assessment guide](https://www.open-scap.org/getting-started/). Machine-readable policies, scans and reports.
- [ComplianceAsCode project](https://github.com/ComplianceAsCode/content), [published profiles](https://complianceascode.github.io/content-pages/guides/index.html) and [package installation](https://complianceascode.readthedocs.io/en/latest/manual/user/10_install.html). Distribution-specific content, draft profile status and upstream distribution mechanisms.
- [Ubuntu Security Guide](https://documentation.ubuntu.com/security/compliance/usg/). Ubuntu-native benchmark and tailoring candidate, subject to availability/licensing of the selected subscription and content.
- [Lynis](https://github.com/CISOfy/lynis) and [Lynis reporting documentation](https://cisofy.com/documentation/lynis/get-started). Unix assessment and native report format.
- [Ansible Lockdown](https://github.com/ansible-lockdown) and [DevSec OS hardening role](https://github.com/dev-sec/ansible-collection-hardening/blob/master/roles/os_hardening/README.md). Existing native policy remediation alternatives and role-specific configuration requirements.
- [Microsoft Security Compliance Toolkit](https://learn.microsoft.com/windows/security/threat-protection/windows-security-configuration-framework/security-compliance-toolkit-10). Windows security baselines, Policy Analyzer, GPO2PolicyRules and LGPO.
- [HardeningKitty stable upstream](https://github.com/scipag/HardeningKitty). Windows assessment and remediation capabilities, locale and partial restoration limits.
- [Windows Group Policy scope](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/manage/group-policy/group-policy-scope). Precedence of local, site, domain and OU policy.
- [Microsoft DSC overview](https://learn.microsoft.com/en-us/powershell/dsc/overview/). Get, Test and Set resource semantics.
- [macOS Security Compliance Project](https://github.com/usnistgov/macos_security) and [published releases](https://github.com/usnistgov/macos_security/releases). Version-specific Apple baselines and audit output.
- [mSCP Tahoe Guidance Revision 3](https://github.com/usnistgov/macos_security/releases/tag/tahoe_rev3) and [mSCP 2.0 Release 27.1](https://github.com/usnistgov/macos_security/releases/tag/release_27.1). Required macOS content sources and release-specific benchmarks.
- [mSCP compliance script generation](https://pages.nist.gov/macos_security/compliance-scripts/how-to-generate-compliance-scripts/). Generated Zsh assessment, check-only operation and audit plist/log destinations.
- [Apple managed preferences](https://developer.apple.com/documentation/devicemanagement/managedpreferences) and [macOS 27 compatibility](https://support.apple.com/en-us/127255). Device-managed preference behavior and supported architecture planning.
- [GitHub-hosted runner images](https://github.com/actions/runner-images/blob/main/README.md) and [macOS 26 availability](https://blog.github.com/changelog/2026-02-26-macos-26-is-now-generally-available-for-github-hosted-runners/). Available native CI environments and required additional lab coverage.
- [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b/authenticators/). Authentication and password lifecycle guidance.
