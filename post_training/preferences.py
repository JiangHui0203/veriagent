"""Source-aware stage preferences. Only comparison keys are normalized."""

import json
import re
from collections import Counter
from functools import lru_cache
from typing import NamedTuple

from veriagent.data_agent.tools.sql_executor import execute_sql
from veriagent.post_training.stage_traces import StageDataset, _decode_prefix, _messages


SOURCE_MODELS = {"deepseek-v4-flash": "teacher", "qwen3-8b-base": "base",
                 "qwen3-8b-sft-v2": "onpolicy"}
_SETS = {"relevant_schemas", "resolved_metric_definitions"}
_WHITE = re.compile(r"\s*")


@lru_cache(maxsize=2048)
def ordered_payload(text):
    """Permute only whole JSON items; retain all surrounding and nested bytes."""
    decoder = json.JSONDecoder()
    cursor = _WHITE.match(text).end() + 1
    replacements = []
    while True:
        cursor = _WHITE.match(text, cursor).end()
        if text[cursor] == "}":
            break
        key, end = decoder.raw_decode(text, cursor)
        start = _WHITE.match(text, _WHITE.match(text, end).end() + 1).end()
        value, end = decoder.raw_decode(text, start)
        if key in _SETS and isinstance(value, list) and len(value) > 1 and all(isinstance(x, dict) for x in value):
            spans = []
            item = start + 1
            for _ in value:
                item = _WHITE.match(text, item).end()
                _, stop = decoder.raw_decode(text, item)
                spans.append((item, stop))
                item = _WHITE.match(text, stop).end() + 1
            replacements.extend(zip(spans, sorted(text[i:j] for i, j in spans)))
        cursor = _WHITE.match(text, end).end()
        if text[cursor] == "}":
            break
        cursor += 1
    for (i, j), replacement in reversed(replacements):
        text = text[:i] + replacement + text[j:]
    return text


class Response(NamedTuple):
    source: str
    prefix: tuple
    portable: tuple
    raw: str


class PreferenceDataset(StageDataset):
    def __init__(self, sft_sources, max_negatives):
        super().__init__()
        self.sft_sources = sft_sources
        self.max_negatives = max_negatives
        self.sft_by_source = Counter()

    def repaired_inputs(self, calls, row, database):
        failures = {}
        index = None
        for n, call in enumerate(calls):
            if not isinstance(call, dict):
                continue
            if call.get("stage") == "sql_generation" and call.get("accepted") is True:
                index = n
            if call.get("stage") != "sql_repair" or index is None:
                continue
            try:
                _, payload = _decode_prefix(call, row["question"])
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            sql = payload.get("previous_sql")
            if not isinstance(sql, str) or not sql.strip() or not payload.get("diagnostic"):
                continue
            replay = execute_sql(sql, max_rows=1, database_path=database)
            rows = replay.result.get("rows", []) if replay.ok else []
            if not replay.ok or (len(rows) == 1 and all(v is None for v in rows[0])):
                failures[index] = sql.strip()
        return failures

    def record(self, task_key, stage, prefix, portable, signature, raw, label, source):
        if label == "chosen" and source in self.sft_sources:
            key = (task_key, stage, prefix, signature)
            if key not in self.sft_targets:
                self.sft_targets[key] = raw
                self.sft_by_source[source] += 1
        if (label == "chosen") != (source == "teacher"):
            return
        normalized = (portable[0], (portable[1][0], ordered_payload(portable[1][1])), *portable[2:])
        bucket = self.groups[task_key, stage, normalized][label]
        if signature in bucket:
            self.stats["duplicate_response"] += 1
            if source != "onpolicy" or bucket[signature].source == "onpolicy":
                return
        else:
            self.by_stage[stage][label] += 1
        bucket[signature] = Response(source, prefix, portable, raw)

    def export(self, stats):
        sft, pairs = [], []
        matches = Counter(literal=0, path_only=0, order_normalized=0)
        negative_sources = Counter()
        for (_, stage, prefix, _), raw in self.sft_targets.items():
            sft.append({"conversations": [*_messages(prefix), {"from": "gpt", "value": raw}]})
            self.by_stage[stage]["sft"] += 1
        for (_, stage, _), sides in self.groups.items():
            negatives = sorted(sides["rejected"].keys() - sides["chosen"].keys(),
                               key=lambda sig: (sides["rejected"][sig].source != "onpolicy", sig))
            for chosen in sides["chosen"].values():
                for sig in negatives[:self.max_negatives]:
                    rejected = sides["rejected"][sig]
                    match = "order_normalized"
                    if chosen.portable == rejected.portable:
                        match = "literal" if chosen.prefix == rejected.prefix else "path_only"
                    matches[match] += 1
                    negative_sources[rejected.source] += 1
                    self.by_stage[stage]["dpo"] += 1
                    pairs.append({"conversations": _messages(chosen.prefix),
                                  "chosen": {"from": "gpt", "value": chosen.raw},
                                  "rejected": {"from": "gpt", "value": rejected.raw}})
        return sft, pairs, {**stats, **self.stats, "trace_format": "agent_stage", "export_version": 2,
                            "by_stage": dict(self.by_stage), "tasks": len(self.tasks), "sft": len(sft),
                            "dpo": len(pairs), "sft_by_source": dict(self.sft_by_source),
                            "dpo_by_negative_source": dict(negative_sources), "dpo_matches": dict(matches),
                            "max_negatives_per_prompt": self.max_negatives}
