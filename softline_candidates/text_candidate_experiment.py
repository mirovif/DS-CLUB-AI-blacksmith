"""Measure title retrieval on both inner v5 splits, without a catalog snapshot."""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .catalog_search_experiment import digest
from .evaluate import pct, recall, table
from .sequential import LIMIT, fit_sequential
from .sequential_experiment import INITIAL, SECOND, Request, prepare_requests, read_split
from .text_search import LocalE5, TfidfIndex, reciprocal_rank_fusion

BASE = "История"
LEXICAL = "История + TF-IDF"
SEMANTIC = "История + E5"
FUSED = "История + TF-IDF + E5"
HISTORICAL_SLOTS = 3


def merge_with_text(history: tuple[str, ...], text: list[str], *,
                    historical_slots: int = HISTORICAL_SLOTS, limit: int | None = LIMIT) -> list[str]:
    """Alternate unique IDs with the given history quota and an optional total limit."""
    if historical_slots < 1 or (limit is not None and limit < 0):
        raise ValueError("Invalid retrieval quota or limit")
    streams = deque(((iter(history), historical_slots), (iter(text), 1)))
    selected = []
    seen = set()
    while streams and (limit is None or len(selected) < limit):
        stream, quota = streams.popleft()
        added = 0
        for item in stream:
            if item in seen:
                continue
            seen.add(item)
            selected.append(item)
            added += 1
            if added == quota or len(selected) == limit:
                streams.append((stream, quota))
                break
    return selected


def text_orders(titles: dict[str, str], requests: list[Request], encoder: LocalE5):
    ids = sorted(titles)
    anchor_ids = sorted({anchor for req in requests for anchor in req.context.history if anchor in titles})
    lexical_index = TfidfIndex(titles)
    lexical_scores = {item: lexical_index.scores(titles[item]) for item in anchor_ids}
    vectors = encoder.encode([*(f"query: {titles[item]}" for item in anchor_ids),
                              *(f"passage: {titles[item]}" for item in ids)])
    anchors_end = len(anchor_ids)
    semantic_scores = vectors[:anchors_end] @ vectors[anchors_end:].T
    anchor_rows = {item: row for row, item in enumerate(anchor_ids)}
    for req in requests:
        history = set(req.context.history)
        anchors = sorted(history & anchor_rows.keys())
        if not anchors:
            yield {BASE: [], LEXICAL: [], SEMANTIC: [], FUSED: []}
            continue
        lexical = {}
        for anchor in anchors:
            for item, score in lexical_scores[anchor].items():
                if item not in history and score > lexical.get(item, 0):
                    lexical[item] = score
        semantic = semantic_scores[[anchor_rows[anchor] for anchor in anchors]].max(axis=0)
        lex_order = sorted(lexical, key=lambda item: (-lexical[item], item))
        emb_order = [ids[pos] for pos in sorted(range(len(ids)), key=lambda pos: (-semantic[pos], ids[pos]))
                     if ids[pos] not in history]
        both = reciprocal_rank_fusion(lex_order, emb_order)
        yield {BASE: [], LEXICAL: lex_order[:LIMIT], SEMANTIC: emb_order[:LIMIT], FUSED: both[:LIMIT]}


@dataclass(frozen=True)
class Result:
    recall_at_20: float
    hits: int
    variants: int
    new_groups: int
    displaced: int
    text_beyond_history: int
    delivered_beyond_history: int


def summarize(requests: list[Request], historical, text, groups: dict[str, str]) -> Result:
    pairs = []
    variants = new_groups = displaced = text_beyond = delivered_beyond = hits = 0
    for req in requests:
        full = historical[req.context.history]
        base = set(full[:LIMIT])
        text_top20 = text[req.context.history]
        selected = set(merge_with_text(full, text_top20))
        added = req.target & (selected - base)
        owned_groups = {groups[item] for item in req.context.history}
        new_variants = sum(groups[item] in owned_groups for item in added)
        variants += new_variants
        new_groups += len(added) - new_variants
        displaced += len(req.target & (base - selected))
        beyond_full = req.target & (set(text_top20) - set(full))
        text_beyond += len(beyond_full)
        delivered_beyond += len(beyond_full & selected)
        hits += len(req.target & selected)
        pairs.append((req.target, selected))
    return Result(recall(pairs), hits, variants, new_groups, displaced, text_beyond, delivered_beyond)


def report_slice(workbook: Path, validation, encoder: LocalE5) -> None:
    split = read_split(workbook, validation)
    cohorts, rank_history = prepare_requests(split, validation)
    index = fit_sequential(split.weeks_by_client, validation.fit_end)
    full_history = {key: order for key, (_, order) in rank_history(cohorts["Все"], index).items()}
    # read_split only puts training rows into items; no validation labels enter the corpus.
    titles = {item.item_id: item.name for item in split.items if item.name.strip()}
    groups = {item.item_id: item.product_group for item in split.items}
    requests = list({req.context.history: req for req in cohorts["Все"]}.values())
    ranked_text = {req.context.history: ranks
                   for req, ranks in zip(requests, text_orders(titles, requests, encoder), strict=True)}
    print(f"## Обучение по {validation.fit_end}, цели {validation.start}–{validation.end}\n")
    print(f"В корпусе {len(titles)} названий из {len(split.items)} известных item_id.\n")
    rows = []
    for cohort, reqs in cohorts.items():
        control = None
        for method in (BASE, LEXICAL, SEMANTIC, FUSED):
            per_method = {history: ranks[method] for history, ranks in ranked_text.items()}
            result = summarize(reqs, full_history, per_method, groups)
            if method == BASE:
                control = result.recall_at_20
            rows.append((cohort, len(reqs), method, pct(result.recall_at_20),
                         f"{100 * (result.recall_at_20 - control):+.2f}", result.hits,
                         result.variants + result.new_groups, result.variants, result.new_groups,
                         result.displaced, result.text_beyond_history, result.delivered_beyond_history))
    table(("Когорта", "n", "Источник", "Recall@20", "Δ п. п.", "Попадания", "Новые попадания",
           "Знакомая группа", "Новая группа", "Вытеснены", "Текст@20 вне полного исторического",
           "Из них в итоговом топ-20"), rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    args = parser.parse_args()
    print("# Текстовый поиск по названиям продаж · два внутренних среза v5\n")
    print("История — замороженные co-purchase + переходы (8 недель, минимум 2 клиента). "
          "Текст ищет по отдельным названиям купленных товаров; для каждого кандидата берётся максимум "
          "сходства по якорям. TF-IDF использует слова и символьные 3–5-граммы, E5 локальный CPU "
          "с префиксами query/passage; объединение текстовых методов — RRF с константой 60. "
          "Текст отдаёт до 20 кандидатов после удаления покупок, итоговый пул ограничен 20. "
          "Чередование фиксировано: три уникальных исторических, один текстовый, затем повтор. "
          "При исчерпании источника используется остаток другого.\n")
    print("Новые и вытесненные попадания сравниваются с историческим топ-20 для того же клиента. "
          "Знакомая группа — product_group уже есть в истории на отсечении. "
          "Текст@20 вне полного исторического считает цели текстового списка, которых нет "
          "даже в неограниченном пуле co-purchase и переходов. Последний столбец показывает, "
          "сколько таких целей дошло до итогового топ-20. Ноябрьский фид и официальный test не участвуют.\n")
    print(f"SHA-256 весов: `{digest(args.model)}`. SHA-256 токенизатора: `{digest(args.tokenizer)}`.\n")
    encoder = LocalE5(args.model, args.tokenizer)
    for validation in (INITIAL, SECOND):
        report_slice(args.workbook, validation, encoder)


if __name__ == "__main__":
    main()
