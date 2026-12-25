# KickoffXI — Firestore Data Model & Architecture Specification

## 1. Overview & Architecture Shift

KickoffXI previously utilized an embedded SQLite database (`instance/saved_squads.db`) to store user accounts, password reset OTPs, saved squads, and squad-player associations. 

With this migration, user authentication and persistent user data transition to **Firebase Authentication** and **Cloud Firestore** using the Firebase Admin SDK for Python:
- **Authentication**: Managed by Firebase Authentication (passwords and credentials stored securely off-server; Identity Toolkit REST used server-side for password verification).
- **Session Management**: Firebase Session Cookies (HttpOnly, SameSite=Lax, Secure in production) managed by Flask.
- **Data Storage**: Cloud Firestore (Asia-Southeast1 / Singapore) for user profiles, username uniqueness, and user-owned saved squads.
- **Access Control**: Server-side only via Firebase Admin SDK. All direct client-side reads and writes are denied via Firestore Security Rules.

> **Note on Data Modeling Deliverables**: In a relational architecture, entity-relationship (ER) diagrams represent foreign keys, joins, and relational normal forms. In NoSQL document databases like Cloud Firestore, relational schemas are replaced by **Document-Collection Hierarchies**, subcollections for hierarchical containment, and transactional reservation documents.

```mermaid
graph TD
    subgraph Firestore Root Collections
        U["users/{uid} (completed profile or cooldown-only document)"]
        UN["usernames/{username_normalized}"]
    end

    subgraph User Subcollections
        SQ["users/{uid}/saved_squads/{squadId}"]
        Q["users/{uid}/squad_metadata/quota (updated_at is a Firestore server timestamp)"]
    end

    U -->|contains| SQ
    U -->|contains| Q
    UN -.->|references UID of completed profile| U
```

### Logical Data Model (ER-Style Schema)

```mermaid
erDiagram
    USER ||--o{ SAVED_SQUAD : "contains subcollection (1:N)"
    USER ||--o| USERNAME_RESERVATION : "reserves at profile completion"
    USER ||--o| SQUAD_QUOTA : "coordinates squad additions"

    USER {
        string uid PK "Firebase Auth UID (matches Document ID)"
        string username "Display username in original casing"
        string username_normalized "Lowercase trimmed username"
        string email "Lowercase registered email address"
        string created_at "ISO-8601 UTC timestamp of creation"
        string updated_at "ISO-8601 UTC timestamp of update"
        string last_reset_request_at "ISO-8601 UTC timestamp of reset (nullable)"
    }

    USERNAME_RESERVATION {
        string username_normalized PK "Normalized username (Document ID)"
        string uid FK "References users/{uid}"
        string created_at "ISO-8601 UTC timestamp of reservation"
    }

    SAVED_SQUAD {
        string squadId PK "Owner-scoped document ID (12-char hex for new API IDs)"
        string name "User-defined squad title (e.g. Dream Team)"
        string formation "Tactical formation e.g. 4-3-3"
        string created_at "ISO-8601 UTC timestamp of squad creation"
        string updated_at "ISO-8601 UTC timestamp of last modification"
        list_of_maps players "11 starters and 7 bench players on validated create and update"
    }

    SQUAD_QUOTA {
        string document_id PK "Fixed ID quota within the user's squad_metadata"
        timestamp updated_at "Firestore server timestamp"
    }
```

---

## 2. Document Collections & Schemas

### 2.1 Collection: `users/{uid}`
Stores the core profile and metadata for each user account. The document ID is the Firebase Authentication `uid`.

The fields below describe a completed profile. The reset cooldown can create a partial document with only `last_reset_request_at` and `updated_at`. Profile creation fills in the remaining fields, retains the recorded cooldown, and writes the username reservation in the same transaction.

| Field Name | Type | Description |
|---|---|---|
| `uid` | `string` | Firebase Auth UID (matches document ID) |
| `username` | `string` | Display username in original casing (e.g. `SethRollins`) |
| `username_normalized` | `string` | Lowercase trimmed username (e.g. `sethrollins`) |
| `email` | `string` | Lowercase registered email address |
| `created_at` | `string` | ISO-8601 UTC timestamp of account creation |
| `updated_at` | `string` | ISO-8601 UTC timestamp of last profile update |
| `last_reset_request_at` | `string \| null` | ISO-8601 UTC timestamp of last password reset request (for 60s throttle) |

---

### 2.2 Collection: `usernames/{username_normalized}`
This root collection reserves normalized usernames in a Firestore transaction. A completed signup has one reservation, keyed by the normalized username. A cooldown-only user document can exist before that reservation is created.

| Field Name | Type | Description |
|---|---|---|
| `uid` | `string` | Associated Firebase Auth UID |
| `created_at` | `string` | ISO-8601 UTC timestamp when username was reserved |

#### Username Rules:
- **New signups**: 3–20 characters matching `^[a-zA-Z0-9_.-]{3,20}$`.
- **Normalization**: `username.strip().lower()`.
- **Document ID Compliance**: Non-empty, no `/`, not `.` or `..`, does not match `__.*__`, maximum 1500 bytes UTF-8.

---

### 2.3 Subcollection: `users/{uid}/saved_squads/{squadId}`
Squad IDs are scoped to the owning user's subcollection. API create and duplicate generate 12-character hexadecimal IDs, and updates keep the existing ID. The store accepts explicit IDs that match `^[A-Za-z0-9_-]{1,64}$`, including supported legacy IDs.

The create and update endpoints validate a lineup of exactly 11 starters and 7 bench players. Reads preserve existing player data, and duplication copies the stored player array as it is, including legacy arrays that differ from the current lineup rules.

| Field Name | Type | Description |
|---|---|---|
| `name` | `string` | User-defined squad name (e.g. `Champions XI`) |
| `formation` | `string` | Formation identifier (e.g. `4-3-3`, `4-2-3-1`, `3-5-2`) |
| `created_at` | `string` | ISO-8601 UTC timestamp of squad creation |
| `updated_at` | `string` | ISO-8601 UTC timestamp of last update |
| `players` | `array<map>` | Ordered embedded player records. Validated saves contain 11 starters and 7 bench players |

#### Player Map Structure in `players`:
| Field Name | Type | Example / Description |
|---|---|---|
| `player_key` | `string` | Stable player key `<slug(nationality)>:<slug(name)>` (e.g. `france:kylian-mbappe`) |
| `role` | `string` | `'starter'` or `'bench'` |
| `slot` | `string` | Starter slot index (`'0'`..`'10'`) or bench category (`'GK'`, `'DEF'`, `'MID'`, `'ATT'`) |

### 2.4 Quota Coordination Document

Each user's create and duplicate transactions read and write `users/{uid}/squad_metadata/quota` to coordinate concurrent additions. They check the quota by counting actual documents in `saved_squads`, with the query capped at 50.

| Field Name | Type | Description |
|---|---|---|
| `updated_at` | Firestore `Timestamp` | Set with `firestore.SERVER_TIMESTAMP` when a create or duplicate commits |

---

## 3. Security & Access Model

1. **Deny-All Client Security Rules (`firestore.rules`)**:
   ```javascript
   rules_version = '2';
   service cloud.firestore {
     match /databases/{database}/documents {
       match /{document=**} {
         allow read, write: if false;
       }
     }
   }
   ```
2. **Structural Ownership**:
   - Squad documents reside under `users/{uid}/saved_squads/`.
   - The user ID is **never taken from user input or request bodies**; it is verified cryptographically from the signed Firebase session cookie.
   - Any attempt to access, update, duplicate, or delete a squad with an ID not belonging to the authenticated user's subcollection yields a `404 Not Found`.

---

## 4. Concurrency Control and Data Integrity

This section documents the concurrency model and transactional guarantees implemented in KickoffXI across Firebase Authentication and Cloud Firestore:

1. **Username Uniqueness via Firestore Transactions**:
   - The reservation of a username in `usernames/{username_normalized}` and the creation of `users/{uid}` are executed together inside an atomic `@firestore.transactional` block.
   - If two concurrent registration requests attempt to claim the same username, Firestore detects the read-write conflict; one transaction succeeds while the other encounters the reserved record and raises `UsernameAlreadyTakenError`.

2. **Password-Reset Cooldown via Atomic Transactions**:
   - The 60-second password reset cooldown is evaluated and updated using `@firestore.transactional`.
   - The transaction reads `last_reset_request_at`, verifies the cooldown period, and applies `transaction.set(user_ref, {'last_reset_request_at': now_iso, 'updated_at': now_iso}, merge=True)`.
   - Using `merge=True` ensures cooldown tracking functions atomically even if the user's Firestore profile document was not previously created or is temporarily missing, preventing cooldown bypasses.

3. **Atomic Document-Level Squad Writes**:
   - Each saved squad is stored as a single document in `users/{uid}/saved_squads/{squadId}` with embedded player records. Create and update validate the current lineup rules.
   - Squad updates execute directly against `doc_ref.update(...)` without redundant pre-reads. If another request concurrently deletes the squad, Firestore throws a `NotFound` exception, which is caught to return a clean `404 Not Found` response rather than reporting a false success or crashing.
   - Squad deletes check that the document exists and delete it in one transaction. A repeated delete returns `404 Not Found`.

4. **Cryptographic Ownership Enforcement**:
   - Saved squads and quota coordination documents are scoped under `users/{uid}/`. Username reservations live in the root `usernames` collection and reference the UID.
   - The `uid` is never accepted from client payloads or request URLs; it is cryptographically extracted and verified on every request from the server-side Firebase session cookie (`kxi_session`).

5. **Automatic Conflict Retries**:
   - The Google Cloud Firestore client retries conflicting transaction commits.
   - No custom retry-on-lock logic is required in application code.

6. **Saved-Squad Quota**:
   - Each create or duplicate transaction reads and writes `users/{uid}/squad_metadata/quota` to coordinate concurrent additions for that user. The transaction counts up to 50 documents in `saved_squads` before writing the new squad. At 50 or more, it raises `SquadLimitReachedError`, which the API maps to HTTP 400.
   - The saved squad documents determine how many slots are used. Existing squads remain accessible and editable, including for users above the quota. These users can add squads once their count drops below 50.

7. **Dual-Store Boundary (Firebase Auth vs. Firestore)**:
   - Firebase Authentication and Cloud Firestore are independent distributed services and do not participate in a single two-phase distributed transaction.
   - Account creation creates the Firebase Auth user first and then creates the Firestore profile documents transactionally. If profile creation fails, compensating cleanup logic is triggered.

---

## 5. Indexes

Because queries are strictly targeted:
- `users/{uid}` by document ID
- `usernames/{username_normalized}` by document ID
- `users/{uid}/squad_metadata/quota` by document ID
- `users/{uid}/saved_squads` sorted in Python memory or single-field indexed by `updated_at`

**No composite indexes are required.** All operations rely exclusively on document-ID lookups and subcollection streams.

## 6. Task 5 Test Evidence

### Task 3 checkout verification

The checkout started clean on `main` at `51d33403439fd78bb8b5383886c0140e2222970f`. These runs used that commit plus the local, uncommitted Task 3 application, snapshots, and tests.

| Run | Exact PowerShell command | Passed | Failed | Skipped | Elapsed |
|---|---|---:|---:|---:|---:|
| Offline | `python -m pytest -q` | 108 | 0 | 7 | 5.26 s |
| Firestore emulator enabled | `$env:FIRESTORE_EMULATOR_HOST='127.0.0.1:8087'; python -m pytest -q` | 115 | 0 | 0 | 10.20 s |

The emulator used the same demo project, rules, port, and startup command as the original verification below. Task 3 tests stubbed OpenFootball HTTP and checked normalization, expiry, rate limits, timeouts, malformed data, and both fallback paths. A saved-squad regression reopened and edited a squad and simulated it after loading tournament data. [World Cup tests](../tests/test_world_cup.py) · [Saved-squad regression](../tests/test_squads.py)

Separate local Flask HTTP checks used the real OpenFootball feeds and verified 104 matches, 48 teams, and 1,248 players. The repeat request made no additional upstream call. Forced timeouts exercised both fallback paths. The checks also covered the group score, shootout, extra-time final, and Jordan roster. A separate demo Firestore check with mocked Firebase Auth reopened, edited, and simulated a saved squad and confirmed that its IDs, player keys, and ratings were preserved. [Provider and snapshot details](world_cup_data.md)

### Original Task 5 verification

The original runs used `main` at commit `1fe881cca8bb1a097cfa9cdba29bdf6e506cddd2` with a clean working tree before the Task 5 documentation changes.

| Run | Exact PowerShell command | Passed | Failed | Skipped | Elapsed |
|---|---|---:|---:|---:|---:|
| Offline | `python -m pytest -q` | 94 | 0 | 7 | 3.09 s |
| Firestore emulator enabled | `$env:FIRESTORE_EMULATOR_HOST='127.0.0.1:8087'; python -m pytest -q` | 101 | 0 | 0 | 24.25 s |

The emulator used a temporary Firebase configuration with a copy of `firestore.rules` and Firestore bound to `127.0.0.1:8087`. It was started with `npx.cmd --yes firebase-tools@16.0.1 emulators:start --only firestore --project demo-kickoffxi-task4`. The seven opt-in tests used the local demo project for Firestore writes and the test suite's Firebase Auth mocks.

| Coverage | Evidence | Test environment |
|---|---|---|
| 11 starters and 7 bench players | Accepts an 11+7 squad, rejects counts above and below each limit, and verifies the persisted and returned player counts. [Lineup validation](../tests/test_match_simulator.py#L89) · [Saved-squad counts](../tests/test_squads.py#L100) | Offline validation with local player data and Flask API tests with in-memory stores |
| Team strength and match probabilities | Checks strength for player objects and dictionaries, the empty-squad fallback, and win, draw, and loss probabilities at parity, with either side favored, with extreme ratings, and with invalid input. The simulator API test checks ranges and a 100% total. [Calculation tests](../tests/test_match_simulator.py#L256) · [Simulator API test](../tests/test_match_simulator.py#L370) | Offline calculation and Flask API tests |
| Transaction retry and rollback | Forces a commit conflict and verifies that retry rechecks the quota. Forces a delete commit failure and verifies rollback. [Create retry](../tests/test_squads.py#L402) · [Delete rollback](../tests/test_squads.py#L424) | Mocked Firestore |
| Concurrent saved-squad writes | Races create and duplicate from 49 squads, with and without existing quota metadata. One request succeeds and the final count is 50. The tests also check repeated deletes, legacy squad access and editing, and preservation of accounts already above quota. [Concurrent additions and deletion](../tests/test_squads.py#L468) · [Over-quota legacy squads](../tests/test_squads.py#L523) | Firestore emulator writes with mocked Firebase Auth |

### Course Report Excerpt

KickoffXI stores profiles in `users/{uid}`, username reservations in `usernames/{username_normalized}`, and saved squads in each user's `saved_squads` subcollection. The [logical database diagram](#logical-data-model-er-style-schema) shows the optional username reservation and quota coordination document. Create and duplicate transactions coordinate through that document and check the quota against the actual saved squads.

On `main` at `51d33403439fd78bb8b5383886c0140e2222970f` with the Task 3 working-tree changes applied, the offline suite recorded 108 passes, 7 skips, and 0 failures. Enabling the local Firestore emulator recorded 115 passes, 0 skips, and 0 failures. The tests cover the 11+7 lineup, strength and match probabilities, retry and rollback, and concurrent saved-squad writes. The concurrency tests used real emulator writes with mocked Firebase Auth. The World Cup regression tests stubbed the external feed, and the provider was also verified separately through the local Flask application.

