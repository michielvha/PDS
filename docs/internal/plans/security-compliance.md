---
status: draft
status_description: "Tracking issue filed; platform and remediation decisions and independent review pending."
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

PDS provides one local workflow for selecting a security policy, collecting assessment evidence, previewing and applying changes, verifying their effect and detecting drift. Linux and Windows receive native interfaces with matching semantics. The macOS support boundary is an explicit product decision in Q1.

## Context

### Owner summary

An administrator should be able to run the same workflow on a development laptop, Linux server, Windows workstation or Windows server. PDS should identify the applicable baseline, explain the findings and exceptions, show what it can safely change, and produce evidence of the resulting state. The administrator retains control of which policy to apply and when to activate changes. An image builder can use the same local interface without a separate scanning service or a permanent agent.

### Background

Administrators who configure several machines need to repeat the choice of tools, operating system profiles, exclusions, reports, changes and post-change checks for every host and every subsequent configuration change. Missing a check can leave a security control unverified. Applying a generic server hardening profile can also interrupt a workstation, container network or remote administration session. The frequency is per build, policy change and reassessment. There is no measured incident rate for PDS. The simplest alternative is a guide listing commands for the tools on each platform and asking the administrator to retain and interpret the outputs. A PDS workflow adds automation only where it can take over repeatable policy selection, evidence retention, drift comparison and controlled remediation consistently. It makes the native benchmark output available for independent evaluation.

The current default branch at `3adcd3650284f38d3f1c2932f5e2e6d99d33d052` already includes `restricted_ssh_security_profile` (`bash/common/admin/ssh_security.sh:3-25`), `update_system_cron_entry` (`bash/debian/admin/automatic_updates.sh:5-17`) and `install_cert` (`bash/common/security/install_cert.sh:5-16`). The packaging guide documents SSH validation and explicit activation, nightly package updates and the Builders integration hook (`packaging/README.md:284-309`). The workstation bootstrap deliberately enables passwordless sudo (`bash/debian/deploy/bootstrap.sh:62-63`), so blindly applying a restrictive server policy could conflict with a selected developer setup. A search of the tracked Bash, PowerShell, packaging and documentation tree for `openscap`, `lynis`, `CIS benchmark`, `security audit`, `compliance` and `hardening` found no host compliance workflow. The current CLI lists installation and bootstrap commands (`packaging/bin/pds:24-32`). PowerShell discovers and exports public functions by file name (`pwsh/module/PDS.psm1:7-30`). macOS currently has Homebrew and workstation functions (`darwin/readme.md:5-35`).

The original inspiration is a Linux administration thread about Ultimate Hardening 2.8.0. Its release introduced a distinction between restrictive and shared-server policy, retained forwarding on routing hosts and added checks for temporary filesystems and audit loss. Its published README describes backup, preview, structured audit output and rollback. The author also limits its compliance claim to a subset of benchmark-aligned checks. A later release fixes a state-reporting issue and describes cases where an earlier permission change lacked an original-mode record. This reinforces the need to verify actual rollback and represent incomplete evidence accurately. The exact Reddit URL did not load during research. The release itself and the author's parallel discussion were accessible.

## Scope

- Local assessment, policy selection and tailoring, plan creation, explicit remediation, verification, rollback, repeat assessment and drift comparison are one feature. The criteria below all need proof before completion.
- Linux workstations and servers include Debian, Ubuntu, Fedora and Arch, with compatible RHEL-family targets evaluated against their own content. Windows includes supported Windows 11 workstation editions and Windows Server 2022 and 2025 standalone or member-server cases. The exact distribution and OS release matrix, tool versions, content identifiers and tested capabilities must be locked in the accepted specification after the qualification checks described below. macOS is Q1.
- Profiles include administrator-selected workstation, general server and container/virtualization/VPN roles. Benchmark profiles are independently selected by OS, edition, version and supported content. A workload profile describes PDS policy and tailoring, while an external benchmark describes the specific third-party assessment standard and revision.
- The control catalogue covers identity and privilege policy, network exposure and remote administration, patch configuration, logging and audit, effective system policy, filesystem permissions, boot/configuration protections and native platform security controls where applicable. Audit coverage comes from supported external policies. PDS supplies tested remediation for a declared control set, and reports manual or managed controls with the evidence needed to resolve them.
- Support checkout-based shell functions, the existing packaged Linux CLI and the PowerShell module. Expose a stable headless interface for caller-managed CI or image builds. Include one documented example for each supported entry point.
- PDS owns reusable policy and execution semantics. Consumers own host-specific configuration, exception approvals and machine selection. No Proxmox dependency, centralized SaaS, remote deployment agent, secret collection, enterprise domain policy authoring, cloud account configuration or vulnerability exploitation is in scope. Imported benchmark content remains subject to its licensing and distribution restrictions, and audit results are scoped to each assessed policy.

## Design

### Value over the standalone tools

| Problem for an administrator | PDS behavior | Observable benefit |
| --- | --- | --- |
| Tool and benchmark choices differ by OS | Discover host capabilities, select a compatible policy and show the exact engine and content revision | An incompatible profile cannot silently run or pass |
| Tools report findings differently | Preserve original evidence and normalize each result, status and provenance into one report schema | A shared CI or image process can consume both Linux and Windows reports |
| Hosts need different settings | Apply an explicit role overlay and reasoned exceptions without altering the meaning of the underlying assessment | A container node can retain needed routing while the report still shows the benchmark deviation |
| Safe changes require review and recovery | Produce an exact local plan, apply only reviewed supported changes, record before/after state and provide rollback | An administrator can repeat work and recover without reconstructing shell or PowerShell history |
| Configuration drifts after a successful run | Compare a later assessment against the same baseline and show new, resolved, unchanged and unknown findings | The operator can distinguish host drift from a changed rule set |

### Candidate engines and selection

Select tools based on their verified platform coverage, policy and license provenance, machine-readable outputs, unattended behavior, privilege needs, ability to target a known control, and authentic evidence from disposable hosts. Record the chosen engine and version by capability in an in-repo support manifest. The same interface may have more than one assessment engine, but one engine owns each remediation action and the result identifies it. Do not mix scores from different benchmarks or claim equivalent controls solely because their titles match.

| Candidate | Intended place in PDS | Qualification requirement |
| --- | --- | --- |
| OpenSCAP and ComplianceAsCode | Primary structured Linux benchmark assessment where compatible content exists; inspect generated remediation only for supported controls | Verify distribution and release-specific data stream, profile metadata, tailoring, raw XCCDF/ARF and exit semantics on real hosts |
| Lynis | Independent Linux/Unix posture audit and coverage for hosts without qualified SCAP content | Verify stable finding IDs and report parser, unprivileged vs elevated coverage and drift handling |
| Ultimate Hardening | Candidate for selected cross-distro controls and a reference for preview, backup and workload awareness | Pin a reviewed release, test real apply/revert including originally absent state, verify no unexpected writes and disqualify rollback claims that the test cannot establish |
| Ansible Lockdown and DevSec Hardening | Compare policy and existing automation where it supports a target distro; consider only if it improves remediation coverage without an obligatory controller | Validate per-version role applicability, dependency cost and preview/rollback behavior; record reuse or reason for exclusion |
| Microsoft Security Compliance Toolkit (Policy Analyzer, GPO2PolicyRules, LGPO) | Microsoft-published Windows baseline source and local Group Policy management | Verify matching OS release, data acquisition and licensing, automated effective-state assessment, local policy backup and restoration |
| HardeningKitty (scipag stable release) | Windows structured audit and candidate remediation for supported controls | Verify release signature, list licensing/version, machine and user scope, locale behavior, accurate reporting of missing values and partial backup limits |
| Native PowerShell and Microsoft DSC | Read effective system state and apply selected native controls where a supported external engine cannot provide reliable semantics | Verify actual setting, ownership, change preview, idempotency and restoration on the target Windows edition |
| macOS Security Compliance Project and Lynis | Candidate macOS version-specific policies and Unix posture checks if Q1 includes Apple hosts | Verify generated check output, supported controls, MDM boundaries, backup and rollback, and real macOS access before claiming coverage |

ComplianceAsCode publishes release-specific Debian, Ubuntu and Fedora content. Several Fedora profiles are explicitly listed as drafts; availability or naming alone cannot establish official coverage. Microsoft documents that the Security Compliance Toolkit includes workstation and server baselines, Policy Analyzer for comparisons and LGPO for exporting and applying local policy. HardeningKitty documents a limited backup and restoration contract. These support the independent assessment and conservative remediation selection described here. The exact versions and executable interfaces need test evidence before becoming supported. The alternative to a candidate that fails qualification is another supported tool or a more precise stated capability boundary accepted by the owner.

### Policy and compatibility

The policy manifest holds a schema version, stable policy ID, revision, target OS family and release or edition, role, applicable baseline provider and content version/digest, selected rule IDs, typed parameter overrides, and exceptions. An exception names the source rule, reason, reviewer/owner identifier, review or expiration date and target profile. Exceptions are separate from audit findings. An expired or invalid exception cannot satisfy a policy gate. No free-form shell or PowerShell is accepted in a policy file.

Bundled profiles are explicit and versioned. User policies stay in files controlled by the consumer and are passed to each command. A profile's controls are bound to a provider, its native identifiers, capability (assess, manual remediation, automated remediation or externally managed) and risk requirements. The manifest declares OS applicability and per-control verification. If the role and detected host disagree, the command refuses to apply until the caller resolves the conflict. Unknown OS, wrong edition, unavailable engine or absent content produces a diagnostic and an incomplete or unsupported result, never a successful benchmark assessment. Fedora draft content and generic Arch audit are identified accurately. Windows domain-joined and MDM-managed policies require managed-state detection when it is available. The feature treats uncertain ownership as a manual review outcome.

Role-sensitive behavior protects developer compilers, Docker/Kubernetes/virtualization forwarding and firewall ownership, VPN routing, and intentional shared-user arrangements. Workload exceptions do not turn an external benchmark failure into a pass. NIST SP 800-63B-4 addresses password lifecycle for authentication verifiers; a profile that uses that guidance must identify its precise applicability and source rather than advertise NIST-wide compliance.

### User interface and automation

Follow existing naming conventions and add a `security` command group to the Linux `pds` CLI and public functions in the PowerShell module. Bash functions under `bash/common/security/` expose the same workflow for PDS consumers using a checkout or installed library. Proposed command contracts are below. Names and options are included in the normative user interface for review.

| Operation | Linux CLI | PowerShell |
| --- | --- | --- |
| Discover supported policy and engine capabilities | `pds security profiles` | `Get-PdsSecurityProfile` |
| Explicitly install or locate pinned supported dependencies | `pds security setup --profile <id>` | `Install-PdsSecurityTools -Profile <id>` |
| Collect current evidence | `pds security audit --profile <id> --output <directory>` | `Invoke-PdsSecurityAudit -Profile <id> -OutputDirectory <directory>` |
| Plan remediation from a fresh report and policy | `pds security plan --report <path> --output <path>` | `New-PdsSecurityPlan -Report <path> -OutputPath <path>` |
| Apply exact reviewed plan | `pds security apply --plan <path> --approve <digest>` | `Invoke-PdsSecurityPlan -Plan <path> -ApprovedDigest <digest>` |
| Restore transaction changes | `pds security rollback --transaction <id>` | `Undo-PdsSecurityPlan -Transaction <id>` |
| Compare saved assessments | `pds security diff --before <report> --after <report>` | `Compare-PdsSecurityReport -Before <path> -After <path>` |

All operations support headless execution and machine-readable output. Human diagnostics use the error stream so they cannot corrupt JSON. PowerShell outputs structured objects and has parameter validation and help. State-changing Windows commands support `ShouldProcess`/`WhatIf` when feasible, with the exact approval and transaction requirements still enforced. Running the library import, default bootstrap or profile list does not install or activate hardening. The `setup` operation is an explicit installation action with its own progress/error reporting. Auditing can use pre-provisioned offline content and performs no implicit installs or updates.

Automation consumes a documented versioned report schema and exit meanings. A completed audit returns nonzero for required failed or incomplete unwaived controls, and a distinct code for invalid requests, unsupported policy, tool failure or interrupted operations. Report publication to an external system is a consumer action. The provided image build example installs a chosen backend, runs the local audit, creates an artifact, and gates using the policy outcome and coverage. Builders can call the sourceable functions already provided by PDS; PDS does not introduce dependency on Builders.

### Reports, evidence and drift

An assessment keeps a schema version, run ID and timestamps, PDS revision, OS identity and role, privilege and tool versions, policy revision/content digest, native profile IDs, per-provider scope and coverage, stable qualified rule IDs, observed result, expected setting when suitable for export, native evidence reference and remediation capability. It preserves native reports and a digest manifest in the chosen output directory. Reports never include passwords, private keys or raw credential material. Restricted diagnostic output is kept locally with appropriately restrictive ownership and permissions; portable exports contain redacted evidence and the redaction is identified. Machine names are optional in exported reports, with a caller-provided stable host identifier for comparisons. Backups and report records are distinct stores.

Each selected rule has an outcome such as `pass`, `fail`, `not_applicable`, `not_checked`, `error` or `manual`. A justified waiver is recorded alongside the actual result. Reports account for every selected rule; unexpected missing or duplicate results, parser failures and ambiguous values are incomplete. A raw tool hardening index remains supplemental alongside exact assessment counts. The gate requires every required applicable rule to pass or have a valid exception, with incomplete or manual required findings requiring explicit resolution. No arithmetic across independent standards is a compliance percentage.

Drift compares stable provider and rule identifiers for the same host, policy revision, native content digest, privilege coverage and assessment scope. It reports new failures, resolved findings, new unknowns, changed exceptions and unchanged results. A different content revision or coverage is flagged as a comparison boundary with a separate rule-set change summary, never mislabeled as detected host drift. The user can save an assessment on a recurring schedule through their existing OS scheduler or automation. PDS provides a callable command; it does not install a recurring job during setup.

### Remediation and transaction boundaries

Assessment and plan generation only collect information and write caller-selected artifacts. A plan binds the host and policy revision, engine versions and content digests to the observed preconditions for each selected action, the desired value, specific affected resources, change owner, predicted side effects, required privileges, recovery method and independent verification. A cryptographic digest identifies the plan content. The digest is an approval binding, not a signature or authorization mechanism. The command displays the plan and verifies the digest, trusted plan origin/file ownership and current host/configuration preconditions again before the first write. A changed target, policy, content, setting or tool requires a new plan. PDS accepts only its own typed action descriptions, validates them, and never executes arbitrary imported remediation text as privileged code.

Make backups before mutation for all included reversible actions, including absent values, prior permissions and ownership, and Windows local policy state where supported. The transaction store resides under a private administrative state location appropriate to the OS, with unique transaction IDs, atomic state transitions, a host binding and a journal of per-action before/after values and verification results. Its state is `prepared`, `applying`, `verified`, `failed`, `rolled_back` or `recovery_required`. Only one mutation transaction or rollback runs on a host at once. A second attempt returns a busy result. A failed/interrupted transaction retains evidence, stops subsequent changes and restores already-applied actions when restoration is proven safe. A later retry first reconciles incomplete journal entries and actual state, with ambiguous state requiring administrator resolution. A failed rollback remains visible with affected-resource and manual recovery operations. A rollback restores only the transaction's owned changes after comparing current state to the recorded applied state. External modifications are conflicts; no overwrite by default. A second rollback is idempotent and a repeat of an already compliant plan produces no redundant writes.

Use the existing SSH and update helpers when their contracts fit. Add or refactor only what is needed for reviewable behavior and end-to-end verification. Preserve their existing callers and intentional side effects. For SSH, validate effective configuration and preserve an independently proven remote administration path before activation. Windows Local Group Policy is lower precedence than AD Group Policy. For managed devices, audit effective settings and identify where local remediation would be overridden, or where policy ownership cannot be determined. Do not change domain/MDM-managed policy. PDS must also preserve firewall ownership, container routing, VPN connectivity, domain access and management services. On workstations, verify the expected developer tools and user session continue to operate after applicable changes.

Actions involving boot configuration, encryption/key material, domain policy, system-wide package replacement or full service/network reconfiguration may have external dependencies or irreversible effects. Show them as manual or separately managed if they cannot meet the recovery and post-check requirements. Never claim transactional recovery for an upstream tool that only backs up some settings. The acceptance criteria require tested remediation across the supported host matrix, with manual status explicitly visible for rules beyond the tested mutation set. A host should be left with the chosen policy after successful remediation, verified by real checks rather than a helper exit code.

### Installation, data and upgrades

PDS remains a standalone function library, with platform-native components under `bash/`, `pwsh/` and `darwin/` as applicable. Shared report and policy schemas are packaged as data with the CLI and module and versioned with the source. Loading definitions has no side effects. Each adapter declares tested supported versions and content identifiers, provenance and integrity verification. Use OS packages or versioned upstream artifacts with authenticity checks and documented license requirements. Acquiring dependencies is explicit. No arbitrary latest downloads or implicit tool updates during scanning or remediation. Support caller-supplied verified offline artifacts.

Keep reports and backups across app updates. A later PDS version can read compatible schemas or request a documented migration that preserves original data. Unknown schema versions are refused without data loss. Changing policy/tool content creates a distinct assessment revision. An in-progress transaction from an earlier compatible version can be reconciled or recovered without a fresh install. An unsupported transaction version requires the documented original-version recovery path. Existing PDS installations continue to run their old public helpers and bootstrap behavior. Uninstalling PDS does not remove machine security configuration or recovery records.

## Acceptance Criteria

- [ ] AC-01: Each supported OS and role can discover the matching available policy, engine, privilege requirements and coverage. Incompatible, unavailable and unsupported combinations fail explicitly without machine configuration changes.
- [ ] AC-02: Operators can install or select verified assessment tools and matching versioned content, including an offline provisioned toolset. Importing PDS and ordinary bootstrap retain their existing behavior and perform no compliance-related side effects.
- [ ] AC-03: Linux and Windows operators can run policy-based audits through their normal PDS entry points with unprivileged and elevated behavior correctly distinguished, preserving native evidence and accurately reporting each assessed, failed, unassessed and manual control.
- [ ] AC-04: Administrators can use versioned policies and reasoned exceptions that tailor a workload without misrepresenting native benchmark results. Invalid, stale or expired policy inputs cannot cause a successful policy gate.
- [ ] AC-05: Repeated assessments produce schema-valid, independently traceable evidence and a drift comparison that distinguishes actual host changes, coverage changes and rule-set revisions. Machine-readable policy outcomes are consistent across supported platforms.
- [ ] AC-06: An operator can review an exact remediation plan with affected resources, side effects, privileges, recovery and verification details. Generating it changes no host configuration and selecting an invalid, changed or stale plan cannot apply changes.
- [ ] AC-07: On each supported OS and role, explicit approved application brings the selected automated controls to their desired effective state, preserves existing caller/workload functionality, and produces a subsequent assessment proving the result. Reapplying converged controls has no redundant effects.
- [ ] AC-08: Supported remediation changes can be rolled back to their actual pre-change state, including absent settings, with verification. An overlapping request, interrupted or partially failed action, failed restoration or external modification leaves recoverable records and never silently overwrites unrelated state.
- [ ] AC-09: Workstations, servers, container/Kubernetes and virtualized/VPN hosts retain their required functional access and connectivity during and after remediation; local Windows management does not overwrite domain or MDM-controlled policy.
- [ ] AC-10: Reports, plans and administrative backups survive repeated executions and supported software upgrades without credential leakage, unsafe writes, stale-data reuse or silent evidence loss.
- [ ] AC-11: A scripted local image/CI consumer can install the dependencies, run a chosen assessment, use coverage-aware outcomes to accept or reject an image, retain evidence and rerun after remediation. The public user guides describe the tested support matrix and manual control boundaries.
- [ ] AC-12: The selected support matrix is demonstrated end to end through real disposable operating-system runs and independent review, including audit, plan, apply, verification, drift, rollback, concurrency, upgrade and failure paths. Existing PDS package, shell and PowerShell checks continue to pass.

## Test Plan

| Criterion | Proof |
| --- | --- |
| AC-01, AC-02 | Backend qualification and `tests/security/test_support.py`/PowerShell Pester equivalents test explicit unsupported distro/release, selected role conflict, missing dependencies, mismatched content, offline install with declared verified artifacts, and import/install/bootstrap before-and-after host configuration snapshots. Verify the actual tool version and compatible native profile IDs on each VM. |
| AC-03, AC-04 | `tests/security/test_reports.py` and `pwsh/tests/SecurityCompliance.Tests.ps1` exercise fixture outputs for native engines, empty/partial/malformed output, restricted permissions, all status kinds, invalid or expired exceptions and native failure retained under a waiver. Run each qualified native engine independently on the same VM before comparing its actual assessment with the PDS report. |
| AC-05, AC-10 | Validate JSON against the published schema and raw artifact digests. Repeat on the same VM, change a known test setting through the OS, rescan, and check one expected drift entry. Replace the test policy/content revision and elevate a restricted scan to verify distinct comparison outcomes. Check export redaction, private file permissions, atomic interrupted writes, and read/restore compatibility across two supported PDS package states. |
| AC-06, AC-07 | `tests/security/test_linux_remediation.py` and Windows integration checks capture actual system state, generate a plan, compare state before/after plan, alter an applicable precondition and verify apply refuses. Regenerate and approve, inspect each effective selected setting with the native tool or OS, rerun the audit and verify the resulting findings. Run apply again and verify it makes no further writes. |
| AC-08, AC-10 | Real VM transactions include originally absent and existing settings. Inject a failed or interrupted action after a prior successful change, start a concurrent transaction, and resume with the recorded journal. Verify exact restored configuration/policy evidence, rollback idempotence, a deliberately failed rollback remains recoverable and a concurrent external edit is preserved. Tests use disposable state and retain failure artifacts. |
| AC-09 | Use disposable Linux developer and server hosts, a container/Kubernetes node and a VPN/virtualization network fixture. Maintain an independent management connection, verify a fresh login, container service/cluster connectivity and representative developer tasks before/after application and after rollback. Use a disposable Windows workstation and servers, including a member-server lab with a conflicting managed policy, and verify effective policy, a new remote administration connection, local interactive use and unchanged external policy. Test unsupported ownership/role detection and an externally managed setting. |
| AC-11 | Install PDS through its documented Debian package path and run the complete example with a fixture deliberately failing one required control, one with missing coverage and one satisfying policy. Verify the consumer rejects the failing/incomplete evidence, retains native and normalized artifacts and accepts the corrected image. Repeat checkout-based Linux and module-based Windows automation using the same evidence contract. |
| AC-12 | Record exact PDS commit, engine version, OS build, role, content, command, observed exit codes, effective setting evidence and transaction outcome for each supported matrix row. Run ShellCheck, package installation tests, existing Linux tests, module import, PSScriptAnalyzer, Pester and the real native VM checks identified by `scripts/vm-set.ps1`. Run the full applicable CI checks; report any unresolved proof as unverified. |

## Tasks

None yet; written once the document is planned.

## Open Questions

### Q1: Which operating systems should be included in this feature's full completion criteria?

**Recommendation:** A. Linux and Windows as full supported platforms, with Linux families/OS releases and Windows editions qualified before acceptance. Assess the macOS candidates in the spec and make the support boundary explicit. This gives both requested platforms tested audit and remediation coverage with their native tools.

| Option | You get | It costs |
| --- | --- | --- |
| **A. Linux and Windows** | Full local audit-to-rollback workflow on the qualified host matrix, including Windows client and server | Requires real Linux and Windows VMs and a domain-managed Windows test case |
| **B. Linux, Windows and macOS** | The same full workflow plus version-specific macOS audit/remediation for a supported Apple host | Requires a disposable or resettable macOS environment and qualification of mSCP, including native managed-policy constraints |

**Why this is yours:** PDS already contains macOS scripts and adding Apple host security coverage increases feature scope and the end-to-end verification environment. The requested Linux and Windows outcomes are fully included in either option.

### Q2: Which remediation strategy should PDS make its supported contract?

**Recommendation:** A. Qualify benchmark tools for complete assessment and use a defined per-control set of reversible native change actions, with explicit manual findings for the remainder. The operator can use the entire workflow and understand exactly which settings PDS can recover.

| Option | You get | It costs |
| --- | --- | --- |
| **A. Qualified per-control remediation** | Independent benchmark evidence plus explicit, tested, reversible automation for selected controls on every supported platform | Each action needs its own real apply, verification and rollback proof |
| **B. Delegate policy application to qualified upstream modules** | The same common audit and evidence workflow with a wider potential automated change catalogue where upstream tool modules pass equivalent proof | Requires proving their backup, plan/apply and rollback contract for each enabled module; domains that fail remain manual |

**Why this is yours:** The two approaches differ in where PDS invests maintenance effort and which changes can be guaranteed recoverable. Both must deliver the same user-facing workflow and have end-to-end proof.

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
- [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b/authenticators/). Authentication and password lifecycle guidance.
