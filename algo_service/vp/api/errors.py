"""统一错误（4.5）：HTTP 状态码 + 稳定 code + 人话 message。"""

from typing import Optional


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, job_id: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.job_id = job_id

    def body(self) -> dict:
        return {'code': self.code, 'message': self.message, 'job_id': self.job_id}


def bad_request(message: str, job_id: Optional[str] = None) -> ApiError:
    return ApiError(400, 'BAD_REQUEST', message, job_id)


def unauthorized() -> ApiError:
    return ApiError(401, 'UNAUTHORIZED', '缺少或错误的 X-API-Key')


def job_not_found(job_id: str) -> ApiError:
    return ApiError(404, 'JOB_NOT_FOUND', '任务不存在', job_id)


def job_exists(job_id: str) -> ApiError:
    return ApiError(409, 'JOB_EXISTS', 'job_id 已存在且未结束', job_id)


def too_many_streams(job_id: Optional[str] = None) -> ApiError:
    return ApiError(429, 'TOO_MANY_STREAMS', '超过 max_streams', job_id)


def no_capacity(message: str, job_id: Optional[str] = None) -> ApiError:
    return ApiError(503, 'NO_CAPACITY', message, job_id)


def llm_disabled() -> ApiError:
    return ApiError(503, 'LLM_DISABLED', 'LLM 未启用')


def llm_timeout() -> ApiError:
    return ApiError(504, 'LLM_TIMEOUT', '推理超过超时时间')
