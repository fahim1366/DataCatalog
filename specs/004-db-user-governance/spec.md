# Feature Specification: Database User Governance & Monitoring Enhancements

**Feature Branch**: `004-db-user-governance`

**Created**: 2026-12-13

**Status**: Draft

**Input**: User description: "Enhance Database User Monitoring (/admin/db-users) with Governance Metadata, Expert Assignment, Per-User Notes, and Immutable Audit Logging"

## Clarifications

### Session 2026-12-13

- Q: When assigning a responsible expert to a database connection, should administrators be able to both select an existing catalog user and optionally enter a free-text expert name for someone without a catalog account? → A: Hybrid — select an existing catalog user (linking user ID and populating expert name) OR enter a custom expert name (user ID remains null).
- Q: How should the system behave when an administrator clears the responsible expert or submits an expert assignment without specifying a date? → A: Allow unassigning (clears expert ID, expert name, and assignment date together); default assignment date to current timestamp if omitted when assigning an expert.
- Q: What change details should the immutable audit log record when a connection's responsible expert assignment is updated? → A: Record both previous (`old`) and new (`new`) values for expert identifier, expert name, and assignment date.
- Q: Which permission should be required to view the enriched database user monitoring data (server info, expert assignment, and per-user descriptions)? → A: Require `MANAGE_DB_USERS` permission for both viewing and modifying database user monitoring data.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - View Database Server Governance Context & Live User Privileges (Priority: P1)

As a database governance administrator, when I open the Database User Monitoring page and select a registered database connection, I need to see the database server's identity (host, port, engine type, and database name), the currently assigned responsible expert and assignment date, and the list of live database users enriched with their privilege levels and any saved governance notes, so that I have complete operational and accountability context in one view.

**Why this priority**: Without displaying the server metadata, current expert assignment, and saved user notes alongside live database privileges, administrators lack visibility into who owns a database and why specific database accounts exist.

**Independent Test**: Can be fully tested by navigating to the Database User Monitoring view, selecting a database connection that has an assigned expert and annotated database users, and verifying that the banner displays the server host, port, engine type, expert name, and assignment date, while the user table displays each user's access privileges alongside its saved description.

**Acceptance Scenarios**:

1. **Given** a registered database connection with server host, port, engine type, database name, and an assigned responsible expert with an assignment date, **When** an authorized administrator views the monitoring page for that connection, **Then** the top summary banner displays the server address (host and port), database engine type, responsible expert name, and assignment date.
2. **Given** a database connection that has saved governance descriptions for specific database usernames, **When** the live database user list is retrieved, **Then** each matching database user row displays its live access attributes (superuser status, database creation, role creation, role memberships, login capability, active sessions) merged with its saved governance description.
3. **Given** a database connection with no assigned expert yet, **When** an authorized administrator views the monitoring page, **Then** the banner clearly indicates that no expert is currently assigned and provides controls to assign one.

---

### User Story 2 - Assign or Update Responsible Expert & Assignment Date (Priority: P2)

As an authorized administrator, I need to assign or update the responsible expert (either by selecting a catalog user or specifying an expert name) and the assignment date directly from the Database User Monitoring banner, with every change recorded in the immutable audit log, so that database ownership is formally tracked and auditable.

**Why this priority**: Clear accountability for each connected database is a core governance requirement; tracking who is responsible and when they were assigned ensures compliance and rapid incident escalation.

**Independent Test**: Can be fully tested by editing the expert and assignment date in the monitoring banner, saving the change, reloading the page to confirm persistence, and verifying that an audit log entry records the assignment change.

**Acceptance Scenarios**:

1. **Given** an administrator with database user management permission viewing a connection, **When** they select or enter a responsible expert, choose an assignment date (via Jalali/standard date control), and save, **Then** the system persists the expert reference/name and assignment date, displays a Persian confirmation message, and updates the banner immediately.
2. **Given** an expert assignment update is saved, **When** the audit trail is inspected, **Then** an immutable audit record exists in the same transaction capturing the actor, target connection, and updated expert assignment details.
3. **Given** a user without database user management permission, **When** they attempt to modify the expert assignment, **Then** the system denies the request with an authorization error and leaves the existing assignment unchanged.

---

### User Story 3 - Maintain Per-Database-User Governance Notes (Priority: P3)

As an authorized administrator, I need to add or edit a descriptive note for any database user directly in the monitoring table, with every change persisted and recorded in the immutable audit log with before-and-after values, so that teams understand the purpose, owner, or approval status of each database account.

**Why this priority**: Database servers often contain service accounts, legacy roles, and automated integration users whose purpose is not obvious from their username; persistent governance notes prevent accidental revocations and support security reviews.

**Independent Test**: Can be fully tested by editing the description cell for a database user in the monitoring table, saving it, refreshing the user list to verify the note persists alongside live privileges, and checking the audit log for the old/new diff entry.

**Acceptance Scenarios**:

1. **Given** an administrator with database user management permission viewing the database users table, **When** they edit the description for a specific database user and save, **Then** the note is persisted for that connection and username, a Persian confirmation message is shown, and subsequent views of the user list display the updated note.
2. **Given** a database user already has a saved description, **When** an authorized administrator updates that description to a new value, **Then** the system records an immutable audit log entry in the same transaction containing both the previous description and the new description.
3. **Given** an administrator clears or leaves a description empty and saves, **When** the update completes, **Then** the system updates the stored annotation accordingly and logs the change in the audit trail.
4. **Given** a user without database user management permission, **When** they attempt to update a database user's description, **Then** the system rejects the action with an authorization error and does not modify the stored note or emit a successful mutation audit record.

---

### Edge Cases

- What happens when a database user with a saved annotation is later dropped on the live database server? The saved annotation remains safely stored in the catalog without causing errors when listing current live users; if the database connection itself is deleted, its associated user annotations are removed automatically.
- What happens when an assigned catalog user is deleted from the system? The link to the deleted user account is cleared while preserving the recorded expert name and assignment date for historical accountability.
- What happens when a connection cannot be reached while fetching live database users? The system returns a clear Persian error message without corrupting stored governance metadata or annotations.
- What happens if an administrator submits an update to a non-existent connection? The system returns a clear not-found error and makes no database changes.
- What happens when two administrators update the same database user's description concurrently? Each connection-and-username pair is uniquely constrained so updates atomically upsert the single annotation record without creating duplicates.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST store responsible expert governance metadata for each database connection, including an optional link to a catalog user, an expert display name, and an assignment date/timestamp.
- **FR-002**: System MUST store per-database-user governance annotations uniquely keyed by database connection and database username, tracking the description text, the user who last updated it, and the update timestamp.
- **FR-003**: System MUST enrich the database user monitoring view data with the connection's server host, server port, engine type, database name, assigned expert identifier, assigned expert name, and assignment date, alongside each live database user's privilege attributes and saved description.
- **FR-004**: System MUST allow authorized administrators (holding database user management permission) to assign, update, or clear the responsible expert—either by selecting an existing catalog user (linking their user identifier and name) or by entering a custom expert name (leaving the user identifier unset)—along with the assignment date for a database connection; when assigning without an explicit date, the system MUST default to the current timestamp, and when clearing the expert, all assignment fields (expert identifier, expert name, and assignment date) MUST be cleared together.
- **FR-005**: System MUST allow authorized administrators (holding database user management permission) to create or update the governance description for any database username on a given connection.
- **FR-006**: System MUST enforce database user management permission checks (`MANAGE_DB_USERS`) on viewing enriched database user monitoring data as well as on expert assignment and per-user description mutation operations, rejecting unauthorized callers.
- **FR-007**: System MUST record an immutable audit log entry within the same transaction whenever a connection's expert assignment is updated or a database user's description is created/updated, including both previous (`old`) and new (`new`) values for both operations.
- **FR-008**: System MUST display the database server address (host and port), database engine type, and an inline editable responsible expert and Jalali/date assignment control with a Save action in the Database User Monitoring summary banner.
- **FR-009**: System MUST display each database user's access level and a dedicated Descriptions ("توضیحات") column with inline editing and saving in the Database User Monitoring table, providing Persian success and error feedback notifications.

### Key Entities *(include if feature involves data)*

- **Database Connection Governance Metadata**: Extends an existing registered database connection with accountability attributes—optional reference to a catalog user, expert name, and assignment date/time—linking infrastructure assets to human owners.
- **Database User Annotation**: Represents a governance note attached to a specific database account within a specific database connection. Key attributes include the parent connection, database username, descriptive note, last-modified-by user reference, and last-modified timestamp, with uniqueness enforced per connection and username.
- **Audit Log Entry**: Immutable compliance record capturing state changes to expert assignments and database user descriptions, including actor, action type, target entity, timestamp, and before/after change details.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Authorized administrators can view complete server identity, expert ownership, and user privilege/note details for a selected database connection in a single monitoring view without navigating to separate screens.
- **SC-002**: Authorized administrators can assign or update a connection's responsible expert and assignment date in under 15 seconds, with 100% of saved changes persisted across page reloads and recorded in the audit log.
- **SC-003**: Authorized administrators can add or update a governance note for any database user inline within the monitoring table in under 10 seconds, with 100% of changes persisted, merged into subsequent live user listings, and recorded with before/after diffs in the audit log.
- **SC-004**: 100% of unauthorized attempts to modify expert assignments or database user descriptions are blocked with an access-denied response and zero unintended data mutations.
- **SC-005**: All user-facing labels, controls, and success/error alerts on the Database User Monitoring screen are presented in consistent Persian RTL formatting.

## Assumptions

- Existing authentication, catalog user directory, and centralized permission enforcement (specifically the database user management permission) are already operational and will be reused.
- An expert assignment may reference an existing catalog user (automatically populating or pairing with the expert's display name) or specify a name directly if the responsible person is not a catalog user; if a referenced catalog user is later removed, the historical expert name and assignment date remain intact.
- When an expert is assigned without an explicit date, the current date/time is used as a sensible default; clearing the expert assignment clears the assignment fields.
- Live database user querying for supported database engines continues to use existing connector mechanisms; this feature enriches the returned data with stored governance metadata and annotations rather than modifying live database user accounts on the target server.
- All automated verification for this feature will follow strict Red-Green-Refactor test-driven development against a real database test environment.
