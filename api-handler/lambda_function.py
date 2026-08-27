"""API Gateway proxy handler for Smart Logistics."""

import base64
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError


logger = logging.getLogger()
logger.setLevel(logging.INFO)

SHIPMENTS_TABLE_NAME = os.getenv("SHIPMENTS_TABLE", "")
EVENTS_TABLE_NAME = os.getenv("EVENTS_TABLE", "")
DOCUMENTS_BUCKET = os.getenv("DOCUMENTS_BUCKET", "")
PROCESSING_QUEUE_URL = os.getenv("PROCESSING_QUEUE_URL", "")

_dynamodb = boto3.resource("dynamodb")
_sqs = boto3.client("sqs")
_s3 = boto3.client("s3")
_shipments = _dynamodb.Table(SHIPMENTS_TABLE_NAME) if SHIPMENTS_TABLE_NAME else None
_events = _dynamodb.Table(EVENTS_TABLE_NAME) if EVENTS_TABLE_NAME else None


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def _response(status_code: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type,Authorization",
        },
        "body": json.dumps(body, default=_json_default),
    }


def _claims(event: dict[str, Any]) -> dict[str, Any]:
    request_context = event.get("requestContext") or {}
    authorizer = request_context.get("authorizer") or {}
    claims = authorizer.get("claims") or {}
    if not claims and isinstance(authorizer.get("jwt"), dict):
        claims = authorizer["jwt"].get("claims") or {}
    return claims


def _identity(event: dict[str, Any]) -> tuple[str | None, bool]:
    claims = _claims(event)
    customer_id = claims.get("sub")
    raw_groups = claims.get("cognito:groups", [])
    if isinstance(raw_groups, str):
        try:
            raw_groups = json.loads(raw_groups)
        except json.JSONDecodeError:
            raw_groups = raw_groups.replace(",", " ").split()
    return customer_id, "Admin" in (raw_groups or [])


def _request(event: dict[str, Any]) -> tuple[str, str, str | None]:
    method = (event.get("httpMethod") or "").upper()
    resource = event.get("resource") or ""
    if not method and event.get("routeKey"):
        method, resource = event["routeKey"].split(" ", 1)
    path_parameters = event.get("pathParameters") or {}
    shipment_id = path_parameters.get("id")
    return method, resource, shipment_id


def _body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8")
    parsed = json.loads(raw_body)
    if not isinstance(parsed, dict):
        raise ValueError("Request body must be a JSON object.")
    return parsed


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _event(shipment_id: str, event_type: str, customer_id: str, **values: Any) -> dict[str, Any]:
    return {
        "shipmentId": shipment_id,
        "eventId": str(uuid.uuid4()),
        "eventType": event_type,
        "customerId": customer_id,
        "timestamp": _now(),
        **values,
    }


def _write_event(item: dict[str, Any]) -> None:
    _events.put_item(Item=item)


def _queue(shipment_id: str, event_type: str, **values: Any) -> None:
    message = {"shipmentId": shipment_id, "eventType": event_type, **values}
    _sqs.send_message(QueueUrl=PROCESSING_QUEUE_URL, MessageBody=json.dumps(message))


def _owned(shipment: dict[str, Any], customer_id: str | None, admin: bool) -> bool:
    return admin or bool(customer_id and shipment.get("customerId") == customer_id)


def _shipment(shipment_id: str) -> dict[str, Any] | None:
    result = _shipments.get_item(Key={"id": shipment_id})
    return result.get("Item")


def _list_shipments(customer_id: str, admin: bool) -> list[dict[str, Any]]:
    if admin:
        result = _shipments.scan()
    else:
        result = _shipments.query(
            IndexName="CustomerIndex",
            KeyConditionExpression=Key("customerId").eq(customer_id),
        )
    return result.get("Items", [])


def _create(event: dict[str, Any], customer_id: str) -> dict[str, Any]:
    payload = _body(event)
    required = ("pickupAddress", "destinationAddress", "packageType")
    if any(not str(payload.get(field, "")).strip() for field in required):
        return _response(400, {"message": "pickupAddress, destinationAddress, and packageType are required."})

    shipment_id = str(uuid.uuid4())
    created_at = _now()
    shipment = {
        "id": shipment_id,
        "customerId": customer_id,
        "pickupAddress": payload["pickupAddress"],
        "destinationAddress": payload["destinationAddress"],
        "packageType": payload["packageType"],
        "status": "CREATED",
        "createdAt": created_at,
        "updatedAt": created_at,
    }
    _shipments.put_item(Item=shipment)
    _write_event(_event(shipment_id, "CREATED", customer_id))
    _queue(shipment_id, "SHIPMENT_CREATED")
    return _response(201, shipment)


def _detail(shipment_id: str, customer_id: str, admin: bool) -> dict[str, Any]:
    shipment = _shipment(shipment_id)
    if not shipment:
        return _response(404, {"message": "Shipment not found."})
    if not _owned(shipment, customer_id, admin):
        return _response(403, {"message": "You are not allowed to view this shipment."})
    events = _events.query(KeyConditionExpression=Key("shipmentId").eq(shipment_id)).get("Items", [])
    shipment["events"] = sorted(events, key=lambda item: item.get("timestamp", ""))
    return _response(200, shipment)


def _update_status(event: dict[str, Any], shipment_id: str, customer_id: str) -> dict[str, Any]:
    payload = _body(event)
    new_status = str(payload.get("status", "")).strip()
    status_aliases = {
        "Pending": "CREATED",
        "Created": "CREATED",
        "In Transit": "IN_TRANSIT",
        "Delivered": "DELIVERED",
        "Cancelled": "CANCELLED",
    }
    new_status = status_aliases.get(new_status, new_status)
    allowed_statuses = {"CREATED", "IN_TRANSIT", "DELIVERED", "CANCELLED"}
    if new_status not in allowed_statuses:
        return _response(400, {"message": f"status must be one of: {', '.join(sorted(allowed_statuses))}."})

    try:
        result = _shipments.update_item(
            Key={"id": shipment_id},
            UpdateExpression="SET #status = :status, updatedAt = :updatedAt",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":status": new_status, ":updatedAt": _now()},
            ConditionExpression="attribute_exists(id)",
            ReturnValues="ALL_NEW",
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _response(404, {"message": "Shipment not found."})
        raise

    _write_event(_event(shipment_id, "STATUS_CHANGED", customer_id, newStatus=new_status))
    _queue(shipment_id, "STATUS_CHANGED", newStatus=new_status)
    return _response(200, result["Attributes"])


def _create_document(event: dict[str, Any], shipment_id: str, customer_id: str, admin: bool) -> dict[str, Any]:
    shipment = _shipment(shipment_id)
    if not shipment:
        return _response(404, {"message": "Shipment not found."})
    if not _owned(shipment, customer_id, admin):
        return _response(403, {"message": "You are not allowed to modify this shipment."})
    payload = _body(event)
    file_name = os.path.basename(str(payload.get("fileName", "")).strip())
    content_type = str(payload.get("contentType", "application/octet-stream"))
    if not file_name:
        return _response(400, {"message": "fileName is required."})

    document_key = f"shipments/{shipment_id}/{uuid.uuid4()}-{file_name}"
    url = _s3.generate_presigned_url(
        "put_object",
        Params={"Bucket": DOCUMENTS_BUCKET, "Key": document_key, "ContentType": content_type},
        ExpiresIn=900,
    )
    # Documents share the configured events table only when no separate table exists;
    # the document key itself is recorded on the shipment for retrieval.
    _shipments.update_item(
        Key={"id": shipment_id},
        UpdateExpression="SET documentKeys = list_append(if_not_exists(documentKeys, :empty), :keys), updatedAt = :updatedAt",
        ExpressionAttributeValues={":empty": [], ":keys": [document_key], ":updatedAt": _now()},
    )
    return _response(200, {"presignedUrl": url, "documentKey": document_key})


def _documents(shipment_id: str, customer_id: str, admin: bool) -> dict[str, Any]:
    shipment = _shipment(shipment_id)
    if not shipment:
        return _response(404, {"message": "Shipment not found."})
    if not _owned(shipment, customer_id, admin):
        return _response(403, {"message": "You are not allowed to view this shipment."})
    return _response(200, {"documentKeys": shipment.get("documentKeys", [])})


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Handle all API Gateway routes and always return an API response."""
    try:
        if not all((SHIPMENTS_TABLE_NAME, EVENTS_TABLE_NAME, DOCUMENTS_BUCKET, PROCESSING_QUEUE_URL)):
            logger.error("One or more required environment variables are missing.")
            return _response(500, {"message": "The service is not configured."})

        customer_id, admin = _identity(event)
        if not customer_id:
            return _response(403, {"message": "Authenticated customer identity is required."})
        method, resource, shipment_id = _request(event)

        if method == "POST" and resource == "/shipments":
            return _create(event, customer_id)
        if method == "GET" and resource == "/shipments":
            return _response(200, {"items": _list_shipments(customer_id, admin)})
        if not shipment_id:
            return _response(404, {"message": "Route not found."})
        if method == "GET" and resource == "/shipments/{id}":
            return _detail(shipment_id, customer_id, admin)
        if method == "PUT" and resource == "/shipments/{id}/status":
            if not admin:
                return _response(403, {"message": "Admin access is required."})
            return _update_status(event, shipment_id, customer_id)
        if method == "POST" and resource == "/shipments/{id}/documents":
            return _create_document(event, shipment_id, customer_id, admin)
        if method == "GET" and resource == "/shipments/{id}/documents":
            return _documents(shipment_id, customer_id, admin)
        return _response(404, {"message": "Route not found."})
    except (ValueError, json.JSONDecodeError) as error:
        logger.warning("Invalid request: %s", error)
        return _response(400, {"message": str(error)})
    except (BotoCoreError, ClientError, Exception) as error:
        logger.exception("Unhandled api-handler error")
        return _response(500, {"message": "Internal server error."})
