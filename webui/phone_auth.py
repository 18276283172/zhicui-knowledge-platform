"""Aliyun PNVS SMS authentication; one-use challenges and durable abuse limits.

OTP generation and checking stay with Aliyun. No development bypass, plaintext
codes, credentials or complete provider responses are returned to the browser.
"""
import hmac
import json
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass

from webui.accounts import AccessError, digest, password_hash, Accounts


@dataclass(frozen=True)
class PhoneConfig:
    enabled: bool = False
    key_id: str = ''
    key_secret: str = ''
    ecs_role: str = ''
    sign: str = ''
    login_template: str = ''
    bind_template: str = ''
    daily_limit: int = 100

    @classmethod
    def from_env(cls, root):
        from dotenv import dotenv_values
        env={**dotenv_values(root/'.env'), **os.environ}
        try:
            limit=max(1,min(10000,int(env.get('ZC_SMS_DAILY_LIMIT','100'))))
        except (TypeError,ValueError):
            limit=100
        return cls(enabled=env.get('ZC_SMS_ENABLED')=='1',
                   key_id=env.get('ALIBABA_CLOUD_ACCESS_KEY_ID',''),
                   key_secret=env.get('ALIBABA_CLOUD_ACCESS_KEY_SECRET',''),
                   ecs_role=env.get('ZC_SMS_ECS_RAM_ROLE',''),
                   sign=env.get('ZC_SMS_SIGN_NAME',''),
                   login_template=env.get('ZC_SMS_LOGIN_TEMPLATE',''),
                   bind_template=env.get('ZC_SMS_BIND_TEMPLATE',''),daily_limit=limit)


class AliyunSMS:
    def __init__(self, config):
        from alibabacloud_dypnsapi20170525.client import Client
        from alibabacloud_tea_openapi.models import Config
        self.config=config
        if config.ecs_role:
            from alibabacloud_credentials.client import Client as Credentials
            from alibabacloud_credentials.models import Config as CredentialsConfig
            credentials=Credentials(CredentialsConfig(type='ecs_ram_role',role_name=config.ecs_role,disable_imds_v1=True))
            options=Config(credential=credentials)
        else:
            options=Config(access_key_id=config.key_id,access_key_secret=config.key_secret)
        options.endpoint='dypnsapi.aliyuncs.com'
        options.connect_timeout=5000
        options.read_timeout=8000
        self.client=Client(options)

    @staticmethod
    def _result(response):
        body=response.body.to_map()
        if body.get('Code')!='OK' or body.get('Success') is not True:
            AliyunSMS._error(body.get('Code'))
        return body.get('Model') or {}

    @staticmethod
    def _error(code):
        # Provider exceptions can include request payloads. Never echo them.
        code=str(code or '')
        if any(word in code.upper() for word in ('FREQUENCY','LIMIT_CONTROL','THROTTLING')):
            raise AccessError('短信请求过于频繁，请稍后重试。',429)
        if 'FUNCTION_NOT_OPENED' in code:
            text='阿里云短信认证尚未开通，请管理员检查号码认证控制台的功能开通状态。'
        elif any(word in code.upper() for word in ('ACCESSDENIED','FORBIDDEN','PERMISSION','INVALIDACCESSKEY','SIGNATUREDOESNOTMATCH')):
            text='短信服务鉴权失败，请管理员检查 AccessKey 和号码认证接口权限。'
        elif any(word in code.upper() for word in ('BALANCE','ARREARS','OUT_OF_SERVICE','OUTOFSERVICE','AMOUNT')):
            text='短信服务余额不足或已停用，请管理员检查阿里云账户。'
        elif any(word in code.upper() for word in ('TEMPLATE','SIGN_NAME','SIGNNAME','INVALID_PARAMETERS')):
            text='短信签名或模板配置不可用，请管理员检查配套的系统签名与模板。'
        else:
            text='短信服务暂时不可用，请稍后重试；仍失败时请管理员检查阿里云配置。'
        raise AccessError(text,503)

    def _call(self, action, request):
        from alibabacloud_tea_util.models import RuntimeOptions
        try:
            response=getattr(self.client,action+'_with_options')(request,RuntimeOptions(
                autoretry=False,connect_timeout=5000,read_timeout=8000))
        except Exception as exc:
            self._error(getattr(exc,'code',''))
        return self._result(response)

    def send(self, phone, purpose, out_id):
        from alibabacloud_dypnsapi20170525.models import SendSmsVerifyCodeRequest
        config=self.config
        self._call('send_sms_verify_code',SendSmsVerifyCodeRequest(
            phone_number=phone,country_code='86',sign_name=config.sign,
            template_code=config.login_template if purpose=='login' else config.bind_template,
            template_param=json.dumps({'code':'##code##','min':'5'}),
            scheme_name='ZhicuiLogin' if purpose=='login' else 'ZhicuiBind',out_id=out_id,
            code_type=1,code_length=6,valid_time=300,interval=60,
            duplicate_policy=1,return_verify_code=False))

    def verify(self, phone, purpose, out_id, code):
        from alibabacloud_dypnsapi20170525.models import CheckSmsVerifyCodeRequest
        model=self._call('check_sms_verify_code',CheckSmsVerifyCodeRequest(
            phone_number=phone,country_code='86',verify_code=code,out_id=out_id,
            scheme_name='ZhicuiLogin' if purpose=='login' else 'ZhicuiBind'))
        # An OK API response alone is NOT authentication.
        return model.get('VerifyResult')=='PASS'


class PhoneAuth:
    def __init__(self, accounts, config=None, provider=None, clock=time.time):
        self.accounts=accounts
        self.config=config or PhoneConfig.from_env(accounts.project_root)
        self.clock=clock
        self.provider=provider
        has_credentials = self.config.ecs_role or (self.config.key_id and self.config.key_secret)
        has_templates = self.config.sign and self.config.login_template and self.config.bind_template
        self.enabled = bool(self.config.enabled and (provider or (has_credentials and has_templates)))
        if self.enabled and provider is None:
            try:
                self.provider=AliyunSMS(self.config)
            except (ImportError,ValueError):
                self.enabled=False
        with accounts.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sms_challenges(
                    id TEXT PRIMARY KEY,phone TEXT NOT NULL,ip_hash TEXT NOT NULL,
                    purpose TEXT NOT NULL,user_id TEXT NOT NULL,out_id TEXT NOT NULL,
                    created REAL NOT NULL,expires REAL NOT NULL,status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS sms_phone_time ON sms_challenges(phone,created);
                CREATE INDEX IF NOT EXISTS sms_ip_time ON sms_challenges(ip_hash,created);
                CREATE INDEX IF NOT EXISTS sms_created ON sms_challenges(created);
            ''')

    def options(self):
        return {'sms_enabled':self.enabled,'code_length':6,'expires_in':300,'retry_after':60}

    def require_enabled(self):
        if not self.enabled:
            raise AccessError('手机号登录尚未配置，请先使用账号密码登录。',503)

    @staticmethod
    def phone(value):
        if not isinstance(value,str) or len(value)>24:
            raise AccessError('请输入有效的中国大陆手机号。')
        value=value.strip().replace(' ','').replace('-','')
        match=re.fullmatch(r'(?:\+?86)?(1[3-9][0-9]{9})',value)
        if not match:
            raise AccessError('请输入有效的中国大陆手机号。')
        return match[1]

    def _binding_allowed(self, db, auth, phone, password=None):
        old=db.execute('SELECT 1 FROM user_phones WHERE user_id=?',(auth['user_id'],)).fetchone()
        if old:
            raise AccessError('当前账号已绑定手机号，无需重复绑定。',409)
        if db.execute('SELECT 1 FROM user_phones WHERE phone=?',(phone,)).fetchone():
            raise AccessError('该手机号已绑定其他账号，请使用该手机号登录。',409)
        if password is not None:
            stored=db.execute('SELECT password FROM users WHERE id=?',(auth['user_id'],)).fetchone()['password']
            if not isinstance(password,str) or len(password)>128 or not hmac.compare_digest(
                    password_hash(password,stored.split(':')[0]),stored):
                raise AccessError('当前账号密码不正确，无法绑定手机号。',401)

    def send(self, phone, ip, purpose='login', auth=None, password=''):
        self.require_enabled()
        phone=self.phone(phone)
        if purpose not in ('login','bind') or (purpose=='bind' and not auth):
            raise AccessError('无效的验证码用途。',403)
        # Check the current password outside the SMS reservation transaction.
        if purpose=='bind':
            with self.accounts.db() as db:
                self._binding_allowed(db,auth,phone,password)
        now=self.clock()
        challenge=secrets.token_urlsafe(32)
        cid=digest(challenge)
        out_id=uuid.uuid4().hex
        ip_hash=digest(str(ip))
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM sms_challenges WHERE created<?',(now-86400,))
            recent=db.execute('SELECT MAX(created),COUNT(*) FROM sms_challenges WHERE phone=?',(phone,)).fetchone()
            if recent[0] is not None and recent[0]>now-60:
                raise AccessError('同一手机号每60秒只能发送一次，请稍后重试。',429)
            hourly=db.execute('SELECT COUNT(*) FROM sms_challenges WHERE ip_hash=? AND created>?',(ip_hash,now-3600)).fetchone()[0]
            ip_daily=db.execute('SELECT COUNT(*) FROM sms_challenges WHERE ip_hash=?',(ip_hash,)).fetchone()[0]
            total=db.execute('SELECT COUNT(*) FROM sms_challenges').fetchone()[0]
            if recent[1]>=6 or hourly>=20 or ip_daily>=60 or total>=self.config.daily_limit:
                raise AccessError('已达到短信发送限额，请稍后重试或使用账号密码登录。',429)
            # Commit BEFORE calling the network: concurrent requests/restarts cannot double-send.
            db.execute('INSERT INTO sms_challenges VALUES(?,?,?,?,?,?,?,?,?,0,?)',(
                cid,phone,ip_hash,purpose,auth['user_id'] if auth and purpose=='bind' else '',
                out_id,now,now+300,'pending',now))
        try:
            self.provider.send(phone,purpose,out_id)
        except Exception as exc:
            with self.accounts.db() as db:
                db.execute("UPDATE sms_challenges SET status='failed',updated=? WHERE id=?",(self.clock(),cid))
            if isinstance(exc,AccessError):
                raise
            raise AccessError('验证码暂时无法发送，请稍后重试。',503) from None
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE sms_challenges SET status='replaced' WHERE phone=? AND purpose=? AND id<>? AND status IN ('sent','checking')",(phone,purpose,cid))
            db.execute("UPDATE sms_challenges SET status='sent',updated=? WHERE id=?",(self.clock(),cid))
        return {'message':'验证码已提交发送，请查看手机短信。','challenge_id':challenge,'retry_after':60,'expires_in':300}

    def verify(self, phone, code, challenge, purpose='login', auth=None):
        self.require_enabled()
        phone=self.phone(phone)
        if not isinstance(code,str) or not re.fullmatch(r'[0-9]{6}',code):
            raise AccessError('请输入6位数字验证码。')
        if purpose not in ('login','bind') or (purpose=='bind' and not auth):
            raise AccessError('无效的验证码用途。',403)
        if not isinstance(challenge,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',challenge):
            raise AccessError('请先获取验证码。',401)
        cid=digest(challenge)
        now=self.clock()
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM sms_challenges WHERE id=?',(cid,)).fetchone()
            if not row or row['phone']!=phone or row['purpose']!=purpose or row['user_id']!=(auth['user_id'] if purpose=='bind' else ''):
                raise AccessError('验证码请求无效，请重新获取。',401)
            if row['status']!='sent' or row['expires']<=now or row['attempts']>=5:
                raise AccessError('验证码已过期、已使用或正在校验，请重新获取或稍后重试。',401)
            db.execute("UPDATE sms_challenges SET status='checking',attempts=attempts+1,updated=? WHERE id=?",(now,cid))
        try:
            passed=self.provider.verify(phone,purpose,row['out_id'],code)
        except Exception as exc:
            self._release(cid)
            if isinstance(exc,AccessError):
                raise
            raise AccessError('验证码暂时无法校验，请稍后重试。',503) from None
        if passed is not True:
            self._release(cid)
            raise AccessError('验证码不正确或已失效，请检查短信后重试。',401)
        # No usable password is created for a phone-only account.
        hashed=password_hash(secrets.token_urlsafe(40)) if purpose=='login' else None
        error=None
        token=None
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT status,expires FROM sms_challenges WHERE id=?',(cid,)).fetchone()
            if not current or current['status']!='checking' or current['expires']<=self.clock():
                raise AccessError('此验证码请求已失效，请重新获取。',401)
            db.execute("UPDATE sms_challenges SET status='consumed',updated=? WHERE id=?",(self.clock(),cid))
            if purpose=='bind':
                try:
                    self._binding_allowed(db,auth,phone)
                except AccessError as exc:
                    error=exc
                if error is None:
                    uid=auth['user_id']
                    db.execute('INSERT INTO user_phones VALUES(?,?,?,1)',(uid,phone,self.clock()))
                    # Rotate sessions after adding a new authentication method.
                    db.execute('DELETE FROM sessions WHERE user_id=?',(uid,))
                    token=Accounts._session(db,uid)
                    db.execute('UPDATE sessions SET workspace=? WHERE token=?',(auth['workspace'],digest(token)))
            else:
                existing=db.execute('SELECT user_id FROM user_phones WHERE phone=?',(phone,)).fetchone()
                if existing:
                    uid=existing['user_id']
                else:
                    uid=uuid.uuid4().hex
                    username='u_'+uuid.uuid4().hex[:16]
                    db.execute('INSERT INTO users VALUES(?,?,?,?,?)',(uid,username,'用户'+phone[-4:],hashed,self.clock()))
                    db.execute('INSERT INTO user_phones VALUES(?,?,?,0)',(uid,phone,self.clock()))
                    db.execute("INSERT OR IGNORE INTO settings VALUES('legacy_owner',?)",(uid,))
                token=Accounts._session(db,uid)
        if error:
            raise error
        return token

    def _release(self,cid):
        with self.accounts.db() as db:
            db.execute("UPDATE sms_challenges SET status=CASE WHEN attempts>=5 THEN 'locked' ELSE 'sent' END,updated=? WHERE id=? AND status='checking'",(self.clock(),cid))
