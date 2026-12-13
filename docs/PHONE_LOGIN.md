# 手机号验证码登录

## 接入方式

使用阿里云 **号码认证 PNVS → 短信认证**，不是传统短信服务 Dysms。
使用自己在阿里云号码认证控制台中已开通的签名、登录/注册模板与绑定手机号模板。

安装项目 requirements 后，在项目本地 `.env` 配置（不提交 Git）：

```dotenv
ZC_SMS_ENABLED=1
ALIBABA_CLOUD_ACCESS_KEY_ID=填写RAM用户AccessKeyID
ALIBABA_CLOUD_ACCESS_KEY_SECRET=填写RAM用户AccessKeySecret
ZC_SMS_SIGN_NAME=填写控制台上的签名
ZC_SMS_LOGIN_TEMPLATE=填写登录注册模板编号
ZC_SMS_BIND_TEMPLATE=填写绑定手机号模板编号
ZC_SMS_DAILY_LIMIT=100
```

RAM 用户只需给应用发送、核验短信的权限；可创建自定义策略：

```json
{"Version":"1","Statement":[{"Effect":"Allow","Action":["dypns:SendSmsVerifyCode","dypns:CheckSmsVerifyCode"],"Resource":"*"}]}
```

开通号码认证控制台要求的功能，并确保短信认证余额/套餐可用。重启 `webui/server.py`。
接口提交成功不等于运营商已送达；收不到时检查阿里云发送记录。签名/模板不支持自定义成“知萃”时，收到的短信会显示服务商预置签名。
SDK 不可用或未配置时保留账号密码登录，不提供假验证码。

## 账号与资料沿用

- 新用户：手机号 → 获取验证码 → 输入6位验证码 → 验证并登录。首次成功验证自动注册。
- **已有账号**：先切换“账号密码”登录原账号 → 上方“账号安全” → 输入当前密码和手机号 → 验证并绑定。
  绑定保留原用户 ID、个人知识库、团队成员身份、主页、关注及获赞数据，其他旧会话失效。
  之后既可用原密码，也可用手机号验证码登录。
- 未绑定的旧账号不会仅因手机号相似而自动合并。直接用一个未绑定手机号登录会创建独立账号。
- 一个手机号仅能绑定一个用户；当前版本不提供手机号换绑。手机登录新用户的公开用户名是随机账号，不公开完整手机号。

## 行为与频控

验证码由阿里云生成和核验，有效期300秒，数字6位，不把验证码返回浏览器或写入日志。
只有 `Model.VerifyResult=PASS` 才允许登录。单次挑战最多5次核验，一次成功后不可重放。
登录和绑定采用不同方案名称，并且绑定挑战关联当前用户、同源请求与CSRF。

SQLite 原子预留发送额度，发送期间不持有数据库事务；重启后额度仍有效。
默认同一手机号60秒一次、滚动24小时最多6次；同一来源IP每小时20次、24小时60次；
应用整体24小时100次（`ZC_SMS_DAILY_LIMIT` 可调整）。失败发送也占本地额度，避免反复重试造成意外费用。
验证失败、过期、用错用途或发给其他手机号的请求均不能登录。界面不展示 AccessKey、完整手机号或供应商原始响应。

## ECS 部署

启用 HTTPS，并在 `.env` 设置 `ZC_COOKIE_SECURE=1`。给 ECS 绑定仅允许上述两项调用的 RAM 角色，
设置 `ZC_SMS_ECS_RAM_ROLE=实际角色名称`；SDK 自动读取并刷新临时凭据，移除服务器中的长期 AccessKey。
ECS 参数需要实际部署时完成绑定和验证；本机不能验证实例角色。
反向代理时服务器按直接连接IP计数，不信任客户端可伪造的 X-Forwarded-For。单机Nginx代理可能共享同一IP额度，
需结合可信代理IP解析、网关验证码/频控及预算告警再扩大公网规模。SQLite 额度适用于单实例共享数据库部署，
多实例需改为共享计数存储。将账号数据库、私有资料及 `.env` 排除出公开发布目录，保持网关静态白名单。

## 官方文档

- https://help.aliyun.com/zh/pnvs/user-guide/sms-authentication-service/
- https://help.aliyun.com/zh/pnvs/developer-reference/api-dypnsapi-2017-05-25-sendsmsverifycode
- https://help.aliyun.com/zh/pnvs/developer-reference/api-dypnsapi-2017-05-25-checksmsverifycode
- https://help.aliyun.com/zh/ecs/user-guide/attach-an-instance-ram-role-to-an-ecs-instance
