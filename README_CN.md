# Cell Therapy Literature MCP Gateway（部署包 0.1.2）

这是供 Cell Therapy R&D Platform 使用的独立科研文献 MCP 服务源码包。当前交付的是**可部署源码与接口**，不是已经上线的公网服务；部署完成并获得稳定 HTTPS 地址后，才能把该地址写入 ChatGPT 插件的 `mcp.json`。

## 1. 当前实现的 MCP 工具

| 工具 | 数据源 | 功能 | 重要边界 |
|---|---|---|---|
| `search_pubmed` | NCBI PubMed E-utilities | PubMed检索、PMID及基础书目信息 | 返回摘要记录元数据，不等于全文 |
| `fetch_pubmed_record` | NCBI | 按PMID取MEDLINE记录 | 不等于PMC全文 |
| `search_europe_pmc` | Europe PMC REST | 文献检索、PMCID、OA和补充文件标记 | 是否可取全文以来源实际返回为准 |
| `fetch_europe_pmc_full_text` | Europe PMC | 按PMCID取JATS XML | 需逐篇检查许可及复用边界 |
| `crossref_lookup_doi` | Crossref | DOI注册元数据核验 | 不证明论文科学内容正确 |
| `verify_doi` | Crossref | DOI是否存在及基础元数据 | 不是全文审计 |
| `search_openalex` | OpenAlex | 文献、作者、机构、引用及OA线索 | 元数据和OA位置需回到原始来源核验 |

## 2. 本地运行

要求 Python 3.11+。

```bash
python -m venv .venv
# Windows:
.venv\\Scripts\\activate
# macOS/Linux:
source .venv/bin/activate

pip install .
cp .env.example .env
```

设置至少32字符的随机 `MCP_API_TOKEN`，并设置 `MCP_PUBLIC_HOST=localhost`。然后：

```bash
python server.py
```

服务地址为 `http://localhost:10000/mcp`，健康检查为 `http://localhost:10000/health`。MCP请求必须带：

```http
Authorization: Bearer <MCP_API_TOKEN>
```

本地测试建议使用 MCP Inspector 或符合 Streamable HTTP 的 MCP 客户端。`/health` 是公开健康检查端点；不要在此端点暴露任何敏感信息。

## 3. Docker部署

```bash
docker build -t cell-therapy-literature-mcp .
docker run --rm -p 8000:10000 \\
  -e MCP_API_TOKEN="<long-random-secret>" \\
  -e MCP_PUBLIC_HOST="your-mcp-host.example.org" \\
  -e NCBI_EMAIL="your-contact@example.org" \\
  -e CROSSREF_MAILTO="your-contact@example.org" \\
  cell-therapy-literature-mcp
```

正式环境必须：
1. 配置真实域名和 HTTPS/TLS（通常由托管平台或反向代理终止TLS）。
2. `MCP_PUBLIC_HOST`填写请求实际携带的Host域名，不含scheme、路径或端口。
3. 将 `MCP_API_TOKEN` 放入托管平台的Secret/Environment设置，不能写入Git或镜像。
4. 将公网访问限制为HTTPS；设置合理的请求频率、日志脱敏、监控和备份。
5. 当前部署不信任任意客户端转发头；如需启用代理头处理，应仅配置可信代理来源地址。
6. 对多副本部署，当前服务是无状态MCP HTTP模式；但应在部署平台上做并发、速率限制和健康检查。

## 3A. Render 部署（推荐的首轮验证方式）

仓库根目录已包含 `render.yaml`，可通过 Render Blueprint 创建服务：

1. 将本项目推送到你有权限访问的 GitHub 仓库（建议设为 Private）。
2. 登录 Render，选择 **New → Blueprint**，连接该仓库并部署。
3. Render 会按 `render.yaml` 创建 Docker Web Service，健康检查路径为 `/health`。
4. 首次部署后，在 Render 服务的 **Environment** 页面确认 `MCP_API_TOKEN` 已自动生成；不要复制到代码仓库、日志或公开文档。
5. 可选填写 `NCBI_EMAIL`、`CROSSREF_MAILTO`。服务会自动读取 Render 提供的 `RENDER_EXTERNAL_HOSTNAME`，用于MCP Host校验。
6. 在服务详情页复制真实 `onrender.com` 域名。MCP端点为 `https://<Render域名>/mcp`，健康检查为 `https://<Render域名>/health`。

**免费实例限制：** Render Free Web Service 闲置后会休眠，唤醒可能有明显延迟；适合功能验证，不建议作为持续可用的研发/生产服务。正式使用应选择不会休眠的付费实例，并补充监控、限流和审计日志。

Render 部署时容器监听平台注入的 `PORT`（默认回退10000），绑定 `0.0.0.0`。`MCP_PUBLIC_HOST`未设置时自动使用 `RENDER_EXTERNAL_HOSTNAME`。

## 4. NCBI及全文使用边界

- NCBI E-utilities官方指南：无API key通常最多3 requests/second；有API key通常最多10 requests/second。代码按进程做保守节流，但多副本部署时应在网关层统一限流。
- 设置 `NCBI_EMAIL` 和 `NCBI_API_KEY`（如有）；API key不是必需项。
- PMC全文只能通过NCBI/PMC认可的接口获取；不是所有PMC文章都可用于文本挖掘或再利用。逐篇核对文章许可，不批量抓取出版社网页，不绕过付费墙。
- Crossref建议通过 `CROSSREF_MAILTO`提供联系邮箱。
- OpenAlex的OA位置只是访问线索，不等于授权判断或已完成全文审计。

## 5. 连接到 ChatGPT 插件

部署后需要真实的MCP URL，例如 `https://<your-host>/mcp`。**不要使用示例域名或localhost作为线上插件地址。**

插件的MCP连接配置需要在确认真实服务地址和鉴权方式后添加。该服务使用 `Authorization: Bearer` API token；插件连接配置可采用API-key bearer方案，但必须在ChatGPT连接界面完成密钥配置和实际连接测试。不要把密钥直接写入 `plugin.json` 或 `mcp.json`。

示意配置（仅在服务已部署并取得真实域名后使用）：

```json
{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
  "mcpServers": {
    "cell-therapy-literature": {
      "type": "streamable-http",
      "url": "https://YOUR_REAL_HOST/mcp",
      "extensions": {
        "com.openai": {
          "auth": {
            "type": "api_key",
            "headerScheme": "bearer"
          }
        }
      }
    }
  }
}
```

上述URL是占位符，不可直接发布。插件接入前还需确认平台实际支持的密钥注入方式、保存连接凭证并完成工具发现测试。

## 6. 当前未实现/后续模块

- 专利：尚未接入EPO OPS、WIPO或各国专利局的正式API；不要把Google Patents网页检索误称为官方API。
- 全文补充附件：目前提供Europe PMC全文XML接口；补充文件还需增加按官方资源URL获取、文件类型识别、解析及许可记录。
- 原文级审计：MCP只负责发现/获取；Methods、Figure、Table、Supplement逐项审计仍需文档解析与人工/模型核验流程。
- 持久化证据库：尚未接入数据库、对象存储、版本控制或审计日志系统。

## 7. 测试

```bash
pip install -e ".[test]"
pytest -q
```

当前仓库提供的单元测试覆盖DOI/PMCID格式验证及参数边界；上线前还必须在测试环境完成真实API集成测试、鉴权测试、速率限制测试、容器扫描和MCP工具发现测试。
