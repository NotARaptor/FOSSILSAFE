"""
SMTP email notification provider.
"""
import html
import smtplib
import ssl
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Dict, Any, Tuple, Optional
from backend.notifications.base import NotificationProvider


class SMTPNotifier(NotificationProvider):
    """Email notification provider using SMTP."""

    def _normalized_settings(self) -> Dict[str, Any]:
        """Support both backend (smtp_server/use_tls) and UI (host/port/user/encryption) keys."""
        cfg = self.config or {}
        server = cfg.get('smtp_server') or cfg.get('host') or ''
        port = int(cfg.get('smtp_port') or cfg.get('port') or 587)
        username = cfg.get('username') or cfg.get('user') or ''
        password = cfg.get('password') or ''
        from_addr = cfg.get('from_address') or cfg.get('from_email') or username
        to_addr = cfg.get('to_address') or cfg.get('to_email') or ''
        encryption = str(cfg.get('encryption') or '').lower()
        use_tls = cfg.get('use_tls')
        if use_tls is None:
            use_tls = encryption in ('tls', 'starttls', 'ssl', '')
        use_ssl = (port == 465) or (encryption == 'ssl')
        return {
            'server': server,
            'port': port,
            'username': username,
            'password': password,
            'from_addr': from_addr,
            'to_addr': to_addr,
            'use_tls': bool(use_tls),
            'use_ssl': use_ssl,
        }

    @staticmethod
    def _open_client(settings: Dict[str, Any]):
        """Open SMTP or SMTP_SSL connection according to port/encryption mode."""
        ctx = ssl.create_default_context()
        if settings['use_ssl']:
            return smtplib.SMTP_SSL(settings['server'], settings['port'], timeout=10, context=ctx)
        client = smtplib.SMTP(settings['server'], settings['port'], timeout=10)
        if settings['use_tls']:
            client.starttls(context=ctx)
        return client

    def send(self, event_type: str, data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Send email notification."""
        if not self.is_enabled():
            return False, "SMTP notifier is disabled"
        
        try:
            s = self._normalized_settings()
            if not all([s['server'], s['to_addr']]):
                return False, "SMTP configuration incomplete"
            
            # Create message
            msg = MIMEMultipart('alternative')
            msg['Subject'] = self.format_event_title(event_type, data)
            msg['From'] = s['from_addr'] or s['to_addr']
            msg['To'] = s['to_addr']
            
            # Plain text version
            text_body = self.format_event_message(event_type, data)
            text_part = MIMEText(text_body, 'plain')
            msg.attach(text_part)
            
            # HTML version
            html_body = self._format_html_email(event_type, data)
            html_part = MIMEText(html_body, 'html')
            msg.attach(html_part)
            
            with self._open_client(s) as server:
                if s['username'] and s['password']:
                    server.login(s['username'], s['password'])
                server.send_message(msg)
            
            return True, None
            
        except smtplib.SMTPAuthenticationError:
            return False, "SMTP authentication failed"
        except smtplib.SMTPException as e:
            return False, f"SMTP error: {str(e)}"
        except Exception as e:
            return False, f"Failed to send email: {str(e)}"
    
    def test_connection(self) -> Tuple[bool, str]:
        """Test SMTP connection."""
        try:
            s = self._normalized_settings()
            if not s['server']:
                return False, "SMTP configuration incomplete"
            
            with self._open_client(s) as server:
                if s['username'] and s['password']:
                    server.login(s['username'], s['password'])
            
            return True, "SMTP connection successful"
            
        except smtplib.SMTPAuthenticationError:
            return False, "SMTP authentication failed - check username/password"
        except smtplib.SMTPException as e:
            return False, f"SMTP error: {str(e)}"
        except Exception as e:
            return False, f"Connection failed: {str(e)}"
    
    def _format_html_email(self, event_type: str, data: Dict[str, Any]) -> str:
        """Format HTML email body."""
        title = html.escape(str(self.format_event_title(event_type, data)))
        
        # Determine color based on event type
        if 'failed' in event_type:
            color = '#dc2626'  # red
        elif 'completed' in event_type:
            color = '#16a34a'  # green
        elif 'started' in event_type:
            color = '#2563eb'  # blue
        else:
            color = '#6b7280'  # gray
        
        html_body = f"""
        <html>
        <head>
            <style>
                body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
                .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
                .header {{ background-color: {color}; color: white; padding: 20px; border-radius: 5px 5px 0 0; }}
                .content {{ background-color: #f9fafb; padding: 20px; border-radius: 0 0 5px 5px; }}
                .detail {{ margin: 10px 0; }}
                .label {{ font-weight: bold; color: #4b5563; }}
                .footer {{ margin-top: 20px; padding-top: 20px; border-top: 1px solid #e5e7eb; color: #6b7280; font-size: 12px; }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="header">
                    <h2 style="margin: 0;">{title}</h2>
                </div>
                <div class="content">
        """
        
        # Add details (escaped to prevent HTML injection)
        if 'job_name' in data:
            html_body += f'<div class="detail"><span class="label">Job:</span> {html.escape(str(data["job_name"]))}</div>'
        if 'status' in data:
            html_body += f'<div class="detail"><span class="label">Status:</span> {html.escape(str(data["status"]))}</div>'
        if 'error' in data:
            html_body += f'<div class="detail"><span class="label">Error:</span> {html.escape(str(data["error"]))}</div>'
        if 'duration' in data:
            html_body += f'<div class="detail"><span class="label">Duration:</span> {html.escape(str(data["duration"]))}</div>'
        if 'tape_barcode' in data:
            html_body += f'<div class="detail"><span class="label">Tape:</span> {html.escape(str(data["tape_barcode"]))}</div>'
        if 'timestamp' in data:
            html_body += f'<div class="detail"><span class="label">Time:</span> {html.escape(str(data["timestamp"]))}</div>'
        
        html_body += """
                    <div class="footer">
                        This is an automated notification from FossilSafe LTO Backup System.
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
        
        return html_body
