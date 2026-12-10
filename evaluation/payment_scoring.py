"""Predeclared grading; contains no candidate implementation or SQL generation."""
from collections import Counter
from .payment_materials import CODES


def grade(case, result):
    want = case["expected"]
    contract = result.get("observed_semantics", {}).get("payment_contract", {})
    status = result["status"]
    if status not in ("PASS", "FAIL", "UNKNOWN"):
        raise ValueError("Exception/invalid status is not a verdict")
    checks = {"route": contract.get("applicability") == want["route"]}
    if want["status"]:
        checks["status"] = status == want["status"]
    if want["code"]:
        hits = [v for v in result["violations"] if v["code"] == want["code"]]
        checks["code"] = bool(hits)
        # The exact branch, not merely an occurrence of voucher somewhere else.
        expected = sorted((p["path"],p["sql"]) for p in want["locations"])
        def locations(v):
            obs = v.get("observed")
            return sorted((p["path"],p["sql"]) for p in obs.get("locations", [])) if isinstance(obs,dict) else []
        checks["evidence"] = len(hits) == 1 and locations(hits[0]) == expected
    if want["proof"]:
        checks["proof"] = all(contract.get("proof",{}).get(k) == v for k,v in want["proof"].items())
    if want["status"] == "PASS":
        checks["complete"] = contract.get("complete") is True and not result["violations"] and not result["warnings"]
    elif want["status"] == "UNKNOWN":
        checks["uncovered"] = "payment_installments" in contract.get("unverified", []) and contract.get("complete") is False
    elif want["route"] == "not_applicable":
        checks["no_contract_diagnostic"] = not any(v["code"] in CODES.values() for v in result["violations"])
    return checks


def score(records, outputs):
    pairs = {}
    summaries = {}
    for version, rows in outputs.items():
        if set(rows) != set(records):
            raise ValueError("Incomplete payment comparison")
        graded = {}
        for ident, (case, instance) in records.items():
            result = rows[ident]
            checks = grade(case,result)
            graded[ident] = dict(role=case["role"], status=result["status"], checks=checks,
                route=result.get("observed_semantics",{}).get("payment_contract",{}).get("applicability"),
                passed=all(checks.values()), matches_reference=case["instances"][instance]["matches_reference"])
        def select(roles):
            return [r for r in graded.values() if r["role"] in roles]
        def counts(roles):
            vals = select(roles)
            return {"n":len(vals),"states":dict(Counter(r["status"] for r in vals)),
                    "gates_met":sum(r["passed"] for r in vals)}
        core_bad = select(CODES)
        summaries[version] = {"assigned":len(graded),"correct":counts(("G1","G2")),"incorrect":counts(CODES),
            "unknown_boundary":counts(("U",)),"routing_only":counts(("N",)),
            "contract_three_state":counts(("G1","G2",*CODES,"U")),
            "wrong_pass":sum(r["status"]=="PASS" for r in core_bad),
            "false_alarm":sum(r["status"]=="FAIL" for r in select(("G1","G2"))),
            "valid_diagnostics":sum(r["checks"].get("evidence",False) and r["status"]=="FAIL" for r in core_bad),
            "by_role":{role:counts((role,)) for role in ("G1","G2",*CODES,"U","N")},
            "gates_met":sum(r["passed"] for r in graded.values())}
        for ident, row in graded.items():
            pairs.setdefault(ident,{})[version]=row
    return {"groups":summaries,"pairs":pairs,
            "candidate_met_all":all(row["candidate"]["passed"] for row in pairs.values())}
