"""The multi-query audit, on its own: sets of people in, "does this isolate a small group?" out."""
import random
import unittest
from fractions import Fraction
from itertools import combinations

from copilot.audit import isolates_small_group

K = 10


def people(start, stop):
    return frozenset(range(start, stop))


def rank(rows):
    rows, r = [[Fraction(v) for v in row] for row in rows], 0
    for col in range(len(rows[0]) if rows else 0):
        pivot = next((i for i in range(r, len(rows)) if rows[i][col]), None)
        if pivot is None:
            continue
        rows[r], rows[pivot] = rows[pivot], rows[r]
        for i in range(r + 1, len(rows)):
            f = rows[i][col] / rows[r][col]
            rows[i] = [a - f * b for a, b in zip(rows[i], rows[r])]
        r += 1
    return r


def brute_force(cohorts, k):
    """Independent check: try every small union of indistinguishable groups with exact fractions."""
    atoms = {}
    for person in frozenset().union(*cohorts):
        atoms.setdefault(tuple(person in c for c in cohorts), []).append(person)
    signatures = list(atoms)
    matrix = [[int(s[i]) for s in signatures] for i in range(len(cohorts))]
    base = rank(matrix)
    small = [j for j, s in enumerate(signatures) if len(atoms[s]) < k]
    for size in range(1, len(small) + 1):
        for chosen in combinations(small, size):
            if sum(len(atoms[signatures[j]]) for j in chosen) < k:
                if rank(matrix + [[int(j in chosen) for j in range(len(signatures))]]) == base:
                    return True
    return False


class AuditTests(unittest.TestCase):
    def test_three_way_remainder(self):
        everyone, a, b = people(0, 43), people(0, 20), people(20, 40)
        self.assertTrue(isolates_small_group([everyone, a, b], K))

    def test_harmless_breakdowns_pass(self):
        everyone, a, b = people(0, 60), people(0, 20), people(20, 40)
        self.assertFalse(isolates_small_group([everyone, a, b], K))     # remainder is 20 people
        self.assertFalse(isolates_small_group([everyone], K))
        self.assertFalse(isolates_small_group([], K))

    def test_small_overlap_nobody_can_solve_for_passes(self):
        # 3 people are in both, but two totals alone do not say so
        self.assertFalse(isolates_small_group([people(0, 20), people(17, 40)], K))

    def test_small_group_split_in_two_is_still_found(self):
        # everyone - a - b = 7 people; the fourth query splits them 3 + 4 without revealing either part
        everyone, a, b = people(0, 47), people(0, 20), people(20, 40)
        overlap = people(0, 15) | people(40, 43)
        self.assertTrue(isolates_small_group([everyone, a, b, overlap], K))

    def test_five_way_remainder(self):
        parts = [people(i * 12, (i + 1) * 12) for i in range(4)]
        self.assertTrue(isolates_small_group([people(0, 49), *parts], K))

    def test_matches_brute_force(self):
        rng, seen = random.Random(7), {True: 0, False: 0}
        for _ in range(400):
            blocks, start = [], 0
            for _ in range(rng.randint(3, 6)):
                size = rng.choice([1, 2, 3, 4, 6, 9, 10, 12, 25])
                blocks.append(people(start, start + size))
                start += size
            cohorts = [frozenset().union(*rng.sample(blocks, rng.randint(1, len(blocks))))
                       for _ in range(rng.randint(2, 5))]
            expected = brute_force(cohorts, K)
            seen[expected] += 1
            self.assertEqual(isolates_small_group(cohorts, K), expected, cohorts)
        self.assertGreater(min(seen.values()), 40, f"unbalanced cases: {seen}")


if __name__ == "__main__":
    unittest.main()
