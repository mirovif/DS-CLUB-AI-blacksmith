import unittest
from datetime import date

from softline_candidates.group_transition_experiment import fit_group_transitions, group_signals


def sale(client, week, item, group):
    return {"client_id": client, "order_week": week, "item_id": item, "product_group": group}


class GroupTransitionExperimentTest(unittest.TestCase):
    def test_training_uses_mature_directed_windows_and_unique_clients(self):
        rows = []
        for client in map(str, range(5)):
            rows.extend([
                sale(client, "2026-01-05", "anchor", "A"),
                sale(client, "2026-01-05", "same_week", "C"),
                sale(client, "2026-01-12", "target", "B"),
                sale(client, "2026-01-19", "target_variant", "B"),
                sale(client, "2026-01-12", "too_late_anchor", "D"),
                sale(client, "2026-01-12", "missing", ""),
                sale(client, "2026-01-12", "ambiguous", "E"),
                sale(client, "2026-01-19", "ambiguous", "F"),
                sale(client, "2026-03-09", "anchor", "future conflict"),
            ])
        groups, transitions, audit = fit_group_transitions(rows, date(2026, 3, 2))
        self.assertEqual(groups["anchor"], "A")
        self.assertNotIn("missing", groups)
        self.assertNotIn("ambiguous", groups)
        self.assertEqual(transitions["A"], {"B": 5, "D": 5})
        self.assertNotIn("D", transitions)
        self.assertEqual(audit, (5, 1, 1))

    def test_only_new_groups_without_any_exact_transition_receive_support(self):
        history = ("anchor_a", "anchor_b")
        groups = {"anchor_a": "A", "anchor_b": "B", "new": "C", "exact": "C",
                  "known": "A", "weak": "D"}
        transitions = {"A": {"C": 5, "D": 4}, "B": {"C": 9, "A": 12}}
        pool = ("new", "exact", "known", "weak", "unknown")
        self.assertEqual(group_signals(pool, history, groups, transitions, {"exact"}), {"new": (9, "B")})
        self.assertEqual(group_signals(pool, history + ("unknown",), groups, transitions, set()), {})
