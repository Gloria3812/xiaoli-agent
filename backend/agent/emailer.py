"""
邮件模块 —— SMTP 发送推送邮件（阶段3）

让助手不只把资讯/鼓励语写进通知中心，还能主动发一封到你的邮箱。
QQ 邮箱要先去「设置 → 账户 → POP3/SMTP 服务」开启 SMTP 并生成一个
"授权码"（不是登录密码），把发件邮箱和授权码填到设置里即可。

关键点：没绑定接收邮箱 / 没配置 SMTP 时，send_email 会"降级跳过"，
返回一句说明而不是抛异常——邮件只是锦上添花，不能因为没配就拖垮推送。
"""

import smtplib
import ssl
from email.mime.text import MIMEText
from email.header import Header

from .config import SMTP_HOST, SMTP_PORT, EMAIL_SENDER, EMAIL_AUTH_CODE
from .settings import settings


def get_receiver_email(st=None) -> str:
    """读取用户绑定的接收邮箱（在设置里）；可传入其他 Settings 实例"""
    return ((st or settings).get("email") or "").strip()


def save_receiver_email(email: str) -> bool:
    """保存用户绑定的接收邮箱"""
    try:
        settings.set("email", (email or "").strip())
        return True
    except Exception:
        return False


def _smtp_config(st=None):
    """发件人、服务器和授权码作为一组读取，防止使用不同来源的配置。"""
    st = st or settings
    data = st.data if hasattr(st, "data") else st
    code = (data.get("smtp_auth_code") or "").strip()
    if not code:
        return SMTP_HOST, SMTP_PORT, EMAIL_SENDER, EMAIL_AUTH_CODE
    try:
        port = int(data.get("smtp_port") or SMTP_PORT)
    except (ValueError, TypeError):
        port = SMTP_PORT
    return ((data.get("smtp_host") or "").strip() or SMTP_HOST, port,
            (data.get("smtp_sender") or "").strip(), code)


def smtp_configured(st=None) -> bool:
    """SMTP 是否已配齐（服务器 + 发件邮箱 + 授权码）"""
    return all(_smtp_config(st))


def md_to_html(text: str) -> str:
    """简易 Markdown → HTML（给邮件正文用，深色底、玫瑰色链接）"""
    import re
    html = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    html = re.sub(r"\[(.+?)\]\((https?://[^\s)]+)\)",
                  r'<a href="\2" style="color:#C4978A;">\1</a>', html)
    html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html)
    html = html.replace("\n", "<br>")
    return ('<div style="font-family:sans-serif;font-size:14px;line-height:1.8;'
            'color:#EBE2DE;background:#14100E;padding:16px;border-radius:10px;">'
            f"{html}</div>")


def deliver_email(subject, body_html, st=None):
    """区分明确拒绝和提交期间断线，只有前者或提交前失败可以安全重试。"""
    receiver = get_receiver_email(st)
    host, port, sender, auth_code = _smtp_config(st)
    if not all((receiver, host, port, sender, auth_code)):
        return "unconfigured"
    state = "failed"
    try:
        msg = MIMEText(body_html, "html", "utf-8")
        msg["Subject"] = Header(subject, "utf-8")
        msg["From"] = sender
        msg["To"] = receiver
        with smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context()) as server:
            server.login(sender, auth_code)
            payload = msg.as_string()
            state = "unknown"
            try:
                refused = server.sendmail(sender, [receiver], payload)
                state = "failed" if refused else "accepted"
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
                state = "failed"
    except Exception:
        # QUIT 失败不能覆盖先前已获服务端确认的结果。
        pass
    return state


def send_email(subject: str, body_html: str, st=None) -> str:
    return {"accepted": "✅ 邮件服务已接受", "unconfigured": "[跳过] 未绑定邮箱或未配置 SMTP",
            "failed": "[失败] 邮件未发送", "unknown": "[待核实] 邮件发送结果未知"}[
                deliver_email(subject, body_html, st)]
