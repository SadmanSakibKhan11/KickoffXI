# ⚽ KickoffXI — FIFA World Cup 2026 Player Database & Match Simulator

Browse **FIFA World Cup 2026** results and national squads, build custom squads, and simulate matches.

Built with **Python / Flask**, with **Firebase Authentication** and **Cloud Firestore** for user accounts and saved squads.

---

## ✨ Features

- **🏠 Home Page** — Hero banner, randomly featured players, and tournament teams overview.
- **🌍 World Cup 2026** — Browse fixtures, completed results, and all 48 national squads.
- **🔍 Player Database & Teams** — Search the 13 CSV-backed national squads used by the simulator.
- **⚽ Match Simulator** — Pick a formation, build starting XI + bench, and simulate matches against AI difficulty tiers.
- **📋 Saved Squads** — Authenticated users can save, edit, duplicate, and delete custom squads.
- **🔐 Secure Authentication** — Username or email login, Remember Me support, and secure email password resets via Firebase.
- **🌙 Dark / Light Theme** — Seamless theme toggle with persistent preferences.
- **📡 REST API** — JSON endpoints for squads, validation, players, and simulation.

---

## 🛠️ Architecture & Tech Stack

| Component | Technology | Description |
|---|---|---|
| **Backend** | Python 3.11+ / Flask 3.1 | Application factory, REST APIs, and Jinja2 server-rendered views |
| **Authentication** | Firebase Authentication | Off-server secure credential storage and identity management |
| **User Data Store** | Cloud Firestore (`asia-southeast1`) | User profiles, username reservations, and saved squad subcollections |
| **Session Security** | Firebase Session Cookies | HttpOnly, SameSite=Lax, Secure in production |
| **World Cup 2026** | OpenFootball + bundled CSV snapshots | Server-side fetch with a TTL cache and offline results and rosters. [Source and snapshot version](docs/world_cup_data.md) |
| **Simulator Players** | Static CSVs (`data/teams/*.csv`) | Loaded at startup with existing IDs, player keys, and ratings |
| **Frontend** | HTML5, Tailwind utility styles, Vanilla JS | Interactive pitch view, modal pickers, and live search |

---

## 📂 Project Structure

```
KickoffXI/
├── main.py                  # Entry point for local dev & production
├── config.py                # Environment configurations (dev / prod)
├── firestore.rules          # Firestore deny-all security rules (server-side only)
├── render.yaml              # Render deployment configuration
├── requirements.txt         # Production dependencies
├── requirements-dev.txt     # Development & testing dependencies (pytest)
│
├── app/
│   ├── __init__.py          # Flask application factory
│   ├── auth_routes.py       # Authentication routes (/signup, /signin, /profile, /reset)
│   ├── routes.py            # Main application & saved-squad REST routes
│   ├── firebase_client.py   # Lazy Firebase Admin SDK initialization
│   ├── identity_rest.py     # Identity Toolkit REST API client (passwords, resets)
│   ├── session_auth.py      # Firebase session cookie verification & decorators
│   ├── user_store.py        # Firestore access for users & usernames
│   ├── squad_store.py       # Firestore access for user-owned saved squads
│   ├── email_sender.py      # Legacy SMTP helper
│   ├── data_loader.py       # CSV data loader with stable player keys
│   ├── world_cup.py         # OpenFootball results, squads, cache, and fallback
│   ├── match_validation.py  # Squad composition validation rules
│   └── formations.py        # Tactical formations and slot mappings
│
├── data/teams/              # Simulator player CSVs
├── data/world_cup_2026/     # World Cup results and squad fallback CSVs
├── templates/               # Jinja2 HTML templates
├── static/                  # CSS, JS, and image assets
├── scripts/
│   ├── check_firebase.py                # Firebase connectivity verification tool
│   └── enrich_overall_ratings.py        # Player rating dataset utility
└── tests/                   # Pytest test suite
```

---

## 🚀 Getting Started

### 1. Prerequisites
- Python 3.11+
- Virtual environment tool (`venv`)

### 2. Installation
```bash
# Clone the repository
git clone https://github.com/SadmanSakibKhan11/KickoffXI.git
cd KickoffXI

# Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements-dev.txt
```

### 3. Environment Configuration
Copy `.env.example` to `.env` and fill in your development values:
```bash
cp .env.example .env
```

Key environment variables:
| Variable | Description |
|---|---|
| `FLASK_CONFIG` | `development` or `production` |
| `SECRET_KEY` | Flask session secret (random string in production) |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | Path to service account JSON key (or raw JSON string) |
| `GOOGLE_APPLICATION_CREDENTIALS` | Alternative path to service account JSON key |
| `FIREBASE_WEB_API_KEY` | Firebase Web API Key for REST authentication |
| `APP_BASE_URL` | Optional app URL for the sign-in continuation after a Firebase password reset |
| `AUTH_SESSION_COOKIE_NAME` | Cookie name (default: `kxi_session`) |
| `AUTH_REMEMBER_DAYS` | Remember Me session duration in days (max 14) |
| `WORLD_CUP_CACHE_TTL_SECONDS` | World Cup data refresh interval per web process (default 3600 seconds) |

Firebase Authentication delivers password-reset emails through its Password reset template. When `APP_BASE_URL` is set, its domain must be listed in Firebase Authentication's Authorized domains.

Each web process handles Firebase password-reset requests in one background thread with up to 32 waiting jobs. The form returns the same confirmation if the queue is full. Pending jobs can be lost when the web process restarts.

### 4. Running the Application
```bash
python main.py
```
Open [http://localhost:5000](http://localhost:5000) in your browser.

---

## 🧪 Running Tests

The offline suite uses in-memory stores and mocked network services. The Firestore integration tests opt in through `FIRESTORE_EMULATOR_HOST`.

```bash
python -m pytest -q
```

See the [Task 5 test evidence](docs/firestore_data_model.md#6-task-5-test-evidence) for the emulator setup, tested commit, results, and coverage.

---

## 🔍 Diagnostics & Health Check

To test connection to your configured Firebase project:
```bash
python scripts/check_firebase.py
```

---

## 📄 License & Disclaimer

Educational student project created for learning purposes. Not affiliated with FIFA. All player and team trademarks belong to their respective owners.
