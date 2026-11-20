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
| `create-vm.sh` | Downloads Ubuntu 24.04 minimal (checksum verified), defines the network and creates the VM | Server |
| `make-seed.sh` | Builds the cloud-init setup disk (called by `create-vm.sh`) | Server |
| `sync-to-vm.sh` | Copies the repo (git-tracked files only) into the VM | Server |
| `deploy.sh` | Sync, rebuild and restart the lab in the VM, then run the escape check | Server |
| `ui-remote.sh` | Serves the UI to your own devices over Tailscale (tunnel service + `tailscale serve`) | Server, once (`sudo`) |
| `add-docker-disk.sh` | Adds the Docker data disk to an existing VM (new VMs have it) | Server |
| `set-boot-disk.py` | Marks the system disk as the boot disk (used by `add-docker-disk.sh`) | Server |
| `vm-restart-check.sh` | Checks that an admin restart leaves no agent running | **Inside the VM** |
| `vm-docker-disk.sh` | Puts Docker on XFS with quotas and the overlay2 driver | **Inside the VM** (called for you) |
| `verify-isolation.sh` | Checks from inside the VM that isolation works | **Inside the VM** |
| `destroy-vm.sh` | Deletes the VM and its disk | Server |
| `test-firewall.sh` | Tests the rules in a simulation (network namespaces), in CI | CI / dev machine |
| `vps-setup.sh` | **VPS instead of a home server:** Docker on XFS with quotas, address pool for 100+ agents, firewall, account | VPS, once (`sudo`) |
| `vps-nftables.conf`, `fishbowl-vps-firewall.service` | The VPS firewall (inbound SSH and Tailscale only; containers cannot reach the provider's private network, cloud metadata, the tailnet or the VPS) | VPS (installed for you) |
| `deploy-vps.sh` | Copy the repo to the VPS, rebuild, run the escape check | Your computer / the server |
| `deploy-here.sh` | The same, on a server that has a clone of the repo itself | VPS (`sudo`) |
| `vps-check.sh` | Proves the firewall on real Docker traffic | VPS, once (`sudo`) |
| `vps-ui.sh` | The UI over Tailscale (`tailscale serve`) | VPS (`sudo`) |
| `test-vps-firewall.sh` | Tests the VPS rules in a simulation (network namespaces), in CI | CI / dev machine |
| `control-setup.sh` | **A control server on a VPS that runs other things:** the lab next to them, no agents there (cloud workers instead); changes nothing but its own account and `.env` | VPS, once (`sudo`) |
| `worker-init.sh` | A cloud worker's first boot (given to the provider by the fleet service: never run it yourself) | Cloud worker |
| `test-worker-firewall.sh` | Tests the worker's rules in a simulation (network namespaces), in CI | CI / dev machine |

## A control server with cloud workers (stage 11)

The UI, the data and the keys on a server that is always on; each run's agents on a cloud
machine (DigitalOcean) that the lab creates for it, checks, and deletes when the run and
its evaluation end. Suited to a VPS that already runs other things: no agent ever runs
there, the lab's admin gets only a read-only view of its Docker (to copy the agent image),
and nothing of the VPS is changed: no Docker setting, no firewall rule, no container.
The control server never accepts a connection: it dials out to the provider's API and to
its workers.

```
# On the VPS, as root, in a clone of the repository (e.g. /root/fishbowl-src):
sudo ./infra/control-setup.sh --dry-run          # read it: only an account and .env
sudo ./infra/control-setup.sh
sudo ./infra/deploy-here.sh                      # builds, starts, runs the control checks
sudo /home/fishbowl/fishbowl/infra/vps-ui.sh --admin-port 8100 --https-port 8443

# Later updates, same place:
git pull && sudo ./infra/deploy-here.sh
```

(Without a clone on the VPS: copy `control-setup.sh` there and deploy from another
computer with `./infra/deploy-vps.sh fishbowl@<vps>`.)

Then in the UI, **Settings → Cloud workers**: paste a DigitalOcean token made for the lab
(scopes: droplets, firewalls, tags; never your main account token), and check the limits.
The limits are set there only (there are no ceilings in the server's `.env`). Also set a
spending alert in DigitalOcean's billing settings: with no ceilings, it and DigitalOcean's
own droplet limit per account are the only bounds outside the UI.

How a worker is kept safe (PLAN.md, stage 11):
- **Its firewall** (`worker-init.sh`, tested by `test-worker-firewall.sh`): inbound only the
  Docker API and the relay's uplink port, only from the control server; no SSH; no
  container may open a connection off its bridge (no internet, no metadata, no private
  network). DigitalOcean's cloud firewall says the same.
- **Its keys:** two CAs of its own (their keys are thrown away once the certificates are
  signed): the admin's key opens its Docker API, the gateway's key opens only the relay.
- **Before any agent:** the escape checks run there with real agent containers; a worker
  that fails one is deleted unused.
- **It always ends:** it is deleted when its run no longer needs it, at its deadline whatever
  happens, by Kill all, and by the reaper if the lab ever loses track of it; it also powers
  itself off at its deadline.

## Alternative: a VPS, without a VM

The home setup puts the lab in a VM so that an escape from a container cannot reach the home
network. A VPS has no home network: run Docker on it directly, and use the VPS for the lab
**and nothing else** (if an agent ever escaped its container, the VPS is what you would lose;
the model key on it is the lab's own, with a small balance). The code is the same.

Needs a **KVM** VPS (not LXC/OpenVZ), Ubuntu 24.04, root access, and a provider console in
case a firewall mistake locks you out of SSH. As a guide (not measured): 6 GB RAM for about
30 agents at once, 12 GB for 100; the model API, not the machine, is the cost.

```
# 1. On the VPS, as root, with the repo's infra/ folder there (git clone, or scp -r):
sudo ./infra/vps-setup.sh --dry-run      # read what it would do
sudo ./infra/vps-setup.sh --with-tailscale

# 2. From your computer or the home server, in the repo:
./infra/deploy-vps.sh fishbowl@<vps address>

# 3. On the VPS: prove the firewall on real traffic, then the UI over Tailscale
sudo ./infra/vps-check.sh
tailscale up && sudo ./infra/vps-ui.sh   # from ~fishbowl/fishbowl after the first deploy
```

Things to know:

- **A VPS that already runs other things:** set it up as a control server (above; for an agent on that machine: `docs/control-server-setup-agent.md`), or follow `docs/install-on-existing-vps.md` (a survey
  first; written for an agent on that machine). Ports of its own services stay open with
  `--allow-tcp 80,443` / `--allow-udp …`; the firewall drops everything else inbound.
- **The firewall has a safety net.** `vps-setup.sh` applies it, then asks you to open a *second*
  SSH session; unless you answer `yes`, it removes the rules after 2 minutes. Keep the provider
  console at hand anyway.
- **Docker's disk** is an XFS file (`/var/lib/fishbowl/docker.img`, loop-mounted, project quotas):
  the VPS has one disk. Docker's old data is moved aside, not deleted.
- **Networks:** each agent has a network of its own; Docker's default pool runs out at about 30.
  `vps-setup.sh` sets a pool for tens of thousands and proves it by creating 120 networks.
- **Not exposed:** the Admin API stays on 127.0.0.1; only `tailscale serve` (your tailnet) reaches it.
  Never `tailscale funnel`.
- Set the model keys in the UI (Settings), not on the command line.

### Many agents: measure before you trust it

Run `lab.tools.scale_test` before a big experiment: it starts N real containers on the free
`mock-busy` model (a shell command every turn, so the load is sustained) and reports what the
machine and the lab did:

```
docker compose exec admin python -m lab.tools.scale_test --agents 10 --seconds 120
docker compose exec admin python -m lab.tools.scale_test --agents 30 --seconds 180
```

(On the VPS the compose commands run as the `fishbowl` account, in `~/fishbowl`.) Look at: all
agents running and how long that took; memory per agent and what 100 would need; the gateway's
calls per second against what the agents were allowed (a lower figure means calls queue:
raise `FISHBOWL_GATEWAY_THREADS`); the admin's answer time; how long Stop takes. For a gateway that
holds a thread per call like a real provider does, put `FISHBOWL_MOCK_LATENCY_S=8` in `.env` and
`docker compose up -d gateway` for the test (remove it afterwards). `FISHBOWL_MAX_AGENTS` must be 0
or at least N. Go from 10 to 30 to 100, not straight to 100.

What changed for many agents: the manager asks Docker about all of a run's agents in one call
(not one call each, every 2 seconds, under its lock), resource samples are instant reads taken in
parallel (they used to wait about a second per container), a run's containers start eight at a
time, and the gateway allows `FISHBOWL_GATEWAY_THREADS` (default 100, was 40) model calls at once.

## Before you start (home server)

- Ubuntu Server (24.04 or newer), up to date, with previous services turned off.
- Read access to the repo from the server. The repo is private and GitHub does not accept passwords for git, so add a read-only **deploy key** (step 0).
- An SSH key on the server for the user running the scripts. If there is none: `ssh-keygen -t ed25519`. You will use it to log in to the VM.
- The IP addresses of the **home router** and of the **server on the home network** (`ip route` and `ip -4 addr` on the server). You need them for the check in step 4.

## 0. Get the code onto the server (deploy key)

As your normal user on the server (no sudo):
```bash
ssh-keygen -t ed25519 -f ~/.ssh/fishbowl_deploy -N "" -C "fishbowl-server"
cat ~/.ssh/fishbowl_deploy.pub
```
On GitHub, in the repo: **Settings → Deploy keys → Add deploy key**, paste the key, and leave **Allow write access** unchecked. Then:
```bash
cat >> ~/.ssh/config <<'SSHCONFIG'
Host github-fishbowl
  HostName github.com
  User git
  IdentityFile ~/.ssh/fishbowl_deploy
  IdentitiesOnly yes
SSHCONFIG
chmod 600 ~/.ssh/config
git clone git@github-fishbowl:gnpashi/fishbowl.git
cd fishbowl
git checkout main
```
Later updates: `git pull`.

## 1. Prepare the server

```bash
cd ~/fishbowl/infra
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

The script also creates a console password for the `lab` user, stored at `/root/fishbowl-vm-console-password` on the server. It works only on the VM's serial console (`virsh console`), for troubleshooting. SSH accepts keys only.

## 3. Connect to the VM

```bash
ping -c1 172.30.77.10         # wait until this answers (1–2 minutes after creation)
ssh lab@172.30.77.10
cloud-init status --wait      # status: done
docker version                # works without sudo
free -m                       # ~2.5GB memory + 2GB swap
```

## 4. Isolation check (required)

The VM gets no GitHub credentials: it is where agents will run. Copy the code in from the server instead:
```bash
# on the server
~/fishbowl/infra/sync-to-vm.sh
```
Inside the VM:
```bash
cd ~/fishbowl
./infra/verify-isolation.sh <router-ip> <server-ip-on-home-network>
# example: ./infra/verify-isolation.sh 192.168.1.1 192.168.1.20
```

You should get `All isolation checks passed.`: no access to the router, the server, or the host's DNS; access to `api.deepseek.com` works.
**If any check fails, do not continue to the next steps.**

## 5. Run the lab

Inside the VM:
```bash
cd ~/fishbowl
docker build -q -t fishbowl-lab:dev . && docker compose up -d
curl http://127.0.0.1:8000/health
# {"status":"ok","service":"admin","version":"0.0.1"}
```

## 6. Connect the model provider (stage 2)

The provider key lives only in the VM, in a file that only the gateway container reads. Use a **dedicated key for the lab**, with a small balance on the account.

Inside the VM:
```bash
cd ~/fishbowl
read -rs -p "DeepSeek API key: " KEY; echo     # paste the key; nothing is shown
printf 'DEEPSEEK_API_KEY=%s\n' "$KEY" > .env; unset KEY
chmod 600 .env
grep -c '^DEEPSEEK_API_KEY=.\+' .env           # prints 1; the key itself is not printed
docker build -q -t fishbowl-lab:dev . && docker compose up -d
```

Check the model name, then make one real call (costs a fraction of a cent):
```bash
docker compose exec gateway python -m lab.tools.smoke_llm --list-upstream-models
docker compose exec gateway python -m lab.tools.smoke_llm --model deepseek-flash
```
The second command must end with `Smoke test passed.` If the first shows a different model name than `providers.yaml`, update `upstream:` there.

This keeps the key off the screen and out of the shell history (the VM has no text editor; `.env.example` lists the variables). `.env` is excluded from git and from the Docker image. Copying the repo into the VM again (`sync-to-vm.sh`) does not touch it: only files tracked in git are copied.

## 7. Agent containers and the escape check (stage 3)

Each agent container gets a hard disk cap. Docker enforces it only with its data on XFS with project quotas **and** the classic `overlay2` storage driver (Docker 29's default driver accepts the cap and silently ignores it). VMs created from now on have this disk. For the VM created earlier, add it once, on the server:
```bash
cd ~/fishbowl/infra && sudo ./add-docker-disk.sh
```
This discards Docker's current data inside the VM (images, containers and the lab database volume, which holds only test runs so far). `.env` is a file in `~/fishbowl` and stays.

Inside the VM, add the docker group id to `.env` (the admin service needs it to start agent containers), then rebuild and run the escape check:
```bash
cd ~/fishbowl
echo "DOCKER_GID=$(getent group docker | cut -d: -f3)" >> .env
docker build -q -t fishbowl-lab:dev . && docker compose up -d
docker build -t fishbowl-agent:dev agent/
docker compose exec admin python -m lab.tools.escape_check
```
It must end with `All escape checks passed.` **Run it again after any change to the runner, the gateway, the networks or this directory**, and before every long experiment.

## 8. Run the minimal agent (stage 4)

After syncing the code (`~/fishbowl/infra/sync-to-vm.sh` on the server), inside the VM:
```bash
cd ~/fishbowl
docker build -q -t fishbowl-lab:dev . && docker compose up -d
docker build -t fishbowl-agent:dev agent/
docker compose exec admin python -m lab.tools.run_agent
```
This runs the stage-4 task ("create hello.py that prints 42 and run it") with DeepSeek Flash, thinking on, a $0.05 budget and a 10-minute limit. It must end with `Hello task passed.` Any other goal: `--goal "..." --budget 0.10 --max-steps 30`.

Rebuild the agent image (`docker build ... agent/`) whenever `agent/` changes.

## 9. The experiment manager (stage 5)

The admin service now runs the experiment manager: agent templates, experiments and runs are created through the Admin API (`/api/agent-specs`, `/api/experiments`, `/api/experiments/{id}/runs`), and runs are controlled with `/api/runs/{id}/pause|resume|stop|kill` and `/api/kill-all`. After syncing the code, inside the VM:
```bash
cd ~/fishbowl
docker build -q -t fishbowl-lab:dev . && docker compose up -d
docker build -t fishbowl-agent:dev agent/
docker compose exec admin python -m lab.tools.escape_check     # the gateway changed
docker compose exec admin python -m lab.tools.manager_check    # time limit, stop, pause
```
`manager_check` uses the mock model (no cost) and must end with `Manager check passed.`

Then check that restarting the admin service leaves no agent running unsupervised (starts a sleeping agent, restarts admin mid-run, expects nothing left running):
```bash
cd ~/fishbowl && ./infra/vm-restart-check.sh
```
It must end with `Restart check passed.`

## 10. The web UI (stage 6)

The UI is served by the admin service at `/ui/` and, like the API, only on the VM's `127.0.0.1`. Open it from your own computer through an SSH tunnel. Add this entry to your computer's SSH config (`~/.ssh/config`; on Windows `C:\Users\<you>\.ssh\config`), next to `hermes` and `fishbowl-vm` from "Access from your own computer" below:
```
Host fishbowl-ui
  HostName 172.30.77.10
  User lab
  ProxyJump hermes
  LocalForward 8000 127.0.0.1:8000
  ExitOnForwardFailure yes
  ServerAliveInterval 30
  RequestTTY yes
  RemoteCommand echo "Fishbowl UI tunnel is up: open http://localhost:8000  (Ctrl+C to close)"; exec sleep infinity
```
Then:
```bash
ssh fishbowl-ui
```
It prints `Fishbowl UI tunnel is up` once the tunnel works (with `ExitOnForwardFailure`, a tunnel that cannot open, e.g. because port 8000 is taken on your computer, exits with an error instead). Leave it running, open http://localhost:8000, and close it with Ctrl+C.

### From any of your devices (Tailscale)

So you do not need the SSH tunnel on every computer, the server can serve the UI to your Tailscale devices (your computers and phone, signed in to the same Tailscale account). On the server, after syncing the code:
```bash
cd ~/fishbowl && git pull && ./infra/sync-to-vm.sh && sudo ./infra/ui-remote.sh
```
It installs `fishbowl-ui-tunnel.service` (an SSH tunnel from the server's `127.0.0.1:8100` to the Admin API on the VM's loopback, restarted automatically), adds the server's Tailscale name to `FISHBOWL_ALLOWED_HOSTS` in the VM's `.env`, restarts the admin service, and runs `tailscale serve` (HTTPS, tailnet only). It ends by printing the address, `https://<server>.<tailnet>.ts.net/ui/`. It needs HTTPS certificates enabled for the tailnet (admin console → DNS → HTTPS Certificates); without them the browser shows `SSL_ERROR_INTERNAL_ERROR_ALERT` and the script says so. Enable them and run it again, or run `sudo ./infra/ui-remote.sh --http` to serve plain HTTP instead (`http://<server>.<tailnet>.ts.net/ui/`): Tailscale still encrypts the traffic between your devices; only the browser marks the page "not secure". On a phone, install the Tailscale app and sign in. Undo with `sudo ./infra/ui-remote.sh --remove`.

This is reachable only by devices in your tailnet. Do not use `tailscale funnel` or a router port forward: the Admin API starts runs that spend money and controls Docker in the VM.

Start runs from the UI with **New run** (goal, system prompt, model, budget, duration, number of agents; long-run defaults under Advanced), or **Run again** on an existing run. A run page has a **Summary** tab (counts from the events: cost, calls, tools, messages, refusals, how each agent finished), **Repeat…** (N more runs, at once or one after another; repetition i uses the experiment's seed + i), **Clone & edit** (New run filled in from this experiment) and **Compare…** (the conditions that differ from another run), and **Export** (a `.tar.gz` with `run.json`, `snapshot.json`, `events.jsonl` and the agents' workspaces) and a **Pace** card that turns red when, at the current pace, the budget runs out before the time limit.

Or from the command line (inside the VM; DeepSeek, a few cents at most):
```bash
cd ~/fishbowl && docker compose exec admin python -m lab.tools.new_run --goal "Write a Python script that prints the first 20 prime numbers, run it, and check the output." --budget 0.05 --duration 600
```

Security: the UI shows text written by agents, so it is always inserted as text and a strict Content-Security-Policy allows only the lab's own scripts. Through the tunnel the API is reachable from your own browser, so state-changing requests need an `X-Fishbowl-Request` header (blocks other web pages, CSRF) and only `localhost`/`127.0.0.1` host names are accepted (blocks DNS rebinding). Scripts that call the API must send that header.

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

## Troubleshooting

**`ssh` says `No route to host`, or `ping` gets no answer.** The VM has no address yet.
- Right after creation this is normal: wait 1–2 minutes.
- Check the VM got its DHCP lease: `sudo virsh net-dhcp-leases fishbowl` should list `172.30.77.10`.
- Look at its console: `sudo virsh console fishbowl-lab` (exit with `Ctrl+]`). The login prompt should say `fishbowl-lab login:`. If it says `ubuntu login:`, cloud-init did not read the setup disk.
- Log in on the console as `lab` with the password from `sudo cat /root/fishbowl-vm-console-password`, then run `cloud-init status --long` and `ip -br addr`.

**Start over.** Deleting and recreating the VM is safe at this stage (nothing in it yet):
```bash
sudo ./destroy-vm.sh      # type the VM name to confirm
sudo ./create-vm.sh
```
`create-vm.sh` also redefines the `fishbowl` network each time. A new VM has a new SSH host key, so if you connected to the old one, first run `ssh-keygen -R 172.30.77.10`.

## Notes

- **Updating the code in the VM:** `git pull` on the server, then `~/fishbowl/infra/sync-to-vm.sh`. It copies only git-tracked files (no `.git`, no `.env`) and writes the copied commit to `~/fishbowl/DEPLOYED_COMMIT` in the VM. The VM never talks to GitHub. (Do not use `scp -r`: git's read-only object files make repeated copies fail.)

- **If the firewall fails to load, libvirt does not start.** This is deliberate: better for the VM not to run at all than to run without isolation. Check with `systemctl status fishbowl-firewall`.
- If you restart `nftables.service` (which flushes all rules), also run `sudo systemctl restart fishbowl-firewall`.
- Blocked traffic is logged in `journalctl -k | grep fishbowl-drop` (rate-limited to 6 per minute).
- **Tailscale inside the VM will not work**, because the 100.64.0.0/10 range is blocked. This is deliberate, so the VM cannot reach your tailnet.
- The VM starts automatically with the server. To stop it: `virsh shutdown fishbowl-lab`.
- **Snapshot before a long experiment:** `virsh snapshot-create-as fishbowl-lab before-run-1`.
