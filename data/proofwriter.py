from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator, Sequence

from ..schemas import (
    Atom,
    EvidenceItem,
    EvidenceType,
    Question,
    Rule,
    Task,
    World,
    normalize_label,
)


_TOKEN_RE = re.compile(r'"((?:\\.|[^"\\])*)"|(->)|([()])')


def _tokenize(representation: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(representation):
        quoted, arrow, paren = match.groups()
        if quoted is not None:
            tokens.append(json.loads(f'"{quoted}"'))
        elif arrow is not None:
            tokens.append(arrow)
        elif paren is not None:
            tokens.append(paren)
    if not tokens:
        raise ValueError(f"empty representation: {representation!r}")
    return tokens


def _parse_sexpr(tokens: Sequence[str]) -> Any:
    index = 0

    def parse_one() -> Any:
        nonlocal index
        if index >= len(tokens):
            raise ValueError("unexpected end of representation")
        token = tokens[index]
        index += 1
        if token != "(":
            return token
        result = []
        while index < len(tokens) and tokens[index] != ")":
            result.append(parse_one())
        if index >= len(tokens):
            raise ValueError("unbalanced representation")
        index += 1
        return result

    parsed = parse_one()
    if index != len(tokens):
        raise ValueError("trailing tokens in representation")
    return parsed


def _is_atom_node(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(x, str) for x in value)
        and value[-1] in {"+", "-", "~"}
    )


def _collect_atom_nodes(value: Any) -> list[list[str]]:
    if _is_atom_node(value):
        return [value]
    if isinstance(value, list):
        result: list[list[str]] = []
        for child in value:
            result.extend(_collect_atom_nodes(child))
        return result
    return []


def _find_rule_node(value: Any) -> list[Any] | None:
    if isinstance(value, list) and "->" in value:
        return value
    if isinstance(value, list):
        for child in value:
            found = _find_rule_node(child)
            if found is not None:
                return found
    return None


def _atom_from_node(node: Sequence[str]) -> Atom:
    return Atom(
        subject=str(node[0]),
        relation=str(node[1]),
        object=str(node[2]),
        # ProofWriter uses "~" for explicit negative literals in some rule
        # antecedents, while facts/questions use "-". They share semantics.
        polarity="-" if str(node[3]) == "~" else str(node[3]),
    )


def parse_atom(representation: str) -> Atom:
    parsed = _parse_sexpr(_tokenize(representation))
    atoms = _collect_atom_nodes(parsed)
    if len(atoms) != 1:
        raise ValueError(f"expected one atom, found {len(atoms)}: {representation}")
    return _atom_from_node(atoms[0])


def parse_rule(rule_id: str, representation: str, text: str = "") -> Rule:
    parsed = _parse_sexpr(_tokenize(representation))
    rule_node = _find_rule_node(parsed)
    if rule_node is None:
        raise ValueError(f"missing rule arrow: {representation}")
    arrow_index = rule_node.index("->")
    if arrow_index == 0 or arrow_index == len(rule_node) - 1:
        raise ValueError(f"malformed rule: {representation}")
    body_nodes = _collect_atom_nodes(rule_node[:arrow_index])
    head_nodes = _collect_atom_nodes(rule_node[arrow_index + 1 :])
    if not body_nodes or len(head_nodes) != 1:
        raise ValueError(
            f"malformed rule body/head ({len(body_nodes)}/{len(head_nodes)}): {representation}"
        )
    return Rule(
        rule_id=rule_id,
        body=tuple(_atom_from_node(x) for x in body_nodes),
        head=_atom_from_node(head_nodes[0]),
        text=text,
    )


def world_from_record(record: dict[str, Any]) -> World:
    world_id = str(record["id"])
    evidence: dict[str, EvidenceItem] = {}

    for source_id, raw in record.get("triples", {}).items():
        evidence_id = f"{world_id}:{source_id}"
        atom = parse_atom(str(raw["representation"]))
        evidence[evidence_id] = EvidenceItem(
            evidence_id=evidence_id,
            world_id=world_id,
            evidence_type=EvidenceType.FACT,
            text=str(raw.get("text", "")),
            atom=atom,
        )

    for source_id, raw in record.get("rules", {}).items():
        evidence_id = f"{world_id}:{source_id}"
        rule = parse_rule(evidence_id, str(raw["representation"]), str(raw.get("text", "")))
        evidence[evidence_id] = EvidenceItem(
            evidence_id=evidence_id,
            world_id=world_id,
            evidence_type=EvidenceType.RULE,
            text=str(raw.get("text", "")),
            rule=rule,
        )

    questions: dict[str, Question] = {}
    for question_id, raw in record.get("questions", {}).items():
        proofs = raw.get("proofsWithIntermediates") or []
        proof_strings = tuple(str(x.get("representation", "")) for x in proofs if isinstance(x, dict))
        questions[str(question_id)] = Question(
            question_id=str(question_id),
            text=str(raw.get("question", "")),
            atom=parse_atom(str(raw["representation"])),
            label=normalize_label(raw.get("answer")),
            depth=int(raw["QDep"]) if raw.get("QDep") is not None else None,
            strategy=str(raw.get("strategy")) if raw.get("strategy") is not None else None,
            gold_proofs=proof_strings,
        )

    return World(
        world_id=world_id,
        theory=str(record.get("theory", "")),
        evidence=evidence,
        questions=questions,
        metadata={
            "max_depth": record.get("maxD"),
            "num_facts": record.get("NFact"),
            "num_rules": record.get("NRule"),
        },
    )


def load_proofwriter_worlds(path: str | Path, limit_worlds: int | None = None) -> list[World]:
    worlds: list[World] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            worlds.append(world_from_record(json.loads(line)))
            if limit_worlds is not None and len(worlds) >= limit_worlds:
                break
    return worlds


def iter_proofwriter_tasks(
    path: str | Path,
    limit_worlds: int | None = None,
    questions_per_world: int | None = None,
) -> Iterator[Task]:
    for world in load_proofwriter_worlds(path, limit_worlds=limit_worlds):
        for index, question in enumerate(world.questions.values()):
            if questions_per_world is not None and index >= questions_per_world:
                break
            yield Task(
                task_id=f"{world.world_id}::{question.question_id}",
                world=world,
                question=question,
            )


def task_to_record(task: Task) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "world_id": task.world.world_id,
        "theory": task.world.theory,
        "evidence": [
            {
                "evidence_id": item.evidence_id,
                "type": item.evidence_type.value,
                "text": item.text,
                "atom": item.atom.key if item.atom else None,
                "rule_head": item.rule.head.key if item.rule else None,
                "rule_body": [x.key for x in item.rule.body] if item.rule else None,
            }
            for item in task.world.evidence.values()
        ],
        "question": {
            "question_id": task.question.question_id,
            "text": task.question.text,
            "atom": task.question.atom.key,
            "label": task.question.label.value,
            "depth": task.question.depth,
            "strategy": task.question.strategy,
            "gold_proofs": list(task.question.gold_proofs),
        },
    }
