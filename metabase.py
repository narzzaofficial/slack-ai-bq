import os
import time
import requests
from dotenv import load_dotenv
from nlp import validate_spec, generate_sql_from_spec

load_dotenv()

METABASE_URL = os.getenv("METABASE_URL")
METABASE_USER = os.getenv("METABASE_USER")
METABASE_PASS = os.getenv("METABASE_PASS")


def log_event(label, payload):
    try:
        print(f"{label}: {payload}")
    except Exception:
        print(f"{label}: <unprintable>")


def request_with_retry(method, url, headers=None, json_body=None, timeout=10, retries=2):
    last_error = None
    for attempt in range(retries + 1):
        try:
            res = requests.request(
                method,
                url,
                headers=headers,
                json=json_body,
                timeout=timeout,
            )
            return res
        except Exception as e:
            last_error = e
            time.sleep(0.5 * (attempt + 1))
    raise last_error


def get_metabase_session():
    if not METABASE_URL:
        log_event("METABASE_CONFIG_ERROR", "METABASE_URL is missing")
        return None
    try:
        res = requests.post(
            f"{METABASE_URL}/api/session",
            json={"username": METABASE_USER, "password": METABASE_PASS},
            timeout=10,
        )
        data = res.json()
        return data.get("id")
    except Exception as e:
        log_event("METABASE_SESSION_ERROR", str(e))
        return None


def get_database_id(session):
    if not session:
        return None
    try:
        res = request_with_retry(
            "GET",
            f"{METABASE_URL}/api/database",
            headers={"X-Metabase-Session": session},
            timeout=10,
            retries=2,
        )

        data = res.json()
        log_event("DATABASE_LIST", data)

        for db in data.get("data", []):
            log_event("DB", {"id": db.get("id"), "name": db.get("name")})

        if data.get("data"):
            return data["data"][0].get("id")
        return None
    except Exception as e:
        log_event("METABASE_DB_ERROR", str(e))
        return None


def build_visualization_settings(spec):
    if not isinstance(spec, dict):
        return {}

    display = spec.get("visualization")
    metric = spec.get("metric")
    dimension = spec.get("dimension")
    time_spec = spec.get("time")
    time_filter_only = bool(spec.get("time_filter_only"))

    metric_map = {
        "revenue": "total_revenue",
        "orders": "total_orders",
        "users": "total_users",
        "avg_order_value": "avg_order_value",
    }
    dimension_map = {
        "country": "country",
        "city": "city",
        "category": "category",
        "product": "product",
    }

    metric_alias = metric_map.get(metric, "value")
    dimension_alias = dimension_map.get(dimension)
    time_bucket = "period" if time_spec and not time_filter_only else None

    settings = {}

    if display in ["line", "area"]:
        if time_bucket:
            settings["graph.dimensions"] = [time_bucket]
            settings["graph.metrics"] = [metric_alias]
            if dimension_alias:
                settings["graph.series"] = [dimension_alias]
        elif dimension_alias:
            settings["graph.dimensions"] = [dimension_alias]
            settings["graph.metrics"] = [metric_alias]
    elif display == "bar":
        if dimension_alias:
            settings["graph.dimensions"] = [dimension_alias]
            settings["graph.metrics"] = [metric_alias]
        elif time_bucket:
            settings["graph.dimensions"] = [time_bucket]
            settings["graph.metrics"] = [metric_alias]
    elif display == "scalar":
        settings["scalar"] = {"metric": metric_alias}

    return settings


def create_metabase_question(
    sql,
    display,
    create_public=True,
    visualization_settings=None,
    name=None,
):
    if not sql:
        raise Exception("Cannot create Metabase question: SQL is empty.")

    session = get_metabase_session()
    db_id = get_database_id(session)
    if not session or not db_id:
        raise Exception("Metabase session or database not available.")

    res = request_with_retry(
        "POST",
        f"{METABASE_URL}/api/card",
        headers={
            "X-Metabase-Session": session,
            "Content-Type": "application/json",
        },
        json_body={
            "name": name or "AI Query",
            "dataset_query": {
                "type": "native",
                "native": {"query": sql},
                "database": db_id,
            },
            "display": display,
            "visualization_settings": visualization_settings or {},
        },
        timeout=10,
        retries=2,
    )

    data = res.json()
    log_event("METABASE_CARD_RESPONSE", data)

    if "id" not in data:
        raise Exception(f"Metabase error: {data}")

    card_id = data["id"]

    if not create_public:
        return card_id, None

    res_public = request_with_retry(
        "POST",
        f"{METABASE_URL}/api/card/{card_id}/public_link",
        headers={"X-Metabase-Session": session},
        timeout=10,
        retries=2,
    )

    public_data = res_public.json()
    log_event("PUBLIC_LINK_RESPONSE", public_data)

    uuid = public_data.get("uuid")

    if not uuid:
        raise Exception(f"Failed to generate public link: {public_data}")

    return card_id, uuid


def create_metabase_dashboard(name):
    session = get_metabase_session()
    if not session:
        raise Exception("Metabase session not available.")

    res = request_with_retry(
        "POST",
        f"{METABASE_URL}/api/dashboard",
        headers={
            "X-Metabase-Session": session,
            "Content-Type": "application/json",
        },
        json_body={"name": name},
        timeout=10,
        retries=2,
    )

    data = res.json()
    log_event("METABASE_DASHBOARD_RESPONSE", data)
    dashboard_id = data.get("id")
    if not dashboard_id:
        raise Exception(f"Metabase dashboard error: {data}")
    return dashboard_id, session


def add_card_to_dashboard(session, dashboard_id, card_id, row, col, size_x, size_y):
    res = post_dashboard_card(
        session,
        f"{METABASE_URL}/api/dashboard/{dashboard_id}/cards",
        card_id,
        row,
        col,
        size_x,
        size_y,
        "METABASE_DASHBOARD_CARD_RESPONSE",
    )

    if res is None:
        return

    if res.get("status") == 404 and str(res.get("data")).find("API endpoint does not exist") >= 0:
        res_alt = post_dashboard_card(
            session,
            f"{METABASE_URL}/api/dashboard/{dashboard_id}/dashcards",
            card_id,
            row,
            col,
            size_x,
            size_y,
            "METABASE_DASHBOARD_DASHCARD_RESPONSE",
        )
        if res_alt is None:
            return
        if res_alt.get("status") == 404 and str(res_alt.get("data")).find("API endpoint does not exist") >= 0:
            add_card_to_dashboard_via_put(
                session,
                dashboard_id,
                card_id,
                row,
                col,
                size_x,
                size_y,
            )
            return

        if res_alt.get("status", 500) >= 300:
            raise Exception(f"Metabase add card failed: {res_alt.get('data')}")
        if "id" not in (res_alt.get("data") or {}):
            raise Exception(f"Metabase add card missing id: {res_alt.get('data')}")
        return

    if res.get("status", 500) >= 300:
        raise Exception(f"Metabase add card failed: {res.get('data')}")
    if "id" not in (res.get("data") or {}):
        raise Exception(f"Metabase add card missing id: {res.get('data')}")


def post_dashboard_card(session, url, card_id, row, col, size_x, size_y, log_label):
    try:
        res = request_with_retry(
            "POST",
            url,
            headers={
                "X-Metabase-Session": session,
                "Content-Type": "application/json",
            },
            json_body={
                "cardId": card_id,
                "row": row,
                "col": col,
                "sizeX": size_x,
                "sizeY": size_y,
            },
            timeout=10,
            retries=2,
        )
    except Exception as e:
        log_event(log_label, {"error": str(e)})
        return None

    try:
        data = res.json()
    except Exception:
        data = {"raw": res.text}
    payload = {"status": res.status_code, "data": data}
    log_event(log_label, payload)
    return payload


def add_card_to_dashboard_via_put(session, dashboard_id, card_id, row, col, size_x, size_y):
    res = request_with_retry(
        "GET",
        f"{METABASE_URL}/api/dashboard/{dashboard_id}",
        headers={"X-Metabase-Session": session},
        timeout=10,
        retries=2,
    )

    data = res.json()
    dashcards = data.get("dashcards", [])
    dashcards.append(
        {
            "id": -1,
            "card_id": card_id,
            "row": row,
            "col": col,
            "size_x": size_x,
            "size_y": size_y,
            "parameter_mappings": [],
            "visualization_settings": {},
            "series": [],
        }
    )

    res_put = request_with_retry(
        "PUT",
        f"{METABASE_URL}/api/dashboard/{dashboard_id}",
        headers={
            "X-Metabase-Session": session,
            "Content-Type": "application/json",
        },
        json_body={"dashcards": dashcards},
        timeout=10,
        retries=2,
    )

    try:
        put_data = res_put.json()
    except Exception:
        put_data = {"raw": res_put.text}
    log_event("METABASE_DASHBOARD_PUT", {"status": res_put.status_code, "data": put_data})

    if res_put.status_code >= 300:
        raise Exception(f"Metabase dashboard update failed: {put_data}")


def create_dashboard_public_link(session, dashboard_id):
    res = request_with_retry(
        "POST",
        f"{METABASE_URL}/api/dashboard/{dashboard_id}/public_link",
        headers={"X-Metabase-Session": session},
        timeout=10,
        retries=2,
    )

    data = res.json()
    log_event("METABASE_DASHBOARD_PUBLIC", data)
    return data.get("uuid")


def create_dashboard_public_link_for_id(dashboard_id):
    session = get_metabase_session()
    if not session:
        raise Exception("Metabase session not available.")
    uuid = create_dashboard_public_link(session, dashboard_id)
    if not uuid:
        raise Exception("Failed to create public dashboard link.")
    return uuid


def create_dashboard_from_template(base_spec, title, template, fallback_spec, public=False):
    dashboard_id, session = create_metabase_dashboard(title)

    layout = [
        {"row": 0, "col": 0, "sizeX": 6, "sizeY": 4},
        {"row": 0, "col": 6, "sizeX": 6, "sizeY": 4},
        {"row": 0, "col": 12, "sizeX": 6, "sizeY": 4},
        {"row": 0, "col": 18, "sizeX": 6, "sizeY": 4},
        {"row": 4, "col": 0, "sizeX": 12, "sizeY": 6},
        {"row": 4, "col": 12, "sizeX": 12, "sizeY": 6},
        {"row": 10, "col": 0, "sizeX": 12, "sizeY": 6},
        {"row": 10, "col": 12, "sizeX": 12, "sizeY": 6},
        {"row": 16, "col": 0, "sizeX": 24, "sizeY": 6},
    ]

    for idx, card_def in enumerate(template):
        card_spec = validate_spec(card_def["spec"], fallback_spec)
        card_spec["visualization"] = card_def["spec"].get(
            "visualization", card_spec.get("visualization")
        )
        sql = generate_sql_from_spec(card_spec)
        display = card_spec.get("visualization", "table")
        viz_settings = build_visualization_settings(card_spec)
        card_id, _ = create_metabase_question(
            sql,
            display,
            create_public=False,
            visualization_settings=viz_settings,
            name=card_def.get("title") or "AI Query",
        )

        pos = layout[min(idx, len(layout) - 1)]
        add_card_to_dashboard(
            session,
            dashboard_id,
            card_id,
            pos["row"],
            pos["col"],
            pos["sizeX"],
            pos["sizeY"],
        )

    if public:
        uuid = create_dashboard_public_link(session, dashboard_id)
        if not uuid:
            raise Exception("Failed to create public dashboard link.")
        return f"{METABASE_URL}/public/dashboard/{uuid}", True, dashboard_id

    return f"{METABASE_URL}/dashboard/{dashboard_id}", False, dashboard_id
