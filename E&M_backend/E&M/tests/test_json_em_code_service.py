import unittest
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi.testclient import TestClient

from json_em_code_service import app, extract_lookup_inputs_from_payload


class TestJsonEMCodeService(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_missing_categorical_values_fall_back_to_office_new_patient(self) -> None:
        for missing in [None, "", "   ", "Not_Found", "Not found", "NOT-FOUND", "null", "None", "unknown", "-"]:
            with self.subTest(missing=missing):
                payload = {
                    "facility": {"facility_type": missing},
                    "service": {"service_type": missing},
                    "patient": {"patient_type": missing},
                }
                result = extract_lookup_inputs_from_payload(payload)
                self.assertEqual(result["facility_type"], "Office or Other Outpatient Services")
                self.assertEqual(result["service_type"], "Office or Other Outpatient Visit")
                self.assertEqual(result["patient_type"], "New Patient")

    def test_absent_sections_fall_back_to_defaults(self) -> None:
        for payload in [{}, {"facility": None, "service": "x", "patient": {}}]:
            with self.subTest(payload=payload):
                result = extract_lookup_inputs_from_payload(payload)
                self.assertEqual(result["facility_type"], "Office or Other Outpatient Services")
                self.assertEqual(result["service_type"], "Office or Other Outpatient Visit")
                self.assertEqual(result["patient_type"], "New Patient")

    def test_real_categorical_values_are_kept(self) -> None:
        payload = {
            "facility": {"facility_type": " Telemedicine Services "},
            "service": {"service_type": "Synchronous Audio-Video"},
            "patient": {"patient_type": "Established Patient"},
        }
        result = extract_lookup_inputs_from_payload(payload)
        self.assertEqual(result["facility_type"], "Telemedicine Services")
        self.assertEqual(result["service_type"], "Synchronous Audio-Video")
        self.assertEqual(result["patient_type"], "Established Patient")

    def test_na_patient_type_is_not_treated_as_missing(self) -> None:
        # "N/A" is a real patient_type in the mapping CSV (EMS direction rows).
        result = extract_lookup_inputs_from_payload({"patient": {"patient_type": "N/A"}})
        self.assertEqual(result["patient_type"], "N/A")

    def test_resolve_with_not_found_patient_type_returns_new_patient_code(self) -> None:
        from json_em_code_service import resolve_codes_from_payload

        payload = {
            "facility": {"facility_type": "Not_Found"},
            "service": {"service_type": ""},
            "patient": {"patient_type": "Not_Found"},
            "physician_time_spent_with_patient": {"time_in_mins": "Not found"},
            "staff_time_spent_with_patient": {"time_in_mins": "Not found"},
        }
        result = resolve_codes_from_payload(payload)
        self.assertEqual(result["mapper_filters"]["patient_type"], "New Patient")
        self.assertTrue(result["codes"])
        self.assertTrue(all(code.startswith("9920") for code in result["codes"]), result["codes"])

    def test_both_physician_and_staff_times_are_passed_through(self) -> None:
        payload = {
            "facility": {"facility_type": "Facility A"},
            "service": {
                "service_type": "Prolonged Clinical Staff Service (Office/Outpatient, with MD supervision)"
            },
            "patient": {"patient_type": "New or Established Patient"},
            "physician_time_spent_with_patient": {"time_in_mins": 10},
            "staff_time_spent_with_patient": {"time_in_mins": 65},
        }
        result = extract_lookup_inputs_from_payload(payload)
        self.assertEqual(result["physician_time"], 10)
        self.assertEqual(result["staff_time"], 65)
        self.assertNotIn("time_value", result)

    def test_times_and_age_are_extracted(self) -> None:
        payload = {
            "facility": {"facility_type": "Facility A"},
            "service": {"service_type": "Transitional Care Management - High MDM"},
            "patient": {"patient_type": "New or Established Patient"},
            "physician_time_spent_with_patient": {"time_in_mins": 35},
            "staff_time_spent_with_patient": {"time_in_mins": 70},
            "patient_age": {"age": 6, "age_unit": "months"},
        }
        result = extract_lookup_inputs_from_payload(payload)
        self.assertEqual(result["physician_time"], 35)
        self.assertEqual(result["staff_time"], 70)
        self.assertEqual(result["patient_age"], 6)
        self.assertEqual(result["patient_age_unit"], "months")

    def test_empty_time_objects_return_none_times(self) -> None:
        payload = {
            "facility": {"facility_type": "Facility A"},
            "service": {"service_type": "Transitional Care Management - High MDM"},
            "patient": {"patient_type": "New or Established Patient"},
            "physician_time_spent_with_patient": {},
            "staff_time_spent_with_patient": {},
        }
        result = extract_lookup_inputs_from_payload(payload)
        self.assertIsNone(result["physician_time"])
        self.assertIsNone(result["staff_time"])

    def test_staff_service_with_empty_times_returns_none(self) -> None:
        payload = {
            "facility": {"facility_type": "Facility A"},
            "service": {
                "service_type": "Prolonged Clinical Staff Service (Office/Outpatient, with MD supervision)"
            },
            "patient": {"patient_type": "New or Established Patient"},
            "physician_time_spent_with_patient": {},
            "staff_time_spent_with_patient": {},
        }
        result = extract_lookup_inputs_from_payload(payload)
        self.assertIsNone(result["physician_time"])
        self.assertIsNone(result["staff_time"])

    def test_resolve_post_succeeds_when_both_time_objects_are_empty(self) -> None:
        payload = {
            "facility": {"facility_type": "Telemedicine Services"},
            "service": {"service_type": "Synchronous Audio-Video"},
            "patient": {"patient_type": "Established Patient"},
            "physician_time_spent_with_patient": {},
            "staff_time_spent_with_patient": {},
            "self_limited_minor_problem": [],
            "chronic_illness": {"life_threatening": [{"disease_evidence": ["critical"]}]},
            "acute_illness": {},
            "undiagnosed_problem": [],
        }
        with NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            handle.write(__import__("json").dumps(payload))
            json_path = Path(handle.name)
        try:
            response = self.client.post("/resolve", json={"json_path": str(json_path)})
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertIn("codes", body)
            self.assertIn("classification", body)
            self.assertIn("mapper_filters", body)
            self.assertIsNone(body["mapper_filters"]["physician_time"])
            self.assertIsNone(body["mapper_filters"]["staff_time"])
            self.assertNotIn("lookup_inputs", body)
            self.assertNotIn("count", body)
        finally:
            json_path.unlink(missing_ok=True)

    def test_resolve_endpoint_returns_payload_result(self) -> None:
        payload = {
            "facility": {"facility_type": "Telemedicine Services"},
            "service": {"service_type": "Online Digital E/M (Asynchronous)"},
            "patient": {"patient_type": "Established Patient"},
            "physician_time_spent_with_patient": {"time_in_mins": 10},
            "staff_time_spent_with_patient": {"time_in_mins": 60},
            "self_limited_minor_problem": [
                {
                    "disease_evidence": ["e1"],
                    "data_to_review": {
                        "review_of_prior_external_note": ["a"],
                        "review_of_test_result": ["b"],
                    },
                    "risk_of_morbidity": {"type": "low"},
                }
            ],
            "chronic_illness": {},
            "acute_illness": {},
            "undiagnosed_problem": [],
        }
        with NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            handle.write(__import__("json").dumps(payload))
            json_path = Path(handle.name)
        try:
            response = self.client.get("/resolve", params={"json_path": str(json_path)})
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertIn("codes", body)
            self.assertIn("classification", body)
            self.assertIn("evidences", body)
            self.assertIn("mapper_filters", body)
            self.assertNotIn("lookup_inputs", body)
            self.assertNotIn("count", body)
        finally:
            json_path.unlink(missing_ok=True)

    def test_resolve_endpoint_missing_file_returns_404(self) -> None:
        response = self.client.get("/resolve", params={"json_path": "/tmp/does-not-exist-surely.json"})
        self.assertEqual(response.status_code, 404)

    def test_resolve_post_with_json_path_in_body(self) -> None:
        payload = {
            "facility": {"facility_type": "Telemedicine Services"},
            "service": {"service_type": "Online Digital E/M (Asynchronous)"},
            "patient": {"patient_type": "Established Patient"},
            "physician_time_spent_with_patient": {"time_in_mins": 10},
            "staff_time_spent_with_patient": {"time_in_mins": 60},
            "self_limited_minor_problem": [
                {
                    "disease_evidence": ["e1"],
                    "data_to_review": {
                        "review_of_prior_external_note": ["a"],
                        "review_of_test_result": ["b"],
                    },
                    "risk_of_morbidity": {"type": "low"},
                }
            ],
            "chronic_illness": {},
            "acute_illness": {},
            "undiagnosed_problem": [],
        }
        with NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            handle.write(__import__("json").dumps(payload))
            json_path = Path(handle.name)
        try:
            response = self.client.post("/resolve", json={"json_path": str(json_path)})
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertIn("codes", body)
            self.assertIn("classification", body)
            self.assertIn("mapper_filters", body)
            self.assertNotIn("lookup_inputs", body)
            self.assertNotIn("count", body)
        finally:
            json_path.unlink(missing_ok=True)

    def test_resolve_endpoint_missing_complexity_returns_blank_complexity(self) -> None:
        payload = {
            "facility": {"facility_type": "Office or Other Outpatient Services"},
            "service": {"service_type": "Office or Other Outpatient Visit"},
            "patient": {"patient_type": "Established Patient"},
            "physician_time_spent_with_patient": {"time_in_mins": 25},
            "staff_time_spent_with_patient": {},
            "self_limited_minor_problem": [],
            "chronic_illness": {},
            "acute_illness": {},
            "undiagnosed_problem": [],
        }
        with NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            handle.write(__import__("json").dumps(payload))
            json_path = Path(handle.name)
        try:
            response = self.client.get("/resolve", params={"json_path": str(json_path)})
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["classification"]["complexity"], "")
            self.assertIn("Complexity data not found", body["classification"]["details"]["complexity"]["reason"])
        finally:
            json_path.unlink(missing_ok=True)

    def test_resolve_endpoint_returns_deduplicated_evidences(self) -> None:
        payload = {
            "facility": {"facility_type": "Telemedicine Services", "evidences": ["f1", "f1", "f2"]},
            "service": {
                "service_type": "Online Digital E/M (Asynchronous)",
                "evidences": ["s1", "s1", "s2"],
            },
            "patient": {"patient_type": "Established Patient", "evidences": ["p1", "p1"]},
            "physician_time_spent_with_patient": {"time_in_mins": 25, "evidences": ["pt1", "pt1"]},
            "staff_time_spent_with_patient": {"time_in_mins": 50, "evidences": ["st1", "st1"]},
            "self_limited_minor_problem": [
                {
                    "disease_evidence": ["d1", "d1"],
                    "data_to_review": {
                        "review_of_prior_external_note": ["r1", "r1"],
                        "review_of_test_result": ["r2"],
                    },
                    "risk_of_morbidity": {"type": "low", "risk_evidences": ["k1", "k1"]},
                }
            ],
            "chronic_illness": {
                "stable": [
                    {
                        "disease_evidence": ["d2", "d1"],
                        "data_to_review": {"order_of_test": ["r3", "r2"]},
                        "risk_of_morbidity": {"type": "moderate", "risk_evidences": ["k2", "k1"]},
                    }
                ]
            },
            "acute_illness": {},
            "undiagnosed_problem": [],
        }
        with NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            handle.write(__import__("json").dumps(payload))
            json_path = Path(handle.name)
        try:
            response = self.client.get("/resolve", params={"json_path": str(json_path)})
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(
                body["evidences"],
                {
                    "facility": ["f1", "f2"],
                    "service": ["s1", "s2"],
                    "patient": ["p1"],
                    "physician_time_spent_with_patient": ["pt1"],
                    "staff_time_spent_with_patient": ["st1"],
                    "complexity": ["d1", "d2"],
                    "data_to_review": ["r1", "r2", "r3"],
                    "risk_of_morbidity": ["k1", "k2"],
                },
            )
        finally:
            json_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
