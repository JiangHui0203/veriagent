"""Measure complete, untruncated Qwen3 chat sequences with the mounted tokenizer."""

import json
import math
from pathlib import Path
from statistics import mean


def distribution(values, cutoff=4096):
    seq = sorted(values)
    if not seq:
        return {"count": 0, "over_cutoff": 0}
    return {"count": len(seq), "min": seq[0], "mean": round(mean(seq), 2),
            **{f"p{p}": seq[math.ceil(p / 100 * len(seq)) - 1] for p in (50, 95, 99)},
            "max": seq[-1], "over_cutoff": sum(n > cutoff for n in seq)}


def measure(sft, dpo, model):
    from jinja2.sandbox import ImmutableSandboxedEnvironment
    from tokenizers import Tokenizer

    model = Path(model)
    tok = Tokenizer.from_file(str(model / "tokenizer.json"))
    tok.no_truncation()
    tok.no_padding()
    jinja = model / "chat_template.jinja"
    template = jinja.read_text() if jinja.is_file() else json.loads(
        (model / "tokenizer_config.json").read_text())["chat_template"]
    chat = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True).from_string(template)
    roles = {"system": "system", "human": "user", "gpt": "assistant"}

    def length(conversation):
        messages = [{"role": roles[m["from"]], "content": m["value"]} for m in conversation]
        text = chat.render(messages=messages, enable_thinking=False, add_generation_prompt=False)
        return len(tok.encode(text, add_special_tokens=False).ids)

    sides = {side: [length([*r["conversations"], r[side]]) for r in dpo] for side in ("chosen", "rejected")}
    return {"tokenizer": "Qwen3-8B", "cutoff": 4096, "sft": distribution([length(r["conversations"]) for r in sft]),
            **{side: distribution(values) for side, values in sides.items()},
            "pair_max": distribution([max(c, r) for c, r in zip(sides["chosen"], sides["rejected"])])}
