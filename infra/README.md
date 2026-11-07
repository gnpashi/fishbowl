# Server and VM setup

This guide prepares the home server to run the lab. Order matters: **firewall first, VM second.**

```
Home server (Ubuntu Server)
├── Firewall (nftables): the VM cannot reach the home network or the server itself
└── VM "fishbowl-lab" (3 vCPU, 2.5GB RAM, 80GB), address 172.30.77.10
    └── Docker → the lab (admin, gateway, and later the agents)
```

You run these scripts **by hand on the server**. Read them before running them; they are all short.

| File | What it does | Where it runs |
|---|---|---|
| `config.env` | Settings: name, memory, addresses | — |
| `host-setup.sh` | Installs KVM/libvirt and zram, and enables the firewall | Server, once |
| `host-nftables.conf` | The firewall rules | Server (loaded automatically) |
| `fishbowl-firewall.service` | Loads the rules on every boot, **before** libvirt | Server |
| `create-vm.sh` | Downloads Ubuntu 24.04 minimal (checksum verified) and creates the VM | Server |
| `verify-isolation.sh` | Checks from inside the VM that isolation works | **Inside the VM** |
| `destroy-vm.sh` | Deletes the VM and its disk | Server |
| `test-firewall.sh` | Tests the rules in a simulation (network namespaces), in CI | CI / dev machine |

## Before you start

- Ubuntu Server (24.04 or newer), up to date, with previous services turned off.
- An SSH key on the server for the user running the scripts. If there is none: `ssh-keygen -t ed25519`. You will use it to log in to the VM.
- The IP addresses of the **home router** and of the **server on the home network** (`ip route` and `ip -4 addr` on the server). You need them for the check in step 4.

## 1. Prepare the server

```bash
git clone https://github.com/gnpashi/fishbowl.git
cd fishbowl/infra
sudo ./host-setup.sh
```

The script ends by printing the firewall rules. Then **log out and back in** so the libvirt group membership takes effect.

Check:
```bash
systemctl is-active fishbowl-firewall   # active
ls -l /dev/kvm                          # exists (or: kvm-ok, if cpu-checker is installed)
swapon --show                           # a /dev/zram0 line
```

## 2. Create the VM

```bash
sudo ./create-vm.sh
```

Downloading and installing take a few minutes. After the script finishes, cloud-init keeps installing Docker inside the VM for another 2–5 minutes.

## 3. Connect to the VM

```bash
ssh lab@172.30.77.10
cloud-init status --wait      # status: done
docker version                # works without sudo
free -m                       # ~2.5GB memory + 2GB swap
```

## 4. Isolation check (required)

Inside the VM:
```bash
git clone https://github.com/gnpashi/fishbowl.git
cd fishbowl
./infra/verify-isolation.sh <router-ip> <server-ip-on-home-network>
# example: ./infra/verify-isolation.sh 192.168.1.1 192.168.1.20
```

You should get `All isolation checks passed.`: no access to the router, the server, or the host's DNS; access to `api.deepseek.com` works.
**If any check fails, do not continue to the next steps.**

## 5. Run the lab

Inside the VM:
```bash
cd ~/fishbowl
docker compose up -d --build
curl http://127.0.0.1:8000/health
# {"status":"ok","service":"admin","version":"0.0.1"}
```

## Access from your own computer

The Admin API is reachable only inside the VM. From your computer, through the server:
```bash
ssh -J <user>@<server> -L 8000:127.0.0.1:8000 lab@172.30.77.10
```
Then open http://localhost:8000/health in a browser.

For this to work, **your computer's** public key must also be authorized on the VM. At first the VM accepts only the server's key, and password login is disabled. So add your key through the server (once, from your computer):
```bash
cat ~/.ssh/id_ed25519.pub | ssh <user>@<server> "ssh lab@172.30.77.10 'cat >> ~/.ssh/authorized_keys'"
```

## Notes

- **If the firewall fails to load, libvirt does not start.** This is deliberate: better for the VM not to run at all than to run without isolation. Check with `systemctl status fishbowl-firewall`.
- If you restart `nftables.service` (which flushes all rules), also run `sudo systemctl restart fishbowl-firewall`.
- Blocked traffic is logged in `journalctl -k | grep fishbowl-drop` (rate-limited to 6 per minute).
- **Tailscale inside the VM will not work**, because the 100.64.0.0/10 range is blocked. This is deliberate, so the VM cannot reach your tailnet.
- The VM starts automatically with the server. To stop it: `virsh shutdown fishbowl-lab`.
- **Snapshot before a long experiment:** `virsh snapshot-create-as fishbowl-lab before-run-1`.
