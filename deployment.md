# Deployment Guide for QBAutomation (FastAPI on Ubuntu with Nginx)

This guide will help you deploy the QBAutomation app (FastAPI backend with Jinja2 templates) on an Ubuntu server with Nginx. No prior deployment experience is required.

---

## Prerequisites
- Ubuntu server (e.g., Azure VM) with SSH access
- Your project files ready to upload from local machine
- VM public IP address (e.g., 10.0.0.89)
- A domain name (optional, for HTTPS)

---

## 1. Upload Project Files to Server

From your local machine, use SCP to upload the project files:

```sh
# Create the directory on the server first
ssh hlbadmin@10.0.0.89 "mkdir -p /home/hlbadmin/quickbooks"

# Upload all project files (run from your local project directory)
scp -r * hlbadmin@10.0.0.89:/home/hlbadmin/quickbooks/
```

Alternatively, you can zip the project locally and upload:
```sh
# On local machine
tar -czf qbautomation.tar.gz app.py requirements.txt src/ static/ templates/ uploaded_files/ logs/ temp/

# Upload the archive
scp qbautomation.tar.gz hlbadmin@10.0.0.89:/home/hlbadmin/

# On the server, extract
ssh hlbadmin@10.0.0.89
cd /home/hlbadmin
mkdir -p quickbooks
tar -xzf qbautomation.tar.gz -C quickbooks/
rm qbautomation.tar.gz
```

---

## 2. Install Required Software

SSH into your server (if not already connected):
```sh
ssh hlbadmin@10.0.0.89
```

Update packages and install Nginx, Python, and pip:
```sh
sudo apt update
sudo apt install nginx python3 python3-pip python3-venv -y
```

---

## 3. Set Up the Python Application

Navigate to your project directory:
```sh
cd /home/hlbadmin/quickbooks
```

Create and activate a virtual environment:
```sh
python3 -m venv venv
source venv/bin/activate
```

Install dependencies:
```sh
pip install -r requirements.txt
```

---

## 4. Configure Environment Variables

Create a `.env` file in the project root with your configuration:
```sh
nano .env
```

**For Production Deployment:**
The application automatically detects the environment and loads the appropriate configuration:
- If `APP_ENV=production` is set and `.env.prod` exists, it will be loaded automatically
- Otherwise, `.env` will be loaded

You can either:
1. Copy `.env.prod` to `.env` and modify as needed:
   ```sh
   cp .env.prod .env
   ```

2. Or set `APP_ENV=production` as a system environment variable and keep both files:
   ```sh
   export APP_ENV=production
   ```

Add the required environment variables (adjust as needed):
```
APP_ENV=production
DEBUG=false
DATABASE_URL=sqlite:///./qbautomation.db
FASTAPI_HOST=your-domain.com
FASTAPI_PORT=8000
FLASK_HOST=your-domain.com
FLASK_PORT=8099
QB_REDIRECT_URI=https://your-domain.com:8099/api/quickbooks/callback
QB_ENVIRONMENT=production
# Add any other required environment variables (QuickBooks API keys, etc.)
```

**Important Production Notes:**
- Cookies are automatically set with `secure=True` and `samesite=none` in production
- CORS is restricted to your configured hosts in production
- Ensure HTTPS is properly configured for cookies to work correctly

Save and exit (Ctrl+O, Enter, Ctrl+X).

---

## 5. Test Uvicorn

Test the application with Uvicorn:
```sh
uvicorn app:create_app --factory --host 127.0.0.1 --port 8000
```
Stop Uvicorn (Ctrl+C) after confirming it starts and responds at `/health`.

---

## 6. Set Up Uvicorn as a Systemd Service

Create a service file:
```sh
sudo nano /etc/systemd/system/qbautomation.service
```

Paste and edit the following configuration:
```ini
[Unit]
Description=Uvicorn instance to serve QBAutomation
After=network.target

[Service]
User=hlbadmin
Group=www-data
WorkingDirectory=/home/hlbadmin/quickbooks
Environment="PATH=/home/hlbadmin/quickbooks/venv/bin"
ExecStart=/home/hlbadmin/quickbooks/venv/bin/uvicorn app:create_app --factory --workers 3 --host 127.0.0.1 --port 8000

[Install]
WantedBy=multi-user.target
```

**Important Notes:**
- Ensure `WorkingDirectory` has an absolute path starting with `/` (leading slash)
- Update `User=` to match your SSH username
- All paths must be absolute paths

Save and exit (Ctrl+O, Enter, Ctrl+X).

Reload systemd and start the service:
```sh
sudo systemctl daemon-reload
sudo systemctl start qbautomation
sudo systemctl enable qbautomation
sudo systemctl status qbautomation
```

---

## 7. Configure Nginx

Edit the default Nginx config:
```sh
sudo nano /etc/nginx/sites-available/default
```

Paste and edit the following (update server_name with your IP or domain):
```nginx
server {
    listen 80;
    server_name 10.0.0.89;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /static/ {
        alias /home/hlbadmin/quickbooks/static/;
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    location /uploaded_files/ {
        alias /home/hlbadmin/quickbooks/uploaded_files/;
        internal;  # Only allow internal redirects (X-Accel-Redirect)
    }
}
```

**Note:** Replace `10.0.0.89` with your actual server IP address or domain name.

Test and reload Nginx:
```sh
sudo nginx -t
sudo systemctl reload nginx
```

---

## 8. Fix Permissions for Nginx

Make sure Nginx can access your static files:
```sh
sudo chmod o+x /home
sudo chmod o+x /home/hlbadmin
sudo chmod o+x /home/hlbadmin/quickbooks
sudo chmod -R o+r /home/hlbadmin/quickbooks/static
sudo chmod -R o+rw /home/hlbadmin/quickbooks/uploaded_files
```

---

## 9. Configure Firewall and Make Application Public

### Configure Ubuntu Firewall (UFW)

Allow HTTP and HTTPS through the Ubuntu firewall:
```sh
sudo ufw allow 'Nginx Full'
# Or individually:
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp

# Enable firewall if not already enabled
sudo ufw enable

# Check status
sudo ufw status
```

### Configure Azure Network Security Group (NSG)

In the Azure Portal:

1. **Navigate to your VM** → **Networking** → **Network settings**
2. **Add inbound port rule for HTTP:**
   - **Destination port ranges:** `80`
   - **Protocol:** TCP
   - **Action:** Allow
   - **Priority:** 1000
   - **Name:** Allow-HTTP

3. **(Optional) Add inbound port rule for HTTPS:**
   - **Destination port ranges:** `443`
   - **Protocol:** TCP
   - **Action:** Allow
   - **Priority:** 1001
   - **Name:** Allow-HTTPS

---

## 10. Test Your Deployment

- Visit `http://10.0.0.89/` in your browser. You should see the QBAutomation home page.
- Test the health endpoint:
```sh
curl http://10.0.0.89/health
```
You should get a JSON response: `{"status":"healthy","application":"QBAutomation","version":"1.0.0"}`

- Test the API documentation at `http://10.0.0.89/api/docs`

---

## 11. (Optional) Set Up HTTPS with Let's Encrypt

Install Certbot:
```sh
sudo apt install certbot python3-certbot-nginx -y
```

Run Certbot (replace with your domain):
```sh
sudo certbot --nginx -d yourdomain.com -d www.yourdomain.com
```

If using IP address only, you can skip this step or use a self-signed certificate for testing.

---

## 12. Set Up HTTPS with PFX Certificate (hlbmeonline.pfx)

If you have a PFX certificate file (e.g., `hlbmeonline.pfx` in `/home/hlbadmin/Certificates/`), follow these steps:

### Step 1: Create SSL Directory

```sh
sudo mkdir -p /etc/nginx/ssl
```

### Step 2: Convert PFX to PEM Format

Nginx requires PEM format certificates. Convert your PFX file:

```sh
# Navigate to the Certificates folder
cd /home/hlbadmin/Certificates

# Extract the private key (you'll be prompted for the PFX password)
openssl pkcs12 -in hlbmeonline.pfx -nocerts -out private.key -nodes

# Extract the certificate
openssl pkcs12 -in hlbmeonline.pfx -clcerts -nokeys -out certificate.crt

# Extract the certificate chain (intermediate certificates)
openssl pkcs12 -in hlbmeonline.pfx -cacerts -nokeys -out ca-chain.crt

# Combine certificate and chain into a single file (optional but recommended)
cat certificate.crt ca-chain.crt > fullchain.crt
```

### Step 3: Copy Certificates to Nginx SSL Directory

```sh
sudo cp /home/hlbadmin/Certificates/private.key /etc/nginx/ssl/
sudo cp /home/hlbadmin/Certificates/fullchain.crt /etc/nginx/ssl/
# Or if you don't have a chain, just copy the certificate
sudo cp /home/hlbadmin/Certificates/certificate.crt /etc/nginx/ssl/

# Secure the private key
sudo chmod 600 /etc/nginx/ssl/private.key
sudo chmod 644 /etc/nginx/ssl/fullchain.crt
sudo chown root:root /etc/nginx/ssl/*
```

### Step 4: Configure Nginx for HTTPS with Your Domain

Edit the Nginx configuration:
```sh
sudo nano /etc/nginx/sites-available/default
```

Replace the configuration with (update `hlbmeonline.com` with your actual domain):
```nginx
# Redirect HTTP to HTTPS
server {
    listen 80;
    server_name hlbmeonline.com www.hlbmeonline.com;
    return 301 https://$host$request_uri;
}

# HTTPS Server
server {
    listen 443 ssl http2;
    server_name hlbmeonline.com www.hlbmeonline.com;

    # SSL Certificate Configuration
    ssl_certificate /etc/nginx/ssl/fullchain.crt;
    ssl_certificate_key /etc/nginx/ssl/private.key;

    # SSL Security Settings
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers on;
    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:DHE-RSA-AES128-GCM-SHA256:DHE-RSA-AES256-GCM-SHA384;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;
    ssl_session_tickets off;

    # HSTS (optional but recommended)
    add_header Strict-Transport-Security "max-age=63072000" always;

    # Proxy to FastAPI Application
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /static/ {
        alias /home/hlbadmin/quickbooks/static/;
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    location /uploaded_files/ {
        alias /home/hlbadmin/quickbooks/uploaded_files/;
        internal;
    }
}
```

### Step 5: Test and Reload Nginx

```sh
sudo nginx -t
sudo systemctl reload nginx
```

### Step 6: Configure DNS for Your Domain

To make your application globally accessible with your domain name:

1. **Get your Azure VM's Public IP Address:**
   - In Azure Portal → Your VM → Overview → Public IP address
   - Or run on server: `curl -s ifconfig.me`

2. **Configure DNS Records in your domain registrar (e.g., GoDaddy, Namecheap, Cloudflare):**
   - Add an **A Record**:
     - **Host/Name:** `@` (for root domain) or subdomain name
     - **Value/Points to:** Your VM's public IP (e.g., `20.xxx.xxx.xxx`)
     - **TTL:** 3600 (or default)
   - Add another **A Record** for www:
     - **Host/Name:** `www`
     - **Value/Points to:** Your VM's public IP
     - **TTL:** 3600

3. **Wait for DNS propagation** (can take 5 minutes to 48 hours, usually under 1 hour)

4. **Verify DNS:**
   ```sh
   nslookup hlbmeonline.com
   # or
   dig hlbmeonline.com
   ```

### Step 7: Ensure Azure NSG Allows HTTPS (Port 443)

In Azure Portal:
1. Navigate to your VM → **Networking** → **Network settings**
2. Ensure there's an inbound rule allowing **port 443** (TCP)

### Step 8: Test HTTPS

```sh
# Test from server
curl -k https://localhost/health

# Test with domain (after DNS propagation)
curl https://hlbmeonline.com/health
```

Visit `https://hlbmeonline.com` in your browser.

---

## Troubleshooting

### Service File Errors
- **Error:** "Unit qbautomation.service has a bad unit file setting"
  - **Solution:** Ensure `WorkingDirectory` has a leading slash (absolute path): `/home/hlbadmin/quickbooks`
  - Check that all paths in the service file are absolute paths
  - Run `sudo systemctl daemon-reload` after any changes

### Application Errors
- If you get a 500 error, check Nginx logs: `sudo tail -n 50 /var/log/nginx/error.log`
- If you get a permission denied error, repeat the permission fix in step 8
- If the application is not running, check its status: `sudo systemctl status qbautomation`
- Check application logs: `sudo journalctl -u qbautomation -f`
- Verify the database file exists and has correct permissions

### Network/Firewall Issues
- If you can't access the app from outside:
  - Verify Azure NSG rules allow port 80 (and 443 for HTTPS)
  - Check UFW status: `sudo ufw status`
  - Test locally first: `curl http://127.0.0.1:8000/health`
  - Then test with public IP: `curl http://10.0.0.89/health`

### Static Files Not Loading
- Check Nginx error logs for permission issues
- Verify directory permissions in step 8
- Test Nginx configuration: `sudo nginx -t`

### SSL/Certificate Issues
- **Error: "cannot load certificate"**
  - Verify certificate path is correct: `ls -la /etc/nginx/ssl/`
  - Check file permissions: `sudo chmod 644 /etc/nginx/ssl/*.crt`
  
- **Error: "cannot load private key"**
  - Verify private key exists and is readable by root
  - Check permissions: `sudo chmod 600 /etc/nginx/ssl/private.key`
  
- **Error: "key values mismatch"**
  - The certificate and private key don't match
  - Re-extract both from the PFX file ensuring you use the correct password
  - Verify they match: 
    ```sh
    openssl x509 -noout -modulus -in /etc/nginx/ssl/fullchain.crt | openssl md5
    openssl rsa -noout -modulus -in /etc/nginx/ssl/private.key | openssl md5
    ```
    Both outputs should be identical.

- **Browser shows "Connection not secure" or certificate warning**
  - Ensure the certificate matches your domain name
  - Check if the certificate chain (intermediate certificates) is included
  - Verify certificate hasn't expired: `openssl x509 -enddate -noout -in /etc/nginx/ssl/fullchain.crt`

- **PFX Password Issues**
  - If you forgot the PFX password, you'll need to get a new certificate
  - Use `-passin pass:yourpassword` to provide password non-interactively:
    ```sh
    openssl pkcs12 -in hlbmeonline.pfx -nocerts -out private.key -nodes -passin pass:yourpassword
    ```

---

## Updating the Application

To deploy updates from your local machine:

1. **Upload updated files:**
```sh
# From your local project directory
scp -r * hlbadmin@10.0.0.89:/home/hlbadmin/quickbooks/
```

2. **On the server, restart the service:**
```sh
ssh hlbadmin@10.0.0.89
cd /home/hlbadmin/quickbooks
source venv/bin/activate
pip install -r requirements.txt  # If dependencies changed
sudo systemctl restart qbautomation
sudo systemctl status qbautomation
```

---

## Done!
Your app should now be live at `http://10.0.0.89/`. If you have any issues, check the logs or ask for help.
