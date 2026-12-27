"""Self-contained, PEFT-compatible BF16 LoRA DPO trainer for Qwen3-8B (no PEFT/TRL dependency).

Initializes LoRA weights directly from an existing SFT LoRA adapter (`adapter_model.safetensors`),
precomputes exact reference policy log-probabilities `log pi_ref(y|x)` from the frozen SFT adapter,
optimizes standard sigmoid DPO loss (`pref_beta=0.1`), selects the best checkpoint by validation
loss, and exports native PEFT safetensors compatible with `vllm serve --enable-lora`.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import random
import shutil
import time
from pathlib import Path
from typing import Any

import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors.torch import load_file, save_file
from transformers import AutoModelForCausalLM, AutoTokenizer


class LoRALinear(nn.Module):
    """Minimal exact LoRA wrapper matching PEFT's `base_layer(x) + (x @ A^T @ B^T) * (alpha / r)`."""

    def __init__(self, base: nn.Linear, r: int, alpha: float) -> None:
        super().__init__()
        self.base = base
        for p in self.base.parameters():
            p.requires_grad_(False)
        self.r = r
        self.scaling = float(alpha) / float(r)
        self.lora_A = nn.Parameter(
            torch.zeros((r, base.in_features), dtype=base.weight.dtype, device=base.weight.device)
        )
        self.lora_B = nn.Parameter(
            torch.zeros((base.out_features, r), dtype=base.weight.dtype, device=base.weight.device)
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        base_out = self.base(x)
        lora_out = F.linear(F.linear(x, self.lora_A), self.lora_B) * self.scaling
        return base_out + lora_out


def attach_lora_from_peft(
    model: nn.Module, adapter_dir: Path
) -> tuple[dict[str, LoRALinear], dict[str, Any]]:
    cfg = json.loads((adapter_dir / "adapter_config.json").read_text(encoding="utf-8"))
    weights = load_file(str(adapter_dir / "adapter_model.safetensors"))
    r = int(cfg["r"])
    alpha = float(cfg["lora_alpha"])
    target_modules = set(cfg["target_modules"])

    attached: dict[str, LoRALinear] = {}
    named_mods = dict(model.named_modules())
    for full_name, mod in list(named_mods.items()):
        if not isinstance(mod, nn.Linear):
            continue
        leaf = full_name.split(".")[-1]
        if leaf not in target_modules:
            continue
        parent_name, _, attr = full_name.rpartition(".")
        parent = named_mods[parent_name] if parent_name else model
        wrapper = LoRALinear(mod, r=r, alpha=alpha)
        key_a = f"base_model.model.{full_name}.lora_A.weight"
        key_b = f"base_model.model.{full_name}.lora_B.weight"
        if key_a not in weights or key_b not in weights:
            raise KeyError(f"Missing LoRA weights for {full_name}: {key_a}")
        with torch.no_grad():
            wrapper.lora_A.copy_(weights[key_a].to(dtype=mod.weight.dtype, device=mod.weight.device))
            wrapper.lora_B.copy_(weights[key_b].to(dtype=mod.weight.dtype, device=mod.weight.device))
        setattr(parent, attr, wrapper)
        attached[full_name] = wrapper

    if len(attached) * 2 != len(weights):
        raise ValueError(
            f"Adapter tensor count mismatch: attached {len(attached)*2} tensors vs {len(weights)} in file"
        )
    return attached, cfg


def export_peft_weights(attached: dict[str, LoRALinear]) -> dict[str, torch.Tensor]:
    state: dict[str, torch.Tensor] = {}
    for full_name, mod in attached.items():
        state[f"base_model.model.{full_name}.lora_A.weight"] = mod.lora_A.detach().to("cpu", dtype=torch.bfloat16).contiguous()
        state[f"base_model.model.{full_name}.lora_B.weight"] = mod.lora_B.detach().to("cpu", dtype=torch.bfloat16).contiguous()
    return state


def tokenize_pair(
    tokenizer: Any,
    row: dict[str, Any],
    max_length: int,
) -> dict[str, Any]:
    role_map = {"system": "system", "human": "user", "gpt": "assistant"}
    prompt_msgs = [
        {"role": role_map.get(m["from"], m["from"]), "content": m["value"]}
        for m in row["conversations"]
    ]
    prompt_text = tokenizer.apply_chat_template(
        prompt_msgs,
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    eos = tokenizer.eos_token or "<|im_end|>"
    prompt_ids = tokenizer.encode(prompt_text, add_special_tokens=False)
    chosen_ids = tokenizer.encode(row["chosen"]["value"] + eos + "\n", add_special_tokens=False)
    rejected_ids = tokenizer.encode(row["rejected"]["value"] + eos + "\n", add_special_tokens=False)

    def build_seq(comp_ids: list[int]) -> tuple[list[int], int]:
        ids = (prompt_ids + comp_ids)[:max_length]
        p_len = min(len(prompt_ids), len(ids) - 1)
        return ids, p_len

    c_ids, c_plen = build_seq(chosen_ids)
    r_ids, r_plen = build_seq(rejected_ids)
    return {
        "chosen_ids": c_ids,
        "chosen_prompt_len": c_plen,
        "rejected_ids": r_ids,
        "rejected_prompt_len": r_plen,
    }


def sequence_logprob(
    model: nn.Module,
    input_ids: list[int],
    prompt_len: int,
    device: torch.device,
) -> tuple[torch.Tensor, int]:
    ids = torch.tensor([input_ids], dtype=torch.long, device=device)
    logits = model(input_ids=ids, use_cache=False).logits[:, :-1, :]
    targets = ids[:, 1:]
    log_probs = F.log_softmax(logits.float(), dim=-1)
    token_lp = log_probs.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
    mask = torch.zeros_like(token_lp)
    start = max(0, prompt_len - 1)
    mask[:, start:] = 1.0
    n_tok = int(mask.sum().item())
    return (token_lp * mask).sum(), max(1, n_tok)


def tokenize_sft_row(
    tokenizer: Any,
    row: dict[str, Any],
    max_length: int,
) -> dict[str, Any]:
    role_map = {"system": "system", "human": "user", "gpt": "assistant"}
    convs = row["conversations"]
    prompt_msgs = [
        {"role": role_map.get(m["from"], m["from"]), "content": m["value"]}
        for m in convs[:-1]
    ]
    target_text = convs[-1]["value"]
    prompt_text = tokenizer.apply_chat_template(
        prompt_msgs,
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    eos = tokenizer.eos_token or "<|im_end|>"
    prompt_ids = tokenizer.encode(prompt_text, add_special_tokens=False)
    comp_ids = tokenizer.encode(target_text + eos + "\n", add_special_tokens=False)
    ids = (prompt_ids + comp_ids)[:max_length]
    p_len = min(len(prompt_ids), len(ids) - 1)
    return {"ids": ids, "prompt_len": p_len}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--init-adapter", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--beta", type=float, default=0.1)
    parser.add_argument("--nll-weight", type=float, default=0.0, help="RPO NLL anchor weight on chosen completion (0.0 = pure DPO)")
    parser.add_argument("--sft-replay-dataset", type=Path, default=None, help="Optional multi-stage ShareGPT SFT replay dataset")
    parser.add_argument("--sft-replay-weight", type=float, default=0.5, help="Weight on interleaved multi-stage SFT replay NLL loss")
    parser.add_argument("--lr", type=float, default=5e-6)
    parser.add_argument("--epochs", type=float, default=2.0)
    parser.add_argument("--grad-accum", type=int, default=8)
    parser.add_argument("--val-size", type=float, default=0.1)
    parser.add_argument("--max-length", type=int, default=4096)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    t0 = time.monotonic()
    random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = torch.device("cuda:0")

    print(f"Loading tokenizer and base model from {args.model}...", flush=True)
    tokenizer = AutoTokenizer.from_pretrained(str(args.model), trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(
        str(args.model),
        torch_dtype=torch.bfloat16,
        attn_implementation="sdpa",
    ).to(device)
    model.requires_grad_(False)
    attached, adapter_cfg = attach_lora_from_peft(model, args.init_adapter)
    trainable = [p for p in model.parameters() if p.requires_grad]
    print(
        f"Attached {len(attached)} LoRA layers ({sum(p.numel() for p in trainable):,} trainable params).",
        flush=True,
    )

    raw_rows = json.loads(args.dataset.read_text(encoding="utf-8"))
    items = [tokenize_pair(tokenizer, r, args.max_length) for r in raw_rows]
    indices = list(range(len(items)))
    random.Random(args.seed).shuffle(indices)
    n_val = max(2, int(round(len(items) * args.val_size)))
    val_items = [items[i] for i in indices[:n_val]]
    train_items = [items[i] for i in indices[n_val:]]
    print(f"Dataset split: train={len(train_items)}, val={len(val_items)} (max_len={args.max_length})", flush=True)

    replay_train: list[dict[str, Any]] = []
    replay_val: list[dict[str, Any]] = []
    if args.sft_replay_dataset is not None and args.sft_replay_dataset.is_file():
        raw_sft = json.loads(args.sft_replay_dataset.read_text(encoding="utf-8"))
        sft_items = [tokenize_sft_row(tokenizer, r, args.max_length) for r in raw_sft]
        sft_idx = list(range(len(sft_items)))
        random.Random(args.seed + 101).shuffle(sft_idx)
        n_sft_val = max(4, int(round(len(sft_items) * args.val_size)))
        replay_val = [sft_items[i] for i in sft_idx[:n_sft_val]]
        replay_train = [sft_items[i] for i in sft_idx[n_sft_val:]]
        print(
            f"SFT replay split: train={len(replay_train)}, val={len(replay_val)} (weight={args.sft_replay_weight})",
            flush=True,
        )

    # Precompute exact frozen reference log-probs from sft_v2_adapter before any weight updates
    model.eval()
    t_ref = time.monotonic()
    with torch.no_grad():
        for subset in (train_items, val_items):
            for it in subset:
                c_lp, c_len = sequence_logprob(model, it["chosen_ids"], it["chosen_prompt_len"], device)
                r_lp, _ = sequence_logprob(model, it["rejected_ids"], it["rejected_prompt_len"], device)
                it["ref_chosen_lp"] = float(c_lp.item())
                it["chosen_len"] = c_len
                it["ref_rejected_lp"] = float(r_lp.item())
    print(f"Precomputed exact SFT-v2 reference log-probs in {time.monotonic() - t_ref:.1f}s.", flush=True)

    # Enable gradient checkpointing for memory-efficient BF16 LoRA training
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.enable_input_require_grads()

    total_opt_steps = max(1, math.ceil(len(train_items) * args.epochs / args.grad_accum))
    warmup_steps = max(1, int(total_opt_steps * 0.1))
    optimizer = torch.optim.AdamW(trainable, lr=args.lr, betas=(0.9, 0.999), weight_decay=0.0)

    def lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        progress = float(step - warmup_steps) / float(max(1, total_opt_steps - warmup_steps))
        return 0.5 * (1.0 + math.cos(math.pi * min(1.0, progress)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)

    def evaluate(eval_set: list[dict[str, Any]]) -> dict[str, float]:
        model.eval()
        losses, dpo_losses, nll_losses, margins, c_deltas, r_deltas = [], [], [], [], [], []
        with torch.no_grad():
            for it in eval_set:
                pi_c, c_len = sequence_logprob(model, it["chosen_ids"], it["chosen_prompt_len"], device)
                pi_r, _ = sequence_logprob(model, it["rejected_ids"], it["rejected_prompt_len"], device)
                cd = pi_c - it["ref_chosen_lp"]
                rd = pi_r - it["ref_rejected_lp"]
                margin = args.beta * (cd - rd)
                dpo_loss = -F.logsigmoid(margin)
                nll_loss = -pi_c / float(c_len)
                loss = dpo_loss + args.nll_weight * nll_loss
                losses.append(float(loss.item()))
                dpo_losses.append(float(dpo_loss.item()))
                nll_losses.append(float(nll_loss.item()))
                margins.append(float(margin.item()))
                c_deltas.append(float(cd.item()))
                r_deltas.append(float(rd.item()))
        out = {
            "eval_loss": sum(losses) / len(losses),
            "eval_dpo_loss": sum(dpo_losses) / len(dpo_losses),
            "eval_nll_loss": sum(nll_losses) / len(nll_losses),
            "eval_accuracy": sum(1 for m in margins if m > 0) / len(margins),
            "eval_margin_mean": sum(margins) / len(margins),
            "eval_chosen_lp_delta": sum(c_deltas) / len(c_deltas),
            "eval_rejected_lp_delta": sum(r_deltas) / len(r_deltas),
        }
        if replay_val:
            r_nlls = []
            with torch.no_grad():
                for rit in replay_val:
                    lp, tok_n = sequence_logprob(model, rit["ids"], rit["prompt_len"], device)
                    r_nlls.append(float((-lp / float(tok_n)).item()))
            out["eval_replay_nll"] = sum(r_nlls) / len(r_nlls)
            out["eval_total_loss"] = out["eval_loss"] + args.sft_replay_weight * out["eval_replay_nll"]
        return out

    init_eval = evaluate(val_items)
    print(f"Step 0 (SFT-v2 ref): {json.dumps(init_eval)}", flush=True)

    best_eval_loss = float("inf")
    best_weights = None
    best_step = 0
    history: list[dict[str, Any]] = [{"step": 0, **init_eval}]

    global_step = 0
    n_full_epochs = int(math.ceil(args.epochs))
    for epoch in range(1, n_full_epochs + 1):
        rng = random.Random(args.seed + epoch)
        order = list(train_items)
        rng.shuffle(order)
        replay_order = list(replay_train)
        rng.shuffle(replay_order)
        replay_cursor = 0
        replay_accum_ratio = (len(replay_order) / float(len(order))) if (replay_order and order) else 0.0
        replay_credit = 0.0

        model.train()
        optimizer.zero_grad(set_to_none=True)
        accum_loss = 0.0
        accum_replay_nll = 0.0
        accum_replay_n = 0
        accum_acc = 0
        accum_n = 0

        for idx, it in enumerate(order, start=1):
            pi_c, c_len = sequence_logprob(model, it["chosen_ids"], it["chosen_prompt_len"], device)
            pi_r, _ = sequence_logprob(model, it["rejected_ids"], it["rejected_prompt_len"], device)
            cd = pi_c - it["ref_chosen_lp"]
            rd = pi_r - it["ref_rejected_lp"]
            margin = args.beta * (cd - rd)
            dpo_loss = -F.logsigmoid(margin)
            nll_loss = -pi_c / float(c_len)
            loss = dpo_loss + args.nll_weight * nll_loss
            (loss / args.grad_accum).backward()
            accum_loss += float(loss.item())
            accum_acc += int(float(margin.item()) > 0)
            accum_n += 1

            # Interleave multi-stage SFT replay proportionally across optimizer steps
            replay_credit += replay_accum_ratio
            while replay_credit >= 1.0 - 1e-9 and replay_order:
                rit = replay_order[replay_cursor % len(replay_order)]
                replay_cursor += 1
                replay_credit -= 1.0
                r_lp, r_len = sequence_logprob(model, rit["ids"], rit["prompt_len"], device)
                r_nll = -r_lp / float(r_len)
                ((args.sft_replay_weight * r_nll) / args.grad_accum).backward()
                accum_replay_nll += float(r_nll.item())
                accum_replay_n += 1

            if idx % args.grad_accum == 0 or idx == len(order):
                torch.nn.utils.clip_grad_norm_(trainable, 1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad(set_to_none=True)
                global_step += 1
                tr_log = {
                    "step": global_step,
                    "epoch": round(epoch - 1 + idx / len(order), 3),
                    "train_loss": round(accum_loss / accum_n, 5),
                    "train_acc": round(accum_acc / accum_n, 4),
                    "lr": scheduler.get_last_lr()[0],
                }
                if accum_replay_n > 0:
                    tr_log["train_replay_nll"] = round(accum_replay_nll / accum_replay_n, 5)
                if global_step % 5 == 0 or idx == len(order):
                    print(f"train {json.dumps(tr_log)}", flush=True)
                history.append(tr_log)
                accum_loss = 0.0
                accum_replay_nll = 0.0
                accum_replay_n = 0
                accum_acc = 0
                accum_n = 0

        ev = evaluate(val_items)
        ev_log = {"step": global_step, "epoch": epoch, **ev}
        history.append(ev_log)
        print(f"EVAL epoch {epoch}: {json.dumps(ev_log)}", flush=True)
        select_metric = ev.get("eval_total_loss", ev["eval_loss"])
        if select_metric < best_eval_loss:
            best_eval_loss = select_metric
            best_step = global_step
            best_weights = copy.deepcopy(export_peft_weights(attached))

    args.output_dir.mkdir(parents=True, exist_ok=True)
    save_file(best_weights or export_peft_weights(attached), str(args.output_dir / "adapter_model.safetensors"))
    # Copy adapter_config.json and tokenizer metadata from init_adapter for full vLLM LoRA compatibility
    for fname in ("adapter_config.json", "tokenizer.json", "tokenizer_config.json", "chat_template.jinja"):
        src = args.init_adapter / fname
        if src.is_file():
            shutil.copy2(src, args.output_dir / fname)

    state_summary = {
        "global_step": global_step,
        "max_steps": global_step,
        "best_step": best_step,
        "best_metric": best_eval_loss,
        "best_model_checkpoint": str(args.output_dir),
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "config": {
            "beta": args.beta,
            "nll_weight": args.nll_weight,
            "sft_replay_weight": args.sft_replay_weight if replay_train else 0.0,
            "sft_replay_train_rows": len(replay_train),
            "sft_replay_val_rows": len(replay_val),
            "lr": args.lr,
            "epochs": args.epochs,
            "grad_accum": args.grad_accum,
            "val_size": args.val_size,
            "seed": args.seed,
            "train_pairs": len(train_items),
            "val_pairs": len(val_items),
        },
        "log_history": history,
    }
    (args.output_dir / "trainer_state.json").write_text(
        json.dumps(state_summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"SAVED best PEFT LoRA adapter (step={best_step}, eval_loss={best_eval_loss:.5f}) to {args.output_dir}", flush=True)


if __name__ == "__main__":
    main()
