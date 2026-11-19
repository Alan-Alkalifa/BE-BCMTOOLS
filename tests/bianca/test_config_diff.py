"""Regression checks for changed fields, stable identities and list ordering."""

import unittest
from copy import deepcopy

from app.services.bianca.config_diff import parameter_changes


class ConfigDiffTests(unittest.TestCase):
    def diff(self, before, after):
        original = deepcopy((before, after))
        result = parameter_changes(before, after, "V1", "V2")
        self.assertEqual((before, after), original)
        for item in result:
            self.assertEqual(item["previous_version"], "V1")
            self.assertEqual(item["current_version"], "V2")
            self.assertEqual(item["before"], item["previous_value"])
            self.assertEqual(item["after"], item["current_value"])
        return result

    def test_only_recovery_is_reported(self):
        before = {"guides": {"recovery": "Original", "customer": "Keep", "attestation": "Keep"}}
        after = deepcopy(before)
        after["guides"]["recovery"] = "Original tes tes"
        rows = self.diff(before, after)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], ["guides", "recovery"])
        self.assertEqual(rows[0]["before"], "Original")
        self.assertEqual(rows[0]["after"], "Original tes tes")

    def test_actual_attestation_change_is_separate(self):
        rows = self.diff(
            {"guides": {"recovery": "A", "attestation": "Old", "customer": "Keep"}},
            {"guides": {"recovery": "B", "attestation": "New", "customer": "Keep"}},
        )
        self.assertEqual(
            [r["path"] for r in rows],
            [
                ["guides", "recovery"],
                ["guides", "attestation"],
            ],
        )

    def test_all_editable_lists_match_code_not_position(self):
        keys = (
            "periods",
            "suggested_mtd",
            "dependency_mtd",
            "percentages",
            "upstream_capacity",
            "downstream_capacity",
            "expected_support_capacity",
            "generic_values",
            "yes_no",
            "system_usage",
            "alt_site_strategies",
            "frequencies",
        )
        for key in keys:
            with self.subTest(key=key):
                before = {
                    key: [
                        {"code": "A", "label": "Old", "active": True},
                        {"code": "B", "label": "Keep", "active": True},
                    ]
                }
                after = deepcopy(before)
                after[key][0]["label"] = "New"
                rows = self.diff(before, after)
                self.assertEqual([r["path"] for r in rows], [[key, "A", "label"]])

    def test_other_nested_sections_report_only_changed_field(self):
        cases = [
            ("staff_grades", "code", "staff_manager", "max_level", 9, 10),
            ("signoff_steps", "code", "bcm_head", "user_id", None, 8),
            ("expected_mtd", "value", "4 hours", "category", "Important", "Business Critical"),
            ("financial_bands", "code", "high", "description", "Old band", "New band"),
            ("impact_matrix", "score", 3, "customer", "Old guide", "New guide"),
        ]
        for part, identity, code, field, old, new in cases:
            with self.subTest(part=part):
                before = {part: [{identity: code, field: old, "unchanged": "Keep"}]}
                after = {part: [{identity: code, field: new, "unchanged": "Keep"}]}
                rows = self.diff(before, after)
                self.assertEqual([r["path"] for r in rows], [[part, str(code), field]])
                self.assertEqual(rows[0]["change"], "changed")

    def test_addition_does_not_report_other_items_shifted_by_insertion(self):
        rows = self.diff(
            {"staff_grades": [{"code": "A"}, {"code": "B"}]},
            {"staff_grades": [{"code": "NEW", "label": "New"}, {"code": "A"}, {"code": "B"}]},
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], ["staff_grades", "NEW"])
        self.assertEqual(rows[0]["change"], "added")

    def test_removal_does_not_report_other_items(self):
        rows = self.diff(
            {"frequencies": [{"code": "A"}, {"code": "B"}, {"code": "C"}]},
            {"frequencies": [{"code": "A"}, {"code": "C"}]},
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], ["frequencies", "B"])
        self.assertEqual(rows[0]["change"], "removed")

    def test_reorder_reports_order_only(self):
        rows = self.diff(
            {"signoff_steps": [{"code": "A"}, {"code": "B"}, {"code": "C"}]},
            {"signoff_steps": [{"code": "B"}, {"code": "A"}, {"code": "C"}]},
        )
        self.assertEqual(
            [r["path"] for r in rows],
            [
                ["signoff_steps", "B", "@order"],
                ["signoff_steps", "A", "@order"],
            ],
        )
        self.assertEqual([(r["before"], r["after"]) for r in rows], [(2, 1), (1, 2)])

    def test_edit_and_reorder_are_independent(self):
        rows = self.diff(
            {"rows": [{"code": "A", "label": "Old"}, {"code": "B", "label": "Keep"}]},
            {"rows": [{"code": "B", "label": "Keep"}, {"code": "A", "label": "New"}]},
        )
        self.assertEqual(
            [r["path"] for r in rows],
            [
                ["rows", "A", "label"],
                ["rows", "B", "@order"],
                ["rows", "A", "@order"],
            ],
        )

    def test_numeric_choices_report_only_added_or_removed_score(self):
        rows = self.diff({"scores": [1, 2, 3]}, {"scores": [1, 3]})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], ["scores", "2"])
        self.assertEqual(rows[0]["before"], 2)

    def test_null_false_zero_and_missing_are_distinct(self):
        rows = self.diff(
            {"a": None, "b": True, "c": 1, "d": "Remove"},
            {"a": "Assigned", "b": False, "c": 0, "e": None},
        )
        self.assertEqual(
            [r["change"] for r in rows],
            [
                "changed",
                "changed",
                "changed",
                "removed",
                "added",
            ],
        )
        self.assertEqual(rows[1]["after"], False)
        self.assertEqual(rows[2]["after"], 0)

    def test_reverted_edit_leaves_no_diff(self):
        before = {"guides": {"recovery": "Original"}, "scores": [1, 2, 3]}
        self.assertEqual(self.diff(before, deepcopy(before)), [])

    def test_dictionary_key_order_is_not_a_content_change(self):
        self.assertEqual(
            self.diff({"guides": {"a": "A", "b": "B"}}, {"guides": {"b": "B", "a": "A"}}), []
        )
