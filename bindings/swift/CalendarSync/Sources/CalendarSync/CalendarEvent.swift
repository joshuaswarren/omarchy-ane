import Foundation

public enum CalendarSyncError: Error, Equatable {
    case fullAccessRequired
    case calendarUnavailable
    case readOnlyCalendar
    case eventNotFound
    case recurringEvent
    case invalidDates
    case invalidWindow
    case missingIdentifier
}

/// Editable fields of a single event. An all-day event's end is exclusive.
public struct EventDetails: Equatable, Sendable {
    public var title: String
    public var start: Date
    public var end: Date
    public var isAllDay: Bool
    public var location: String?
    public var notes: String?

    public init(title: String, start: Date, end: Date, isAllDay: Bool = false,
                location: String? = nil, notes: String? = nil) {
        self.title = title
        self.start = start
        self.end = end
        self.isAllDay = isAllDay
        self.location = location
        self.notes = notes
    }

    func validate() throws {
        guard end > start else { throw CalendarSyncError.invalidDates }
    }
}

public struct CalendarEvent: Identifiable, Equatable, Sendable {
    public let id: String
    public let details: EventDetails
}

/// A bounded view of standalone events in one calendar. A removal means the
/// event left this view (possibly by moving), not necessarily that it was deleted.
public struct CalendarSnapshot: Equatable, Sendable {
    public let calendarID: String
    public let window: DateInterval
    public let events: [CalendarEvent]

    public struct Changes: Equatable, Sendable {
        public let inserted: [CalendarEvent]
        public let updated: [CalendarEvent]
        public let removedIDs: Set<String>
    }

    /// Returns nil when comparing different scopes, never a spurious mass deletion.
    public func changes(since previous: CalendarSnapshot) -> Changes? {
        guard calendarID == previous.calendarID, window == previous.window else { return nil }
        var old = Dictionary(previous.events.map { ($0.id, $0) }, uniquingKeysWith: { _, last in last })
        var inserted: [CalendarEvent] = []
        var updated: [CalendarEvent] = []
        for event in events {
            if let prior = old.removeValue(forKey: event.id) {
                if prior != event { updated.append(event) }
            } else {
                inserted.append(event)
            }
        }
        return Changes(inserted: inserted, updated: updated, removedIDs: Set(old.keys))
    }
}
