import os
import json
import re
import time
import requests
from fastapi import FastAPI, Request, Form
from dotenv import load_dotenv
from google.cloud import bigquery
from openai import OpenAI

load_dotenv()

app = FastAPI()

processed_events = set()
user_sessions = {}  # store sql/spec per channel

# ENV
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
METABASE_URL = os.getenv("METABASE_URL")
METABASE_USER = os.getenv("METABASE_USER")
METABASE_PASS = os.getenv("METABASE_PASS")

# Clients
client_ai = OpenAI(api_key=OPENAI_API_KEY)
bq_client = bigquery.Client.from_service_account_json(os.getenv("GOOGLE_APPLICATION_CREDENTIALS"))

FALLBACK_SPEC = {
    "metric": "revenue",
    "dimension": "country",
    "time": None,
    "limit": 10,
    "visualization": "bar",
}

FALLBACK_SQL = """
SELECT
    u.country AS country,
    SUM(oi.sale_price) AS total_revenue
FROM `bigquery-public-data.thelook_ecommerce.users` u
JOIN `bigquery-public-data.thelook_ecommerce.orders` o
    ON u.id = o.user_id
JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi
    ON o.order_id = oi.order_id
GROUP BY u.country
ORDER BY total_revenue DESC
LIMIT 10
""".strip()

# ---------------------------
# UTIL FORMAT
# ---------------------------
def format_value(v):
    if isinstance(v, float):
        return f"{v:,.2f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)

def sanitize_slack_text(text):
    if not text:
        return ""
    return text.replace("**", "*")

def is_number_value(value):
    return isinstance(value, (int, float))

def format_table(result):
    if not result:
        return "No data found."

    keys = result[0].keys()
    headers = list(keys)

    rows = []
    for row in result:
        rows.append([format_value(row.get(k)) for k in headers])

    widths = []
    for i, h in enumerate(headers):
        max_cell = max(len(str(r[i])) for r in rows) if rows else 0
        widths.append(max(len(str(h)), max_cell))

    numeric_cols = []
    for i, h in enumerate(headers):
        numeric_cols.append(all(is_number_value(row.get(h)) for row in result))

    def pad_cell(value, width, right_align):
        text = str(value)
        return text.rjust(width) if right_align else text.ljust(width)

    header_line = " | ".join(
        pad_cell(headers[i], widths[i], False) for i in range(len(headers))
    )
    row_lines = []
    for row in rows:
        row_lines.append(
            " | ".join(
                pad_cell(row[i], widths[i], numeric_cols[i])
                for i in range(len(headers))
            )
        )

    table_text = header_line + "\n" + "\n".join(row_lines)
    return "```" + "\n" + table_text + "\n" + "```"

def format_insight(result):
    lines = []
    for row in result[:5]:
        country = row.get("country", "")
        revenue = row.get("total_revenue", 0)
        lines.append(f"• {country}: ${revenue:,.2f}")
    return "\n".join(lines)

def log_event(label, payload):
    try:
        print(f"{label}: {payload}")
    except Exception:
        print(f"{label}: <unprintable>")

def clean_input_text(text):
    if not text:
        return ""
    text = re.sub(r"<@[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.lower()

def parse_user_intent(text):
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
        elif any(k in t for k in ["orders", "order count"]):
            spec["metric"] = "orders"
        elif any(k in t for k in ["users", "customers"]):
            spec["metric"] = "users"
        elif "avg" in t and "order" in t:
            spec["metric"] = "avg_order_value"

        if "country" in t:
            spec["dimension"] = "country"
        elif "city" in t:
            spec["dimension"] = "city"
        elif "category" in t:
            spec["dimension"] = "category"
        elif "product" in t:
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

    except Exception as e:
        log_event("PARSE_ERROR", str(e))
        return dict(FALLBACK_SPEC)

    return spec

def validate_spec(spec):
    if not isinstance(spec, dict):
        return dict(FALLBACK_SPEC)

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

        if kind == "last_n" and unit in ["day", "month", "year"] and value:
            where_parts.append(
                f"o.created_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {int(value)} {unit.upper()})"
            )
            if unit == "day":
                time_bucket = "DATE(o.created_at)"
            elif unit == "month":
                time_bucket = "DATE_TRUNC(DATE(o.created_at), MONTH)"
            else:
                time_bucket = "DATE_TRUNC(DATE(o.created_at), YEAR)"
        elif kind == "today":
            where_parts.append("DATE(o.created_at) = CURRENT_DATE()")
            time_bucket = "DATE(o.created_at)"
        elif kind == "yesterday":
            where_parts.append("DATE(o.created_at) = DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY)")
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

# ---------------------------
# OPENAI SQL
# ---------------------------
def generate_sql(question):
    prompt = f"""
You are a senior data analyst specializing in Google BigQuery.

Your task is to convert a natural language question into a valid BigQuery SQL query.

STRICT RULES (MUST FOLLOW):
1. ONLY output SQL. No explanation, no markdown, no comments.
2. Use ONLY Google BigQuery SQL syntax.
3. DO NOT use PostgreSQL, MySQL, or SQL Server syntax.
4. ALWAYS use fully qualified table names:
   `bigquery-public-data.thelook_ecommerce.<table>`
5. ALWAYS use backticks (`) for table names.
6. NEVER use double quotes (") or single quotes (') for table names.
7. Use proper BigQuery functions:
   - DATE_TRUNC()
   - EXTRACT()
   - SAFE_DIVIDE()
   - CAST(... AS ...)
8. ALWAYS use explicit JOIN conditions.
9. ALWAYS use GROUP BY when aggregation is present.
10. LIMIT results to a maximum of 100 unless specified.

AVAILABLE TABLES:
- `bigquery-public-data.thelook_ecommerce.users`
- `bigquery-public-data.thelook_ecommerce.orders`
- `bigquery-public-data.thelook_ecommerce.order_items`
- `bigquery-public-data.thelook_ecommerce.products`

SCHEMA HINT:
- users: id, first_name, last_name, email, country, city
- orders: order_id, user_id, created_at
- order_items: order_id, product_id, sale_price
- products: id, category, name

IMPORTANT:
- Revenue = SUM(order_items.sale_price)
- Join logic:
    users.id = orders.user_id
    orders.order_id = order_items.order_id

EXAMPLES:

Question: total revenue by country
SQL:
SELECT
  u.country AS country,
  SUM(oi.sale_price) AS total_revenue
FROM `bigquery-public-data.thelook_ecommerce.users` u
JOIN `bigquery-public-data.thelook_ecommerce.orders` o
  ON u.id = o.user_id
JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi
  ON o.order_id = oi.order_id
GROUP BY u.country
ORDER BY total_revenue DESC
LIMIT 10

---

Now generate SQL for:

Question:
{question}
"""

    try:
        response = client_ai.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        log_event("OPENAI_SQL_ERROR", str(e))
        return ""

# ---------------------------
# BIGQUERY
# ---------------------------
def run_query(sql):
    try:
        query_job = bq_client.query(sql)
        results = query_job.result()
        return [dict(row) for row in results]
    except Exception as e:
        log_event("BQ_ERROR", str(e))
        return []

# ---------------------------
# SUMMARY
# ---------------------------
def generate_summary(result):
    try:
        response = client_ai.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{
                "role": "user",
                "content": f"Summarize this data:\n{result[:5]}"
            }],
            temperature=0.3
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        log_event("OPENAI_SUMMARY_ERROR", str(e))
        return ""

# ---------------------------
# METABASE
# ---------------------------
def get_metabase_session():
    try:
        res = requests.post(
            f"{METABASE_URL}/api/session",
            json={"username": METABASE_USER, "password": METABASE_PASS},
            timeout=10
        )
        data = res.json()
        return data.get("id")
    except Exception as e:
        log_event("METABASE_SESSION_ERROR", str(e))
        return None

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

def create_metabase_question(sql, display):
    if not sql:
        raise Exception("Cannot create Metabase question: SQL is empty.")

    session = get_metabase_session()
    db_id = get_database_id(session)
    if not session or not db_id:
        raise Exception("Metabase session or database not available.")

    # 1. Create question
    res = request_with_retry(
        "POST",
        f"{METABASE_URL}/api/card",
        headers={
            "X-Metabase-Session": session,
            "Content-Type": "application/json",
        },
        json_body={
            "name": "AI Query",
            "dataset_query": {
                "type": "native",
                "native": {"query": sql},
                "database": db_id,
            },
            "display": display,
            "visualization_settings": {},
        },
        timeout=10,
        retries=2,
    )

    data = res.json()
    log_event("METABASE_CARD_RESPONSE", data)

    if "id" not in data:
        raise Exception(f"Metabase error: {data}")

    card_id = data["id"]

    # 2. Enable public sharing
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

# ---------------------------
# SLACK MESSAGE
# ---------------------------
def send_slack_message(channel, text):
    try:
        res = requests.post(
            "https://slack.com/api/chat.postMessage",
            headers={
                "Authorization": f"Bearer {SLACK_BOT_TOKEN}",
                "Content-Type": "application/json",
            },
            json={"channel": channel, "text": text},
            timeout=10,
        )
        log_event("SLACK_MESSAGE", res.json())
        return True
    except Exception as e:
        log_event("SLACK_ERROR", str(e))
        return False

# ---------------------------
# BUTTON: ASK GENERATE LINK
# ---------------------------
def ask_generate_link(channel):
    try:
        res = requests.post(
            "https://slack.com/api/chat.postMessage",
            headers={
                "Authorization": f"Bearer {SLACK_BOT_TOKEN}",
                "Content-Type": "application/json",
            },
            json={
                "channel": channel,
                "blocks": [
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": "Generate Metabase link?"},
                    },
                    {
                        "type": "actions",
                        "elements": [
                            {"type": "button", "text": {"type": "plain_text", "text": "Yes"}, "action_id": "yes"},
                            {"type": "button", "text": {"type": "plain_text", "text": "No"}, "action_id": "no"},
                        ],
                    },
                ],
            },
            timeout=10,
        )
        log_event("SLACK_ASK_LINK", res.json())
    except Exception as e:
        log_event("SLACK_ASK_LINK_ERROR", str(e))

# ---------------------------
# BUTTON: LINK TYPE
# ---------------------------
def ask_link_type(channel):
    try:
        res = requests.post(
            "https://slack.com/api/chat.postMessage",
            headers={
                "Authorization": f"Bearer {SLACK_BOT_TOKEN}",
                "Content-Type": "application/json",
            },
            json={
                "channel": channel,
                "blocks": [
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": "Choose link type"},
                    },
                    {
                        "type": "actions",
                        "elements": [
                            {"type": "button", "text": {"type": "plain_text", "text": "Editor"}, "action_id": "editor"},
                            {"type": "button", "text": {"type": "plain_text", "text": "Public"}, "action_id": "public"},
                        ],
                    },
                ],
            },
            timeout=10,
        )
        log_event("SLACK_ASK_LINK_TYPE", res.json())
    except Exception as e:
        log_event("SLACK_ASK_LINK_TYPE_ERROR", str(e))

# ---------------------------
# INTERACTION HANDLER
# ---------------------------
@app.post("/slack/interactions")
async def interactions(payload: str = Form(...)):
    channel = None
    try:
        data = json.loads(payload)

        action = data["actions"][0]["action_id"]
        channel = data["channel"]["id"]

        session = user_sessions.get(channel, {})

        if action == "yes":
            ask_link_type(channel)

        elif action == "no":
            send_slack_message(channel, "👍 OK, skipping link")

        elif action == "editor":
            sql = session.get("sql")
            spec = session.get("spec", dict(FALLBACK_SPEC))
            if not sql:
                send_slack_message(channel, "⚠️ No SQL found for this session.")
                return {"ok": True}
            card_id, _ = create_metabase_question(sql, spec.get("visualization", "table"))
            link = f"{METABASE_URL}/question/{card_id}"
            send_slack_message(channel, f"🔗 Editor link:\n{link}")

        elif action == "public":
            sql = session.get("sql")
            spec = session.get("spec", dict(FALLBACK_SPEC))
            if not sql:
                send_slack_message(channel, "⚠️ No SQL found for this session.")
                return {"ok": True}
            card_id, uuid = create_metabase_question(sql, spec.get("visualization", "table"))
            link = f"{METABASE_URL}/public/question/{uuid}"
            send_slack_message(channel, f"🌍 Public link:\n{link}")

    except Exception as e:
        log_event("INTERACTIONS_ERROR", str(e))
        if channel:
            send_slack_message(channel, "❌ Error handling interaction.")

    return {"ok": True}

# ---------------------------
# MAIN EVENT
# ---------------------------
@app.post("/slack/events")
async def slack_events(request: Request):
    data = await request.json()

    # Slack verification
    if "challenge" in data:
        return {"challenge": data["challenge"]}

    # Prevent retry duplicate
    if request.headers.get("X-Slack-Retry-Num"):
        return {"ok": True}

    event_id = data.get("event_id")
    if event_id in processed_events:
        return {"ok": True}
    processed_events.add(event_id)

    event = data.get("event", {})
    log_event("EVENT_RECEIVED", event)

    # HANDLE EVENT TYPE
    event_type = event.get("type")
    if event_type not in ["message", "app_mention"]:
        return {"ok": True}

    # SKIP BOT MESSAGE
    if event.get("bot_id"):
        return {"ok": True}

    text = event.get("text")
    channel = event.get("channel")

    if not text or not channel:
        return {"ok": True}

    cleaned_text = clean_input_text(text)
    log_event("TEXT_CLEANED", cleaned_text)
    log_event("CHANNEL", channel)

    try:
        send_slack_message(channel, "⏳ Processing...")

        spec = parse_user_intent(cleaned_text)
        spec = validate_spec(spec)
        log_event("PARSED_SPEC", spec)

        try:
            sql = generate_sql_from_spec(spec)
        except Exception as e:
            log_event("SQL_FROM_SPEC_ERROR", str(e))
            sql = ""

        if not sql:
            sql = FALLBACK_SQL

        log_event("SQL", sql)

        result = run_query(sql)
        log_event("RESULT_SAMPLE", result[:2])

        if not result:
            send_slack_message(channel, "⚠️ Query returned no data.")
        else:
            table = format_table(result)
            insight = sanitize_slack_text(generate_summary(result))
            bullets = format_insight(result)

            send_slack_message(channel, f"""
*Data*

{table}

*Insight:*
{insight}

*Top:*
{bullets}
""")

        user_sessions[channel] = {"sql": sql, "spec": spec}
        ask_generate_link(channel)

    except Exception as e:
        log_event("ERROR", str(e))
        send_slack_message(channel, "❌ Error processing request.")

    return {"ok": True}







def generate_sql(question):
    prompt = f"""
You are a senior data analyst specializing in Google BigQuery.

Your task is to convert a natural language question into a valid BigQuery SQL query.

STRICT RULES (MUST FOLLOW):
1. ONLY output SQL. No explanation, no markdown, no comments.
2. Use ONLY Google BigQuery SQL syntax.
3. DO NOT use PostgreSQL, MySQL, or SQL Server syntax.
4. ALWAYS use fully qualified table names:
   `bigquery-public-data.thelook_ecommerce.<table>`
5. ALWAYS use backticks (`) for table names.
6. NEVER use double quotes (") or single quotes (') for table names.
7. Use proper BigQuery functions:
   - DATE_TRUNC()
   - EXTRACT()
   - SAFE_DIVIDE()
   - CAST(... AS ...)
8. ALWAYS use explicit JOIN conditions.
9. ALWAYS use GROUP BY when aggregation is present.
10. LIMIT results to a maximum of 100 unless specified.

AVAILABLE TABLES:
- `bigquery-public-data.thelook_ecommerce.users`
- `bigquery-public-data.thelook_ecommerce.orders`
- `bigquery-public-data.thelook_ecommerce.order_items`
- `bigquery-public-data.thelook_ecommerce.products`

SCHEMA HINT:
- users: id, first_name, last_name, email, country, city
- orders: order_id, user_id, created_at
- order_items: order_id, product_id, sale_price
- products: id, category, name

IMPORTANT:
- Revenue = SUM(order_items.sale_price)
- Join logic:
    users.id = orders.user_id
    orders.order_id = order_items.order_id

EXAMPLES:

Question: total revenue by country
SQL:
SELECT
  u.country AS country,
  SUM(oi.sale_price) AS total_revenue
FROM `bigquery-public-data.thelook_ecommerce.users` u
JOIN `bigquery-public-data.thelook_ecommerce.orders` o
  ON u.id = o.user_id
JOIN `bigquery-public-data.thelook_ecommerce.order_items` oi
  ON o.order_id = oi.order_id
GROUP BY u.country
ORDER BY total_revenue DESC
LIMIT 10

---

Now generate SQL for:

Question:
{question}
"""

    response = client_ai.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": prompt}],
        temperature=0
    )

    return response.choices[0].message.content.strip()