# ChatPulse

Real-time web chatting, group messaging, voice/video calling (WebRTC), and Email OTP authentication built with **Python (Flask)**, **Socket.IO**, **SQLite**, **HTML5**, **CSS3**, and **Vanilla JavaScript**.

## Run Locally

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Configure `.env` (copy from `.env.example`) with your SMTP credentials for sending real OTP emails.
3. Start the server:
   ```bash
   python app.py
   ```
4. Open `http://localhost:5000`.

## Deploy Online (Render / Railway / Docker)

> **Important**: Always run with **1 worker** (`-w 1 --worker-class gthread --threads 50`) so WebSocket rooms and online presence remain in sync, and always use **HTTPS** online so WebRTC audio/video calling works in browsers.

### Option A: Deploy on Render.com (Free / Easiest)
1. Push this folder to a GitHub repository (`.env` is already in `.gitignore` and will stay private).
2. Go to [render.com](https://render.com) -> **New +** -> **Blueprint** (or **Web Service**) and select your GitHub repo (`render.yaml` configures everything automatically).
3. In Render **Environment Variables**, add:
   - `BREVO_API_KEY` = your Brevo API key (or `SMTP_SERVER`, `SMTP_PORT`, `SMTP_EMAIL`, `SMTP_PASSWORD`)
   - `DATABASE_URL` = your free PostgreSQL connection string (e.g., from [neon.tech](https://neon.tech) or Render PostgreSQL) so registered accounts, chats, call history, and uploaded photos/media are saved permanently online across Render restarts!
   - *(Optional, if using a Render Disk)* `DATA_DIR` = `/var/data`
4. Deploy and open your live `https://<your-app>.onrender.com` URL.

### Option B: Deploy on Railway.app
1. Connect your GitHub repo on [railway.app](https://railway.app) (`Procfile` is detected automatically).
2. Add the same `SMTP_*` and `SECRET_KEY` environment variables in Railway -> **Variables**.
3. Generate a public domain under **Settings -> Networking**.

### Option C: Deploy with Docker
```bash
docker build -t chatpulse .
docker run -p 5000:5000 --env-file .env chatpulse
```
