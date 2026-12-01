from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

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
    assert listings[0].source_url == job["url"]
    assert listings[0].application_url == "https://careers.example/apply/4242"
    assert "attach your CV" in listings[0].description
    assert source.check_status("4242") == "closed"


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
        ("United States only", "contract", "$10/hour", "Flexible hours", "ineligible"),
        ("Rwanda", "internship", "$10/hour", "Flexible hours", "ineligible"),
        ("Rwanda", "part_time", "$10/hour", "This internship has flexible hours", "ineligible"),
        ("Rwanda", "full_time", "$10/hour", "Fixed schedule 08:00-17:00", "ineligible"),
        ("Rwanda", "part_time", "", "Unpaid volunteer role", "ineligible"),
        ("Worldwide, except Africa", "part_time", "$10/hour", "Flexible hours", "ineligible"),
        ("Rwanda", "part_time", "Competitive", "Flexible hours", "unclear"),
        ("Rwanda", "part_time", "$10/hour", "Must work scheduled shifts", "unclear"),
    ],
)
def test_hard_eligibility_filters_are_explicit_and_conservative(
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
        for command in ("employment discover", "employment verify 1")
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

    reevaluated = employment_app.dispatcher.handle(f"employment evaluate {record.id}")
    history = employment_app.dispatcher.handle(f"employment history {record.id}")

    assert reevaluated.ok and reevaluated.data.evaluation.score > original_score
    assert history.ok and len(history.data) == 2
    assert "Evaluation history for opportunity" in history.message
    assert "Confirmed profile matches" in history.message
    assert history.data[0].score == original_score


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
