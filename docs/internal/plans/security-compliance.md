---
status: planned
status_description: "Owner accepted the independently reviewed baseline; implementation and native verification pending."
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
  - pwsh/scripts/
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
  - renovate.json5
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

ComplianceAsCode publishes release-specific Debian, Ubuntu and Fedora content. Several Fedora profiles are explicitly listed as drafts; availability or naming alone cannot establish official coverage. Microsoft documents that the Security Compliance Toolkit includes workstation and server baselines, Policy Analyzer for comparisons and LGPO for exporting and applying local policy. HardeningKitty documents a limited backup and restoration contract. mSCP publishes version-specific baselines and generates Zsh assessment scripts, which write an audit plist and log in addition to reporting results. PDS qualifies a generated assessment using isolated PDS-owned destinations and distinguishes those artifacts from host policy changes. Apple documents that device-management profiles can force preferences. PDS treats those settings as externally managed and uses supported OS read APIs to check them.

### Required delivery support matrix

The following matrix defines the target scope for completion. Expand each row into individual OS release × architecture × applicable role combinations. Use a disposable native VM or physical test machine for every listed combination, with the exact installed OS build, engine release, rule-set version, digest and applicable catalogue controls recorded. Each combination has a separate evidence verdict. Qualify engine versions and content in the checked-in support manifest during the work, using the listed providers and sources. A candidate that cannot satisfy the declared combination requires an alternative provider that can, or an owner-approved normative revision before the feature can complete.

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

| PDS control ID | Required effective state and source mapping |
| --- | --- |
| `linux.aslr` | `kernel.randomize_va_space=2`, full address-space randomization. Linux kernel documentation, native SCAP rule where available. |
| `linux.protected-hardlinks` | `fs.protected_hardlinks=1`. Linux kernel documentation, native SCAP rule where available. |
| `linux.protected-symlinks` | `fs.protected_symlinks=1`. Linux kernel documentation, native SCAP rule where available. |
| `linux.ssh-password-auth`, `linux.ssh-interactive-auth`, `linux.ssh-public-key-auth`, `linux.ssh-root-login` | Effective OpenSSH values `PasswordAuthentication=no`, `KbdInteractiveAuthentication=no`, `PubkeyAuthentication=yes` and `PermitRootLogin=no`. Existing PDS policy (`bash/common/admin/ssh_security.sh:18-24`) and applicable native benchmark rules. Required only for a selected SSH server role with verified alternate access. Each outcome is independent. A shared managed config file and daemon reload can be one atomic resource action when all four controls are selected together. |
| `windows.logon-inactivity` | Local interactive logon machine inactivity timeout of 900 seconds or an already more restrictive nonzero timeout. Microsoft security baseline. |
| `windows.firewall-enabled` | Enable the individually selected applicable local firewall profiles, preserving pre-existing firewall rules and management connectivity. Microsoft security baseline. |
| `windows.process-creation-audit` | Process Creation advanced audit policy includes successful events, preserving any already enabled failure auditing. Microsoft security baseline. |
| `macos.firewall-enabled` | Application Firewall enabled, mSCP `system_settings_firewall_enable`. |
| `macos.firewall-stealth` | Stealth mode enabled when Application Firewall is enabled and no approved workload exception requires otherwise, mSCP `system_settings_firewall_stealth_mode_enable`. |
| `macos.network-time` | Network time enabled, without changing the configured time server, mSCP `os_time_server_enabled` / `system_settings_time_server_enforce` where the release baseline maps the same effective state. |

The catalogue defines the default expected values for the PDS-owned baseline, including Arch. The checked-in support manifest maps these stable PDS IDs to the exact native rule IDs and versions where the effective setting and expected value actually agree. A native check for a managed preference can fail while an independent OS effective-value check passes. Retain both results without changing the benchmark verdict. When a role cannot safely change an applicable setting (including routing, remote access or managed policy), classify remediation as manual or externally managed, preserving the independent assessment outcome. An authorized exception can alter tailored policy evaluation while native evidence remains intact. The catalogue is a minimum delivered set for each applicable platform and role alongside the wider matched baseline assessment. Rules outside the proven automated catalogue remain assessed and can be manually remediated and reassessed. Each advertised action must meet the same end-to-end criterion. Verify persistent and effective values independently after application, rollback and a deliberate restart on disposable hosts where persistence is claimed. Profiles never use an action that contradicts a required workload capability or an administrator's approved exception.

### Policy and compatibility

The policy manifest holds a schema version, stable policy ID, revision, target OS family and release or edition, role, applicable baseline provider and content version/digest, selected rule IDs, typed parameter overrides, and exceptions. An exception names the source rule, reason, reviewer/owner identifier, review or expiration date and target profile. Exceptions are separate from audit findings. An expired or invalid exception cannot satisfy a policy gate. No free-form shell or PowerShell is accepted in a policy file.

Bundled profiles are explicit and versioned. User policies stay in files controlled by the consumer. A profile's controls are bound to a provider, its native identifiers, capability (assess, manual remediation, automated remediation or externally managed) and risk requirements. The manifest declares OS applicability and per-control verification. If the role and detected host disagree, the command refuses to apply until the caller resolves the conflict. Unknown OS, wrong edition, unavailable engine or absent content produces a diagnostic and an incomplete or unsupported result, never a successful benchmark assessment. Fedora draft content and generic Arch audit are identified accurately. Windows domain-joined and MDM-managed policies require managed-state detection when it is available. The feature treats uncertain ownership as a manual review outcome. User-scoped policy evaluation requires an explicitly selected target user, resolved to a stable OS principal (Windows SID or Unix UID and identity record), whose session or profile the native engine can actually read. An absent, inaccessible or ambiguous target yields `not_checked` or a refused action. The elevated operator's identity is recorded separately and never used as an implicit substitute for the assessed principal. Machine-only policy identifies that scope explicitly.

Role-sensitive behavior protects developer compilers, Docker/Kubernetes/virtualization forwarding and firewall ownership, VPN routing, and intentional shared-user arrangements. Workload exceptions do not turn an external benchmark failure into a pass. NIST SP 800-63B-4 addresses password lifecycle for authentication verifiers; a profile that uses that guidance must identify its precise applicability and source rather than advertise NIST-wide compliance.

### User interface and automation

Follow existing naming conventions and add a `security` command group to the Linux `pds` CLI and public functions in the PowerShell module. Bash functions under `bash/common/security/` expose the same workflow for PDS consumers using a checkout or installed library. A `darwin/security.sh` entry point uses the common Unix workflow and macOS-specific adapter. It runs with the documented Bash version, independent of the user's interactive shell. The generated mSCP assessment runs under Zsh as required by its documentation. The command contracts are below.

| Operation | Linux CLI and macOS CLI (`./darwin/security.sh` in place of `pds security`) | PowerShell |
| --- | --- | --- |
| Discover supported policy and engine capabilities | `pds security profiles` | `Get-PdsSecurityProfile` |
| Explicitly install or locate pinned supported dependencies | `pds security setup --profile <id>` or `--policy <file>` (optional `--offline <directory>`) | `Install-PdsSecurityTools -Profile <id>` or `-PolicyPath <file>` (optional `-OfflineDirectory <directory>`) |
| Collect current evidence | `pds security audit --profile <id> --output <directory>` or `--policy <file>`; optional `--exceptions <file>`, `--host-id <id>`, `--target-user <principal>` | `Invoke-PdsSecurityAudit -Profile <id> -OutputDirectory <directory>` or `-PolicyPath <file>`; optional `-ExceptionsPath <file>`, `-HostId <id>`, `-TargetUser <principal>` |
| Plan remediation from a fresh report and policy | `pds security plan --report <path> --output <path>` | `New-PdsSecurityPlan -Report <path> -OutputPath <path>` |
| Apply exact reviewed plan | `pds security apply --plan <path> --approve <digest>` | `Invoke-PdsSecurityPlan -Plan <path> -ApprovedDigest <digest>` |
| Restore transaction changes | `pds security rollback --transaction <id>` | `Undo-PdsSecurityPlan -Transaction <id>` |
| Compare saved assessments | `pds security diff --before <report> --after <report>` | `Compare-PdsSecurityReport -Before <path> -After <path>` |

All operations support headless execution and machine-readable output. CLI `--json` produces a schema-valid operation result on stdout, and PowerShell outputs the corresponding typed object. Human diagnostics use the error stream so they cannot corrupt JSON. A documented `pwsh -File pwsh/scripts/security.ps1` CLI accepts the same operation names and policy/plan/report arguments, serializes the object and exits with its outcome code. Module calls never exit the caller's PowerShell session. `--profile` and `--policy` are mutually exclusive. Exceptions are loaded only with the selected audit policy and merged by rule ID after schema validation, and report/plan/transaction references bind the resulting immutable policy, exceptions and target principal. Supplying changed policy or exception files requires a new audit and plan. State-changing Windows commands support `ShouldProcess`/`WhatIf`, with the exact approval and transaction requirements still enforced. Running the library import, default bootstrap or profile list does not install or activate hardening. The `setup` operation is an explicit installation action with its own progress/error reporting. Auditing can use pre-provisioned offline content and performs no implicit installs or updates. Native engines run with isolated PDS-owned per-run artifact destinations, using a supported output option or a qualified, pinned generator that preserves the native check logic and confines its output paths. If isolation is unavailable, the adapter refuses to execute that scanner and records the relevant coverage as unavailable. In particular PDS must never redirect, clear, overwrite or restore another mSCP invocation's existing audit plist, log or managed exemptions. Read managed exemptions independently when appropriate and preserve their provenance. A partial or interrupted assessment stays in its own run store with an incomplete outcome. An audit must not activate a fix mode or overwrite existing host policy preferences.

Automation consumes a documented versioned report schema and exit meanings. Exit code 0 denotes an operation completed successfully (for audit, the tailored policy is satisfied). Code 1 denotes a completed audit with unsatisfied policy, including failed, manual or unassessed required controls. Code 2 denotes invalid input or unsupported policy, 3 engine or integrity failure, and 4 busy, interrupted, recovery-required or conflicting host state. The object includes the exact operation status and numeric outcome code. Diff exit code 0 means the comparison completed, with findings in the result. Report publication to an external system is a consumer action. The provided image build example installs a chosen backend, runs the local audit, creates an artifact, and gates using the policy outcome and coverage. Builders can call the sourceable functions already provided by PDS; PDS does not introduce dependency on Builders.

### Reports, evidence and drift

An assessment keeps a schema version, run ID and timestamps, PDS revision, OS identity and role, assessed principal/scope and operator privilege, tool versions, policy revision/content digest, native profile IDs, per-provider scope and coverage, stable qualified rule IDs, observed result, expected setting when suitable for export, native evidence reference and remediation capability. It preserves native reports and a digest manifest in the chosen output directory. Reports never include passwords, private keys or raw credential material. Restricted diagnostic output is kept locally with appropriately restrictive ownership and permissions; portable exports contain redacted evidence and the redaction is identified. Machine names and principal display names are optional in exported reports; the caller can provide a stable host identifier for portable comparisons. A private local host binding and target principal binding are used for apply and rollback instead of trusting a caller-supplied report ID. Backups and report records are distinct stores.

The report inventories every rule in the source benchmark, even when the policy excludes or does not select it. Each rule has an assessment outcome `pass`, `fail`, `not_applicable`, `not_checked`, `error` or `manual`, where `manual` means evaluation requires a human-observed check whose result has not been independently established. Separate remediation capability identifies `automated`, `manual`, `externally_managed` or `not_applicable`. A verified pass or fail is retained regardless of remediation capability. Flags record selection, requirement, exclusion and valid waiver. A justified waiver is recorded alongside the actual result. Unexpected missing or duplicate results, parser failures and ambiguous values are incomplete. A raw tool hardening index remains supplemental alongside exact assessment counts. Report the native benchmark outcome and coverage independently of the tailored PDS policy outcome. A partial selection cannot attain a complete native benchmark verdict. A tailored policy is satisfied only when every required applicable rule is verified passing or has an explicitly valid exception for its assessed failure; manual, error and unchecked required rules cannot pass through an exception until independent evidence resolves them. A completed remediation transaction verifies only its selected actions. The subsequent audit separately determines the overall policy outcome and can remain unsatisfied. No arithmetic across independent standards is a compliance percentage.

Drift compares stable provider and rule identifiers for the same host identifier, assessed principal, policy revision, native content digest, privilege coverage and assessment scope. It reports new failures, resolved findings, new unknowns, changed exceptions and unchanged results. A different content revision, principal or coverage is flagged as a comparison boundary with a separate rule-set or scope change summary, never mislabeled as detected host drift. The user can save an assessment on a recurring schedule through their existing OS scheduler or automation. PDS provides a callable command; it does not install a recurring job during setup.

### Remediation and transaction boundaries

Assessment and plan generation collect information and write evidence artifacts only. A plan binds the host and assessed target principal, policy revision, engine versions and content digests to the observed preconditions for each selected action, the desired value, specific affected resources, change owner, predicted side effects, required privileges, recovery method and independent verification. A cryptographic digest identifies the plan content. The digest binds approval to content and does not establish authorization. The command displays the plan and verifies the digest, trusted plan origin/file ownership and current host/configuration preconditions before the first write and at every action's mutation boundary. A changed target, principal, policy, content, setting or tool requires a new plan. Resolve and verify the actual principal independently before every user-scoped action. PDS accepts only its own typed action descriptions, validates them, and never executes arbitrary imported remediation text as privileged code.

Make backups before mutation for all included reversible actions, including absent values, prior permissions and ownership, and Windows local policy state where supported. The transaction store resides under a private administrative state location appropriate to the OS, with unique transaction IDs, atomic state transitions, a host binding and a journal of per-action before/after values and verification results. Its state is `prepared`, `applying`, `verified`, `failed`, `rolled_back` or `recovery_required`. All audit, setup, plan creation, apply and rollback operations that read or change coherent host state acquire one OS-backed host-wide operation lock. Explicit setup provisions an administrator-owned non-replaceable lock with access for permitted assessment users; an audit without required access reports incomplete and cannot generate an actionable plan. A competing operation returns busy without touching host or engine state. The PDS lock coordinates only PDS operations. Native scanner outputs remain isolated from independent scanner or MDM runs even if such tools do not take the lock. Offline report diff operates on immutable input files without a host-state lock. A failed/interrupted transaction retains evidence, stops subsequent changes and restores already-applied actions when restoration is proven safe. A later retry first reconciles incomplete journal entries and actual state, with ambiguous state requiring administrator resolution. A failed rollback remains visible with affected-resource and manual recovery operations. The journal tracks the latest owner transaction for each canonical resource; an approved new transaction records its ownership and predecessor, and an older transaction cannot restore a resource still owned by a later committed or unresolved transaction, including when both wrote identical values. Validate both latest ownership and recorded applied state before restoring. External modifications are conflicts and are preserved. For each action, re-read preconditions immediately before mutation, verify the expected post-state after mutation, and stop on changes made by another process. Use atomic local writes and native locking wherever supported. A second rollback is idempotent and a repeat of an already compliant plan produces no redundant writes.

For all privileged operations, input policies, offline artifacts, plans and journals are opened from a trusted local location, checked for expected ownership, permissions and regular-file identity and validated from the same immutable bytes consumed. Reports and plans are created in a new run directory owned by the executing principal beneath a validated directory. Privileged writers reject symlinks, Windows reparse points, unsafe hard links, unexpected existing artifacts and untrusted or replaceable parent paths. Hold and verify destination identity through atomic creation/rename using the native safe file primitives, or refuse a path whose identity cannot be guaranteed. No caller path may redirect a privileged read, write, permission change or cleanup outside its approved destination. A path conflict preserves existing and unrelated files, emits an error and does not proceed with host changes. Users can copy the completed redacted export from the trusted run directory as their ordinary account.

Use the existing SSH and update helpers when their contracts fit. Add or refactor only what is needed for reviewable behavior and end-to-end verification. Preserve their existing callers and intentional side effects. Before any action that can interrupt administration (including SSH activation, firewall enablement and stealth mode), verify configuration, require a separately verified local or out-of-band administrative recovery path and a pre-change authorized management/connectivity health check. If the recovery path or relevant health check is unavailable, the action is manual. Bind the recovery precondition to the approved plan and recheck it before activation. After activation verify a new authorized management connection and workload connectivity, restoring the action using the recorded prior state through the unaffected recovery path if the check fails. For a remotely invoked action, the recovery path must not depend on the session or service being changed. Windows Local Group Policy is lower precedence than AD Group Policy. On macOS, device-management profiles can enforce system and user preferences even when a local value appears writable. For managed devices, audit effective settings and identify where local remediation would be overridden, or where policy ownership cannot be determined. Do not change domain/MDM-managed policy or modify installed management profiles. PDS must also preserve firewall ownership, container routing, VPN connectivity, domain access and management services. On workstations, verify the expected developer tools and user session continue to operate after applicable changes.

Actions involving boot configuration, encryption/key material, domain policy, system-wide package replacement or full service/network reconfiguration may have external dependencies or irreversible effects. Show them as manual or separately managed if they cannot meet the recovery and post-check requirements. Never claim transactional recovery for an upstream tool that only backs up some settings. The acceptance criteria require tested remediation across the supported host matrix, with manual status explicitly visible for rules beyond the tested mutation set. A successful transaction establishes the selected controls' desired effective state through independent readback. A subsequent audit may still find unsatisfied manual or unassessed required controls.

### Installation, data and upgrades

PDS remains a standalone function library, with platform-native components under `bash/`, `pwsh/` and `darwin/`. Shared report and policy schemas are packaged as data with the Linux CLI, PowerShell module and macOS checkout entry point and versioned with the source. Loading definitions has no side effects. The trusted checked-in support manifest identifies the independent executable, package, generation-input and benchmark content identities, pinned versions and expected digests or trusted signed package identities before any third-party executable is run. Native OS-provided tools use the verified OS installation and fixed approved tool locations. Setup uses independently verified official signatures/checksums or package-manager trust metadata that binds the exact pinned version and artifact. Verify the installed executable identities and content before execution, authorize no PATH-based substitution, and refuse mismatched, unqualified or untrusted artifacts even if they are already installed or caller-supplied offline. Generated mSCP scripts must be produced from trusted pinned generation tools and inputs and have their independently recorded qualified digest, or be reproduced and verified against the trusted generation manifest, before privileged use. The macOS `setup` operation qualifies a supported Homebrew Bash and generated assessment content using the required release tag, OS baseline and verified artifact identity. Express third-party release and checksum pins in updater-readable manifests with Renovate discovery through existing managers or an explicit manager in `renovate.json5`. A proposed pin update must be verified against its independent upstream identity and requalify affected combinations before being treated as supported. Acquiring dependencies is explicit. No arbitrary latest downloads or implicit tool updates during scanning or remediation.

Keep reports and backups across app updates. A later PDS version can read compatible schemas or request a documented migration that preserves original data. Unknown schema versions are refused without data loss. Changing policy/tool content creates a distinct assessment revision. An in-progress transaction from an earlier compatible version can be reconciled or recovered without a fresh install. An unsupported transaction version requires the documented original-version recovery path. Existing PDS installations continue to run their old public helpers and bootstrap behavior. Uninstalling PDS does not remove machine security configuration or recovery records.

## Acceptance Criteria

- [ ] AC-01: Each supported OS and role can discover the matching available policy, engine, privilege requirements and coverage. Incompatible, unavailable and unsupported combinations fail explicitly without machine configuration changes.
- [ ] AC-02: Operators can install or select independently verified, pinned assessment tools and matching versioned content, including an offline provisioned toolset. Wrong versions, integrity failures and unqualified artifacts cannot execute. The repository's dependency updater discovers the third-party release pins. Importing PDS and ordinary bootstrap retain their existing behavior and perform no compliance-related side effects.
- [ ] AC-03: Linux, Windows and macOS operators can run policy-based audits through their normal PDS entry points with unprivileged and elevated behavior correctly distinguished, correctly bind assessments to the selected target user or machine, preserve existing and new native evidence, and accurately report each assessed, failed, unassessed and manual control.
- [ ] AC-04: Administrators can use versioned policies and reasoned exceptions that tailor a workload without misrepresenting native benchmark results or coverage. Invalid, stale or expired policy inputs cannot cause a successful policy gate.
- [ ] AC-05: Repeated assessments produce schema-valid, independently traceable evidence and a drift comparison that distinguishes actual host changes, coverage changes and rule-set revisions. Machine-readable policy outcomes are consistent across supported platforms.
- [ ] AC-06: An operator can review an exact remediation plan with affected resources, target principal, side effects, privileges, recovery and verification details. Generating it changes no host configuration. Selecting an invalid, changed or stale plan cannot apply changes, and changed per-action state is refused at the mutation boundary.
- [ ] AC-07: On each supported OS and role, explicit approved application brings the applicable individually automated controls in the minimum remediation catalogue to their desired effective state, preserves existing caller/workload functionality, and produces a subsequent independent assessment proving the result. Reapplying converged controls has no redundant effects.
- [ ] AC-08: Supported remediation changes can be rolled back to their actual pre-change state, including absent settings, with verification. Competing assessments and mutation requests, interrupted or partially failed actions, failed restoration, external modifications and rollback of resources still owned by a later transaction are managed consistently without silently overwriting unrelated state or native audit records.
- [ ] AC-09: Linux, Windows and macOS workstations, servers, container/Kubernetes and virtualized/VPN hosts retain their required functional access and connectivity during and after remediation. Automated actions that can disrupt administration are refused without an independent recovery path and health-check capability, and are restored if their post-change connectivity check fails. Local Windows and macOS management respects domain and MDM-controlled policy and uncertain ownership.
- [ ] AC-10: Reports, plans and administrative backups survive repeated executions and supported software upgrades without credential leakage, unsafe writes, stale-data reuse or silent evidence loss. Unsafe or replaced paths and independently managed scanner destinations are refused without altering unrelated resources or external scanner evidence.
- [ ] AC-11: A scripted local image/CI consumer can install the dependencies, run a chosen assessment, use coverage-aware outcomes to accept or reject an image, retain evidence and rerun after remediation. The public user guides describe the tested support matrix and manual control boundaries.
- [ ] AC-12: The selected support matrix is demonstrated end to end through real disposable operating-system runs and independent review, including audit, plan, apply, verification, drift, rollback, concurrency, upgrade and failure paths. Existing PDS package, shell and PowerShell checks continue to pass.

## Test Plan

| Criterion | Proof |
| --- | --- |
| AC-01, AC-02 | Backend qualification and `tests/security/test_support.py`/PowerShell Pester equivalents test explicit unsupported distro/release, selected role conflict, missing dependencies, mismatched content, wrong executable version, digest/signature mismatch, unqualified offline content and substitution of a preinstalled tool. Verify no rejected artifact runs, then exercise offline install with declared verified artifacts and import/install/bootstrap before-and-after host configuration snapshots. Verify the actual tool version and compatible native profile IDs for every OS/architecture/role combination. Run Renovate validation and a representative outdated-version update discovery check, verifying each new dependency class can produce a proposed pin update without applying it. |
| AC-03, AC-04 | `tests/security/test_reports.py` and `pwsh/tests/SecurityCompliance.Tests.ps1` exercise fixture outputs for native Linux, Windows and macOS engines, empty/partial/malformed output, restricted permissions, all status kinds, invalid or expired exceptions, and pass/fail outcomes preserved for manual or externally managed remediation. Run each qualified native engine independently on the same VM before comparing its actual assessment with the PDS report, using a distinct administrator and standard target user and an ambiguous/inaccessible target test. For macOS, generate from the pinned mSCP baseline, check the selected rules, retain isolated native plist/log, and verify another independently managed mSCP destination (including its exceptions) and policy preferences remain untouched even during a separate scan. Verify a non-isolatable scanner is refused. Check full source-rule inventory and excluded/unassessed controls in the public report. |
| AC-05, AC-10 | Validate JSON against the published schema and raw artifact digests. Repeat on the same VM with an explicit stable host ID and user identity, change a known test setting through the OS, rescan, and check one expected drift entry. Replace the test policy/content revision, switch user and elevate a restricted scan to verify distinct comparison outcomes. Check export redaction, private file permissions, atomic interrupted writes, and read/restore compatibility across two supported PDS package states. On disposable filesystem fixtures, use unsafe ownership, unsafe link/reparse types, unexpectedly existing artifacts and changed directory/target identities, and verify rejection and preservation of unrelated sentinel files, external scan results and managed exemptions. |
| AC-06, AC-07 | Linux and macOS shell integration tests and Windows PowerShell integration checks capture actual system state for every applicable minimum-catalogue control, generate a plan, compare state before/after plan, alter an applicable precondition and verify apply refuses. Use a distinct administrator and user target and reject a changed/ambiguous target. Regenerate and approve, inspect each catalogue expected value with an independent native tool or OS read, rerun the audit, verify the resulting findings and verify persistence after a deliberate restart on disposable hosts. Run apply again and verify it makes no further writes. Keep a required manual control failing and demonstrate that a successful selected-control transaction does not imply overall policy or native benchmark success. |
| AC-08, AC-10 | Real VM transactions include originally absent and existing settings. Inject a failed or interrupted action after a prior successful change, start concurrent assessment and apply operations, and resume with the recorded journal. Test interruption while an independent scanner has existing audit files and while it writes only its own destination, changing a later action's resource after the first action, sequential transactions owning an overlapping resource even with identical resulting values, and refusing to roll back the older owner. Verify exact restored configuration/policy evidence (including persistent state after restart), rollback idempotence, a deliberately failed rollback remains recoverable and a concurrent external edit is preserved. Tests use disposable state and retain failure artifacts. |
| AC-09 | Use disposable Linux developer and server hosts, a container/Kubernetes node and a VPN/virtualization network fixture. Maintain an independent management connection, verify a fresh login, container service/cluster connectivity and representative developer tasks before/after application and after rollback. Use a disposable Windows workstation and servers, including a member-server lab with a conflicting managed policy, and verify effective policy, a new remote administration connection, local interactive use and unchanged external policy. On macOS, use disposable or resettable Apple-native hosts, verify Homebrew/developer commands, a fresh local and authorized remote management session and relevant network traffic, and use an enrolled test Mac or effective managed-configuration-profile fixture on a real Mac to verify an externally controlled setting remains unchanged. For SSH and each applicable firewall action, test refusal with no independent recovery access or health check, then simulate an unsuccessful post-change health check on an isolated VM and prove restoration through the verified alternate path. Test unsupported ownership/role detection and an externally managed setting. |
| AC-11 | Install PDS through its documented Debian package path and run the complete example with a deliberately failing required control, missing coverage case and satisfying policy. Exercise the published CLI and PowerShell process entry points with custom policy, exceptions, stable host ID, target principal and JSON/structured output, and verify exact exit meanings. Verify a successful remediation transaction with remaining required manual failures does not pass the audit gate. The consumer rejects failing/incomplete evidence, retains native and normalized artifacts and accepts the corrected image. Repeat checkout-based Linux, macOS and module-based Windows automation using the same evidence contract. |
| AC-12 | Record exact PDS commit, engine version, OS build, role, architecture, content, command, observed exit codes, effective setting evidence and transaction outcome for every individual supported release/architecture/role combination in the matrix. Run ShellCheck, package installation tests, existing Linux tests, module import, PSScriptAnalyzer, Pester, macOS native shell checks and the real native VM checks identified by `scripts/vm-set.ps1`. Run the full applicable CI checks; report any unresolved proof as unverified. |

## Tasks

None yet; written once the document is planned.

## Open Questions

None. The owner selected Linux, Windows and macOS and individually verified, reversible remediation on 2026-12-19. Both decisions are incorporated in Design and the criteria.

## Review Log

| Date | Review | Kind | Commit | Model | Isolation | Outcome |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-12-19 | R-1 | spec | `7ac69e025503f73a335c346b966f996831a06e10` | unknown | procedural | Four blocking and four should-fix findings; all applied in revision. Model identity not attested. |
| 2026-12-19 | R-2 | spec | `fc7f065d37e574b749de9f09cad086a998e25410` | unknown | procedural | Two blocking and three should-fix findings; all applied in revision. Model identity not attested. |
| 2026-12-19 | R-3 | spec | `5ec56ba06116987b546dc9129c8f12971a20e319` | unknown | procedural | No findings. Model identity not attested. |
| 2026-12-19 | R-3 | spec | `5ec56ba06116987b546dc9129c8f12971a20e319` | n/a | n/a | accepted by owner |

### R-1

FINDING: F-01
KIND: factual
SEVERITY: blocking
WHERE: Design, Policy and compatibility, Reports, evidence and drift, Remediation and transaction boundaries; AC-03, AC-05, AC-06; Test Plan
EVIDENCE: `security-compliance.md:96,118,142,146,150` requires machine and user assessment but defines neither the assessed user identity nor how elevation affects it. On Windows and macOS, the elevated caller and intended workstation user can differ. The report and plan can therefore describe and change the wrong user's settings while passing the stated checks.
PROPOSAL: Bind user-scoped evidence and actions to an explicit target principal and verify that binding independently of the elevated caller. Test a standard user and a different administrative account, including refusal when the target principal cannot be established.

FINDING: F-02
KIND: factual
SEVERITY: blocking
WHERE: Design, User interface and automation, Reports, evidence and drift, Remediation and transaction boundaries; AC-03, AC-05, AC-08, AC-10; Test Plan
EVIDENCE: `security-compliance.md:84,136,150,152` acknowledges that mSCP writes native assessment files outside the selected output directory, but only serializes mutation and rollback transactions. The official mSCP compliance script guide confirms shared audit plist and log locations. Concurrent assessments or an assessment during remediation can produce mixed evidence or overwrite another run's files.
PROPOSAL: Isolate assessment-specific artifacts where supported and serialize operations that share engine state or require coherent host observations. Test simultaneous assessments and assessment during remediation, including preservation of existing native records after interruption.

FINDING: F-03
KIND: factual
SEVERITY: blocking
WHERE: Design, Remediation and transaction boundaries; AC-06, AC-07, AC-08; Test Plan
EVIDENCE: `security-compliance.md:150-152` checks plan preconditions before the first write and determines rollback safety by comparing current state to the recorded applied state. It does not specify how subsequent actions respond to intervening resource changes, or how an older transaction respects a newer transaction that has taken ownership of the same resource.
PROPOSAL: Revalidate each action's relevant state and ownership at the point of mutation, and prevent rollback from changing a resource owned by a later transaction. Test an intervening change before a later action and overlapping resources in sequential, individually completed transactions.

FINDING: F-04
KIND: factual
SEVERITY: blocking
WHERE: Design, Candidate engines and selection, Installation, data and upgrades; AC-02, AC-10; Test Plan
EVIDENCE: `security-compliance.md:71,160` permits caller-supplied offline artifacts and describes authenticity checks and a recorded checksum. The pinned delivery convention requires independently pinned checksums before executable tools run and rejects silent substitution of preinstalled versions. The current proof tests mismatched content and installation with declared verified artifacts but does not establish rejection of untrusted artifacts.
PROPOSAL: Require the trusted support manifest to identify independently verified executable and content versions, including generated assessment artifacts, before privileged use. Test wrong versions, failed integrity verification and unqualified offline artifacts, including refusal to execute them.

FINDING: F-05
KIND: factual
SEVERITY: should-fix
WHERE: Design, Minimum individually reversible remediation catalogue, Policy and compatibility; AC-04, AC-07; Test Plan
EVIDENCE: `security-compliance.md:108-112,116-118` names controls but leaves desired values and rule mappings unspecified, including the explicit PDS baseline required for Arch. A chosen value could satisfy AC-07's desired-state check without establishing the promised hardening behaviour. The existing SSH helper writes four settings together at `bash/common/admin/ssh_security.sh:18-24`.
PROPOSAL: Define the required control IDs, expected values or authoritative baseline mappings and applicable role overrides, including the PDS-owned baseline. Distinguish individual control semantics from any necessary atomic resource write, and test the expected independent values after application, rollback and restart where persistence is promised.

FINDING: F-06
KIND: factual
SEVERITY: should-fix
WHERE: Design, Policy and compatibility, Reports, evidence and drift, Remediation and transaction boundaries; AC-04, AC-07, AC-11; Test Plan
EVIDENCE: `security-compliance.md:116,144,156` permits selected-rule manifests and exceptions, gates against required applicable rules and states that successful remediation leaves the host with the chosen policy. The distinction between partial assessment, full native benchmark coverage, successful remediation of selected controls and successful overall policy assessment remains undefined.
PROPOSAL: Preserve the original benchmark inventory alongside selected, excluded, waived and unassessed controls. Define distinct native benchmark, tailored-policy and remediation transaction outcomes, and test a successful selected-control transaction that still leaves a failing required manual control or incomplete native coverage.

FINDING: F-07
KIND: factual
SEVERITY: should-fix
WHERE: Design, Policy and compatibility, User interface and automation, Reports, evidence and drift; AC-04, AC-05, AC-11; Test Plan
EVIDENCE: `security-compliance.md:118` states that consumer policy files can be passed to each command. The interface at lines 126-134 specifies only a profile identifier, report path or plan path for the relevant operations, while line 142 also promises a caller-provided stable host identifier. Line 138 requires machine-readable outcomes but does not distinguish an ordinary PowerShell object result from a process exit contract.
PROPOSAL: Complete the public interface for custom policy files, exceptions, stable comparison identifiers and structured output, including headless PowerShell process outcomes. Exercise these inputs and outcomes through the published commands instead of only through internal parser tests.

FINDING: F-08
KIND: factual
SEVERITY: should-fix
WHERE: Design, Required delivery support matrix; AC-01, AC-07, AC-09, AC-12; Test Plan
EVIDENCE: `security-compliance.md:88-100,190` requires proof for every matrix row, but several rows combine multiple OS releases, architectures and roles. A single representative run per row could satisfy the literal test instruction while leaving another advertised combination unverified.
PROPOSAL: Make the required proof granularity explicit for every advertised OS release, architecture and role combination. Record verified and unverified combinations separately, including the native environment and applicable control set for each.

### R-2

FINDING: F-01
KIND: factual
SEVERITY: blocking
WHERE: Design, User interface and automation, Remediation and transaction boundaries; AC-03, AC-08, AC-10; Test Plan
EVIDENCE: `security-compliance.md:144,160` serializes PDS operations but permits capturing and restoring shared mSCP audit files. An independently scheduled or MDM-managed mSCP invocation does not acquire the PDS lock. The official mSCP documentation confirms these files store audit results and managed exemptions. The revision can therefore overwrite another assessor's evidence despite correctly serializing PDS operations.
PROPOSAL: Require isolated PDS-owned audit destinations or refuse execution when exclusive ownership cannot be established. Test preservation of an independently managed audit destination and its exemptions.

FINDING: F-02
KIND: factual
SEVERITY: blocking
WHERE: Design, Minimum individually reversible remediation catalogue, Remediation and transaction boundaries; AC-07, AC-09; Test Plan
EVIDENCE: `security-compliance.md:114,116-117,162` requires preserving management connectivity but specifies a proven alternate administration path before activation only for SSH. Enabling an inactive firewall can interrupt existing remote administration without modifying any firewall rule. A journal requiring subsequent administrator access does not itself establish recoverability after that interruption.
PROPOSAL: Require an independently verified recovery path for every automated action that can interrupt administration, or leave that action manual. Test refusal when recovery access is unavailable and restoration when the connectivity check fails.

FINDING: F-03
KIND: factual
SEVERITY: should-fix
WHERE: Design, User interface and automation, Reports, evidence and drift, Remediation and transaction boundaries; AC-06, AC-10; Test Plan
EVIDENCE: `security-compliance.md:138-144,150,158` accepts caller-selected artifact destinations and plan files for potentially elevated execution. The tests at lines 193-195 check private permissions and interrupted writes but do not establish that privileged operations preserve unrelated files when destination ownership or identity is unsafe.
PROPOSAL: Define trusted input and output path boundaries and reject unsafe or unexpectedly replaced destinations. Test preservation of unrelated files when a destination fails these checks.

FINDING: F-04
KIND: factual
SEVERITY: should-fix
WHERE: Design, Policy and compatibility, Reports, evidence and drift; AC-03, AC-04; Test Plan
EVIDENCE: `security-compliance.md:120,126,150-152` establishes independent assessment outcomes and remediation capabilities but also says an applicable setting that cannot be changed safely receives a manual outcome. This could replace an observed benchmark failure with a manual remediation classification.
PROPOSAL: Reserve manual assessment outcomes for controls lacking independently verified assessment evidence. Preserve observed pass or fail outcomes when only remediation is manual or externally managed.

FINDING: F-05
KIND: factual
SEVERITY: should-fix
WHERE: Design, Installation, data and upgrades; AC-02; Test Plan; covers
EVIDENCE: `security-compliance.md:168,191` requires trusted version and artifact pins but does not require the dependency updater to discover those pins. The pinned `conventions/delivery.md` requires an updater-readable manifest and confirmation that the updater proposes new versions. The existing repository configuration is `renovate.json5`, outside the current covers list.
PROPOSAL: Include dependency update discovery and verification in the design and test plan, along with any updater configuration affected by the new manifest.

### R-3

NO FINDINGS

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
- [Linux kernel sysctl documentation](https://docs.kernel.org/admin-guide/sysctl/kernel.html#randomize-va-space) and [filesystem sysctl documentation](https://docs.kernel.org/admin-guide/sysctl/fs.html). Expected ASLR and protected hardlink/symlink settings in the PDS native catalogue.
- [Windows security policy baseline reference](https://learn.microsoft.com/azure/governance/policy/samples/guest-configuration-baseline-windows). Machine inactivity limit and security-policy mapping.
