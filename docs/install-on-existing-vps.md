# Installing Fishbowl on an existing VPS: instructions for the agent on that machine

> **Superseded (Nov 18, 2026).** For a VPS that already runs other things, the lab is now
> installed as a *control server* that runs no agents (they run on cloud workers):
> `infra/control-setup.sh`, described in `infra/README.md` ("A control server with cloud
> workers"). It changes nothing on the machine but its own account and `.env`. The survey
> below is still a good first look at a machine; the install steps after it are for a VPS
> that will run agents itself.

You are an AI agent with a shell on a VPS. Its owner wants **Fishbowl**, a lab for
controlled experiments with AI agents, installed here. This file tells you how to do that.
Read all of it before running anything.

## What Fishbowl is, and what this machine will become

Fishbowl runs AI agents in Docker containers and records everything they do. It has these
parts:

- **The Admin API and the web UI.** They listen on `127.0.0.1:8000` only, and are reached
  through Tailscale, never from the internet.
- **The gateway.** It is the agents' only way out: it calls the model provider, holds the
  model API key, and enforces budgets.
- **A SQLite database.** It holds every event of every run.

Today the agents also run on the same machine as the lab. The next stage of the project
(stage 11 in `PLAN.md`) makes this VPS the **control server**. The agents will then run
on cloud machines that the lab creates for each experiment and deletes afterwards. Install
it so it keeps working when that comes. Nothing extra is needed for that now.

The repository is `gnpashi/fishbowl` on GitHub. The scripts you will use are in `infra/`:

| Script | What it does |
|---|---|
| `vps-setup.sh` | Sets up the machine: Docker, the firewall, the account that runs the lab. |
| `deploy-vps.sh` | Copies the code from another machine and builds it. |
| `vps-check.sh` | Proves the firewall works on real traffic. |
| `vps-ui.sh` | Publishes the UI over Tailscale. |

`infra/README.md` has the full background.

## Rules

1. **This VPS already runs other things. Do not break them.** `vps-setup.sh` was written
   for a VPS that runs nothing else. Run step 1 (the survey) first, and stop where this file
   tells you to stop.
2. **Never expose the Admin API.** Port 8000 stays on 127.0.0.1. Never open it in a
   firewall, never put a reverse proxy in front of it, never use `tailscale funnel`. It can
   start runs that cost money.
3. **Keys are not yours to handle.**
   - The owner sets the model API key in the lab's UI (Settings) themselves.
   - Do not ask for it, do not put it in a file, and do not read `~fishbowl/fishbowl/.env`
     or anything under the lab's data volume (`fishbowl-data`).
   - Never print secrets in your output.
4. **The firewall step needs the owner.** `vps-setup.sh` applies the firewall, then waits
   for a **second SSH session from outside** to prove that SSH still works. You cannot prove
   that from inside the machine. Do not use `--yes` to skip the question. Ask the owner to
   be there for step 4.
5. **Ask, do not guess.** When this file says *stop and ask*, write down what you found and
   what you need, and wait for the owner.
6. **Keep a log.**
   - Write what you ran and what it printed to `~/fishbowl-install-log.md`.
   - Leave out secrets, and leave out any command output that contains them.
   - The owner will pass it on to the lab's developer.

## Step 1: the survey (read only, change nothing)

Run these commands. Write the results into `~/fishbowl-install-log.md` under "Survey".

```bash
. /etc/os-release; echo "$PRETTY_NAME"; uname -r
systemd-detect-virt
nproc; free -g; df -h / /var/lib
sudo ss -tulpn                       # what listens, on which ports and addresses
command -v docker && docker version --format '{{.Server.Version}}' && docker info --format '{{.Driver}} {{.DockerRootDir}}' && docker ps --format '{{.Names}}\t{{.Image}}\t{{.Ports}}' && cat /etc/docker/daemon.json 2>/dev/null
dpkg -l | grep -E 'docker|containerd' | awk '{print $2, $3}'
sudo nft list ruleset | head -100
sudo ufw status verbose 2>/dev/null; sudo iptables -S 2>/dev/null | head -40
command -v tailscale && tailscale status 2>/dev/null | head -5
findmnt -n -o FSTYPE,OPTIONS /var/lib/docker 2>/dev/null
ip -br addr; ip route
id fishbowl 2>/dev/null; ls -d /home/fishbowl/fishbowl 2>/dev/null
```

Then answer these questions in the log:

1. **The OS.** Is it Ubuntu 24.04? The scripts are tested only there.
2. **The machine type.** Is it a KVM VM? If `systemd-detect-virt` says `lxc`, `openvz`
   or a container, **stop**. Fishbowl cannot isolate agents there.
3. **Size.** CPUs, RAM and free disk. For the next 2–3 months, at least 2 GB RAM and 30 GB
   free disk are needed.
4. **Services.** Which services listen on public addresses (not 127.0.0.1)? List their
   ports, for example 80 and 443 for a website. These must stay open.
5. **Docker.**
   - Is Docker already installed? Which package: `docker.io` from Ubuntu, or `docker-ce`
     from Docker's own repository?
   - Which containers run?
   - What is in `/etc/docker/daemon.json`?
6. **Firewall.** Is one active (ufw, nftables, iptables rules, the provider's cloud
   firewall)?
7. **Tailscale.** Is it installed and signed in?
8. **Ports 8000 and 8080.** Are they already in use by something else?

## Step 2: choose the path

**Path A: a clean machine.** Use it only when all of these are true:
- there is no Docker, or Docker runs no containers;
- no firewall other than the provider's;
- nothing listens publicly except SSH, plus maybe services whose ports you list for the
  firewall in step 4.

Then `vps-setup.sh` can run as it is. Continue with step 3.

**Path B: the VPS is shared.** If any of the conditions below is true, **stop and ask the
owner**. Show them your survey and the choice each one needs:

- **Docker already runs containers.**
  - `vps-setup.sh` moves Docker's data to an XFS disk image, which is how the lab caps each
    agent's disk. It moves the old `/var/lib/docker` aside, which **stops every existing
    container**. Their images and volumes would have to be moved back or recreated.
  - It also rewrites `/etc/docker/daemon.json` (the storage driver and the address pool),
    and restarts Docker.
  - The owner chooses one of:
    1. Accept a maintenance window. You migrate the existing containers and then run the
       setup.
    2. Wait for stage 11. As a control server only, with no agents running here, the lab
       needs no disk caps. The developer can then make a setup that leaves Docker alone.
    3. Use a different VPS for Fishbowl.
- **Docker is `docker-ce`**, not Ubuntu's `docker.io`. The script installs `docker.io`
  and `docker-compose-v2`, which would conflict. Do not run it. Report this.
- **Another firewall is active** (ufw or custom rules). The lab's firewall is a separate
  nftables table, and it does not remove other rules. But its input chain drops everything
  that is not SSH, Tailscale or a port you list (`--allow-tcp`, `--allow-udp`). It drops
  first, so another firewall's allow rule does not help. Report the rules you found, and
  the ports you would pass to `--allow-tcp` and `--allow-udp`.
- **Ports 8000 or 8080 are in use.** The lab needs 8000 on 127.0.0.1. The gateway's 8080
  is inside Docker's network only, but report it anyway.

## Step 3: get the code (as root)

The lab runs as the account `fishbowl`, which `vps-setup.sh` creates. First, get a copy of
the repository's `infra/` folder onto the machine. Use either of these:

- **If this machine can read the repository:**
  ```bash
  sudo git clone https://github.com/gnpashi/fishbowl.git /root/fishbowl-src
  ```
- **If it cannot** (the repository is private and there is no key here): ask the owner.
  The usual way is to run `./infra/deploy-vps.sh fishbowl@<this VPS>` from the owner's
  computer after step 4. In that case only `infra/` is needed here now; the owner can copy
  it with `scp -r`.

## Step 4: set the machine up (as root, with the owner present for the firewall)

Show the owner the dry run first. It changes nothing:

```bash
cd /root/fishbowl-src && sudo ./infra/vps-setup.sh --dry-run --with-tailscale --allow-tcp <ports from the survey, e.g. 80,443>
```

Leave out `--allow-tcp` if no public TCP service other than SSH must stay reachable. Add
`--allow-udp` for UDP services, for example `--allow-udp 51820` for an existing WireGuard.

After the owner agrees with the dry run, run the real setup **with the owner ready to open
a second SSH session**:

```bash
cd /root/fishbowl-src && sudo ./infra/vps-setup.sh --with-tailscale --allow-tcp <the same ports>
```

When it asks *"Did the second ssh session connect?"*:

- answer `yes` only after the owner confirms that a **new** SSH session from their own
  computer connected;
- if it did not connect, answer anything else. The firewall then removes itself after 2
  minutes.

Afterwards, check that every service from the survey still answers, from outside if
possible. Write the results in the log.

## Step 5: build and start the lab (as the account `fishbowl`)

**If the owner deploys from their computer**, they run:

```bash
./infra/deploy-vps.sh fishbowl@<this VPS>
```

**If you cloned the repository here**, do on the machine what `deploy-vps.sh` does:

```bash
sudo -u fishbowl bash -c 'git clone https://github.com/gnpashi/fishbowl.git ~/fishbowl 2>/dev/null || git -C ~/fishbowl pull'
```

```bash
sudo -u fishbowl bash -c 'cd ~/fishbowl && umask 077 && touch .env && { grep -q "^DOCKER_GID=" .env || echo "DOCKER_GID=$(getent group docker | cut -d: -f3)" >> .env; } && docker build -q -t fishbowl-lab:dev . && docker compose up -d && docker build -q -t fishbowl-agent:dev agent/'
```

Then run the sandbox escape check. **It must end with every check passing:**

```bash
sudo -u fishbowl bash -c 'cd ~/fishbowl && docker compose exec -T admin python -m lab.tools.escape_check'
```

Then prove the firewall on real traffic:

```bash
cd /home/fishbowl/fishbowl && sudo ./infra/vps-check.sh
```

If any check fails, **stop and report**. Copy the full output into the log; do not try
workarounds.

## Step 6: the UI over Tailscale

If Tailscale is not signed in yet, the owner must sign in, so give them the link that this
prints:

```bash
sudo tailscale up
```

Then publish the UI to the owner's tailnet:

```bash
cd /home/fishbowl/fishbowl && sudo ./infra/vps-ui.sh
```

It prints the address (`https://<name>.<tailnet>.ts.net/ui/`). Give it to the owner. If
the browser reports no certificate, run it again with `--http`.

## Step 7: hand over

Tell the owner:

1. The UI's address.
2. To open Settings in the UI and set the model API key there. Use a key made for the lab
   only, with a small balance.
3. What changed on the machine:
   - the `fishbowl` account;
   - Docker's disk (`/var/lib/fishbowl/docker.img`) and `/etc/docker/daemon.json`;
   - the firewall (`/etc/fishbowl/vps-nftables.conf` and the
     `fishbowl-vps-firewall.service` unit) and the ports it keeps open;
   - Tailscale serve.

Also tell them where `~/fishbowl-install-log.md` is.

**Not part of this job:**
- running experiments;
- changing the lab's code or its `providers.yaml`;
- installing anything for stage 11 (cloud workers). That comes later, with its own
  instructions.

## Undo, if needed

- **Firewall:**
  ```bash
  sudo systemctl disable --now fishbowl-vps-firewall && sudo nft delete table inet fishbowl_vps
  ```
- **The lab:**
  ```bash
  sudo -u fishbowl bash -c 'cd ~/fishbowl && docker compose down'
  ```
  This leaves the data volume.
- **UI publishing:**
  ```bash
  sudo /home/fishbowl/fishbowl/infra/vps-ui.sh --remove
  ```
- **Docker's old data** (if there was any) is in `/var/lib/docker.before-fishbowl-<date>`.
  It was moved, not deleted.
