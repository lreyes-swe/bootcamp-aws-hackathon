import json
import logging
import os

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

MAX_BODY_BYTES = 300_000
DEFAULT_MODEL_ID = "us.amazon.nova-lite-v1:0"

SYSTEM_PROMPT = """Eres un arquitecto de soluciones AWS. Revisas un gemelo digital de una arquitectura y respondes SOLO con JSON valido, sin markdown.
El JSON tiene esta forma:
{"recommendations":[{"pillar":"reliability","severity":"high","nodeId":"id-o-vacio","text":"recomendacion corta en espanol"}]}
pillar es uno de: operationalExcellence, security, reliability, performanceEfficiency, costOptimization, sustainability.
severity es high, medium o low.
Como maximo 6 recomendaciones, ancladas al AWS Well-Architected Framework y a los fallos inyectados.
Si no hay fallos, di que la linea base esta sana y que conviene comparar el despues."""

_bedrock = None


def _response(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def _parse_body(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded") and raw:
        import base64

        raw = base64.b64decode(raw).decode("utf-8")
    if not raw:
        return None, _response(400, {"error": "Falta el grafo a analizar."})
    if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
        return None, _response(413, {"error": "La arquitectura pesa demasiado (maximo 300 KB)."})
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None, _response(400, {"error": "El cuerpo no es JSON."})
    if not isinstance(payload, dict):
        return None, _response(400, {"error": "El cuerpo tiene que ser un objeto JSON."})
    graph = payload.get("graph") if isinstance(payload.get("graph"), dict) else payload
    if not isinstance(graph.get("nodes"), list):
        return None, _response(400, {"error": "El grafo necesita una lista de nodos."})
    return graph, None


def _compact(graph):
    nodes = []
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        nodes.append(
            {
                "id": node.get("id"),
                "service": node.get("service"),
                "name": node.get("name"),
                "role": node.get("role"),
                "faults": node.get("faults") or [],
            }
        )
    edges = []
    for edge in graph.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        edges.append(
            {
                "from": edge.get("from"),
                "to": edge.get("to"),
                "kind": edge.get("kind") or "traffic",
            }
        )
    return {
        "name": graph.get("name"),
        "phase": graph.get("phase"),
        "scenarioId": graph.get("scenarioId"),
        "nodes": nodes,
        "edges": edges,
    }


def _has_fault(nodes, fault_type, service=None):
    for node in nodes:
        if service and node.get("service") != service:
            continue
        for fault in node.get("faults") or []:
            if isinstance(fault, dict) and fault.get("type") == fault_type:
                return node
    return None


def _edge_to(edges, source_id, service_by_id, service):
    for edge in edges:
        if edge.get("from") != source_id:
            continue
        target = service_by_id.get(edge.get("to"))
        if target and target.get("service") == service:
            return True
    return False


def local_recommendations(graph):
    """Deterministic Well-Architected notes used by the local stub and the cloud fallback."""
    compact = _compact(graph)
    nodes = compact["nodes"]
    edges = compact["edges"]
    by_id = {node.get("id"): node for node in nodes}
    found = []

    def add(pillar, severity, node, text):
        found.append(
            {
                "pillar": pillar,
                "severity": severity,
                "nodeId": (node or {}).get("id") or "",
                "text": text,
            }
        )

    poisoned = _has_fault(nodes, "poison_pill", "sqs")
    if poisoned:
        rescued = any(
            (by_id.get(edge.get("to")) or {}).get("role") == "dlq"
            for edge in edges
            if edge.get("from") == poisoned.get("id")
        )
        if rescued:
            add(
                "reliability",
                "low",
                poisoned,
                "La poison pill sale hacia una DLQ. El consumidor principal sigue y el mensaje no se pierde en silencio.",
            )
        else:
            add(
                "reliability",
                "high",
                poisoned,
                "Hay una poison pill en SQS y no aparece una DLQ. Esos mensajes se pierden y el consumidor no avanza.",
            )

    if _has_fault(nodes, "throttling_429"):
        node = _has_fault(nodes, "throttling_429")
        add(
            "performanceEfficiency",
            "high",
            node,
            "El 429 alarga la cola de espera. El p99 sube aunque parte del trafico todavia pase.",
        )

    if _has_fault(nodes, "rds_lock", "rds"):
        add(
            "reliability",
            "high",
            _has_fault(nodes, "rds_lock", "rds"),
            "El bloqueo en RDS/Oracle frena a quien escribe y a quien lee. Conviene acotar la transaccion y separar lecturas.",
        )

    if _has_fault(nodes, "dx_down", "directconnect"):
        add(
            "reliability",
            "high",
            _has_fault(nodes, "dx_down", "directconnect"),
            "Direct Connect esta cortado. El camino hibrido hacia Oracle no tiene por donde salir.",
        )

    if _has_fault(nodes, "sns_amnesia", "sns"):
        add(
            "reliability",
            "high",
            _has_fault(nodes, "sns_amnesia", "sns"),
            "SNS pierde el aviso. Quien esta suscrito no se entera y el mensaje cuenta como perdido.",
        )

    if _has_fault(nodes, "access_denied", "iam"):
        add(
            "security",
            "high",
            _has_fault(nodes, "access_denied", "iam"),
            "IAM responde 403 AccessDenied. El SLA baja porque la llamada se rechaza, pero no es un mensaje de cola perdido.",
        )

    if _has_fault(nodes, "waf_block", "waf"):
        add(
            "security",
            "medium",
            _has_fault(nodes, "waf_block", "waf"),
            "WAF filtra en el borde. Parte del trafico no llega al origen, que es el control esperado.",
        )

    if _has_fault(nodes, "az_down"):
        add(
            "reliability",
            "high",
            _has_fault(nodes, "az_down"),
            "Una zona de disponibilidad esta caida. Si el servicio vive solo ahi, el SLA y el p99 se desploman juntos.",
        )

    if _has_fault(nodes, "nat_down", "nat"):
        add(
            "reliability",
            "high",
            _has_fault(nodes, "nat_down", "nat"),
            "El NAT Gateway de esa subred publica no encamina salida. Las instancias privadas de esa AZ se quedan sin internet.",
        )

    alarm = _has_fault(nodes, "cloudwatch_alarm", "cloudwatch")
    if alarm:
        delivered = _edge_to(edges, alarm.get("id"), by_id, "sns")
        if delivered:
            add(
                "operationalExcellence",
                "medium",
                alarm,
                "La alarma de CloudWatch llega a SNS. El fallo de fondo sigue, pero alguien recibe el aviso.",
            )
        else:
            add(
                "operationalExcellence",
                "high",
                alarm,
                "La alarma disparo y no tiene un destino SNS. El sintoma queda dentro de CloudWatch.",
            )
    elif any(node.get("service") == "cloudwatch" for node in nodes) and (
        _has_fault(nodes, "latency") or _has_fault(nodes, "thread_exhaustion")
    ):
        add(
            "operationalExcellence",
            "high",
            next(node for node in nodes if node.get("service") == "cloudwatch"),
            "El servicio ya esta degradado y la alarma sigue muda. Operar asi es enterarse por el usuario.",
        )

    if _has_fault(nodes, "thread_exhaustion"):
        add(
            "performanceEfficiency",
            "medium",
            _has_fault(nodes, "thread_exhaustion"),
            "El agotamiento de hilos estira la latencia. Menos trabajo concurrente o una cola delante alivia el p99.",
        )

    if _has_fault(nodes, "latency") and not any(item["pillar"] == "performanceEfficiency" for item in found):
        add(
            "performanceEfficiency",
            "medium",
            _has_fault(nodes, "latency"),
            "Hay latencia inyectada en el camino. El p99 se mueve antes de que el SLA llegue a cero.",
        )

    if not found:
        add(
            "reliability",
            "low",
            None,
            "La linea base no tiene fallos inyectados. Compara el despues del mismo escenario para ver el radio de impacto.",
        )
        add(
            "costOptimization",
            "low",
            None,
            "Mantener el gemelo en un canvas evita descubrir estos fallos en la cuenta real.",
        )

    return found[:6]


def _client():
    global _bedrock
    if _bedrock is None:
        _bedrock = boto3.client(
            "bedrock-runtime",
            config=Config(retries={"max_attempts": 5, "mode": "adaptive"}),
        )
    return _bedrock


def _model_id():
    return os.environ.get("BEDROCK_MODEL_ID", DEFAULT_MODEL_ID).strip() or DEFAULT_MODEL_ID


def _extract_recommendations(text):
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        fence = cleaned.rfind("```")
        if fence >= 0:
            cleaned = cleaned[:fence]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    rows = data.get("recommendations") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        normalized.append(
            {
                "pillar": str(row.get("pillar") or "reliability"),
                "severity": str(row.get("severity") or "medium"),
                "nodeId": str(row.get("nodeId") or ""),
                "text": str(row.get("text") or "").strip(),
            }
        )
    usable = [row for row in normalized if row["text"]]
    return usable or None


def _converse(graph):
    response = _client().converse(
        modelId=_model_id(),
        system=[{"text": SYSTEM_PROMPT}],
        messages=[
            {
                "role": "user",
                "content": [{"text": json.dumps(_compact(graph), ensure_ascii=False)}],
            }
        ],
        inferenceConfig={"maxTokens": 1024, "temperature": 0.2},
    )
    blocks = response.get("output", {}).get("message", {}).get("content") or []
    text = ""
    for block in blocks:
        if isinstance(block, dict) and block.get("text"):
            text += block["text"]
    return text


def lambda_handler(event, context):
    route = event.get("routeKey") or ""
    if route and route != "POST /analyze":
        return _response(404, {"error": "Ruta no encontrada."})
    graph, error = _parse_body(event)
    if error:
        return error

    mode = os.environ.get("ANALYZE_MODE", "bedrock").strip().lower()
    if mode == "stub":
        return _response(
            200,
            {
                "source": "stub",
                "note": "Analisis local sin Bedrock.",
                "recommendations": local_recommendations(graph),
            },
        )

    try:
        text = _converse(graph)
    except (ClientError, BotoCoreError) as error:
        code = "BotoCoreError"
        if isinstance(error, ClientError):
            code = error.response.get("Error", {}).get("Code", "ClientError")
        logger.warning("bedrock fallback %s", code)
        return _response(
            200,
            {
                "source": "fallback",
                "warning": f"Bedrock no respondio ({code}). Mostramos recomendaciones locales para que el demo siga.",
                "recommendations": local_recommendations(graph),
            },
        )

    parsed = _extract_recommendations(text)
    if parsed:
        return _response(200, {"source": "bedrock", "recommendations": parsed})
    return _response(
        200,
        {
            "source": "bedrock",
            "recommendations": [],
            "text": text,
        },
    )
