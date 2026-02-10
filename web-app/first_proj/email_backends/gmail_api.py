import base64
import os
from email.mime.text import MIMEText

from django.core.mail.backends.base import BaseEmailBackend


class GmailAPIEmailBackend(BaseEmailBackend):
    """Django email backend that sends email via the Gmail API (HTTPS).

    Auth uses an OAuth2 refresh token. Configure with env vars:
    - GMAIL_API_CLIENT_ID
    - GMAIL_API_CLIENT_SECRET
    - GMAIL_API_REFRESH_TOKEN
    - GMAIL_API_SENDER (the Gmail address that owns the refresh token)

    Scope required: https://www.googleapis.com/auth/gmail.send
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._client_id = os.getenv('GMAIL_API_CLIENT_ID', '').strip()
        self._client_secret = os.getenv('GMAIL_API_CLIENT_SECRET', '').strip()
        self._refresh_token = os.getenv('GMAIL_API_REFRESH_TOKEN', '').strip()
        self._sender = os.getenv('GMAIL_API_SENDER', '').strip()
        self._service = None

    def _get_service(self):
        if self._service is not None:
            return self._service

        if not (self._client_id and self._client_secret and self._refresh_token):
            raise RuntimeError('Missing Gmail API credentials env vars')

        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials(
            token=None,
            refresh_token=self._refresh_token,
            token_uri='https://oauth2.googleapis.com/token',
            client_id=self._client_id,
            client_secret=self._client_secret,
            scopes=['https://www.googleapis.com/auth/gmail.send'],
        )
        creds.refresh(Request())

        # cache_discovery=False avoids writing cache files on disk.
        self._service = build('gmail', 'v1', credentials=creds, cache_discovery=False)
        return self._service

    @staticmethod
    def _encode_message(*, sender: str, to_addrs: list[str], subject: str, body: str) -> str:
        msg = MIMEText(body or '', 'plain', 'utf-8')
        msg['To'] = ', '.join([a for a in (to_addrs or []) if a])
        msg['From'] = sender
        msg['Subject'] = subject or ''
        raw_bytes = msg.as_bytes()
        return base64.urlsafe_b64encode(raw_bytes).decode('ascii')

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        service = self._get_service()
        sent = 0

        for message in email_messages:
            to_addrs = list(getattr(message, 'to', None) or [])
            if not to_addrs:
                continue

            sender = (getattr(message, 'from_email', None) or self._sender or '').strip()
            if not sender:
                raise RuntimeError('Missing sender email. Set DEFAULT_FROM_EMAIL or GMAIL_API_SENDER')

            raw = self._encode_message(
                sender=sender,
                to_addrs=to_addrs,
                subject=getattr(message, 'subject', '') or '',
                body=getattr(message, 'body', '') or '',
            )

            # userId='me' sends as the authenticated Gmail user.
            service.users().messages().send(userId='me', body={'raw': raw}).execute()
            sent += 1

        return sent
