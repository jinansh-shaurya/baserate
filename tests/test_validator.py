import unittest
from baserate.validator import validate
from tests.fixtures.samples import SOURCE, VALID, INVALID_CASES

class TestValidator(unittest.TestCase):
    def test_valid_passes(self):
        r = validate(VALID, SOURCE)
        self.assertTrue(r["valid"], r["errors"])
    def test_invalid_cases_fail(self):
        for name, case in INVALID_CASES.items():
            with self.subTest(case=name):
                r = validate(case, SOURCE)
                self.assertFalse(r["valid"], f"{name} should fail")
                self.assertTrue(r["errors"])
    def test_whitespace_normalized_quote(self):
        case = {**VALID, "signals":[{**VALID["signals"][0],
            "evidence_quote":"Supply constraints continued to limit shipments\nof certain products during the quarter."}]}
        self.assertTrue(validate(case, SOURCE)["valid"])
    def test_insufficient_evidence_empty_ok(self):
        case = {**VALID, "signals":[], "overall_uncertainty":"insufficient_evidence"}
        self.assertTrue(validate(case, SOURCE)["valid"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
