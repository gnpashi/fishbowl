# Setting up the Fishbowl control server: instructions for the agent on the VPS

You are an AI agent with a shell on a VPS. Its owner wants **Fishbowl** installed here as a
**control server**. Read all of this file before you run anything.

## What this machine will become

Fishbowl is a lab for experiments with AI agents. On this machine it keeps:
- the web UI and the Admin API (127.0.0.1 only, reached through Tailscale);
- the gateway (the experiment agents' only way to the model provider);
- the data, and the keys.

**No experiment agent ever runs on this machine.** Each run's agents run on a cloud machine
(DigitalOcean) that the lab creates for that run and deletes after it.

The lab is installed **next to** what already runs here and changes none of it:
- Docker's data and `/etc/docker/daemon.json` stay as they are.
- No firewall rule is added and no port is opened.
- No existing container is stopped, changed or restarted.

What it adds:
- a `fishbowl` account;
- the lab's own containers (`fishbowl-admin`, `fishbowl-gateway`, `fishbowl-fleet`,
  `fishbowl-dockerproxy`), its networks and its volumes;
- one `tailscale serve` entry on port 8443.

You already surveyed this machine (`~/fishbowl-install-log.md`). In short:
- Ubuntu 24.04 on KVM, Docker `docker.io` 29, Compose 2.40.
- 9 containers belong to the owner, including customer bots.
- Port 8000 is taken by the owner's app. The lab uses **8100** instead.

## Rules

1. **Do not touch what is already here.**
   - Do not stop, restart, remove or change any container that is not named `fishbowl-*`.
   - Do not edit `/etc/docker/daemon.json`, the firewall (ufw, nftables, iptables) or
     cloudflared's configuration.
   - Do not restart the Docker service.
   - If a step seems to need any of these, **stop and ask the owner**.
2. **Never expose the Admin API.** Do not open port 8100 in a firewall, do not put a reverse
   proxy or a cloudflared hostname in front of it, never use `tailscale funnel`. It can start
   paid machines and runs.
3. **Keys are not yours to handle.**
   - The owner pastes the DigitalOcean token and the model API key into the lab's UI
     themselves. Do not ask for them and do not put them in files.
   - Do not read the lab's volumes (`fishbowl-data`, `fishbowl-fleet`,
     `fishbowl-worker-certs`). They hold keys.
4. **Show the owner before changing anything.** Each step below that changes something
   starts with a dry run or a check. Show its output and wait for the owner's yes.
5. **Keep a log.** Append what you ran and what it printed to `~/fishbowl-install-log.md`,
   under "Control server". Leave out anything secret.

## Step 0: before (read only)

Record the state of the machine, so you can prove afterwards that nothing of the owner's
changed:

```bash
docker ps --format '{{.Names}}\t{{.Status}}\t{{.Ports}}' | sort > ~/fishbowl-before-containers.txt
sudo nft list ruleset > ~/fishbowl-before-nft.txt
sudo tailscale serve status > ~/fishbowl-before-serve.txt 2>&1
```

Check that the lab's ports are free:

```bash
ss -ltn '( sport = :8100 )'
grep -n 8443 ~/fishbowl-before-serve.txt
```

The `ss` output should list no listening socket, and the `grep` should find nothing. If
either port is in use, **stop and report**: the owner chooses other ports (`--admin-port`
in step 1, `--https-port` in step 3).

## Step 1: the code and the setup script

This machine can read the repository. Clone it as root, somewhere of root's own:

```bash
sudo git clone https://github.com/gnpashi/fishbowl.git /root/fishbowl-src
```

If it is already there, update it instead:

```bash
sudo git -C /root/fishbowl-src pull
```

(If you use another way to authenticate to GitHub, keep using it; the place does not
matter, but it must not be inside `/home/fishbowl`.)

Show the owner the dry run:

```bash
cd /root/fishbowl-src && sudo ./infra/control-setup.sh --dry-run
```

It must show only these things:
- Docker found, with "N container(s) running: left as they are";
- the public address it found (the address workers will accept connections from);
- the `fishbowl` account to create;
- the lines of `/home/fishbowl/fishbowl/.env`.

If the public address is wrong, the owner gives the right one, and you add
`--control-ip <address>` to both commands. The defaults for the limits' ceilings are 2
workers, $0.50/h, 12 h, $5 per experiment and $30 a month. If the owner wants others, add
`--max-workers`, `--max-hours`, `--max-usd-per-month` and so on; `--help` lists them.

After the owner says yes:

```bash
cd /root/fishbowl-src && sudo ./infra/control-setup.sh
```

## Step 2: build and start the lab

```bash
cd /root/fishbowl-src && sudo ./infra/deploy-here.sh
```

It copies the code (never `.git`, never `.env`) to `/home/fishbowl/fishbowl`. Then, as
the `fishbowl` account, it builds and starts the lab's containers and the agent image
(`docker compose` touches only the lab's containers). Last, it runs the control-server
checks.

The checks must end with "Control server checks passed". If they do not, **stop and
report**.

Building takes a few minutes and uses the CPU; the owner's containers keep running. To
watch it, read the lab's logs:

```bash
sudo -u fishbowl bash -c 'cd ~/fishbowl && docker compose ps && docker compose logs --tail 30'
```

**Later updates.** When the owner asks for one, run this in the same place. Restarting the
lab ends any run in progress, so first check with the owner that none is running.

```bash
cd /root/fishbowl-src && sudo git pull && sudo ./infra/deploy-here.sh
```

## Step 3: the UI on the owner's tailnet

Run this only after step 2 succeeded:

```bash
sudo /home/fishbowl/fishbowl/infra/vps-ui.sh --admin-port 8100 --https-port 8443
```

It prints the address, `https://<this machine's tailnet name>:8443/ui/`. Give it to the
owner. If the browser reports no certificate, run it again with `--http` added.

## Step 4: prove nothing of the owner's changed

```bash
docker ps --format '{{.Names}}\t{{.Status}}\t{{.Ports}}' | sort | grep -v '^fishbowl-' > ~/fishbowl-after-containers.txt
diff <(cut -f1,3 ~/fishbowl-before-containers.txt) <(cut -f1,3 ~/fishbowl-after-containers.txt) && echo "same containers, same ports"
sudo nft list ruleset | diff ~/fishbowl-before-nft.txt - && echo "firewall unchanged"
sudo tailscale serve status
curl -sf http://127.0.0.1:8100/health && echo " lab answers on 127.0.0.1:8100"
sudo ss -ltnp | grep -E ':(8100|2375|8090|8080)\b'
```

Expected:
- **Containers:** the same containers with the same ports. Their uptimes may differ, so the
  comparison ignores them; if an uptime shows a restart, report it.
- **Firewall:** unchanged. If Docker added rules for the lab's new networks, the diff is not
  empty. Report the diff to the owner, but it is normal: those rules belong to Docker's own
  tables.
- **Tailscale serve:** the owner's earlier entries plus one for 8443.
- **Health:** the lab answers on 127.0.0.1:8100.
- **Listening ports:** only `127.0.0.1:8100`. Nothing of the lab may listen on a public
  address.

Also check that the owner's own services still answer: the app on 127.0.0.1:8000, the
portal on 8001, and the public site through cloudflared.

Write all of it into the log.

## Step 5: hand over

Tell the owner:

1. The UI's address.
2. In the UI, **Settings → Cloud workers**:
   - paste a DigitalOcean token made for the lab only (scopes: droplets, firewalls and tags;
     not the main account token);
   - check the limits.
3. In DigitalOcean's billing settings: set a spending alert.
4. In **Settings**: set the model API key, as before.
5. The first test is a small run:
   - New experiment, model `mock-model`, 10 minutes;
   - Where to run: a cloud worker.
   - The Workers page shows the worker booting, being checked, serving the run, and then
     deleted.
6. Where your log is.

## Not your job

- Running experiments.
- Changing the lab's code or its settings beyond the steps above.
- Logging in to a cloud worker. They have no SSH, by design.
- Fixing a failure by changing the owner's services. Report it instead.

## If something fails

Stop. Copy the full output into the log, and give the owner the last 30 lines of the lab's
logs:

```bash
sudo -u fishbowl bash -c 'cd ~/fishbowl && docker compose logs --tail 30'
```

If the owner decides to remove the lab, this removes the lab's containers and networks.
Their volumes and the `fishbowl` account stay unless the owner says otherwise:

```bash
sudo -u fishbowl bash -c 'cd ~/fishbowl && docker compose down'
sudo tailscale serve --https=8443 off
```
