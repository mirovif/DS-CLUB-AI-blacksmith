"""Shared local text retrieval for experiments."""

from collections import Counter, defaultdict
from math import log, sqrt
from pathlib import Path

from .catalog import normalize_name


def terms(text: str) -> Counter:
    normalized = normalize_name(text)
    words = Counter(f"w:{word}" for word in normalized.split())
    for size in (3, 4, 5):
        words.update(f"c:{normalized[start:start + size]}" for start in range(len(normalized) - size + 1))
    return words


class TfidfIndex:
    def __init__(self, docs: dict[str, str]):
        counts = {item_id: terms(text) for item_id, text in docs.items()}
        df = Counter(term for doc in counts.values() for term in doc)
        self.idf = {term: log((1 + len(counts)) / (1 + freq)) + 1 for term, freq in df.items()}
        self.postings = defaultdict(list)
        for item_id, doc in counts.items():
            for term, weight in self._vector(doc).items():
                self.postings[term].append((item_id, weight))

    def _vector(self, counts: Counter) -> dict[str, float]:
        weighted = {term: (1 + log(count)) * self.idf[term]
                    for term, count in counts.items() if term in self.idf}
        magnitude = sqrt(sum(weight * weight for weight in weighted.values()))
        return {term: weight / magnitude for term, weight in weighted.items()}

    def scores(self, query: str) -> dict[str, float]:
        scores = defaultdict(float)
        for term, query_weight in self._vector(terms(query)).items():
            for item_id, doc_weight in self.postings[term]:
                scores[item_id] += query_weight * doc_weight
        return dict(scores)


class LocalE5:
    def __init__(self, model: Path, tokenizer_path: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
        self.input_names = tuple(inp.name for inp in self.session.get_inputs())

    def encode(self, texts: list[str]):
        import numpy as np

        batches = []
        for start in range(0, len(texts), 32):
            encoded = self.tokenizer.encode_batch(texts[start:start + 32])
            arrays = {
                "input_ids": np.asarray([row.ids for row in encoded], dtype=np.int64),
                "attention_mask": np.asarray([row.attention_mask for row in encoded], dtype=np.int64),
                "token_type_ids": np.asarray([row.type_ids for row in encoded], dtype=np.int64),
            }
            state, = self.session.run(["last_hidden_state"], {name: arrays[name] for name in self.input_names})
            mask = arrays["attention_mask"][..., None]
            vectors = (state * mask).sum(axis=1) / mask.sum(axis=1)
            vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
            if not np.isfinite(vectors).all():
                raise ValueError("Non-finite local embedding vectors")
            batches.append(vectors)
        return np.concatenate(batches)


def reciprocal_rank_fusion(*rankings) -> list[str]:
    scores = Counter()
    for order in rankings:
        for rank, item_id in enumerate(order, 1):
            scores[item_id] += 1 / (60 + rank)
    return sorted(scores, key=lambda item_id: (-scores[item_id], item_id))
