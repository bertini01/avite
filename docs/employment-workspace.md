# Employment workspace

Avite's employment tools discover, evaluate and organize opportunities, then
prepare a local application handoff for the user to review and complete. They
do not create or edit CVs or cover letters, fill employer forms, upload
documents, or submit applications. Manual handoff and outcome tracking are
available; opening the destination never marks an application submitted.

## Local workspace

Avite creates this structure under the configured data directory:

```text
employment\
  README.txt
  profile\
    documents\
  opportunities\
  saved\
  applications\
```

Import documents with `employment docs add <type> "<path>"`. Types are `cv`,
`academic_certificate`, `professional_certificate`, `project`, and `other`.
Documents may be CVs, certificates, portfolio/project material, or other
job-specific supporting files. Each import is copied to a unique local name.
Importing a newer file with the same name marks the previous copy superseded;
Avite does not silently overwrite or delete it.

The inventory records the original file name and modification time, type,
SHA-256 fingerprint, active/superseded state, and last matching time. The
current local text extractors support TXT, Markdown and DOCX. Other file types
are inventoried but not text-extracted; scanned images are not OCR'd. Imported
files and the SQLite database are not encrypted.

## First use and documents

Run `employment setup` or `employment discover`. Before matching, choose one:

1. `employment docs use` to match with current imported documents.
2. `employment docs add <type> "<path>"`, then `employment docs use`, to add an
   updated document. Previous imported versions remain available.
3. `employment docs none` to match against the candidate profile only.

Avite asks again if the active document inventory changes. A changed document
makes prior evaluations potentially stale. Text extracted from documents is
only an unverified hint; it never becomes a confirmed qualification by itself.
Possible CV, certificate or portfolio requirements are heuristic hints only;
confirm the exact requirements on the original listing.
Review the candidate profile with `employment profile show` and add or correct
facts explicitly.

Candidate profile fields:

```text
verified_qualification
demonstrated_skill
self_reported_skill
project_experience
employment_experience
education
availability
work_preference
```

Example:

```text
employment profile add demonstrated_skill | Python
employment profile add education | Studying Software Engineering
employment profile add availability | Part-time; evenings and weekends
employment profile show
employment profile remove <entry id>
```

To explicitly import an existing confirmed personal memory, use
`employment profile memories` and then `employment profile use-memory <memory id>`.
Only confirmed, unexpired, user-sourced personal memories are eligible. No memory
or document is imported automatically. Imported memories retain provenance as
general confirmed facts; Avite does not infer that a memory is a skill or
qualification. Add a field-specific profile entry when you confirm that
classification.

## Discover and organize

```text
employment filters show
employment filters set home_country Rwanda
employment filters set paid_only on
employment filters set include_internships off
employment filters set avoid_fixed_full_time on
employment filters set university_schedule on
employment discover
employment show <opportunity id>
employment history <opportunity id>
employment save <opportunity id>
employment interesting <opportunity id>
employment dismiss <opportunity id>
employment note <opportunity id> | Follow up next week
employment deadline <opportunity id> 2026-12-15
employment application <opportunity id> preparing
employment saved
```

For a saved opportunity, prepare and review a manual application handoff:

```text
employment handoff prepare <opportunity id>
employment handoff documents <opportunity id> <document id,document id>
employment handoff documents <opportunity id> none
employment handoff check <opportunity id> <step 1-7> done
employment handoff open <opportunity id>
employment handoff outcome <opportunity id> submitted
employment handoff history <opportunity id>
```

The handoff shows the exact saved destination, heuristic application
requirements, user-confirmed profile facts with provenance, available local
document names and fingerprints, selected attachments, and a persistent
checklist. No answers are sent or automatically filled. The employer's form is
not inspected by Avite; declarations, sensitive questions, required fields and
the final payload must be reviewed and completed by the user. Marking an outcome
is a manual user report, not verified submission evidence. Submitted outcomes
require the user to mark the first six checklist steps complete. Handoff
revisions are preserved in an append-only local history table.

Changed candidate facts, documents or listing details mark a handoff stale.
Refresh it before use; refreshed checklists restart, while prior revisions are
retained. A handoff does not transmit documents or profile information.

Application status is recorded manually. `employment discover` refreshes the
source feeds when permitted by their rate limits. Listings returned by a feed
are marked seen, not verified open; a saved listing absent from a limited feed
is **not** declared closed. Use `employment verify <id>` for a supported source
status check; unsupported or inconclusive checks remain unknown.

Eligibility is separate from the evidence score. Location, compensation,
internship and schedule checks report `eligible`, `ineligible` or `unclear`.
A worldwide listing without explicit Rwanda/Africa eligibility stays unclear.
An explicit global-hiring statement can establish broad geographic eligibility;
an Africa hiring reference without Rwanda-specific confirmation remains unclear.
Direct country or region exclusions override broad worldwide wording, while
conflicting inclusion and exclusion evidence stays unclear.
Pay and schedule fit also remain unclear without explicit evidence; technical
references to asynchronous code do not establish a flexible work schedule. The
score explains matching evidence; it does not predict hiring success.
Descriptions, employer claims and application links are untrusted and must be
verified on the employer's own site.

## Source and privacy

Remotive's documented public JSON API:

- [Remotive API documentation and terms](https://github.com/remotive-com/remote-jobs-api)
- [Remotive API endpoint](https://remotive.com/api/remote-jobs)

Jobicy's documented public job API and status endpoint:

- [Jobicy public API documentation](https://jobicy.com/api)
- [Jobicy job listings endpoint](https://jobicy.com/api/jobs?count=25&industry=engineering,data-science)
- [Jobicy job status endpoint](https://jobicy.com/api/jobs/status)

Remotive asks API users to retain its attribution and direct listing link. Its
public API is delayed by 24 hours, advises no more than four requests per day,
and blocks excessive requests. Avite uses a six-hour minimum interval and a
persistent four-request daily cap.

Jobicy's public jobs API is also used. Its API documentation permits job
discovery and automated workflows, requires attribution and the Jobicy listing
link, and exposes a status endpoint. Avite retains those source links, applies
a six-hour minimum interval and a persistent four-request daily cap, and uses
the status endpoint only for explicit active/closed/unknown evidence. Its feed's
public location taxonomy does not establish Rwanda eligibility unless an
individual listing says so. Candidate profile and document contents are never
sent to either source. Avite preserves Jobicy's structured salary fields,
publication time and explicit expiry date when supplied. An expired date is
evidence that the listing has expired; a missing date or absence from a later
feed is not.

Other sources checked are not automatically accessed:

- [Himalayas terms](https://himalayas.app/terms) prohibit data mining and
  automated data gathering.
- [Workafro terms](https://workafro.com/terms/) prohibit copying listings in
  bulk with automated tools for republication.
- Akazi redirected to Job in Rwanda; its robots rules were readable, but no
  documented API or automated-use permission was verified.
- WorkRwanda could not be reached during source verification.

Avite does not scrape these other sources. Public feeds can still contain
stale, inaccurate or fraudulent listings. No listing is guaranteed legitimate
or suitable. A listing not found in a refreshed feed is not declared closed,
because feed absence alone is not reliable proof. Validated SQLite snapshots
include imported document bytes and employment metadata. If a managed document
is missing after restore, Avite recreates it only from a fingerprint-verified
database copy; an existing file is never overwritten, and a mismatch is flagged.
Backups created before schema v9 predate document-byte storage and cannot recover
document contents if the corresponding local files are also missing.

Schema v10 stores a provider-requested `Retry-After` deadline per discovery
source. Discovery reports source failures separately and will not retry that
source before the provider's deadline. A successful feed refresh records the
last time the listing appeared in that feed; it does not by itself establish
that the employer is still accepting applications.

Schema v11 stores local handoff checklists and immutable handoff revisions.
Database snapshots include these records and their candidate-fact snapshots;
backups remain unencrypted and should be protected accordingly.

Schema v12 preserves provider-supplied expiry dates on opportunities. Older
records retain an unknown expiry; the migration does not change opportunity
IDs or infer expiry from publication date or feed absence.
