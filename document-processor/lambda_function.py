"""Process and record valid shipment documents uploaded to S3."""

import json
import logging
import os
import posixpath
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import BotoCoreError, ClientError


logger = logging.getLogger()
logger.setLevel(logging.INFO)

SHIPMENTS_TABLE_NAME = os.getenv("SHIPMENTS_TABLE", "")
EVENTS_TABLE_NAME = os.getenv("EVENTS_TABLE", "")

_dynamodb = boto3.resource("dynamodb")
_s3 = boto3.client("s3")
_shipments = _dynamodb.Table(SHIPMENTS_TABLE_NAME) if SHIPMENTS_TABLE_NAME else None
_events = _dynamodb.Table(EVENTS_TABLE_NAME) if EVENTS_TABLE_NAME else None

ALLOWED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}
MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_object(record: dict[str, Any]) -> tuple[str, str, str] | None:
    bucket = record.get("s3", {}).get("bucket", {}).get("name", "")
    raw_key = record.get("s3", {}).get("object", {}).get("key", "")
    key = unquote_plus(raw_key)
    parts = key.split("/", 2)
    if len(parts) != 3 or parts[0] != "shipments" or not parts[1] or not parts[2]:
        logger.warning("REJECTED invalid object key: %s", key)
        return None
    return bucket, key, parts[1]


def _object_size(record: dict[str, Any], bucket: str, key: str) -> int:
    event_size = record.get("s3", {}).get("object", {}).get("size")
    if event_size is not None:
        return int(event_size)
    head = _s3.head_object(Bucket=bucket, Key=key)
    return int(head["ContentLength"])


def _write_shipment_document(shipment_id: str, key: str) -> None:
    _shipments.update_item(
        Key={"id": shipment_id},
        UpdateExpression="SET documentKeys = list_append(if_not_exists(documentKeys, :empty), :keys), updatedAt = :updatedAt",
        ExpressionAttributeValues={":empty": [], ":keys": [key], ":updatedAt": _now()},
        ConditionExpression="attribute_exists(id)",
    )


def _write_event(shipment_id: str, key: str) -> None:
    _events.put_item(
        Item={
            "shipmentId": shipment_id,
            "eventId": str(uuid.uuid4()),
            "eventType": "DOCUMENT_UPLOADED",
            "documentKey": key,
            "timestamp": _now(),
        }
    )


def _process_record(record: dict[str, Any]) -> str:
    parsed = _parse_object(record)
    if not parsed:
        return "rejected"
    bucket, key, shipment_id = parsed
    filename = posixpath.basename(key)
    extension = posixpath.splitext(filename)[1].lower()
    logger.info("START document validation: shipmentId=%s filename=%s key=%s", shipment_id, filename, key)

    if extension not in ALLOWED_EXTENSIONS:
        logger.warning(
            "REJECTED document: shipmentId=%s filename=%s reason=unsupported extension (%s)",
            shipment_id,
            filename,
            extension or "none",
        )
        return "rejected"

    try:
        size = _object_size(record, bucket, key)
    except (BotoCoreError, ClientError) as error:
        logger.exception(
            "REJECTED document: shipmentId=%s filename=%s reason=unable to determine object size: %s",
            shipment_id,
            filename,
            error,
        )
        return "rejected"

    if size >= MAX_FILE_SIZE_BYTES:
        logger.warning(
            "REJECTED document: shipmentId=%s filename=%s reason=size %d bytes is not under 5 MB",
            shipment_id,
            filename,
            size,
        )
        return "rejected"

    logger.info(
        "ACCEPTED document: shipmentId=%s filename=%s size=%d bytes; updating shipment",
        shipment_id,
        filename,
        size,
    )
    _write_shipment_document(shipment_id, key)
    logger.info("Shipment documentKeys updated: shipmentId=%s filename=%s", shipment_id, filename)
    _write_event(shipment_id, key)
    logger.info("DOCUMENT_UPLOADED event written: shipmentId=%s filename=%s", shipment_id, filename)
    return "accepted"


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Process all S3 records in the notification and report a summary."""
    logger.info("document-processor invoked: records=%d", len(event.get("Records", [])))
    if not SHIPMENTS_TABLE_NAME or not EVENTS_TABLE_NAME:
        logger.error("REJECTED invocation: SHIPMENTS_TABLE or EVENTS_TABLE is not configured")
        return {"accepted": 0, "rejected": 0}

    accepted = 0
    rejected = 0
    for record in event.get("Records", []):
        try:
            if _process_record(record) == "accepted":
                accepted += 1
            else:
                rejected += 1
        except (BotoCoreError, ClientError):
            rejected += 1
            logger.exception("REJECTED document: database update failed; object was left in S3")
        except Exception:
            rejected += 1
            logger.exception("REJECTED document: unexpected processing error; object was left in S3")

    summary = {"accepted": accepted, "rejected": rejected}
    logger.info("document-processor completed: %s", json.dumps(summary))
    return summary
