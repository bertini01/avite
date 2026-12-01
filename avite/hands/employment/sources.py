from __future__ import annotations

import json
import math
import re
from decimal import Decimal, InvalidOperation
from html import unescape
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urlsplit

from avite.errors import AviteError
from avite.hands.employment.models import OpportunityListing
from avite.hands.research.extract import extract_builtin
from avite.hands.research.fetch import Fetcher
from avite.security.validation import normalize_web_url

REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs?category=software-dev&limit=100"
REMOTIVE_MIN_INTERVAL_SECONDS = 6 * 60 * 60
REMOTIVE_MAX_REQUESTS_PER_DAY = 4
REMOTIVE_HOSTS = frozenset({"remotive.com"})
JOBICY_API_URL = "https://jobicy.com/api/jobs?count=25&industry=engineering,data-science"
JOBICY_STATUS_URL = "https://jobicy.com/api/jobs/status"
JOBICY_MIN_INTERVAL_SECONDS = 6 * 60 * 60
JOBICY_MAX_REQUESTS_PER_DAY = 4
JOBICY_HOSTS = frozenset({"jobicy.com"})
TECHNICAL_CATEGORIES = frozenset({
    "software development", "information technology", "data and analytics",
    "software engineering", "data science & analytics",
})
SOURCE_NAMES = {"remotive": "Remotive", "jobicy": "Jobicy"}


class EmploymentSourceError(Exception):
    """A permitted source could not produce a usable result."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _api_failure(provider: str, outcome: str, http_status: int | None, retry_after: float | None) -> str:
    details = [f"{provider} API request failed ({outcome})"]
    if http_status is not None:
        details.append(f"HTTP {http_status}")
    if retry_after is not None and retry_after > 0:
        details.append(f"provider requested a {retry_after:g}-second delay")
    return "; ".join(details) + "."


class EmploymentSource(Protocol):
    source_id: str
    display_name: str
    min_interval_seconds: int
    max_requests_per_day: int

    def fetch(self) -> list[OpportunityListing]: ...


class _ApplicationLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._href: str | None = None
        self._parts: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            self._href = dict(attrs).get("href")
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            self.links.append((self._href, " ".join(" ".join(self._parts).split())))
            self._href = None
            self._parts = []


def _text(value: object, limit: int = 500) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = " ".join("".join(ch for ch in value if ch >= " " or ch in "\t\n\r").split())
    return cleaned[:limit]


def _jobicy_salary(job: dict) -> str:
    provided = _text(job.get("jobSalary"), 300)
    if provided:
        return provided

    def amount(value: object) -> str | None:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return None
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            return None
        if not number.is_finite() or number <= 0 or not math.isfinite(float(number)):
            return None
        return f"{number:,.0f}" if number == number.to_integral_value() else f"{number:,.2f}".rstrip("0").rstrip(".")

    minimum = amount(job.get("salaryMin"))
    maximum = amount(job.get("salaryMax"))
    if minimum is None and maximum is None:
        return ""
    currency = _text(job.get("salaryCurrency"), 20)
    period = _text(job.get("salaryPeriod"), 40)
    prefix = f"{currency} " if currency else "Salary: "
    if minimum is not None and maximum is not None:
        result = f"{prefix}{minimum}–{maximum}"
    else:
        result = f"{prefix}{minimum or maximum}"
    return f"{result} {period}".strip()


def _remotive_url(value: object) -> str:
    if not isinstance(value, str):
        raise EmploymentSourceError("Remotive returned a listing without a valid URL.")
    try:
        url = normalize_web_url(value)
    except AviteError as exc:
        raise EmploymentSourceError("Remotive returned a listing without a valid URL.") from exc
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in REMOTIVE_HOSTS:
        raise EmploymentSourceError("Remotive returned a listing URL outside its own HTTPS site.")
    return url


def _jobicy_url(value: object) -> str:
    if not isinstance(value, str):
        raise EmploymentSourceError("Jobicy returned a listing without a valid URL.")
    try:
        url = normalize_web_url(value)
    except AviteError as exc:
        raise EmploymentSourceError("Jobicy returned a listing without a valid URL.") from exc
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in JOBICY_HOSTS or not parts.path.startswith("/jobs/"):
        raise EmploymentSourceError("Jobicy returned a listing URL outside its own HTTPS job pages.")
    return url


def _application_url(html: str) -> str | None:
    parser = _ApplicationLinkParser()
    parser.feed(html)
    parser.close()
    for href, label in parser.links:
        if not href or not re.search(r"\bapply\b|application", f"{label} {href}", re.I):
            continue
        try:
            url = normalize_web_url(href)
        except AviteError:
            continue
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme == "https" and host and host not in REMOTIVE_HOSTS and not host.endswith(".remotive.com"):
            return url
    return None


def _description(value: object) -> tuple[str, str | None]:
    if not isinstance(value, str):
        return "", None
    value = unescape(value)
    application_url = _application_url(value)
    if "<" in value and ">" in value:
        extracted = extract_builtin(value).text
    else:
        extracted = " ".join(value.split())
    return extracted[:40_000], application_url


class RemotiveSource:
    source_id = "remotive"
    display_name = "Remotive"
    min_interval_seconds = REMOTIVE_MIN_INTERVAL_SECONDS
    max_requests_per_day = REMOTIVE_MAX_REQUESTS_PER_DAY

    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher

    def fetch(self) -> list[OpportunityListing]:
        result = self.fetcher.fetch_api(
            REMOTIVE_API_URL,
            allowed_hosts=REMOTIVE_HOSTS,
            min_interval=self.min_interval_seconds,
            max_bytes=2_000_000,
            user_agent="Avite local employment discovery",
        )
        if not result.ok:
            raise EmploymentSourceError(_api_failure(
                "Remotive", result.outcome.value, result.http_status, result.retry_after,
            ), retry_after=result.retry_after)
        try:
            payload = json.loads(result.text or "")
        except (json.JSONDecodeError, TypeError):
            raise EmploymentSourceError("Remotive returned invalid JSON.") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise EmploymentSourceError("Remotive returned an unexpected response.")

        listings: list[OpportunityListing] = []
        for job in payload["jobs"]:
            if not isinstance(job, dict):
                continue
            external_id = str(job.get("id", "")).strip()
            title = _text(job.get("title"), 300)
            if not external_id or not title:
                continue
            category = _text(job.get("category"), 120)
            if category.casefold() not in TECHNICAL_CATEGORIES:
                continue
            try:
                source_url = _remotive_url(job.get("url"))
            except EmploymentSourceError:
                continue
            raw_description = job.get("description", "")
            description, application_url = _description(raw_description)
            raw_tags = job.get("tags", [])
            tags = tuple(_text(tag, 80) for tag in raw_tags[:30] if isinstance(tag, str)) \
                if isinstance(raw_tags, list) else ()
            listings.append(OpportunityListing(
                source_id=self.source_id,
                external_id=external_id[:100],
                title=title,
                company=_text(job.get("company_name"), 200) or "Employer not specified",
                category=category,
                work_type=_text(job.get("job_type"), 80),
                location=_text(job.get("candidate_required_location"), 500),
                salary=_text(job.get("salary"), 300),
                description=description,
                source_url=source_url,
                application_url=application_url,
                published_at=_text(job.get("publication_date"), 80),
                tags=tags,
            ))
        if not listings:
            raise EmploymentSourceError("Remotive returned no usable software, IT or data/analytics listings.")
        return listings


class JobicySource:
    source_id = "jobicy"
    display_name = "Jobicy"
    min_interval_seconds = JOBICY_MIN_INTERVAL_SECONDS
    max_requests_per_day = JOBICY_MAX_REQUESTS_PER_DAY

    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher

    def _request_json(self, url: str) -> dict:
        result = self.fetcher.fetch_api(
            url,
            allowed_hosts=JOBICY_HOSTS,
            min_interval=self.min_interval_seconds,
            max_bytes=2_000_000,
            user_agent="Avite local employment discovery",
        )
        if not result.ok:
            raise EmploymentSourceError(_api_failure(
                "Jobicy", result.outcome.value, result.http_status, result.retry_after,
            ), retry_after=result.retry_after)
        try:
            payload = json.loads(result.text or "")
        except (json.JSONDecodeError, TypeError):
            raise EmploymentSourceError("Jobicy returned invalid JSON.") from None
        if not isinstance(payload, dict):
            raise EmploymentSourceError("Jobicy returned an unexpected response.")
        return payload

    def fetch(self) -> list[OpportunityListing]:
        payload = self._request_json(JOBICY_API_URL)
        jobs = payload.get("jobs")
        if not isinstance(jobs, list):
            raise EmploymentSourceError("Jobicy returned an unexpected jobs response.")

        listings: list[OpportunityListing] = []
        for job in jobs:
            if not isinstance(job, dict):
                continue
            external_id = str(job.get("id", "")).strip()
            title = _text(job.get("jobTitle"), 300)
            if not external_id or not external_id.isdigit() or not title:
                continue
            raw_industries = job.get("jobIndustry", [])
            industries = tuple(_text(item, 120) for item in raw_industries if isinstance(item, str)) \
                if isinstance(raw_industries, list) else ()
            category = ", ".join(industries)
            if not any(item.casefold() in TECHNICAL_CATEGORIES for item in industries):
                continue
            try:
                source_url = _jobicy_url(job.get("url"))
            except EmploymentSourceError:
                continue
            raw_types = job.get("jobType", [])
            work_types = tuple(_text(item, 80) for item in raw_types if isinstance(item, str)) \
                if isinstance(raw_types, list) else ()
            raw_description = job.get("jobDescription") or job.get("jobExcerpt") or ""
            description, application_url = _description(raw_description)
            tags = tuple(_text(item, 80) for item in industries)
            listings.append(OpportunityListing(
                source_id=self.source_id,
                external_id=external_id,
                title=title,
                company=_text(job.get("companyName"), 200) or "Employer not specified",
                category=category,
                work_type=", ".join(work_types),
                location=_text(job.get("jobGeo"), 500),
                salary=_jobicy_salary(job),
                description=description,
                source_url=source_url,
                application_url=application_url,
                published_at=_text(job.get("jobPublishedAt") or job.get("jobPostedAt") or job.get("pubDate"), 80),
                tags=tags,
                expires_at=_text(job.get("expiryDate"), 80),
                seniority=_text(job.get("jobLevel"), 120),
            ))
        if not listings:
            raise EmploymentSourceError("Jobicy returned no usable software-engineering or data-science listings.")
        return listings

    def check_status(self, external_id: str) -> str:
        if not external_id.isdigit():
            raise EmploymentSourceError("Jobicy status checks require a numeric listing ID.")
        payload = self._request_json(f"{JOBICY_STATUS_URL}?ids={external_id}")
        jobs = payload.get("jobs")
        if isinstance(jobs, list):
            for item in jobs:
                if isinstance(item, dict) and str(item.get("id")) == external_id:
                    value = item.get("status")
                    return value if value in {"active", "closed", "unknown"} else "unknown"
        return "unknown"
