from nlp import detect_visualization, make_time_spec_last


def build_sales_performance_template(base_spec):
    time_30_days = make_time_spec_last(30, "day")
    time_12_months = make_time_spec_last(12, "month")

    return [
        {
            "title": "Total Revenue (30d)",
            "spec": {
                "metric": "revenue",
                "dimension": None,
                "time": time_30_days,
                "time_filter_only": True,
                "limit": 1,
                "visualization": "scalar",
            },
        },
        {
            "title": "Total Orders (30d)",
            "spec": {
                "metric": "orders",
                "dimension": None,
                "time": time_30_days,
                "time_filter_only": True,
                "limit": 1,
                "visualization": "scalar",
            },
        },
        {
            "title": "Avg Order Value (30d)",
            "spec": {
                "metric": "avg_order_value",
                "dimension": None,
                "time": time_30_days,
                "time_filter_only": True,
                "limit": 1,
                "visualization": "scalar",
            },
        },
        {
            "title": "Active Customers (30d)",
            "spec": {
                "metric": "users",
                "dimension": None,
                "time": time_30_days,
                "time_filter_only": True,
                "limit": 1,
                "visualization": "scalar",
            },
        },
        {
            "title": "Revenue Trend (12m)",
            "spec": {
                "metric": "revenue",
                "dimension": None,
                "time": time_12_months,
                "limit": 100,
                "visualization": "line",
            },
        },
        {
            "title": "Orders Trend (12m)",
            "spec": {
                "metric": "orders",
                "dimension": None,
                "time": time_12_months,
                "limit": 100,
                "visualization": "line",
            },
        },
        {
            "title": "Revenue by Country (Top 10)",
            "spec": {
                "metric": "revenue",
                "dimension": "country",
                "time": time_30_days,
                "time_filter_only": True,
                "limit": 10,
                "visualization": "bar",
            },
        },
        {
            "title": "Revenue by Category (Top 10)",
            "spec": {
                "metric": "revenue",
                "dimension": "category",
                "time": time_30_days,
                "time_filter_only": True,
                "limit": 10,
                "visualization": "bar",
            },
        },
        {
            "title": "Top Products by Revenue",
            "spec": {
                "metric": "revenue",
                "dimension": "product",
                "time": time_30_days,
                "time_filter_only": True,
                "limit": 10,
                "visualization": "bar",
            },
        },
    ]


def build_generic_template(base_spec):
    base_time = base_spec.get("time") or make_time_spec_last(12, "month")
    return [
        {
            "title": "Main Metric",
            "spec": {
                "metric": base_spec.get("metric", "revenue"),
                "dimension": base_spec.get("dimension"),
                "time": base_time,
                "limit": base_spec.get("limit", 10),
                "visualization": detect_visualization(base_spec),
            },
        },
        {
            "title": "Trend",
            "spec": {
                "metric": base_spec.get("metric", "revenue"),
                "dimension": None,
                "time": make_time_spec_last(12, "month"),
                "limit": 100,
                "visualization": "line",
            },
        },
        {
            "title": "Top Products",
            "spec": {
                "metric": base_spec.get("metric", "revenue"),
                "dimension": "product",
                "time": make_time_spec_last(30, "day"),
                "time_filter_only": True,
                "limit": 10,
                "visualization": "bar",
            },
        },
    ]


def resolve_dashboard_template(text, base_spec):
    if "sales" in text or "performance" in text:
        return "Sales Performance", build_sales_performance_template(base_spec)
    return "Auto Dashboard", build_generic_template(base_spec)
