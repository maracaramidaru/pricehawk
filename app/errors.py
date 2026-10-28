"""Domain errors. Services raise these; they never import FastAPI. `problems.py` maps them to HTTP responses."""


class DomainError(Exception):
    status_code = 400
    title = "Bad Request"

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class UnauthorizedError(DomainError):
    status_code = 401
    title = "Unauthorized"


class NotFoundError(DomainError):
    status_code = 404
    title = "Not Found"


class ConflictError(DomainError):
    status_code = 409
    title = "Conflict"


class UnprocessableError(DomainError):
    status_code = 422
    title = "Unprocessable Content"
