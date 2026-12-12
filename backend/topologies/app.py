import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

WORKSPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
TOPOLOGY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MAX_GRAPH_BYTES = 300_000
MAX_NAME = 80

_dynamodb = None


def _resource():
    global _dynamodb
    if _dynamodb is None:
        endpoint = os.environ.get("DYNAMODB_ENDPOINT", "").strip()
        if endpoint:
            # A fresh session ignores AWS_SESSION_TOKEN. SAM local injects one,
            # and DynamoDB Local rejects it with UnrecognizedClientException.
            session = boto3.Session(
                aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "local"),
                aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "local"),
                region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-2"),
            )
            _dynamodb = session.resource("dynamodb", endpoint_url=endpoint)
        else:
            _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def _table():
    return _resource().Table(os.environ["TABLE_NAME"])


def _response(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body),
    }


def _headers(event):
    return {key.lower(): value for key, value in (event.get("headers") or {}).items()}


def _workspace(event):
    headers = _headers(event)
    query = event.get("queryStringParameters") or {}
    raw = (headers.get("x-workspace-id") or query.get("ws") or "").strip()
    if not WORKSPACE_RE.match(raw):
        return None
    return raw


def _body(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded") and raw:
        import base64

        raw = base64.b64decode(raw).decode("utf-8")
    if isinstance(raw, str) and len(raw.encode("utf-8")) > MAX_GRAPH_BYTES:
        return None, _response(413, {"error": "La arquitectura pesa demasiado (maximo 300 KB)."})
    if not raw:
        return {}, None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None, _response(400, {"error": "El cuerpo no es JSON."})
    if not isinstance(parsed, dict):
        return None, _response(400, {"error": "El cuerpo tiene que ser un objeto JSON."})
    return parsed, None


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _public_item(item, include_graph):
    graph = None
    if include_graph and item.get("graphJson"):
        graph = json.loads(item["graphJson"])
    return {
        "topologyId": item.get("topologyId"),
        "workspaceId": item.get("workspaceId"),
        "name": item.get("name"),
        "public": item.get("gsi1pk") == "PUBLIC",
        "updatedAt": item.get("updatedAt"),
        "graph": graph,
    }


def _graph_document(payload):
    graph = payload.get("graph")
    if not isinstance(graph, dict):
        return None, "Falta el objeto graph."
    encoded = json.dumps(graph, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_GRAPH_BYTES:
        return None, "La arquitectura pesa demasiado (maximo 300 KB)."
    name = str(payload.get("name") or graph.get("name") or "").strip()
    if not name or len(name) > MAX_NAME:
        return None, "El nombre es obligatorio y no puede pasar de 80 caracteres."
    return {"name": name, "graphJson": encoded.decode("utf-8"), "public": bool(payload.get("public"))}, None


def _item(workspace_id, topology_id, document, updated_at):
    item = {
        "pk": f"WORKSPACE#{workspace_id}",
        "sk": f"TOPOLOGY#{topology_id}",
        "entityType": "TOPOLOGY",
        "topologyId": topology_id,
        "workspaceId": workspace_id,
        "name": document["name"],
        "updatedAt": updated_at,
        "graphJson": document["graphJson"],
    }
    if document["public"]:
        item["gsi1pk"] = "PUBLIC"
        item["gsi1sk"] = updated_at
    return item


def _put(workspace_id, topology_id, document):
    updated_at = _now()
    _table().put_item(Item=_item(workspace_id, topology_id, document, updated_at))
    return {
        "topologyId": topology_id,
        "workspaceId": workspace_id,
        "name": document["name"],
        "public": document["public"],
        "updatedAt": updated_at,
    }


def _get(workspace_id, topology_id):
    result = _table().get_item(
        Key={"pk": f"WORKSPACE#{workspace_id}", "sk": f"TOPOLOGY#{topology_id}"}
    )
    return result.get("Item")


def lambda_handler(event, context):
    route = event.get("routeKey") or ""
    try:
        if route == "GET /gallery":
            return _gallery()
        workspace_id = _workspace(event)
        if workspace_id is None:
            return _response(400, {"error": "Falta un workspace valido en X-Workspace-Id o en ?ws=."})
        if route == "GET /topologies":
            return _list(workspace_id)
        if route == "POST /topologies":
            return _create(event, workspace_id)
        topology_id = (event.get("pathParameters") or {}).get("id", "")
        if not TOPOLOGY_RE.match(topology_id):
            return _response(400, {"error": "El id de la arquitectura no es valido."})
        if route == "GET /topologies/{id}":
            return _read(workspace_id, topology_id)
        if route == "PUT /topologies/{id}":
            return _update(event, workspace_id, topology_id)
        if route == "DELETE /topologies/{id}":
            return _delete(workspace_id, topology_id)
        return _response(404, {"error": "Ruta no encontrada."})
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "ClientError")
        logger.warning("dynamodb %s", code)
        status = 400 if code == "ValidationException" else 500
        return _response(status, {"error": "No pude usar la tabla.", "code": code})


def _list(workspace_id):
    result = _table().query(
        KeyConditionExpression=Key("pk").eq(f"WORKSPACE#{workspace_id}")
        & Key("sk").begins_with("TOPOLOGY#")
    )
    items = [_public_item(item, include_graph=True) for item in result.get("Items", [])]
    items.sort(key=lambda item: item.get("updatedAt") or "", reverse=True)
    return _response(200, {"topologies": items})


def _create(event, workspace_id):
    payload, error = _body(event)
    if error:
        return error
    document, message = _graph_document(payload)
    if message and "pesa demasiado" in message:
        return _response(413, {"error": message})
    if message:
        return _response(400, {"error": message})
    created = _put(workspace_id, str(uuid.uuid4()), document)
    return _response(201, created)


def _read(workspace_id, topology_id):
    item = _get(workspace_id, topology_id)
    if not item:
        return _response(404, {"error": "No existe esa arquitectura en este workspace."})
    return _response(200, _public_item(item, include_graph=True))


def _update(event, workspace_id, topology_id):
    if not _get(workspace_id, topology_id):
        return _response(404, {"error": "No existe esa arquitectura en este workspace."})
    payload, error = _body(event)
    if error:
        return error
    document, message = _graph_document(payload)
    if message and "pesa demasiado" in message:
        return _response(413, {"error": message})
    if message:
        return _response(400, {"error": message})
    return _response(200, _put(workspace_id, topology_id, document))


def _delete(workspace_id, topology_id):
    if not _get(workspace_id, topology_id):
        return _response(404, {"error": "No existe esa arquitectura en este workspace."})
    _table().delete_item(Key={"pk": f"WORKSPACE#{workspace_id}", "sk": f"TOPOLOGY#{topology_id}"})
    return _response(200, {"deleted": True, "topologyId": topology_id})


def _gallery():
    result = _table().query(
        IndexName="PublicGalleryIndex",
        KeyConditionExpression=Key("gsi1pk").eq("PUBLIC"),
        ScanIndexForward=False,
        Limit=20,
    )
    items = [_public_item(item, include_graph=True) for item in result.get("Items", [])]
    return _response(200, {"topologies": items})
