# Amagi version snapshot dashboard

Internal dashboard that logs into [dazn-versions.amagi.tv](https://dazn-versions.amagi.tv) via Amazon Cognito, polls Blue, Green, Red, Yellow, and Linear every 5 minutes, and shows currently online primary/secondary players (instance type and video mode).

Crash-risk (progressive video on a disallowed instance type) posts once to the Power Automate Teams webhook. The flow should return the Teams **`MessageID` / `MessageId` header**. That ID is stored with the issue. Further mitigations typed in this tool are POSTed with **`replyToMessageID`** so the flow can reply to the same card. State is cleared when that channel’s players go offline so the next online instance is a new Teams post.

The page is **not authenticated**. Keep port **3003** on the LAN. Do not publish it to the internet without adding auth.

## Configuration

Copy [`.env.example`](.env.example) to `.env` and fill in Cognito credentials. Never commit `.env`.

| Variable | Purpose |
| --- | --- |
| `AMAGI_USERNAME` | Cognito email |
| `AMAGI_PASSWORD` | Cognito password |
| `SNAPSHOT_URLS` | Comma-separated snapshot URLs (defaults to Blue, Green, Red, Yellow, Linear) |
| `POLL_INTERVAL_SECONDS` | Default `300` (5 minutes) |
| `LISTEN_PORT` | Default `3003` |
| `TEAMS_WEBHOOK_URL` | Power Automate HTTP URL. Empty disables Teams posts. |

## Local run (Docker)

```bash
cp .env.example .env
# edit .env
docker compose up --build
```

Open [http://localhost:3003](http://localhost:3003). Use **Refresh now** to fetch immediately.

Without Docker:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python app.py
```

## GitHub + Portainer (Ubuntu 24)

Assumes Docker and Portainer are already on the host.

1. Create a **private** GitHub repo and push this project.
2. In Portainer: **Stacks → Add stack → Repository**.
3. Set the compose path to `docker-compose.yml`.
4. Enable Git deploy so Portainer **builds the image from the Dockerfile** on the host (`build: .`).
5. Add stack environment variables (same keys as `.env`). Set `TEAMS_WEBHOOK_URL` to the Power Automate URL when the flow is live.
6. For a private repo, add a GitHub PAT with `repo` read in the stack Git credentials. Do not put the PAT in this repository.
7. Deploy and open `http://<ubuntu-host>:3003`.

Rebuild on later git updates by pulling the stack in Portainer so the image is built again on the server.

## Endpoints

| Path | Description |
| --- | --- |
| `GET /` | Player dashboard and alarms |
| `POST /refresh` | Fetch all snapshots immediately |
| `POST /ack` | Add a mitigation (`key`, `acked_by`, `note`) and reply in Teams if a MessageID exists |
| `GET /api/snapshot` | Raw per-system snapshots |
| `GET /api/channels` | Channel rows and alarms |
