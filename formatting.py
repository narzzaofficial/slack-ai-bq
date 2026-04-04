def format_value(value):
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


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
    for i, header in enumerate(headers):
        max_cell = max(len(str(r[i])) for r in rows) if rows else 0
        widths.append(max(len(str(header)), max_cell))

    numeric_cols = []
    for header in headers:
        numeric_cols.append(all(is_number_value(row.get(header)) for row in result))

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
