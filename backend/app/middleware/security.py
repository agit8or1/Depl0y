"""Security middleware for HTTP headers and protection"""
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
import logging

logger = logging.getLogger(__name__)

# No 'unsafe-inline' or 'unsafe-eval' for scripts: the production build has
# neither inline scripts nor eval. The only foreign scripts are the pinned
# noVNC and xterm.js releases on jsdelivr. Styles keep 'unsafe-inline' because
# xterm.js and Leaflet inject <style> elements.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net/npm/@novnc/novnc@1.4.0/ "
    "https://cdn.jsdelivr.net/npm/xterm@5.3.0/ https://cdn.jsdelivr.net/npm/xterm-addon-fit@0.8.0/; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net/npm/xterm@5.3.0/; "
    "img-src 'self' data: blob: https://*.tile.openstreetmap.org; "
    "font-src 'self' data:; "
    "connect-src 'self' https://nominatim.openstreetmap.org; "
    "worker-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add security headers to all responses"""

    async def dispatch(self, request: Request, call_next) -> Response:
        logger.debug(f"SecurityHeadersMiddleware processing: {request.url.path}")
        response = await call_next(request)

        # Prevent clickjacking
        response.headers["X-Frame-Options"] = "DENY"

        # Prevent MIME type sniffing
        response.headers["X-Content-Type-Options"] = "nosniff"

        # Enable XSS protection
        response.headers["X-XSS-Protection"] = "1; mode=block"

        # Enforce HTTPS (only if not in development)
        if not request.url.hostname in ["localhost", "127.0.0.1"]:
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains; preload"
            )

        # Content Security Policy — the same policy nginx sends with the SPA
        # (nginx-depl0y.conf); keep the two in step.
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY

        # Referrer Policy
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        # Permissions Policy (formerly Feature Policy)
        response.headers["Permissions-Policy"] = (
            "geolocation=(), "
            "microphone=(), "
            "camera=(), "
            "payment=(), "
            "usb=(), "
            "magnetometer=(), "
            "gyroscope=(), "
            "accelerometer=()"
        )

        return response
