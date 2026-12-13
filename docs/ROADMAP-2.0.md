# Miautrix ITFlow MCP — Product Roadmap

**Revision:** 1.0 | **Date:** 2026-12-13 | **Status:** Owner-approved direction; implementation requirements to be validated per release

## 1. Product vision

Provide a secure, independently deployable MCP integration enabling AI agents to manage ITFlow projects, service desk work, knowledge and authorized resources. The product must be useful to any self-hosted ITFlow customer, not only Miautrix. Every release must be independently usable and installable; 2.0 is the public distribution milestone, not the first usable release.

This roadmap supersedes the earlier roadmap where inconsistent. Preserve existing architectural decisions and working functionality unless a documented, owner-approved change explicitly replaces them. Start from the verified source baseline 1.6.0; production was reported as 1.5.0 on 2026-12-13. Verify actual versions before deployment.

## 2. Non-negotiable architecture

- ITFlow remains the system of record for clients, projects, phases, tickets, tasks, time, documentation, credentials and billing.
- The MCP is a separate application. Do not modify ITFlow source, directly access or modify its database, install internal extensions, or use undocumented internal endpoints. Authorized record creation and updates through its official API are in scope.
- If the official API lacks a capability, document the gap, propose an upstream enhancement and defer that operation. Do not claim complete support when unavailable.
- Keep MCP-local persistence for identities, tokens, permissions, configuration, audit, idempotency and coordination; do not replicate ITFlow business records unnecessarily. Preserve the 1.5 database architecture and migrations.
- Preserve the write pipeline, atomic pre-POST reservation and audit, no automatic POST retry, and explicit uncertain outcomes. Reconciliation must not silently replay writes. Validate concurrency and recovery, including cross-agent duplicate intent.
- Enforce deployment-level authorization ceilings; panel configuration cannot expand them. Document any exceptions and obtain explicit approval before changing policy.
- Maintain separation of panel session authentication and MCP Bearer authentication. Individual agent identities and keys are mandatory; shared upstream ITFlow keys must not be represented as native per-agent attribution.
- Default to least privilege, scoped access, secret redaction and secure transport. No secrets in model context, audit exports or diagnostic packages.
- No mandatory Miautrix domain, IP, Cloudflare, fixed port, client name or AI vendor. Support private networks and properly secured reverse proxies; external exposure is optional.
- Keep compatibility with existing deployments and clients. Explicitly document breaking changes and migration steps.

## 3. GUI policy — applies to every release

The GUI is the MCP administration interface, not another ITFlow interface. Keep the current layout and visual identity until 2.0. Use simple, semantic, standard HTML controls (tables, forms, buttons, selects, dialogs), existing CSS and minimal JavaScript. No new UI framework or bespoke design system unless separately approved. Prioritize usable lists: search, sorting, filters, pagination, empty states, clear errors, loading feedback, accessible labels, keyboard operation and practical mobile responsiveness. Confirm sensitive actions. Provide an administrative UI for new administrative capabilities in the same release where appropriate; deliberately privileged operations remain SSH-only. Do not render confidential ITFlow content in the panel.

Maintain a GUI backlog: security defects are urgent; functional defects go into the next patch; usability and visual fixes go into the next appropriate minor release; new capabilities follow the roadmap. Test real browsers, not only a mocked DOM. Missing browser/Node dependencies must be reported, not silently skipped. Final visual design and branding are reserved for 2.0.

## 4. Release roadmap

### 1.6.x — Stable Foundation

**Deliverables:** resolve ERR-062 and validate ERR-060/061 fixes; complete formal A01–A18 evidence; reconcile stale defect statuses individually; map panel G criteria to tests; run real-browser tests; improve existing lists, forms, validation and error messages. Validate write concurrency, atomic audit/reservation, uncertain outcomes, environment ceilings, authentication separation and migration from 1.5.0. Test snapshot recovery with reconciliation before writes resume. Protect exposed administration with a second access barrier (Cloudflare Access is one deployment option); document proxy IP and rate-limit behavior. Keep credential tools inert until their authorization design is approved.

**Exit:** clean install and upgrade tested; existing workflows work; no unresolved critical integrity/security defects; acceptance evidence recorded; recovery procedure exercised. A patch may ship individual fixes without adding new product scope, with applicable gates completed.

### 1.7 — Identity & Administration

**Deliverables:** audit existing identity and token functions first; complete individual agent registration, token creation/revocation/rotation and configurable expiry, enable/disable, role and tool permissions, client/project scope, per-agent audit and last activity, connection tests and session correlation where supported. Define stable agent ID independent of Claude/Codex/model. Support multiple administrators and secure recovery using privileged installer/SSH; do not enable panel administrator creation or root/service restart privileges. Improve GUI for lists, scopes, keys and audit. Evaluate upstream per-agent service accounts or ITFlow user mapping only if officially supported; otherwise maintain truthful local attribution and authorized references where appropriate.

**Exit:** administrator can enroll ten distinct agents, assign differing scopes, revoke an individual key, rotate without affecting others, and attribute each operation to the authenticated identity. Cross-scope and revoked-token requests fail. Recovery access tested. No shared agent tokens required.

### 1.8 — Project Management & WBS

**Deliverables:** native project lifecycle; phase list/details/create/update/reorder where official API supports it; ticket association and reassignment; tasks, assignments, time entries, progress, approvals, documentation, templates and closure. Provide consolidated project context and WBS read tool, with validated project/phase/ticket membership. WBS model: Project → Phase (level 1) → Ticket/Work Package (level 2) → Ticket Task/Activity (level 3). Do not add a parallel phase database or project editor. GUI shows administrative permissions and API capability diagnostics, not ITFlow business content.

**Exit:** agents can plan, structure, execute and report on a representative project using supported operations, with documented manual steps for API gaps. Existing projects remain compatible; phase/ticket permissions and invalid relationships tested.

### 1.9 — Service Desk & Knowledge

**Deliverables:** complete supported ticket lifecycle, internal notes, controlled public replies, assignments, contacts, client information, assets, software, knowledge documents, classification, SLA visibility and time tracking. Explicitly authorize public responses; configurable per-ticket/client rate limits, approval policies and agent disclosure signature. Decide whether agents may respond to tickets they did not open before enabling that behavior. GUI manages policies and permissions. Preserve privacy and distinguish untrusted client content from agent instructions.

**Exit:** a scoped agent can investigate a ticket, access authorized knowledge, record work and prepare or send an approved response. Cross-client access, accidental disclosure, unauthorized public replies and reply-loop scenarios tested.

### 1.10 — Secure Credentials

**Deliverables:** resolve S-22 before enabling credential tools: explicit per-identity permission and credential allowlist, restricted metadata, default-deny access outside scope, access requests/approval, revocation and usage audit. Evaluate a controlled execution/credential broker that uses secrets without returning them to the model. Temporary access where feasible; scope target and operation, redact output, prevent arbitrary secret extraction. GUI for authorization and requests, never displaying secrets. Do not enable decryption or live access until owner approves the first credential set and policy for requests outside it.

**Exit:** agent can use a specifically authorized credential via a verified controlled operation without receiving its value; unauthorized access fails; no secrets in outputs/logs; revocation and cross-client/project isolation tested. If secure execution is not feasible, keep secret-use functionality disabled and document the limitation.

### 1.11 — Agent Collaboration

**Deliverables:** consolidate project context and assigned work; claim/release/handover work packages, report blockers, submit deliverables, request approvals and produce project summaries. Use expiring claims with ownership checks and recovery after agent failure; prevent conflicting active claims. Provide operation reconciliation and cross-agent functional duplicate controls without conflating them with technical idempotency. GUI monitors agent sessions, reservations and pending operations without exposing client content. Do not introduce a separate workflow engine unless approved.

**Exit:** concurrent agents can coordinate representative project work, resume between sessions, recover expired claims and avoid duplicate active assignments. Network interruptions and uncertain operations tested; no automatic duplicate writes.

### 1.12 — Enterprise Operations

**Deliverables:** configuration wizard, health and compatibility checks, backup/restore, migration and controlled upgrade procedures, structured logging, metrics, audit export, retention, secret-free diagnostic bundles, network configuration and operational monitoring. Provide Docker/Compose as primary portable deployment plus native Debian/Ubuntu and documented Proxmox LXC. Validate private connectivity and reverse-proxy deployment; Cloudflare optional. GUI for supported operational settings and diagnostics; root operations stay outside the panel. Recovery must account for remote ITFlow writes made after local snapshots.

**Exit:** an independent administrator can install, configure, upgrade, diagnose and recover without Miautrix-specific knowledge. Validate supported deployment methods, backup restoration and safe write reactivation.

### 2.0 — Community Release & Final UI Design

**Deliverables:** public release repository, verified distribution license and dependency notices, installer, Docker Compose, administration/developer guides, tool catalog, security policy, contribution guide, CI/CD, release notes, compatibility matrix and examples for Claude Code, Codex and other supported MCP clients. Complete final UI design, consistent branding, accessibility, responsive layout and internationalization. Validate independent ITFlow installations and supported MCP clients. Publication requires owner approval.

**Exit:** independent installation and end-to-end acceptance evidence; no unresolved critical release blockers; reproducible package; support and vulnerability reporting process; final GUI approved. Do not promise compatibility beyond tested versions and documented API capabilities.

## 5. Release gates (all versions)

| ID | Required evidence |
|---|---|
| RG01 | Functional requirements and scope documented |
| RG02 | Acceptance criteria approved before implementation |
| RG03 | Automated tests executed; failures and skips disclosed |
| RG04 | Regression tests against previous capabilities |
| RG05 | Security, authorization and data-integrity tests |
| RG06 | Clean installation validated |
| RG07 | Upgrade from preceding supported version validated |
| RG08 | Recovery procedure exercised; schema compatibility documented |
| RG09 | Documentation and tool schemas updated |
| RG10 | Defect register reconciled and current |
| RG11 | Known limitations and risks documented |
| RG12 | Complete distribution package, installer, release notes and recovery instructions |
| RG13 | Owner acceptance and separate production deployment approval |
| RG14 | Evidence archived in ITFlow or linked from it |
| RG15 | Official ITFlow API compatibility verified |
| RG16 | Applicable GUI acceptance in real browser; usability backlog updated |

Do not mark skipped or unmeasured criteria as passed. Do not promise downgrade rollback where unsupported; document and test the actual recovery path, including audit reconciliation, token rotation and safe write enablement. Critical security/integrity defects block release. Other exceptions require explicit documented owner acceptance. Do not advance to the next minor release until the preceding release is accepted; urgent security patches may be handled separately.

## 6. Project organization and execution instructions

Use the existing ITFlow project if available; do not create a duplicate. Proposed phases: 1.0 Stable Foundation; 2.0 Identity & Administration; 3.0 Project Management & WBS; 4.0 Service Desk & Knowledge; 5.0 Secure Credentials; 6.0 Agent Collaboration; 7.0 Enterprise Operations; 8.0 Community Release. Each requirement becomes a ticket/work package and implementation, review and acceptance become tasks. Use supported API operations only; have an authorized human create phases if the API cannot.

For each release the architect must first inventory existing functionality against this roadmap (Implemented / Partial / Missing / API-blocked / Not verified), identify affected modules and dependencies, prepare acceptance criteria, and propose the smallest safe implementation. Reuse existing code and tests. Assign work to individual identities; review independently; record test results and limitations; package the release; request owner acceptance and deployment approval. Do not automatically implement later versions or deploy to production. The first assignment is the 1.6.x gap analysis and stabilization plan, followed by incremental execution upon approval.

## 7. Open decisions and evidence limitations

This document establishes product direction, not proof of implementation or API availability. Verify 1.6.0 source and actual deployed version; the reported 1,180 passing and 17 skipped tests are not independent acceptance evidence. Preserve existing decisions where compatible. Open owner decisions include initial credential allowlist, out-of-list approval policy, upstream service accounts, public-reply limits and permissions, administrator recovery arrangements, and certificate rotation. Prefer short-lived origin certificates where operationally supported. Do not infer approvals for these from this roadmap.
