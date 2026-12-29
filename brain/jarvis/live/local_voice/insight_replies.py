"""Short English confirmations for deterministic, successful voice follow-ups."""

import re


def insight_reply(tool: str, args: dict, data: dict, request: str) -> str | None:
    """Fall through to synthesis for ambiguous, incomplete or free-form results."""
    if data.get("error"):
        return None
    if tool == "research_topics" and args.get("sources") == "note_read" and data.get("unavailable") == 0:
        topics = [s.strip() for s in args.get("topics", "").split(",")]
        rows = data.get("untrusted_rows")
        if isinstance(rows, list) and len(rows) == len(topics) and 2 <= len(rows) <= 4:
            parts = []
            for topic, row in zip(topics, rows):
                if (
                    not re.fullmatch(r"[\w-]{1,32}", topic)
                    or not isinstance(row, list)
                    or len(row) != 2
                    or row[0] != topic + " · note_read"
                    or not isinstance(row[1], str)
                    or (row[1] != "Note not found." and not re.fullmatch(r"[\w-]{1,32}", row[1]))
                ):
                    return None
                parts.append(f"{topic}, {row[1].rstrip('.')}")
            return "From local notes, " + ". ".join(parts) + "."
    if tool == "knowledge_graph" and args.get("operation") == "find":
        if data.get("connections") == []:
            return "No saved connection."
        rows = data.get("untrusted_rows")
        # Preserve the direction of each stored assertion, including reversed path traversal.
        if isinstance(rows, list) and 1 <= len(rows) <= 6 and len(rows) == data.get("total"):
            statements = []
            for row in rows:
                if (
                    not isinstance(row, list)
                    or len(row) != 2
                    or not all(isinstance(v, str) for v in row)
                    or not re.fullmatch(r"[\w -]{1,40}", row[0])
                    or not re.fullmatch(r"[\w -]{1,30} → [\w -]{1,40}", row[1])
                ):
                    return None
                statements.append(row[0] + " " + row[1].replace(" → ", " "))
            response = ". ".join(statements) + "."
            if len(response) <= 180:
                return response
    if tool == "show_panel":
        if args.get("operation") == "repeat" and data.get("displayed"):
            return "Here it is."
        if args.get("operation") == "inspect" and re.match(r"read\b", request, re.IGNORECASE):
            row = data.get("untrusted_row")
            if (
                isinstance(row, list)
                and len(row) == 2
                and isinstance(row[0], str)
                and re.fullmatch(r"[\w -]{1,42}", row[0])
                and isinstance(row[1], str)
                and re.fullmatch(r"-?\d{1,10}(?:\.\d{1,4})?", row[1])
            ):
                return f"{row[0]}, {row[1]}."
    if tool == "screen_changes":
        if args.get("operation") == "stop" and data.get("status") == "off":
            return "Stopped watching."
        if args.get("operation") == "status":
            return {
                "watching": "Still watching.",
                "off": "No watch is active.",
                "ended": "The watch ended.",
                "window unavailable": "The window is unavailable.",
            }.get(data.get("status"))
        if args.get("operation") == "changes":
            if data.get("status") == "watching" and data.get("unread") == 0:
                return "No new changes."
            rows = data.get("untrusted_rows")
            if (
                isinstance(rows, list)
                and len(rows) == 1
                and isinstance(rows[0], list)
                and len(rows[0]) == 2
                and isinstance(rows[0][1], str)
            ):
                change = re.fullmatch(r"\+ ([\w -]{1,40}) · − ([\w -]{1,40})", rows[0][1])
                if change and data.get("status") == "watching":
                    return f"Removed {change[2]}. Added {change[1]}."
    if tool == "revise_reminder" and data.get("verified") is True:
        if args == {"day": "tomorrow"}:
            return "Moved to tomorrow."
        if args.keys() == {"delay_seconds"} and args["delay_seconds"] == data.get("delay_seconds"):
            return "Reminder updated."
        if args.keys() == {"message"} and args["message"] == data.get("message"):
            return "Reminder updated."
    return None
