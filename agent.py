# -*- coding: utf-8 -*-
"""
会计智能体 · 主循环（手工实现的 tool-use 循环，不依赖任何第三方 Agent 框架）

流程：
  用户业务描述
    -> [强制] query_account_rules   （查规则）
    -> 生成分录
    -> [强制] check_balance          （验算）
    -> 不平衡则依据诊断自主纠错（System Prompt 引导 3 次，代码以轮数上限兜底）
    -> submit_entry                   （唯一出口，调用后本轮结束）

运行参数（/grill-me 逐项拍板）：
  MAX_TOOL_ROUNDS    = 5   全局工具轮数上限（方案 A：覆盖完整教学流程）
  MAX_SUBMIT_RETRIES = 1   未调用 submit_entry 时的提醒重试次数（方案 乙：严格优先 + 1 次重试 + 最终降级）
"""

import json
import os

import anthropic

from prompts import SYSTEM_PROMPT
from tools import TOOLS, execute_tool

MODEL = os.environ.get("ACCOUNTING_AGENT_MODEL", "deepseek-v4-flash")
MAX_TOKENS = 16000
MAX_TOOL_ROUNDS = 5
MAX_SUBMIT_RETRIES = 1
MAX_BALANCE_ATTEMPTS = 3  # 引导值：写入 System Prompt；真正的强制靠 MAX_TOOL_ROUNDS

REMINDER = (
    "注意：你尚未调用 submit_entry 提交最终会计分录。"
    "请立即整理你当前的结论（业务分析 + 分录 + 解释），调用 submit_entry 完成提交，不要再以纯文本收尾。"
)
FORCE_SUBMIT = (
    "这是系统发出的最终提醒：已达到最大工具调用轮数。"
    "请立即调用 submit_entry 提交你当前的最佳结论；如果借贷暂时无法平衡，"
    "请在 business_analysis 中如实说明差异与原因，仍然调用 submit_entry 提交。"
)
TRUNCATED_NOTE = "（你上一次输出被 token 上限截断）请基于已有结论继续，并调用 submit_entry 完成提交。"

# 给最后一个工具打上缓存控制（tools 前缀在循环内保持稳定，可命中 prompt cache）
TOOLS_FOR_API = [dict(t) for t in TOOLS]
TOOLS_FOR_API[-1]["cache_control"] = {"type": "ephemeral"}


def _text_of(blocks) -> str:
    """抽取可见文本（跳过 thinking / tool_use 等块）。"""
    return "\n".join(b.text for b in blocks if getattr(b, "type", None) == "text")


def _summary(obj, limit: int = 140) -> str:
    s = json.dumps(obj, ensure_ascii=False)
    return s if len(s) <= limit else s[:limit] + "…"


def run_agent(client: anthropic.Anthropic, business_description: str,
              model: str = MODEL, on_step=None) -> dict:
    """
    执行一次完整分析。

    返回 dict：
      kind      : "submitted" | "fallback_text" | "round_cap" | "refusal" | "error"
      data      : kind=="submitted" 时，含 business_analysis / entries / explanation
                  + 工具自动判定的 balanced / fund_flow / debit_total / credit_total
      last_text : 兜底显示的原始文本
      trace     : 每一步工具调用的 {tool, input, output} 轨迹
      rounds    : 实际 API 调用轮数
      usage     : 累计 token 用量
    """
    messages = [{"role": "user", "content": business_description}]
    trace = []
    usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    rounds = 0
    submit_retries = 0
    forced = False
    last_text = ""

    def call():
        """发起一次 API 调用并把完整响应（含 thinking/tool_use 块）追加进历史。"""
        nonlocal rounds, last_text
        rounds += 1
        resp = client.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": SYSTEM_PROMPT,
                     "cache_control": {"type": "ephemeral"}}],
            tools=TOOLS_FOR_API,
            messages=messages,
        )
        u = getattr(resp, "usage", None)
        if u is not None:
            for k in usage:
                usage[k] += getattr(u, k, 0) or 0
        # 追加完整 content（thinking 块也要原样回传，遵守 preserved thinking）
        messages.append({"role": "assistant", "content": resp.content})
        t = _text_of(resp.content)
        if t:
            last_text = t
        return resp

    def handle_tool_blocks(blocks):
        """执行本轮所有 tool_use 块，返回 submit 结果（若本轮提交）。"""
        results = []
        submitted = None
        for tb in blocks:
            try:
                output = execute_tool(tb.name, tb.input)
            except Exception as exc:  # 工具自身异常也不让循环崩溃
                output = {"error": f"工具执行异常：{exc!r}"}
            results.append({
                "type": "tool_result",
                "tool_use_id": tb.id,
                "content": json.dumps(output, ensure_ascii=False),
            })
            trace.append({"tool": tb.name,
                          "input": _summary(tb.input),
                          "output": _summary(output)})
            if on_step:
                on_step(tb.name, _summary(tb.input), _summary(output))
            if tb.name == "submit_entry":
                submitted = {**(tb.input if isinstance(tb.input, dict) else {}), **output}
        if results:
            # 所有 tool_result 放进同一条 user 消息（并行工具调用的正确姿势）
            messages.append({"role": "user", "content": results})
        return submitted

    def done(kind, **extra):
        return {"kind": kind, "trace": trace, "rounds": rounds,
                "usage": usage, "last_text": last_text, **extra}

    while True:
        # 到达轮数上限 -> 强制最后一次提交机会，然后无论结果如何收尾
        if rounds >= MAX_TOOL_ROUNDS:
            if forced:  # 强制消息已经发过一次，仍没提交 -> 收尾
                return done("round_cap")
            forced = True
            messages.append({"role": "user", "content": FORCE_SUBMIT})
            resp = call()
            blocks = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            submitted = handle_tool_blocks(blocks) if blocks else None
            if submitted is not None:
                return done("submitted", data=submitted)
            continue  # 进入下一轮，由 forced 分支收尾，不会无界追加

        resp = call()

        if resp.stop_reason == "refusal":
            return done("refusal")

        blocks = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
        if blocks:
            submitted = handle_tool_blocks(blocks)
            if submitted is not None:
                return done("submitted", data=submitted)
            continue

        # 本轮没有工具调用
        if resp.stop_reason == "max_tokens":
            messages.append({"role": "user", "content": TRUNCATED_NOTE})
            continue
        if resp.stop_reason == "end_turn":
            # 方案 乙：没调 submit_entry 就提醒重试，最多 1 次；仍失败则降级显示
            if submit_retries < MAX_SUBMIT_RETRIES:
                submit_retries += 1
                messages.append({"role": "user", "content": REMINDER})
                continue
            return done("fallback_text")

        return done("error", note=f"意外结束原因：{resp.stop_reason}")
