#!/usr/bin/env bash
# Install agent-github for the "agent" user. Safe to re-run.
#   sudo provision/install-agent-github.sh
# Then put the App's Client ID in /etc/agent-github/agent.env and its key in
# /etc/agent-github/app.pem (both 0600, owned by agent), and run "doctor".
set -euo pipefail

src="$(cd "$(dirname "$0")/../agent-github" && pwd)"
prefix=/opt/agent-github
etc=/etc/agent-github

[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
id agent >/dev/null 2>&1 || { echo "create the agent user first (cloud-init does)" >&2; exit 1; }

install -d -m 0755 -o root -g root "$prefix"
install -m 0755 -o root -g root "$src/agent_github.py" "$prefix/agent_github.py"
install -m 0644 -o root -g root "$src/requirements.txt" "$prefix/requirements.txt"
[[ -x $prefix/venv/bin/python ]] || python3 -m venv "$prefix/venv"
"$prefix/venv/bin/pip" install --quiet --upgrade pip
"$prefix/venv/bin/pip" install --quiet --requirement "$prefix/requirements.txt"

# Config and credentials: readable by the agent only, in a directory nobody else can write.
install -d -m 0750 -o agent -g agent "$etc"
[[ -f $etc/config.json ]] || install -m 0640 -o agent -g agent "$src/config.example.json" "$etc/config.json"
for f in agent.env app.pem; do
  [[ -f $etc/$f ]] || install -m 0600 -o agent -g agent /dev/null "$etc/$f"
done
install -d -m 0750 -o agent -g agent /var/lib/agent/repos

cat > /usr/local/bin/agent-github <<WRAPPER
#!/bin/sh
exec $prefix/venv/bin/python $prefix/agent_github.py "\$@"
WRAPPER
chmod 0755 /usr/local/bin/agent-github
echo "installed: run 'sudo -u agent agent-github doctor' once the App credentials are in $etc"
