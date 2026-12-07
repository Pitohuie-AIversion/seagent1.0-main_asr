"""Check that case groups are independently runnable and reproducible."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from checks import response_failures, validate_expectations
from run_suite import SUITE, SUPPLEMENTS, load_dataset, reference_statuses


class SuiteManagementTest(unittest.TestCase):
    def test_managed_cases_have_unique_ids_and_valid_expectations(self):
        paths = [SUITE / filename for filename in SUPPLEMENTS.values()]
        base, _ = load_dataset()
        groups = [base["cases"]]
        for path in paths:
            supplement, _ = load_dataset([path])
            self.assertTrue(supplement["cases"], path)
            groups.append(supplement["cases"])
        full, _ = load_dataset(paths, include_base=True)

        self.assertEqual(full["cases"], [case for group in groups for case in group])
        self.assertFalse([case_id for case_id, count in Counter(case["id"] for case in full["cases"]).items() if count > 1])
        validate_expectations(full["cases"])

    def test_original_dataset_fingerprints_are_stable(self):
        base = (SUITE / "cases.yaml").read_bytes()
        variants = SUITE / SUPPLEMENTS["variants"]

        self.assertEqual(load_dataset()[1], base)
        self.assertEqual(load_dataset([variants])[1], base + b"\0" + variants.read_bytes())

    def test_relative_audio_fixture_changes_dataset_fingerprint(self):
        with TemporaryDirectory() as temp:
            case_path = Path(temp) / "case.yaml"
            case_path.write_text("schema_version: 1\ncases:\n  - steps:\n      - audio: voice.wav\n")
            audio = case_path.parent / "voice.wav"
            audio.write_bytes(b"first fixture")
            first, fingerprint = load_dataset([case_path])
            audio.write_bytes(b"changed fixture")
            _, changed = load_dataset([case_path])

            self.assertEqual(first["cases"][0]["steps"][0]["audio"], str(audio))
            self.assertNotEqual(sha256(fingerprint).digest(), sha256(changed).digest())

    def test_case_can_assert_all_collected_fields_are_unchanged(self):
        expected = {"http": 200, "same_collected": True}
        actual = {"http": 200, "collected": {}, "missing": [], "same_collected": False}
        self.assertEqual(response_failures(expected, actual), ["same_collected expected True, got False"])
        self.assertEqual(response_failures(expected, {**actual, "same_collected": True}), [])

    def test_all_dialogue_cases_reject_a_retired_vessel_id(self):
        actual = {
            "http": 200,
            "collected": {"support_vessel": None},
            "missing": ["support_vessel"],
            "labels": {"support_vessel": "支持船编号"},
            "archived_vessel_id": True,
        }
        self.assertEqual(response_failures({"http": 200}, actual), [
            "retired support_vessel appeared in collected",
            "retired support_vessel appeared in missing",
            "retired support_vessel appeared in labels",
            "archived work order contains a support vessel ID",
        ])

    def test_interrupted_run_is_rejected_as_a_reference(self):
        source = {"dataset_sha256": "unchanged"}
        cases = [{"id": "case-01"}]
        partial = {"source": source, "complete": False, "cases": [{"id": "case-01", "status": "pass"}]}

        with self.assertRaisesRegex(ValueError, "incomplete run"):
            reference_statuses(source, cases, partial)
        self.assertEqual(reference_statuses(source, cases, {**partial, "complete": True}), {"case-01": "pass"})
