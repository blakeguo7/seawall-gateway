#!/bin/bash
# Moves Docker's data to a disk of its own, on which a user's files can be limited (XFS with pquota):
#
#   sudo ops/disk.sh /dev/disk/by-id/google-seawall-data
#
# The disk must be empty. The service stops for a moment. What was there before is kept in
# /var/lib/docker.before until you delete it.
set -euo pipefail
disk=${1:?give the empty disk}
[ -b "$disk" ] || { echo "$disk is not a disk"; exit 1; }
if mountpoint -q /var/lib/docker; then echo "/var/lib/docker is on a disk of its own already"; exit 0; fi
[ -z "$(blkid -o value "$disk" || true)" ] || { echo "$disk is not empty"; exit 1; }
[ ! -e /var/lib/docker.before ] || { echo "/var/lib/docker.before is in the way"; exit 1; }

command -v mkfs.xfs >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get -qq -y install xfsprogs >/dev/null
mkfs.xfs -q "$disk"
systemctl stop docker.socket docker
new=$(mktemp -d)
mount -o pquota "$disk" "$new"
rsync -aHAXS --numeric-ids /var/lib/docker/ "$new/"
umount "$new"; rmdir "$new"
mv /var/lib/docker /var/lib/docker.before
install -d -m 710 /var/lib/docker
echo "UUID=$(blkid -s UUID -o value "$disk") /var/lib/docker xfs defaults,pquota,nofail 0 2" >> /etc/fstab
# Without the disk, Docker must not start: it would begin anew in the empty folder below it.
install -d /etc/systemd/system/docker.service.d
printf '[Unit]\nRequiresMountsFor=/var/lib/docker\nConditionPathIsMountPoint=/var/lib/docker\n' > /etc/systemd/system/docker.service.d/disk.conf
systemctl daemon-reload
mount /var/lib/docker
systemctl start docker
findmnt -no SOURCE,FSTYPE,OPTIONS /var/lib/docker
