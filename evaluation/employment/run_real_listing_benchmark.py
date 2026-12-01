from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT))

from avite.config import Settings
from avite.core.lifecycle import build_app
from avite.hands.employment.sources import JobicySource, RemotiveSource
from avite.hands.research.fetch import FetchOutcome, FetchResult


class SnapshotFetcher:
    def __init__(self, path: Path, expected_sha256: str):
        contents = path.read_bytes()
        actual_sha256 = hashlib.sha256(contents).hexdigest()
        if actual_sha256 != expected_sha256:
            raise ValueError(f"{path.name}: SHA-256 does not match the benchmark manifest.")
        self._text = contents.decode("utf-8")

    def fetch_api(self, url, *, allowed_hosts, min_interval, max_bytes, user_agent):
        return FetchResult(
            url, url, FetchOutcome.OK, "captured", content_type="application/json",
            text=self._text, bytes_read=len(self._text),
        )


class CapturedSource:
    min_interval_seconds = 0
    max_requests_per_day = 4

    def __init__(self, source_id: str, listings):
        self.source_id = source_id
        self.display_name = source_id
        self._listings = listings

    def fetch(self):
        return self._listings


def _actual_dimensions(record) -> dict[str, str]:
    evaluation = record.evaluation
    criteria = evaluation.criteria
    schedule = {"eligible": "flexible", "ineligible": "fixed"}.get(criteria["schedule"], "unresolved")
    technical = {
        "eligible": "relevant",
        "ineligible": "unrelated",
        "unclear": "unresolved",
    }[criteria["technical_role"]]
    experience = {
        "eligible": "compatible",
        "ineligible": "incompatible",
        "unclear": "unclear",
    }[criteria["experience_suitability"]]
    availability = {
        "eligible": "eligible_at_capture",
        "ineligible": "expired",
        "unclear": "unresolved",
    }[criteria["availability"]]
    duplicate_review = "possible_candidate" if record.duplicate_of is not None else "not_flagged"
    compensation_amount = (
        "disclosed" if criteria["compensation_type"] in {"salary_range", "salary_disclosed"}
        else "undisclosed" if criteria["compensation_type"] == "paid_without_amount"
        else "not_applicable"
    )
    skill_alignment = criteria.get("required_skill_alignment", "not_stated")
    if skill_alignment == "partially_confirmed":
        skill_alignment = "partial_or_unconfirmed"
    role_consistency = {
        "consistent": "consistent",
        "unclear": "unclear",
        "not_assessed": "unresolved",
    }[criteria.get("role_consistency", "not_assessed")]
    return {
        "eligibility": evaluation.eligibility,
        "compensation": criteria["compensation"],
        "compensation_amount": compensation_amount,
        "employment_type": criteria["employment_type"],
        "schedule": schedule,
        "technical_relevance": technical,
        "experience_suitability": experience,
        "seniority_suitability": criteria.get("seniority_suitability", "not_stated"),
        "availability": availability,
        "duplicate_review": duplicate_review,
        "role_consistency": role_consistency,
        "language_suitability": criteria.get("language_suitability", "not_stated"),
        "required_skill_alignment": skill_alignment,
    }


def run(snapshot_dir: Path, manifest_path: Path) -> dict:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sources = {}
    for source_id in ("remotive", "jobicy"):
        source_info = manifest["sources"][source_id]
        fetcher = SnapshotFetcher(
            snapshot_dir / source_info["snapshot_file"],
            source_info["snapshot_sha256"],
        )
        adapter = RemotiveSource(fetcher) if source_id == "remotive" else JobicySource(fetcher)
        sources[source_id] = adapter.fetch()

    with tempfile.TemporaryDirectory(prefix="avite-employment-benchmark-") as temp_dir:
        root = Path(temp_dir)
        system_root = root / "Windows"
        (system_root / "System32").mkdir(parents=True)
        for relative_path in ("System32/notepad.exe", "System32/calc.exe", "explorer.exe"):
            (system_root / relative_path).write_bytes(b"MZ")
        app = build_app(
            Settings(data_dir=root / "data", system_root=system_root),
            confirm=lambda _prompt: False,
            platform="win32",
        )
        try:
            app.dispatcher.handle("employment docs none")
            for skill in manifest["reference_candidate"]["confirmed_skills"]:
                app.employment.add_profile_entry("demonstrated_skill", skill)
            app.employment.add_profile_entry(
                "employment_experience",
                manifest["reference_candidate"]["confirmed_experience"],
            )
            app.employment.sources = (
                CapturedSource("remotive", sources["remotive"]),
                CapturedSource("jobicy", sources["jobicy"]),
            )
            records = {
                record.external_id: record
                for record in app.employment.discover().records
            }
            results = []
            dimension_totals: dict[str, list[int]] = {}
            for case in manifest["cases"]:
                record = records.get(case["external_id"])
                if record is None or record.evaluation is None:
                    raise ValueError(f"Benchmark listing {case['case_id']} was not parsed and evaluated.")
                actual = _actual_dimensions(record)
                expected = case["expected"]
                for dimension, expected_value in expected.items():
                    if dimension not in actual:
                        continue
                    totals = dimension_totals.setdefault(dimension, [0, 0])
                    totals[1] += 1
                    totals[0] += actual[dimension] == expected_value
                results.append({
                    "case_id": case["case_id"],
                    "eligibility_expected": expected["eligibility"],
                    "eligibility_actual": actual["eligibility"],
                    "suitability": record.evaluation.suitability,
                    "dimension_mismatches": {
                        dimension: {"expected": value, "actual": actual[dimension]}
                        for dimension, value in expected.items()
                        if dimension in actual and actual[dimension] != value
                    },
                })

            clear_cases = [
                row for row in results
                if row["eligibility_expected"] != "unclear"
            ]
            true_positives = sum(
                row["eligibility_expected"] == "eligible"
                and row["eligibility_actual"] == "eligible"
                for row in clear_cases
            )
            expected_eligible = sum(
                row["eligibility_expected"] == "eligible" for row in clear_cases
            )
            expected_ineligible = sum(
                row["eligibility_expected"] == "ineligible" for row in clear_cases
            )
            false_positives = sum(
                row["eligibility_expected"] == "ineligible"
                and row["eligibility_actual"] == "eligible"
                for row in clear_cases
            )
            false_negatives = sum(
                row["eligibility_expected"] == "eligible"
                and row["eligibility_actual"] == "ineligible"
                for row in clear_cases
            )
            unresolved_clear_predictions = sum(
                row["eligibility_actual"] == "unclear" for row in clear_cases
            )
            predicted_eligible = sum(
                row["eligibility_actual"] == "eligible" for row in clear_cases
            )
            return {
                "parsed_by_source": {key: len(value) for key, value in sources.items()},
                "sample_size": len(results),
                "expected_unclear_eligibility_cases": sum(
                    row["eligibility_expected"] == "unclear" for row in results
                ),
                "resolved_eligibility_cases": len(clear_cases),
                "eligibility_false_positives": false_positives,
                "eligibility_false_negatives": false_negatives,
                "eligibility_false_positive_rate": (
                    false_positives / expected_ineligible if expected_ineligible else None
                ),
                "eligibility_precision": (
                    true_positives / predicted_eligible if predicted_eligible else None
                ),
                "eligibility_recall": (
                    true_positives / expected_eligible if expected_eligible else None
                ),
                "resolved_cases_left_unclear": unresolved_clear_predictions,
                "dimension_accuracy": {
                    key: {"correct": value[0], "total": value[1]}
                    for key, value in sorted(dimension_totals.items())
                },
                "results": results,
                "notes": [
                    "Captured responses were replayed through the real source adapters; no network requests were made.",
                    "The reference candidate is synthetic and the sample is small and manually labeled.",
                    "A duplicate-review flag is only a human-review candidate, not confirmation of a duplicate.",
                ],
            }
        finally:
            app.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay captured employment listings against the benchmark.")
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path(__file__).with_name("real_listing_benchmark.json"),
    )
    args = parser.parse_args()
    print(json.dumps(run(args.snapshot_dir, args.manifest), indent=2))


if __name__ == "__main__":
    main()
