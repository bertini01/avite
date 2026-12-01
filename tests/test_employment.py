from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from avite.core.commands import Origin
from avite.core.lifecycle import build_app
from avite.errors import ValidationError
from avite.hands.employment.models import OpportunityListing
from avite.hands.employment.sources import (
    EmploymentSourceError, JOBICY_API_URL, JOBICY_HOSTS, JOBICY_MIN_INTERVAL_SECONDS,
    REMOTIVE_API_URL, REMOTIVE_HOSTS, REMOTIVE_MIN_INTERVAL_SECONDS, JobicySource, RemotiveSource,
)
from avite.hands.research.fetch import FetchOutcome, FetchResult


def _job(
    job_id: int = 11,
    *,
    category: str = "Software Development",
    location: str = "Rwanda, Africa",
    work_type: str = "part_time",
    salary: str = "$12/hour",
    title: str = "Junior Python Developer",
    description: str = (
        "<p>Python role for entry-level candidates. Flexible hours with university schedules.</p>"
        '<a href="https://employer.example/apply">Apply now</a>'
    ),
) -> dict:
    return {
        "id": job_id,
        "title": title,
        "company_name": "Kigali Software",
        "url": f"https://remotive.com/remote-jobs/software-dev/role-{job_id}",
        "category": category,
        "job_type": work_type,
        "candidate_required_location": location,
        "salary": salary,
        "description": description,
        "publication_date": "2026-11-25T10:00:00",
        "tags": ["python"],
    }


class RecordingFetcher:
    def __init__(self, jobs: list[dict] | None = None, *, fail: bool = False):
        self.jobs = jobs or [_job()]
        self.fail = fail
        self.calls: list[dict] = []

    def fetch_api(self, url, *, allowed_hosts, min_interval, max_bytes, user_agent):
        self.calls.append({
            "url": url,
            "allowed_hosts": allowed_hosts,
            "min_interval": min_interval,
            "max_bytes": max_bytes,
            "user_agent": user_agent,
        })
        if self.fail:
            return FetchResult(url, url, FetchOutcome.UNREACHABLE, "now", detail="not connected")
        return FetchResult(
            url, url, FetchOutcome.OK, "now", content_type="application/json",
            text=json.dumps({"jobs": self.jobs}), bytes_read=100,
        )


@pytest.fixture
def employment_app(settings, desktop):
    fetcher = RecordingFetcher()
    app = build_app(
        settings,
        confirm=desktop.confirm,
        platform="win32",
        fetcher=fetcher,
    )
    app.employment_test_fetcher = fetcher
    try:
        yield app
    finally:
        app.close()


def _choose_profile_only(app):
    result = app.dispatcher.handle("employment docs none")
    assert result.ok


def test_remotive_adapter_uses_documented_api_and_extracts_listing_fields():
    fetcher = RecordingFetcher([_job()])
    listings = RemotiveSource(fetcher).fetch()

    assert fetcher.calls[0]["url"] == REMOTIVE_API_URL
    assert fetcher.calls[0]["allowed_hosts"] == REMOTIVE_HOSTS
    assert fetcher.calls[0]["min_interval"] == REMOTIVE_MIN_INTERVAL_SECONDS
    assert len(listings) == 1
    listing = listings[0]
    assert listing.source_id == "remotive"
    assert listing.external_id == "11"
    assert listing.source_url.endswith("/role-11")
    assert listing.application_url == "https://employer.example/apply"
    assert "Python role" in listing.description


def test_remotive_adapter_discards_out_of_scope_categories_even_if_api_returns_them():
    fetcher = RecordingFetcher([
        _job(category="Software Development"),
        _job(job_id=12, category="Customer Service"),
        _job(job_id=13, category="Data and Analytics"),
    ])

    listings = RemotiveSource(fetcher).fetch()

    assert [listing.external_id for listing in listings] == ["11", "13"]


def test_jobicy_public_api_adapter_maps_listing_and_checks_documented_status():
    job = {
        "id": 4242,
        "url": "https://jobicy.com/jobs/4242-python-developer",
        "jobTitle": "Junior Python Developer",
        "companyName": "Kigali Systems",
        "jobIndustry": ["Software Engineering"],
        "jobType": ["Part-Time"],
        "jobGeo": "Rwanda",
        "jobLevel": "Entry-level",
        "jobSalary": "$10 per hour",
        "jobDescription": (
            '<p>Python developer. Flexible hours; please attach your CV.</p>'
            '<a href="https://careers.example/apply/4242">Apply now</a>'
        ),
        "jobPublishedAt": "2026-11-30T12:00:00+00:00",
    }

    class JobicyFetcher(RecordingFetcher):
        def fetch_api(self, url, *, allowed_hosts, min_interval, max_bytes, user_agent):
            self.calls.append({
                "url": url, "allowed_hosts": allowed_hosts, "min_interval": min_interval,
                "max_bytes": max_bytes, "user_agent": user_agent,
            })
            if "/status?" in url:
                body = {"jobs": [{"id": 4242, "status": "closed"}], "success": True}
            else:
                body = {"jobs": [job], "nextCursor": None}
            return FetchResult(
                url, url, FetchOutcome.OK, "now", content_type="application/json",
                text=json.dumps(body), bytes_read=100,
            )

    fetcher = JobicyFetcher()
    source = JobicySource(fetcher)
    listings = source.fetch()

    assert fetcher.calls[0]["url"] == JOBICY_API_URL
    assert fetcher.calls[0]["allowed_hosts"] == JOBICY_HOSTS
    assert fetcher.calls[0]["min_interval"] == JOBICY_MIN_INTERVAL_SECONDS
    assert len(listings) == 1
    assert listings[0].source_id == "jobicy"
    assert listings[0].seniority == "Entry-level"
    assert listings[0].source_url == job["url"]
    assert listings[0].application_url == "https://careers.example/apply/4242"
    assert "attach your CV" in listings[0].description
    assert source.check_status("4242") == "closed"


def test_jobicy_adapter_maps_structured_salary_publication_and_expiry_fields():
    job = {
        "id": 4243,
        "url": "https://jobicy.com/jobs/4243-python-developer",
        "jobTitle": "Python Developer",
        "companyName": "Example",
        "jobIndustry": ["Software Engineering"],
        "jobType": ["Contract"],
        "jobGeo": "Worldwide",
        "salaryMin": 48000,
        "salaryMax": 72000,
        "salaryCurrency": "USD",
        "salaryPeriod": "yearly",
        "pubDate": "2026-12-01",
        "expiryDate": "2026-12-31",
    }

    listings = JobicySource(RecordingFetcher([job])).fetch()

    assert len(listings) == 1
    assert listings[0].salary == "USD 48,000–72,000 yearly"
    assert listings[0].published_at == "2026-12-01"
    assert listings[0].expires_at == "2026-12-31"


def test_jobicy_adapter_excludes_out_of_scope_categories():
    job = {
        "id": 42, "url": "https://jobicy.com/jobs/42-role", "jobTitle": "Role",
        "companyName": "Example", "jobIndustry": ["Marketing"], "jobType": ["Full-Time"],
        "jobGeo": "Anywhere", "jobDescription": "Description",
    }
    class JobicyFetcher(RecordingFetcher):
        def fetch_api(self, url, **kwargs):
            self.calls.append({"url": url, **kwargs})
            return FetchResult(
                url, url, FetchOutcome.OK, "now", content_type="application/json",
                text=json.dumps({"jobs": [job]}), bytes_read=100,
            )

    with pytest.raises(EmploymentSourceError, match="no usable"):
        JobicySource(JobicyFetcher()).fetch()


@pytest.mark.parametrize(
    "source_url",
    [
        "http://jobicy.com/jobs/42-role",
        "https://example.com/jobs/42-role",
        "https://jobicy.com/not-a-job/42-role",
    ],
)
def test_jobicy_adapter_rejects_listing_urls_outside_its_https_job_pages(source_url):
    job = {
        "id": 42, "url": source_url, "jobTitle": "Developer", "companyName": "Example",
        "jobIndustry": ["Software Engineering"], "jobType": ["Part-Time"], "jobGeo": "Rwanda",
        "jobSalary": "$10/hour", "jobDescription": "Flexible schedule.",
    }

    class JobicyFetcher(RecordingFetcher):
        def fetch_api(self, url, **kwargs):
            self.calls.append({"url": url, **kwargs})
            return FetchResult(
                url, url, FetchOutcome.OK, "now", content_type="application/json",
                text=json.dumps({"jobs": [job]}), bytes_read=100,
            )

    with pytest.raises(EmploymentSourceError, match="no usable"):
        JobicySource(JobicyFetcher()).fetch()


def test_it_and_data_categories_count_as_technical_without_skill_keyword_matches(employment_app):
    class CategorySource:
        source_id = "remotive"
        display_name = "Remotive"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [OpportunityListing(
                source_id="remotive", external_id="it-1", title="Service Desk Engineer",
                company="Example", category="Information Technology", work_type="part_time",
                location="Rwanda", salary="$10/hour", description="Provide technical support.",
                source_url="https://remotive.com/remote-jobs/it/service-desk",
                application_url=None, published_at="2026-11-25",
            )]

    _choose_profile_only(employment_app)
    employment_app.employment.sources = (CategorySource(),)

    record = employment_app.employment.discover().records[0]

    assert record.evaluation.criteria["technical_role"] == "eligible"
    assert record.evaluation.score >= 20


def test_first_discovery_asks_about_documents_without_sending_a_request(employment_app):
    result = employment_app.dispatcher.handle("employment discover")

    assert not result.ok
    assert "employment docs use" in result.message
    assert "employment docs none" in result.message
    assert employment_app.employment_test_fetcher.calls == []


def test_discovery_uses_user_profile_and_keeps_source_attribution(employment_app):
    _choose_profile_only(employment_app)
    employment_app.dispatcher.handle("employment profile add demonstrated_skill | Python")

    result = employment_app.dispatcher.handle("employment discover")

    assert result.ok
    record = result.data[0]
    assert record.evaluation.eligibility == "eligible"
    assert record.evaluation.profile_matches
    assert record.evaluation.provenance == ("profile entry #1 (typed_by_user)",)
    assert record.source_url.startswith("https://remotive.com/")
    assert record.application_url == "https://employer.example/apply"
    assert "employment profile add" not in employment_app.employment_test_fetcher.calls[0]["url"]
    assert "Python" not in employment_app.employment_test_fetcher.calls[0]["url"]


@pytest.mark.parametrize(
    ("location", "work_type", "salary", "description", "expected"),
    [
        ("Rwanda, Africa", "part_time", "$10/hour", "Flexible hours", "eligible"),
        ("Worldwide", "full_time", "", "Python role", "unclear"),
        ("Worldwide, any country accepted", "contract", "USD 1,000", "Flexible hours", "eligible"),
        ("Africa-friendly", "contract", "USD 1,000", "Flexible hours", "unclear"),
        ("EMEA", "contract", "USD 1,000", "Flexible hours", "unclear"),
        ("Africa, selected countries", "contract", "$10/hour", "Flexible hours", "unclear"),
        ("Global remote; any country accepted", "contract", "$10/hour", "Flexible hours", "eligible"),
        ("Anywhere; no country restrictions", "contract", "$10/hour", "Flexible hours", "eligible"),
        ("United States only", "contract", "$10/hour", "Flexible hours", "ineligible"),
        ("Philippines", "contract", "$10/hour", "Flexible hours", "ineligible"),
        ("United States time zone overlap", "contract", "$10/hour", "Flexible hours", "unclear"),
        ("United States applicants only", "contract", "$10/hour", "Flexible hours", "ineligible"),
        ("Rwanda is not eligible", "contract", "$10/hour", "Flexible hours", "ineligible"),
        ("We do not hire in Rwanda", "contract", "$10/hour", "Flexible hours", "ineligible"),
        ("We don't accept applicants from Rwanda", "contract", "$10/hour", "Flexible hours", "ineligible"),
        ("Rwanda applicants accepted", "contract", "$10/hour",
         "We do not hire in Africa.", "unclear"),
        ("Worldwide", "contract", "$10/hour",
         "We do not accept applicants from Rwanda.", "ineligible"),
        ("Worldwide", "contract", "$10/hour", "We do not hire in Africa.", "ineligible"),
        ("Rwanda", "internship", "$10/hour", "Flexible hours", "eligible"),
        ("Rwanda", "part_time", "$10/hour", "This internship has flexible hours", "eligible"),
        ("Rwanda", "full_time", "$10/hour", "Fixed schedule 08:00-17:00", "eligible"),
        ("Rwanda", "part_time", "", "Unpaid volunteer role", "eligible"),
        ("Worldwide, except Africa", "part_time", "$10/hour", "Flexible hours", "ineligible"),
        ("Worldwide except Africa; Rwanda applicants accepted", "contract", "$10/hour", "Flexible hours", "unclear"),
        ("Rwanda", "part_time", "Competitive", "Flexible hours", "eligible"),
        ("Rwanda", "part_time", "$10/hour", "Must work scheduled shifts", "eligible"),
    ],
)
def test_eligibility_location_evidence_is_explicit_and_conservative(
    employment_app, location, work_type, salary, description, expected
):
    employment_app.employment.sources = (
        type("FixtureSource", (), {
            "source_id": "remotive",
            "display_name": "Remotive",
            "min_interval_seconds": 0,
            "max_requests_per_day": 4,
            "fetch": lambda self: [RemotiveSource(RecordingFetcher([_job(
                location=location,
                work_type=work_type,
                salary=salary,
                description=f"<p>{description}</p>",
            )])).fetch()[0]],
        })(),
    )
    _choose_profile_only(employment_app)

    outcome = employment_app.employment.discover()

    assert outcome.records[0].evaluation.eligibility == expected


def test_preferences_change_suitability_not_candidate_eligibility(employment_app):
    preferences = employment_app.employment.preferences()[0]
    listing = OpportunityListing(
        source_id="remotive", external_id="preference-mismatches", title="Software Internship",
        company="Example", category="Software Development", work_type="Internship",
        location="Rwanda", salary="", description="Unpaid volunteer role. Fixed schedule 08:00-17:00.",
        source_url="https://remotive.com/remote-jobs/software-dev/internship",
        application_url=None, published_at="2026-12-01",
    )

    evaluation = employment_app.employment._evaluate(listing, preferences, [], [], [])

    assert evaluation.eligibility == "eligible"
    assert evaluation.criteria["compensation_preference"] == "incompatible"
    assert evaluation.criteria["internships"] == "ineligible"
    assert evaluation.criteria["schedule"] == "ineligible"
    assert evaluation.suitability == "limited"


def test_near_duplicate_descriptions_are_flagged_without_merging_opportunities(employment_app):
    description = (
        "We are seeking an experienced engineer to build reliable software for our global team. "
        "You will collaborate with product, design, and infrastructure partners, review code, "
        "write tests, improve observability, document systems, and support production services. "
        "Candidates should communicate clearly, manage priorities, and contribute to technical "
        "planning. The role offers flexible work, professional development, and competitive pay. "
        "Applicants should submit a resume and describe relevant engineering experience."
    )
    first = OpportunityListing(
        source_id="jobicy", external_id="near-1", title="Senior Software Engineer",
        company="Example", category="Software Engineering", work_type="Full-Time",
        location="Belgium", salary="", description=description,
        source_url="https://jobicy.com/jobs/near-1", application_url=None, published_at="2026-12-01",
    )
    second = OpportunityListing(
        source_id="jobicy", external_id="near-2", title="Senior Platform Engineer",
        company="Example", category="Software Engineering", work_type="Full-Time",
        location="Finland", salary="", description=description.replace("observability", "monitoring"),
        source_url="https://jobicy.com/jobs/near-2", application_url=None, published_at="2026-12-01",
    )

    first_id = employment_app.employment._store_listing(first)
    second_id = employment_app.employment._store_listing(second)
    record = employment_app.employment.get_opportunity(second_id)

    assert second_id != first_id
    assert record.duplicate_of == first_id


def test_opportunity_ranking_uses_eligibility_and_ordinal_suitability_not_legacy_score(employment_app):
    _choose_profile_only(employment_app)
    employment_app.employment.add_profile_entry("demonstrated_skill", "Python")
    listings = [
        OpportunityListing(
            source_id="remotive", external_id="strong-fit", title="Full-Stack Developer",
            company="Example", category="Software Development", work_type="Full-Time",
            location="Rwanda", salary="$10/hour",
            description="Full-Stack Developer. Python required. Flexible hours.",
            source_url="https://remotive.com/remote-jobs/software-dev/strong-fit",
            application_url=None, published_at="2026-12-01",
        ),
        OpportunityListing(
            source_id="remotive", external_id="potential-fit", title="Software Engineer",
            company="Example", category="Software Development", work_type="Full-Time",
            location="Rwanda", salary="$10/hour", description="Flexible hours.",
            source_url="https://remotive.com/remote-jobs/software-dev/potential-fit",
            application_url=None, published_at="2026-12-01",
        ),
    ]

    class Source:
        source_id = "remotive"
        display_name = "Remotive"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return listings

    employment_app.employment.sources = (Source(),)
    records = {record.external_id: record for record in employment_app.employment.discover().records}
    assert records["strong-fit"].evaluation.suitability == "strong"
    assert records["potential-fit"].evaluation.suitability == "potential"
    with employment_app.db.transaction():
        employment_app.db.execute(
            "UPDATE employment_evaluations SET score = 100 WHERE opportunity_id = ?",
            (records["potential-fit"].id,),
        )
        employment_app.db.execute(
            "UPDATE employment_evaluations SET score = 0 WHERE opportunity_id = ?",
            (records["strong-fit"].id,),
        )

    ranked = employment_app.employment.list_opportunities()

    assert [record.external_id for record in ranked[:2]] == ["strong-fit", "potential-fit"]


def test_document_import_keeps_previous_versions_and_uses_text_locally(employment_app, tmp_path):
    source = tmp_path / "Candidate CV.txt"
    source.write_text("Python, SQL, and project experience", encoding="utf-8")
    first_id, created = employment_app.employment.add_document("cv", source)
    first = employment_app.employment.list_documents()[0]
    stored_name = employment_app.db.execute(
        "SELECT stored_name FROM employment_documents WHERE id = ?", (first_id,)
    ).fetchone()["stored_name"]
    first_copy = employment_app.settings.employment_documents_dir / stored_name
    assert created and first["active"] and first["file_name"] == source.name

    source.write_text("Java and cloud computing", encoding="utf-8")
    second_id, created = employment_app.employment.add_document("cv", source)

    docs = employment_app.employment.list_documents()
    assert created and second_id != first_id
    assert [doc["active"] for doc in docs] == [False, True]
    assert first_copy.exists()
    assert first_copy.read_text(encoding="utf-8") == "Python, SQL, and project experience"
    with pytest.raises(ValidationError, match="choose how to use documents"):
        employment_app.employment.discover()

    employment_app.employment.choose_documents("use_documents")
    employment_app.employment_test_fetcher.jobs = [_job(
        description="<p>Java developer using cloud computing, flexible hours.</p>",
    )]
    outcome = employment_app.employment.discover()
    record = outcome.records[0]
    assert any("Java" in hint or "cloud computing" in hint for hint in record.evaluation.document_hints)
    assert record.evaluation.profile_matches == ()
    assert employment_app.employment.list_documents()[1]["last_used_at"] is not None
    assert "Java" not in employment_app.employment_test_fetcher.calls[0]["url"]


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("empty.txt", b"", "empty"),
        ("misnamed.txt", b"%PDF-1.7\n", "does not match"),
        ("invalid.txt", b"\xff\xfe\x00", "valid UTF-8"),
        ("broken.docx", b"not a zip archive", "malformed"),
    ],
)
def test_invalid_or_empty_documents_are_rejected_without_inventory_changes(
    employment_app, tmp_path, name, content, message,
):
    source = tmp_path / name
    source.write_bytes(content)

    with pytest.raises(ValidationError, match=message):
        employment_app.employment.add_document("other", source)

    assert employment_app.employment.list_documents() == []
    assert list(employment_app.settings.employment_documents_dir.iterdir()) == []


@pytest.mark.parametrize("file_state", ["missing", "changed"])
def test_backup_restore_preserves_document_bytes_without_overwriting_existing_files(
    employment_app, tmp_path, file_state,
):
    source = tmp_path / "Candidate CV.txt"
    original = b"Confirmed Python and project experience"
    source.write_bytes(original)
    document_id, created = employment_app.employment.add_document("cv", source)
    assert created
    stored_name = employment_app.db.execute(
        "SELECT stored_name FROM employment_documents WHERE id = ?", (document_id,)
    ).fetchone()["stored_name"]
    managed_file = employment_app.settings.employment_documents_dir / stored_name
    backup = employment_app.backups.create()

    if file_state == "missing":
        managed_file.unlink()
    else:
        managed_file.write_bytes(b"Local file changed after backup")

    employment_app.backups.restore(backup.id)
    document = employment_app.employment.list_documents()[0]

    assert managed_file.exists()
    if file_state == "missing":
        assert managed_file.read_bytes() == original
        assert document["integrity_ok"]
    else:
        assert managed_file.read_bytes() == b"Local file changed after backup"
        assert not document["integrity_ok"]


def test_profile_memory_import_requires_confirmed_unexpired_user_provenance(employment_app):
    repo = employment_app.memory.repo
    confirmed = repo.add(
        "I am studying software engineering",
        category="active_project",
        source_type="user_explicit",
        status="confirmed",
    )
    unconfirmed = repo.add(
        "I know Python",
        source_type="ai_suggested",
        status="unconfirmed",
    )
    expired = repo.add(
        "I completed a certificate",
        source_type="user_explicit",
        status="confirmed",
        expires_at="2000-01-01T00:00:00+00:00",
    )

    entry_id = employment_app.employment.add_memory(confirmed.id)

    assert employment_app.employment.profile_entries()[0]["source_ref"] == f"memory:{confirmed.id}"
    assert unconfirmed.id not in {memory.id for memory in employment_app.employment.available_memories()}
    with pytest.raises(ValidationError):
        employment_app.employment.add_memory(unconfirmed.id)
    with pytest.raises(ValidationError):
        employment_app.employment.add_memory(expired.id)
    employment_app.employment.remove_profile_entry(entry_id)
    assert employment_app.employment.profile_entries() == []
    assert employment_app.db.execute("SELECT COUNT(*) FROM employment_profile_revisions").fetchone()[0] == 2


def test_source_failure_isolated_and_refresh_never_claims_missing_jobs_closed(employment_app):
    _choose_profile_only(employment_app)

    class BrokenSource:
        source_id = "broken"
        display_name = "Unavailable"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            raise EmploymentSourceError("temporarily unavailable")

    class WorkingSource:
        source_id = "other"
        display_name = "Working"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [OpportunityListing(
                source_id="other", external_id="x1", title="Developer", company="Example",
                category="Software Development", work_type="part_time", location="Rwanda",
                salary="$10/hour", description="Python, flexible hours", source_url="https://remotive.com/remote-jobs/x",
                application_url=None, published_at="2026-11-25",
            )]

    employment_app.employment.sources = (BrokenSource(), WorkingSource())
    outcome = employment_app.employment.discover()

    assert outcome.fetched_count == 1
    assert len(outcome.records) == 1
    assert any("Unavailable" in error for error in outcome.errors)


def test_provider_retry_after_is_reported_and_persisted_across_source_attempts(employment_app):
    _choose_profile_only(employment_app)

    class RateLimitedSource:
        source_id = "rate-limited"
        display_name = "Rate limited"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            raise EmploymentSourceError(
                "Provider rate limit reached.", retry_after=7200,
            )

    source = RateLimitedSource()
    employment_app.employment.sources = (source,)
    now = datetime.now(timezone.utc)
    employment_app.employment.clock = lambda: now

    outcome = employment_app.employment.discover()

    assert any("Provider rate limit reached" in error for error in outcome.errors)
    allowed, reason = employment_app.employment._source_attempt(source)
    assert not allowed and "waiting until" in reason
    row = employment_app.db.execute(
        "SELECT retry_after_at FROM employment_source_usage WHERE source = ?", (source.source_id,)
    ).fetchone()
    assert datetime.fromisoformat(row["retry_after_at"]) == now + timedelta(seconds=7200)


def test_provider_fractional_retry_after_is_not_shortened_by_timestamp_rounding(employment_app):
    _choose_profile_only(employment_app)

    class RateLimitedSource:
        source_id = "fractional-rate-limit"
        display_name = "Fractional rate limit"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            raise EmploymentSourceError("Provider rate limit reached.", retry_after=0.5)

    source = RateLimitedSource()
    employment_app.employment.sources = (source,)
    clock = [datetime(2026, 12, 1, 12, 0, 0, 250000, tzinfo=timezone.utc)]
    employment_app.employment.clock = lambda: clock[0]

    employment_app.employment.discover()
    clock[0] += timedelta(seconds=0.499)
    allowed, _ = employment_app.employment._source_attempt(source)
    assert not allowed
    clock[0] += timedelta(seconds=0.001)
    allowed, _ = employment_app.employment._source_attempt(source)
    assert allowed


def test_document_requirements_and_employer_destination_are_explicit_unverified_hints(employment_app):
    class Source:
        source_id = "jobicy"
        display_name = "Jobicy"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [OpportunityListing(
                source_id="jobicy", external_id="docs-1", title="Junior Python Developer",
                company="Example", category="Software Engineering", work_type="Part-Time",
                location="Rwanda", salary="$10/hour",
                description="Flexible schedule. Please attach your CV and portfolio.",
                source_url="https://jobicy.com/jobs/101-role", application_url=None,
                published_at="2026-11-25",
            )]

    _choose_profile_only(employment_app)
    employment_app.employment.sources = (Source(),)

    record = employment_app.employment.discover().records[0]
    evaluation = record.evaluation

    assert evaluation.criteria["employer_identity"] == "identified_unverified"
    assert evaluation.criteria["application_destination"] == "source_listing_handoff"
    assert evaluation.application_requirement_hints == (
        "CV/resume may be required; confirm the exact instruction on the source listing.",
        "portfolio may be required; confirm the exact instruction on the source listing.",
    )
    assert any("employer identity" in warning for warning in evaluation.warnings)


def test_jobicy_status_endpoint_changes_availability_only_with_explicit_evidence(employment_app):
    class StatusSource:
        source_id = "jobicy"
        display_name = "Jobicy"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [OpportunityListing(
                source_id="jobicy", external_id="101", title="Developer", company="Example",
                category="Software Engineering", work_type="Part-Time", location="Rwanda",
                salary="$10/hour", description="Python. Flexible hours.",
                source_url="https://jobicy.com/jobs/101-role", application_url=None,
                published_at="2026-11-25",
            )]

        def check_status(self, external_id):
            assert external_id == "101"
            return "closed"

    _choose_profile_only(employment_app)
    employment_app.employment.sources = (StatusSource(),)
    record = employment_app.employment.discover().records[0]
    assert record.availability_status == "unknown"

    status_result = employment_app.dispatcher.handle(f"employment verify {record.id}")

    assert status_result.ok
    verified = status_result.data
    assert verified.availability_status == "closed"
    assert verified.availability_verified_at
    refreshed = employment_app.employment.discover().records[0]
    assert refreshed.availability_status == "closed"
    assert refreshed.availability_verified_at == verified.availability_verified_at


def test_model_cannot_trigger_employment_network_actions(employment_app):
    results = [
        employment_app.dispatcher.handle(command, Origin.MODEL)
        for command in (
            "employment discover", "employment verify 1", "employment handoff prepare 1",
            "employment handoff open 1", "employment handoff outcome 1 submitted",
        )
    ]

    assert all(not result.ok and "not permitted" in result.message for result in results)
    assert employment_app.employment_test_fetcher.calls == []


def test_saved_opportunity_manual_status_notes_and_deadline_are_local(employment_app):
    _choose_profile_only(employment_app)
    record = employment_app.employment.discover().records[0]
    assert employment_app.dispatcher.handle(f"employment save {record.id}").ok
    assert employment_app.dispatcher.handle(
        f"employment application {record.id} submitted"
    ).ok
    assert employment_app.dispatcher.handle(f"employment note {record.id} | Follow up next week").ok
    assert employment_app.dispatcher.handle(f"employment deadline {record.id} 2026-12-15").ok

    saved = employment_app.employment.get_opportunity(record.id)
    assert saved.disposition == "saved"
    assert saved.application_status == "submitted"
    assert saved.notes == "Follow up next week"
    assert saved.deadline == "2026-12-15"
    assert employment_app.db.execute(
        "SELECT COUNT(*) FROM employment_evaluations WHERE opportunity_id = ?", (record.id,)
    ).fetchone()[0] == 1


def test_evaluation_history_is_preserved_and_explainable(employment_app):
    _choose_profile_only(employment_app)
    record = employment_app.employment.discover().records[0]
    original_score = record.evaluation.score
    employment_app.dispatcher.handle("employment profile add demonstrated_skill | Python")
    assert employment_app.employment.get_opportunity(record.id).evaluation_stale

    reevaluated = employment_app.dispatcher.handle(f"employment evaluate {record.id}")
    history = employment_app.dispatcher.handle(f"employment history {record.id}")

    assert reevaluated.ok and reevaluated.data.evaluation.score > original_score
    assert history.ok and len(history.data) == 2
    assert "Evaluation history for opportunity" in history.message
    assert "Confirmed profile matches" in history.message
    assert history.data[0].score == original_score
    assert not reevaluated.data.evaluation_stale


def test_technical_relevance_and_experience_are_separate_from_hard_eligibility(employment_app):
    _choose_profile_only(employment_app)
    employment_app.employment.add_profile_entry("employment_experience", "2 years of software engineering experience")

    class Source:
        source_id = "remotive"
        display_name = "Remotive"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [
                OpportunityListing(
                    source_id="remotive", external_id="senior", title="Senior Software Engineer",
                    company="Example", category="Software Development", work_type="Full-Time",
                    location="Rwanda", salary="$10/hour",
                    description="Requires 5 years of software engineering experience; flexible schedule.",
                    source_url="https://remotive.com/remote-jobs/software-dev/senior",
                    application_url=None, published_at="2026-11-25",
                ),
                OpportunityListing(
                    source_id="remotive", external_id="unrelated", title="Customer Support Associate",
                    company="Example", category="Customer Service", work_type="Contract",
                    location="Rwanda", salary="$10/hour",
                    description="Use Python to troubleshoot customer issues; flexible schedule.",
                    source_url="https://remotive.com/remote-jobs/customer-service/support",
                    application_url=None, published_at="2026-11-25",
                ),
            ]

    employment_app.employment.sources = (Source(),)
    records = {record.external_id: record for record in employment_app.employment.discover().records}

    assert records["senior"].evaluation.eligibility == "eligible"
    assert records["senior"].evaluation.criteria["experience_suitability"] == "ineligible"
    assert records["unrelated"].evaluation.criteria["technical_role"] == "ineligible"
    assert records["unrelated"].evaluation.eligibility == "eligible"


@pytest.mark.parametrize(
    ("salary", "description", "expected", "compensation_type"),
    [
        ("$3.5k–$5k/month", "", "paid", "salary_range"),
        ("", "Commission-only role.", "paid", "commission_only"),
        ("", "Unpaid role with a salary range of $1000-$2000.", "unclear", "conflicting_evidence"),
        ("", "Competitive compensation.", "paid", "paid_without_amount"),
    ],
)
def test_compensation_disclosure_is_distinguished(
    employment_app, salary, description, expected, compensation_type,
):
    class Source:
        source_id = "remotive"
        display_name = "Remotive"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [OpportunityListing(
                source_id="remotive", external_id="pay", title="Junior Software Developer",
                company="Example", category="Software Development", work_type="Contract",
                location="Rwanda", salary=salary, description=f"Flexible schedule. {description}",
                source_url="https://remotive.com/remote-jobs/software-dev/pay",
                application_url=None, published_at="2026-11-25",
            )]

    _choose_profile_only(employment_app)
    employment_app.employment.sources = (Source(),)

    evaluation = employment_app.employment.discover().records[0].evaluation

    assert evaluation.criteria["compensation"] == expected
    assert evaluation.criteria["compensation_type"] == compensation_type


@pytest.mark.parametrize(
    ("salary", "description", "expected_compensation", "expected_location"),
    [
        ("", "We raised $100M to fund our expansion.", "unclear", "eligible"),
        ("$70,000 USD per year", "Our volunteer contributors help the community.", "paid", "eligible"),
        ("$70,000 USD per year", "We hire globally.", "paid", "eligible"),
        ("$70,000 USD per year", "We hire globally except Rwanda.", "paid", "ineligible"),
    ],
)
def test_real_listing_evaluator_uses_salary_context_and_explicit_global_hiring(
    employment_app, salary, description, expected_compensation, expected_location,
):
    preferences = employment_app.employment.preferences()[0]
    location = "South Korea" if "globally" in description else "Rwanda"
    listing = OpportunityListing(
        source_id="jobicy", external_id="evidence", title="Software Engineer",
        company="Example", category="Software Engineering", work_type="Contract",
        location=location, salary=salary, description=description,
        source_url="https://jobicy.com/jobs/4243-python-developer",
        application_url=None, published_at="2026-12-01",
    )

    evaluation = employment_app.employment._evaluate(listing, preferences, [], [], [])

    assert evaluation.criteria["compensation"] == expected_compensation
    assert evaluation.criteria["location"] == expected_location


def test_jobicy_geotag_alone_is_not_treated_as_an_exclusive_country_restriction(employment_app):
    preferences = employment_app.employment.preferences()[0]
    listing = OpportunityListing(
        source_id="jobicy", external_id="geotag-only", title="Software Engineer",
        company="Example", category="Software Engineering", work_type="Full-Time",
        location="USA", salary="$70,000 USD per year", description="Remote software engineering role.",
        source_url="https://jobicy.com/jobs/geotag-only", application_url=None,
        published_at="2026-12-01",
    )

    evaluation = employment_app.employment._evaluate(listing, preferences, [], [], [])

    assert evaluation.criteria["location"] == "unclear"
    assert evaluation.eligibility == "unclear"
    location_evidence = next(item for item in evaluation.criterion_evidence if item.criterion == "location")
    assert location_evidence.source_field == "jobGeo"
    assert location_evidence.evidence == "USA"


def test_required_and_preferred_skills_keep_distinct_evidence_through_persistence(employment_app):
    _choose_profile_only(employment_app)
    employment_app.employment.add_profile_entry("demonstrated_skill", "Python")
    employment_app.employment.add_profile_entry(
        "employment_experience", "4 years of software engineering experience"
    )
    listing = OpportunityListing(
        source_id="remotive", external_id="skill-evidence", title="Software Engineer",
        company="Example", category="Software Development", work_type="Full-Time",
        location="Rwanda", salary="$70,000 USD per year",
        description=(
            "Required: Python and SQL. JavaScript preferred. "
            "Requires 3+ years of software engineering experience. Flexible hours."
        ),
        source_url="https://remotive.com/remote-jobs/software-dev/skill-evidence",
        application_url=None, published_at="2026-12-01",
    )

    class Source:
        source_id = "remotive"
        display_name = "Remotive"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [listing]

    employment_app.employment.sources = (Source(),)
    record = employment_app.employment.discover().records[0]
    restored = employment_app.employment.get_opportunity(record.id).evaluation
    history = employment_app.employment.evaluation_history(record.id)[0]

    assert restored.criteria["required_skill_alignment"] == "partially_confirmed"
    assert restored.criteria["preferred_skill_alignment"] == "unconfirmed"
    assert restored.missing_skills == ("sql: not confirmed in the candidate profile",)
    assert restored.suitability == "potential"
    required = next(item for item in restored.criterion_evidence if item.criterion == "required_skill:sql")
    preferred = next(item for item in restored.criterion_evidence if item.criterion == "preferred_skill:javascript")
    assert required.source_field == preferred.source_field == "description"
    assert "Required:" in required.evidence
    assert "preferred" in preferred.evidence
    assert history.criterion_evidence == restored.criterion_evidence


def test_work_authorization_requirement_keeps_eligibility_unclear_without_candidate_evidence(employment_app):
    preferences = employment_app.employment.preferences()[0]
    listing = OpportunityListing(
        source_id="jobicy", external_id="authorization", title="Software Engineer",
        company="Example", category="Software Engineering", work_type="Full-Time",
        location="Rwanda", salary="$70,000 USD per year",
        description="Applicants must be authorized to work in the United States.",
        source_url="https://jobicy.com/jobs/authorization", application_url=None,
        published_at="2026-12-01",
    )

    evaluation = employment_app.employment._evaluate(listing, preferences, [], [], [])

    assert evaluation.criteria["work_authorization"] == "unclear"
    assert evaluation.eligibility == "unclear"
    assert any("authorization" in item.lower() for item in evaluation.unclear_requirements)


def test_role_family_conflict_suppresses_unreliable_skill_matches(employment_app):
    preferences = employment_app.employment.preferences()[0]
    profile = [{"id": 8, "field": "demonstrated_skill", "text": "React"}]
    listing = OpportunityListing(
        source_id="remotive", external_id="role-conflict", title="Senior Data Engineer",
        company="Example", category="Data and Analytics", work_type="Contract",
        location="Rwanda", salary="$70,000 USD per year",
        description=(
            "New roles for Senior React Full-Stack Engineers. React is required. "
            "The role-specific section describes data engineering."
        ),
        source_url="https://remotive.com/remote-jobs/data/role-conflict",
        application_url=None, published_at="2026-12-01",
    )

    evaluation = employment_app.employment._evaluate(listing, preferences, profile, [], [])

    assert evaluation.criteria["role_consistency"] == "unclear"
    assert evaluation.criteria["technical_role"] == "unclear"
    assert evaluation.criteria["required_skill_alignment"] == "unclear"
    assert evaluation.profile_matches == ()
    assert evaluation.suitability == "unassessed"


def test_expiry_evidence_affects_evaluation_and_persisted_availability(employment_app):
    now = datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc)
    employment_app.employment.clock = lambda: now
    preferences = employment_app.employment.preferences()[0]

    def listing(external_id, expires_at):
        return OpportunityListing(
            source_id="jobicy", external_id=external_id, title="Software Engineer",
            company="Example", category="Software Engineering", work_type="Contract",
            location="Rwanda", salary="$70,000 USD per year", description="Flexible schedule.",
            source_url=f"https://jobicy.com/jobs/{external_id}", application_url=None,
            published_at="2026-12-01", expires_at=expires_at,
        )

    still_valid = employment_app.employment._evaluate(listing("valid", "2026-12-01"), preferences, [], [], [])
    expired_listing = listing("expired", "2026-11-30")
    expired = employment_app.employment._evaluate(expired_listing, preferences, [], [], [])
    opportunity_id = employment_app.employment._store_listing(expired_listing)
    record = employment_app.employment.get_opportunity(opportunity_id)

    assert still_valid.criteria["availability"] == "eligible"
    assert expired.criteria["availability"] == "ineligible"
    assert expired.eligibility == "ineligible"
    assert record.expires_at == "2026-11-30"
    assert record.availability_status == "closed"
    assert record.availability_verified_at is None


def test_seniority_title_without_experience_threshold_stays_unclear(employment_app):
    preferences = employment_app.employment.preferences()[0]
    listing = OpportunityListing(
        source_id="jobicy", external_id="senior-unknown", title="Lead Software Engineer",
        company="Example", category="Software Engineering", work_type="Contract",
        location="Rwanda", salary="$70,000 USD per year", description="Flexible schedule.",
        source_url="https://jobicy.com/jobs/senior-unknown", application_url=None,
        published_at="2026-12-01",
    )
    profile = [{"id": 1, "category": "employment_experience", "content": "1 year of software engineering"}]

    evaluation = employment_app.employment._evaluate(listing, preferences, profile, [], [])

    assert evaluation.criteria["experience_suitability"] == "unclear"


def test_schedule_classification_requires_work_arrangement_context(employment_app):
    preferences = employment_app.employment.preferences()[0]

    def evaluate(description):
        listing = OpportunityListing(
            source_id="remotive", external_id="schedule", title="Software Engineer",
            company="Example", category="Software Development", work_type="Full-Time",
            location="Rwanda", salary="$70,000 USD per year", description=description,
            source_url="https://remotive.com/remote-jobs/software-dev/schedule",
            application_url=None, published_at="2026-12-01",
        )
        return employment_app.employment._evaluate(listing, preferences, [], [], [])

    assert evaluate("Build asynchronous APIs and background jobs.").criteria["schedule"] == "unclear"
    assert evaluate("Work async or with a small overlap with the team's hours.").criteria["schedule"] == "eligible"
    assert evaluate("No traditional fixed schedule. Pick your schedule and choose available shifts.").criteria[
        "schedule"
    ] == "eligible"
    assert evaluate(
        "Tired of traditional jobs that expect you to build life around a fixed schedule? "
        "You make your schedule and choose available shifts."
    ).criteria["schedule"] == "eligible"


def test_africa_candidate_evidence_prevents_false_rwanda_exclusion(employment_app):
    preferences = employment_app.employment.preferences()[0]
    listing = OpportunityListing(
        source_id="remotive", external_id="africa-scope", title="Senior Data Engineer",
        company="Example", category="Data and Analytics", work_type="Full-Time",
        location="LATAM, Europe, USA, Canada, APAC", salary="",
        description=(
            "We work with developers from 75+ countries across Europe, Latin America, North America "
            "(the U.S. and Canada), Oceania (Australia, New Zealand, and Papua New Guinea), and Africa "
            "(including Morocco and South Africa)."
        ),
        source_url="https://remotive.com/remote-jobs/data/africa-scope",
        application_url=None, published_at="2026-11-11",
    )

    evaluation = employment_app.employment._evaluate(listing, preferences, [], [], [])

    assert evaluation.criteria["location"] == "unclear"
    assert "does not confirm Rwanda specifically" in evaluation.reasons[1]


def _saved_handoff(employment_app, tmp_path):
    _choose_profile_only(employment_app)
    employment_app.employment.add_profile_entry("demonstrated_skill", "Python")
    document = tmp_path / "candidate.txt"
    document.write_text("Python project portfolio", encoding="utf-8")
    document_id, _ = employment_app.employment.add_document("cv", document)

    class Source:
        source_id = "remotive"
        display_name = "Remotive"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [OpportunityListing(
                source_id="remotive", external_id="handoff", title="Junior Python Developer",
                company="Example Employer", category="Software Development", work_type="Part-Time",
                location="Rwanda", salary="$10/hour",
                description=(
                    "Flexible schedule. Please submit your CV and portfolio. "
                    "Apply at https://employer.example/apply."
                ),
                source_url="https://remotive.com/remote-jobs/software-dev/handoff",
                application_url="https://employer.example/apply", published_at="2026-11-25",
            )]

    employment_app.employment.sources = (Source(),)
    employment_app.dispatcher.handle("employment docs use")
    record = employment_app.employment.discover().records[0]
    employment_app.employment.set_disposition(record.id, "saved")
    return employment_app.employment.prepare_handoff(record.id), record.id, document_id


def test_manual_handoff_is_persistent_reviewable_and_opening_does_not_submit(employment_app, tmp_path):
    handoff, opportunity_id, document_id = _saved_handoff(employment_app, tmp_path)

    assert handoff["destination_url"] == "https://employer.example/apply"
    assert handoff["confirmed_facts"] == [{
        "id": 1, "field": "demonstrated_skill", "text": "Python", "provenance": "typed_by_user",
    }]
    assert any("portfolio or project document may be required" in item for item in handoff["missing_information"])
    assert handoff["checklist"][0]["complete"] is False
    assert len(handoff["available_documents"]) == 1

    selected = employment_app.dispatcher.handle(
        f"employment handoff documents {opportunity_id} {document_id}"
    )
    assert selected.ok
    assert selected.data["selected_documents"][0]["content_sha256"]

    opened = employment_app.dispatcher.handle(f"employment handoff open {opportunity_id}")
    assert opened.ok and "does not submit" in opened.message
    assert employment_app.employment.get_opportunity(opportunity_id).application_status == "not_started"
    assert employment_app.employment.get_handoff(opportunity_id)["state"] == "destination_opened"

    premature = employment_app.dispatcher.handle(
        f"employment handoff outcome {opportunity_id} submitted"
    )
    assert not premature.ok and "steps 1-6" in premature.message
    for step in range(1, 7):
        assert employment_app.dispatcher.handle(
            f"employment handoff check {opportunity_id} {step} done"
        ).ok
    reported = employment_app.dispatcher.handle(
        f"employment handoff outcome {opportunity_id} submitted"
    )

    assert reported.ok and "Avite did not submit" in reported.message
    assert employment_app.employment.get_opportunity(opportunity_id).application_status == "submitted"
    history = employment_app.employment.handoff_history(opportunity_id)
    assert len(history) >= 9
    assert history[-1]["snapshot"]["state"] == "submitted"
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        employment_app.db.execute("DELETE FROM employment_handoff_history")


def test_handoff_refresh_marks_changed_profile_stale_and_resets_progress(employment_app, tmp_path):
    handoff, opportunity_id, _document_id = _saved_handoff(employment_app, tmp_path)
    employment_app.employment.set_handoff_checklist(opportunity_id, 1, True)
    employment_app.employment.add_profile_entry("work_preference", "Part-time evenings")

    stale = employment_app.employment.get_handoff(opportunity_id)
    assert stale["stale"]
    rejected = employment_app.dispatcher.handle(
        f"employment handoff outcome {opportunity_id} submitted"
    )
    assert not rejected.ok and "stale" in rejected.message

    refreshed = employment_app.employment.prepare_handoff(opportunity_id)

    assert not refreshed["stale"]
    assert refreshed["revision"] > handoff["revision"]
    assert not refreshed["checklist"][0]["complete"]
    assert len(employment_app.employment.handoff_history(opportunity_id)) == refreshed["revision"]


def test_interrupted_handoff_progress_update_rolls_back_both_state_and_history(employment_app, tmp_path):
    handoff, opportunity_id, _document_id = _saved_handoff(employment_app, tmp_path)
    history_count = len(employment_app.employment.handoff_history(opportunity_id))
    employment_app.db.execute(
        "CREATE TRIGGER fail_handoff_history BEFORE INSERT ON employment_handoff_history "
        "BEGIN SELECT RAISE(ABORT, 'forced handoff history failure'); END"
    )

    with pytest.raises(sqlite3.IntegrityError, match="forced handoff history failure"):
        employment_app.employment.set_handoff_checklist(opportunity_id, 1, True)

    unchanged = employment_app.employment.get_handoff(opportunity_id)
    assert unchanged["revision"] == handoff["revision"]
    assert not unchanged["checklist"][0]["complete"]
    assert len(employment_app.employment.handoff_history(opportunity_id)) == history_count
    employment_app.db.execute("DROP TRIGGER fail_handoff_history")


def test_database_backup_restores_document_bytes_and_handoff_history(employment_app, tmp_path):
    handoff, opportunity_id, document_id = _saved_handoff(employment_app, tmp_path)
    employment_app.employment.set_handoff_checklist(opportunity_id, 1, True)
    backup = employment_app.backups.create()
    employment_app.employment.set_handoff_checklist(opportunity_id, 2, True)

    employment_app.backups.restore(backup.id)

    restored = employment_app.employment.get_handoff(opportunity_id)
    document = employment_app.employment.list_documents()[0]
    content = employment_app.db.execute(
        "SELECT content, content_sha256 FROM employment_document_contents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    assert restored["revision"] == handoff["revision"] + 1
    assert restored["checklist"][0]["complete"]
    assert not restored["checklist"][1]["complete"]
    assert bytes(content["content"]) == b"Python project portfolio"
    assert content["content_sha256"] == document["content_sha256"]


def test_duplicate_detection_uses_employer_identity_and_avoids_unknown_employer_collisions(employment_app):
    def listing(source, external_id, company, location="Worldwide"):
        return OpportunityListing(
            source_id=source, external_id=external_id, title="Software Engineer",
            company=company, category="Software Development", work_type="Contract",
            location=location, salary="$10/hour", description="Python. Flexible schedule.",
            source_url=f"https://{source}.example/jobs/{external_id}", application_url=None,
            published_at="2026-11-25",
        )

    original = employment_app.employment._store_listing(listing("remotive", "one", "Acme Ltd"))
    duplicate = employment_app.employment._store_listing(listing("jobicy", "two", "Acme Ltd"))
    other_employer = employment_app.employment._store_listing(listing("jobicy", "three", "Beta Ltd"))
    unknown_a = employment_app.employment._store_listing(
        listing("remotive", "unknown-a", "Employer not specified")
    )
    unknown_b = employment_app.employment._store_listing(
        listing("jobicy", "unknown-b", "Employer not specified")
    )

    assert employment_app.db.execute(
        "SELECT duplicate_of FROM employment_opportunities WHERE id = ?", (original,)
    ).fetchone()[0] is None
    assert employment_app.db.execute(
        "SELECT duplicate_of FROM employment_opportunities WHERE id = ?", (duplicate,)
    ).fetchone()[0] == original
    assert employment_app.db.execute(
        "SELECT duplicate_of FROM employment_opportunities WHERE id = ?", (other_employer,)
    ).fetchone()[0] is None
    assert employment_app.db.execute(
        "SELECT duplicate_of FROM employment_opportunities WHERE id = ?", (unknown_a,)
    ).fetchone()[0] is None
    assert employment_app.db.execute(
        "SELECT duplicate_of FROM employment_opportunities WHERE id = ?", (unknown_b,)
    ).fetchone()[0] is None


def test_manual_evaluation_benchmark_reports_dimension_accuracy(employment_app):
    dataset_path = Path(__file__).parents[1] / "evaluation" / "employment" / "scenarios.json"
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    assert dataset["dataset_type"] == "synthetic_manually_labelled"
    preferences = employment_app.employment.preferences()[0]
    dimensions = ("location", "compensation", "schedule", "technical_role", "experience_suitability")
    total = correct = false_eligible = missed_eligible = eligible_cases = ineligible_cases = 0
    unclear_cases = correctly_unclear_cases = 0

    for case in dataset["cases"]:
        evaluation = employment_app.employment._evaluate(
            OpportunityListing(
                source_id="remotive",
                external_id=case["id"],
                title=case["title"],
                company="Benchmark Employer",
                category=case["category"],
                work_type=case["work_type"],
                location=case["location"],
                salary=case["salary"],
                description=case["description"],
                source_url=f"https://remotive.com/remote-jobs/benchmark/{case['id']}",
                application_url=None,
                published_at="2026-11-25",
            ),
            preferences,
            case.get("profile_entries", []),
            [],
            [],
        )
        for dimension in dimensions:
            if dimension not in case["expected"]:
                continue
            total += 1
            expected = case["expected"][dimension]
            actual = evaluation.criteria[dimension]
            correct += actual == expected
            if dimension == "location":
                if expected == "eligible":
                    eligible_cases += 1
                    missed_eligible += actual != "eligible"
                elif expected == "ineligible":
                    ineligible_cases += 1
                    false_eligible += actual == "eligible"
                else:
                    unclear_cases += 1
                    correctly_unclear_cases += actual == "unclear"
        for dimension in ("compensation_type",):
            if dimension in case["expected"]:
                assert evaluation.criteria[dimension] == case["expected"][dimension], case["id"]

    assert len(dataset["cases"]) == 29
    assert total == 145
    assert correct == total
    assert eligible_cases > 0 and ineligible_cases > 0
    assert false_eligible == 0
    assert missed_eligible == 0
    assert unclear_cases > 0 and correctly_unclear_cases == unclear_cases


def test_usage_cap_caches_results_and_does_not_fetch_more_than_four_times_per_day(employment_app):
    _choose_profile_only(employment_app)
    service = employment_app.employment
    source = service.sources[0]
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    clock = [now]
    service.clock = lambda: clock[0]
    for index in range(4):
        assert service._source_attempt(source)[0]
        if index < 3:
            clock[0] += timedelta(seconds=source.min_interval_seconds + 1)
    clock[0] += timedelta(hours=2)
    allowed, reason = service._source_attempt(source)
    assert not allowed
    assert "daily request limit" in reason
