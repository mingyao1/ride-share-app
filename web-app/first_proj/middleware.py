import logging
import time
import uuid

from django.conf import settings


logger = logging.getLogger(__name__)


class RequestLoggingMiddleware:
    """Lightweight request/response logging.

    - Logs method/path/status/duration/user for API requests.
    - Avoids logging bodies/headers (may contain secrets).
    - Adds an X-Request-Id response header for correlation.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = uuid.uuid4().hex[:12]
        setattr(request, 'request_id', request_id)

        api_only = bool(getattr(settings, 'LOG_API_ONLY', True))
        should_log = (not api_only) or str(getattr(request, 'path', '')).startswith('/api/')

        start = time.monotonic()

        if should_log:
            user = getattr(request, 'user', None)
            user_id = getattr(user, 'id', None) if getattr(user, 'is_authenticated', False) else None
            username = getattr(user, 'username', None) if getattr(user, 'is_authenticated', False) else None

            forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR', '')
            ip = (forwarded_for.split(',')[0].strip() if forwarded_for else '') or request.META.get('REMOTE_ADDR', '')

            logger.info(
                'request.start request_id=%s method=%s path=%s user_id=%s username=%s ip=%s',
                request_id,
                request.method,
                request.get_full_path(),
                user_id,
                username,
                ip,
            )

        try:
            response = self.get_response(request)
        except Exception:
            if should_log:
                logger.exception(
                    'request.exception request_id=%s method=%s path=%s',
                    request_id,
                    request.method,
                    request.get_full_path(),
                )
            raise
        finally:
            duration_ms = (time.monotonic() - start) * 1000.0

        if should_log:
            slow_ms = int(getattr(settings, 'LOG_SLOW_REQUEST_MS', 2000))
            level = logging.WARNING if duration_ms >= slow_ms else logging.INFO
            logger.log(
                level,
                'request.end request_id=%s method=%s path=%s status=%s duration_ms=%.1f',
                request_id,
                request.method,
                request.get_full_path(),
                getattr(response, 'status_code', None),
                duration_ms,
            )

        try:
            if response is not None and 'X-Request-Id' not in response:
                response['X-Request-Id'] = request_id
        except Exception:
            # Never fail a request due to logging headers.
            pass

        return response
