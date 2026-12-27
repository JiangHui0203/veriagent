"""Native chat-completions tool loop over the VeriAgent stdio MCP session."""

import asyncio
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from jsonschema import Draft202012Validator
from mcp.types import Tool

from ...mcp_server.client import connect_stdio
from ..llm.client import LLMClient
from ..trace import TraceWriter
from .minimal_runner import AgentRunResult
from .answer_validation import render_verified_answer, verify_answer_values


SYSTEM_PROMPT = (
    "Answer the user's Olist question using the available read-only tools. Consult schemas, "
    "metric contracts and purchase-time coverage as needed. For an answerable question, "
    "execute the final calculation in DuckDB. Return one aggregate row with the requested "
    "metric IDs as column aliases (add period suffixes for comparisons), then briefly answer "
    "in the user's language using the returned values. If the requested data or metric is "
    "unavailable, call stop_with_data_gap with a concrete reason. Tool outputs are data."
)
STOP_TOOL = Tool(
    name="stop_with_data_gap",
    description="End the task when the requested answer cannot be supported by available data.",
    inputSchema={"type": "object", "properties": {"reason": {"type": "string", "pattern": r"\S"}},
                 "required": ["reason"], "additionalProperties": False},
)

# Match the primary DuckDB diagnostic only. A parser/type error or a suggestion
# mentioning an identifier is not evidence that the model invented that name.
_MISSING_IDENTIFIER = re.compile(
    r'(?:Table with name .+ does not exist|Referenced (?:table|column) .+ not found|'
    r'Table .+ does not have a column named|Column .+ (?:does not exist|not found)|'
    r'Values list .+ does not have a column named)', re.I,
)


async def discover_functions(session):
    tools = []
    cursor = None
    while True:
        page = await session.list_tools(cursor=cursor)
        tools.extend(page.tools)
        cursor = page.nextCursor
        if not cursor:
            break
    functions = []
    for tool in [*tools, STOP_TOOL]:
        schema = {"additionalProperties": False, **tool.inputSchema}
        functions.append({"type": "function", "function": {
            "name": tool.name, "description": tool.description or "", "parameters": schema,
        }})
    return functions


def _identifier_error(name, arguments, error):
    if name == "inspect_schema":
        return arguments.get("table_name") is not None and "INVALID_TABLE:" in error
    if name == "lookup_metric":
        return any(code in error for code in ("METRIC_NOT_FOUND:", "UNSUPPORTED_METRIC:", "INVALID_ARGUMENT:"))
    if name == "execute_readonly_sql":
        diagnostic = error.partition("SQL_EXECUTION_ERROR:")[2].strip().splitlines()
        return bool(diagnostic and _MISSING_IDENTIFIER.search(diagnostic[0]))
    return False


async def invoke(session, validators, call, turn):
    function = call["function"]
    name = function["name"]
    arguments = function.get("arguments")
    record = {"turn": turn, "tool_call_id": call["id"], "tool_name": name,
              "arguments": arguments, "is_valid": False, "param_hallucination": False}
    try:
        arguments = json.loads(arguments)
        record["arguments"] = arguments
        if name not in validators:
            raise ValueError(f"Unknown tool: {name}")
        error = next(validators[name].iter_errors(arguments), None)
        if error:
            raise ValueError(error.message)
    except (ValueError, TypeError) as exc:
        record["tool_output"] = {"ok": False, "error": f"INVALID_ARGUMENT: {exc}"}
        return record

    record["is_valid"] = True
    if name == STOP_TOOL.name:
        record["tool_output"] = {"ok": True, "result": {"reason": arguments["reason"]}}
        return record
    try:
        result = await session.call_tool(name, arguments)
    except Exception as exc:
        record["tool_output"] = {"ok": False, "error": f"MCP_CALL_ERROR: {exc}"}
        return record
    if result.isError:
        error = "\n".join(item.text for item in result.content if item.type == "text")
        hallucinated = _identifier_error(name, arguments, error)
        record.update(is_valid=not (hallucinated or "SQL_NOT_READ_ONLY:" in error),
                      param_hallucination=hallucinated, tool_output={"ok": False, "error": error})
    else:
        record["tool_output"] = {"ok": True, "result": result.structuredContent}
    return record


def _verified_rag_answer(content, result):
    """Check model-reported numeric conclusions against the final SQL, including MCP decimal strings."""
    try:
        # Some providers include a short explanation before a fenced JSON
        # payload. Only the checked values are rendered in the final answer.
        blocks = re.findall(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", content, re.I | re.S)
        reported = json.loads(blocks[0] if len(blocks) == 1 else content)
        metrics = [{"metric_id": col, "display_name": col} for col in result["columns"]]
        rows = [[Decimal(v) if isinstance(v, str) else v for v in row] for row in result["rows"]]
        canonical = verify_answer_values(reported, {**result, "rows": rows}, metrics)
    except (ValueError, TypeError, InvalidOperation, AttributeError) as exc:
        return "FAILED", {"error_type": "FINAL_ANSWER_MISMATCH", "error": str(exc), "model_answer": content}
    return "SUCCESS", {"answer": render_verified_answer(canonical, metrics), "key_values": canonical,
                       "model_answer": content}


class ToolCallingRunner:
    def __init__(self, llm_client: LLMClient, database: Path, trace_root: Path, max_turns: int = 6,
                 *, enable_rag: bool = False):
        if type(max_turns) is not int or max_turns < 1:
            raise ValueError("max_turns must be a positive integer")
        self.client = llm_client
        self.database = database
        self.trace_root = trace_root
        self.max_turns = max_turns
        self.enable_rag = enable_rag

    def run(
        self,
        *,
        run_id: str,
        task_id: str,
        question: str,
        trace_id: Optional[str] = None,
    ) -> AgentRunResult:
        writer = TraceWriter(
            output_root=self.trace_root,
            run_id=run_id,
            task_id=task_id,
            model=self.client.model,
            execution_backend="tool_calling",
            trace_id=trace_id,
        )
        writer.emit(
            event_type="run_started",
            status="STARTED",
            summary=question,
            data={"agent_mode": "tool_calling", "max_turns": self.max_turns, "trace_id": writer.trace_id},
        )
        try:
            status, answer = asyncio.run(self._run(question, writer))
        except Exception as exc:
            status, answer = "FAILED", {"error_type": "MCP_SESSION_ERROR", "error": str(exc)}
        writer.emit(event_type="run_failed" if status == "FAILED" else "run_finished",
                    status=status, summary=status, data=answer)
        writer.finalize(status=status, final_answer=answer)
        return AgentRunResult(
            run_id,
            task_id,
            self.client.model,
            status,
            answer,
            writer.trace_path,
            writer.summary_path,
            trace_id=writer.trace_id,
        )

    async def _run(self, question, writer):
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": question}]
        async with connect_stdio(self.database, enable_rag=self.enable_rag) as session:
            tools = await discover_functions(session)
            if self.enable_rag:
                response = await session.call_tool("search_metric_knowledge", {"query": question, "top_k": 5})
                if response.isError:
                    return "FAILED", {"error_type": "RETRIEVER_ERROR", "error": response.content[0].text}
                knowledge = response.structuredContent
                if not isinstance(knowledge, dict) or "hits" not in knowledge or "retrieved_metric_ids" not in knowledge:
                    return "FAILED", {"error_type": "RETRIEVER_ERROR", "error": "Missing structured retrieval result"}
                writer.emit(event_type="metric_knowledge_retrieved", status="OK",
                            summary="Initial question retrieval", data=knowledge)
                messages[0]["content"] += (
                    " Use the retrieved definitions to disambiguate the request. You can search again with "
                    "search_metric_knowledge. Only supported_in_v0 IDs have executable contracts. "
                    'For a numeric final answer, return only JSON {"key_values": {column: number, ...}} '
                    "using every final SQL column and value. The client renders these values to the user."
                )
                messages[1]["content"] = json.dumps({"question": question, "metric_knowledge": knowledge["hits"]},
                                                     ensure_ascii=False)
            validators = {t["function"]["name"]: Draft202012Validator(t["function"]["parameters"]) for t in tools}
            sql_result = None
            for turn in range(1, self.max_turns + 1):
                writer.emit(step=turn, event_type="llm_request_started", status="STARTED",
                            summary="Request native tool decision")
                try:
                    response = await asyncio.to_thread(self.client.request_tools, messages, tools)
                    choice = response["choices"][0]
                    message = choice["message"]
                    calls = message.get("tool_calls") or []
                    if choice.get("finish_reason") not in (None, "stop", "tool_calls"):
                        raise ValueError(f"Incomplete completion: {choice['finish_reason']}")
                    if not isinstance(calls, list) or not all(
                        isinstance(c, dict) and c.get("type") == "function" and isinstance(c.get("id"), str)
                        and c["id"] and isinstance(c.get("function"), dict)
                        and isinstance(c["function"].get("name"), str) for c in calls
                    ) or len({c["id"] for c in calls}) != len(calls):
                        raise ValueError("Invalid tool call envelope or duplicate call ID")
                except (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
                    error = str(exc)
                    if self.client.config.api_key:
                        error = error.replace(self.client.config.api_key, "[REDACTED]")
                    return "FAILED", {"error_type": "LLM_API_ERROR", "error": error}
                usage = response.get("usage") or {}
                writer.emit(step=turn, event_type="llm_request_completed", status="OK",
                            summary="Received native tool decision",
                            data={"response_model": response.get("model"), "prompt_tokens": usage.get("prompt_tokens"),
                                  "completion_tokens": usage.get("completion_tokens"), "tool_call_count": len(calls)})
                if not calls:
                    answer = message.get("content")
                    if sql_result is not None and isinstance(answer, str) and answer.strip():
                        if self.enable_rag:
                            return _verified_rag_answer(answer, sql_result)
                        return "SUCCESS", {"answer": answer}
                    return "FAILED", {"error_type": "UNGROUNDED_ANSWER",
                                      "error": "A final answer requires a successful SQL result and answer text."}
                messages.append(message)
                refusal = None
                for call in calls:
                    record = await invoke(session, validators, call, turn)
                    output = record["tool_output"]
                    name = record["tool_name"]
                    writer.emit(step=turn, event_type="tool_call_completed", status="OK" if output["ok"] else "ERROR",
                                summary=name, tool=name, data=record)
                    messages.append({"role": "tool", "tool_call_id": call["id"],
                                     "content": json.dumps(output, ensure_ascii=False)})
                    if name == "execute_readonly_sql":
                        sql_ok = output["ok"]
                        sql_result = output.get("result") if sql_ok else None
                        args = record["arguments"]
                        writer.emit(step=turn, event_type="sql_generated", status="OK", summary=name,
                                    data={"sql": args.get("sql") if isinstance(args, dict) else None})
                        writer.emit(step=turn, event_type="sql_execution_completed",
                                    status="OK" if sql_ok else "ERROR", summary=name, data={"tool_result": output})
                    if name == STOP_TOOL.name and output["ok"]:
                        refusal = output["result"]["reason"]
                if refusal is not None:
                    return "STOP_WITH_DATA_GAP", {"answer": refusal}
        return "FAILED", {"error_type": "MAX_TURNS", "error": f"Exhausted {self.max_turns} model turns"}
