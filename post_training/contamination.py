"""Compare training prompts and SQL with the frozen extended Olist benchmark."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, traverse_scope

from veriagent.data_agent.db import PROJECT_DIR
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks


FROZEN_CATALOG = PROJECT_DIR / "results" / "extended_catalog_v1"


def load_test_tasks(catalog: Path = FROZEN_CATALOG) -> list[dict]:
    """Verify both frozen files and join reference SQL to prompts by task ID."""
    catalog = Path(catalog)
    if catalog.name == "tasks.jsonl":
        catalog = catalog.parent
    _, tasks = load_extended_tasks(catalog, verify_db=False)
    references = load_extended_references(catalog)
    ids = {task["task_id"] for task in tasks}
    if len(tasks) != 88 or len(ids) != 88 or ids != references.keys():
        raise ValueError("Expected 88 distinct frozen tasks with matching references")
    joined = []
    for task in tasks:
        sql = references[task["task_id"]]["gold_sql"]
        if task["is_answerable"] and not sql:
            raise ValueError(f"Missing frozen SQL for {task['task_id']}")
        joined.append({**task, "gold_sql": sql})
    return joined


# Longest Olist terms first. Han characters without a dictionary entry remain
# individual tokens, so Chinese needs neither whitespace nor a segmenter.
_WORDS = re.compile(
    r"客户支付金额|商品销售额|真实消费者|购买时间|客户|支付|金额|订单|签收|统计|商品|运费|"
    r"数据库|数据来源|多少|获取|限定|均值|评分|"
    r"[a-z]+(?:_[a-z]+)*|[0-9]+|[^\W_]", re.UNICODE
)
_FUNCTION_WORDS = {"统计", "的", "从", "在", "内", "为", "是", "多少", "获取", "限定"}


def _bigrams(sequence):
    return frozenset(zip(sequence, sequence[1:])) or frozenset((x,) for x in sequence)


@lru_cache(maxsize=2048)
def _features(question):
    text = unicodedata.normalize("NFKC", question).casefold()
    text = re.sub(r"我想知道|我想了解|请告诉我|请帮我|麻烦[您你]?|劳烦|请问|帮我", "", text)
    text = re.sub(r"计算|查询|算出|求出|核算", "统计", text)
    text = re.sub(r"已(?:经)?(?:送达|签收|收货)", "已签收", text)
    text = re.sub(r"(?:买家|顾客|客户)(?:实付|支付)(?:金额|总额)", "客户支付金额", text)
    text = re.sub(r"订单(?:数量|数目|总量|总数)", "订单数", text)
    text = re.sub(r"(?:一共|总共)?有?多少[笔个]?订单", "订单数", text)
    text = re.sub(r"平均值?", "均值", text)
    text = re.sub(r"(?:客户|顾客)?满意度评分|评价得分|评价分数", "评分", text)
    text = re.sub(r"\d+", "0", text)
    words = _WORDS.findall(text)
    chars = "".join(words)
    return chars, _bigrams(chars), _bigrams(words), frozenset(words) - _FUNCTION_WORDS


def _jaccard(left, right):
    intersection = len(left & right)
    return intersection / (len(left) + len(right) - intersection) if intersection else 0.0


def _sql_template(query: exp.Query) -> str:
    """Keep physical tables, columns and operators. Abstract literals and aliases."""
    normalize_identifiers(query, dialect="duckdb")
    # Resolve references to derived columns before dropping their output aliases.
    # A renamed SUM in a CTE and its outer reference then get the same fingerprint.
    projections = {}
    for scope in traverse_scope(query):
        projections[scope] = {name: f"_col{i}" for i, name in enumerate(scope.expression.named_selects)}
        sources = {name: source for name, (_, source) in scope.selected_sources.items()}
        for column in scope.columns:
            candidates = [sources.get(column.table)] if column.table else sources.values()
            names = {projections[s][column.name] for s in candidates
                     if isinstance(s, Scope) and column.name in projections.get(s, {})}
            if len(names) == 1:
                column.set("this", exp.to_identifier(names.pop()))
            column.set("table", None)
    cte_names = {}
    for i, cte in enumerate(query.find_all(exp.CTE)):
        cte_names[cte.alias] = f"_cte{i}"
        cte.args["alias"].set("this", exp.to_identifier(f"_cte{i}"))
    for table in query.find_all(exp.Table):
        table.set("alias", None)
        if table.name in cte_names:
            table.set("this", exp.to_identifier(cte_names[table.name]))
    for subquery in query.find_all(exp.Subquery):
        subquery.set("alias", None)
    for alias in list(query.find_all(exp.Alias)):
        alias.replace(alias.this)
    for ident in query.find_all(exp.Identifier):
        ident.set("quoted", False)
    for cast in list(query.find_all(exp.Cast)):
        if isinstance(cast.this, exp.Literal) and cast.to.this in exp.DataType.TEMPORAL_TYPES:
            cast.replace(exp.Placeholder())
    for literal in list(query.find_all(exp.Literal)):
        literal.replace(exp.Placeholder())
    # Conjunct order, like formatting and comments, is immaterial to a template.
    for node in list(query.find_all(exp.And)):
        if not isinstance(node.parent, exp.And):
            terms = sorted(node.flatten(), key=lambda term: term.sql(comments=False))
            node.replace(exp.and_(*terms, wrap=False))
    return query.sql(dialect="duckdb", comments=False)


@lru_cache(maxsize=2048)
def _templates(sql):
    if not sql:
        return frozenset()
    try:
        return frozenset(_sql_template(query) for query in parse(sql, read="duckdb")
                         if isinstance(query, exp.Query))
    except SqlglotError:
        # Failed model SQL is a legitimate rejected response. Its prompt is
        # still screened, and it cannot pass the independent DuckDB replay.
        return frozenset()


class ContaminationFilter:
    """Index the held-out set once and count one decision per candidate or run."""

    def __init__(self, test_tasks, threshold=0.65):
        if not 0 < threshold <= 1:
            raise ValueError("threshold must be in (0, 1]")
        self.threshold = threshold
        self.ids = set()
        self.questions = []
        self.templates = set()
        self.checked = 0
        self.reasons = Counter()
        frozen_by_id = None
        for task in test_tasks:
            if task.get("task_id"):
                self.ids.add(task["task_id"])
            self.questions.append(_features(task["question"]))
            sql = task.get("gold_sql", task.get("sql"))
            if task.get("is_answerable") and not sql:
                # Callers can pass the question-only runtime rows directly.
                # Recover their verified SQL instead of silently omitting that check.
                if frozen_by_id is None:
                    frozen_by_id = {t["task_id"]: t for t in load_test_tasks()}
                source = frozen_by_id.get(task.get("task_id"))
                if not source or source["question"] != task["question"] or not source["gold_sql"]:
                    raise ValueError(f"Missing reference SQL for {task.get('task_id')}")
                sql = source["gold_sql"]
            if sql:
                templates = _templates(sql)
                if not templates:
                    raise ValueError(f"Unrecognized reference SQL for {task.get('task_id')}")
                self.templates.update(templates)

    def _question_matches(self, question):
        text, chars, words, unigrams = _features(question)
        return bool(text) and any(
            (test_text and test_text in text)
            or _jaccard(chars, test_chars) >= self.threshold
            or _jaccard(words, test_words) >= self.threshold
            or _jaccard(unigrams, test_unigrams) >= self.threshold
            for test_text, test_chars, test_words, test_unigrams in self.questions
        )

    def rejects(self, question, *sqls, task_id=None, response_text="", context_texts=()):
        self.checked += 1
        if task_id in self.ids:
            reason = "frozen_id"
        elif (self._question_matches(question) or (response_text and self._question_matches(response_text))
              or any(self._question_matches(text) for text in context_texts)):
            reason = "question_ngram"
        elif any(self.templates.intersection(_templates(sql)) for sql in sqls if sql):
            reason = "sql_template"
        else:
            return False
        self.reasons[reason] += 1
        return True

    def statistics(self):
        return {"checked": self.checked, "filtered": sum(self.reasons.values()),
                "by_reason": dict(self.reasons), "threshold": self.threshold}


def is_contaminated(question, sql, test_tasks, threshold=0.65):
    """Return whether either the question or SQL matches a held-out task."""
    return ContaminationFilter(test_tasks, threshold).rejects(question, sql)
