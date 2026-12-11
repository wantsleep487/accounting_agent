# -*- coding: utf-8 -*-
"""
会计业务分析与分录智能体 —— Streamlit 前端
运行：streamlit run app.py
"""

import os

import anthropic
import pandas as pd
import streamlit as st

from agent import run_agent, MAX_TOOL_ROUNDS, MAX_SUBMIT_RETRIES

st.set_page_config(page_title="会计业务分析与分录智能体", page_icon="📒", layout="wide")

PRICE_PER_MT = {
    "claude-opus-5-5":   (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5":  (0.1, 0.5),
    "deepseek-v4-flash": (0.0, 0.0),
}
DEFAULT_BASE_URL = os.environ.get("ACCOUNTING_AGENT_BASE_URL", "https://token.nbu.edu.cn")
DEFAULT_MODEL = os.environ.get("ACCOUNTING_AGENT_MODEL", "deepseek-v4-flash")
EXAMPLES = [
    "公司向银行借入短期借款10万元存入银行",
    "公司赊购原材料一批，价款5万元，款项暂未支付",
    "公司赊销商品一批，售价8万元，款项未收到",
    "以银行存款支付本月水电费3,000元",
    "公司购入一台设备，价款20万元，以银行存款支付",
    "股东以货币资金向公司增资50万元，已存入银行",
    "公司宣告发放现金股利2万元（尚未支付）",
    "从银行提取现金5,000元备用",
    "计提本月固定资产折旧1,200元（管理部门使用）",
    "收回应收账款6万元，款项已存入银行",
]

# ---------------- 会话状态 ----------------
if "history" not in st.session_state:
    st.session_state.history = []
if "desc" not in st.session_state:
    st.session_state.desc = ""
if "base_url" not in st.session_state:
    st.session_state.base_url = DEFAULT_BASE_URL
if "model" not in st.session_state:
    st.session_state.model = DEFAULT_MODEL


def _render_result(result: dict, model: str) -> None:
    """把一次分析结果渲染成完整页面段落（结果区与历史记录共用）。"""
    kind = result.get("kind")
    trace = result.get("trace", [])
    usage = result.get("usage", {})
    st.divider()

    if kind == "submitted":
        d = result["data"]
        st.subheader("🧾 业务分析")
        st.markdown(d.get("business_analysis") or "（空）")

        st.subheader("📊 会计分录")
        entries = d.get("entries") or []
        if entries:
            df = pd.DataFrame(entries)
            try:  # 借红贷蓝，便于教学阅读
                styled = df.style.apply(
                    lambda row: [
                        "color:#c0392b;font-weight:700" if row.direction == "借"
                        else ("color:#2471a3" if row.direction == "贷" else "") for _ in row
                    ],
                    axis=1,
                )
            except Exception:
                styled = df
            st.dataframe(
                styled,
                hide_index=True,
                use_container_width=True,
                column_config={
                    "account": st.column_config.TextColumn("会计科目"),
                    "direction": st.column_config.TextColumn("方向"),
                    "amount": st.column_config.NumberColumn("金额（元）", format="%.2f"),
                },
            )
        else:
            st.warning("未收到任何分录。")

        c1, c2, c3 = st.columns(3)
        c1.metric("借方合计", f"{d.get('debit_total', 0):,.2f} 元")
        c2.metric("贷方合计", f"{d.get('credit_total', 0):,.2f} 元")
        c3.metric("资金性质", d.get("fund_flow", "—"))
        if d.get("balanced"):
            st.success("✅ 借贷平衡")
        else:
            st.error("❌ 借贷不平衡：" + (d.get("balance_detail") or ""))

        st.subheader("📖 业务解释")
        st.markdown(d.get("explanation") or "（空）")

    elif kind == "fallback_text":
        st.warning("⚠️ 智能体未按规范调用 submit_entry，以下为原始输出（降级显示）：")
        st.write(result.get("last_text") or "（无输出）")
    elif kind == "round_cap":
        st.warning("⚠️ 已达到最大工具轮数，智能体未能在时限内提交结构化结果。以下为最后输出：")
        st.write(result.get("last_text") or "（无输出）")
    elif kind == "refusal":
        st.warning("🛡️ 本次请求被模型安全策略拒绝，未产生分录。")
    else:
        st.error("⚠️ 分析未正常完成：" + (result.get("note") or result.get("last_text") or ""))

    # ---------------- 行为轨迹 + 用量 ----------------
    with st.expander(f"🤖 智能体行为轨迹（{len(trace)} 步）"):
        if trace:
            for i, step in enumerate(trace, 1):
                st.markdown(f"**{i}. `{step['tool']}`**")
                st.code(f"输入：{step['input']}\n输出：{step['output']}")
        else:
            st.caption("无工具调用。")

    tot_in = usage.get("input_tokens", 0)
    tot_out = usage.get("output_tokens", 0)
    inp_p, out_p = PRICE_PER_MT.get(model, (0.0, 0.0))
    est = tot_in / 1e6 * inp_p + tot_out / 1e6 * out_p
    st.caption(
        f"本轮调用 {result.get('rounds', 0)} 次 API，输入 {tot_in:,} / 输出 {tot_out:,} tokens，"
        f"估算费用 ≈ ${est:.4f}"
    )


# ---------------- 侧边栏 ----------------
with st.sidebar:
    st.title("⚙️ 配置")
    api_key = st.text_input(
        "Anthropic API Key",
        type="password",
        help="留空则依次使用环境变量 ANTHROPIC_API_KEY，或 ant auth login 登录凭据。",
    )
    base_url = st.text_input(
        "API 网关地址（Base URL）",
        value=st.session_state.base_url,
        help="第三方/代理网关地址，如 https://token.nbu.edu.cn；留空则使用 Anthropic 官方接口。",
    )
    st.session_state.base_url = base_url.strip()
    model = st.text_input(
        "模型",
        value=st.session_state.model,
        help="填写网关支持的模型名，如 deepseek-v4-flash。",
    )
    st.session_state.model = model.strip()
    st.caption(f"工具轮数上限：{MAX_TOOL_ROUNDS}　提交提醒重试：{MAX_SUBMIT_RETRIES}")
    with st.expander("ℹ️ 关于本系统"):
        st.markdown(
            "- **自主纠错**：分录不平衡时，智能体依据 `check_balance` 的诊断自主修正（引导 3 次，轮数兜底）。\n"
            "- **强制查规则**：产出分录前必须先调用 `query_account_rules`。\n"
            "- **结构化出口**：最终必须调用 `submit_entry` 提交；未调用则提醒重试 1 次，仍失败降级显示原始输出。\n"
            "- **资金性质**：由系统按银行存款/库存现金的借贷方向自动判定，不由模型断言。"
        )

# ---------------- 主区域 ----------------
st.title("📒 会计业务分析与分录智能体")
st.caption(
    "输入一段自然语言描述的经济业务，智能体将自主完成："
    "业务分析 → 查询记账规则 → 生成分录 → 借贷验算 → 标注资金流入/流出 → 输出解释。"
)

st.markdown("**✍️ 经济业务描述**")
desc = st.text_area(
    "经济业务描述",
    value=st.session_state.desc,
    height=110,
    label_visibility="collapsed",
    placeholder="例：公司向银行借入短期借款10万元存入银行",
)

st.markdown("**示例（点击填入）**")
cols = st.columns(3)
for i, ex in enumerate(EXAMPLES):
    if cols[i % 3].button(ex, key=f"ex_{i}", use_container_width=True):
        st.session_state.desc = ex
        st.rerun()

if st.button("🚀 开始分析", type="primary", use_container_width=True):
    text = desc.strip()
    if not text:
        st.warning("请先输入经济业务描述。")
    else:
        try:
            client_kwargs = {"api_key": api_key} if api_key else {}
            if base_url:
                client_kwargs["base_url"] = base_url
            client = anthropic.Anthropic(**client_kwargs)
        except Exception as exc:
            st.error(f"无法初始化 API 客户端：{exc}")
            st.stop()

        with st.status("🤖 智能体开始分析…", expanded=True) as status:
            try:
                result = run_agent(
                    client, text, model=model,
                    on_step=lambda n, i, o: status.write(
                        f"**`{n}`**　输入：`{i}`　→　输出：`{o}`"
                    ),
                )
                status.update(label="✅ 分析完成", state="complete", expanded=False)
            except anthropic.AuthenticationError:
                st.error("认证失败：API Key 无效或未配置。请在左侧输入 Key，或执行 `! ant auth login`。")
                st.stop()
            except anthropic.RateLimitError:
                st.error("触发限流（429），请稍后重试。")
                st.stop()
            except anthropic.APIConnectionError:
                st.error("网络连接失败，请检查网络或代理设置。")
                st.stop()
            except anthropic.APIStatusError as exc:
                st.error(f"API 错误（{exc.status_code}）：{exc.message}")
                st.stop()

        _render_result(result, model)
        st.session_state.history.append({"desc": text, "result": result, "model": model})

# ---------------- 历史记录 ----------------
if st.session_state.history:
    with st.expander(f"🗂️ 历史记录（共 {len(st.session_state.history)} 条，显示最近 5 条）"):
        for idx, h in enumerate(st.session_state.history[-5:][::-1]):
            with st.expander(f"#{len(st.session_state.history) - idx}　{h['desc'][:24]}"):
                st.caption(f"模型：{h['model']}")
                _render_result(h["result"], h["model"])
