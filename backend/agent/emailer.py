"""
邮件模块 —— SMTP 发送推送邮件（阶段3）

让助手不只把资讯/鼓励语写进通知中心，还能主动发一封到你的邮箱。
QQ 邮箱要先去「设置 → 账户 → POP3/SMTP 服务」开启 SMTP 并生成一个
"授权码"（不是登录密码），把发件邮箱和授权码填到设置里即可。

关键点：没绑定接收邮箱 / 没配置 SMTP 时，send_email 会"降级跳过"，
返回一句说明而不是抛异常——邮件只是锦上添花，不能因为没配就拖垮推送。
"""

import smtplib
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


def _smtp_sender(st=None) -> str:
    """发件邮箱：设置里填的优先，没填就用 config.py 里的兜底"""
    return ((st or settings).get("smtp_sender") or "").strip() or EMAIL_SENDER


def _smtp_host(st=None) -> str:
    """SMTP 服务器：设置里填的优先，没填默认 QQ"""
    return ((st or settings).get("smtp_host") or "").strip() or SMTP_HOST


def _smtp_port(st=None) -> int:
    try:
        return int((st or settings).get("smtp_port") or SMTP_PORT)
    except Exception:
        return SMTP_PORT


def _smtp_auth_code(st=None) -> str:
    """SMTP 授权码：设置里填的优先，没填就用 config.py 里的兜底"""
    return ((st or settings).get("smtp_auth_code") or "").strip() or EMAIL_AUTH_CODE


def smtp_configured(st=None) -> bool:
    """SMTP 是否已配齐（服务器 + 发件邮箱 + 授权码）"""
    return bool(_smtp_host(st) and _smtp_sender(st) and _smtp_auth_code(st))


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


def send_email(subject: str, body_html: str, st=None) -> str:
    """发一封邮件，返回结果描述；没绑定/没配置就降级跳过，不抛异常"""
    receiver = get_receiver_email(st)
    if not receiver:
        return "[跳过] 未绑定接收邮箱"
    sender = _smtp_sender(st)
    auth_code = _smtp_auth_code(st)
    if not smtp_configured(st):
        return "[跳过] 未配置 SMTP（在设置里填发件邮箱 / SMTP 授权码）"
    try:
        msg = MIMEText(body_html, "html", "utf-8")
        msg["Subject"] = Header(subject, "utf-8")
        msg["From"] = sender
        msg["To"] = receiver
        server = smtplib.SMTP_SSL(_smtp_host(st), _smtp_port(st), timeout=15)
        server.login(sender, auth_code)
        server.sendmail(sender, [receiver], msg.as_string())
        server.quit()
        return "✅ 邮件已发送"
    except Exception as e:
        return f"[失败] 邮件发送出错: {e}"
