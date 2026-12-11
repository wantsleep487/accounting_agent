# -*- coding: utf-8 -*-
"""
会计业务分析与分录智能体 —— 工具层
=====================================
三个工具 + 写死的规则字典：

  1. query_account_rules —— 根据业务关键词查询标准借贷记账规则（强制前置查询）
  2. check_balance       —— 验算一组分录的借贷是否平衡，返回带诊断信息的明细
  3. submit_entry        —— 最终提交；资金流入/流出性质由本工具按分录自动判定

设计决策（来自 /grill-me 逐项拍板）：
  - 分录不平衡时：自主纠错 + 限次重试（System Prompt 引导 3 次，代码用轮数上限兜底）
  - 规则查询：强制先查（System Prompt 层强制；工具内部做多关键词模糊匹配）
  - 最终出口：submit_entry 结构化提交（严格重试：未提交 → 提醒重试 1 次 → 降级显示）
"""

import json
from decimal import Decimal

# ---------------------------------------------------------------------------
# 共享的「分录」JSON Schema：check_balance 与 submit_entry 复用同一份结构
# ---------------------------------------------------------------------------
ENTRY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "account":   {"type": "string", "description": "会计科目全称，例如：银行存款、短期借款"},
        "direction": {"type": "string", "enum": ["借", "贷"], "description": "借贷方向"},
        "amount":    {"type": "number", "description": "金额，单位：元（正数）"},
    },
    "required": ["account", "direction", "amount"],
}

TOOLS = [
    {
        "name": "query_account_rules",
        "description": (
            "根据业务描述或其中的关键词，查询标准借贷记账规则（写死的规则库）。"
            "【强制】在生成任何会计分录之前，你必须先调用本工具获取参考规则。"
            "传入业务描述、业务类型或关键词均可（如：短期借款、赊购、赊销、收回应收账款、"
            "支付费用、固定资产、折旧、投入资本、现金股利、提现、报销）。"
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "business_type": {
                    "type": "string",
                    "description": "业务类型或关键词，例如『公司向银行借入短期借款10万元存入银行』或『短期借款』",
                }
            },
            "required": ["business_type"],
        },
    },
    {
        "name": "check_balance",
        "description": (
            "验算一组会计分录的借贷是否平衡，返回借贷合计与诊断信息（差异、问题条目）。"
            "在调用 submit_entry 提交之前，你必须调用本工具验算。若返回 balanced=false，"
            "必须依据 diagnosis 自主纠错（检查金额、科目方向、是否漏项），修正后重新调用本工具，"
            "最多自主纠错 3 次。"
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "entries": {
                    "type": "array",
                    "items": ENTRY_SCHEMA,
                    "description": "待验算的会计分录列表（每条：account / direction / amount）",
                }
            },
            "required": ["entries"],
        },
    },
    {
        "name": "submit_entry",
        "description": (
            "【最终提交】提交本次分析的最终结果：业务分析 + 会计分录 + 教学解释。"
            "调用本工具即代表本次分析结束，之后不要再做任何输出。"
            "资金流入/流出性质由系统根据分录中的银行存款/库存现金方向自动判定，你无需（也不应）自行断言。"
            "务必在调用本工具之前完成 query_account_rules 与 check_balance。"
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "business_analysis": {
                    "type": "string",
                    "description": "对经济业务的分析：识别出的业务实质、涉及的会计要素与科目，以及判断依据",
                },
                "entries": {
                    "type": "array",
                    "items": ENTRY_SCHEMA,
                    "description": "最终会计分录（已通过 check_balance 验算的版本）",
                },
                "explanation": {
                    "type": "string",
                    "description": "给用户的分录解释（教学口吻）：为什么借该科目、为什么贷该科目",
                },
            },
            "required": ["business_analysis", "entries", "explanation"],
        },
    },
]

# ---------------------------------------------------------------------------
# 写死的规则字典（模拟标准借贷记账规则库）
# ---------------------------------------------------------------------------
RULES = [
    {
        "business_type": "短期借款",
        "keywords": ["短期借款", "银行借款"],
        "debit": "银行存款",
        "credit": "短期借款",
        "note": "向银行借入短期借款并存入银行：银行存款（资产）增加记借方，短期借款（负债）增加记贷方。",
    },
    {
        "business_type": "长期借款",
        "keywords": ["长期借款"],
        "debit": "银行存款",
        "credit": "长期借款",
        "note": "借入期限超过一年的款项：银行存款（资产）增加记借方，长期借款（负债）增加记贷方。",
    },
    {
        "business_type": "赊购存货",
        "keywords": ["赊购", "采购", "购入存货", "购买原材料", "购进"],
        "debit": "存货",
        "credit": "应付账款",
        "note": "赊购存货（原材料、库存商品等）：存货（资产）增加记借方，应付账款（负债）增加记贷方。",
    },
    {
        "business_type": "现购存货",
        "keywords": ["现购", "现金采购"],
        "debit": "存货",
        "credit": "银行存款",
        "note": "以货币资金现购存货：存货（资产）增加记借方，银行存款（资产）减少记贷方。",
    },
    {
        "business_type": "赊销商品",
        "keywords": ["赊销", "销售商品", "卖出", "出售商品"],
        "debit": "应收账款",
        "credit": "主营业务收入",
        "note": "赊销商品确认收入：应收账款（资产）增加记借方，主营业务收入（收入）增加记贷方。"
               "同时需结转成本：借 主营业务成本，贷 存货；若涉及增值税还应贷记应交税费—应交增值税（销项税额）。",
    },
    {
        "business_type": "收回应收账款",
        "keywords": ["收回应收", "收回货款", "收到欠款", "款项收回"],
        "debit": "银行存款",
        "credit": "应收账款",
        "note": "收回应收账款：银行存款（资产）增加记借方，应收账款（资产）减少记贷方。",
    },
    {
        "business_type": "支付费用",
        "keywords": ["水电费", "办公费", "租金", "差旅费", "支付工资", "支付费用"],
        "debit": "管理费用",
        "credit": "银行存款",
        "note": "以银行存款支付费用：管理费用（费用）增加记借方，银行存款（资产）减少记贷方。"
               "销售相关费用记销售费用，生产车间费用记制造费用，利息支出记财务费用。",
    },
    {
        "business_type": "固定资产购入",
        "keywords": ["固定资产", "购买设备", "购置设备", "购入机器"],
        "debit": "固定资产",
        "credit": "银行存款",
        "note": "购入固定资产：固定资产（资产）增加记借方，银行存款（资产）减少记贷方；若为赊购则贷方为应付账款。",
    },
    {
        "business_type": "计提折旧",
        "keywords": ["折旧", "计提折旧"],
        "debit": "管理费用",
        "credit": "累计折旧",
        "note": "计提固定资产折旧：管理费用（费用）增加记借方，累计折旧（固定资产备抵）增加记贷方。生产用固定资产折旧计入制造费用。",
    },
    {
        "business_type": "股东投入资本",
        "keywords": ["投入资本", "实收资本", "股东出资", "收到投资", "增资"],
        "debit": "银行存款",
        "credit": "实收资本",
        "note": "股东投入资本：银行存款（资产）增加记借方，实收资本（所有者权益）增加记贷方。",
    },
    {
        "business_type": "宣告发放现金股利",
        "keywords": ["宣告发放", "现金股利", "分配股利", "分红"],
        "debit": "利润分配",
        "credit": "应付股利",
        "note": "宣告发放现金股利：利润分配（所有者权益）减少记借方，应付股利（负债）增加记贷方。",
    },
    {
        "business_type": "提取备用金（提现）",
        "keywords": ["备用金", "提现", "取现", "提取现金"],
        "debit": "库存现金",
        "credit": "银行存款",
        "note": "从银行提取现金备用：库存现金（资产）增加记借方，银行存款（资产）减少记贷方。",
    },
    {
        "business_type": "以现金报销",
        "keywords": ["报销"],
        "debit": "管理费用",
        "credit": "库存现金",
        "note": "以现金报销费用：管理费用（费用）增加记借方，库存现金（资产）减少记贷方。",
    },
    {
        "business_type": "借款（期限未明确）",
        "keywords": ["借款"],
        "debit": "银行存款",
        "credit": "短期借款/长期借款（按期限判断）",
        "note": "向银行借入款项：银行存款增加记借方；一年以内到期记短期借款，超过一年记长期借款（贷方）。",
    },
]

HINT = (
    "未找到匹配规则。请依据《企业会计准则》自行分析，注意『有借必有贷，借贷必相等』。"
    "可尝试的关键词示例：借款、赊购、赊销、收回应收、支付费用、固定资产、折旧、投入资本、股利、提现、报销。"
)

# ---------------------------------------------------------------------------
# 工具实现
# ---------------------------------------------------------------------------
DIRECTION_ALIASES = {
    "借": "借", "贷": "贷",
    "借方": "借", "贷方": "贷",
    "debit": "借", "credit": "贷",
    "dr": "借", "cr": "贷",
}


def _fmt(d: Decimal) -> str:
    return f"{d:,.2f}"


def query_account_rules(business_type: str) -> dict:
    """按关键词模糊匹配规则库，返回命中的规则（最相关者在前）。"""
    text = (business_type or "").strip()
    if not text:
        return {"matched": False, "rules": [], "hint": HINT}
    hits = []
    for idx, rule in enumerate(RULES):
        matched = [kw for kw in rule["keywords"] if kw and kw in text]
        if matched:
            hits.append((idx, matched, rule))
    if not hits:
        return {"matched": False, "rules": [], "hint": HINT}
    # 匹配关键词数越多越靠前；相同时按规则库顺序（更具体的规则在前）
    hits.sort(key=lambda item: (len(item[1]), -item[0]), reverse=True)
    return {
        "matched": True,
        "rules": [
            {
                "business_type": rule["business_type"],
                "matched_keywords": matched,
                "debit": rule["debit"],
                "credit": rule["credit"],
                "note": rule["note"],
            }
            for _, matched, rule in hits
        ],
        "hint": "以上为匹配到的记账规则，请据此并结合业务实质判断；若存在多条，取最相关者。",
    }


def check_balance(entries: list) -> dict:
    """验算分录借贷是否平衡，返回借贷合计、差异与可辅助纠错的诊断信息。"""
    problems = []
    debit_total = Decimal("0")
    credit_total = Decimal("0")
    details = []
    entries = entries if isinstance(entries, list) else []

    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            problems.append(f"第 {i + 1} 条不是合法的分录对象")
            continue
        account = str(e.get("account") or "").strip()
        raw_dir = e.get("direction")
        direction = DIRECTION_ALIASES.get(str(raw_dir).strip().lower()) if raw_dir is not None else None
        try:
            amount = Decimal(str(e.get("amount")))
        except Exception:
            amount = Decimal("0")
            problems.append(f"第 {i + 1} 条金额无法解析：{e.get('amount')!r}")
        if not account:
            problems.append(f"第 {i + 1} 条缺少科目名称")
        if direction is None:
            problems.append(f"第 {i + 1} 条方向非法：{raw_dir!r}（应为 借/贷）")
        if amount <= 0:
            problems.append(f"第 {i + 1} 条金额必须为正数，当前：{amount}")
        if direction == "借":
            debit_total += amount
        elif direction == "贷":
            credit_total += amount
        details.append({
            "account": account or "（空）",
            "direction": direction or "（空）",
            "amount": float(amount),
        })

    difference = debit_total - credit_total
    balanced = (not problems) and difference == 0

    if problems:
        diagnosis = "分录格式存在问题：" + "；".join(problems) + "。请修正后重新验算。"
    elif balanced:
        diagnosis = f"借贷平衡：借方总额 = 贷方总额 = {_fmt(debit_total)} 元。"
    else:
        side = "借方" if difference > 0 else "贷方"
        diagnosis = (
            f"借贷不平衡：借方总额 {_fmt(debit_total)} 元，贷方总额 {_fmt(credit_total)} 元，"
            f"差异 {_fmt(abs(difference))} 元（{side}多计）。请检查各条金额与方向后重新验算。"
        )

    return {
        "balanced": balanced,
        "debit_total": float(debit_total),
        "credit_total": float(credit_total),
        "difference": float(difference),
        "diagnosis": diagnosis,
        "entry_count": len(details),
        "details": details,
        "errors": problems,
    }


CASH_ACCOUNTS = ("银行存款", "库存现金")


def submit_entry(business_analysis: str, entries: list, explanation: str) -> dict:
    """最终提交：合并验算结果，并按分录自动判定资金流入/流出性质。"""
    entries = entries if isinstance(entries, list) else []
    balance = check_balance(entries)

    cash = [e for e in entries if str(e.get("account") or "").strip() in CASH_ACCOUNTS]
    inflow = sum(
        (Decimal(str(e.get("amount") or "0"))
         for e in cash
         if DIRECTION_ALIASES.get(str(e.get("direction")).strip().lower()) == "借"),
        Decimal("0"),
    )
    outflow = sum(
        (Decimal(str(e.get("amount") or "0"))
         for e in cash
         if DIRECTION_ALIASES.get(str(e.get("direction")).strip().lower()) == "贷"),
        Decimal("0"),
    )

    if inflow and not outflow:
        fund_flow, note = "资金流入", "分录中银行存款/库存现金为借方增加，判定为资金流入。"
    elif outflow and not inflow:
        fund_flow, note = "资金流出", "分录中银行存款/库存现金为贷方减少，判定为资金流出。"
    elif inflow and outflow:
        fund_flow, note = "资金流入与流出并存", "分录同时包含银行存款/库存现金的借方增加与贷方减少。"
    else:
        fund_flow, note = "不涉及货币资金", "分录未涉及银行存款/库存现金，无直接的货币资金流入/流出。"

    return {
        "accepted": True,
        "balanced": balance["balanced"],
        "balance_detail": balance["diagnosis"],
        "debit_total": balance["debit_total"],
        "credit_total": balance["credit_total"],
        "fund_flow": fund_flow,
        "fund_flow_note": note,
        "entry_count": len(entries),
        "summary": (
            f"已接收 {len(entries)} 条分录；借贷{'平衡' if balance['balanced'] else '不平衡'}；"
            f"资金性质：{fund_flow}。本次分析结束。"
        ),
    }


def execute_tool(name: str, arguments) -> dict:
    """工具分发：主循环只认识这个入口。"""
    arguments = arguments if isinstance(arguments, dict) else {}
    if name == "query_account_rules":
        return query_account_rules(str(arguments.get("business_type") or ""))
    if name == "check_balance":
        return check_balance(arguments.get("entries") or [])
    if name == "submit_entry":
        return submit_entry(
            str(arguments.get("business_analysis") or ""),
            arguments.get("entries") or [],
            str(arguments.get("explanation") or ""),
        )
    return {"error": f"未知工具：{name}"}
