"""Train and pass weekly transitions through the existing Neighbor contract."""

from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from . import Neighbor

WINDOW_WEEKS = 8
MIN_CLIENTS = 2
LIMIT = 20
WEEK = timedelta(weeks=1)
CO_PURCHASE = "co_purchase"
SEQUENTIAL_PURCHASE = "sequential_purchase"
ClientWeeks = Mapping[str, Mapping[date, set[str]]]


def count_transitions(weeks_by_client: ClientWeeks, cutoff: date, windows: tuple[int, ...]):
    """Count unique clients per directed pair using one mature anchor per client and item."""
    last_mature_week = cutoff - WINDOW_WEEKS * WEEK
    transitions = {window: defaultdict(Counter) for window in windows}
    mature_anchors = Counter()
    for weeks in weeks_by_client.values():
        used_anchors = set()
        for week in sorted(weeks):
            if week > last_mature_week:
                break
            anchors = weeks[week] - used_anchors
            if not anchors:
                continue
            used_anchors.update(anchors)
            first_delay = {}
            for delay in range(1, WINDOW_WEEKS + 1):
                for item in weeks.get(week + delay * WEEK, ()):
                    first_delay.setdefault(item, delay)
            for anchor in anchors:
                mature_anchors[anchor] += 1
                for item, delay in first_delay.items():
                    if item == anchor:
                        continue
                    for window in windows:
                        if delay <= window:
                            transitions[window][anchor][item] += 1
    return mature_anchors, transitions


def interleave(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    """Alternate co-purchase then sequential, skipping duplicates within each turn."""
    active = deque((iter(first), iter(second)))
    merged = []
    seen = set()
    while active:
        stream = active.popleft()
        for item in stream:
            if item in seen:
                continue
            merged.append(item)
            seen.add(item)
            active.append(stream)
            break
    return tuple(merged)


@dataclass(frozen=True)
class SequentialIndex:
    counts: dict[str, Counter[str]]
    mature_anchors: Counter[str]

    def neighbors(self, history: Iterable[str]) -> Iterable[Neighbor]:
        """Yield one signal per directed pair with its number of supporting clients."""
        for anchor in sorted(set(history)):
            for item, count in sorted(self.counts.get(anchor, {}).items()):
                yield Neighbor(anchor, item, count, SEQUENTIAL_PURCHASE)


def supported_counts(counts: Mapping[str, Counter[str]], minimum: int) -> dict[str, Counter[str]]:
    return {anchor: Counter({item: count for item, count in targets.items() if count >= minimum})
            for anchor, targets in counts.items()}


def fit_sequential(weeks_by_client: ClientWeeks, cutoff: date) -> SequentialIndex:
    """Fit from complete weeks through cutoff, with the frozen 8-week / 2-client settings."""
    mature, counts = count_transitions(weeks_by_client, cutoff, (WINDOW_WEEKS,))
    return SequentialIndex(supported_counts(counts[WINDOW_WEEKS], MIN_CLIENTS), mature)


def purchase_item_order(candidates: Iterable[dict], popularity: Mapping[str, int], source: str, *,
                        identity: str = "item_id") -> tuple[str, ...]:
    scores: Counter[str] = Counter()
    for candidate in candidates:
        key = candidate[identity]
        if key is None:
            continue
        for signal in candidate["historical_signals"]:
            if signal["source"] == source:
                scores[key] += signal["score"]
    return tuple(sorted(scores, key=lambda item: (-scores[item], -popularity.get(item, 0), item)))


def hybrid_item_order(candidates: list[dict], popularity: Mapping[str, int], *,
                      identity: str = "item_id") -> tuple[str, ...]:
    return interleave(purchase_item_order(candidates, popularity, CO_PURCHASE, identity=identity),
                      purchase_item_order(candidates, popularity, SEQUENTIAL_PURCHASE, identity=identity))


def select_top20(candidates: list[dict], popularity: Mapping[str, int]) -> list[dict]:
    """Cap a backtest pool after build_candidates while preserving evidence from both sources."""
    by_id = {candidate["item_id"]: candidate for candidate in candidates}
    return [by_id[item_id] for item_id in hybrid_item_order(candidates, popularity)[:LIMIT]]
