# Slack AI BQ Bot

FastAPI Slack bot that generates SQL, runs BigQuery, and can build Metabase cards/dashboards.

## Requirements
- Python 3.10+ (local)
- A Google Cloud service account JSON file with BigQuery access
- A Slack app with Events API enabled
- A Metabase instance with API access
- An OpenAI API key

## Environment variables
Create a `.env` file in the project root:

```
SLACK_BOT_TOKEN=xoxb-...
OPENAI_API_KEY=sk-...
METABASE_URL=http://localhost:3000
METABASE_USER=you@example.com
METABASE_PASS=your_password
GOOGLE_APPLICATION_CREDENTIALS=C:\\path\\to\\service-account.json
```

Notes:
- Use an absolute path for `GOOGLE_APPLICATION_CREDENTIALS` on Windows.
- If you run with Docker, you can mount the JSON file and point to that path inside the container.

## Local install and run

### 1) Create a virtual environment

Windows PowerShell:

```
python -m venv venv
venv\Scripts\Activate.ps1
```

macOS/Linux:

```
python -m venv venv
source venv/bin/activate
```

### 2) Install packages

```
pip install -U pip
pip install fastapi uvicorn python-dotenv google-cloud-bigquery openai requests
```

### 3) Run the server

```
uvicorn app:app --reload --port 8000
```

If you need a public URL for Slack Events, use a tunnel like ngrok.

## Docker

### Build

```
docker build -t slack-ai-bq .
```

### Run (using .env and service account JSON)

```
docker run --rm -p 8000:8000 \
  --env-file .env \
  -v /absolute/path/to/service-account.json:/app/service-account.json \
  -e GOOGLE_APPLICATION_CREDENTIALS=/app/service-account.json \
  slack-ai-bq
```

## DigitalOcean (Docker on Droplet)

### 1) Create a Droplet
- Choose Ubuntu 22.04
- Open port 8000 in the firewall (or use a reverse proxy)

### 2) Install Docker on the Droplet

```
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo $VERSION_CODENAME) stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io
sudo usermod -aG docker $USER
```

Log out and back in to apply the group change.

### 3) Deploy

Option A: build on the Droplet

```
git clone <your-repo-url>
cd slack-ai-bq

docker build -t slack-ai-bq .

docker run -d --name slack-ai-bq -p 8000:8000 \
  --env-file .env \
  -v /absolute/path/to/service-account.json:/app/service-account.json \
  -e GOOGLE_APPLICATION_CREDENTIALS=/app/service-account.json \
  slack-ai-bq
```

Option B: build locally and push to a registry, then pull on the Droplet

```
# local

docker build -t <registry>/slack-ai-bq:latest .
docker push <registry>/slack-ai-bq:latest

# droplet

docker pull <registry>/slack-ai-bq:latest

docker run -d --name slack-ai-bq -p 8000:8000 \
  --env-file .env \
  -v /absolute/path/to/service-account.json:/app/service-account.json \
  -e GOOGLE_APPLICATION_CREDENTIALS=/app/service-account.json \
  <registry>/slack-ai-bq:latest
```

### 4) Update Slack Event URL
Point your Slack app Events API URL to:

```
http://<your-droplet-ip>:8000/slack/events
```

If you use a reverse proxy (recommended), update the URL accordingly.

## Health check

```
http://<host>:8000/docs
```

## Notes
- Never commit `.env` or your service account JSON to GitHub.
- If you use a reverse proxy, set up HTTPS for Slack.
