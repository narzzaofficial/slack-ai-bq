import re
import json


def clean_input_text(text):
    if not text:
        return ""
    text = re.sub(r"<@[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.lower()


def is_dashboard_request(text, keywords):
    if not text:
        return False
    return any(k in text for k in keywords)


def make_time_spec_last(value, unit):
    return {"kind": "last_n", "unit": unit, "value": value}


def parse_user_intent(text, fallback_spec):
    spec = {
        "metric": "revenue",
        "dimension": None,
        "time": None,
        "limit": 10,
        "visualization": None,
    }

    try:
        t = text or ""

        if any(k in t for k in ["revenue", "sales", "gmv"]):
            spec["metric"] = "revenue"
        elif "order count" in t or re.search(r"\borders?\b", t):
            spec["metric"] = "orders"
        elif re.search(r"\b(users?|customers?)\b", t):
            spec["metric"] = "users"
        elif "avg" in t and "order" in t:
            spec["metric"] = "avg_order_value"

        if re.search(r"\bcountr(y|ies)\b", t):
            spec["dimension"] = "country"
        elif re.search(r"\bcit(y|ies)\b", t):
            spec["dimension"] = "city"
        elif re.search(r"\bcategor(y|ies)\b", t):
            spec["dimension"] = "category"
        elif re.search(r"\bproducts?\b", t):
            spec["dimension"] = "product"

        limit_match = re.search(r"(?:top|limit)\s+(\d+)", t)
        if limit_match:
            spec["limit"] = int(limit_match.group(1))

        last_match = re.search(r"last\s+(\d+)\s+(day|days|month|months|year|years)", t)
        if last_match:
            value = int(last_match.group(1))
            unit = last_match.group(2)
            unit = unit[:-1] if unit.endswith("s") else unit
            spec["time"] = {"kind": "last_n", "unit": unit, "value": value}
        elif "last month" in t:
            spec["time"] = {"kind": "last_n", "unit": "month", "value": 1}
        elif "last year" in t:
            spec["time"] = {"kind": "last_n", "unit": "year", "value": 1}
        elif "yesterday" in t:
            spec["time"] = {"kind": "yesterday"}
        elif "today" in t:
            spec["time"] = {"kind": "today"}
        elif "trend" in t or "over time" in t:
            spec["time"] = {"kind": "last_n", "unit": "month", "value": 12}

    except Exception:
        return dict(fallback_spec)

    return spec


def parse_user_intent_llm(text, client, fallback_spec):
    if not text or client is None:
        return dict(fallback_spec)

    prompt = (
        "Extract intent as JSON with keys: metric, dimension, time, limit, visualization, time_filter_only.\n"
        "Allowed metrics: revenue, orders, users, avg_order_value.\n"
        "Allowed dimensions: country, city, category, product, or null.\n"
        "Time object format: {\"kind\": \"last_n\"|\"today\"|\"yesterday\", "
        "\"unit\": \"day\"|\"month\"|\"year\", \"value\": number}.\n"
        "If no time, use null.\n"
        "Visualization: line, bar, table, scalar, or null.\n"
        "time_filter_only: true when time is only a filter (no time bucket).\n"
        "Return JSON only.\n\n"
        f"Text: {text}"
    )

    def normalize_spec(data):
        if not isinstance(data, dict):
            return None
        spec = dict(data)
        metric = spec.get("metric")
        if isinstance(metric, str):
            spec["metric"] = metric.strip().lower()

        dimension = spec.get("dimension")
        if isinstance(dimension, str):
            spec["dimension"] = dimension.strip().lower()

        visualization = spec.get("visualization")
        if isinstance(visualization, str):
            spec["visualization"] = visualization.strip().lower()

        time_spec = spec.get("time")
        if isinstance(time_spec, dict):
            kind = time_spec.get("kind")
            unit = time_spec.get("unit")
            value = time_spec.get("value")
            if isinstance(kind, str):
                time_spec["kind"] = kind.strip().lower()
            if isinstance(unit, str):
                time_spec["unit"] = unit.strip().lower()
            if isinstance(value, str) and value.isdigit():
                time_spec["value"] = int(value)
            spec["time"] = time_spec

        return spec

    def extract_json(raw_text):
        if not raw_text:
            return None
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```[a-zA-Z0-9]*\n", "", cleaned)
            cleaned = re.sub(r"\n```$", "", cleaned)
        try:
            return json.loads(cleaned)
        except Exception:
            match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
            if not match:
                return None
            try:
                return json.loads(match.group(0))
            except Exception:
                return None

    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
        )
        raw = response.choices[0].message.content.strip()
        data = extract_json(raw)
        spec = normalize_spec(data)
        if not spec:
            return dict(fallback_spec)
        return spec
    except Exception:
        return dict(fallback_spec)


def validate_spec(spec, fallback_spec):
    if not isinstance(spec, dict):
        return dict(fallback_spec)

    metric = spec.get("metric")
    if metric not in ["revenue", "orders", "users", "avg_order_value"]:
        spec["metric"] = "revenue"

    dimension = spec.get("dimension")
    if dimension not in [None, "country", "city", "category", "product"]:
        spec["dimension"] = None

    try:
        limit = int(spec.get("limit", 10))
    except Exception:
        limit = 10
    spec["limit"] = max(1, min(limit, 100))

    time_spec = spec.get("time")
    if time_spec is not None and not isinstance(time_spec, dict):
        spec["time"] = None

    allowed_visualizations = {"line", "bar", "table", "scalar", "area"}
    if spec.get("visualization") not in allowed_visualizations:
        spec["visualization"] = detect_visualization(spec)
    return spec


def detect_visualization(spec):
    if spec.get("time"):
        return "line"
    if spec.get("dimension"):
        return "bar"
    return "table"


def generate_sql_from_spec(spec):
    metric = spec.get("metric")
    dimension = spec.get("dimension")
    time_spec = spec.get("time")
    limit = spec.get("limit", 10)

    metric_map = {
        "revenue": ("SUM(oi.sale_price)", "total_revenue"),
        "orders": ("COUNT(DISTINCT o.order_id)", "total_orders"),
        "users": ("COUNT(DISTINCT u.id)", "total_users"),
        "avg_order_value": (
            "SAFE_DIVIDE(SUM(oi.sale_price), COUNT(DISTINCT o.order_id))",
            "avg_order_value",
        ),
    }

    dimension_map = {
        "country": ("u.country", "country"),
        "city": ("u.city", "city"),
        "category": ("p.category", "category"),
        "product": ("p.name", "product"),
    }

    metric_expr, metric_alias = metric_map.get("revenue")
    if metric in metric_map:
        metric_expr, metric_alias = metric_map[metric]

    select_parts = []
    group_parts = []
    order_parts = []
    where_parts = []

    if dimension in dimension_map:
        dim_expr, dim_alias = dimension_map[dimension]
        select_parts.append(f"{dim_expr} AS {dim_alias}")
        group_parts.append(dim_expr)

    time_bucket = None
    if time_spec:
        kind = time_spec.get("kind")
        unit = time_spec.get("unit")
        value = time_spec.get("value")
        time_filter_only = bool(spec.get("time_filter_only"))

        if kind == "last_n" and unit in ["day", "month", "year"] and value:
            if unit == "day":
                where_parts.append(
                    f"o.created_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {int(value)} DAY)"
                )
            else:
                where_parts.append(
                    f"DATE(o.created_at) >= DATE_SUB(CURRENT_DATE(), INTERVAL {int(value)} {unit.upper()})"
                )
            if not time_filter_only:
                if unit == "day":
                    time_bucket = "DATE(o.created_at)"
                elif unit == "month":
                    time_bucket = "DATE_TRUNC(DATE(o.created_at), MONTH)"
                else:
                    time_bucket = "DATE_TRUNC(DATE(o.created_at), YEAR)"
        elif kind == "today":
            where_parts.append("DATE(o.created_at) = CURRENT_DATE()")
            if not spec.get("time_filter_only"):
                time_bucket = "DATE(o.created_at)"
        elif kind == "yesterday":
            where_parts.append("DATE(o.created_at) = DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY)")
            if not spec.get("time_filter_only"):
                time_bucket = "DATE(o.created_at)"

    if time_bucket:
        select_parts.append(f"{time_bucket} AS period")
        group_parts.append(time_bucket)

    select_parts.append(f"{metric_expr} AS {metric_alias}")

    sql = "SELECT\n  " + ",\n  ".join(select_parts) + "\n"
    sql += "FROM `bigquery-public-data.thelook_ecommerce.users` u\n"
    sql += "JOIN `bigquery-public-data.thelook_ecommerce.orders` o\n"
    sql += "  ON u.id = o.user_id\n"
    sql += "JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi\n"
    sql += "  ON o.order_id = oi.order_id\n"
    sql += "JOIN `bigquery-public-data.thelook_ecommerce.products` p\n"
    sql += "  ON p.id = oi.product_id\n"

    if where_parts:
        sql += "WHERE " + " AND ".join(where_parts) + "\n"

    if group_parts:
        sql += "GROUP BY " + ", ".join(group_parts) + "\n"

    if time_bucket and not dimension:
        order_parts.append("period ASC")
    elif time_bucket and dimension:
        order_parts.append("period ASC")
        order_parts.append(f"{metric_alias} DESC")
    else:
        order_parts.append(f"{metric_alias} DESC")

    sql += "ORDER BY " + ", ".join(order_parts) + "\n"
    sql += f"LIMIT {int(limit)}"

    return sql
