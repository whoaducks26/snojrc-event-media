# Hosting on Oracle Cloud (Always Free)

This sets the site up on a free Oracle Cloud server with HTTPS. It takes about 30–60 minutes the first time. You'll click through the Oracle website, then copy and paste a few commands.

Oracle's console changes its layout from time to time. If a button isn't exactly where described, look for the same words nearby.

---

## 0. Push the latest code to GitHub

The server downloads the code from GitHub (`whoaducks26/snojrc-event-media`), so commit and push first:

```powershell
git add -A
git commit -m "Add deployment scripts"
git push
```

## 1. Create an Oracle Cloud account

1. Go to <https://www.oracle.com/cloud/free/> and click **Start for free**.
2. **Home region:** pick the one closest to your users, e.g. **Singapore**. ⚠️ This **cannot be changed later**, and free servers can only be created in your home region.
3. A credit or debit card is needed for identity verification. You won't be charged while you stay within the Always Free limits.
4. **Recommended:** once the account is active, go to **Billing → Upgrade and Manage Payment → Upgrade to Pay As You Go**.
   - Free accounts that aren't upgraded can have idle servers **reclaimed** by Oracle, and a photo site is idle most of the time.
   - After upgrading, Always Free resources stay free.
   - Then set a safety net: **Billing → Budgets → Create Budget** with an amount like US$1 and an email alert. You'll hear about it if anything ever starts costing money.

## 2. Create the server

Go to **☰ Menu → Compute → Instances → Create instance**.

| Setting | What to choose |
|---|---|
| **Name** | `snojrc-photos` |
| **Image** | Click *Change image* → **Canonical Ubuntu 24.04** |
| **Shape** | Click *Change shape* → **Ampere → VM.Standard.A1.Flex**, **2 OCPUs, 12 GB memory** (look for the "Always Free-eligible" label) |
| **Networking** | Leave the defaults (create a new virtual cloud network and public subnet). Make sure **Assign a public IPv4 address** is on. |
| **SSH keys** | **Generate a key pair for me** → click **Save private key**. Keep this file safe: it's the only way to log in to the server. |
| **Boot volume** | Tick **Specify a custom boot volume size** → **150 GB** (the free limit is 200 GB in total) |

Click **Create** and wait until the status turns green (**Running**). On the instance page, copy the **Public IP address**. The examples below use `140.238.12.34`; replace it with yours.

> **"Out of capacity" error?** Free Ampere servers are popular. You can:
> - Try a different *Availability domain*, if your region has more than one.
> - Try again later. Early morning often works.
> - Pick the shape **VM.Standard.E2.1.Micro** instead. It's also free, and usually available, but has only 1 GB of memory. That's enough for this site; the setup script adds extra swap memory automatically.

## 3. Open the web ports in Oracle's firewall

On the instance page, click the **subnet** link (under *Primary VNIC*), then open the subnet's **Security List** (usually *Default Security List for …*). Click **Add Ingress Rules** and add:

| Source CIDR | IP Protocol | Destination port range |
|---|---|---|
| `0.0.0.0/0` | TCP | `80` |
| `0.0.0.0/0` | TCP | `443` |

(You can add both at once with **+ Another Ingress Rule**.)

## 4. Choose the site's web address

- **You have a domain**, e.g. a subdomain of the main website like `photos.snojrc.org`: in that domain's DNS settings, add an **A record** for `photos` pointing to the server's public IP. Ask whoever manages the main website's domain.
- **No domain yet:** use **`140.238.12.34.sslip.io`** (your IP + `.sslip.io`). It's a free service that points to your IP automatically, and HTTPS works with it. You can switch to a real domain later by re-running the setup script with the new name.

## 5. Log in to the server

Move the private key you saved into your SSH folder, then connect from PowerShell:

```powershell
mkdir $HOME\.ssh -Force
move $HOME\Downloads\ssh-key-*.key $HOME\.ssh\snojrc-oracle.key
ssh -i $HOME\.ssh\snojrc-oracle.key ubuntu@140.238.12.34
```

Type `yes` when it asks whether to trust the server.

> **"UNPROTECTED PRIVATE KEY FILE" error?** Run this once, then try `ssh` again:
> ```powershell
> icacls $HOME\.ssh\snojrc-oracle.key /inheritance:r /grant:r "$($env:USERNAME):R"
> ```

## 6. Run the setup script

On the server (the prompt shows `ubuntu@snojrc-photos`), run these two commands. Use your address from step 4:

```bash
curl -fsSLO https://raw.githubusercontent.com/whoaducks26/snojrc-event-media/main/deploy/setup.sh
sudo bash setup.sh 140.238.12.34.sslip.io
```

It installs everything and asks you to **choose the admin password**. It takes about 5 minutes. When it says **Done!**, open the address it prints (e.g. `https://140.238.12.34.sslip.io`). The very first visit can take up to a minute while the HTTPS certificate is created. Then log in with **Admin login** at the bottom of the page.

---

## Everyday tasks

All of these run on the server after logging in (step 5).

**Update the site after changing the code:** push to GitHub from your PC, then on the server run:

```bash
sudo bash /opt/snojrc/deploy/update.sh
```

**Change the admin password:**

```bash
sudo nano /etc/snojrc.env        # edit the ADMIN_PASSWORD= line, then Ctrl+O, Enter, Ctrl+X
sudo systemctl restart snojrc
```

**Back up photos and tags to your PC.** Run this in PowerShell on your PC, not on the server. It copies everything into `D:\snojrc-backup`; change the folder to suit you:

```powershell
scp -i $HOME\.ssh\snojrc-oracle.key -r ubuntu@140.238.12.34:/srv/snojrc/media D:\snojrc-backup
```

Do this before the yearly clear-out, and now and then in case something happens to the server.

**Check how much space is left:**

```bash
df -h /
```

## Where things are on the server

| What | Where |
|---|---|
| Photos and tags (`.tags.db`) | `/srv/snojrc/media` |
| Thumbnails (safe to delete) | `/srv/snojrc/cache` |
| App code | `/opt/snojrc` |
| Password and settings | `/etc/snojrc.env` |

## Troubleshooting

| Problem | What to do |
|---|---|
| Site doesn't load at all | Check step 3 (ingress rules for 80 and 443). Check that the address points to the right IP. |
| "502 Bad Gateway" | The app isn't running. See why with `sudo journalctl -u snojrc -n 50` |
| HTTPS certificate errors | `sudo journalctl -u caddy -n 50`. Usually the domain doesn't point at this server yet, or port 80 is blocked. |
| Server IP changed | Update your domain's A record. With sslip.io, re-run `sudo bash setup.sh <new-ip>.sslip.io` |
| Watch the app's log live | `sudo journalctl -u snojrc -f` (Ctrl+C to stop) |
