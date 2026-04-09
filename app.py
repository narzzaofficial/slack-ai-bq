import os
import json
from fastapi import FastAPI, Request, Form
from dotenv import load_dotenv
from google.cloud import bigquery
from openai import OpenAI

from formatting import format_table, format_insight, sanitize_slack_text
from nlp import (
    clean_input_text,
    parse_user_intent,
    parse_user_intent_llm,
    validate_spec,
    generate_sql_from_spec,
    is_dashboard_request,
)
from templates import resolve_dashboard_template
from metabase import (
    create_metabase_question,
    create_dashboard_from_template,
    build_visualization_settings,
    create_dashboard_public_link_for_id,
)

load_dotenv()

app = FastAPI()

processed_events = set()
user_sessions = {}  # store sql/spec per channel

# ENV
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
METABASE_URL = os.getenv("METABASE_URL")

DASHBOARD_KEYWORDS = [
    "dashboard",
    "sales dashboard",
    "performance dashboard",
    "buat dashboard",
    "create dashboard",
]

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
# LOGGING   
# ---------------------------

def log_event(label, payload):
    try:
        print(f"{label}: {payload}")
    except Exception:
        print(f"{label}: <unprintable>")


def build_card_title(spec):
    if not isinstance(spec, dict):
        return "AI Query"

    metric_labels = {
        "revenue": "Revenue",
        "orders": "Orders",
        "users": "Users",
        "avg_order_value": "Avg Order Value",
    }
    dimension_labels = {
        "country": "Country",
        "city": "City",
        "category": "Category",
        "product": "Product",
    }

    metric = metric_labels.get(spec.get("metric"), "Metric")
    dimension = dimension_labels.get(spec.get("dimension"))

    time_part = ""
    time_spec = spec.get("time") or {}
    if time_spec.get("kind") == "last_n":
        value = time_spec.get("value")
        unit = time_spec.get("unit")
        if value and unit:
            suffix = "s" if int(value) != 1 and not str(unit).endswith("s") else ""
            time_part = f" ({value} {unit}{suffix})"
    elif time_spec.get("kind") == "today":
        time_part = " (Today)"
    elif time_spec.get("kind") == "yesterday":
        time_part = " (Yesterday)"

    if dimension:
        return f"{metric} by {dimension}{time_part}"

    return f"{metric}{time_part}"


def parse_user_intent_hybrid(text, fallback_spec):
    llm_spec = parse_user_intent_llm(text, client_ai, fallback_spec)
    spec = llm_spec if llm_spec else parse_user_intent(text, fallback_spec)
    if not spec or spec == fallback_spec:
        spec = parse_user_intent(text, fallback_spec)
    return validate_spec(spec, fallback_spec)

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
            temperature=0,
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
# SLACK MESSAGE
# ---------------------------

def send_slack_message(channel, text):
    import requests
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
    import requests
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
    import requests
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
            dashboard_id = session.get("dashboard_id")
            if dashboard_id:
                link = f"{METABASE_URL}/dashboard/{dashboard_id}"
                send_slack_message(channel, f"🔗 Dashboard (Editor):\n{link}")
                return {"ok": True}

            sql = session.get("sql")
            spec = session.get("spec", dict(FALLBACK_SPEC))
            if not sql:
                send_slack_message(channel, "⚠️ No SQL found for this session.")
                return {"ok": True}
            viz_settings = build_visualization_settings(spec)
            card_id, _ = create_metabase_question(
                sql,
                spec.get("visualization", "table"),
                create_public=False,
                visualization_settings=viz_settings,
                name=build_card_title(spec),
            )
            link = f"{METABASE_URL}/question/{card_id}"
            send_slack_message(channel, f"🔗 Editor link:\n{link}")

        elif action == "public":
            dashboard_id = session.get("dashboard_id")
            if dashboard_id:
                uuid = create_dashboard_public_link_for_id(dashboard_id)
                link = f"{METABASE_URL}/public/dashboard/{uuid}"
                send_slack_message(channel, f"🌍 Dashboard (Public):\n{link}")
                return {"ok": True}

            sql = session.get("sql")
            spec = session.get("spec", dict(FALLBACK_SPEC))
            if not sql:
                send_slack_message(channel, "⚠️ No SQL found for this session.")
                return {"ok": True}
            viz_settings = build_visualization_settings(spec)
            card_id, uuid = create_metabase_question(
                sql,
                spec.get("visualization", "table"),
                create_public=True,
                visualization_settings=viz_settings,
                name=build_card_title(spec),
            )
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

        if is_dashboard_request(cleaned_text, DASHBOARD_KEYWORDS):
            base_spec = parse_user_intent_hybrid(cleaned_text, FALLBACK_SPEC)
            title, template = resolve_dashboard_template(cleaned_text, base_spec)
            log_event("DASHBOARD_TEMPLATE", title)
            send_slack_message(channel, f"⏳ Generating dashboard ({len(template)} cards)...")
            _, _, dashboard_id = create_dashboard_from_template(
                base_spec,
                title,
                template,
                FALLBACK_SPEC,
                public=False,
            )
            user_sessions[channel] = {
                "dashboard_id": dashboard_id,
                "dashboard_title": title,
            }
            send_slack_message(channel, "✅ Dashboard ready. Choose link type:")
            ask_link_type(channel)
            return {"ok": True}

        spec = parse_user_intent_hybrid(cleaned_text, FALLBACK_SPEC)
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

@app.post("/slack/commands")
async def slack_commands(request: Request):
    form = await request.form()
    command = (form.get("command") or "").strip().lower()
    text = (form.get("text") or "").strip()
    channel = form.get("channel_id")

    if command != "/dashboard":
        return {"text": "Unsupported command."}

    cleaned_text = clean_input_text(text)
    send_slack_message(channel, "⏳ Processing...")

    try:
        base_spec = validate_spec(parse_user_intent(cleaned_text, FALLBACK_SPEC), FALLBACK_SPEC)
        title, template = resolve_dashboard_template(cleaned_text, base_spec)
        send_slack_message(channel, f"⏳ Generating dashboard ({len(template)} cards)...")
        link, is_public = create_dashboard_from_template(
            base_spec,
            title,
            template,
            FALLBACK_SPEC,
            public="public" in cleaned_text,
        )
        label = "Public" if is_public else "Editor"
        send_slack_message(channel, f"✅ Dashboard ready ({label})\n{link}")
        return {"text": "✅ Dashboard created."}
    except Exception as e:
        log_event("DASHBOARD_ERROR", str(e))
        if channel:
            send_slack_message(channel, "❌ Failed to create dashboard.")
        return {"text": "❌ Failed to create dashboard."}
