"""Process shipment events received from an SQS event source mapping."""

import json
import logging
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3


logger = logging.getLogger()
logger.setLevel(logging.INFO)

SHIPMENTS_TABLE_NAME = os.environ["SHIPMENTS_TABLE"]
EVENTS_TABLE_NAME = os.environ["EVENTS_TABLE"]
NOTIFICATIONS_TOPIC_ARN = os.environ["NOTIFICATIONS_TOPIC_ARN"]

_dynamodb = boto3.resource("dynamodb")
_sns = boto3.client("sns")
_shipments = _dynamodb.Table(SHIPMENTS_TABLE_NAME)
_events = _dynamodb.Table(EVENTS_TABLE_NAME)

CARRIERS = ("Speedex", "BlueDart Sim", "ExpressWay")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.isoformat()


def _created_at(item: dict[str, Any]) -> datetime:
    value = item.get("createdAt")
    if not value:
        raise ValueError("Shipment is missing createdAt")
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _publish(message: str, shipment_id: str) -> None:
    logger.info("Publishing notification: shipmentId=%s message=%s", shipment_id, message)
    _sns.publish(
        TopicArn=NOTIFICATIONS_TOPIC_ARN,
        Subject="Smart Logistics shipment update",
        Message=message,
    )


def _process_created(shipment_id: str) -> None:
    logger.info("Processing SHIPMENT_CREATED: shipmentId=%s", shipment_id)
    result = _shipments.get_item(Key={"id": shipment_id})
    shipment = result.get("Item")
    if not shipment:
        raise ValueError(f"Shipment not found: {shipment_id}")

    carrier = random.choice(CARRIERS)
    eta = _created_at(shipment) + timedelta(days=random.randint(2, 5))
    eta_value = _timestamp(eta)
    logger.info(
        "Assigning carrier: shipmentId=%s carrier=%s eta=%s",
        shipment_id,
        carrier,
        eta_value,
    )

    _shipments.update_item(
        Key={"id": shipment_id},
        UpdateExpression=(
            "SET #status = :status, assignedCarrier = :carrier, "
            "estimatedDelivery = :eta, updatedAt = :updatedAt"
        ),
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={
            ":status": "ACCEPTED",
            ":carrier": carrier,
            ":eta": eta_value,
            ":updatedAt": _timestamp(_now()),
        },
        ConditionExpression="attribute_exists(id)",
    )
    logger.info("Shipment updated to ACCEPTED: shipmentId=%s", shipment_id)

    _events.put_item(
        Item={
            "shipmentId": shipment_id,
            "eventId": str(uuid.uuid4()),
            "eventType": "ACCEPTED",
            "carrier": carrier,
            "estimatedDelivery": eta_value,
            "timestamp": _timestamp(_now()),
        }
    )
    logger.info("ACCEPTED event written: shipmentId=%s", shipment_id)
    _publish(
        f"Your shipment {shipment_id} has been accepted and assigned to {carrier}.",
        shipment_id,
    )


def _process_status_changed(shipment_id: str, new_status: str) -> None:
    logger.info("Processing STATUS_CHANGED: shipmentId=%s newStatus=%s", shipment_id, new_status)
    _publish(f"Your shipment {shipment_id} status is now {new_status}.", shipment_id)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    """Process every SQS record; SDK failures intentionally propagate for retry/DLQ."""
    records = event.get("Records", [])
    logger.info("shipment-worker invoked: records=%d", len(records))
    processed = 0

    for record in records:
        message = json.loads(record["body"])
        shipment_id = message["shipmentId"]
        event_type = message["eventType"]
        logger.info("Received SQS message: shipmentId=%s eventType=%s", shipment_id, event_type)

        if event_type == "SHIPMENT_CREATED":
            _process_created(shipment_id)
        elif event_type == "STATUS_CHANGED":
            _process_status_changed(shipment_id, message["newStatus"])
        else:
            raise ValueError(f"Unsupported eventType: {event_type}")
        processed += 1

    logger.info("shipment-worker completed: processed=%d", processed)
    return {"processed": processed}
