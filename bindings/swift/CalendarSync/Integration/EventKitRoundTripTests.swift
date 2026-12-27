import EventKit
import XCTest
import CalendarSync

// Run only in the disposable iOS simulator host with pre-granted full access.
#if targetEnvironment(simulator)
final class EventKitRoundTripTests: XCTestCase {
    @MainActor
    func testRoundTripWithIndependentStore() async throws {
        guard EKEventStore.authorizationStatus(for: .event) == .fullAccess else {
            return XCTFail("Grant full Calendar access to the simulator test host before running")
        }
        let peer = EKEventStore()
        let calendar = EKCalendar(for: .event, eventStore: peer)
        calendar.source = try XCTUnwrap(peer.sources.first { $0.sourceType == .local })
        calendar.title = "CalendarSync-\(UUID().uuidString)"
        try peer.saveCalendar(calendar, commit: true)
        defer {
            do { try peer.removeCalendar(calendar, commit: true) }
            catch { XCTFail("Could not remove test calendar: \(error)") }
        }

        let adapter = try await EventKitCalendarAdapter.open(calendarID: calendar.calendarIdentifier)
        let start = Date(timeIntervalSince1970: floor(Date().timeIntervalSince1970 / 60) * 60)
        let window = DateInterval(start: start.addingTimeInterval(-60), duration: 7200)
        var details = EventDetails(title: "Outbound", start: start, end: start.addingTimeInterval(1800),
                                   location: "Room A", notes: "Original")
        let created = try adapter.create(details)
        let id = created.id
        XCTAssertEqual(created.details, details)
        XCTAssertEqual(try adapter.read(id: id), created)
        var snapshots = adapter.snapshots(in: window).makeAsyncIterator()
        let first = try await snapshots.next()
        let before = try XCTUnwrap(first)
        XCTAssertEqual(before.events, [created])

        // Simulate an edit in Calendar rather than through the adapter.
        let external = try XCTUnwrap(peer.event(withIdentifier: id))
        XCTAssertEqual(external.notes, details.notes)
        external.title = "Inbound"
        external.url = URL(string: "https://example.org/meeting")
        try peer.save(external, span: .thisEvent, commit: true)
        let received = expectation(description: "External edit observed")
        let observer = Task { @MainActor in
            defer { received.fulfill() }
            let next = try await snapshots.next()
            let after = try XCTUnwrap(next)
            let changes = try XCTUnwrap(after.changes(since: before))
            XCTAssertEqual(changes.updated.map(\.details.title), ["Inbound"])
        }
        await fulfillment(of: [received], timeout: 15)
        observer.cancel()
        try await observer.value
        XCTAssertEqual(try adapter.read(id: id)?.details.title, "Inbound")

        details.title = "Revised"
        details.end = start.addingTimeInterval(3600)
        details.notes = nil
        let updated = try adapter.update(id: id, details: details)
        XCTAssertEqual(updated.id, id)
        let verifier = EKEventStore()
        let persisted = try XCTUnwrap(verifier.event(withIdentifier: id))
        XCTAssertEqual(persisted.title, details.title)
        XCTAssertEqual(persisted.endDate, details.end)
        XCTAssertNil(persisted.notes)
        XCTAssertEqual(persisted.url, external.url)

        XCTAssertTrue(try adapter.delete(id: id))
        XCTAssertFalse(try adapter.delete(id: id))
        XCTAssertNil(try adapter.read(id: id))
        XCTAssertNil(EKEventStore().event(withIdentifier: id))
        XCTAssertTrue(try adapter.snapshot(in: window).events.isEmpty)
        XCTAssertThrowsError(try adapter.update(id: id, details: details)) {
            XCTAssertEqual($0 as? CalendarSyncError, .eventNotFound)
        }
    }
}
#endif
