# Deploying TETHER Mission Control to the cloud (Microsoft Azure)

The whole stack runs on **one small Linux virtual machine** with Docker Compose, the same files used locally plus a production overlay
(`docker-compose.prod.yml`) that adds automatic HTTPS. The brief asks for an app deployed to "any cloud provider" using a Docker
image; this is that, with the database, application server, reverse proxy and TLS all running as containers.

```
internet --443/80--> caddy (HTTPS, certificate) --> nginx (static files) --> web (Gunicorn + Django) --> db (PostGIS)
                     only these two ports are open                                                      internal network
```

Why HTTPS matters here: browsers only allow the phone's GPS (the location check) and installing the app as a PWA on a secure
(`https://`) address.

## 1. Create the virtual machine

In the Azure portal (portal.azure.com) choose **Create a resource -> Virtual machine**.

| Setting | Value |
|---|---|
| Subscription | Azure for Students |
| Resource group | create new: `tether-rg` (deleting this one group later removes everything, so nothing keeps costing credit) |
| Name | `tether-vm` |
| Region | any it offers you; student subscriptions can limit regions, so take one that works (West Europe or North Europe are closest) |
| Image | **Ubuntu Server 24.04 LTS** |
| Size | **2 vCPU and 4 GiB RAM** (for example `Standard_B2s`, or the nearest it allows). 1 GiB is too small for PostGIS + Gunicorn |
| Authentication | **SSH public key**, "Generate new key pair" (download the `.pem` file when asked and keep it safe) |
| Username | `azureuser` |
| Inbound ports | **SSH (22), HTTP (80), HTTPS (443)** |

Disks: the default 30 GB is enough. Review the cost estimate on the last page, then **Create**.

### Give it a name people can type
Open the VM -> **Overview** -> click the **Public IP address** -> **Configuration** -> set a **DNS name label**, for example
`tether-killian`, and save. Your address is now `tether-killian.<region>.cloudapp.azure.com` (the region is shown beside the box).
Make the IP address **Static** on the same page, so it cannot change when the VM restarts.

### Tighten the firewall (recommended)
VM -> **Networking** -> edit the SSH rule and change the source from "Any" to **My IP address**. Ports 80 and 443 stay open to everyone.
Do **not** open 5432 (the database) or 5050 (pgAdmin); they are deliberately not reachable from outside.

## 2. Install Docker on the VM

From your computer (replace the path and address):

```
chmod 400 ~/Downloads/tether-vm_key.pem
ssh -i ~/Downloads/tether-vm_key.pem azureuser@tether-killian.westeurope.cloudapp.azure.com
```

On the VM:

```
sudo apt-get update
sudo apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
exit
```

Log in again with the same `ssh` command (this makes the `docker` group take effect), then check `docker compose version` (the production overlay needs Compose 2.24 or newer, which this installs).

## 3. Get the code and configure it

```
git clone https://github.com/killianoc1/tether-mission-control.git
cd tether-mission-control
git checkout part2-pwa
cp deploy/production.env.example .env
nano .env
```

Edit every line marked `CHANGE` in `.env`:

* `DOMAIN`, `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS` - your DNS name (the last one starts with `https://`).
* `DJANGO_SECRET_KEY` - `python3 -c "import secrets; print(secrets.token_urlsafe(50))"`
* `POSTGRES_PASSWORD`, `DEMO_PASSWORD`, `PGADMIN_DEFAULT_PASSWORD` - `openssl rand -hex 24` (the demo password is the login you present with, so pick one you can type).

The app refuses to start if the secret key is still a `CHANGE-ME` placeholder, and it will not create the demo login with a placeholder password.
`.env` is git-ignored: it stays on the server and is never committed.

## 4. Start it

```
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.prod.yml ps
```

The first build takes a few minutes. Expect `db`, `web` and `nginx` to be `healthy`, `caddy` to be `Up`, and `release` to be `Exited (0)`
(it runs the migrations once). Caddy needs a few seconds after that to get the certificate.

Check it:

```
curl -s https://tether-killian.westeurope.cloudapp.azure.com/health/ready/
```

You should see `{"status": "ok", "database": "up", "postgis": "3.4"}`. Then open the address in a browser and sign in with `DEMO_USERNAME` /
`DEMO_PASSWORD`. On a phone, open it in Chrome (Android) or Safari (iPhone) and use **Install app** / **Add to Home Screen**.

## 5. Day-to-day

| Task | Command |
|---|---|
| See logs | `docker compose -f docker-compose.yml -f docker-compose.prod.yml logs -f web` |
| Deploy a change | `git pull`, then the `up -d --build` command from step 4 |
| Back up the database | `docker compose -f docker-compose.yml -f docker-compose.prod.yml exec db pg_dump -U tether tether > backup.sql` |
| Open pgAdmin (only if needed) | add `--profile admin` to the command, and use an SSH tunnel (`ssh -L 5050:localhost:5050 ...`); never open the port |
| Stop paying for compute | Azure portal -> VM -> **Stop** (the disk and data stay, a small storage charge remains) |
| Remove everything | Azure portal -> Resource groups -> `tether-rg` -> **Delete resource group** (after the demo is marked) |

## 6. If something goes wrong

| Symptom | Likely cause and fix |
|---|---|
| Browser shows a certificate error or cannot connect | Ports 80 and 443 not open in the VM's Networking rules, or the DNS name label is not set. `docker compose ... logs caddy` shows what Let's Encrypt said |
| `400 Bad Request` page | The address you typed is not in `DJANGO_ALLOWED_HOSTS` |
| Login or a form gives `403 CSRF verification failed` | `DJANGO_CSRF_TRUSTED_ORIGINS` must be `https://` plus the exact hostname |
| `web` stays "unhealthy" | `docker compose ... logs web release`; most often a wrong value in `.env` (the secret key is a placeholder, or the database password was changed after the first start: the database keeps the first password, so run `docker compose ... down -v` only if you are happy to lose its data) |
| Map has no background | The VM cannot reach OpenStreetMap, or the browser blocked it; the grid and overlays still work |
| Changing `POSTGRES_PASSWORD` "does nothing" | PostgreSQL stores the password the first time it creates its data volume; changing `.env` later does not update it |

## What is and is not protected

* Only Caddy publishes ports (80, 443). The database is on an internal Docker network with no route to the internet, and pgAdmin is off.
* All traffic is HTTPS; Django sets secure cookies and HSTS (`DJANGO_HTTPS=1`), and `python manage.py check --deploy` passes apart from two optional HSTS settings.
* Secrets live only in the server's `.env`. They are not in the repository or the image (`.dockerignore`).
* Not included: automated backups, monitoring or a second server. For this assignment a manual `pg_dump` is the backup.
