"""Multi-query audit: can a user's answers be combined to count a small group?

Comparing answers in pairs misses combinations. "43 on metformin", "20 of them under 41" and
"20 of them aged 41 to 70" are far apart in pairs, but 43 - 20 - 20 = 3 people over 70.

How it works
1. Patients who are in exactly the same answered cohorts are indistinguishable. Call each such
   group a block. Every answer is then an equation: the sizes of some blocks add up to a count.
2. By adding and subtracting answers, a user can work out a group's size exactly when that group's
   0/1 vector over the blocks is a linear combination of the equations.
3. A group of fewer than k people cannot contain a block of k or more. So we first eliminate the
   large blocks. The equations left over only talk about small blocks, and every small group
   that can be worked out is a combination of them.
4. Each leftover equation has a "pivot" block that no other leftover equation mentions, so a 0/1
   combination either uses an equation once or not at all. We discard equations that can never fit,
   then start from each remaining one and add only equations that could repair what is wrong so far.

This is exact for adding and subtracting (tests compare it with brute force). It does not cover
reasoning with inequalities, outside knowledge, or several users pooling their answers.
Arithmetic is done modulo a large prime, which keeps it exact and fast without fractions.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Hashable, Iterable, Sequence

PRIME = (1 << 61) - 1
MAX_WORK = 300_000        # block updates, well under a second on a laptop; others wait while this runs


class AuditLimit(Exception):
    """The search was cut short, so nothing is proven. Callers must refuse."""


def isolates_small_group(cohorts: Sequence[Iterable[Hashable]], k: int) -> bool:
    """True if adding and subtracting these cohorts' sizes gives the size of a group of 1 to k-1 people.

    Raises AuditLimit if that cannot be settled in reasonable time. The search is hard in the worst
    case; in practice it takes dozens of answers spread over unrelated topics to get there.
    """
    signature: Counter = Counter()
    for i, cohort in enumerate(cohorts):
        for person in cohort:
            signature[person] |= 1 << i
    blocks = Counter(signature.values())
    small = [s for s, size in blocks.items() if size < k]
    if not small:
        return False
    large = [s for s, size in blocks.items() if size >= k]
    n = len(cohorts)

    # Step 3. The identity columns record which answers each leftover row is made of, so the small
    # blocks (often thousands) are only looked at if something is left over.
    rows = [[(s >> i) & 1 for s in large] + [int(i == j) for j in range(n)] for i in range(n)]
    _, rest = _eliminate(rows, len(large), reduce=False)
    leftover = [[sum(w for i, w in enumerate(row[len(large):]) if (s >> i) & 1) % PRIME for s in small] for row in rest]

    equations, _ = _eliminate(leftover, len(small), reduce=True)
    return _has_small_combination(equations, [blocks[s] for s in small], k)


def _eliminate(rows: list[list[int]], columns: int, reduce: bool) -> tuple[list[list[int]], list[list[int]]]:
    """Gaussian elimination on the first columns. Returns (rows with a pivot, rows that became zero there).

    With reduce=True each pivot column is also cleared from the other pivot rows.
    """
    done: list[list[int]] = []
    rest = list(rows)
    for col in range(columns):
        at = next((i for i, row in enumerate(rest) if row[col]), None)
        if at is None:
            continue
        pivot = rest.pop(at)
        inverse = pow(pivot[col], -1, PRIME)
        pivot = [v * inverse % PRIME for v in pivot]
        rest = [_clear(row, pivot, col) for row in rest]
        if reduce:
            done = [_clear(row, pivot, col) for row in done]
        done.append(pivot)
        if not rest:
            break
    return done, rest


def _clear(row: list[int], pivot: list[int], col: int) -> list[int]:
    factor = row[col]
    return [(v - factor * p) % PRIME for v, p in zip(row, pivot)] if factor else row


def _has_small_combination(equations: list[list[int]], sizes: list[int], k: int) -> bool:
    """Is some sum of whole equations 0/1 on every block, covering 1 to k-1 people?"""
    equations = _usable(equations, sizes, k)
    columns = _merge(equations, sizes)
    people = list(columns.values())
    mentions = [{i for i, v in enumerate(column) if v} for column in columns]
    rows = [{c: column[i] for c, column in enumerate(columns) if column[i]} for i in range(len(equations))]
    # People in blocks only this equation mentions: once it is used, they are in the group for good.
    own = [sum(people[c] for c in row if len(mentions[c]) == 1) for row in rows]

    work = 0
    # (sum so far, equations that may still be added, people in the group for good)
    stack = [(row, frozenset(range(i + 1, len(rows))), own[i]) for i, row in enumerate(rows)]
    while stack:
        total, free, fixed = stack.pop()
        if fixed >= k:
            continue
        work += len(total)
        if work > MAX_WORK:
            raise AuditLimit
        broken = [c for c, v in total.items() if v != 1]
        if broken:      # one of the equations mentioning a broken block has to be added
            options = min((mentions[c] & free for c in broken), key=len)
        elif sum(people[c] for c in total) < k:
            return True
        else:           # too many people: something has to cancel one of these blocks
            options = frozenset().union(*(mentions[c] for c in total)) & free
        for j in options:
            free = free - {j}
            stack.append((_add(total, rows[j]), free, fixed + own[j]))
    return False


def _add(a: dict[int, int], b: dict[int, int]) -> dict[int, int]:
    total = dict(a)
    for c, v in b.items():
        total[c] = (total.get(c, 0) + v) % PRIME
        if not total[c]:
            del total[c]
    return total


def _merge(equations: list[list[int]], sizes: list[int]) -> Counter:
    """{column: people}. Blocks that appear identically in every equation behave as one."""
    columns: Counter = Counter()
    for column, size in zip(zip(*equations), sizes):
        if any(column):
            columns[column] += size
    return columns


def _usable(equations: list[list[int]], sizes: list[int], k: int) -> list[list[int]]:
    """Drop equations that can never take part: nothing can cancel the blocks only they mention."""
    while equations:
        own = [0] * len(equations)
        hopeless = set()
        for column, people in _merge(equations, sizes).items():
            mentions = [i for i, v in enumerate(column) if v]
            if len(mentions) == 1:
                i = mentions[0]
                own[i] += people
                if column[i] != 1 or own[i] >= k:
                    hopeless.add(i)
        if not hopeless:
            break
        equations = [row for i, row in enumerate(equations) if i not in hopeless]
    return equations
