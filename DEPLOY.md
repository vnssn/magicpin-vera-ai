# Deploying Vera

The app is a single Docker service listening on port 8080. The judge only needs the `/v1/*` endpoints.

## 1. Test locally with Docker

Start Docker Desktop first, then from the project folder:

~~~powershell
docker compose up --build
~~~

Open:

- http://localhost:8080/chat
- http://localhost:8080/v1/healthz
- http://localhost:8080/docs

Stop it with:

~~~powershell
docker compose down
~~~

## 2. Environment variables

Create a `.env` file from `.env.example` and replace the placeholders:

~~~text
TEAM_NAME=Your Team Name
TEAM_MEMBERS=Member One,Member Two
CONTACT_EMAIL=your-team@example.com
VERA_MODEL=rule-based-context-composer
VERA_VERSION=1.0.0
SUBMITTED_AT=2026-12-14T00:00:00Z
~~~

`docker compose` reads `.env` automatically. The same values should be set in AWS or Render.

## 3. AWS Free Tier — realistic warning

AWS Free Tier is **not a zero-risk promise**:

- Creating an AWS account normally requires a credit or debit card.
- The EC2 free tier is time-limited (usually 12 months for a new account).
- Public IPv4 addresses, extra EBS storage, snapshots, data transfer and other services can create charges.
- If you leave resources running after the judging window, you can be billed.

If you have no money and have never used AWS, **do not start with AWS** unless you are comfortable creating an account with a card and setting a billing alert. A free tunnel or a free container host is safer.

### AWS EC2 route (t3.micro)

1. Create an AWS account and enable a billing budget alert (for example, $1).
2. Open EC2 in a region such as `ap-south-1` (Mumbai).
3. Launch an instance:
   - AMI: Amazon Linux 2023
   - Type: `t3.micro` (free-tier eligible)
   - Storage: 8–30 GB gp3
   - Security group inbound:
     - SSH 22 from your IP only
     - Custom TCP 8080 from `0.0.0.0/0`
4. Connect using EC2 Instance Connect or SSH.
5. Install Docker:

~~~bash
sudo dnf update -y
sudo dnf install -y docker git
sudo systemctl enable --now docker
sudo usermod -aG docker ec2-user
newgrp docker
~~~

6. Put the project on the instance. Easiest is to push the project to a private GitHub repo and clone it:

~~~bash
git clone https://github.com/YOUR_USER/YOUR_REPO.git vera
cd vera
~~~

Or copy it from Windows with SCP:

~~~powershell
scp -i C:\path\to\key.pem -r "C:\Users\Vansh\Desktop\magic pin" ec2-user@YOUR_PUBLIC_IP:/home/ec2-user/vera
~~~

7. Build and run the container:

~~~bash
docker build -t vera .
docker run -d --name vera --restart unless-stopped -p 8080:8080 \
  -e TEAM_NAME="Your Team Name" \
  -e TEAM_MEMBERS="Member One,Member Two" \
  -e CONTACT_EMAIL="your-team@example.com" \
  vera
~~~

8. Open the security group port 8080 and verify:

~~~text
http://YOUR_PUBLIC_IP:8080/v1/healthz
http://YOUR_PUBLIC_IP:8080/v1/metadata
~~~

Use the public IP in a browser, never `0.0.0.0`.

9. After judging, stop or terminate the instance:

~~~text
EC2 → Instances → select instance → Instance state → Stop or Terminate
~~~

Stopping reduces compute charges but EBS/other resources can still cost money. Terminate if you are finished.

## 4. Zero-cost alternative: Cloudflare Quick Tunnel

This gives a public HTTPS URL without an AWS account or a card. It only works while your PC and the tunnel process are running.

~~~powershell
cloudflared tunnel --url http://localhost:8080
~~~

The command prints a URL such as:

~~~text
https://something-random.trycloudflare.com
~~~

Use that URL with `/v1/healthz` for the judge. Keep the PC awake and the tunnel process running for the whole judging window. The URL changes if you restart the tunnel.

## 5. Free container host: Render

Render can deploy the Dockerfile directly and gives a public HTTPS URL.

1. Push the project to GitHub.
2. Create a Render account.
3. New → Web Service → connect the repository.
4. Runtime: Docker.
5. Plan: Free.
6. Health check path: `/v1/healthz`.
7. Add the environment variables from `.env.example`.
8. Deploy.

Free Render services can sleep after inactivity. The judge's periodic health checks usually keep it awake, but a cold start can cause the first checks to fail. For a judging window, a small always-on host or a tunnel is safer.

## 6. Final verification checklist

~~~text
GET  /v1/healthz   -> 200
GET  /v1/metadata  -> 200 with real team details
POST /v1/context   -> 200 for a new version, 409 for stale version
POST /v1/tick      -> 200 with actions or {"actions": []}
POST /v1/reply     -> send / wait / end
submission.jsonl   -> 30 lines
pytest -q          -> all tests pass
~~~

Submit the public base URL (for example `https://your-service.example.com`) through the challenge portal.

## Live public URL

A free Cloudflare Quick Tunnel is currently running:

~~~text
https://motivation-standards-pan-power.trycloudflare.com
~~~

Verify:

~~~text
https://motivation-standards-pan-power.trycloudflare.com/v1/healthz
https://motivation-standards-pan-power.trycloudflare.com/v1/metadata
https://motivation-standards-pan-power.trycloudflare.com/chat
~~~

This URL is **temporary**. It works only while:

- the local FastAPI server on port 8080 is running, and
- the cloudflared process is running, and
- this PC is awake and online.

If you restart the tunnel, the URL changes. Start it again with:

~~~powershell
.\tunnel.ps1
~~~

For a permanent URL, use AWS EC2 or Render as described above.
