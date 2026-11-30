from typing import Any

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from helpers.logger import get_logger

logger = get_logger(__name__)


def _is_transient_http_error(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (429, 500, 502, 503, 504)
    return False


class SqlServerCalling:
    def __init__(self, base_url: str, timeout: float = 8.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.3, min=0.3, max=2.0),
        retry=retry_if_exception(_is_transient_http_error),
    )
    async def _get_data(self, endpoint: str, params: dict[str, Any], op_name: str) -> Any:
        url = f"{self.base_url}/{endpoint}"
        logger.info("[SqlServerCalling] GET %s | url: %s | params: %s", op_name, url, params)
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()
                return response.json()["data"]
        except httpx.HTTPError as exc:
            logger.error("[SqlServerCalling] %s FAILED | params: %s | error: %s", op_name, params, exc)
            raise

    async def get_course_details(self, course_id: str) -> dict[str, Any]:
        data = await self._get_data("get_course_details.php", {"course_id": course_id}, "course_details")
        logger.info(
            "[SqlServerCalling] course_details OK | course_id: %s | keys: %s",
            course_id,
            list(data.keys()) if isinstance(data, dict) else f"list[{len(data)}]",
        )
        return data

    async def get_student_courses(self, student_id: str) -> list[dict[str, Any]]:
        data = await self._get_data("get_student_courses.php", {"student_id": student_id}, "student_courses")
        logger.info("[SqlServerCalling] student_courses OK | student_id: %s | count: %d", student_id, len(data))
        return data

    async def get_course_lectures(self, course_id: str) -> list[dict[str, Any]]:
        data = await self._get_data("get_course_lectures.php", {"course_id": course_id}, "course_lectures")
        logger.info("[SqlServerCalling] course_lectures OK | course_id: %s | count: %d", course_id, len(data))
        return data
