"""Private response headers and safe, correlated errors for draft contracts."""
from uuid import uuid4

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError


class ScopedRoute(APIRoute):
    contract = "website.drafts.v1"

    def get_route_handler(self):
        delegate = super().get_route_handler()

        async def handle(request):
            correlation = uuid4().hex
            try:
                response = await delegate(request)
            except (HTTPException, RequestValidationError, PyMongoError,
                    SQLAlchemyError, RedisError, InvalidToken) as error:
                if isinstance(error, HTTPException):
                    status, message = error.status_code, str(error.detail)
                elif isinstance(error, RequestValidationError):
                    status, message = 422, "Check the selected fields and supported values."
                else:
                    status, message = 503, "The service is temporarily unavailable."
                uncertain = status >= 500 and request.method not in {"GET", "HEAD"}
                response = JSONResponse(status_code=status, content={
                    "contractVersion": self.contract, "code": f"{self.contract}.{status}",
                    "message": message, "detail": message, "correlationId": correlation,
                    "retryable": status in {429, 503} and not uncertain, "outcomeUncertain": uncertain,
                    "guidance": "Reload the saved state before retrying." if uncertain else message,
                })
            response.headers.update({
                "Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
                "X-Robots-Tag": "noindex, nofollow, noarchive", "X-Correlation-ID": correlation,
                "X-Content-Type-Options": "nosniff",
            })
            return response

        return handle
