import XCTest
@testable import CalendarSync

final class CalendarSyncTests: XCTestCase {
    private let start = Date(timeIntervalSinceReferenceDate: 800_000_000)

    private func event(_ id: String, title: String = "Meeting") -> CalendarEvent {
        CalendarEvent(id: id, details: EventDetails(
            title: title, start: start, end: start.addingTimeInterval(1800)))
    }

    private func snapshot(_ events: [CalendarEvent], calendar: String = "work",
                          duration: TimeInterval = 3600) -> CalendarSnapshot {
        CalendarSnapshot(calendarID: calendar, window: DateInterval(start: start, duration: duration),
                         events: events)
    }

    func testChangesUseIdentifierEvenForSameTitleAndTime() throws {
        let before = snapshot([event("old"), event("edited"), event("same")])
        let revision = event("edited", title: "Rescheduled")
        let after = snapshot([event("same"), revision, event("new")])
        let changes = try XCTUnwrap(after.changes(since: before))
        XCTAssertEqual(changes.inserted, [event("new")])
        XCTAssertEqual(changes.updated, [revision])
        XCTAssertEqual(changes.removedIDs, ["old"])
    }

    func testNoEchoAfterApplyingSnapshot() throws {
        let events = [event("a"), event("b")]
        let changes = try XCTUnwrap(snapshot(events.reversed()).changes(since: snapshot(events)))
        XCTAssertTrue(changes.inserted.isEmpty)
        XCTAssertTrue(changes.updated.isEmpty)
        XCTAssertTrue(changes.removedIDs.isEmpty)
    }

    func testChangedScopeCannotReportDeletions() {
        let before = snapshot([event("one")])
        XCTAssertNil(snapshot([], calendar: "home").changes(since: before))
        XCTAssertNil(snapshot([], duration: 60).changes(since: before))
        XCTAssertEqual(snapshot([]).changes(since: before)?.removedIDs, ["one"])
    }

    func testInvalidEventDates() throws {
        var details = event("one").details
        try details.validate()
        for offset: TimeInterval in [0, -1] {
            details.end = start.addingTimeInterval(offset)
            XCTAssertThrowsError(try details.validate()) {
                XCTAssertEqual($0 as? CalendarSyncError, .invalidDates)
            }
        }
    }

    func testRejectsEmptyOrTruncatedQueries() throws {
        try EventKitCalendarAdapter.validate(DateInterval(start: start, duration: 86400))
        for duration: TimeInterval in [0, 5 * 365 * 86400] {
            XCTAssertThrowsError(try EventKitCalendarAdapter.validate(
                DateInterval(start: start, duration: duration))) {
                XCTAssertEqual($0 as? CalendarSyncError, .invalidWindow)
            }
        }
    }
}
