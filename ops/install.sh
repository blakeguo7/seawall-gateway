#!/bin/bash
# Has the server look after itself: a backup every night, a look at its own health every five minutes, and
# a restart at night when a system update needs one. Run it once, and again after moving this folder:
#
#   sudo ops/install.sh
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)

unit() {    # name, what it is, when, what to run
    cat > "/etc/systemd/system/seawall-$1.service" <<UNIT
[Unit]
Description=Seawall: $2
After=docker.service
[Service]
Type=oneshot
WorkingDirectory=$here
ExecStart=/usr/bin/python3 -B $here/ops/$4
Nice=10
UNIT
    cat > "/etc/systemd/system/seawall-$1.timer" <<UNIT
[Unit]
Description=Seawall: $2
[Timer]
OnCalendar=$3
Persistent=true
[Install]
WantedBy=timers.target
UNIT
}
# 19:30 UTC is 3:30 in the morning in Beijing, Hong Kong, Taipei and Singapore.
unit backup "nightly backup" "*-*-* 19:30:00 UTC" "backup.py run"
unit watch "look whether the service is well" "*:0/5" "watch.py"

cat > /etc/apt/apt.conf.d/60seawall <<'APT'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "20:30";
APT

systemctl daemon-reload
systemctl enable --now seawall-backup.timer seawall-watch.timer
systemctl list-timers 'seawall-*' --no-pager
