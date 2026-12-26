import Foundation

/// Display rules shared by the model and the views (the text helpers of app.js).
public enum Display {
    /// The cost meter warns at this share of a cap.
    public static let costWarnRatio = 0.8

    public enum Level: String, Sendable { case ok, warn, over }

    /// What the cost meter shows for a usage message. A cap of 0 means no cap.
    public static func usage(_ usage: Usage) -> (text: String, level: Level) {
        func usd(_ value: Double) -> String { String(format: "$%.2f", value) }
        func period(_ name: String, _ used: Double, _ cap: Double) -> String {
            cap > 0 ? "\(name) \(usd(used)) of \(usd(cap))" : "\(name) \(usd(used)) (no cap)"
        }
        let ratio = max(usage.capHourUsd > 0 ? usage.usdHour / usage.capHourUsd : 0, usage.capDayUsd > 0 ? usage.usdToday / usage.capDayUsd : 0)
        let parts = [
            "\(usage.estimated ? "est. " : "")session \(usd(usage.usdSession))",
            period("hour", usage.usdHour, usage.capHourUsd),
            period("today", usage.usdToday, usage.capDayUsd),
        ]
        return (parts.joined(separator: " · "), ratio >= 1 ? .over : ratio >= costWarnRatio ? .warn : .ok)
    }

    /// A memory item's created time (UTC ISO 8601) as "YYYY-MM-DD HH:MM UTC", or as sent when it does
    /// not parse.
    public static func created(_ text: String) -> String {
        let parser = ISO8601DateFormatter()
        guard let date = parser.date(from: text) else { return text }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: "UTC")
        formatter.dateFormat = "yyyy-MM-dd HH:mm"
        return formatter.string(from: date) + " UTC"
    }

    /// The question before Resume at a cost cap, which grants one more allowance of the cap's size.
    public static func capQuestion(_ usage: Usage?) -> String {
        if let usage, usage.capDayUsd > 0, usage.usdToday >= usage.capDayUsd {
            let cap = String(format: "$%.2f", usage.capDayUsd)
            return "Jarvis stopped at your daily cost limit of \(cap). Resume and allow up to \(cap) more today?"
        }
        if let usage, usage.capHourUsd > 0, usage.usdHour >= usage.capHourUsd {
            let cap = String(format: "$%.2f", usage.capHourUsd)
            return "Jarvis stopped at your hourly cost limit of \(cap). Resume and allow up to \(cap) more this hour?"
        }
        return "Jarvis stopped at a cost limit. Resume and allow it to spend one more allowance of the same size?"
    }

    static let toolRunningText = [
        "look_at_screen": "Looking at the current app…",
        "take_screenshot": "Getting the screenshot…",
        "look_closely": "Looking closely...",
        "run_task": "Starting a job...",
        "task_status": "Checking the job...",
        "stop_task": "Stopping the job...",
        "remember": "Remembering...",
    ]

    /// The text of the state badge.
    public static func badge(_ label: String) -> String {
        switch label {
        case "halted": "stopped: press Resume"
        case "standby": "asleep: speak, click or press Space"
        case "capped": "capped: cost limit reached, press Resume"
        default: label
        }
    }
}
