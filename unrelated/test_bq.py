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