![OpenCode Enterprise 企业版命令行工具](docs/enterprise/cover.svg)

[English](README.md) · [构建指南](docs/enterprise/managed-cli.md) · [提交历史](https://github.com/bettercallcaleb/opencode/commits/enterprise/bootstrap/)

# OpenCode Enterprise

**当编程助手可以执行 Shell 命令时，谁来限制它启动的进程访问网络？**

这个独立分支面向自建推理服务的团队。企业版在编译时固定推理地址。部署环境负责约束 CLI 和子进程的网络访问。仓库提供三套可执行的验收脚本，分别验证配置、隔离和真实推理。

**当前阶段** · Linux x64 工程预览 · Bun 1.3.14 · [MIT](LICENSE)

## 一次真实工具调用走过的路径

```mermaid
flowchart TB
    subgraph isolated["Docker · 仅回环网络"]
        A["企业 CLI"] -->|"执行命令"| B["Shell 子进程"]
        B -->|"返回工具结果"| A
        A -->|"流式 HTTP"| C["本地中继"]
    end
    C -->|"Unix 套接字"| D["宿主机网关"]
    D -->|"加入 API 密钥"| E["llama.cpp · Qwen3-4B"]
```

只有中继容器挂载套接字目录，密钥留在宿主机。**同一网络命名空间中的进程都能访问中继。** 如果业务要求按进程授权，部署方仍需单独实施。

## 强制策略

| 控制点                                               | 企业版行为                                                                               |
| ---------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| [推理地址](packages/core/src/provider/enterprise.ts) | 构建时缺少地址或格式无效会中止。变更地址需要重新构建。                                   |
| [企业模式](packages/core/src/flag/flag.ts)           | 即使运行时将开关设为 `0`，企业版仍执行强制策略。                                         |
| [MCP](packages/opencode/src/mcp/index.ts)            | 在连接服务器或发现工具目录之前，将配置的服务标记为禁用。                                 |
| [会话重试](packages/opencode/src/session/retry.ts)   | 每个重试周期最多重试两次。单次等待超过 10 秒便停止重试。整个请求的耗时仍可能超过 10 秒。 |

## 验收记录

[源码快照](https://github.com/bettercallcaleb/opencode/tree/4444c1cc97e9b3465c7b8d50e40858ab371bc4e5) · Linux x64 · RTX 3060 · Qwen3-4B Q4_K_M · 16,384 token 上下文

| 验收项                                                         | 本轮结果                                                                                                           |
| -------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| [企业版成品](packages/opencode/script/verify-managed.ts)       | 配置冲突时只列出获准的测试模型。开发版在两种 MCP 模式均访问了测试服务，受管版向该服务发送 **0 次请求**。           |
| [Shell 隔离](packages/opencode/script/verify-isolated.sh)      | 模拟模型调用真实 Shell。子进程只看到回环网卡，IPv4 路由表为空，网络命名空间与测试服务一致。                        |
| [真实推理](packages/opencode/script/verify-local-inference.py) | **4 次中通过 3 次**。每次通过均须满足两次流式请求成功、一次 Shell 调用完成、网络状态符合预期、回复包含本轮随机值。 |

脚本每次都写入新的随机值，模型必须调用工具读取。首轮在回复内容和流次数的联合检查中失败，具体原因尚未定位。随后三轮均通过，其中一轮只返回随机值，另外两轮带有解释文字。样本量有限，不能据此估计长期成功率。

## 复现与部署

按[英文首页的构建步骤](README.md#build-and-verify)生成本地测试版本。第一项测试无需 GPU。后两项需要 Docker，真实推理还需要配置本地模型和密钥，详见[运行指南](docs/enterprise/managed-cli.md)。

部署方需审核推理地址归属、保护交付产物，并独立配置网络隔离。编译地址不可包含密钥。直接运行二进制文件不会限制 Shell 的网络访问。

当前验收覆盖本地回环拓扑。远程 vLLM、企业 DNS 和生产授权需要在目标环境另行验证。[网络出口审计](docs/enterprise/runtime-egress-audit.md)记录了最初设计和限制。

---

由 [Caleb Gong](https://github.com/bettercallcaleb) 维护。本项目基于 [OpenCode](https://github.com/anomalyco/opencode) 独立开发，与上游团队无隶属关系，亦未经其背书。
