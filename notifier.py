"""
消息推送模块
支持: 桌面通知 / 邮件 / PushPlus(微信推送) / Server酱
"""

import logging
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime

import requests

logger = logging.getLogger(__name__)


class DesktopNotifier:
    """Windows / macOS 桌面弹窗通知"""

    @staticmethod
    def send(title: str, message: str) -> bool:
        try:
            from plyer import notification
            notification.notify(
                title=title,
                message=message[:256],
                app_name="持仓监控",
                timeout=10,
            )
            logger.info("桌面通知已发送: %s", title)
            return True
        except Exception as e:
            logger.error("桌面通知发送失败: %s", e)
            return False


class EmailNotifier:
    """邮件通知"""

    def __init__(self, smtp_host: str, smtp_port: int, username: str,
                 password: str, receiver: str, use_ssl: bool = True):
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.username = username
        self.password = password
        self.receiver = receiver
        self.use_ssl = use_ssl

    def send(self, title: str, message: str) -> bool:
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = title
            msg["From"] = self.username
            msg["To"] = self.receiver

            html_body = self._build_html(title, message)
            msg.attach(MIMEText(html_body, "html", "utf-8"))

            if self.use_ssl:
                server = smtplib.SMTP_SSL(self.smtp_host, self.smtp_port, timeout=15)
            else:
                server = smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=15)
                server.starttls()

            server.login(self.username, self.password)
            server.sendmail(self.username, [self.receiver], msg.as_string())
            server.quit()
            logger.info("邮件通知已发送: %s -> %s", title, self.receiver)
            return True
        except Exception as e:
            logger.error("邮件发送失败: %s", e)
            return False

    @staticmethod
    def _build_html(title: str, message: str) -> str:
        lines = message.replace("\n", "<br>")
        return f"""
        <div style="font-family:'Microsoft YaHei',Arial,sans-serif;max-width:600px;margin:0 auto;
                    padding:20px;background:#1a1a2e;color:#eee;border-radius:12px;">
            <h2 style="color:#e94560;border-bottom:2px solid #e94560;padding-bottom:10px;">
                📊 {title}
            </h2>
            <div style="padding:15px 0;font-size:14px;line-height:1.8;">{lines}</div>
            <div style="color:#666;font-size:12px;margin-top:20px;border-top:1px solid #333;padding-top:10px;">
                个人持仓监控 · {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
            </div>
        </div>
        """


class PushPlusNotifier:
    """PushPlus 微信推送 (https://www.pushplus.plus/)"""

    API_URL = "http://www.pushplus.plus/send"

    def __init__(self, token: str):
        self.token = token

    def send(self, title: str, message: str) -> bool:
        try:
            data = {
                "token": self.token,
                "title": title,
                "content": message.replace("\n", "<br>"),
                "template": "html",
            }
            resp = requests.post(self.API_URL, json=data, timeout=15)
            result = resp.json()
            if result.get("code") == 200:
                logger.info("PushPlus 推送成功: %s", title)
                return True
            else:
                logger.warning("PushPlus 推送失败: %s", result)
                return False
        except Exception as e:
            logger.error("PushPlus 推送异常: %s", e)
            return False


class ServerChanNotifier:
    """Server酱推送 (https://sct.ftqq.com/)"""

    def __init__(self, send_key: str):
        self.send_key = send_key
        self.api_url = f"https://sctapi.ftqq.com/{send_key}.send"

    def send(self, title: str, message: str) -> bool:
        try:
            data = {"title": title, "desp": message}
            resp = requests.post(self.api_url, data=data, timeout=15)
            result = resp.json()
            if result.get("code") == 0:
                logger.info("Server酱推送成功: %s", title)
                return True
            else:
                logger.warning("Server酱推送失败: %s", result)
                return False
        except Exception as e:
            logger.error("Server酱推送异常: %s", e)
            return False


class NotificationManager:
    """统一通知管理器，根据配置分发到各渠道"""

    def __init__(self, config: dict):
        self.channels = []
        self._init_channels(config)

    def _init_channels(self, config: dict):
        self.channels.clear()

        if config.get("desktop_enabled", True):
            self.channels.append(("桌面通知", DesktopNotifier()))

        email_cfg = config.get("email", {})
        if email_cfg.get("enabled") and email_cfg.get("smtp_host") and email_cfg.get("username"):
            self.channels.append(("邮件", EmailNotifier(
                smtp_host=email_cfg["smtp_host"],
                smtp_port=int(email_cfg.get("smtp_port", 465)),
                username=email_cfg["username"],
                password=email_cfg.get("password", ""),
                receiver=email_cfg.get("receiver", email_cfg["username"]),
                use_ssl=email_cfg.get("use_ssl", True),
            )))

        pp_cfg = config.get("pushplus", {})
        if pp_cfg.get("enabled") and pp_cfg.get("token"):
            self.channels.append(("PushPlus", PushPlusNotifier(pp_cfg["token"])))

        sc_cfg = config.get("serverchan", {})
        if sc_cfg.get("enabled") and sc_cfg.get("send_key"):
            self.channels.append(("Server酱", ServerChanNotifier(sc_cfg["send_key"])))

        logger.info("已启用通知渠道: %s", [name for name, _ in self.channels])

    def reload(self, config: dict):
        self._init_channels(config)

    def notify(self, title: str, message: str) -> dict:
        results = {}
        for name, ch in self.channels:
            ok = ch.send(title, message)
            results[name] = ok
        return results
