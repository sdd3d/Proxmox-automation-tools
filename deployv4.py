#!/usr/bin/env bash
set -euo pipefail

CSV_FILE="/admin-tools/users.csv"
REALM="pve"

if [[ ! -f "$CSV_FILE" ]]; then
  echo "[!] Error: $CSV_FILE not found."
  exit 1
fi

# Inspect users.csv to determine what user types are present
HAS_CYBER=$(awk -F',' 'NR>1 && tolower($4) ~ /^[[:space:]]*cyber[[:space:]]*$/ {found=1; exit} END {print found+0}' "$CSV_FILE")
HAS_GENERIC=$(awk -F',' 'NR>1 && tolower($4) ~ /^[[:space:]]*generic[[:space:]]*$/ {found=1; exit} END {print found+0}' "$CSV_FILE")

if [[ "$HAS_CYBER" -eq 0 && "$HAS_GENERIC" -eq 0 ]]; then
  echo "[!] No valid 'cyber' or 'generic' users found in $CSV_FILE. Exiting."
  exit 1
elif [[ "$HAS_CYBER" -eq 1 && "$HAS_GENERIC" -eq 0 ]]; then
  DETECTED_MODE="cyber"
  echo "[*] Detected only CYBER users in $CSV_FILE. Provisioning cyber VMs and exiting..."
elif [[ "$HAS_CYBER" -eq 0 && "$HAS_GENERIC" -eq 1 ]]; then
  DETECTED_MODE="generic"
  echo "[*] Detected only GENERIC users in $CSV_FILE. Provisioning generic VMs and exiting..."
else
  DETECTED_MODE="both"
  echo "[*] Detected both CYBER and GENERIC users in $CSV_FILE. Provisioning all..."
fi

# Common Master VMID
PFSENSE_TEMPLATE_ID=113

# Cyber Master VMIDs (preserve all existing settings)
CYBER_MASTER_1=101
CYBER_MASTER_2=114
CYBER_EXTRA_TEMPLATE_ID=101   # Used for Cyber VMs #3 and #4 (update if you have additional master IDs)

# Generic Master VMID (preserve all existing settings)
GENERIC_TEMPLATE_ID=115

# Ensure /etc/network/interfaces cleanly sources /etc/network/interfaces.d/*
mkdir -p /etc/network/interfaces.d
if ! grep -Eq '^source /etc/network/interfaces\.d/\*' /etc/network/interfaces; then
  printf '\nsource /etc/network/interfaces.d/*\n' >> /etc/network/interfaces
fi

# Find next unused vmbr number starting at vmbr10
get_next_vmbr() {
  local idx=10
  while ip link show "vmbr${idx}" &>/dev/null || grep -rq "vmbr${idx}" /etc/network/interfaces /etc/network/interfaces.d/ 2>/dev/null; do
    ((idx++))
  done
  echo "vmbr${idx}"
}

# Create a persistent IP-less Linux bridge noted with the student's name
create_student_bridge() {
  local student="$1"
  local bridge_file="/etc/network/interfaces.d/student-${student}"

  # Reuse existing bridge if student already has one
  if [[ -f "$bridge_file" ]]; then
    awk '/^iface vmbr/ {print $2; exit}' "$bridge_file"
    return 0
  fi

  local br_name
  br_name=$(get_next_vmbr)

  cat <<EOF > "$bridge_file"
auto ${br_name}
iface ${br_name} inet manual
	bridge-ports none
	bridge-stp off
	bridge-fd 0
#Student LAN bridge for ${student}
EOF

  # Reload Proxmox network stack so the bridge appears in the GUI and goes UP immediately
  ifreload -a
  echo "$br_name"
}

PROCESSED_COUNT=0

# Read CSV skipping header (handles files even without a trailing newline)
while IFS=',' read -r username password role profile; do
  username=$(echo "$username" | tr -d '\r' | xargs)
  password=$(echo "$password" | tr -d '\r' | xargs)
  role=$(echo "$role" | tr -d '\r' | xargs)
  profile=$(echo "$profile" | tr -d '\r' | xargs)

  # Skip blank lines or malformed rows missing required fields
  [[ -z "$username" || -z "$password" || -z "$role" || -z "$profile" ]] && continue

  FULL_USER="${username}@${REALM}"

  echo "=========================================================="
  echo "Processing Student: $FULL_USER | Profile: $profile"
  echo "=========================================================="

  # 1. Create Proxmox user
  if ! pveum user list | grep -q "$FULL_USER"; then
    pveum user add "$FULL_USER" --password "$password"
    echo "[+] Created user $FULL_USER"
  else
    echo "[*] User $FULL_USER already exists"
  fi

  # 2. Create isolated IP-less bridge for student
  STUDENT_BRIDGE=$(create_student_bridge "$username")
  echo "[+] Student LAN Bridge ready: $STUDENT_BRIDGE (Comment: Student LAN bridge for $username)"

  # 3. Clone and configure dedicated pfSense VM (from Master VM 113)
  PFSENSE_VMID=$(pvesh get /cluster/nextid)
  PFSENSE_NAME="${username}-pfsense"

  qm clone "$PFSENSE_TEMPLATE_ID" "$PFSENSE_VMID" --name "$PFSENSE_NAME" --full true
  qm set "$PFSENSE_VMID" \
    --net0 "virtio,bridge=vmbr1" \
    --net1 "virtio,bridge=${STUDENT_BRIDGE}" \
    --description "Student: ${username} | Profile: ${profile} | LAN: ${STUDENT_BRIDGE}"
  qm start "$PFSENSE_VMID"

  pveum acl modify "/vms/${PFSENSE_VMID}" --user "$FULL_USER" --role "$role"
  echo "[+] Deployed pfSense ($PFSENSE_NAME, ID: $PFSENSE_VMID) [WAN: vmbr1, LAN: $STUDENT_BRIDGE]"

  # 4. Provision profile-specific VMs (cloning all settings from master VMs)
  case "${profile,,}" in
    cyber)
      CYBER_SOURCES=("$CYBER_MASTER_1" "$CYBER_MASTER_2" "$CYBER_EXTRA_TEMPLATE_ID" "$CYBER_EXTRA_TEMPLATE_ID")
      IDX=1
      for SRC_ID in "${CYBER_SOURCES[@]}"; do
        NEW_VMID=$(pvesh get /cluster/nextid)
        SRC_NAME=$(qm config "$SRC_ID" | awk -F': ' '/^name:/ {print $2}')
        NEW_VM_NAME="${username}-${SRC_NAME:-cyber}-${IDX}"

        echo "--> Cloning Cyber VM $IDX of 4 from Master $SRC_ID ($SRC_NAME) -> $NEW_VM_NAME ($NEW_VMID)..."
        qm clone "$SRC_ID" "$NEW_VMID" --name "$NEW_VM_NAME" --full true

        qm set "$NEW_VMID" \
          --net0 "virtio,bridge=${STUDENT_BRIDGE}" \
          --description "Student: ${username} | Profile: cyber | Source: ${SRC_ID}"

        qm start "$NEW_VMID"
        pveum acl modify "/vms/${NEW_VMID}" --user "$FULL_USER" --role "$role"
        echo "    [+] Started $NEW_VM_NAME ($NEW_VMID) & assigned role '$role'"
        ((IDX++))
      done
      ;;

    generic)
      SRC_NAME=$(qm config "$GENERIC_TEMPLATE_ID" | awk -F': ' '/^name:/ {print $2}')
      for ((i=1; i<=2; i++)); do
        NEW_VMID=$(pvesh get /cluster/nextid)
        NEW_VM_NAME="${username}-${SRC_NAME:-generic}-${i}"

        echo "--> Cloning Generic VM $i of 2 from Master $GENERIC_TEMPLATE_ID ($SRC_NAME) -> $NEW_VM_NAME ($NEW_VMID)..."
        qm clone "$GENERIC_TEMPLATE_ID" "$NEW_VMID" --name "$NEW_VM_NAME" --full true

        qm set "$NEW_VMID" \
          --net0 "virtio,bridge=${STUDENT_BRIDGE}" \
          --description "Student: ${username} | Profile: generic | Source: ${GENERIC_TEMPLATE_ID}"

        qm start "$NEW_VMID"
        pveum acl modify "/vms/${NEW_VMID}" --user "$FULL_USER" --role "$role"
        echo "    [+] Started $NEW_VM_NAME ($NEW_VMID) & assigned role '$role'"
      done
      ;;

    *)
      echo "[!] Unknown profile '$profile' for $username. Skipping VMs."
      continue
      ;;
  esac

  ((PROCESSED_COUNT++))

done < <({ tail -n +2 "$CSV_FILE"; echo ""; })

echo "=========================================================="
echo "Finished! Mode: [${DETECTED_MODE}] | Deployed environments for ${PROCESSED_COUNT} user(s)."
exit 0
