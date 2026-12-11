# 会计业务分析与分录智能体

纯 Python + Streamlit + Anthropic API（Function Calling）实现的独立会计智能体，不依赖任何第三方 Agent 框架。
用户输入一段自然语言经济业务，智能体自主完成：业务分析 → 查规则 → 生成分录 → 借贷验算 → 标注资金流入/流出 → 输出教学解释。

## 快速开始

```bash
pip install -r requirements.txt
streamlit run app.py
```

凭据与网关配置（可组合，前端优先）：

- 页面左侧输入 **Anthropic API Key / Token**、**API 网关地址（Base URL）** 与 **模型名**；或
- 设置环境变量 `ANTHROPIC_API_KEY`、`ACCOUNTING_AGENT_BASE_URL`、`ACCOUNTING_AGENT_MODEL`（参考 `.env.example`）；或
- 本机已 `ant auth login`（零参数客户端自动读取登录凭据）。

默认网关为宁波大学代理网关 `https://token.nbu.edu.cn`，默认模型 `deepseek-v4-flash`。

## 架构

```
Streamlit 前端 (app.py)
      │  业务描述 / 渲染结果
      ▼
主循环 (agent.py)  —— 手工实现 tool-use 循环
      │  system + tools + messages
      ▼
Claude API (claude-opus-5-5, Function Calling)
      ▼   tool_use 回调
主循环执行 execute_tool() → 结果作为 tool_result 塞回上下文
      │
      ▼
工具层 (tools.py)
   ├─ query_account_rules  按关键词查写死的规则字典（强制前置）
   ├─ check_balance        验算借贷是否平衡，返回诊断信息
   └─ submit_entry         最终提交，资金流入/流出由系统自动判定
```

## 系统行为（4 项设计决策）

| 决策点 | 选择 | 落点 |
|---|---|---|
| 分录不平衡时 | 自主纠错 + 限次重试 | System Prompt 引导 3 次；主循环 `MAX_TOOL_ROUNDS=5` 兜底；`check_balance` 返回诊断信息 |
| 是否强制先查规则 | 强制 | System Prompt 明文强制；工具内部多关键词模糊匹配 |
| 最终答案出口 | `submit_entry` 结构化提交 | 严格重试：未提交 → 提醒重试 1 次 → 降级显示原始输出 |
| 单次请求轮数上限 | 5 轮 | `MAX_TOOL_ROUNDS`（覆盖：查规则→生成→验算→纠错→提交） |

## 文件

| 文件 | 职责 |
|---|---|
| `tools.py` | 三个工具的 JSON Schema + 实现 + 规则字典（`RULES` 可自由扩充） |
| `prompts.py` | System Prompt（流程强制 + 会计规则 + 教学口吻） |
| `agent.py` | 主循环、轮数/重试上限、prompt cache |
| `app.py` | Streamlit 页面：输入区、示例、行为轨迹、分录表格、资金性质、历史记录 |

## 扩展提示

- **扩充规则库**：往 `tools.py` 的 `RULES` 列表加条目即可（`keywords` 越多匹配越准）。
- **Prompt Cache**：System Prompt 与工具定义打上了 `cache_control: ephemeral`，同一会话内多轮/多次分析可命中缓存，显著降本。
- **换模型/网关**：页面左侧可直接填写；或设环境变量 `ACCOUNTING_AGENT_MODEL`、`ACCOUNTING_AGENT_BASE_URL`。
