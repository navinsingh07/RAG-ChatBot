import csv
import json
import math
import os
import re
from collections import Counter


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


class LightweightRetriever:
    """Zero-dependency BM25/TF-IDF retriever over local scheme JSONs and raw text docs."""

    def __init__(self, processed_sources_csv="data/sources_processed.csv", schemes_dir="data/schemes"):
        self.processed_sources_csv = (
            processed_sources_csv
            if os.path.isabs(processed_sources_csv)
            else os.path.join(BASE_DIR, processed_sources_csv)
        )
        self.schemes_dir = (
            schemes_dir
            if os.path.isabs(schemes_dir)
            else os.path.join(BASE_DIR, schemes_dir)
        )
        self.documents: list[str] = []
        self.metadatas: list[dict] = []
        self._doc_tokens: list[Counter] = []
        self._doc_lengths: list[int] = []
        self._idf: dict[str, float] = {}
        self._avg_dl: float = 1.0
        self._load_corpus()

    def _chunk_text(self, text: str, max_chars: int = 1000, overlap: int = 200) -> list[str]:
        if len(text) <= max_chars:
            return [text]
        chunks = []
        start = 0
        while start < len(text):
            end = start + max_chars
            chunks.append(text[start:end])
            start += max_chars - overlap
        return chunks

    def _add_doc(self, text: str, metadata: dict):
        tokens = _tokenize(text)
        if not tokens:
            return
        self.documents.append(text)
        self.metadatas.append(metadata)
        self._doc_tokens.append(Counter(tokens))
        self._doc_lengths.append(len(tokens))

    def _load_corpus(self):
        # 1. Load Official Documents
        if os.path.exists(self.processed_sources_csv):
            with open(self.processed_sources_csv, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    raw_path = (row.get("raw_text_path") or "").strip().replace("\\", "/")
                    if not raw_path:
                        continue
                    full_path = raw_path if os.path.isabs(raw_path) else os.path.join(BASE_DIR, raw_path)
                    if not os.path.exists(full_path):
                        continue
                    with open(full_path, "r", encoding="utf-8") as tf:
                        text = tf.read().strip()
                    if not text:
                        continue
                    for i, chunk in enumerate(self._chunk_text(text)):
                        metadata = {
                            "source_url": str(row.get("url", "")),
                            "publisher": str(row.get("publisher", "")),
                            "doc_type": str(row.get("document_type", "")),
                            "topic_tags": str(row.get("topic_tags", "")),
                            "related_scheme": str(row.get("related_scheme", "")),
                            "chunk_index": i,
                        }
                        self._add_doc(chunk, metadata)

        # 2. Load Scheme JSONs (Structured Facts)
        if os.path.exists(self.schemes_dir):
            for filename in sorted(os.listdir(self.schemes_dir)):
                if not filename.endswith(".json"):
                    continue
                with open(os.path.join(self.schemes_dir, filename), "r", encoding="utf-8") as f:
                    scheme_data = json.load(f)

                summary_lines = [
                    f"Scheme: {scheme_data.get('scheme_name')}",
                    f"AMC: {scheme_data.get('amc_name')}",
                    f"Category: {scheme_data.get('category')} ({scheme_data.get('sub_category')})",
                    f"Expense Ratio: {scheme_data.get('expense_ratio')}",
                    f"Min SIP: {scheme_data.get('minimum_sip')}",
                    f"Min Lumpsum: {scheme_data.get('minimum_lumpsum')}",
                    f"Lock-in Period: {scheme_data.get('lock_in_period')}",
                    f"Risk Level: {scheme_data.get('risk_level')}",
                    f"Exit Load: {scheme_data.get('exit_load')}",
                    f"Benchmark: {scheme_data.get('benchmark')}",
                    f"Fund Size AUM: {scheme_data.get('fund_size_aum')}",
                    f"NAV: {scheme_data.get('nav', 'N/A')} as of {scheme_data.get('nav_date', 'N/A')}",
                ]
                summary = "\n".join(summary_lines)
                metadata = {
                    "scheme_name": str(scheme_data.get("scheme_name", "")),
                    "source_url": str(scheme_data.get("groww_scheme_url", "")),
                    "publisher": "Groww (Data Provider)",
                    "doc_type": "structured_fact",
                    "id": str(scheme_data.get("scheme_id", filename)),
                }
                self._add_doc(summary, metadata)

        # Precompute IDF and average document length for BM25
        n_docs = len(self.documents)
        if n_docs > 0:
            self._avg_dl = sum(self._doc_lengths) / n_docs
            df: Counter = Counter()
            for token_counts in self._doc_tokens:
                for term in token_counts.keys():
                    df[term] += 1
            for term, freq in df.items():
                self._idf[term] = math.log((n_docs - freq + 0.5) / (freq + 0.5) + 1.0)

    def search(self, query: str, n_results: int = 5, scheme_hint: str | None = None) -> dict:
        if not self.documents:
            return {"documents": [[]], "metadatas": [[]]}

        query_terms = _tokenize(query)
        k1 = 1.5
        b = 0.75
        scored = []

        for idx, token_counts in enumerate(self._doc_tokens):
            dl = self._doc_lengths[idx]
            score = 0.0
            for term in query_terms:
                if term not in token_counts:
                    continue
                tf = token_counts[term]
                idf = self._idf.get(term, 0.0)
                denom = tf + k1 * (1 - b + b * (dl / self._avg_dl))
                score += idf * ((tf * (k1 + 1)) / denom)

            meta = self.metadatas[idx]
            if scheme_hint:
                hint_lower = scheme_hint.lower()
                if meta.get("scheme_name", "").lower() == hint_lower:
                    score += 3.0
                elif meta.get("related_scheme", "").lower() in hint_lower:
                    score += 1.5

            scored.append((score, idx))

        scored.sort(key=lambda x: x[0], reverse=True)
        top_indices = [idx for _, idx in scored[:n_results]]

        return {
            "documents": [[self.documents[i] for i in top_indices]],
            "metadatas": [[self.metadatas[i] for i in top_indices]],
        }
