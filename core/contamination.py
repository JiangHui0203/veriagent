"""Pure Kernel (L0) contamination guard supporting single- and multi-suite eval protection."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import re
from typing import Any, Callable, Iterable, Optional
import unicodedata

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, traverse_scope


# Longest Olist/business terms first. Han characters without a dictionary entry remain
# individual tokens, so Chinese needs neither whitespace nor a segmenter.
_WORDS = re.compile(
    r"客户支付金额|商品销售额|真实消费者|购买时间|客户|支付|金额|订单|签收|统计|商品|运费|"
    r"数据库|数据来源|多少|获取|限定|均值|评分|"
    r"[a-z]+(?:_[a-z]+)*|[0-9]+|[^\W_]",
    re.UNICODE,
)
_FUNCTION_WORDS = {"统计", "的", "从", "在", "内", "为", "是", "多少", "获取", "限定"}


def _bigrams(sequence):
    return frozenset(zip(sequence, sequence[1:])) or frozenset((x,) for x in sequence)


@lru_cache(maxsize=4096)
def extract_question_features(question: str):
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


def _jaccard(left, right) -> float:
    intersection = len(left & right)
    return intersection / (len(left) + len(right) - intersection) if intersection else 0.0


def canonicalize_sql_template(query: exp.Query) -> str:
    """Keep physical tables, columns and operators; abstract literals and aliases."""
    normalize_identifiers(query, dialect="duckdb")
    projections = {}
    for scope in traverse_scope(query):
        projections[scope] = {name: f"_col{i}" for i, name in enumerate(scope.expression.named_selects)}
        sources = {name: source for name, (_, source) in scope.selected_sources.items()}
        for column in scope.columns:
            candidates = [sources.get(column.table)] if column.table else sources.values()
            names = {
                projections[s][column.name]
                for s in candidates
                if isinstance(s, Scope) and column.name in projections.get(s, {})
            }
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
    for node in list(query.find_all(exp.And)):
        if not isinstance(node.parent, exp.And):
            terms = sorted(node.flatten(), key=lambda term: term.sql(comments=False))
            node.replace(exp.and_(*terms, wrap=False))
    return query.sql(dialect="duckdb", comments=False)


@lru_cache(maxsize=4096)
def extract_sql_templates(sql: Optional[str]) -> frozenset[str]:
    if not sql:
        return frozenset()
    try:
        return frozenset(
            canonicalize_sql_template(query)
            for query in parse(sql, read="duckdb")
            if isinstance(query, exp.Query)
        )
    except SqlglotError:
        return frozenset()


class ContaminationFilter:
    """Index held-out task sets once and screen candidate prompts/SQLs as a hard gate."""

    def __init__(
        self,
        test_tasks: Iterable[dict[str, Any]],
        threshold: float = 0.65,
        *,
        sql_fallback_loader: Optional[Callable[[], dict[str, dict[str, Any]]]] = None,
    ) -> None:
        if not 0 < threshold <= 1:
            raise ValueError("threshold must be in (0, 1]")
        self.threshold = threshold
        self.ids: set[str] = set()
        self.questions: list[tuple[Any, ...]] = []
        self.templates: set[str] = set()
        self.checked = 0
        self.reasons: Counter[str] = Counter()
        self._sql_fallback_loader = sql_fallback_loader
        self._fallback_cache: Optional[dict[str, dict[str, Any]]] = None
        self.add_tasks(test_tasks)

    def add_tasks(self, tasks: Iterable[dict[str, Any]]) -> None:
        for task in tasks:
            if task.get("task_id"):
                self.ids.add(str(task["task_id"]))
            question = task.get("question")
            if isinstance(question, str) and question.strip():
                self.questions.append(extract_question_features(question))
            sql = task.get("gold_sql", task.get("sql"))
            if task.get("is_answerable") and not sql and self._sql_fallback_loader is not None:
                if self._fallback_cache is None:
                    self._fallback_cache = self._sql_fallback_loader()
                source = self._fallback_cache.get(task.get("task_id"))
                if not source or source.get("question") != question or not source.get("gold_sql"):
                    raise ValueError(f"Missing reference SQL for {task.get('task_id')}")
                sql = source["gold_sql"]
            if sql:
                templates = extract_sql_templates(sql)
                if not templates:
                    raise ValueError(f"Unrecognized reference SQL for {task.get('task_id')}")
                self.templates.update(templates)

    def _question_matches(self, question: str) -> bool:
        text, chars, words, unigrams = extract_question_features(question)
        return bool(text) and any(
            (test_text and test_text in text)
            or _jaccard(chars, test_chars) >= self.threshold
            or _jaccard(words, test_words) >= self.threshold
            or _jaccard(unigrams, test_unigrams) >= self.threshold
            for test_text, test_chars, test_words, test_unigrams in self.questions
        )

    def rejects(self, question, *sqls, task_id=None, response_text="", context_texts=()) -> bool:
        self.checked += 1
        if task_id in self.ids:
            reason = "frozen_id"
        elif (
            self._question_matches(question)
            or (response_text and self._question_matches(response_text))
            or any(self._question_matches(text) for text in context_texts)
        ):
            reason = "question_ngram"
        elif any(self.templates.intersection(extract_sql_templates(sql)) for sql in sqls if sql):
            reason = "sql_template"
        else:
            return False
        self.reasons[reason] += 1
        return True

    def statistics(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "filtered": sum(self.reasons.values()),
            "by_reason": dict(self.reasons),
            "threshold": self.threshold,
        }


class MultiBenchmarkContaminationGuard:
    """Screen training candidates simultaneously against all protected evaluation suites."""

    def __init__(self, threshold: float = 0.65) -> None:
        if not 0 < threshold <= 1:
            raise ValueError("threshold must be in (0, 1]")
        self.threshold = threshold
        self._suites: dict[str, ContaminationFilter] = {}
        self.checked = 0
        self.reasons: Counter[str] = Counter()
        self.by_suite: Counter[str] = Counter()

    def register_suite(self, suite_name: str, tasks: Iterable[dict[str, Any]]) -> None:
        if not suite_name.strip():
            raise ValueError("suite_name must be non-empty")
        self._suites[suite_name] = ContaminationFilter(tasks, threshold=self.threshold)

    @property
    def suite_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._suites))

    def rejects(self, question, *sqls, task_id=None, response_text="", context_texts=()) -> bool:
        self.checked += 1
        for suite_name, filt in self._suites.items():
            before = dict(filt.reasons)
            if filt.rejects(
                question,
                *sqls,
                task_id=task_id,
                response_text=response_text,
                context_texts=context_texts,
            ):
                self.by_suite[suite_name] += 1
                for key, val in filt.reasons.items():
                    if val > before.get(key, 0):
                        self.reasons[key] += 1
                return True
        return False

    def statistics(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "filtered": sum(self.reasons.values()),
            "by_reason": dict(self.reasons),
            "by_suite": dict(self.by_suite),
            "checked_suites": list(self.suite_names),
            "threshold": self.threshold,
        }
