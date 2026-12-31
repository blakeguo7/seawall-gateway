#!/bin/bash
# Google's side of ops/: where the backups go, a disk with limits, and the alarm. Run it once in Cloud Shell:
#
#   bash google-cloud.sh PROJECT [NAME OF THE SERVER]
#
# It can be run again: what is there already stays as it is. The server restarts once, for about a minute.
set -euo pipefail
project=${1:?give the project, such as my-project-123456}
vm=${2:-seawall}
export CLOUDSDK_CORE_PROJECT=$project CLOUDSDK_CORE_DISABLE_PROMPTS=1

step() { printf '\n== %s\n' "$*"; }
field() { gcloud compute instances list --filter="name=$vm" --format="value($1)"; }

zone=$(field 'zone.basename()'); region=${zone%-*}
address=$(field 'networkInterfaces[0].accessConfigs[0].natIP')
[ -n "$zone" ] || { echo "there is no server named $vm in $project"; exit 1; }
site=${SITE:-$address}
mail=${MAIL:-$(gcloud config get-value account 2>/dev/null)}
bucket=$project-$vm-backup
account=$vm-server@$project.iam.gserviceaccount.com

step "Switching on what is needed"
gcloud services enable compute.googleapis.com storage.googleapis.com iam.googleapis.com monitoring.googleapis.com

step "1 of 4: a private place for the backups, gs://$bucket"
# What is deleted there can be brought back for 14 days, even if someone breaks into the server and deletes it.
gcloud storage buckets describe "gs://$bucket" >/dev/null 2>&1 ||
    gcloud storage buckets create "gs://$bucket" --location="$region" --uniform-bucket-level-access \
        --public-access-prevention --soft-delete-duration=14d

step "2 of 4: an identity for the server, which may use that place and nothing else"
gcloud iam service-accounts describe "$account" >/dev/null 2>&1 ||
    gcloud iam service-accounts create "$vm-server" --display-name="The server $vm: its backups, nothing else"
for try in 1 2 3 4 5 6; do    # a new identity is not known everywhere at once
    gcloud storage buckets add-iam-policy-binding "gs://$bucket" --member="serviceAccount:$account" \
        --role=roles/storage.objectUser >/dev/null 2>&1 && break
    [ "$try" -lt 6 ] || { echo "could not give the server the right to the bucket"; exit 1; }
    sleep 10
done

step "3 of 4: a disk for the users' files, and the new identity (the server restarts)"
gcloud compute disks describe "$vm-data" --zone="$zone" >/dev/null 2>&1 ||
    gcloud compute disks create "$vm-data" --zone="$zone" --size=50GB --type=pd-balanced
[[ $(field 'disks[].deviceName.list()') == *"$vm-data"* ]] ||
    gcloud compute instances attach-disk "$vm" --zone="$zone" --disk="$vm-data" --device-name="$vm-data"
if [ "$(field 'serviceAccounts[0].email')" != "$account" ]; then
    gcloud compute instances stop "$vm" --zone="$zone"
    gcloud compute instances set-service-account "$vm" --zone="$zone" --service-account="$account" --scopes=cloud-platform
fi
[ "$(field status)" = RUNNING ] || gcloud compute instances start "$vm" --zone="$zone"

step "4 of 4: a look at https://$site/api/status every five minutes, and a mail to $mail when it is not well"
name="Seawall ($site)"
check=$(gcloud monitoring uptime list-configs --filter="displayName=\"$name\"" --format='value(name)')
if [ -z "$check" ]; then
    gcloud monitoring uptime create "$name" --resource-type=uptime-url --resource-labels="host=$site,project_id=$project" \
        --protocol=https --path=/api/status --validate-ssl=true --period=5 --timeout=20
    check=$(gcloud monitoring uptime list-configs --filter="displayName=\"$name\"" --format='value(name)')
fi
channel=$(gcloud beta monitoring channels list --filter="type=email AND labels.email_address=\"$mail\"" --format='value(name)' | head -1)
[ -n "$channel" ] || channel=$(gcloud beta monitoring channels create --type=email --display-name="Seawall's operator" \
    --channel-labels="email_address=$mail" --format='value(name)')
if [ -z "$(gcloud monitoring policies list --filter="displayName=\"$name\"" --format='value(name)')" ]; then
    policy=$(mktemp)
    cat > "$policy" <<POLICY
{
  "displayName": "$name",
  "combiner": "OR",
  "notificationChannels": ["$channel"],
  "documentation": {"mimeType": "text/markdown", "content": "Open https://$site/api/status to see what is wrong. No answer at all: the server or the network is down."},
  "conditions": [{
    "displayName": "it does not answer, or says that something is wrong",
    "conditionThreshold": {
      "filter": "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type=\"uptime_url\" AND metric.labels.check_id=\"${check##*/}\"",
      "aggregations": [{"alignmentPeriod": "1200s", "perSeriesAligner": "ALIGN_NEXT_OLDER", "crossSeriesReducer": "REDUCE_COUNT_FALSE", "groupByFields": ["resource.label.*"]}],
      "comparison": "COMPARISON_GT", "thresholdValue": 1, "duration": "600s", "trigger": {"count": 1}
    }
  }]
}
POLICY
    gcloud monitoring policies create --policy-from-file="$policy" >/dev/null
    rm "$policy"
fi

printf '\nDone. For .env on the server:\nBACKUP_REPOSITORY=gs:%s:/\n' "$bucket"
