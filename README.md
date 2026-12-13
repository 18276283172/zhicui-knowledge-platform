# 知萃 · 小红书 AI 知识萃取与溯源平台

知萃把收藏的图文笔记和本地资料整理成可检索、可溯源的知识库。用户可以先预览搜索结果或同步后的收藏，选好再入库。提问后可以沿着回答里的引用，回看原文段落或原图中对应的文字。

这是 2026 AIC 算法创新赛 AI+软件赛道作品的开源版本。

## 核心功能

| 功能 | 使用方式 |
| --- | --- |
| 收藏与搜索 | 在网页完成小红书扫码登录。搜索结果和同步到的收藏可以预览，勾选后确认入库。 |
| 图文萃取 | 按笔记身份去重，用 PaddleOCR 识别图片文字，再用大模型生成摘要和分类。也支持导入 TXT、Markdown、DOCX 和有文本层的 PDF。 |
| 检索与溯源 | 在个人或团队资料中按关键词、向量或混合方式检索。RAG 回答附带引用，相关资料可回查原文片段和 OCR 图中文字。 |
| 专题研究与知识广场 | 围绕主题组织资料、生成报告，或选择笔记发布为公开知识库。团队按成员权限共享和维护资料。 |
| 学习与评测 | 提供图片问答、语音模拟面试、学习卡片，以及可复核的检索评测。 |

## Windows 本地启动

推荐使用 Python 3.10 和 PowerShell。依赖包括 PaddleOCR 和 PyTorch，首次安装与下载浏览器、模型可能需要一段时间。

```powershell
git clone https://github.com/18276283172/zhicui-knowledge-platform.git
cd zhicui-knowledge-platform
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe -m playwright install chromium --no-shell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe webui/server.py
```

打开 [http://127.0.0.1:8080/](http://127.0.0.1:8080/)，在页面注册一个知萃账号。要同步小红书收藏，再从网页的「小红书登录」单独扫码。建议先导入一份有权使用的本地 Markdown 文档，熟悉知识库流程后再开启同步。

- 大模型问答和生成需要模型服务。在本地 `.env` 填写 `DEEPSEEK_API_KEY`，或按示例切换到自己的兼容服务。向量检索、OCR 和语音识别还可能需要首次下载各自的模型。
- 默认使用账号密码登录。短信登录和语音模型分别见[短信认证](docs/PHONE_LOGIN.md)和[语音面试](docs/VOICE_INTERVIEW.md)。
- 在 Linux 或云服务器安装时，使用 [部署说明](docs/ALIYUN_DEPLOYMENT.md)和 `requirements.txt`，并按环境验证依赖与 HTTPS 配置。

## 技术结构

```mermaid
flowchart LR
    A[小红书收藏 / 本地资料] --> B[预览与确认]
    B --> C[去重 / OCR / 摘要分类]
    C --> D[Markdown 与 ChromaDB 索引]
    D --> E[关键词与向量召回]
    E --> F[RRF 融合 / 可选重排]
    F --> G[带引用的问答与专题报告]
    H[账号与工作区权限] --> D
```

- `src/` 包含采集、OCR、整理、建索引与检索。
- `webui/` 包含浏览器界面、协作网关、工作区进程与任务管理。
- `mcp_server/xhs_server.py` 为支持 MCP 的客户端提供搜索、采集和知识库问答工具。
- `tests/` 包含运行时、知识库、权限和评测相关用例。检索效果测试依赖本地模型和相应资料。

```powershell
.\.venv\Scripts\python.exe xiaohongshu.py --help
.\.venv\Scripts\python.exe -m pytest tests/test_favorites_sync.py tests/test_local_import.py tests/test_qa_sources.py -q
```

## 使用与部署

只在有权访问和处理的账号、笔记与本地资料上使用采集、导入和发布功能。遵守内容平台的使用规则及版权要求。使用云端模型时，所选问题和用于生成的相关资料片段会发送到配置的模型服务。请在把资料加入公开知识库前确认可公开的范围。

仓库提供示例配置。运行时的知识库、账号数据库、浏览器登录资料、密钥和模型缓存由各自的部署环境管理。反馈问题可在 GitHub Issues 中提供版本、运行环境和脱敏复现步骤。安全问题见 [SECURITY.md](SECURITY.md)。

## 许可证

项目代码以 [MIT License](LICENSE) 发布。第三方前端组件及模型的授权说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
