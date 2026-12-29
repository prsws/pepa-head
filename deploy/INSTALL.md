# Running the Head as a service

For a Linux machine or container that uses systemd and `apt`, with Python 3.14
or later. Ubuntu 26.04 fits. Run everything as root.

In a Proxmox container (LXC), turn on the `nesting` feature; the service's
file protections need it.

## Install

```bash
apt update && apt install -y git curl python3-venv
python3 --version        # 3.14 or later

useradd --system --home-dir /var/lib/pepa-head --shell /usr/sbin/nologin pepa-head
git clone --branch v0.1.1 --depth 1 https://github.com/prsws/pepa-head.git /opt/pepa-head
cd /opt/pepa-head
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

cp deploy/pepa-head.env.example /etc/pepa-head.env
cp deploy/pepa-head.service /etc/systemd/system/
nano /etc/pepa-head.env   # check HEAD_UPSTREAM and HEAD_LOG_BODIES

systemctl daemon-reload
systemctl enable --now pepa-head
```

## Check

```bash
systemctl status pepa-head
curl http://127.0.0.1:8200/health
```

Then try `http://<this-machine>:8200/health` from another machine.

## Day to day

| To do this | Run this |
|---|---|
| Watch it work | `journalctl -u pepa-head -f` |
| Read the ledger | `tail /var/lib/pepa-head/calls.jsonl` |
| Restart after editing the settings | `systemctl restart pepa-head` |
| Stop it | `systemctl stop pepa-head` |

Before stopping it, point the Sensory Arm back at the model server. See "Going
around the Head" in the [README](../README.md).

## The ledger

It grows by one line per call and is not trimmed automatically. With
`HEAD_LOG_BODIES=1` it holds household conversations in plain text, so any copy
or backup of this machine holds them too. To stop recording them, set it to `0`
and restart. Lines already written stay until you delete the file:

```bash
systemctl stop pepa-head
rm /var/lib/pepa-head/calls.jsonl
systemctl start pepa-head
```

## Update

Use the version you want in place of `v0.1.1`:

```bash
cd /opt/pepa-head
git fetch --depth 1 origin tag v0.1.1
git checkout v0.1.1
.venv/bin/python -m pip install -r requirements.txt
cp deploy/pepa-head.service /etc/systemd/system/
systemctl daemon-reload
systemctl restart pepa-head
```
