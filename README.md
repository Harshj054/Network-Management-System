# Network Management System (NMS) — V1

A self-hosted network monitoring platform with SNMP polling, device discovery, real-time dashboards, topology mapping, alerting, syslog collection, and SSH terminal access.

---

## Run with Docker (recommended)

Everything runs in containers: PostgreSQL, Redis, the API, the SNMP poller,
the compliance worker and the web frontend (nginx). Only Docker with the
Compose plugin is needed on the server.

```bash
cp .env.example .env        # set passwords, ports and ALLOWED_ORIGINS
./start-yota.sh             # same as: docker compose up -d --build --wait
```

Open `http://<server>:3000`. On first boot, with an empty database, the API
container automatically:

- creates the schema (`alembic upgrade head`, also run on every start)
- creates the administrator from `INITIAL_ADMIN_USERNAME` / `INITIAL_ADMIN_PASSWORD`
  (only when there are no users at all, so a renamed or deleted admin is never recreated)
- adds the default SNMP credential and alert rules
- generates `SECRET_KEY` and `FERNET_KEY` into `backend/storage/secrets.env`
  if they are not set in `.env`

| Container | Role | Port |
|---|---|---|
| `nms_yota_frontend` | nginx: built UI, proxies `/api` and WebSockets | 3000 |
| `nms_yota_backend` | FastAPI | 3010 |
| `nms_yota_poller` | ping + SNMP collection | – |
| `nms_yota_compliance` | scheduled compliance checks | – |
| `nms_yota_db` | PostgreSQL 16 | 127.0.0.1:5433 |
| `nms_yota_redis` | Redis 7 | internal |
| `nms_yota_syslog` | syslog receiver, optional: `docker compose --profile syslog up -d` | 514/udp |

Data that must be backed up: the `nms_yota_pgdata` volume (or a `pg_dump`),
`backend/storage/` (keys, generated secrets, config backups) and `.env`.
Losing `FERNET_KEY` makes saved device credentials unreadable.

```bash
docker compose logs -f backend poller           # logs
docker compose exec backend python manage.py list-users
docker compose exec -it backend python manage.py set-password admin
docker compose exec db pg_dump -U postgres -Fc nms_db_yota > backup.dump
./stop-yota.sh                                  # stop; data is kept
```

The internal Docker network is `NMS_SUBNET_PREFIX.0/24` (default
172.30.57.0/24). Change it in `.env` if any monitored device uses that range.

The sections below describe the older, non-Docker setup.

## Architecture

```
frontend/     React + Vite + Tailwind CSS (port 3000)
backend/      FastAPI + SQLAlchemy + asyncpg (port 3010)
              ├── app/                  FastAPI application
              │   ├── api/routes/       REST endpoints
              │   ├── models/           SQLAlchemy ORM models
              │   ├── schemas/          Pydantic schemas
              │   └── core/             config, database, security
              ├── discovery_worker.py   SNMP discovery engine
              └── poller_worker.py      SNMP polling daemon
database      PostgreSQL (nms_db)
cache         Redis (localhost:6379)
```

---

## Tech Stack

| Layer     | Technology                            |
|-----------|---------------------------------------|
| Frontend  | React 18, Vite, Tailwind CSS v4       |
| Backend   | FastAPI, SQLAlchemy 2.0, asyncpg      |
| Database  | PostgreSQL (nms_db)                   |
| Cache     | Redis                                 |
| SNMP      | aiosnmp (async), pysnmp               |
| SSH       | Paramiko / Netmiko (WebSocket proxy)  |
| Auth      | JWT (python-jose), bcrypt             |
| Crypto    | Fernet (credential encryption)        |

---

## Prerequisites

- Ubuntu / Debian Linux
- Python 3.12
- Node.js 18+
- PostgreSQL 14+
- Redis
- `python3-venv`, `libpq-dev`, `snmp`, `snmp-mibs-downloader`

---

## Setup

```bash
# 1. Clone / copy project to server
cd /root/Network-Management-System/V1

# 2. Create Python virtualenv
cd backend
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 3. Create PostgreSQL database
sudo -u postgres psql -c "CREATE DATABASE nms_db;"
sudo -u postgres psql -c "ALTER USER postgres PASSWORD 'postgres';"

# 4. Create .env file (copy and edit)
cp .env.example .env   # edit SECRET_KEY and FERNET_KEY

# 5. Run Alembic migrations
alembic upgrade head

# 6. Install frontend dependencies
cd ../frontend
npm install

# 7. Start the services (see Running Services below)
```

---

## Running Services

With Docker, `./start-yota.sh` starts everything. Without Docker, run each service:

```bash
# Backend (from backend/ with venv active)
uvicorn app.main:app --host 0.0.0.0 --port 3010 --reload

# Poller daemon (from backend/ with venv active)
python poller_worker.py --interval 30

# Frontend (from frontend/)
npm run dev

# Logs
tail -f /tmp/nms_backend.log
tail -f /tmp/nms_frontend.log
tail -f /tmp/nms_poller.log

# Stop all
pkill -f 'uvicorn.*3010'; pkill -f 'node.*vite'; pkill -f poller_worker
```

---

## Configuration (`backend/.env`)

```env
DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/nms_db
SECRET_KEY=<generate a strong random string>
FERNET_KEY=<generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">
REDIS_URL=redis://localhost:6379
POLL_INTERVAL_SECONDS=60
ACCESS_TOKEN_EXPIRE_MINUTES=480
```

---

## API

- Base URL: `http://<server>:3010`
- Docs: `http://<server>:3010/docs`
- All endpoints (except `/api/auth/login`) require Bearer JWT token

Key endpoints:
- `POST /api/auth/login` — get access token
- `GET  /api/devices` — list all devices
- `POST /api/devices/rescan` — re-fingerprint devices via SNMP
- `POST /api/discovery/scan` — discover new devices on a subnet
- `GET  /api/metrics/{device_id}` — fetch polled metrics
- `GET  /api/alerts` — active alerts
- `GET  /api/credentials` — SNMP / SSH credentials

---

## Database Schema (key tables)

| Table               | Purpose                                    |
|---------------------|--------------------------------------------|
| devices             | Inventory (IP, hostname, vendor, status)   |
| credentials         | SNMP community strings / SSH passwords     |
| device_credentials  | Many-to-many: devices ↔ credentials        |
| metrics             | Time-series SNMP poll results (JSONB)      |
| alert_rules         | Threshold-based alert definitions          |
| active_alerts       | Currently firing alerts                    |
| installed_software  | Software discovered via SNMP hrSWInstalled |
| config_metadata     | Device config backups (SSH-pulled)         |
| topology_links      | LLDP/CDP-derived links between devices     |
| syslogs             | Received syslog messages                   |
| users               | User accounts with role-based access       |

---

## Known Issues & Limitations

### Windows SNMP (Net-SNMP 5.5)
Net-SNMP 5.5 on Windows is compiled without the `host` module. This means:
- **Performance tab**: No CPU/RAM data (hrProcessorLoad, UCD-SNMP MIBs return nothing)
- **Storage tab**: No disk data (hrStorageTable returns 0 objects)
- **Processes tab**: No process list (hrSWRun returns 0 objects)
- **Software tab**: No installed software (hrSWInstalled returns 0 objects)
- **Interfaces tab**: Works correctly (IF-MIB is available)

**Fix**: Upgrade Net-SNMP to 5.9 on Windows (includes host module).  
After upgrading, add `includeAllDisks 10%` to snmpd.conf.

### Config / SSH tabs
Require SSH credentials configured and linked to the device. SNMP alone is not enough.

---

## Poller Metrics Collected

| Metric Name    | Source OID                        | Notes                     |
|----------------|-----------------------------------|---------------------------|
| uptime         | 1.3.6.1.2.1.1.3.0                | sysUpTime                 |
| cpu            | UCD / Cisco / hrProcessorLoad     | tries multiple OIDs       |
| mem_total_kb   | UCD-SNMP-MIB / hrStorage          | kilobytes                 |
| mem_free_kb    | UCD-SNMP-MIB / hrStorage          | kilobytes                 |
| if_in_bytes    | IF-MIB ifInOctets                 | per interface             |
| if_out_bytes   | IF-MIB ifOutOctets                | per interface             |
| if_err_in      | IF-MIB ifInErrors                 | per interface             |
| if_err_out     | IF-MIB ifOutErrors                | per interface             |
| if_oper_status | IF-MIB ifOperStatus               | 1=up, 2=down              |
| proc_cpu_time  | hrSWRunPerfCPU (if available)     | Windows: not available    |
| proc_mem_kb    | hrSWRunPerfMem (if available)     | Windows: not available    |
| disk_used_kb   | hrStorageUsed (if available)      | Windows: not available    |
| disk_total_kb  | hrStorageSize (if available)      | Windows: not available    |

---

## Frontend Pages

| Route                     | Page           |
|---------------------------|----------------|
| `/`                       | Dashboard      |
| `/inventory`              | Device list    |
| `/inventory/:id`          | Device detail  |
| `/discovery`              | Subnet scanner |
| `/topology`               | Network map    |
| `/alerts`                 | Alert rules    |
| `/credentials`            | Credentials    |
| `/logs`                   | Syslogs        |
