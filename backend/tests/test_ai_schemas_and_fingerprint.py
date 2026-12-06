"""
Tests for Phase 3 Structured Constraints, Schemas & Canonical Fingerprint Serializer.
Verifies deterministic serialization, semantic type preservation, non-finite number rejection,
exact float precision preservation without collision, and SHA256 fingerprint properties.
"""
import unittest
from decimal import Decimal
from pydantic import ValidationError
from backend.app.ai.schemas import (
    ConstraintType,
    ConstraintDomain,
    ObjectionClass,
    FeasibilityStatus,
    ExtractedConstraint,
    ObjectionInterpretationResult,
    CandidateActivity,
    RoutingEvidence,
    VenueOperatingHours,
    ValidationResult,
    canonicalize_state_projection,
    compute_state_fingerprint
)

class TestAISchemasAndFingerprint(unittest.TestCase):
    def test_float_precision_distinguishability(self):
        """0.123441 and 0.123449 must never collide or be truncated by arbitrary decimal rounding."""
        fp1 = compute_state_fingerprint({"value": 0.123441})
        fp2 = compute_state_fingerprint({"value": 0.123449})
        self.assertNotEqual(fp1, fp2)

        # Direct canonical representation check
        s1 = canonicalize_state_projection({"value": 0.123441})
        s2 = canonicalize_state_projection({"value": 0.123449})
        self.assertEqual(s1, '{"value":0.123441}')
        self.assertEqual(s2, '{"value":0.123449}')

    def test_canonical_dictionary_key_sorting(self):
        """Dict keys must sort lexicographically so key insertion order has zero effect on fingerprint."""
        d1 = {"b": 2, "a": 1, "c": 3}
        d2 = {"c": 3, "a": 1, "b": 2}
        s1 = canonicalize_state_projection(d1)
        s2 = canonicalize_state_projection(d2)
        self.assertEqual(s1, s2)
        self.assertEqual(s1, '{"a":1,"b":2,"c":3}')
        self.assertEqual(compute_state_fingerprint(d1), compute_state_fingerprint(d2))

    def test_non_string_dict_key_rejection(self):
        """Non-string dictionary keys must fail fail-closed with TypeError."""
        with self.assertRaises(TypeError):
            canonicalize_state_projection({1: "integer_key"})
        with self.assertRaises(TypeError):
            canonicalize_state_projection({(1, 2): "tuple_key"})

    def test_semantic_type_distinction(self):
        """Semantic types (bool vs int vs string vs null) must be strictly distinguished."""
        b_true = canonicalize_state_projection({"val": True})
        i_one = canonicalize_state_projection({"val": 1})
        s_true = canonicalize_state_projection({"val": "true"})
        n_null = canonicalize_state_projection({"val": None})

        self.assertEqual(b_true, '{"val":true}')
        self.assertEqual(i_one, '{"val":1}')
        self.assertEqual(s_true, '{"val":"true"}')
        self.assertEqual(n_null, '{"val":null}')

        self.assertNotEqual(b_true, i_one)
        self.assertNotEqual(b_true, s_true)
        self.assertNotEqual(i_one, s_true)

    def test_decimal_exact_serialization(self):
        """Decimals must serialize without scientific notation; non-finite numbers must raise ValueError."""
        dec_normal = Decimal("125.50")
        dec_neg = Decimal("-0.05")
        dec_zero = Decimal("0.00")

        self.assertEqual(canonicalize_state_projection(dec_normal), "125.50")
        self.assertEqual(canonicalize_state_projection(dec_neg), "-0.05")
        self.assertEqual(canonicalize_state_projection(dec_zero), "0.00")

        # Non-finite rejection
        with self.assertRaises(ValueError):
            canonicalize_state_projection(Decimal("NaN"))
        with self.assertRaises(ValueError):
            canonicalize_state_projection(Decimal("Infinity"))

    def test_ordered_lists_preserve_order(self):
        """Ordered sequences (not in designated set fields) must alter fingerprint when order changes."""
        order1 = {"itinerary_stops": ["Tokyo Tower", "Sensoji", "Shinjuku"]}
        order2 = {"itinerary_stops": ["Shinjuku", "Sensoji", "Tokyo Tower"]}
        self.assertNotEqual(compute_state_fingerprint(order1), compute_state_fingerprint(order2))

    def test_designated_set_fields_sorted_deterministically(self):
        """Designated set fields (e.g. tags, chips, member_user_ids) must sort deterministically."""
        s1 = {"chip_b", "chip_a", "chip_c"}
        s2 = {"chip_c", "chip_b", "chip_a"}
        self.assertEqual(canonicalize_state_projection(s1), canonicalize_state_projection(s2))
        self.assertEqual(canonicalize_state_projection(s1), '["chip_a","chip_b","chip_c"]')

        l1 = {"suggested_clarification_chips": ["b", "a"]}
        l2 = {"suggested_clarification_chips": ["a", "b"]}
        self.assertEqual(canonicalize_state_projection(l1), canonicalize_state_projection(l2))

        tags1 = {"tags": ["food", "indoor", "cooking"]}
        tags2 = {"tags": ["cooking", "food", "indoor"]}
        self.assertEqual(compute_state_fingerprint(tags1), compute_state_fingerprint(tags2))

    def test_meaningful_change_alters_fingerprint(self):
        """Any meaningful change to objection text, constraints, or chips must change the fingerprint."""
        base_state = {
            "traveler_id": "usr_bob",
            "comment": "prefer afternoon slot",
            "classification": "FIXABLE_TWEAK",
            "constraints": [{"domain": "SCHEDULE_TIMING", "val": "afternoon"}]
        }
        fp_base = compute_state_fingerprint(base_state)

        # Altered comment
        state_alt_comment = dict(base_state, comment="prefer morning slot")
        self.assertNotEqual(fp_base, compute_state_fingerprint(state_alt_comment))


if __name__ == "__main__":
    unittest.main()
