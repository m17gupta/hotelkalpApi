"""Additive error metadata preserves the legacy Hotel `detail` field."""
from uuid import uuid4
from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.responses import JSONResponse


class HotelCommandRoute(APIRoute):
    error_contract = 'hotel.errors.v1'
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def governed(request: Request):
            correlation = str(uuid4())
            try:
                response = await handler(request)
                response.headers['Cache-Control'] = 'private, no-store'
                response.headers['X-Correlation-ID'] = correlation
                return response
            except (HTTPException, RequestValidationError) as error:
                status = error.status_code if isinstance(error, HTTPException) else 422
                message = error.detail if isinstance(error, HTTPException) else 'Invalid request fields. Review the contract and try again.'
                code = {401: 'AUTH_REQUIRED', 403: 'ACCESS_DENIED', 404: 'NOT_FOUND', 409: 'CONFLICT',
                        422: 'INVALID_INPUT', 503: 'DEPENDENCY_UNAVAILABLE'}.get(status, 'REQUEST_FAILED')
                uncertain = status == 503 and 'uncertain' in str(message).lower()
                return JSONResponse(status_code=status, content={'detail': message, 'contractVersion': self.error_contract,
                    'code': code, 'message': message, 'correlationId': correlation, 'retryable': status == 503,
                    'outcomeUncertain': uncertain, 'guidance': 'Read the request status before retrying the same command.' if uncertain else 'Review the request and current scope.'},
                    headers={'Cache-Control': 'private, no-store', 'X-Correlation-ID': correlation})
        return governed
