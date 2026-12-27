import EventKit
import Foundation

/// Host requirements: NSCalendarsFullAccessUsageDescription in Info.plist and,
/// for sandboxed macOS apps, the com.apple.security.personal-information.calendars entitlement.
/// Only value snapshots leave the adapter; never retain EKEvents across store changes.
@MainActor
public final class EventKitCalendarAdapter {
    private let store: EKEventStore
    public let calendarID: String

    private init(store: EKEventStore, calendarID: String) {
        self.store = store
        self.calendarID = calendarID
    }

    /// Call from a user action. Resolve the default once so a subsequent default
    /// calendar change cannot redirect writes or broaden the read scope.
    public static func open(calendarID: String? = nil) async throws -> EventKitCalendarAdapter {
        let store = EKEventStore()
        if EKEventStore.authorizationStatus(for: .event) != .fullAccess {
            guard try await store.requestFullAccessToEvents() else {
                throw CalendarSyncError.fullAccessRequired
            }
        }
        guard let id = calendarID ?? store.defaultCalendarForNewEvents?.calendarIdentifier else {
            throw CalendarSyncError.calendarUnavailable
        }
        let adapter = EventKitCalendarAdapter(store: store, calendarID: id)
        _ = try adapter.calendar()
        return adapter
    }

    public func create(_ details: EventDetails) throws -> CalendarEvent {
        let event = EKEvent(eventStore: store)
        event.calendar = try calendar(forWrite: true)
        return try save(details, to: event)
    }

    public func read(id: String) throws -> CalendarEvent? {
        try lookup(id: id).map(Self.value)
    }

    /// Mutate only the adapter's fields, leaving alarms, URLs and other metadata intact.
    public func update(id: String, details: EventDetails) throws -> CalendarEvent {
        guard let event = try lookup(id: id, forWrite: true) else {
            throw CalendarSyncError.eventNotFound
        }
        return try save(details, to: event)
    }

    /// A repeated deletion or an ID from another calendar is a no-op.
    @discardableResult
    public func delete(id: String) throws -> Bool {
        guard let event = try lookup(id: id, forWrite: true) else { return false }
        try store.remove(event, span: .thisEvent, commit: true)
        return true
    }

    /// EventKit silently truncates queries longer than four years. Reject them
    /// rather than reporting everything outside the truncated window as removed.
    public func snapshot(in window: DateInterval) throws -> CalendarSnapshot {
        try Self.validate(window)
        let predicate = store.predicateForEvents(withStart: window.start, end: window.end,
                                                calendars: [try calendar()])
        let events = try store.events(matching: predicate)
            .filter { !$0.hasRecurrenceRules && !$0.isDetached }
            .map(Self.value)
            .sorted { ($0.details.start, $0.id) < ($1.details.start, $1.id) }
        return CalendarSnapshot(calendarID: calendarID, window: window, events: events)
    }

    /// Observe before the first fetch so an external edit cannot fall between
    /// subscription and the initial snapshot. Local saves can also notify.
    public func snapshots(in window: DateInterval) -> AsyncThrowingStream<CalendarSnapshot, Error> {
        AsyncThrowingStream(bufferingPolicy: .bufferingNewest(1)) { continuation in
            let task = Task { @MainActor in
                do {
                    // Register synchronously. Even a change during the initial
                    // fetch leaves a buffered invalidation, not a stale view.
                    let (changes, signal) = AsyncStream<Void>.makeStream(bufferingPolicy: .bufferingNewest(1))
                    let center = NotificationCenter.default
                    let token = center.addObserver(forName: .EKEventStoreChanged, object: store,
                                                   queue: nil) { _ in signal.yield(()) }
                    defer {
                        center.removeObserver(token)
                        signal.finish()
                    }
                    var current = try snapshot(in: window)
                    continuation.yield(current)
                    for await _ in changes {
                        if Task.isCancelled { break }
                        let next = try snapshot(in: window)
                        if next != current {
                            continuation.yield(next)
                            current = next
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    nonisolated static func validate(_ window: DateInterval) throws {
        guard window.duration > 0, window.duration <= 4 * 365 * 86400 else {
            throw CalendarSyncError.invalidWindow
        }
    }

    private func calendar(forWrite: Bool = false) throws -> EKCalendar {
        guard EKEventStore.authorizationStatus(for: .event) == .fullAccess else {
            throw CalendarSyncError.fullAccessRequired
        }
        guard let calendar = store.calendar(withIdentifier: calendarID),
              calendar.allowedEntityTypes.contains(.event) else {
            throw CalendarSyncError.calendarUnavailable
        }
        if forWrite && !calendar.allowsContentModifications {
            throw CalendarSyncError.readOnlyCalendar
        }
        return calendar
    }

    private func lookup(id: String, forWrite: Bool = false) throws -> EKEvent? {
        _ = try calendar(forWrite: forWrite)
        guard let event = store.event(withIdentifier: id),
              event.calendar.calendarIdentifier == calendarID else { return nil }
        // A series shares its eventIdentifier across occurrences. Never edit
        // the first occurrence when the caller may have meant another one.
        guard !event.hasRecurrenceRules && !event.isDetached else {
            throw CalendarSyncError.recurringEvent
        }
        return event
    }

    private func save(_ details: EventDetails, to event: EKEvent) throws -> CalendarEvent {
        try details.validate()
        event.title = details.title
        event.isAllDay = details.isAllDay
        event.startDate = details.start
        event.endDate = details.end
        event.location = details.location
        event.notes = details.notes
        try store.save(event, span: .thisEvent, commit: true)
        return try Self.value(event)
    }

    private static func value(_ event: EKEvent) throws -> CalendarEvent {
        guard let id = event.eventIdentifier else { throw CalendarSyncError.missingIdentifier }
        return CalendarEvent(id: id, details: EventDetails(
            title: event.title ?? "", start: event.startDate, end: event.endDate,
            isAllDay: event.isAllDay, location: event.location, notes: event.notes))
    }
}
