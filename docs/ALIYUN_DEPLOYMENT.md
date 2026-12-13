# 知萃：阿里云单机部署说明

适用：首次购买服务器，先开展少量用户试用或比赛展示。当前代码在 Windows 完成自动化验证；下列 Ubuntu 部署模板仍需在购买的 ECS 上实际安装、验收，尚未进行 Linux 实机压测。

## 1. 先买什么

- ECS 选择 **Ubuntu 22.04 LTS、x86_64**。建议从 **4 核 CPU、16GB 内存、80GB 云盘、5Mbps 公网带宽**开始评估；这是工程建议，不是实测容量承诺。项目的 OCR、语义检索、浏览器和可选重排模型会占内存，每个活跃工作区还会启动独立进程。无需先买 GPU。
- 地域按用户所在地选择。中国内地服务器用于网站对外服务，需按要求先完成 ICP 备案；备案期间可通过 SSH 隧道内部测试。不要靠开放 8080 端口代替备案。
- 注册一个喜欢的域名并实名认证，不必使用某个固定域名。示例 `knowledge.example.com` 必须替换为实际域名。
- 阿里云安全组：网站只开放 TCP 80/443；SSH 22 限定自己的公网 IP。不要开放 8080、SQLite/Chroma、Neo4j 7474/7687 等内部服务端口。
- 先小范围试用。当前版本没有网站级管理员后台，账号均为普通用户；自己的个人库拥有者、团队创建者的权限分别限定在自己的资料和团队内。

官方流程：[阿里云 ECS 搭建网站](https://help.aliyun.com/zh/ecs/user-guide/build-a-website/)、[个人网站备案](https://help.aliyun.com/zh/icp-filing/basic-icp-service/getting-started/quick-start-for-icp-filing-for-personal-websites)。具体备案主体与材料按阿里云控制台审核要求填写。

## 2. 架构与已有配置

浏览器 → HTTPS/Nginx → `127.0.0.1:8080` 知萃网关 → 本机各知识库工作进程。

- `deploy/zhicui.service`：专用低权限用户、开机启动、失败重启、SIGTERM 清理工作进程。
- `deploy/nginx.conf`：HTTPS、80 跳转、登录请求限速、29MB 请求限制、长请求等待。
- `deploy/production.env.example`：无真实密钥的生产配置模板。
- `/api/health`：网关存活检查，不代表 OCR/模型/外部 API 已就绪。
- `deploy/build_release.py`：源码发布包工具，排除 `.env`、所有知识库和账号数据、浏览器登录资料、虚拟环境和测试输出。

本部署方案使用本地 JSON 图谱，初次部署 Web 应用无需向公网开放 Neo4j。

## 3. Windows 上打包与上传

在项目根目录的 PowerShell 执行（任选一个尚不存在的输出文件名）：

```powershell
.\.venv\Scripts\python.exe deploy\build_release.py --out "$env:USERPROFILE\Desktop\zhicui-release.zip"
scp "$env:USERPROFILE\Desktop\zhicui-release.zip" ubuntu@服务器公网IP:/tmp/
```

ECS 的登录用户名以控制台实际创建的用户为准；以下示例使用具备 sudo 权限的 SSH 用户。首次发布源码包为空知识库、无账号，不会带走你本机的手机号或私密资料。已有数据如需迁移，见第 7 节。

## 4. 在 Ubuntu 上安装

以下命令在服务器 SSH 终端执行。安装依赖与下载模型需要服务器联网。

```bash
sudo apt-get update
sudo apt-get install -y python3.10 python3.10-venv python3-dev build-essential nginx unzip libgl1 libglib2.0-0 libgomp1 fonts-noto-cjk
sudo useradd --system --create-home --home-dir /var/lib/zhicui --shell /usr/sbin/nologin zhicui
sudo install -d -o root -g root /opt/zhicui /opt/zhicui-browsers
sudo unzip /tmp/zhicui-release.zip -d /opt/zhicui
sudo install -d -o zhicui -g zhicui /opt/zhicui/output
sudo python3.10 -m venv /opt/zhicui/.venv
sudo /opt/zhicui/.venv/bin/python -m pip install --upgrade pip wheel setuptools
sudo /opt/zhicui/.venv/bin/python -m pip install torch==2.5.1 --index-url https://download.pytorch.org/whl/cpu
sudo /opt/zhicui/.venv/bin/python -m pip install -r /opt/zhicui/requirements.txt
sudo /opt/zhicui/.venv/bin/python -m pip check
sudo env PLAYWRIGHT_BROWSERS_PATH=/opt/zhicui-browsers /opt/zhicui/.venv/bin/python -m playwright install --with-deps chromium
```

依赖适配目标是 Python 3.10 / NumPy 1.x / PaddleOCR 2.x；不要直接升级 PaddleOCR 到 3.x。Windows 的 `.venv` 和 `requirements.lock.txt` 不应复制来代替 Linux 安装。若 `pip check` 失败，先保存错误解决兼容问题，不要忽略后继续上线。Playwright 的 Linux 浏览器安装方式见[官方文档](https://playwright.dev/python/docs/browsers)。

预下载基础语义模型和 OCR 模型（不发送 LLM 或短信请求）：

```bash
cd /opt/zhicui
sudo -u zhicui env HOME=/var/lib/zhicui MODELSCOPE_CACHE=/opt/zhicui/output/models ZC_SHARED_MODEL_ROOT=/opt/zhicui/output/models PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python /opt/zhicui/.venv/bin/python deploy/init_models.py
```

可选大模型重排预热：同一命令最后加 `--reranker`，会增加下载量和内存需求；缺少重排模型时系统可使用基础检索结果。初次预热可能耗时数分钟以上，成功后再开始试用。

## 5. 填配置并启动服务

```bash
sudo install -d -m 700 /etc/zhicui
sudo install -m 600 /opt/zhicui/deploy/production.env.example /etc/zhicui/zhicui.env
sudo nano /etc/zhicui/zhicui.env
```

在编辑器中填入你已验证可用的模型 API 地址、模型名和密钥。模板只是示例，不保证示例模型名适合你的供应商。保留 `ZC_BIND_HOST=127.0.0.1`，`ZC_TRUSTED_PROXIES=127.0.0.1,::1`，正式 HTTPS 环境使用 `ZC_COOKIE_SECURE=1`。

短信使用现有**号码认证 PNVS**配置，不是传统 Dysms 接口。将现有已验证签名、模板和服务配置按需填写，确认后开启 `ZC_SMS_ENABLED=1`。ECS 可绑定仅有相关号码认证权限的 RAM 实例角色，填写 `ZC_SMS_ECS_RAM_ROLE`，SDK 即使用角色临时凭证；否则在服务器的该配置文件中填 AccessKey。不要将密钥写到网页或发布包中。

服务器项目目录**不要保留从 Windows 直接复制来的 `.env`**，其旧路径和模型参数会覆盖部分环境变量。这里只使用 `/etc/zhicui/zhicui.env`。

```bash
sudo install -m 644 /opt/zhicui/deploy/zhicui.service /etc/systemd/system/zhicui.service
sudo systemctl daemon-reload
sudo systemctl enable --now zhicui
curl --fail http://127.0.0.1:8080/api/health
sudo systemctl status zhicui --no-pager
```

返回 `{"status":"ok"}` 只说明服务正常启动。后续仍需验证真实检索、OCR、报告和登录。暂不配置域名也可内部测试：本机执行 `ssh -L 18080:127.0.0.1:8080 ubuntu@服务器公网IP`，浏览器访问 `http://localhost:18080`。**仅在这种内部 HTTP 测试期间**将生产配置的 `ZC_COOKIE_SECURE=0` 并重启服务；正式开放前改回 1，退出旧会话重新登录。

## 6. 域名、备案、HTTPS

1. 将域名的 A 记录解析到 ECS 公网 IP。内地服务器先完成所需备案再对外开放。
2. 为实际域名申请有效 SSL 证书，将完整证书链和私钥放到 Nginx 配置指定路径（或修改配置为实际路径），私钥仅 root 可读。
3. 编辑 `deploy/nginx.conf`，替换全部 `knowledge.example.com` 和两条证书路径，然后安装：

```bash
sudo install -m 644 /opt/zhicui/deploy/nginx.conf /etc/nginx/sites-available/zhicui
sudo ln -s /etc/nginx/sites-available/zhicui /etc/nginx/sites-enabled/zhicui
sudo nginx -t
sudo systemctl reload nginx
```

Nginx 模板必须保留 `Host`，并用 `$remote_addr` **覆盖** `X-Real-IP`。应用仅信任配置中的代理 IP，不信任客户端自己提交的 IP。通过该代理无法调用服务器桌面浏览器的本地登录接口；用户应使用网页中的扫码登录。以后增加 CDN/负载均衡时，需要重新设计可信代理链，不要直接信任任意 `X-Forwarded-For`。

## 7. 本机资料迁移、备份和更新

**迁移需停写**：在 PyCharm 停止旧网关，确认工作进程退出后，备份完整 `output/` 再经 SSH 传输到服务器；目标服务也要先停止。完整迁移用于保留用户 ID、团队、关注、收藏、公开库、好友分享及笔记关联。不要只复制 Markdown 或单独替换 SQLite 来声称完整迁移。传输后让 `zhicui` 拥有 `/opt/zhicui/output`。

Windows → Linux 的 Chroma 向量目录可能需要在目标环境重建，导入附件和图片路径也应逐项验收。若只想迁移部分内容，优先在现有页面导出并在新站导入，账号、团队和社交关系不会自动迁移。

浏览器 profile、锁文件和 worker ready JSON 是运行状态，不应当作登录备份迁移；Windows 浏览器凭证也不能保证在 Linux 解密。迁移时排除各处的 `browser_profile/`、`*.lock`、`*.owner.json`、`worker-*.json`，不要复制用户目录下 `.xhs_browser_profile`。每个用户/团队在云端重新扫码登录小红书。

首次空库部署时，先由项目负责人创建账号再开放试用；首个账号会继承部署目录中遗留的本地知识库，**不会获得网站管理员权限**。

简单的停机一致性备份（示例在 SSH 终端执行，选择足够空间的磁盘）：

```bash
sudo systemctl stop zhicui
sudo install -d -m 700 /var/backups/zhicui
sudo sh -c 'umask 077; tar -czf /var/backups/zhicui/output-$(date +%Y%m%d-%H%M%S).tar.gz -C /opt/zhicui output'
sudo systemctl start zhicui
```

此完整运维备份可能包含用户信息与浏览器数据，严格限权保管，不当作源码发布包分享；配置文件另行安全备份。更新时先备份，再将**代码**解压到独立新目录比较后替换，保留 `output/`、生产配置和虚拟环境；有依赖变化再安装，不要把空 `output/` 覆盖到现有数据。

## 8. 上线验收与当前边界

- 两个测试账号注册/手机号登录后均显示普通用户；不能切换到对方个人库。团队邀请、编辑者、只读成员各按权限验证。
- 验证采集预览→确认入库、图片 OCR 溯源、检索、问答、报告、图谱，以及广场公开/撤销、互相关注后分享。以真实服务器测试记录响应时间，不使用本机结果冒充云端指标。
- 新浏览器用 HTTPS 正常登录、刷新、退出；跨站操作被拒绝。确认公网 8080 与工作进程端口不可达，短信总额度和单号频率限制生效。
- 云服务器 IP 可能触发小红书安全验证。网页 QR 登录可用性必须实测；无桌面服务器不能直接使用本机弹出的可视浏览器补验证。遇到这种情况先保留本地采集、导出/导入云端的演示方案，不能承诺云端采集必然成功。
- 当前是 SQLite + 本地文件 + 每工作区进程的单机版本。大量公开注册前，还需要压测、空闲工作进程回收/数量限制、耗费模型/API 的任务额度，以及公开内容举报审核。建议先邀请少量用户验证，尚未宣称支持高并发公共平台。

故障查看：`sudo journalctl -u zhicui -n 100 --no-pager`，工作进程日志在 `output/collaboration/worker-*.log`。分享日志前检查是否含用户内容、手机号或外部接口返回信息。
