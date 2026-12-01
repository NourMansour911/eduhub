from typing import Any, Optional, Type, Union, get_args, get_origin

from pydantic import BaseModel, TypeAdapter
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode
from temporalio.converter import (
    AdvancedJSONEncoder,
    BinaryNullPayloadConverter,
    BinaryPlainPayloadConverter,
    BinaryProtoPayloadConverter,
    CompositePayloadConverter,
    DataConverter,
    JSONPlainPayloadConverter,
    JSONProtoPayloadConverter,
    JSONTypeConverter,
)
from temporalio.exceptions import ActivityError, ApplicationError

from core.app_exceptions import AppException
from core.settings import Settings
from helpers.logger import configure_temporal_logging, get_logger

logger = get_logger(__name__)


def _hint_uses_pydantic(hint: Any) -> bool:
    if isinstance(hint, type) and issubclass(hint, BaseModel):
        return True
    origin = get_origin(hint)
    if origin is not None:
        return any(_hint_uses_pydantic(arg) for arg in get_args(hint))
    return False


class _PydanticJSONEncoder(AdvancedJSONEncoder):
    def default(self, o: Any) -> Any:
        if isinstance(o, BaseModel):
            return o.model_dump(mode="json")
        return super().default(o)


class _PydanticTypeConverter(JSONTypeConverter):
    def to_typed_value(self, hint: Type, value: Any) -> Union[Optional[Any], Any]:
        if _hint_uses_pydantic(hint):
            return TypeAdapter(hint).validate_python(value)
        return JSONTypeConverter.Unhandled


class _PydanticJSONPlainPayloadConverter(JSONPlainPayloadConverter):
    def __init__(self) -> None:
        super().__init__(
            encoder=_PydanticJSONEncoder,
            custom_type_converters=[_PydanticTypeConverter()],
        )


class PydanticPayloadConverter(CompositePayloadConverter):
    def __init__(self) -> None:
        super().__init__(
            BinaryNullPayloadConverter(),
            BinaryPlainPayloadConverter(),
            JSONProtoPayloadConverter(),
            BinaryProtoPayloadConverter(),
            _PydanticJSONPlainPayloadConverter(),
        )


EDUHUB_DATA_CONVERTER = DataConverter(payload_converter_class=PydanticPayloadConverter)


async def create_temporal_client(settings: Settings) -> Client:
    configure_temporal_logging()
    logger.info(
        "Connecting to Temporal Server at %s (namespace=%s)...",
        settings.temporal_address,
        settings.TEMPORAL_NAMESPACE,
    )
    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.TEMPORAL_NAMESPACE,
        data_converter=EDUHUB_DATA_CONVERTER,
    )
    logger.info("Connected to Temporal Server successfully.")
    return client


def raise_http_from_workflow_error(exc: WorkflowFailureError) -> None:
    err: Optional[BaseException] = exc.cause
    while err is not None:
        if isinstance(err, ApplicationError):
            meta = err.details[0] if err.details and isinstance(err.details[0], dict) else None
            if meta and "status_code" in meta and "error_code" in meta:
                raise AppException(
                    message=err.message or "Workflow execution failed",
                    status_code=int(meta["status_code"]),
                    error_code=str(meta["error_code"]),
                    details=meta.get("details"),
                ) from exc
            raise AppException(
                message=err.message or str(exc),
                status_code=500,
                error_code="WORKFLOW_FAILED",
            ) from exc
        if isinstance(err, ActivityError):
            err = err.cause
            continue
        err = err.__cause__

    raise AppException(
        message=str(exc),
        status_code=500,
        error_code="WORKFLOW_FAILED",
    ) from exc


async def execute_durable_workflow(
    client: Client,
    workflow_run: Any,
    arg: Any,
    *,
    workflow_id: str,
    task_queue: str,
) -> Any:
    try:
        return await client.execute_workflow(
            workflow_run,
            arg,
            id=workflow_id,
            task_queue=task_queue,
        )
    except WorkflowAlreadyStartedError as exc:
        raise AppException(
            message=f"Workflow '{workflow_id}' is already running.",
            status_code=409,
            error_code="WORKFLOW_ALREADY_RUNNING",
            details={"workflow_id": workflow_id},
        ) from exc
    except WorkflowFailureError as exc:
        raise_http_from_workflow_error(exc)


async def query_workflow_status(
    client: Client,
    workflow_id: str,
    query_fn: Any,
    *,
    not_found_error: Exception,
) -> tuple[Optional[Any], str]:
    handle = client.get_workflow_handle(workflow_id)
    try:
        return await handle.query(query_fn), "queried"
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise not_found_error from exc
        desc = await handle.describe()
        status_label = (
            desc.status.name.lower()
            if desc.status != WorkflowExecutionStatus.COMPLETED
            else "completed"
        )
        return None, status_label

